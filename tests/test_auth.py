from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import threading
import time
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.requests import Request

from records import auth, main


# --- S3 & S8: Token signing, password fingerprint, and malformed cookies ---


def test_session_token_bound_to_password_hash(test_secret: str, test_password_hash: str) -> None:
    other_hash = auth.hash_password("another-password")
    token = auth.create_session_token(test_secret, test_password_hash)

    assert auth.session_token_is_valid(token, test_secret, test_password_hash) is True
    assert auth.session_token_is_valid(token, test_secret, other_hash) is False
    assert auth.session_token_is_valid(token, "wrong-secret", test_password_hash) is False


def test_legacy_token_without_fingerprint_is_rejected(test_secret: str, test_password_hash: str) -> None:
    legacy_payload = {"authenticated": True, "expires_at": int(time.time()) + 3600}
    legacy_token = auth._sign_payload(legacy_payload, test_secret)
    assert auth.session_token_is_valid(legacy_token, test_secret, test_password_hash) is False

    legacy_reset = auth._sign_payload(
        {"purpose": "password_reset", "email": "owner@example.com", "expires_at": int(time.time()) + 1800},
        test_secret,
    )
    assert auth.password_reset_token_is_valid(legacy_reset, test_secret, "owner@example.com", test_password_hash) is False


def test_reset_token_bound_to_password_hash(test_secret: str, test_password_hash: str) -> None:
    other_hash = auth.hash_password("different-password")
    token = auth.create_password_reset_token(test_secret, "owner@example.com", test_password_hash)

    assert auth.password_reset_token_is_valid(token, test_secret, "owner@example.com", test_password_hash) is True
    assert auth.password_reset_token_is_valid(token, test_secret, "other@example.com", test_password_hash) is False
    assert auth.password_reset_token_is_valid(token, test_secret, "owner@example.com", other_hash) is False


def test_malformed_and_non_ascii_tokens_return_false(
    test_secret: str, test_password_hash: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail_json_loads(*_args, **_kwargs):
        raise AssertionError("json.loads must not run before signature verification")

    monkeypatch.setattr(auth.json, "loads", _fail_json_loads)

    for bad_token in [
        None,
        "",
        "not-a-token",
        "éééé.sig",
        "payload.éééé",
        "☃.☃",
        "not_base64!!!.also_bad!!!",
        "e30.invalid_sig",
    ]:
        assert auth.session_token_is_valid(bad_token, test_secret, test_password_hash) is False


def test_non_dict_signed_payload_is_rejected(test_secret: str, test_password_hash: str) -> None:
    encoded = auth._b64encode(json.dumps(["not", "a", "dict"]).encode("utf-8"))
    sig = auth._b64encode(
        auth.hmac.new(test_secret.encode("utf-8"), encoded.encode("ascii"), auth.hashlib.sha256).digest()
    )
    assert auth.session_token_is_valid(f"{encoded}.{sig}", test_secret, test_password_hash) is False


def test_non_ascii_session_cookie_redirects_instead_of_500(make_client) -> None:
    client = make_client()
    raw_cookie = f"{main.SESSION_COOKIE_NAME}=caf\u00e9.bad".encode("latin-1")
    response = client.get("/", headers=[(b"cookie", raw_cookie)], follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/login")


def test_password_reset_revokes_existing_sessions_and_invalidates_link(
    make_client, test_password: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent_urls: list[str] = []
    monkeypatch.setattr(main, "send_password_reset_email", lambda _to, url: sent_urls.append(url))

    client = make_client(
        recovery_email="owner@example.com",
        smtp_host="smtp.example.com",
        public_url="https://records.example.ts.net",
    )

    # Log in to obtain an existing session cookie.
    login_resp = client.post("/login", data={"password": test_password, "next": "/"}, follow_redirects=False)
    assert login_resp.status_code == 303
    old_cookie = login_resp.cookies[main.SESSION_COOKIE_NAME]
    assert client.get("/", follow_redirects=False).status_code == 200

    # Request a password reset link.
    forgot_resp = client.post("/forgot-password", data={"email": "owner@example.com"})
    assert forgot_resp.status_code == 200
    assert len(sent_urls) == 1
    parsed = urlparse(sent_urls[0])
    assert f"{parsed.scheme}://{parsed.netloc}" == "https://records.example.ts.net"
    reset_token = parse_qs(parsed.query)["token"][0]

    # Reset link works before use.
    assert client.get(f"/reset-password?token={reset_token}").status_code == 200

    # Perform the password reset.
    reset_resp = client.post(
        "/reset-password",
        data={
            "token": reset_token,
            "password": "new-strong-password",
            "confirm_password": "new-strong-password",
        },
        follow_redirects=False,
    )
    assert reset_resp.status_code == 303
    new_cookie = reset_resp.cookies[main.SESSION_COOKIE_NAME]
    assert new_cookie != old_cookie

    # New session works; old session is revoked.
    assert client.get("/", follow_redirects=False).status_code == 200
    client.cookies.clear()
    client.cookies.set(main.SESSION_COOKIE_NAME, old_cookie)
    revoked_resp = client.get("/", follow_redirects=False)
    assert revoked_resp.status_code == 303
    assert revoked_resp.headers["location"].startswith("/login")

    # Reset link cannot be reused (GET or POST).
    assert client.get(f"/reset-password?token={reset_token}").status_code == 400
    reuse_resp = client.post(
        "/reset-password",
        data={
            "token": reset_token,
            "password": "another-password",
            "confirm_password": "another-password",
        },
        follow_redirects=False,
    )
    assert reuse_resp.status_code == 400


# --- S4: Rate limiting on /login and /forgot-password ---


def test_login_rate_limit_blocks_after_five_failures_and_expires(
    make_client, test_password: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    client = make_client(client_host="127.0.0.1", clock=lambda: now[0])

    for _ in range(5):
        resp = client.post(
            "/login",
            data={"password": "wrong", "next": "/"},
            headers={"Tailscale-User-Login": "alice@example.com"},
            follow_redirects=False,
        )
        assert resp.status_code == 401

    # 6th attempt is blocked with 429 before running PBKDF2 verify_password.
    def _must_not_verify(*_args, **_kwargs):
        raise AssertionError("verify_password should not run when rate-limited")

    with monkeypatch.context() as mp:
        mp.setattr(main, "verify_password", _must_not_verify)
        blocked = client.post(
            "/login",
            data={"password": test_password, "next": "/"},
            headers={"Tailscale-User-Login": "alice@example.com"},
            follow_redirects=False,
        )
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1

    # From loopback (Tailscale Serve), a distinct Tailscale-User-Login is tracked separately.
    other_user = client.post(
        "/login",
        data={"password": test_password, "next": "/"},
        headers={"Tailscale-User-Login": "bob@example.com"},
        follow_redirects=False,
    )
    assert other_user.status_code == 303

    # Advancing past the 15-minute window lifts the block.
    now[0] += auth.LOGIN_RATE_LIMIT_WINDOW_SECONDS + 1
    recovered = client.post(
        "/login",
        data={"password": test_password, "next": "/"},
        headers={"Tailscale-User-Login": "alice@example.com"},
        follow_redirects=False,
    )
    assert recovered.status_code == 303


def test_login_rate_limit_ignores_tailscale_header_from_non_loopback(make_client) -> None:
    client = make_client(client_host="192.168.1.50")

    for i in range(5):
        resp = client.post(
            "/login",
            data={"password": "wrong", "next": "/"},
            headers={"Tailscale-User-Login": f"spoofed-{i}@example.com"},
            follow_redirects=False,
        )
        assert resp.status_code == 401

    blocked = client.post(
        "/login",
        data={"password": "wrong", "next": "/"},
        headers={"Tailscale-User-Login": "spoofed-new@example.com"},
        follow_redirects=False,
    )
    assert blocked.status_code == 429


def test_concurrent_login_burst_caps_in_flight_verifications() -> None:
    limiter = auth.AuthRateLimiter(max_login_failures=5)
    barrier = threading.Barrier(8)
    entered = threading.Event()
    release = threading.Event()
    in_flight_count = 0
    count_lock = threading.Lock()

    def _worker() -> int | None:
        nonlocal in_flight_count
        barrier.wait()
        retry_after = limiter.acquire_login_attempt("ip:127.0.0.1")
        if retry_after is not None:
            return retry_after
        with count_lock:
            in_flight_count += 1
            if in_flight_count == 5:
                entered.set()
        release.wait(timeout=2)
        limiter.complete_login_attempt("ip:127.0.0.1", succeeded=False)
        return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_worker) for _ in range(8)]
        assert entered.wait(timeout=2)
        release.set()
        results = [f.result() for f in futures]

    assert results.count(None) == 5
    assert sum(1 for r in results if r is not None) == 3


def test_forgot_password_rate_limit_sends_once_per_window(
    make_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [2000.0]
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(main, "send_password_reset_email", lambda to, url: sent.append((to, url)))

    client = make_client(
        recovery_email="owner@example.com",
        smtp_host="smtp.example.com",
        public_url="https://records.example.ts.net",
        clock=lambda: now[0],
    )

    # Non-matching address shows generic confirmation and does not consume cooldown.
    resp_wrong = client.post("/forgot-password", data={"email": "someone@example.com"})
    assert resp_wrong.status_code == 200
    assert "reset link has been sent" in resp_wrong.text
    assert len(sent) == 0

    # First matching request sends one email.
    resp1 = client.post("/forgot-password", data={"email": "owner@example.com"})
    assert resp1.status_code == 200
    assert "reset link has been sent" in resp1.text
    assert len(sent) == 1

    # Second request within 5 minutes still shows generic page but sends no email.
    now[0] += 60
    resp2 = client.post("/forgot-password", data={"email": "owner@example.com"})
    assert resp2.status_code == 200
    assert "reset link has been sent" in resp2.text
    assert len(sent) == 1

    # After 5 minutes, another email can be sent.
    now[0] += auth.FORGOT_PASSWORD_COOLDOWN_SECONDS
    resp3 = client.post("/forgot-password", data={"email": "owner@example.com"})
    assert resp3.status_code == 200
    assert len(sent) == 2


def test_concurrent_password_reset_burst_reserves_single_slot() -> None:
    limiter = auth.AuthRateLimiter()
    barrier = threading.Barrier(6)

    def _worker() -> float | None:
        barrier.wait()
        return limiter.acquire_password_reset_slot()

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = [f.result() for f in [pool.submit(_worker) for _ in range(6)]]

    acquired = [slot for slot in results if slot is not None]
    assert len(acquired) == 1
    # Releasing on SMTP error allows a retry.
    limiter.release_password_reset_slot(acquired[0])
    assert limiter.acquire_password_reset_slot() is not None


# --- S5: PUBLIC_URL required for password reset (never trust Host header) ---


def test_password_reset_requires_public_url_and_ignores_host_header(
    make_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    monkeypatch.setattr(main, "send_password_reset_email", lambda _to, url: sent.append(url))

    # Without PUBLIC_URL, password reset is treated as unconfigured even with a Host header.
    client_no_url = make_client(
        recovery_email="owner@example.com",
        smtp_host="smtp.example.com",
        public_url="",
    )
    assert main.recovery_email_is_configured() is False
    resp = client_no_url.post(
        "/forgot-password",
        data={"email": "owner@example.com"},
        headers={"Host": "evil.example"},
    )
    assert resp.status_code == 400
    assert sent == []
    with pytest.raises(RuntimeError):
        main.absolute_url("/reset-password")

    # With PUBLIC_URL set, spoofed Host header is ignored.
    client_with_url = make_client(
        recovery_email="owner@example.com",
        smtp_host="smtp.example.com",
        public_url="https://records.example.ts.net/",
    )
    resp = client_with_url.post(
        "/forgot-password",
        data={"email": "owner@example.com"},
        headers={"Host": "evil.example"},
    )
    assert resp.status_code == 200
    assert len(sent) == 1
    assert sent[0].startswith("https://records.example.ts.net/reset-password?token=")
    assert "evil.example" not in sent[0]


# --- S9: Auth middleware uses request.scope["path"] ---


def test_auth_middleware_uses_scope_path_and_preserves_query(make_client) -> None:
    client = make_client()

    # Protected route with query string redirects to /login with encoded next.
    resp = client.get("/search?q=jazz", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login?next=%2Fsearch%3Fq%3Djazz"

    # Public routes stay accessible without a session.
    assert client.get("/login", follow_redirects=False).status_code == 200
    assert client.get("/forgot-password", follow_redirects=False).status_code == 200
    assert client.get("/static/js/records.js", follow_redirects=False).status_code == 200


def test_auth_middleware_reads_scope_path_not_url_path(make_client) -> None:
    make_client()

    class _ExplodingUrlRequest(Request):
        @property
        def url(self):
            raise AssertionError("require_login must read request.scope['path'], not request.url.path")

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/stats",
        "raw_path": b"/stats",
        "query_string": b"tab=1",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
    }

    async def _call_next(_request):
        raise AssertionError("unauthenticated request should not reach route")

    response = asyncio.run(main.require_login(_ExplodingUrlRequest(scope), _call_next))
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=%2Fstats%3Ftab%3D1"
