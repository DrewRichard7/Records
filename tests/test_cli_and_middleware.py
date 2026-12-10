from __future__ import annotations

import pytest
import uvicorn

from records import main


# --- S10: Dev entry point defaults to 127.0.0.1 and warns on unauthenticated 0.0.0.0 ---


def test_parse_cli_args_host_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RECORDS_HOST", raising=False)
    assert main.parse_cli_args([]).host == "127.0.0.1"

    # Empty/whitespace RECORDS_HOST or --host must fall back to 127.0.0.1 (never "" which binds all interfaces).
    monkeypatch.setenv("RECORDS_HOST", "  ")
    assert main.parse_cli_args([]).host == "127.0.0.1"
    assert main.parse_cli_args(["--host", ""]).host == "127.0.0.1"

    monkeypatch.setenv("RECORDS_HOST", "0.0.0.0")
    assert main.parse_cli_args([]).host == "0.0.0.0"
    assert main.parse_cli_args(["--host", "127.0.0.1"]).host == "127.0.0.1"


def test_main_warns_only_when_binding_all_interfaces_without_auth(
    make_client,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[tuple[str, int]] = []
    monkeypatch.setattr(uvicorn, "run", lambda _app, host, port, reload: calls.append((host, port)))
    monkeypatch.delenv("RECORDS_HOST", raising=False)

    # Default loopback without auth -> no warning.
    make_client(auth_enabled=False)
    main.main([])
    assert calls[-1] == ("127.0.0.1", 8000)
    assert capsys.readouterr().err == ""

    # 0.0.0.0 without auth -> warning on stderr.
    main.main(["--host", "0.0.0.0"])
    assert calls[-1] == ("0.0.0.0", 8000)
    assert "WARNING:" in capsys.readouterr().err

    # 0.0.0.0 with auth enabled -> no warning.
    make_client(auth_enabled=True)
    main.main(["--host", "0.0.0.0"])
    assert calls[-1] == ("0.0.0.0", 8000)
    assert capsys.readouterr().err == ""


# --- E9: GZipMiddleware preserves security headers ---


def test_gzip_compresses_html_and_css_with_security_headers(make_client) -> None:
    client = make_client(auth_enabled=False)

    for path in ["/", "/static/css/records.css"]:
        resp = client.get(path, headers={"Accept-Encoding": "gzip"})
        assert resp.status_code == 200
        assert resp.headers.get("Content-Encoding") == "gzip"
        for header, expected in main.SECURITY_HEADERS.items():
            assert resp.headers.get(header) == expected
