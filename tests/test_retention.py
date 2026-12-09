from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from companion.context import Context
from companion.jobs.retention import Rules, evaluate, execute_rule, load_rules
from tests.conftest import S, W

NOW = datetime(2026, 1, 1, tzinfo=UTC)
TAGS = [{"id": 1, "label": "bewaren"}, {"id": 2, "label": "extra"}]


def days(n: int) -> str:
    return (NOW - timedelta(days=n)).isoformat()


def movie(i: int, **kw: Any) -> dict[str, Any]:
    base = {
        "id": i,
        "title": f"Test Scene {i:03d}",
        "itemType": "scene",
        "monitored": True,
        "added": days(400),
        "tags": [],
        "sizeOnDisk": 2_000_000_000,
        "movieFile": {"path": f"/data/media/whisparr/Studio A/s{i}.mkv"},
    }
    return base | kw


def scene(i: int, **kw: Any) -> dict[str, Any]:
    base = {
        "id": str(i),
        "rating100": None,
        "play_count": 0,
        "last_played_at": None,
        "files": [{"path": f"/data/whisparr/Studio A/s{i}.mkv"}],
        "stash_ids": [],
    }
    return base | kw


def run(
    rule_when: dict[str, Any],
    movies: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    action: str = "unmonitor",
    protect: list[str] | None = None,
) -> Any:
    rules = Rules.model_validate(
        {"protect_tags": protect or [], "rules": [{"name": "r", "when": rule_when, "action": action}]}
    )
    return evaluate(rules, movies, scenes, TAGS, "/data/media/whisparr", "/data/whisparr", NOW)


def ids(report: Any) -> list[int]:
    return [c.movie_id for c in report.candidates]


@pytest.mark.parametrize(
    "when,m_kw,s_kw,expected",
    [
        ({"added_older_than_days": 180}, {}, {}, True),
        ({"added_older_than_days": 500}, {}, {}, False),
        ({"play_count_max": 0}, {}, {"play_count": 0}, True),
        ({"play_count_max": 0}, {}, {"play_count": 2}, False),
        ({"play_count_min": 2}, {}, {"play_count": 2}, True),
        ({"play_count_min": 2}, {}, {"play_count": 1}, False),
        ({"last_played_older_than_days": 30}, {}, {"last_played_at": days(10)}, False),
        ({"last_played_older_than_days": 30}, {}, {"last_played_at": days(90)}, True),
        ({"last_played_older_than_days": 30}, {}, {}, True),
        ({"rating_max": 20}, {}, {"rating100": 10}, True),
        ({"rating_max": 20}, {}, {"rating100": 50}, False),
        ({"rating_max": 20}, {}, {}, False),
        ({"rating_min": 80}, {}, {"rating100": 90}, True),
        ({"unrated": True}, {}, {}, True),
        ({"unrated": True}, {}, {"rating100": 5}, False),
        ({"has_tag": "EXTRA"}, {"tags": [2]}, {}, True),
        ({"has_tag": "extra"}, {}, {}, False),
        ({"not_has_tag": "extra"}, {"tags": [2]}, {}, False),
        ({"monitored": True}, {}, {}, True),
        ({"size_gb_min": 5}, {}, {}, False),
        ({"size_gb_min": 1.5}, {}, {}, True),
    ],
)
def test_each_condition(
    when: dict[str, Any], m_kw: dict[str, Any], s_kw: dict[str, Any], expected: bool
) -> None:
    assert (ids(run(when, [movie(1, **m_kw)], [scene(1, **s_kw)])) == [1]) is expected


def test_conditions_are_anded() -> None:
    r = run({"added_older_than_days": 10, "rating_max": 20}, [movie(1)], [scene(1, rating100=90)])
    assert ids(r) == []


def test_protect_tags_and_unlinked_and_first_rule_wins() -> None:
    movies = [movie(1, tags=[1]), movie(2), movie(3, movieFile={"path": "/data/media/whisparr/x/none.mkv"})]
    scenes = [scene(1), scene(2)]
    rep = run({"added_older_than_days": 1}, movies, scenes, protect=["Bewaren"])
    assert ids(rep) == [2] and rep.skipped_protected == 1 and rep.skipped_unlinked == 1
    rules = Rules.model_validate(
        {
            "rules": [
                {"name": "a", "when": {"play_count_max": 0}, "action": "unmonitor"},
                {"name": "b", "when": {"play_count_max": 5}, "action": "delete"},
            ]
        }
    )
    rep2 = evaluate(rules, [movie(2)], [scene(2)], TAGS, "/data/media/whisparr", "/data/whisparr", NOW)
    assert [c.rule for c in rep2.candidates] == ["a"]


def test_link_via_stashdb_id_when_path_differs() -> None:
    m = movie(1, stashId="sid-1", movieFile={"path": "/other/path.mkv"})
    s = scene(
        1,
        files=[{"path": "/elsewhere.mkv"}],
        stash_ids=[{"endpoint": "https://stashdb.org/graphql", "stash_id": "sid-1"}],
    )
    assert ids(run({"play_count_max": 0}, [m], [s])) == [1]


def test_unmonitor_skips_already_unmonitored() -> None:
    assert ids(run({"play_count_max": 0}, [movie(1, monitored=False)], [scene(1)])) == []
    assert ids(run({"play_count_max": 0}, [movie(1, monitored=False)], [scene(1)], action="delete")) == [1]


def test_load_rules_errors_in_dutch(tmp_path: Path) -> None:
    p = tmp_path / "rules.yaml"
    assert load_rules(str(p))[1] and "niet gevonden" in (load_rules(str(p))[1] or "")
    p.write_text("rules: [ {name: x, when: {bogus: 1}, action: unmonitor} ]")
    rules, err = load_rules(str(p))
    assert rules is None and "ongeldige rules.yaml" in (err or "")
    p.write_text("rules: [ {name: x, when: {}, action: explode} ]")
    assert load_rules(str(p))[0] is None
    p.write_text("dry_run: true\nrules:\n  - {name: x, when: {play_count_max: 0}, action: unmonitor}\n")
    assert load_rules(str(p))[0] is not None


def mock_sources(movies: list[dict[str, Any]], scenes: list[dict[str, Any]]) -> None:
    respx.get(f"{W}/api/v3/movie").mock(return_value=httpx.Response(200, json=movies))
    respx.get(f"{W}/api/v3/tag").mock(return_value=httpx.Response(200, json=TAGS))
    respx.post(f"{S}/graphql").mock(
        return_value=httpx.Response(
            200, json={"data": {"findScenes": {"count": len(scenes), "scenes": scenes}}}
        )
    )


def rules_obj(dry: bool, action: str = "unmonitor") -> Rules:
    return Rules.model_validate(
        {
            "dry_run": dry,
            "rules": [
                {"name": "r", "when": {"play_count_max": 0}, "action": action, "add_import_exclusion": True}
            ],
        }
    )


@respx.mock
async def test_dry_run_never_writes(ctx: Context) -> None:
    mock_sources([movie(1)], [scene(1)])
    put = respx.put(f"{W}/api/v3/movie/editor").mock(return_value=httpx.Response(202))
    delete = respx.delete(f"{W}/api/v3/movie/1").mock(return_value=httpx.Response(200))
    res = await execute_rule(ctx, rules_obj(True), "r", [1], confirmed=True)
    assert res.refused and not put.called and not delete.called
    res = await execute_rule(ctx, rules_obj(False), "r", [1], confirmed=False)
    assert res.refused and not put.called
    assert ctx.db.list_actions() == []


@respx.mock
async def test_apply_unmonitor_and_log(ctx: Context) -> None:
    mock_sources([movie(1), movie(2)], [scene(1), scene(2)])
    put = respx.put(f"{W}/api/v3/movie/editor").mock(return_value=httpx.Response(202))
    res = await execute_rule(ctx, rules_obj(False), "r", [1], confirmed=True)
    assert res.done == 1 and put.calls[0].request.content == b'{"movieIds":[1],"monitored":false}'
    act = ctx.db.list_actions()[0]
    assert act["movie_id"] == 1 and act["result"] == "ok" and act["title"] == "Test Scene 001"


@respx.mock
async def test_apply_delete_and_max_actions_and_title_privacy(ctx: Context) -> None:
    ctx.settings.retention_max_actions_per_run = 2
    ctx.settings.store_titles_in_actions = False
    movies = [movie(i) for i in range(1, 5)]
    mock_sources(movies, [scene(i) for i in range(1, 5)])
    routes = {
        i: respx.delete(f"{W}/api/v3/movie/{i}").mock(return_value=httpx.Response(200)) for i in range(1, 5)
    }
    res = await execute_rule(ctx, rules_obj(False, "delete"), "r", [1, 2, 3, 4], confirmed=True)
    assert res.done == 2 and sum(r.called for r in routes.values()) == 2
    q = routes[1].calls[0].request.url.params
    assert q["deleteFiles"] == "true" and q["addImportExclusion"] == "true"
    assert all(a["title"] is None for a in ctx.db.list_actions())


@respx.mock
async def test_stale_selection_is_not_executed(ctx: Context) -> None:
    mock_sources([movie(1, tags=[1])], [scene(1)])  # item 1 now protected? (not protected here) but played
    mock_sources([movie(1)], [scene(1, play_count=3)])  # no longer a candidate
    put = respx.put(f"{W}/api/v3/movie/editor").mock(return_value=httpx.Response(202))
    res = await execute_rule(ctx, rules_obj(False), "r", [1], confirmed=True)
    assert res.done == 0 and not put.called
