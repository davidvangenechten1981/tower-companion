"""Login, session and CSRF helpers."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time

import bcrypt
from fastapi import Request


class LoginRequired(Exception):
    pass


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode()[:72], bcrypt.gensalt()).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode()[:72], hashed.encode())
    except ValueError:
        return False


def csrf_token(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return str(token)


def csrf_valid(request: Request, submitted: str | None) -> bool:
    expected = request.session.get("csrf")
    return bool(expected and submitted and hmac.compare_digest(str(expected), submitted))


def require_login(request: Request) -> None:
    if not request.session.get("user"):
        raise LoginRequired


class LoginLimiter:
    """5 failed attempts -> blocked for 5 minutes (in memory, per client address)."""

    def __init__(self, max_fails: int = 5, block_seconds: int = 300) -> None:
        self.max_fails = max_fails
        self.block_seconds = block_seconds
        self._fails: dict[str, int] = {}
        self._blocked_until: dict[str, float] = {}

    def blocked(self, key: str) -> bool:
        until = self._blocked_until.get(key)
        if until and until > time.monotonic():
            return True
        if until:
            self._blocked_until.pop(key, None)
            self._fails.pop(key, None)
        return False

    def fail(self, key: str) -> None:
        self._fails[key] = self._fails.get(key, 0) + 1
        if self._fails[key] >= self.max_fails:
            self._blocked_until[key] = time.monotonic() + self.block_seconds

    def success(self, key: str) -> None:
        self._fails.pop(key, None)
        self._blocked_until.pop(key, None)


# ---- TOTP (RFC 6238, SHA-1, 6 digits, 30 s) ----
def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def totp_code(secret: str, at: float | None = None) -> str:
    return _hotp(secret, int((at if at is not None else time.time()) // 30))


def verify_totp(secret: str, code: str, at: float | None = None, window: int = 1) -> bool:
    code = code.strip().replace(" ", "")
    if not (code.isdigit() and len(code) == 6):
        return False
    counter = int((at if at is not None else time.time()) // 30)
    return any(hmac.compare_digest(_hotp(secret, counter + d), code) for d in range(-window, window + 1))


def totp_uri(secret: str, account: str) -> str:
    return f"otpauth://totp/Companion:{account}?secret={secret}&issuer=Companion"
