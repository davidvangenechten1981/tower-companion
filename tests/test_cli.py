from __future__ import annotations

import httpx
import pytest
import respx

from companion import cli
from companion.context import Context
from tests.conftest import S, W


@respx.mock
async def test_check_reports_fields_without_values(ctx: Context, capsys: pytest.CaptureFixture[str]) -> None:
    respx.get(f"{W}/api/v3/system/status").mock(return_value=httpx.Response(200, json={"version": "3.0"}))
    respx.get(f"{W}/api/v3/movie").mock(
        return_value=httpx.Response(200, json=[{"id": 1, "title": "Test Scene 001", "itemType": "scene"}])
    )

    def gql(req: httpx.Request) -> httpx.Response:
        if b"play_count" in req.content and b"findScenes" in req.content:
            return httpx.Response(200, json={"errors": [{"message": 'Cannot query field "play_count"'}]})
        return httpx.Response(
            200, json={"data": {"version": {"version": "0.27"}, "findScenes": {"scenes": []}}}
        )

    respx.post(f"{S}/graphql").mock(side_effect=gql)
    respx.get("http://meta.test/v4/").mock(return_value=httpx.Response(200))
    assert await cli.cmd_check(ctx) == 0
    out = capsys.readouterr().out
    assert "Whisparr: OK" in out and "Stash: OK" in out
    assert "veld stashId: ONTBREEKT" in out and "veld itemType: aanwezig" in out
    assert "scene veld play_count: ONTBREEKT" in out
    assert "Test Scene 001" not in out


def test_serve_refuses_without_config(capsys: pytest.CaptureFixture[str]) -> None:
    from companion.config import Settings

    assert cli.serve(Settings(data_dir=".")) == 2
    assert "Fout: Verplichte instelling ontbreekt" in capsys.readouterr().err
