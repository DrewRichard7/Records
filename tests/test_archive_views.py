from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import re

import pytest
from sqlalchemy import event

from records import db, main, models, repo


@contextmanager
def record_sql_queries():
    queries: list[str] = []

    def _before_cursor_execute(_conn, _cursor, statement, _parameters, _context, _executemany):
        queries.append(statement)

    event.listen(db.engine, "before_cursor_execute", _before_cursor_execute)
    try:
        yield queries
    finally:
        event.remove(db.engine, "before_cursor_execute", _before_cursor_execute)


def _seed_curated_archive() -> dict[str, int]:
    """Seed Books, Vinyls, Documents, and an Empty shelf with known timestamps and covers."""
    base_time = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    with db.get_session() as session:
        existing = {cat.name: cat for cat in repo.list_categories(session)}
        books = existing["Books"]
        vinyls = existing["Vinyls"]
        docs = repo.create_category(session, name="Documents", description="Files and manuals.")
        empty = repo.create_category(session, name="Zines", description="Empty shelf.")
        assert books.id and vinyls.id and docs.id and empty.id

        for i in range(4):
            entry = models.Entry(
                category_id=books.id,
                title=f"Book {i + 1}",
                creator=f"Author {i + 1}",
                tags="sci-fi, classic",
                source_url=f"https://books.example/{i + 1}",
                image_url=f"https://covers.example/book-{i + 1}.jpg",
                created_at=base_time + timedelta(minutes=i),
                updated_at=base_time + timedelta(minutes=i),
            )
            session.add(entry)

        for i in range(2):
            entry = models.Entry(
                category_id=vinyls.id,
                title=f"Vinyl {i + 1}",
                creator=f"Band {i + 1}",
                tags="jazz, live",
                source_url=f"https://music.example/{i + 1}",
                image_url=f"https://covers.example/vinyl-{i + 1}.jpg",
                created_at=base_time + timedelta(minutes=10 + i),
                updated_at=base_time + timedelta(minutes=10 + i),
            )
            session.add(entry)

        doc_entry = models.Entry(
            category_id=docs.id,
            title="Turntable Manual",
            creator="Technics",
            tags="manual",
            document_filename="manual.pdf",
            document_original_name="sl1200-manual.pdf",
            document_content_type="application/pdf",
            created_at=base_time + timedelta(minutes=20),
            updated_at=base_time + timedelta(minutes=20),
        )
        session.add(doc_entry)
        session.commit()
        return {"books": books.id, "vinyls": vinyls.id, "docs": docs.id, "empty": empty.id}


# --- Peaceful Home & empty states ---


def test_home_renders_calm_overview_and_empty_states(make_client) -> None:
    client = make_client(auth_enabled=False)

    # Default seeded categories with 0 entries
    empty_resp = client.get("/")
    assert empty_resp.status_code == 200
    assert "Your archive is empty." in empty_resp.text
    assert 'href="/listening-room"' in empty_resp.text
    assert 'href="/broadsheet"' in empty_resp.text
    assert 'href="/shelf"' in empty_resp.text
    assert 'href="/categories"' in empty_resp.text
    assert "viewport-fit=cover" in empty_resp.text
    assert "apple-mobile-web-app-capable" in empty_resp.text
    assert "floating-action-menu" in empty_resp.text
    assert 'data-fab-position-option="left"' in empty_resp.text
    assert 'data-fab-position-option="center"' in empty_resp.text
    assert 'data-fab-position-option="right"' in empty_resp.text
    assert 'id="floating-theme-scheme"' in empty_resp.text
    assert 'data-floating-actions-tray aria-hidden="true" inert' in empty_resp.text
    assert 'class="segmented fab-position-control" role="group"' in empty_resp.text
    assert 'class="dock"' not in empty_resp.text

    # All curated views also render cleanly when archive has 0 entries and 0 categories
    with db.get_session() as session:
        for cat in repo.list_categories(session):
            assert cat.id is not None
            repo.delete_category(session, cat.id)

    for path in ["/", "/listening-room", "/broadsheet", "/shelf"]:
        resp = client.get(path)
        assert resp.status_code == 200


# --- Listening Room ---


def test_listening_room_covers_filtering_and_flip_exclusion(make_client) -> None:
    client = make_client(auth_enabled=False)
    ids = _seed_curated_archive()

    # Insert a newer legacy row with an unsafe javascript: image_url into Books;
    # Listening Room cover slivers must skip it and show the 3 newest safe covers.
    with db.get_session() as session:
        bad = models.Entry(
            category_id=ids["books"],
            title="Legacy Bad Cover",
            image_url="javascript:alert(1)",
            source_url="javascript:alert(2)",
            created_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 7, 1, tzinfo=timezone.utc),
        )
        session.add(bad)
        session.commit()

    resp = client.get("/listening-room")
    assert resp.status_code == 200
    assert "javascript:" not in resp.text
    drawers_html = resp.text[resp.text.index("drawer-list") :]
    assert "https://covers.example/book-4.jpg" in drawers_html
    assert "https://covers.example/book-3.jpg" in drawers_html
    assert "https://covers.example/book-2.jpg" in drawers_html
    assert "https://covers.example/book-1.jpg" not in drawers_html

    # Scoped to Vinyls (2 entries): flipping with exclude_id returns the other vinyl.
    vinyl_resp = client.get(f"/listening-room?category_id={ids['vinyls']}")
    assert vinyl_resp.status_code == 200
    assert "vinyl-disc" in vinyl_resp.text

    with db.get_session() as session:
        vinyl_entries = repo.list_entries(session, category_id=ids["vinyls"])
    first_id, second_id = vinyl_entries[0].id, vinyl_entries[1].id
    assert first_id and second_id

    flipped = client.get(f"/listening-room/spotlight?category_id={ids['vinyls']}&exclude_id={first_id}")
    assert flipped.status_code == 200
    assert vinyl_entries[1].title in flipped.text
    assert vinyl_entries[0].title not in flipped.text

    # Exhaustion on single-entry shelf (Documents) keeps current card and returns 200 with disabled flip.
    with db.get_session() as session:
        doc_entry = repo.list_entries(session, category_id=ids["docs"])[0]
    exhausted = client.get(f"/listening-room/spotlight?category_id={ids['docs']}&exclude_id={doc_entry.id}")
    assert exhausted.status_code == 200
    assert "Turntable Manual" in exhausted.text
    assert "disabled" in exhausted.text


# --- Broadsheet ---


def test_broadsheet_ledger_acquisitions_and_featured_shuffle(make_client) -> None:
    client = make_client(auth_enabled=False)
    _seed_curated_archive()

    resp = client.get("/broadsheet")
    assert resp.status_code == 200
    # Ledger includes empty shelf too
    assert "Zines" in resp.text
    assert "Books" in resp.text
    assert "Vinyls" in resp.text
    assert "Documents" in resp.text
    # Acquisitions show the 4 newest entries in descending order: Turntable Manual, Vinyl 2, Vinyl 1, Book 4
    text = resp.text
    acquisitions_section = text[text.index("Recent Acquisitions") :]
    assert "Turntable Manual" in acquisitions_section
    assert "Vinyl 2" in acquisitions_section
    assert "Vinyl 1" in acquisitions_section
    assert "Book 4" in acquisitions_section
    assert "Book 1" not in acquisitions_section
    assert acquisitions_section.index("Turntable Manual") < acquisitions_section.index("Vinyl 2")
    assert acquisitions_section.index("Vinyl 2") < acquisitions_section.index("Vinyl 1")

    # Featured shuffle excludes current entry
    with db.get_session() as session:
        any_entry = repo.recent_entries(session, limit=1)[0]
    shuffled = client.get(f"/broadsheet/featured?exclude_id={any_entry.id}")
    assert shuffled.status_code == 200
    assert f'/entries/{any_entry.id}"' not in shuffled.text


# --- Spine Shelf ---


def test_spine_shelf_selection_pagination_inspect_and_random(make_client) -> None:
    client = make_client(auth_enabled=False)
    ids = _seed_curated_archive()

    # Default shelf is largest non-empty shelf (Books: 4)
    default_resp = client.get("/shelf")
    assert default_resp.status_code == 200
    assert "Book 1" in default_resp.text
    assert "is-pulled" in default_resp.text

    # Empty shelf renders cleanly
    empty_shelf = client.get(f"/shelf?category_id={ids['empty']}")
    assert empty_shelf.status_code == 200

    # Inspecting an entry on its own shelf returns 200; cross-shelf returns 404
    with db.get_session() as session:
        book_entry = repo.list_entries(session, category_id=ids["books"])[0]
    assert book_entry.id is not None
    inspect_ok = client.get(f"/shelf/inspect/{book_entry.id}?category_id={ids['books']}")
    assert inspect_ok.status_code == 200
    assert book_entry.title in inspect_ok.text

    inspect_cross = client.get(f"/shelf/inspect/{book_entry.id}?category_id={ids['vinyls']}")
    assert inspect_cross.status_code == 404

    # Random spine returns HX-Trigger JSON header with spine-pick ID
    rand_resp = client.get(f"/shelf/random?category_id={ids['books']}&exclude_id={book_entry.id}")
    assert rand_resp.status_code == 200
    trigger = json.loads(rand_resp.headers["HX-Trigger"])
    assert isinstance(trigger["spine-pick"], int)
    assert trigger["spine-pick"] != book_entry.id

    # Pagination across 101 entries on a single shelf (no gaps, no duplicates)
    with db.get_session() as session:
        big_cat = repo.create_category(session, name="Big Archive")
        assert big_cat.id is not None
        for idx in range(101):
            session.add(models.Entry(category_id=big_cat.id, title=f"Title {idx:03d}"))
        session.commit()
        big_id = big_cat.id

    page1 = client.get(f"/shelf?category_id={big_id}")
    assert page1.status_code == 200
    page1_ids = [int(m) for m in re.findall(r'data-entry-id="(\d+)"', page1.text)]
    assert len(page1_ids) == 100
    assert f"/shelf/spines?category_id={big_id}&offset=100" in page1.text

    page2 = client.get(f"/shelf/spines?category_id={big_id}&offset=100")
    assert page2.status_code == 200
    page2_ids = [int(m) for m in re.findall(r'data-entry-id="(\d+)"', page2.text)]
    assert len(page2_ids) == 1
    assert "Load more" not in page2.text
    assert set(page1_ids).isdisjoint(page2_ids)
    assert len(set(page1_ids) | set(page2_ids)) == 101


# --- Error handling, auth, CSP, and URL safety ---


@pytest.mark.parametrize(
    "path,expected_status",
    [
        ("/listening-room?category_id=9999", 404),
        ("/listening-room?category_id=0", 422),
        ("/listening-room?category_id=abc", 422),
        ("/listening-room/spotlight?category_id=9999", 404),
        ("/listening-room/spotlight?exclude_id=0", 422),
        ("/broadsheet/featured?exclude_id=-1", 422),
        ("/shelf?category_id=9999", 404),
        ("/shelf/spines?category_id=9999&offset=0", 404),
        ("/shelf/spines?category_id=1&offset=-1", 422),
        ("/shelf/inspect/9999", 404),
        ("/shelf/inspect/0", 422),
        ("/shelf/random?category_id=9999", 404),
    ],
)
def test_archive_view_validation_and_404s(make_client, path: str, expected_status: int) -> None:
    client = make_client(auth_enabled=False)
    assert client.get(path).status_code == expected_status


def test_archive_views_require_auth_and_preserve_csp_without_inline_scripts(make_client, test_password: str) -> None:
    client = make_client(auth_enabled=True)
    ids = _seed_curated_archive()

    for path in ["/listening-room", "/broadsheet", "/shelf", f"/shelf/random?category_id={ids['books']}"]:
        unauth = client.get(path, follow_redirects=False)
        assert unauth.status_code == 303
        assert unauth.headers["location"].startswith("/login")

    assert client.post("/login", data={"password": test_password, "next": "/"}, follow_redirects=False).status_code == 303

    for path in ["/", "/listening-room", "/broadsheet", "/shelf"]:
        resp = client.get(path)
        assert resp.status_code == 200
        for header, expected in main.SECURITY_HEADERS.items():
            assert resp.headers.get(header) == expected
        for tag in re.findall(r"<script\b[^>]*>", resp.text, flags=re.IGNORECASE):
            assert "src=" in tag, f"Inline script found on {path}: {tag}"
        assert not re.search(r"\son[a-z]+\s*=", resp.text, flags=re.IGNORECASE)


def test_malformed_ipv6_url_fails_closed_in_is_safe_http_url() -> None:
    assert repo.is_safe_http_url("http://[::1") is False
    assert repo.is_safe_http_url("https://example.com/ok.jpg") is True


# --- SQL query budgets ---


def test_archive_views_sql_query_budgets_under_auth(make_client, test_password: str) -> None:
    client = make_client(auth_enabled=True)
    ids = _seed_curated_archive()
    assert client.post("/login", data={"password": test_password, "next": "/"}, follow_redirects=False).status_code == 303

    with db.get_session() as session:
        book_id = repo.list_entries(session, category_id=ids["books"])[0].id
    assert book_id is not None

    budgets = [
        ("/", 2),
        ("/listening-room", 3),
        ("/broadsheet", 4),
        ("/shelf", 2),
        (f"/shelf/inspect/{book_id}?category_id={ids['books']}", 1),
    ]
    for path, max_queries in budgets:
        with record_sql_queries() as queries:
            resp = client.get(path)
        assert resp.status_code == 200
        assert not any("appsetting" in q.lower() for q in queries), queries
        assert len(queries) <= max_queries, f"{path} ran {len(queries)} queries (budget {max_queries}): {queries}"


def test_review_regressions_bounded_covers_floating_tool_live_regions_and_single_spine(make_client) -> None:
    client = make_client(auth_enabled=False)
    ids = _seed_curated_archive()

    # 1. recent_cover_urls_by_category bounds rows per shelf via ROW_NUMBER() window function
    with db.get_session() as session:
        profile_pics = repo.create_category(session, name="Profile Pics")
        assert profile_pics.id is not None
        session.add(models.Entry(category_id=profile_pics.id, title="Avatar 1", image_url=""))
        # Malformed http:// URL should still be skipped cleanly in favor of older valid covers
        session.add(
            models.Entry(
                category_id=ids["books"],
                title="Broken IPv6 Cover",
                image_url="http://[::1",
                created_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
                updated_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
            )
        )
        session.commit()

        with record_sql_queries() as queries:
            covers = repo.recent_cover_urls_by_category(session, per_category=3)

    assert len(queries) == 1
    assert "row_number()" in queries[0].lower()
    assert covers[ids["books"]] == [
        "https://covers.example/book-4.jpg",
        "https://covers.example/book-3.jpg",
        "https://covers.example/book-2.jpg",
    ]

    # 2. Listening Room blank sliver shows count, not false-positive "PDF" on "Profile Pics"
    room_resp = client.get("/listening-room")
    assert room_resp.status_code == 200
    drawers_html = room_resp.text[room_resp.text.index("drawer-list") :]
    assert ">PDF<" not in drawers_html
    assert 'id="room-piece"' in room_resp.text
    # Partial spotlight swaps innerHTML and does not duplicate the outer live region
    spot_resp = client.get(f"/listening-room/spotlight?category_id={ids['books']}")
    assert spot_resp.status_code == 200
    assert 'id="room-piece"' not in spot_resp.text

    # 3. Broadsheet partial does not duplicate outer live region, and date has no leading zero
    broadsheet_resp = client.get("/broadsheet")
    assert broadsheet_resp.status_code == 200
    assert 'id="table-feature"' in broadsheet_resp.text
    assert not re.search(r"[A-Z]+ 0\d, \d{4}", broadsheet_resp.text)
    feat_resp = client.get("/broadsheet/featured")
    assert feat_resp.status_code == 200
    assert 'id="table-feature"' not in feat_resp.text

    # 4. Floating quick tool renders on curated views & categories, and is omitted on auth pages
    for path in ["/listening-room", "/broadsheet", "/shelf", "/categories"]:
        resp = client.get(path)
        assert "floating-action-menu" in resp.text
        assert "data-floating-actions-toggle" in resp.text

    login_resp = client.get("/login")
    assert login_resp.status_code == 200
    assert "floating-action-menu" not in login_resp.text

    # 5. Single-entry shelf disables PULL RANDOM on initial render and on exhaustion without HX-Trigger
    single_shelf = client.get(f"/shelf?category_id={ids['docs']}")
    assert single_shelf.status_code == 200
    assert "disabled" in single_shelf.text
    with db.get_session() as session:
        doc_entry = repo.list_entries(session, category_id=ids["docs"])[0]
    exhausted_random = client.get(f"/shelf/random?category_id={ids['docs']}&exclude_id={doc_entry.id}")
    assert exhausted_random.status_code == 200
    assert "Turntable Manual" in exhausted_random.text
    assert "disabled" in exhausted_random.text
    assert "HX-Trigger" not in exhausted_random.headers
