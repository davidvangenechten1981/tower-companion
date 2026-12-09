"""Login, session and CSRF helpers."""

from __future__ import annotations

import hmac
import secrets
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
