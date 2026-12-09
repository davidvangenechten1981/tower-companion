from __future__ import annotations

import httpx
import pytest
import respx

from companion.clients.base import UpstreamError
from companion.clients.metadata import metadata_reachable
from companion.clients.stash import StashClient, StashFieldError
from companion.clients.whisparr import WhisparrClient, is_scene
from tests.conftest import S, W


@respx.mock
async def test_whisparr_headers_and_totals() -> None:
    route = respx.get(f"{W}/api/v3/wanted/missing").mock(
        return_value=httpx.Response(200, json={"totalRecords": 7, "records": []})
    )
    c = WhisparrClient(W, "k", backoff=0)
    assert await c.wanted_missing_total() == 7
    assert route.calls[0].request.headers["X-Api-Key"] == "k"
    assert route.calls[0].request.url.params["pageSize"] == "1"


@respx.mock
async def test_retries_on_5xx_then_succeeds() -> None:
    route = respx.get(f"{W}/api/v3/health").mock(
        side_effect=[httpx.Response(503), httpx.ConnectError("x"), httpx.Response(200, json=[])]
    )
    assert await WhisparrClient(W, "k", backoff=0).health() == []
    assert route.call_count == 3


@respx.mock
async def test_gives_up_after_retries() -> None:
    route = respx.get(f"{W}/api/v3/health").mock(return_value=httpx.Response(500))
    with pytest.raises(UpstreamError):
        await WhisparrClient(W, "k", backoff=0).health()
    assert route.call_count == 4  # 1 try + 3 retries


@respx.mock
async def test_statistics_missing_is_tolerated() -> None:
    respx.get(f"{W}/api/v3/statistics").mock(return_value=httpx.Response(404))
    assert await WhisparrClient(W, "k", backoff=0).statistics() is None


def test_is_scene_case_insensitive() -> None:
    assert is_scene({"itemType": "Scene"}) and is_scene({"itemType": "scene"}) and is_scene({})
    assert not is_scene({"itemType": "movie"})


@respx.mock
async def test_stash_field_error_is_clear() -> None:
    respx.post(f"{S}/graphql").mock(
        return_value=httpx.Response(
            200, json={"errors": [{"message": 'Cannot query field "play_count" on type "Scene".'}]}
        )
    )
    with pytest.raises(StashFieldError, match="veld play_count niet gevonden"):
        await StashClient(S, "k", backoff=0).all_scenes()


@respx.mock
async def test_stash_pagination_and_apikey() -> None:
    page = lambda n: httpx.Response(  # noqa: E731
        200, json={"data": {"findScenes": {"count": 3, "scenes": [{"id": str(i)} for i in n]}}}
    )
    route = respx.post(f"{S}/graphql").mock(side_effect=[page([1, 2]), page([3])])
    scenes = await StashClient(S, "sk", backoff=0).all_scenes(per_page=2)
    assert [s["id"] for s in scenes] == ["1", "2", "3"]
    assert route.calls[0].request.headers["ApiKey"] == "sk"


@respx.mock
async def test_metadata_reachable() -> None:
    respx.get("http://meta.test/ok").mock(return_value=httpx.Response(404))
    respx.get("http://meta.test/bad").mock(return_value=httpx.Response(502))
    assert await metadata_reachable("http://meta.test/ok")
    assert not await metadata_reachable("http://meta.test/bad")
    respx.get("http://meta.test/down").mock(side_effect=httpx.ConnectError("x"))
    assert not await metadata_reachable("http://meta.test/down")
