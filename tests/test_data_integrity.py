from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from records import db, models, repo


VALID_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


def _default_categories() -> list[models.Category]:
    with db.get_session() as session:
        return repo.list_categories(session)


# --- E6: SQLite PRAGMAs ---


def test_sqlite_connection_pragmas(make_client) -> None:
    make_client(auth_enabled=False)
    with db.engine.connect() as conn:
        assert conn.execute(text("PRAGMA journal_mode")).scalar_one().lower() == "wal"
        assert conn.execute(text("PRAGMA synchronous")).scalar_one() == 1  # NORMAL
        assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
        assert conn.execute(text("PRAGMA busy_timeout")).scalar_one() == 5000


# --- B1: Foreign key enforcement & nonexistent category returns 400 ---


def test_sqlite_enforces_entry_category_foreign_key(make_client) -> None:
    make_client(auth_enabled=False)
    with db.get_session() as session:
        orphan = models.Entry(category_id=9999, title="Orphan")
        session.add(orphan)
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


def test_create_and_update_entry_reject_missing_category(make_client) -> None:
    client = make_client(auth_enabled=False)
    category_id = _default_categories()[0].id
    assert category_id is not None

    bad_create = client.post(
        "/entries",
        data={"category_id": "9999", "title": "Orphan Entry"},
        follow_redirects=False,
    )
    assert bad_create.status_code == 400

    created = client.post(
        "/entries",
        data={"category_id": str(category_id), "title": "Valid Entry"},
        follow_redirects=False,
    )
    assert created.status_code == 303
    entry_url = created.headers["location"]

    bad_update = client.post(
        entry_url,
        data={"category_id": "9999", "title": "Valid Entry"},
        follow_redirects=False,
    )
    assert bad_update.status_code == 400


# --- B2: Duplicate category name renders form with error instead of 500 ---


def test_duplicate_category_name_renders_error_form(make_client) -> None:
    client = make_client(auth_enabled=False)
    categories = _default_categories()
    assert len(categories) >= 2
    first, second = categories[0], categories[1]

    # Duplicate on create
    dup_create = client.post(
        "/categories",
        data={"name": first.name, "description": "Duplicate"},
        follow_redirects=False,
    )
    assert dup_create.status_code == 400
    assert "already exists" in dup_create.text
    assert 'action="/categories"' in dup_create.text

    # Duplicate on update
    dup_update = client.post(
        f"/categories/{second.id}",
        data={"name": first.name, "description": "Collision"},
        follow_redirects=False,
    )
    assert dup_update.status_code == 400
    assert "already exists" in dup_update.text
    assert f'action="/categories/{second.id}"' in dup_update.text

    with db.get_session() as session:
        refreshed = repo.get_category(session, second.id)
        assert refreshed is not None
        assert refreshed.name == second.name


# --- B3: Reject blank entry title and blank category name on update ---


def test_update_rejects_blank_entry_title_and_category_name(make_client) -> None:
    client = make_client(auth_enabled=False)
    category = _default_categories()[0]
    assert category.id is not None

    created = client.post(
        "/entries",
        data={"category_id": str(category.id), "title": "Original Title"},
        follow_redirects=False,
    )
    assert created.status_code == 303
    entry_url = created.headers["location"]

    blank_entry = client.post(
        entry_url,
        data={"category_id": str(category.id), "title": "   "},
        follow_redirects=False,
    )
    assert blank_entry.status_code == 400

    blank_category = client.post(
        f"/categories/{category.id}",
        data={"name": "   ", "description": "Still valid"},
        follow_redirects=False,
    )
    assert blank_category.status_code == 400


# --- B4: Whole-tag matching (no substring false positives) ---


def test_tag_filter_matches_whole_tags_only(make_client) -> None:
    client = make_client(auth_enabled=False)
    category_id = _default_categories()[0].id
    assert category_id is not None

    with db.get_session() as session:
        repo.create_entry(session, category_id=category_id, title="Rockabilly Album", creator="", tags="rockabilly, pop")
        repo.create_entry(session, category_id=category_id, title="Indie Rock Album", creator="", tags="rock, indie")
        repo.create_entry(session, category_id=category_id, title="Post Rock Album", creator="", tags="post rock")
        repo.create_entry(session, category_id=category_id, title="Jazz Rock Album", creator="", tags="  Rock , jazz ")
        repo.create_entry(session, category_id=category_id, title="French Electro", creator="", tags="Électro, synth")

    search_rock = client.get("/search?tag=rock")
    assert search_rock.status_code == 200
    assert "Indie Rock Album" in search_rock.text
    assert "Jazz Rock Album" in search_rock.text
    assert "Rockabilly Album" not in search_rock.text
    assert "Post Rock Album" not in search_rock.text

    cat_rock = client.get(f"/categories/{category_id}?tag=rock")
    assert cat_rock.status_code == 200
    assert "Indie Rock Album" in cat_rock.text
    assert "Rockabilly Album" not in cat_rock.text

    search_post = client.get("/search?tag=post+rock")
    assert search_post.status_code == 200
    assert "Post Rock Album" in search_post.text
    assert "Indie Rock Album" not in search_post.text

    search_unicode = client.get("/search", params={"tag": "électro"})
    assert search_unicode.status_code == 200
    assert "French Electro" in search_unicode.text


# --- B5: Cleanup uploaded files when database write fails ---


def test_failed_entry_create_removes_uploaded_file(make_client, monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_client(auth_enabled=False)
    category_id = _default_categories()[0].id
    assert category_id is not None

    # Failure via invalid category (ValueError -> 400)
    resp = client.post(
        "/entries",
        data={"category_id": "9999", "title": "Will Fail"},
        files={"document": ("cover.png", VALID_PNG, "image/png")},
        follow_redirects=False,
    )
    assert resp.status_code == 400
    assert list(db.UPLOAD_DIR.iterdir()) == []

    # Unexpected DB error during create_entry also removes the upload
    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated DB failure")

    monkeypatch.setattr(repo, "create_entry", _boom)
    with pytest.raises(RuntimeError, match="simulated DB failure"):
        client.post(
            "/entries",
            data={"category_id": str(category_id), "title": "DB Boom"},
            files={"document": ("cover.png", VALID_PNG, "image/png")},
            follow_redirects=False,
        )
    assert list(db.UPLOAD_DIR.iterdir()) == []


def test_failed_entry_update_removes_new_upload_and_keeps_old_file(
    make_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_client(auth_enabled=False)
    category_id = _default_categories()[0].id
    assert category_id is not None

    created = client.post(
        "/entries",
        data={"category_id": str(category_id), "title": "Has Upload"},
        files={"document": ("orig.png", VALID_PNG, "image/png")},
        follow_redirects=False,
    )
    assert created.status_code == 303
    entry_url = created.headers["location"]
    original_files = list(db.UPLOAD_DIR.iterdir())
    assert len(original_files) == 1

    # Simulated DB failure during update leaves original upload intact and removes the new upload.
    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated update failure")

    monkeypatch.setattr(repo, "update_entry", _boom)
    with pytest.raises(RuntimeError, match="simulated update failure"):
        client.post(
            entry_url,
            data={"category_id": str(category_id), "title": "Updated"},
            files={"document": ("new.png", VALID_PNG, "image/png")},
            follow_redirects=False,
        )
    assert list(db.UPLOAD_DIR.iterdir()) == original_files
