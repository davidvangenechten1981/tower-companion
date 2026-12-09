"""Logging with a privacy filter that masks sensitive values."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable

SENSITIVE_KEYS = (
    "title",
    "performers?",
    "studio\\w*",
    "path",
    "filename",
    "file_?name",
    "folder\\w*",
    "api[_-]?key",
    "apikey",
    "x-api-key",
    "token",
    "password",
    "secret",
    "authorization",
)
_KEY_ALT = "|".join(SENSITIVE_KEYS)
# key=value, key: value, "key": "value", 'key': 'value'
_KV_RE = re.compile(
    rf"""(?P<k>["']?(?:{_KEY_ALT})["']?)(?P<sep>\s*[=:]\s*)"""
    r"""(?P<v>"[^"]*"|'[^']*'|\[[^\]]*\]|[^\s,;}]+)""",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_PATH_RE = re.compile(r"(?<![\w:])(?:/[^\s/'\",;]+){2,}")
_WINPATH_RE = re.compile(r"\b[A-Za-z]:\\[^\s'\",;]+")
MASK = "***"


class PrivacyFilter(logging.Filter):
    """Masks known sensitive fields, registered secrets and filesystem paths."""

    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s and len(s) >= 4]

    def set_secrets(self, secrets: Iterable[str]) -> None:
        self._secrets = [s for s in secrets if s and len(s) >= 4]

    def scrub(self, text: str) -> str:
        for s in self._secrets:
            text = text.replace(s, MASK)
        text = _BEARER_RE.sub(lambda m: f"{m.group(1)} {MASK}", text)
        text = _KV_RE.sub(lambda m: f"{m.group('k')}{m.group('sep')}{MASK}", text)
        text = _WINPATH_RE.sub(MASK, text)
        text = _PATH_RE.sub(MASK, text)
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = self.scrub(message)
        record.args = None
        if record.exc_info:
            # Exception text may contain sensitive data; keep only the type.
            etype = record.exc_info[0]
            record.msg = f"{record.msg} [{etype.__name__ if etype else 'error'}]"
            record.exc_info = None
            record.exc_text = None
        return True


_filter = PrivacyFilter()


def setup_logging(level: str = "INFO", secrets: Iterable[str] = ()) -> None:
    _filter.set_secrets(secrets)
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(_filter)
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    # httpx logs full URLs (may contain tokens); keep it quiet.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
