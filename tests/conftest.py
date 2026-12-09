from __future__ import annotations

import json
import pathlib
from collections.abc import Iterator
from typing import Any

import bcrypt
import pytest

from companion.config import Settings
from companion.context import Context
from companion.db import Database

FIXTURES = pathlib.Path(__file__).parent / "fixtures"
W = "http://whisparr.test"
S = "http://stash.test"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def pw_hash() -> str:
    return bcrypt.hashpw(b"geheim-wachtwoord", bcrypt.gensalt(rounds=4)).decode()


@pytest.fixture
def settings(tmp_path: pathlib.Path, pw_hash: str) -> Settings:
    return Settings(
        whisparr_url=W,
        whisparr_api_key="wkey-12345",
        stash_url=S,
        stash_api_key="skey-12345",
        webhook_secret="hook-secret",
        ui_username="david",
        ui_password_hash=pw_hash,
        session_secret="sessie-geheim-123",
        data_dir=str(tmp_path),
        notify_type="webhook",
        notify_url="http://notify.test/hook",
        notify_min_level="info",
        http_retry_backoff=0,
        rules_file=str(tmp_path / "rules.yaml"),
        metadata_check_url="http://meta.test/v4/",
    )


@pytest.fixture
def ctx(settings: Settings) -> Iterator[Context]:
    c = Context.build(settings)
    yield c
    c.db.close()


@pytest.fixture
def db(tmp_path: pathlib.Path) -> Iterator[Database]:
    d = Database(str(tmp_path / "t.db"))
    yield d
    d.close()
