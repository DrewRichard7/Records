from __future__ import annotations

from contextlib import contextmanager
import threading

import pytest
from sqlalchemy import event

from records import db, integrations, repo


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


def _seed_multi_category_entries(count_per_category: int = 4) -> list[int]:
    with db.get_session() as session:
        cat_ids: list[int] = []
        for idx in range(4):
            cat = repo.create_category(session, name=f"Shelf {idx}")
            assert cat.id is not None
            cat_ids.append(cat.id)
            for item_idx in range(count_per_category):
                repo.create_entry(
                    session,
                    category_id=cat.id,
                    title=f"Item {idx}-{item_idx}",
                    creator=f"Creator {item_idx}",
                    tags=f"tag{idx}, shared",
                )
        return cat_ids


# --- E1: Password hash cached in memory (no per-request appsetting query) ---


def test_auth_middleware_does_not_query_appsetting_per_request(make_client, test_password: str) -> None:
    client = make_client(auth_enabled=True)
    login_resp = client.post("/login", data={"password": test_password, "next": "/"}, follow_redirects=False)
    assert login_resp.status_code == 303

    with record_sql_queries() as queries:
        assert client.get("/search?q=Item", headers={"HX-Request": "true"}).status_code == 200
        assert client.get("/categories").status_code == 200

    assert not any("appsetting" in q.lower() for q in queries), queries


# --- E2: SQL LIMIT on search picker (+ exact tag filter compatibility) ---


def test_search_picker_applies_sql_limit_and_tag_limit_stays_accurate(make_client) -> None:
    client = make_client(auth_enabled=False)
    cat_ids = _seed_multi_category_entries(count_per_category=4)  # 16 matching "Item"

    with record_sql_queries() as queries:
        resp = client.get("/search?picker=true&q=Item", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert resp.text.count("picker-row") == 8
    assert len(queries) == 1
    assert "LIMIT" in queries[0].upper()

    # Exact whole-tag filtering still returns up to `limit` matches even if many substring non-matches sort first.
    with db.get_session() as session:
        for i in range(10):
            repo.create_entry(session, category_id=cat_ids[0], title=f"AA Substring {i}", creator="", tags="rockabilly")
        repo.create_entry(session, category_id=cat_ids[0], title="ZZ Exact Rock 1", creator="", tags="rock")
        repo.create_entry(session, category_id=cat_ids[0], title="ZZ Exact Rock 2", creator="", tags="rock, indie")
        repo.create_entry(session, category_id=cat_ids[0], title="ZZ Exact Rock 3", creator="", tags="rock")
        matched = repo.list_entries(session, tag="rock", limit=2)
    assert [entry.title for entry in matched] == ["ZZ Exact Rock 1", "ZZ Exact Rock 2"]


# --- E3 & E5: HTMX partials skip dropdown queries & eager-load entry.category ---


def test_htmx_partials_skip_dropdown_queries_and_eager_load_categories(make_client) -> None:
    client = make_client(auth_enabled=False)
    cat_ids = _seed_multi_category_entries(count_per_category=2)

    # HTMX search fragment: single JOIN query with contains_eager (no dropdown or category lazy-load queries).
    with record_sql_queries() as search_queries:
        resp = client.get("/search?q=Item", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert "Shelf 0" in resp.text and "Shelf 3" in resp.text
    assert len(search_queries) == 1, search_queries

    # HTMX category detail fragment: category lookup + single entries query (no distinct_creators/distinct_tags).
    with record_sql_queries() as cat_queries:
        resp = client.get(f"/categories/{cat_ids[0]}", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    assert "Item 0-0" in resp.text
    assert len(cat_queries) == 2, cat_queries

    # Home page: calm overview runs only two scalar count queries (no GROUP BY or category hydration).
    with record_sql_queries() as home_queries:
        resp = client.get("/")
    assert resp.status_code == 200
    assert len(home_queries) == 2, home_queries
    assert all("COUNT(" in q.upper() for q in home_queries), home_queries
    assert not any("GROUP BY" in q.upper() for q in home_queries), home_queries

    # Empty-query search picker exercises recent_entries() with selectinload (no N+1 per category).
    with record_sql_queries() as picker_queries:
        resp = client.get("/search?picker=true", headers={"HX-Request": "true"})
    assert resp.status_code == 200
    category_selects = [q for q in picker_queries if "FROM category" in q and "COUNT(" not in q.upper()]
    assert len(category_selects) == 1, category_selects
    assert "IN (" in category_selects[0].upper()


# --- E4: Stats scans tags once and counts distinct creators in SQL ---


def test_stats_scans_tags_once_and_counts_distinct_creators_in_sql(make_client) -> None:
    client = make_client(auth_enabled=False)
    _seed_multi_category_entries(count_per_category=3)

    with record_sql_queries() as queries:
        resp = client.get("/stats")
    assert resp.status_code == 200

    tag_scans = [q for q in queries if "SELECT entry.tags" in q]
    assert len(tag_scans) == 1, tag_scans
    assert any("COUNT(DISTINCT" in q.upper() for q in queries), queries


# --- E7: Book lookup runs Google Books and Open Library concurrently ---


def test_lookup_book_queries_providers_concurrently(monkeypatch: pytest.MonkeyPatch) -> None:
    barrier = threading.Barrier(2, timeout=2.0)

    def _fake_google(query: str) -> list[integrations.LookupCandidate]:
        barrier.wait()
        return [
            integrations.LookupCandidate(
                title="Dune",
                creator="Frank Herbert",
                source_url="https://books.google.example/dune",
                image_url="https://books.google.example/dune.jpg",
                provider="Google Books",
            )
        ]

    def _fake_open_library(title: str, creator: str) -> list[integrations.LookupCandidate]:
        barrier.wait()
        return [
            integrations.LookupCandidate(
                title="Dune Messiah",
                creator="Frank Herbert",
                source_url="https://openlibrary.org/works/OL1W",
                image_url="https://covers.openlibrary.org/b/id/1-L.jpg",
                provider="Open Library",
            )
        ]

    monkeypatch.setattr(integrations, "google_book_candidates", _fake_google)
    monkeypatch.setattr(integrations, "open_library_candidates", _fake_open_library)

    results = integrations.lookup_book("Dune", "Frank Herbert")
    providers = [item.provider for item in results]
    assert "Google Books" in providers
    assert "Open Library" in providers
    assert providers.index("Google Books") < providers.index("Open Library")
