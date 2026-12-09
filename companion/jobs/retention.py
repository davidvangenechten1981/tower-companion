"""Retention rules: evaluation (dry-run) and confirmed execution."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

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


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    when: When
    action: Literal["unmonitor", "delete"]
    add_import_exclusion: bool = False


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dry_run: bool = True
    schedule: str = "0 3 * * 0"
    protect_tags: list[str] = Field(default_factory=list)
    rules: list[Rule] = Field(default_factory=list)


def load_rules(path: str) -> tuple[Rules | None, str | None]:
    """Return (rules, error). Never raises; an invalid file disables retention."""
    p = Path(path)
    if not p.exists():
        return None, f"Bewaarregels uitgeschakeld: bestand {path} niet gevonden"
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        rules = Rules.model_validate(data)
    except yaml.YAMLError:
        return None, "Bewaarregels uitgeschakeld: rules.yaml is geen geldige YAML"
    except ValidationError as exc:
        parts = []
        for err in exc.errors():
            loc = ".".join(str(x) for x in err["loc"])
            parts.append(f"{loc}: {err['msg']}")
        return None, "Bewaarregels uitgeschakeld: ongeldige rules.yaml (" + "; ".join(parts) + ")"
    names = [r.name for r in rules.rules]
    if len(names) != len(set(names)):
        return None, "Bewaarregels uitgeschakeld: regelnamen moeten uniek zijn"
    return rules, None


@dataclass
class Candidate:
    movie_id: int
    title: str
    rule: str
    action: str
    size_gb: float


@dataclass
class Report:
    candidates: list[Candidate] = field(default_factory=list)
    skipped_unlinked: int = 0
    skipped_protected: int = 0
    skipped_other: int = 0

    def by_rule(self) -> dict[str, list[Candidate]]:
        out: dict[str, list[Candidate]] = {}
        for c in self.candidates:
            out.setdefault(c.rule, []).append(c)
        return out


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
    if when.size_gb_min is not None and float(movie.get("sizeOnDisk") or 0) / 1e9 < when.size_gb_min:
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
) -> Report:
    now = now or utcnow()
    tag_label = {t.get("id"): str(t.get("label", "")).lower() for t in tags}
    protect = {t.lower() for t in rules.protect_tags}
    linker = Linker(scenes, map_whisparr, map_stash)
    report = Report()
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
        for rule in rules.rules:
            if not _matches(rule.when, movie, link.scene, tag_names, now):
                continue
            # First matching rule wins; an unmonitor on an unmonitored item is a no-op.
            if rule.action == "unmonitor" and not movie.get("monitored"):
                break
            report.candidates.append(
                Candidate(
                    movie_id=int(movie["id"]),
                    title=str(movie.get("title", "")),
                    rule=rule.name,
                    action=rule.action,
                    size_gb=round(float(movie.get("sizeOnDisk") or 0) / 1e9, 2),
                )
            )
            break
    return report


async def build_report(ctx: Context, rules: Rules) -> Report:
    movies, tags, scenes = (
        await ctx.whisparr.movies(),
        await ctx.whisparr.tags(),
        await ctx.stash.all_scenes(),
    )
    s = ctx.settings
    return evaluate(rules, movies, scenes, tags, s.path_map_whisparr, s.path_map_stash)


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

    def record(c: Candidate, ok: bool, status: int | None) -> None:
        ctx.db.add_action(
            rule_name,
            c.movie_id,
            rule.action,
            c.title if store_titles else None,
            "ok" if ok else "mislukt",
            status,
        )
        if ok:
            result.done += 1
        else:
            result.failed += 1

    if rule.action == "unmonitor" and cands:
        status = await ctx.whisparr.unmonitor([c.movie_id for c in cands])
        for c in cands:
            record(c, status < 300, status)
    elif rule.action == "delete":
        for c in cands:
            status = await ctx.whisparr.delete(c.movie_id, rule.add_import_exclusion)
            record(c, status < 300, status)
    log.info("regel uitgevoerd: acties=%s mislukt=%s", result.done, result.failed)
    return result
