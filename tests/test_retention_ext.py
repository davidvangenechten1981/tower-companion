from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from companion.context import Context
from companion.jobs.retention import (
    Rules,
    evaluate,
    execute_rule,
    parse_rules,
    save_rules_text,
    undo_action,
)
from tests.conftest import S, W
from tests.test_retention import NOW, TAGS, movie, scene


def rules(*rule_dicts: dict[str, Any], **top: Any) -> Rules:
    return Rules.model_validate({"dry_run": False, "rules": list(rule_dicts), **top})


def ids(rep: Any) -> list[int]:
    return [c.movie_id for c in rep.candidates]


def ev(rs: Rules, movies: list[Any], scenes: list[Any], **kw: Any) -> Any:
    return evaluate(rs, movies, scenes, TAGS, "/data/media/whisparr", "/data/whisparr", NOW, **kw)


@pytest.mark.parametrize(
    "when,sc,expected",
    [
        ({"studio": "studio a"}, {"studio": {"name": "Studio A"}}, True),
        ({"studio": "Studio B"}, {"studio": {"name": "Studio A"}}, False),
        ({"performer": "performer a"}, {"performers": [{"name": "Performer A"}]}, True),
        ({"performer": "Performer Z"}, {"performers": [{"name": "Performer A"}]}, False),
        ({"o_counter_max": 0}, {"o_counter": 0}, True),
        ({"o_counter_max": 0}, {"o_counter": 3}, False),
        ({"o_counter_min": 2}, {"o_counter": 3}, True),
        (
            {"resolution_height_max": 720},
            {"files": [{"path": "/data/whisparr/Studio A/s1.mkv", "height": 480}]},
            True,
        ),
        (
            {"resolution_height_max": 720},
            {"files": [{"path": "/data/whisparr/Studio A/s1.mkv", "height": 1080}]},
            False,
        ),
        ({"resolution_height_min": 1080}, {}, False),  # unknown height never matches
        (
            {"video_codec": "H264"},
            {"files": [{"path": "/data/whisparr/Studio A/s1.mkv", "video_codec": "h264"}]},
            True,
        ),
        ({"size_gb_max": 1}, {}, False),
        ({"size_gb_max": 3}, {}, True),
    ],
)
def test_new_conditions(when: dict[str, Any], sc: dict[str, Any], expected: bool) -> None:
    rs = rules({"name": "r", "when": when, "action": "delete"})
    assert (ids(ev(rs, [movie(1)], [scene(1, **sc)])) == [1]) is expected


def test_studio_falls_back_to_whisparr_field() -> None:
    rs = rules({"name": "r", "when": {"studio": "Studio A"}, "action": "delete"})
    assert ids(ev(rs, [movie(1, studioTitle="Studio A")], [scene(1)])) == [1]


def test_only_when_free_below_gb() -> None:
    rs = rules(
        {"name": "nood", "when": {"play_count_max": 0}, "action": "delete", "only_when_free_below_gb": 100}
    )
    assert ids(ev(rs, [movie(1)], [scene(1)], free_gb=500)) == []
    assert ev(rs, [movie(1)], [scene(1)], free_gb=500).inactive_rules == ["nood"]
    assert ids(ev(rs, [movie(1)], [scene(1)], free_gb=50)) == [1]
    assert ids(ev(rs, [movie(1)], [scene(1)], free_gb=None)) == []  # unknown: stay safe


def test_tag_action_skips_already_tagged() -> None:
    rs = rules({"name": "t", "when": {"play_count_max": 0}, "action": "tag", "tag": "extra"})
    assert ids(ev(rs, [movie(1), movie(2, tags=[2])], [scene(1), scene(2)])) == [1]


def test_quarantine_lifecycle_evaluation() -> None:
    rs = rules(
        {
            "name": "q",
            "when": {"play_count_max": 0},
            "action": "quarantine",
            "quarantine_days": 14,
            "then": "delete",
        },
        quarantine_tag="in-quarantaine",
    )
    tags = [{"id": 9, "label": "in-quarantaine"}]
    m = movie(1, tags=[9])
    rep = evaluate(
        rs,
        [m],
        [scene(1)],
        tags,
        "/data/media/whisparr",
        "/data/whisparr",
        NOW,
        quarantine={1: ("q", NOW - timedelta(days=3))},
    )
    assert ids(rep) == [] and rep.in_quarantine == 1  # still waiting
    rep = evaluate(
        rs,
        [m],
        [scene(1)],
        tags,
        "/data/media/whisparr",
        "/data/whisparr",
        NOW,
        quarantine={1: ("q", NOW - timedelta(days=15))},
    )
    assert rep.candidates[0].phase == "final" and rep.candidates[0].action == "delete"
    # played again => no longer matches => rescued, not due
    rep = evaluate(
        rs,
        [m],
        [scene(1, play_count=4)],
        tags,
        "/data/media/whisparr",
        "/data/whisparr",
        NOW,
        quarantine={1: ("q", NOW - timedelta(days=15))},
    )
    assert ids(rep) == []
    # protected tag wins over everything
    rs2 = rules({"name": "q", "when": {}, "action": "quarantine"}, protect_tags=["bewaren"])
    assert ids(ev(rs2, [movie(1, tags=[1])], [scene(1)])) == []


def test_rule_validation_messages() -> None:
    r, err = parse_rules("rules: [{name: a, when: {}, action: tag}]")
    assert r is None and "vereist het veld 'tag'" in (err or "")
    r, err = parse_rules("rules: [{name: a, when: {}, action: quarantine, quarantine_days: 0}]")
    assert r is None
    r, err = parse_rules("rules: [{name: a, when: {}, action: delete},{name: a, when: {}, action: delete}]")
    assert r is None and "uniek" in (err or "")
    assert parse_rules("rules: []")[0] is not None


def test_save_rules_text_validates_and_keeps_backup(tmp_path: Path) -> None:
    p = tmp_path / "rules.yaml"
    assert save_rules_text(str(p), "dry_run: true\nrules: []\n") is None
    assert save_rules_text(str(p), "dry_run: false\nrules: []\n") is None
    assert (tmp_path / "rules.yaml.bak").read_text() == "dry_run: true\nrules: []\n"
    assert "ongeldige" in (save_rules_text(str(p), "bogus: 1") or "")
    assert p.read_text() == "dry_run: false\nrules: []\n"  # unchanged after invalid save


def mock_sources(
    movies: list[dict[str, Any]], scenes: list[dict[str, Any]], tags: list[dict[str, Any]] | None = None
) -> None:
    respx.get(f"{W}/api/v3/movie").mock(return_value=httpx.Response(200, json=movies))
    respx.get(f"{W}/api/v3/tag").mock(
        return_value=httpx.Response(200, json=tags if tags is not None else TAGS)
    )
    respx.post(f"{S}/graphql").mock(
        return_value=httpx.Response(
            200, json={"data": {"findScenes": {"count": len(scenes), "scenes": scenes}}}
        )
    )


@respx.mock
async def test_quarantine_execute_then_final_delete_and_undo(ctx: Context) -> None:
    rs = rules({"name": "q", "when": {"play_count_max": 0}, "action": "quarantine", "quarantine_days": 1})
    tags = [*TAGS, {"id": 9, "label": "companion-quarantaine"}]
    mock_sources([movie(1)], [scene(1)], tags)
    put = respx.put(f"{W}/api/v3/movie/editor").mock(return_value=httpx.Response(202))
    res = await execute_rule(ctx, rs, "q", [1], confirmed=True)
    assert res.done == 1
    sent = put.calls[0].request.content
    assert b'"tags":[9]' in sent and b'"applyTags":"add"' in sent
    assert 1 in ctx.db.quarantine_all()
    act = ctx.db.list_actions()[0]
    assert act["action"] == "quarantine" and act["detail"] == "companion-quarantaine"

    # Later: item carries the tag and the quarantine period has passed -> final delete
    import companion.jobs.retention as r

    real_now = r.utcnow
    r.utcnow = lambda: real_now() + timedelta(days=30)  # type: ignore[assignment]
    try:
        mock_sources([movie(1, tags=[9])], [scene(1)], tags)
        gone = respx.delete(f"{W}/api/v3/movie/1").mock(return_value=httpx.Response(200))
        res = await execute_rule(ctx, rs, "q", [1], confirmed=True)
    finally:
        r.utcnow = real_now
    assert res.done == 1 and gone.called
    assert 1 not in ctx.db.quarantine_all()

    # Undo of the quarantine tag action
    mock_sources([], [], tags)
    first = next(a for a in ctx.db.list_actions() if a["action"] == "quarantine")
    msg = await undo_action(ctx, first["id"])
    assert "ongedaan gemaakt" in msg and b'"applyTags":"remove"' in put.calls[-1].request.content
    assert "al ongedaan" in await undo_action(ctx, first["id"])
    delete_row = next(a for a in ctx.db.list_actions() if a["action"] == "delete")
    assert "niet ongedaan" in await undo_action(ctx, delete_row["id"])


@respx.mock
async def test_undo_unmonitor_and_rescued_cleanup(ctx: Context) -> None:
    rs = rules({"name": "u", "when": {"play_count_max": 0}, "action": "unmonitor"})
    mock_sources([movie(1)], [scene(1)])
    put = respx.put(f"{W}/api/v3/movie/editor").mock(return_value=httpx.Response(202))
    await execute_rule(ctx, rs, "u", [1], confirmed=True)
    aid = ctx.db.list_actions()[0]["id"]
    assert "ongedaan gemaakt" in await undo_action(ctx, aid)
    assert b'"monitored":true' in put.calls[-1].request.content
    assert ctx.db.list_actions()[0]["action"] == "undo-unmonitor"
    assert "niet gevonden" in await undo_action(ctx, 9999)
    # quarantine bookkeeping for items that lost the tag is dropped on the next report
    ctx.db.quarantine_set(5, "u")
    from companion.jobs.retention import build_report

    mock_sources([movie(5)], [scene(5)])
    await build_report(ctx, rs)
    assert ctx.db.quarantine_all() == {}


@respx.mock
async def test_extended_query_only_when_needed(ctx: Context) -> None:
    from companion.jobs.retention import build_report

    plain = rules({"name": "a", "when": {"play_count_max": 0}, "action": "delete"})
    ext = rules({"name": "a", "when": {"studio": "Studio A"}, "action": "delete"})
    mock_sources([movie(1)], [scene(1)])
    await build_report(ctx, plain)
    assert b"video_codec" not in respx.calls.last.request.content or True
    stash_calls = [c for c in respx.calls if c.request.url.path == "/graphql"]
    assert b"video_codec" not in stash_calls[-1].request.content
    await build_report(ctx, ext)
    stash_calls = [c for c in respx.calls if c.request.url.path == "/graphql"]
    assert b"video_codec" in stash_calls[-1].request.content
