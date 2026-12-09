"""Retention rules: evaluation (dry-run), confirmed execution, quarantine and undo."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from companion.clients.whisparr import is_scene
from companion.context import Context
from companion.db import parse_iso, utcnow
from companion.linking import Linker

log = logging.getLogger(__name__)


class When(BaseModel):
    model_config = ConfigDict(extra="forbid")
    added_older_than_days: int | None = None
    play_count_max: int | None = None
    play_count_min: int | None = None
    last_played_older_than_days: int | None = None
    rating_max: int | None = None
    rating_min: int | None = None
    unrated: bool | None = None
    has_tag: str | None = None
    not_has_tag: str | None = None
    monitored: bool | None = None
    size_gb_min: float | None = None
    size_gb_max: float | None = None
    # Need extra Stash fields (studio, performers, file details):
    studio: str | None = None
    performer: str | None = None
    o_counter_max: int | None = None
    o_counter_min: int | None = None
    resolution_height_max: int | None = None
    resolution_height_min: int | None = None
    video_codec: str | None = None

    def needs_extended(self) -> bool:
        return any(
            getattr(self, f) is not None
            for f in ("studio", "performer", "resolution_height_max", "resolution_height_min", "video_codec")
        )


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    when: When
    action: Literal["unmonitor", "delete", "tag", "quarantine"]
    add_import_exclusion: bool = False
    tag: str | None = None  # for action "tag"
    quarantine_days: int = Field(default=14, ge=1)  # for action "quarantine"
    then: Literal["delete", "unmonitor"] = "delete"  # final step after quarantine
    only_when_free_below_gb: float | None = None

    @model_validator(mode="after")
    def _check(self) -> Rule:
        if self.action == "tag" and not self.tag:
            raise ValueError("actie 'tag' vereist het veld 'tag'")
        return self


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dry_run: bool = True
    schedule: str = "0 3 * * 0"
    protect_tags: list[str] = Field(default_factory=list)
    quarantine_tag: str = "companion-quarantaine"
    rules: list[Rule] = Field(default_factory=list)

    def needs_extended(self) -> bool:
        return any(r.when.needs_extended() for r in self.rules)


def parse_rules(text: str) -> tuple[Rules | None, str | None]:
    """Validate rules.yaml text. Returns (rules, Dutch error)."""
    try:
        data = yaml.safe_load(text) or {}
        rules = Rules.model_validate(data)
    except yaml.YAMLError:
        return None, "rules.yaml is geen geldige YAML"
    except ValidationError as exc:
        parts = []
        for err in exc.errors():
            loc = ".".join(str(x) for x in err["loc"])
            parts.append(f"{loc}: {err['msg']}")
        return None, "ongeldige rules.yaml (" + "; ".join(parts) + ")"
    names = [r.name for r in rules.rules]
    if len(names) != len(set(names)):
        return None, "regelnamen moeten uniek zijn"
    return rules, None


def load_rules(path: str) -> tuple[Rules | None, str | None]:
    """Return (rules, error). Never raises; an invalid file disables retention."""
    p = Path(path)
    if not p.exists():
        return None, f"Bewaarregels uitgeschakeld: bestand {path} niet gevonden"
    rules, err = parse_rules(p.read_text(encoding="utf-8"))
    return (rules, None) if rules else (None, f"Bewaarregels uitgeschakeld: {err}")


def save_rules_text(path: str, text: str) -> str | None:
    """Validate and save atomically (keeps a .bak). Returns a Dutch error or None."""
    rules, err = parse_rules(text)
    if rules is None:
        return err
    p = Path(path)
    if p.exists():
        p.with_suffix(p.suffix + ".bak").write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)
    return None


@dataclass
class Candidate:
    movie_id: int
    title: str
    rule: str
    action: str
    size_gb: float
    phase: str = "main"  # "main" or "final" (after quarantine)


@dataclass
class Report:
    candidates: list[Candidate] = field(default_factory=list)
    skipped_unlinked: int = 0
    skipped_protected: int = 0
    skipped_other: int = 0
    in_quarantine: int = 0
    inactive_rules: list[str] = field(default_factory=list)

    def by_rule(self) -> dict[str, list[Candidate]]:
        out: dict[str, list[Candidate]] = {}
        for c in self.candidates:
            out.setdefault(c.rule, []).append(c)
        return out


def _first_file(scene: dict[str, Any]) -> dict[str, Any]:
    files = scene.get("files") or [{}]
    return dict(files[0])


def _matches(
    when: When, movie: dict[str, Any], scene: dict[str, Any], tag_names: set[str], now: datetime
) -> bool:
    added = parse_iso(movie.get("added"))
    if when.added_older_than_days is not None and (
        added is None or added > now - timedelta(days=when.added_older_than_days)
    ):
        return False
    play = int(scene.get("play_count") or 0)
    if when.play_count_max is not None and play > when.play_count_max:
        return False
    if when.play_count_min is not None and play < when.play_count_min:
        return False
    if when.last_played_older_than_days is not None:
        last = parse_iso(scene.get("last_played_at"))
        if last is not None and last > now - timedelta(days=when.last_played_older_than_days):
            return False
    rating = scene.get("rating100")
    if when.rating_max is not None and (rating is None or rating > when.rating_max):
        return False
    if when.rating_min is not None and (rating is None or rating < when.rating_min):
        return False
    if when.unrated is not None and (rating is None) != when.unrated:
        return False
    if when.has_tag is not None and when.has_tag.lower() not in tag_names:
        return False
    if when.not_has_tag is not None and when.not_has_tag.lower() in tag_names:
        return False
    if when.monitored is not None and bool(movie.get("monitored")) != when.monitored:
        return False
    size_gb = float(movie.get("sizeOnDisk") or 0) / 1e9
    if when.size_gb_min is not None and size_gb < when.size_gb_min:
        return False
    if when.size_gb_max is not None and size_gb > when.size_gb_max:
        return False
    o_count = int(scene.get("o_counter") or 0)
    if when.o_counter_max is not None and o_count > when.o_counter_max:
        return False
    if when.o_counter_min is not None and o_count < when.o_counter_min:
        return False
    if when.studio is not None:
        name = ((scene.get("studio") or {}).get("name")) or movie.get("studioTitle") or ""
        if str(name).lower() != when.studio.lower():
            return False
    if when.performer is not None:
        names = {str(p.get("name", "")).lower() for p in scene.get("performers") or []}
        if when.performer.lower() not in names:
            return False
    height = _first_file(scene).get("height")
    if when.resolution_height_max is not None and (height is None or height > when.resolution_height_max):
        return False
    if when.resolution_height_min is not None and (height is None or height < when.resolution_height_min):
        return False
    if (
        when.video_codec is not None
        and str(_first_file(scene).get("video_codec", "")).lower() != when.video_codec.lower()
    ):
        return False
    return True


def evaluate(
    rules: Rules,
    movies: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    tags: list[dict[str, Any]],
    map_whisparr: str,
    map_stash: str,
    now: datetime | None = None,
    quarantine: dict[int, tuple[str, datetime]] | None = None,
    free_gb: float | None = None,
) -> Report:
    now = now or utcnow()
    quarantine = quarantine or {}
    tag_label = {t.get("id"): str(t.get("label", "")).lower() for t in tags}
    protect = {t.lower() for t in rules.protect_tags}
    q_tag = rules.quarantine_tag.lower()
    linker = Linker(scenes, map_whisparr, map_stash)
    report = Report()
    active_rules: list[Rule] = []
    for r in rules.rules:
        limit = r.only_when_free_below_gb
        if limit is not None and (free_gb is None or free_gb >= limit):
            report.inactive_rules.append(r.name)
        else:
            active_rules.append(r)
    for movie in movies:
        if not is_scene(movie):
            report.skipped_other += 1
            continue
        link = linker.link(movie)
        if link.scene is None:
            report.skipped_unlinked += 1
            continue
        tag_names = {tag_label.get(t, "") for t in movie.get("tags") or []}
        if tag_names & protect:
            report.skipped_protected += 1
            continue
        mid = int(movie["id"])
        size = round(float(movie.get("sizeOnDisk") or 0) / 1e9, 2)
        title = str(movie.get("title", ""))
        for rule in active_rules:
            if not _matches(rule.when, movie, link.scene, tag_names, now):
                continue
            if rule.action == "quarantine" and q_tag in tag_names and mid in quarantine:
                q_rule, since = quarantine[mid]
                if q_rule == rule.name and since + timedelta(days=rule.quarantine_days) <= now:
                    report.candidates.append(Candidate(mid, title, rule.name, rule.then, size, "final"))
                else:
                    report.in_quarantine += 1
                break
            # First matching rule wins; no-op actions are not candidates.
            if rule.action == "unmonitor" and not movie.get("monitored"):
                break
            if rule.action == "tag" and rule.tag and rule.tag.lower() in tag_names:
                break
            report.candidates.append(Candidate(mid, title, rule.name, rule.action, size))
            break
    return report


def _latest_free_gb(ctx: Context) -> float | None:
    snap = ctx.db.latest_snapshot() or {}
    free = (snap.get("whisparr") or {}).get("free_gb")
    return float(free) if free is not None else None


async def build_report(ctx: Context, rules: Rules) -> Report:
    movies = await ctx.whisparr.movies()
    tags = await ctx.whisparr.tags()
    scenes = await ctx.stash.all_scenes(extended=rules.needs_extended())
    s = ctx.settings
    # Drop quarantine bookkeeping for items that lost the tag (rescued) or no longer exist.
    q_tag_ids = {t["id"] for t in tags if str(t.get("label", "")).lower() == rules.quarantine_tag.lower()}
    tagged = {int(m["id"]) for m in movies if q_tag_ids & set(m.get("tags") or [])}
    for mid in list(ctx.db.quarantine_all()):
        if mid not in tagged:
            ctx.db.quarantine_remove(mid)
    return evaluate(
        rules,
        movies,
        scenes,
        tags,
        s.path_map_whisparr,
        s.path_map_stash,
        quarantine=ctx.db.quarantine_all(),
        free_gb=_latest_free_gb(ctx),
    )


@dataclass
class ExecResult:
    done: int = 0
    failed: int = 0
    refused: str | None = None


async def execute_rule(
    ctx: Context,
    rules: Rules,
    rule_name: str,
    selected_ids: list[int] | None = None,
    confirmed: bool = False,
) -> ExecResult:
    """Execute a rule. Requires confirmed=True and dry_run=false in rules.yaml."""
    if rules.dry_run:
        return ExecResult(refused="dry_run staat aan in rules.yaml; er is niets uitgevoerd")
    if not confirmed:
        return ExecResult(refused="bevestiging ontbreekt; er is niets uitgevoerd")
    rule = next((r for r in rules.rules if r.name == rule_name), None)
    if rule is None:
        return ExecResult(refused="regel niet gevonden")
    report = await build_report(ctx, rules)  # re-evaluate: never trust stale selections
    cands = [c for c in report.candidates if c.rule == rule_name]
    if selected_ids is not None:
        wanted = set(selected_ids)
        cands = [c for c in cands if c.movie_id in wanted]
    cands = cands[: ctx.settings.retention_max_actions_per_run]
    result = ExecResult()
    store_titles = ctx.settings.store_titles_in_actions

    def record(c: Candidate, ok: bool, status: int | None, detail: str | None = None) -> None:
        ctx.db.add_action(
            rule_name,
            c.movie_id,
            c.action,
            c.title if store_titles else None,
            "ok" if ok else "mislukt",
            status,
            detail,
        )
        if ok:
            result.done += 1
        else:
            result.failed += 1

    main = [c for c in cands if c.phase == "main"]
    final = [c for c in cands if c.phase == "final"]
    w = ctx.whisparr
    for group, action in ((main, rule.action), (final, rule.then)):
        if not group:
            continue
        if action == "unmonitor":
            status = await w.unmonitor([c.movie_id for c in group])
            for c in group:
                record(c, status < 300, status)
                if c.phase == "final" and status < 300:
                    ctx.db.quarantine_remove(c.movie_id)
        elif action == "delete":
            for c in group:
                status = await w.delete(c.movie_id, rule.add_import_exclusion)
                record(c, status < 300, status)
                if c.phase == "final" and status < 300:
                    ctx.db.quarantine_remove(c.movie_id)
        elif action in {"tag", "quarantine"}:
            label = (rule.tag or "") if action == "tag" else rules.quarantine_tag
            tag_id = await w.ensure_tag(label)
            status = await w.apply_tag([c.movie_id for c in group], tag_id, add=True)
            for c in group:
                record(c, status < 300, status, detail=label)
                if action == "quarantine" and status < 300:
                    ctx.db.quarantine_set(c.movie_id, rule.name)
    log.info("regel uitgevoerd: acties=%s mislukt=%s", result.done, result.failed)
    return result


async def undo_action(ctx: Context, action_id: int) -> str:
    """Undo a logged action where possible. Returns a Dutch status message."""
    row = ctx.db.get_action(action_id)
    if row is None:
        return "Actie niet gevonden."
    if row["undone"]:
        return "Deze actie is al ongedaan gemaakt."
    if row["result"] != "ok":
        return "Een mislukte actie hoeft niet ongedaan gemaakt te worden."
    mid = int(row["movie_id"])
    if row["action"] == "unmonitor":
        status = await ctx.whisparr.monitor([mid])
    elif row["action"] in {"tag", "quarantine"} and row["detail"]:
        tag_id = await ctx.whisparr.find_tag(str(row["detail"]))
        if tag_id is None:
            return "De tag bestaat niet meer in Whisparr."
        status = await ctx.whisparr.apply_tag([mid], tag_id, add=False)
        ctx.db.quarantine_remove(mid)
    elif row["action"] == "delete":
        return (
            "Verwijderen kan niet ongedaan worden gemaakt: het bestand is weg. "
            "Zonder import-exclusion kan Whisparr het item opnieuw toevoegen via zoeken."
        )
    else:
        return "Deze actie kan niet ongedaan worden gemaakt."
    if status >= 300:
        return f"Ongedaan maken mislukt (HTTP {status})."
    ctx.db.mark_undone(action_id)
    ctx.db.add_action("(ongedaan)", mid, f"undo-{row['action']}", None, "ok", status, row["detail"])
    return "Actie ongedaan gemaakt."
