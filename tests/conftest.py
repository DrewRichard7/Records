from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Point default DB/uploads to a scratch directory before importing records.db
# so pytest never touches a developer's local ./records.db or ./uploads.
_BOOTSTRAP_DIR = tempfile.TemporaryDirectory(prefix="records-pytest-")
os.environ["RECORDS_DB_PATH"] = str(Path(_BOOTSTRAP_DIR.name) / "bootstrap.db")
os.environ["RECORDS_UPLOAD_DIR"] = str(Path(_BOOTSTRAP_DIR.name) / "uploads")
os.environ.pop("RECORDS_PASSWORD_HASH", None)
os.environ.pop("RECORDS_SESSION_SECRET", None)
os.environ.pop("RECORDS_RECOVERY_EMAIL", None)
os.environ.pop("RECORDS_SMTP_HOST", None)
os.environ.pop("RECORDS_PUBLIC_URL", None)

from records import auth, db, main  # noqa: E402


TEST_PASSWORD = "correct-horse-battery"
TEST_SECRET = "test-session-secret-key"


@pytest.fixture(scope="session")
def test_password() -> str:
    return TEST_PASSWORD


@pytest.fixture(scope="session")
def test_secret() -> str:
    return TEST_SECRET


@pytest.fixture(scope="session")
def test_password_hash() -> str:
    return auth.hash_password(TEST_PASSWORD)


@pytest.fixture
def make_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, test_password_hash: str):
    """Build an isolated TestClient backed by a fresh SQLite DB in tmp_path."""
    engines = []
    clients = []

    def _factory(
        *,
        auth_enabled: bool = True,
        password_hash: str | None = None,
        session_secret: str = TEST_SECRET,
        recovery_email: str = "",
        smtp_host: str = "",
        smtp_from_email: str = "",
        public_url: str = "",
        client_host: str = "testclient",
        clock=None,
    ) -> TestClient:
        db_path = tmp_path / f"records-{len(engines)}.db"
        upload_dir = tmp_path / f"uploads-{len(engines)}"
        upload_dir.mkdir(parents=True, exist_ok=True)
        engine = db.build_engine(db_path)
        engines.append(engine)

        monkeypatch.setattr(db, "DB_PATH", db_path)
        monkeypatch.setattr(db, "UPLOAD_DIR", upload_dir)
        monkeypatch.setattr(db, "engine", engine)
        monkeypatch.setattr(main, "DB_PATH", db_path)
        monkeypatch.setattr(main, "UPLOAD_DIR", upload_dir)

        effective_hash = (password_hash if password_hash is not None else test_password_hash) if auth_enabled else ""
        monkeypatch.setattr(main, "PASSWORD_HASH", effective_hash)
        monkeypatch.setattr(main, "SESSION_SECRET", session_secret)
        monkeypatch.setattr(main, "RECOVERY_EMAIL", recovery_email.strip().lower())
        monkeypatch.setattr(main, "SMTP_HOST", smtp_host)
        monkeypatch.setattr(main, "SMTP_FROM_EMAIL", smtp_from_email or recovery_email.strip().lower())
        monkeypatch.setattr(main, "PUBLIC_URL", public_url.rstrip("/"))
        limiter = auth.AuthRateLimiter(clock=clock) if clock is not None else auth.AuthRateLimiter()
        monkeypatch.setattr(main, "rate_limiter", limiter)
        monkeypatch.setattr(main, "_cached_password_hash", None)

        client = TestClient(main.app, client=(client_host, 50000))
        client.__enter__()
        clients.append(client)
        return client

    yield _factory

    for client in reversed(clients):
        client.__exit__(None, None, None)
    for engine in engines:
        engine.dispose()
