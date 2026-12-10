from __future__ import annotations

import re

import pytest

from records import db, main, models, repo


def _default_category_id() -> int:
    with db.get_session() as session:
        categories = repo.list_categories(session)
        assert categories
        assert categories[0].id is not None
        return categories[0].id


# --- S1: URL scheme validation and safe rendering ---


@pytest.mark.parametrize(
    "bad_url",
    [
        "javascript:alert(document.cookie)",
        "  JaVaScRiPt:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "//evil.example/path",
        "http:///missing-host",
        "ftp://example.com/file",
        "https://example.com/bad\nurl",
    ],
)
def test_create_entry_rejects_non_http_urls(make_client, bad_url: str) -> None:
    client = make_client(auth_enabled=False)
    category_id = _default_category_id()

    resp_source = client.post(
        "/entries",
        data={"category_id": str(category_id), "title": "Bad Source", "source_url": bad_url},
        follow_redirects=False,
    )
    assert resp_source.status_code == 400

    resp_image = client.post(
        "/entries",
        data={"category_id": str(category_id), "title": "Bad Image", "image_url": bad_url},
        follow_redirects=False,
    )
    assert resp_image.status_code == 400


def test_create_and_update_entry_accepts_http_https_and_rejects_bad_update(make_client) -> None:
    client = make_client(auth_enabled=False)
    category_id = _default_category_id()

    create_resp = client.post(
        "/entries",
        data={
            "category_id": str(category_id),
            "title": "Valid Entry",
            "source_url": "https://example.com/album",
            "image_url": "https://example.com/cover.jpg",
        },
        follow_redirects=False,
    )
    assert create_resp.status_code == 303
    entry_url = create_resp.headers["location"]

    detail = client.get(entry_url)
    assert detail.status_code == 200
    assert '<a href="https://example.com/album">' in detail.text
    assert '<img class="entry-image" src="https://example.com/cover.jpg"' in detail.text

    # Updating with javascript: URL returns 400 and preserves prior values.
    bad_update = client.post(
        entry_url,
        data={
            "category_id": str(category_id),
            "title": "Valid Entry",
            "source_url": "javascript:alert(1)",
        },
        follow_redirects=False,
    )
    assert bad_update.status_code == 400

    # Updating with empty URLs succeeds.
    clear_update = client.post(
        entry_url,
        data={
            "category_id": str(category_id),
            "title": "Valid Entry",
            "source_url": "",
            "image_url": "",
        },
        follow_redirects=False,
    )
    assert clear_update.status_code == 303


def test_legacy_javascript_urls_do_not_render_as_links_or_images(make_client) -> None:
    client = make_client(auth_enabled=False)
    category_id = _default_category_id()

    # Simulate a legacy row inserted before validation existed.
    with db.get_session() as session:
        legacy = models.Entry(
            category_id=category_id,
            title="Legacy Entry",
            source_url="javascript:alert(document.cookie)",
            image_url="javascript:alert(2)",
        )
        session.add(legacy)
        session.commit()
        session.refresh(legacy)
        entry_id = legacy.id

    detail = client.get(f"/entries/{entry_id}")
    assert detail.status_code == 200
    assert 'href="javascript:' not in detail.text
    assert 'src="javascript:' not in detail.text


# --- S6: Local htmx and external theme bootstrap script ---


def test_pages_serve_local_htmx_without_inline_scripts_or_unpkg(make_client) -> None:
    client = make_client(auth_enabled=False)

    for path in ["/", "/categories", "/stats", "/search", "/entries/new", "/login"]:
        resp = client.get(path)
        assert resp.status_code == 200
        assert "unpkg.com" not in resp.text
        assert "/static/js/htmx.min.js" in resp.text
        assert "/static/js/theme-init.js" in resp.text
        # Every <script> tag must load an external src (no inline scripts for CSP script-src 'self').
        for tag in re.findall(r"<script\b[^>]*>", resp.text, flags=re.IGNORECASE):
            assert "src=" in tag, f"Inline script found on {path}: {tag}"

    htmx_resp = client.get("/static/js/htmx.min.js")
    assert htmx_resp.status_code == 200
    assert "htmx" in htmx_resp.text

    theme_resp = client.get("/static/js/theme-init.js")
    assert theme_resp.status_code == 200
    assert "records-theme" in theme_resp.text


# --- S7: Security headers and upload magic-byte checks ---


def test_security_headers_present_on_pages_static_and_auth_redirects(make_client) -> None:
    client_auth = make_client(auth_enabled=True)
    redirect_resp = client_auth.get("/", follow_redirects=False)
    assert redirect_resp.status_code == 303
    for header, expected in main.SECURITY_HEADERS.items():
        assert redirect_resp.headers.get(header) == expected

    client_open = make_client(auth_enabled=False)
    for path in ["/", "/stats", "/categories", "/search", "/static/js/records.js"]:
        resp = client_open.get(path)
        assert resp.status_code == 200
        for header, expected in main.SECURITY_HEADERS.items():
            assert resp.headers.get(header) == expected


def test_upload_magic_bytes_validation_and_nosniff_on_document(make_client) -> None:
    client = make_client(auth_enabled=False)
    category_id = _default_category_id()

    # HTML disguised as image/png must be rejected and leave no file behind.
    spoofed = client.post(
        "/entries",
        data={"category_id": str(category_id), "title": "Spoofed Upload"},
        files={"document": ("evil.png", b"<html><script>alert(1)</script></html>", "image/png")},
        follow_redirects=False,
    )
    assert spoofed.status_code == 400
    assert list(db.UPLOAD_DIR.iterdir()) == []

    # Valid PNG bytes succeed and /document response carries security headers.
    valid_png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    created = client.post(
        "/entries",
        data={"category_id": str(category_id), "title": "Valid Upload"},
        files={"document": ("cover.png", valid_png, "image/png")},
        follow_redirects=False,
    )
    assert created.status_code == 303
    doc_resp = client.get(f"{created.headers['location']}/document")
    assert doc_resp.status_code == 200
    assert doc_resp.content == valid_png
    assert doc_resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert doc_resp.headers.get("Content-Security-Policy") == main.SECURITY_HEADERS["Content-Security-Policy"]
