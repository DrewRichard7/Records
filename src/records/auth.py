"""Password hashing helpers for Records authentication."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sys
import time


ALGORITHM = "pbkdf2_sha256"
ITERATIONS = 600_000
SALT_BYTES = 16
SESSION_MAX_AGE_SECONDS = 60 * 60 * 24 * 30
PASSWORD_RESET_MAX_AGE_SECONDS = 60 * 30


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
    return f"{ALGORITHM}${ITERATIONS}${_b64encode(salt)}${_b64encode(digest)}"


def verify_password(password: str, encoded_hash: str) -> bool:
    try:
        algorithm, iterations, encoded_salt, encoded_digest = encoded_hash.split("$", 3)
        if algorithm != ALGORITHM:
            return False
        salt = _b64decode(encoded_salt)
        expected = _b64decode(encoded_digest)
        actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def _password_fingerprint(secret: str, password_hash: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), password_hash.encode("utf-8"), hashlib.sha256).digest()
    return _b64encode(digest)[:16]


def _sign_payload(payload: dict, secret: str) -> str:
    encoded_payload = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"), encoded_payload.encode("ascii"), hashlib.sha256).digest()
    return f"{encoded_payload}.{_b64encode(signature)}"


def create_session_token(
    secret: str,
    password_hash: str,
    max_age: int = SESSION_MAX_AGE_SECONDS,
) -> str:
    payload = {
        "authenticated": True,
        "expires_at": int(time.time()) + max_age,
        "pw": _password_fingerprint(secret, password_hash),
    }
    return _sign_payload(payload, secret)


def _read_signed_payload(token: str | None, secret: str) -> dict | None:
    if not token or "." not in token:
        return None
    encoded_payload, encoded_signature = token.split(".", 1)
    try:
        expected_signature = hmac.new(
            secret.encode("utf-8"),
            encoded_payload.encode("ascii"),
            hashlib.sha256,
        ).digest()
        actual_signature = _b64decode(encoded_signature)
    except (ValueError, TypeError):
        return None
    if not hmac.compare_digest(actual_signature, expected_signature):
        return None
    try:
        payload = json.loads(_b64decode(encoded_payload))
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        expires_at = int(payload.get("expires_at", 0))
    except (ValueError, TypeError):
        return None
    if expires_at < int(time.time()):
        return None
    return payload


def _fingerprint_matches(payload: dict, secret: str, password_hash: str) -> bool:
    token_fp = payload.get("pw")
    if not isinstance(token_fp, str):
        return False
    return hmac.compare_digest(token_fp, _password_fingerprint(secret, password_hash))


def session_token_is_valid(token: str | None, secret: str, password_hash: str) -> bool:
    payload = _read_signed_payload(token, secret)
    return bool(payload and payload.get("authenticated") and _fingerprint_matches(payload, secret, password_hash))


def create_password_reset_token(
    secret: str,
    email: str,
    password_hash: str,
    max_age: int = PASSWORD_RESET_MAX_AGE_SECONDS,
) -> str:
    payload = {
        "purpose": "password_reset",
        "email": email,
        "expires_at": int(time.time()) + max_age,
        "nonce": secrets.token_urlsafe(12),
        "pw": _password_fingerprint(secret, password_hash),
    }
    return _sign_payload(payload, secret)


def password_reset_token_is_valid(
    token: str | None,
    secret: str,
    email: str,
    password_hash: str,
) -> bool:
    payload = _read_signed_payload(token, secret)
    return bool(
        payload
        and payload.get("purpose") == "password_reset"
        and payload.get("email") == email
        and _fingerprint_matches(payload, secret, password_hash)
    )


def main() -> None:
    if len(sys.argv) != 2 or not sys.argv[1]:
        print("Usage: python -m records.auth '<password>'", file=sys.stderr)
        raise SystemExit(2)
    print(hash_password(sys.argv[1]))


if __name__ == "__main__":
    main()
