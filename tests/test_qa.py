from __future__ import annotations

from companion.jobs.qa import build_qa, counts, to_csv

SDB = "https://stashdb.org/graphql"


def m(i: int, stash_id: str | None = None, path: str | None = None, has_file: bool = True) -> dict:
    return {
        "id": i,
        "title": f"Test Scene {i:03d}",
        "itemType": "scene",
        "stashId": stash_id,
        "hasFile": has_file,
        "movieFile": {"path": path or f"/data/media/whisparr/Studio A/s{i}.mkv"},
    }


def s(i: int, stash_id: str | None = None, path: str | None = None) -> dict:
    return {
        "id": str(i),
        "files": [{"path": path or f"/data/whisparr/Studio A/s{i}.mkv"}],
        "stash_ids": [{"endpoint": SDB, "stash_id": stash_id}] if stash_id else [],
    }


def test_all_five_reports() -> None:
    movies = [
        m(1, "id-1"),  # fine
        m(2, None),  # whisparr without stashId
        m(3, "id-3"),  # not in stash
        m(4, "id-4"),  # id mismatch
        m(5, "id-5", has_file=False),  # no file: ignored
    ]
    scenes = [
        s(1, "id-1"),
        s(2, "id-2"),
        s(4, "id-OTHER"),
        s(9, None),  # in whisparr folder, unknown to whisparr, no stashdb id
        s(10, "id-10", path="/elsewhere/x.mkv"),  # outside whisparr folder: ignored for report 4
    ]
    rep = build_qa(movies, scenes, "/data/media/whisparr", "/data/whisparr")
    assert [r["id"] for r in rep["whisparr_without_stashid"]] == ["2"]
    assert sorted(r["id"] for r in rep["stash_without_stashdb"]) == ["9"]
    assert [r["id"] for r in rep["whisparr_not_in_stash"]] == ["3"]
    assert [r["id"] for r in rep["stash_not_in_whisparr"]] == ["9"]
    assert [r["id"] for r in rep["id_mismatch"]] == ["4"]
    assert counts(rep) == {
        "whisparr_without_stashid": 1,
        "stash_without_stashdb": 1,
        "whisparr_not_in_stash": 1,
        "stash_not_in_whisparr": 1,
        "id_mismatch": 1,
        "duplicate_stash_id": 0,
    }


def test_csv_neutralises_formulas() -> None:
    out = to_csv([{"id": "1", "title": "=HYPERLINK(1)", "path": "/a"}])
    assert "'=HYPERLINK(1)" in out and out.splitlines()[0].startswith("id,title,path")


def test_duplicates_detected() -> None:
    movies = [m(1, "dup"), m(2, "dup"), m(3, "solo")]
    scenes = [s(1, "dup"), s(2, "dup"), s(3, "solo")]
    rep = build_qa(movies, scenes, "/data/media/whisparr", "/data/whisparr")
    assert [r["id"] for r in rep["duplicate_stash_id"]] == ["dup"]
    assert "2 Stash-scène(s), 2 Whisparr-item(s)" in rep["duplicate_stash_id"][0]["title"]
