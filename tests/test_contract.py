"""Contract test: all Whisparr paths/methods we use must exist in the real OpenAPI spec.

Skipped until `openapi/whisparr-v3.json` exists (save it from {WHISPARR_URL}/docs).
"""

from __future__ import annotations

import json
import pathlib

import pytest

SPEC = pathlib.Path(__file__).parent.parent / "openapi" / "whisparr-v3.json"

USED = [
    ("get", "/system/status"),
    ("get", "/health"),
    ("get", "/queue/status"),
    ("get", "/queue"),
    ("get", "/wanted/missing"),
    ("get", "/wanted/cutoff"),
    ("get", "/diskspace"),
    ("get", "/movie"),
    ("get", "/movie/{id}"),
    ("get", "/tag"),
    ("put", "/movie/editor"),
    ("delete", "/movie/{id}"),
]


@pytest.mark.skipif(not SPEC.exists(), reason="openapi/whisparr-v3.json ontbreekt")
@pytest.mark.parametrize("method,path", USED)
def test_endpoint_in_spec(method: str, path: str) -> None:
    paths = {k.removeprefix("/api/v3"): v for k, v in json.loads(SPEC.read_text("utf-8"))["paths"].items()}
    assert path in paths, f"pad {path} niet in spec"
    assert method in {m.lower() for m in paths[path]}, f"{method.upper()} {path} niet in spec"
