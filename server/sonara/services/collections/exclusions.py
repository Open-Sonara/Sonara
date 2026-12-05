"""B2 (monitoring): exclusion rules (§51.12). Rules live in a collection's ``definition.exclusions`` and in a profile's
``settings.exclusions`` (the collection's profile, else the owner's default profile): presets (live recordings,
karaoke, bootlegs, compilation appearances…), particular artists, releases, editions, genres and custom tags, and a
condition tree over requirement fields (release year, country, language, status, type, duration, version…) evaluated
with Sonara Flow's comparisons, like Sonara Storage's routing rules. The monitoring mode adds its own (existing and
future releases by date, studio albums, bonus tracks, alternative recordings, videos).

Excluded and ignored requirements keep their rows (``state``) and leave the completeness denominator; a person's
decision (``decided_by_id``: excluded, ignored or restored by hand) is never changed by rules, and ignored items can
be restored. Rules only touch catalog requirements: ones added by hand, by an import or a workflow stay until a person
excludes them. Per-person version exclusions (``user_version_preferences``) aren't written here: they keep hiding
versions from search and mixes, and acquisition already honours them for automatic actions.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Collection,
    CollectionProfile,
    CollectionRequirement,
    FollowedArtist,
    ReleaseEdition,
    ReleaseEditionTrack,
    ReleaseGroup,
    User,
)
from sonara.models.collections import EDITION_STATUSES, RELEASE_PRIMARY_TYPES
from sonara.services.collections import events, history
from sonara.services.collections.base import NotSupported

ACTIONS = ("exclude", "ignore", "restore")
RULE_SOURCES = (
    "catalog",
    "rule",
    "module",
)  # requirements rules may change; the others are a person's or a workflow's
ALTERNATIVE_TYPES = frozenset({"live", "remix", "acoustic", "instrumental", "karaoke", "nightcore", "daycore", "sped_up",
                               "slowed", "lofi", "chiptune", "cover", "demo", "extended_mix", "fan_edit", "medley",
                               "translation", "orchestral", "piano", "a_cappella", "mashup", "unplugged"})  # fmt: skip


@dataclass(slots=True)
class Item:
    """What rules read about one requirement."""

    title: str = ""
    artist: str = ""
    artist_id: str | None = None
    release_group_id: str | None = None
    edition_id: str | None = None
    versions: set[str] = field(default_factory=set)
    primary_type: str | None = None
    secondary_types: list[str] = field(default_factory=list)
    edition_kinds: list[str] = field(default_factory=list)
    status: str | None = None
    country: str | None = None
    language: str | None = None
    release_date: str | None = None
    release_year: int | None = None
    duration_s: int | None = None
    bonus: bool = False
    media_kind: str = "audio"
    preferred: bool = False
    genres: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    # Phase 37 (Sonara Watch): the recording is out since (a pre-released single, WC22) and whether a provider lists
    # the edition's whole tracklist (a month or year date counts once its period began, decisions 8)
    available_since: str | None = None
    listed: bool = False


def _commentary(item: Item, _: dict[str, Any]) -> bool:
    return "commentary" in item.title.casefold() or "commentary" in item.versions


def _interview(item: Item, _: dict[str, Any]) -> bool:
    return "interview" in item.secondary_types or "interview" in item.title.casefold()


def _language(item: Item, ctx: dict[str, Any]) -> bool:
    wanted = ctx.get("preferred_language")
    other = bool(wanted and item.language and item.language.casefold() != str(wanted).casefold())
    return "translation" in item.versions or other


def _has(version: str) -> Callable[[Item, dict[str, Any]], bool]:
    return lambda item, _: version in item.versions


PRESETS: dict[str, tuple[str, Callable[[Item, dict[str, Any]], bool]]] = {
    "live_recordings": ("Live recordings", _has("live")),
    "live_albums": ("Live albums", lambda i, _: "live" in i.secondary_types),
    "karaoke": ("Karaoke", _has("karaoke")),
    "instrumental": ("Instrumental versions", _has("instrumental")),
    "clean": ("Clean versions", lambda i, _: "clean" in i.versions or "clean" in i.edition_kinds),
    "explicit": ("Explicit versions", lambda i, _: "explicit" in i.versions or "explicit" in i.edition_kinds),
    "radio_edits": ("Radio edits", _has("radio_edit")),
    "remasters": ("Remasters", lambda i, _: "remastered" in i.versions or "remastered" in i.edition_kinds),
    "re_recordings": ("Re-recordings", _has("re_recorded")),
    "commentary": ("Commentary tracks", _commentary),
    "interviews": ("Interviews", _interview),
    "regional_duplicates": (
        "Regional duplicates",
        lambda i, _: "regional" in i.edition_kinds and not i.preferred,
    ),
    "unofficial": ("Unofficial releases", lambda i, _: i.status in ("promotion", "bootleg", "pseudo")),
    "bootlegs": ("Bootlegs", lambda i, _: i.status == "bootleg"),
    "compilation_appearances": ("Compilation appearances", lambda i, _: "compilation" in i.secondary_types),
    "music_videos": ("Music videos", lambda i, _: i.media_kind == "video"),
    "alternative_language": ("Alternative-language recordings", _language),
}

# --- the field catalogue of the condition tree (operators are Flow's, as in storage/routing.py) ------------------

TEXT_OPS = (
    "eq",
    "ne",
    "contains",
    "not_contains",
    "starts_with",
    "ends_with",
    "matches",
    "exists",
    "not_exists",
)
LIST_OPS = ("contains", "not_contains", "matches", "empty", "not_empty")
NUMBER_OPS = ("gt", "gte", "lt", "lte", "eq", "ne", "between", "exists", "not_exists")
BOOLEAN_OPS = ("eq", "ne")
ENUM_OPS = ("eq", "ne", "in", "not_in")
NO_VALUE = frozenset({"exists", "not_exists", "empty", "not_empty"})
MAX_DEPTH, MAX_CHILDREN, MAX_COMPARISONS, MAX_TEXT, MAX_LIST = 10, 50, 100, 500, 100


@dataclass(frozen=True, slots=True)
class RuleField:
    id: str
    label: str
    type: str  # what the editor shows: text, number, boolean, enum
    kind: str  # how it's compared: text, list, number, boolean, enum
    ops: tuple[str, ...]
    options: tuple[tuple[str, str], ...] | None = None
    help: str | None = None

    def out(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "label": self.label, "type": self.type, "ops": list(self.ops)}
        if self.options is not None:
            data["options"] = [{"value": v, "label": label} for v, label in self.options]
        if self.help:
            data["help"] = self.help
        return data


def _labels(values: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    return tuple((v, v.replace("_", " ").capitalize()) for v in values)


_FIELD_LIST = (
    RuleField("release_year", "Release year", "number", "number", NUMBER_OPS),
    RuleField("release_country", "Release country", "text", "text", TEXT_OPS, None, "An ISO country code, like GB."),
    RuleField("release_language", "Release language", "text", "text", TEXT_OPS, None, "A language code, like en."),
    RuleField("release_status", "Release status", "enum", "enum", (*ENUM_OPS, "exists", "not_exists"),
              _labels(EDITION_STATUSES)),
    RuleField("release_type", "Release type", "enum", "enum", (*ENUM_OPS, "exists", "not_exists"),
              _labels(RELEASE_PRIMARY_TYPES)),
    RuleField("secondary_types", "Secondary release types", "text", "list", LIST_OPS, None,
              "Live, compilation, soundtrack, remix, demo…"),
    RuleField("edition_kinds", "Edition", "text", "list", LIST_OPS, None,
              "Deluxe, expanded, anniversary, remastered, regional, explicit, clean, bonus…"),
    RuleField("duration_s", "Recording duration (seconds)", "number", "number", NUMBER_OPS),
    RuleField("version", "Recording version", "text", "list", LIST_OPS, None,
              "Version types written in the title, like live or remix."),
    RuleField("title", "Title", "text", "text", TEXT_OPS),
    RuleField("artist", "Artist", "text", "text", TEXT_OPS),
    RuleField("bonus", "Bonus track", "boolean", "boolean", BOOLEAN_OPS),
    RuleField("media_kind", "Media", "enum", "enum", ENUM_OPS, (("audio", "Audio"), ("video", "Video"))),
    RuleField("genre", "Genre", "text", "list", LIST_OPS, None, "The artist's genres in your library."),
    RuleField("tag", "Custom tag", "text", "list", LIST_OPS, None, "Tags on the recording that satisfies it."),
)  # fmt: skip
FIELDS: dict[str, RuleField] = {f.id: f for f in _FIELD_LIST}


def field_catalogue() -> list[dict[str, Any]]:
    return [f.out() for f in _FIELD_LIST]


def presets_out() -> list[dict[str, str]]:
    return [{"key": key, "label": label} for key, (label, _) in PRESETS.items()]


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _value_problem(spec: RuleField, op: str, value: Any) -> str | None:
    if value is None:
        return "enter a value to compare with"
    if op in ("in", "not_in"):
        if not isinstance(value, list) or not value or len(value) > MAX_LIST:
            return f"choose 1 to {MAX_LIST} values"
        return (
            None
            if all(isinstance(v, str) and 0 < len(v) <= MAX_TEXT for v in value)
            else "values must be text"
        )
    if op == "between":
        if not isinstance(value, list) or len(value) != 2 or not all(_number(v) for v in value):
            return "“between” needs two numbers: [from, to]"
        return None
    if spec.kind == "number":
        return None if _number(value) else "enter a number"
    if spec.kind == "boolean":
        return None if isinstance(value, bool) else "choose yes or no"
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT:
        return f"enter text of 1 to {MAX_TEXT} characters"
    return None


def validate_conditions(tree: Any) -> list[str]:
    """Problems with a condition tree (empty when it's fine; ``None`` and ``{}`` exclude nothing)."""
    if tree is None or tree == {}:
        return []
    problems: list[str] = []
    counter = [0]

    def walk(node: Any, path: str, depth: int) -> None:
        where = f"{path}: " if path else ""
        if depth > MAX_DEPTH:
            problems.append(f"{where}conditions can be nested at most {MAX_DEPTH} levels deep")
            return
        if not isinstance(node, dict):
            problems.append(f"{where}a condition must be an object")
            return
        groups = [k for k in ("all", "any", "not") if k in node]
        if groups:
            if len(node) != 1:
                problems.append(f"{where}a group has exactly one of all, any or not")
                return
            key = groups[0]
            if key == "not":
                walk(node["not"], f"{path}.not" if path else "not", depth + 1)
                return
            children = node[key]
            if not isinstance(children, list) or len(children) > MAX_CHILDREN:
                problems.append(f"{where}“{key}” must be a list of at most {MAX_CHILDREN} conditions")
                return
            for i, child in enumerate(children):
                walk(child, f"{path}.{key}[{i}]" if path else f"{key}[{i}]", depth + 1)
            return
        counter[0] += 1
        if counter[0] > MAX_COMPARISONS:
            if counter[0] == MAX_COMPARISONS + 1:
                problems.append(f"a condition tree can have at most {MAX_COMPARISONS} comparisons")
            return
        unknown = set(node) - {"field", "op", "value"}
        if unknown:
            problems.append(f"{where}unknown keys: {', '.join(sorted(map(str, unknown)))}")
            return
        spec = FIELDS.get(str(node.get("field"))) if isinstance(node.get("field"), str) else None
        if spec is None:
            problems.append(f"{where}choose one of the requirement fields")
            return
        op = node.get("op")
        if op not in spec.ops:
            problems.append(f"{where}“{spec.label}” can't use the operator {op!r}")
            return
        if op not in NO_VALUE:
            problem = _value_problem(spec, str(op), node.get("value"))
            if problem:
                problems.append(f"{where}{problem}")

    walk(tree, "", 0)
    return problems


class Rules(BaseModel):
    """A collection's or profile's exclusion rules."""

    model_config = ConfigDict(extra="forbid")

    presets: list[str] = Field(default_factory=list, max_length=len(PRESETS))
    artist_ids: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    release_group_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    edition_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    genres: list[str] = Field(default_factory=list, max_length=50)
    tags: list[str] = Field(default_factory=list, max_length=50)
    rules: dict[str, Any] | None = None

    @field_validator("presets")
    @classmethod
    def _presets(cls, value: list[str]) -> list[str]:
        unknown = [v for v in value if v not in PRESETS]
        if unknown:
            raise ValueError(f"unknown presets: {', '.join(unknown)}; choose among {', '.join(PRESETS)}")
        return sorted(set(value))

    @field_validator("genres", "tags")
    @classmethod
    def _names(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(v.strip()[:100] for v in value if isinstance(v, str) and v.strip()))

    @field_validator("rules")
    @classmethod
    def _tree(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if not value:
            return None
        problems = validate_conditions(value)
        if problems:
            raise ValueError("; ".join(problems[:5]))
        return value


def clean(raw: Any) -> dict[str, Any]:
    """Checked exclusion rules as stored (``ValueError`` with the problems otherwise)."""
    if not isinstance(raw, dict):
        raise ValueError("exclusions are an object")
    try:
        parsed = Rules.model_validate(raw)
    except ValidationError as exc:
        problems = [f"{'.'.join(str(p) for p in e['loc'])}: {str(e['msg']).removeprefix('Value error, ')}"
                    for e in exc.errors()]  # fmt: skip
        raise ValueError("; ".join(problems)) from exc
    return parsed.model_dump(mode="json", exclude_defaults=True)


def _parse(raw: Any) -> Rules:
    try:
        return Rules.model_validate(raw) if isinstance(raw, dict) else Rules()
    except ValidationError:
        return Rules()  # stored rules that no longer validate exclude nothing (never break a rebuild)


# --- evaluation --------------------------------------------------------------------------------------------------


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now


def _actual(spec: RuleField, item: Item) -> Any:
    return {
        "release_year": item.release_year, "release_country": item.country, "release_language": item.language,
        "release_status": item.status, "release_type": item.primary_type, "secondary_types": item.secondary_types,
        "edition_kinds": item.edition_kinds, "duration_s": item.duration_s, "version": sorted(item.versions),
        "title": item.title, "artist": item.artist, "bonus": item.bonus, "media_kind": item.media_kind,
        "genre": item.genres, "tag": item.tags,
    }.get(spec.id)  # fmt: skip


def _compare(spec: RuleField, op: str, actual: Any, value: Any) -> bool:
    from sonara.services.flow.conditions import apply
    from sonara.services.flow.context import EvalContext

    if spec.kind == "enum" and op in ("eq", "ne", "in", "not_in"):
        have = str(actual).casefold() if actual is not None else None
        wanted = value if isinstance(value, list) else [value]
        hit = have is not None and any(str(v).casefold() == have for v in wanted if v is not None)
        return hit if op in ("eq", "in") else not hit
    try:
        return bool(apply(op, actual, value, spec.kind, cast(EvalContext, _Clock(utcnow()))))
    except Exception:  # a value that can't be compared never matches (and never breaks a rebuild)
        return False


def matches(tree: Any, item: Item, depth: int = 0) -> bool:
    """Whether a (valid) condition tree holds for an item; an empty tree matches nothing here."""
    if not tree or depth > MAX_DEPTH or not isinstance(tree, dict):
        return False
    if "all" in tree:
        children = tree["all"][:MAX_CHILDREN]
        return bool(children) and all(matches(c, item, depth + 1) for c in children)
    if "any" in tree:
        return any(matches(c, item, depth + 1) for c in tree["any"][:MAX_CHILDREN])
    if "not" in tree:
        return not matches(tree["not"], item, depth + 1)
    spec = FIELDS.get(str(tree.get("field"))) if isinstance(tree.get("field"), str) else None
    op = tree.get("op")
    if spec is None or op not in spec.ops:
        return False
    return _compare(spec, str(op), _actual(spec, item), tree.get("value"))


def reason_for(item: Item, rules: list[Rules], ctx: dict[str, Any]) -> str | None:
    """Why the rules exclude an item (``preset:<key>``, ``artist``, ``release``, ``genre``, ``tag``, ``rule``), or
    None."""
    for r in rules:
        for key in r.presets:
            if PRESETS[key][1](item, ctx):
                return f"preset:{key}"
        if item.artist_id and item.artist_id in {str(a) for a in r.artist_ids}:
            return "artist"
        if (item.release_group_id and item.release_group_id in {str(g) for g in r.release_group_ids}) or (
            item.edition_id and item.edition_id in {str(e) for e in r.edition_ids}
        ):
            return "release"
        if r.genres and {g.casefold() for g in item.genres} & {g.casefold() for g in r.genres}:
            return "genre"
        if r.tags and {t.casefold() for t in item.tags} & {t.casefold() for t in r.tags}:
            return "tag"
        if r.rules and matches(r.rules, item):
            return "rule"
    return None


def mode_reason(item: Item, mode: dict[str, Any]) -> str | None:
    """Why the monitoring mode leaves an item out (``mode:<what>``), or None."""
    if not mode:
        return None
    started: str | None = mode.get("started")
    when = item.release_date
    if started and when:
        later = (
            when[: len(started)] > started[: len(when)]
        )  # a year or month counts when wholly after the start
        if later and not mode.get("future"):
            return "mode:future_releases_off"
        if not later and not mode.get("existing"):
            return "mode:existing_releases_off"
    elif not when and not mode.get("existing"):
        return "mode:existing_releases_off"
    if when and _not_out(item):
        return "mode:not_released_yet"  # announced releases are placeholders until their day
    if mode.get("studio") and item.secondary_types:
        return "mode:not_a_studio_album"
    if item.bonus and not item.preferred and not mode.get("bonus"):
        return "mode:bonus_track"
    if not mode.get("alternatives") and item.versions & ALTERNATIVE_TYPES:
        return "mode:alternative_recording"
    if not mode.get("videos") and item.media_kind == "video":
        return "mode:videos_off"
    return None


def _not_out(item: Item) -> bool:
    """Whether an item's release is still to come (decisions 8, WC11): a day date before its day; a month or a year
    before the period ends (or begins, when a provider lists the tracklist). A recording already out on an earlier
    release (a single before its album) is out (WC22). Days are UTC (Sonara Watch's clock)."""
    from sonara.services.watch import clock, lifecycle

    today = clock.today_utc()
    if lifecycle.date_out(item.available_since, today):
        return False
    return not lifecycle.date_out(item.release_date, today, listed=item.listed)


def _rules_for(db: Session, collection: Collection) -> tuple[list[Rules], dict[str, Any]]:
    """The collection's own rules, then its profile's (else the owner's default profile's); and their context."""
    from sonara.services.collections import monitoring

    found = [_parse((collection.definition or {}).get("exclusions"))]
    profile = db.get(CollectionProfile, collection.profile_id) if collection.profile_id else None
    if profile is None and collection.owner_id is not None:
        profile = monitoring._usable_profile(db, collection.owner_id,
                                             monitoring.prefs(db, collection.owner_id).get("default_profile_id"))  # fmt: skip
    data = profile.settings if profile is not None else {}
    if isinstance(data.get("exclusions"), dict):
        found.append(_parse(data["exclusions"]))
    return found, {"preferred_language": data.get("preferred_language"),
                   "include_bonus_tracks": data.get("include_bonus_tracks")}  # fmt: skip


def _mode_for(db: Session, collection: Collection, ctx: dict[str, Any]) -> dict[str, Any]:
    from sonara.services.collections import monitoring

    if collection.monitoring == "disabled":
        return {}
    eff = monitoring.effective_for_collection(db, collection)
    started = None
    if collection.kind == "artist" and collection.owner_id is not None:
        follow = db.scalar(
            select(FollowedArtist).where(FollowedArtist.collection_id == collection.id).limit(1)
        )
        if follow is not None and follow.monitoring_started_at is not None:
            started = follow.monitoring_started_at.date().isoformat()
    if started is None and collection.kind == "artist":
        started = collection.created_at.date().isoformat() if collection.created_at else None
    mode = str(eff["mode"].value)
    return {
        "started": started if collection.kind == "artist" else None,
        "existing": bool(eff["existing"].value) if collection.kind == "artist" else True,
        "future": bool(eff["future"].value) if collection.kind == "artist" else True,
        "studio": mode == "studio",
        "bonus": mode == "completionist" or bool(ctx.get("include_bonus_tracks")),
        "alternatives": bool(eff["alternatives"].value),
        "videos": bool(eff["videos"].value),
    }  # fmt: skip


def _items(db: Session, collection: Collection, rows: list[Any], want_genres: bool,
           want_tags: bool) -> list[tuple[CollectionRequirement, Item]]:  # fmt: skip
    from sonara.services.versions import detect

    group_default = db.get(ReleaseGroup, collection.release_group_id) if collection.release_group_id else None
    artist_ids = {r[0].artist_id for r in rows if r[0].artist_id}
    genres: dict[uuid.UUID, set[str]] = {}
    tags: dict[uuid.UUID, set[str]] = {}
    if want_genres and artist_ids:
        from sonara.models import Genre, TrackArtist, TrackGenre

        for artist_id, name in db.execute(select(TrackArtist.artist_id, Genre.name)
                                          .join(TrackGenre, TrackGenre.track_id == TrackArtist.track_id)
                                          .join(Genre, Genre.id == TrackGenre.genre_id)
                                          .where(TrackArtist.artist_id.in_(artist_ids)).distinct()):  # fmt: skip
            genres.setdefault(artist_id, set()).add(name)
    satisfied = {r[0].satisfied_track_id for r in rows if r[0].satisfied_track_id}
    if want_tags and satisfied:
        from sonara.models import Tag, TrackTag

        for track_id, name in db.execute(select(TrackTag.track_id, Tag.name).join(Tag, Tag.id == TrackTag.tag_id)
                                         .where(TrackTag.track_id.in_(satisfied))):  # fmt: skip
            tags.setdefault(track_id, set()).add(name)
    out = []
    for req, edition, group, slot in rows:
        group = group or (group_default if req.edition_id is None or edition is None else None)
        versions = set(detect.parse(req.title or "").slugs) - {"original", "unknown"}
        allowed = (req.version_constraint or {}).get("allowed")
        if isinstance(allowed, list):
            versions |= {str(v) for v in allowed if v and v != "original"}
        date_text = (edition.release_date if edition is not None and edition.release_date else None) or (
            group.first_release_date if group is not None else None
        )
        year = (edition.release_year if edition is not None else None) or (
            group.first_release_year if group is not None else None
        )
        item = Item(
            title=req.title or "", artist=req.artist_name or "",
            artist_id=str(req.artist_id) if req.artist_id else None,
            release_group_id=str(group.id) if group is not None else None,
            edition_id=str(req.edition_id) if req.edition_id else None, versions=versions,
            primary_type=group.primary_type if group is not None else None,
            secondary_types=list(group.secondary_types or []) if group is not None else [],
            edition_kinds=list(edition.edition_kinds or []) if edition is not None else [],
            status=edition.status if edition is not None else None,
            country=edition.country if edition is not None else None,
            language=edition.language if edition is not None else None,
            release_date=date_text, release_year=year,
            duration_s=(req.length_ms // 1000) if req.length_ms else None,
            bonus=bool(slot.is_bonus) if slot is not None else False,
            media_kind="video" if req.kind == "video" or (slot is not None and slot.media_kind == "video") else "audio",
            preferred=bool(collection.edition_id and req.edition_id == collection.edition_id),
            genres=sorted(genres.get(req.artist_id, set())) if req.artist_id else [],
            tags=sorted(tags.get(req.satisfied_track_id, set())) if req.satisfied_track_id else [],
            available_since=(slot.available_since if slot is not None else None) or (
                edition.available_since if edition is not None else None),
            listed=edition is not None and edition.catalog_state == "complete",
        )  # fmt: skip
        out.append((req, item))
    return out


def _uses(rules: list[Rules], field_id: str, listed: str) -> bool:
    import json

    return any(getattr(r, listed) or (r.rules and f'"{field_id}"' in json.dumps(r.rules)) for r in rules)


def evaluate(db: Session, collection: Collection) -> int:
    """Apply the collection's exclusion rules to its requirements (after a rebuild); returns how many changed state.
    Requirements excluded or restored by a person keep that decision."""
    rules, ctx = _rules_for(db, collection)
    mode = _mode_for(db, collection, ctx)
    rows = list(db.execute(
        select(CollectionRequirement, ReleaseEdition, ReleaseGroup, ReleaseEditionTrack)
        .outerjoin(ReleaseEdition, ReleaseEdition.id == CollectionRequirement.edition_id)
        .outerjoin(ReleaseGroup, ReleaseGroup.id == ReleaseEdition.release_group_id)
        .outerjoin(ReleaseEditionTrack, ReleaseEditionTrack.id == CollectionRequirement.edition_track_id)
        .where(CollectionRequirement.collection_id == collection.id,
               CollectionRequirement.decided_by_id.is_(None),
               CollectionRequirement.state != "ignored",
               CollectionRequirement.source.in_(RULE_SOURCES))
    ).tuples())  # fmt: skip
    if not rows:
        return 0
    items = _items(db, collection, rows, _uses(rules, "genre", "genres"), _uses(rules, "tag", "tags"))
    now, changed = utcnow(), 0
    for req, item in items:
        reason = reason_for(item, rules, ctx) or mode_reason(item, mode)
        state = "excluded" if reason else "eligible"
        if req.state != state or (state == "excluded" and req.exclusion_reason != reason):
            req.state, req.exclusion_reason, req.state_changed_at = state, reason, now
            changed += 1
    db.flush()
    return changed


def apply(db: Session, user: User, collection: Collection, requirement_ids: list[uuid.UUID], action: str, *,
          reason: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``POST /collections/{id}/requirements/actions``: exclude, ignore or restore requirements by hand
    (``exclusion_reason`` ``user`` or ``reason``). Returns ``{items: [{requirement_id, ok, state, message}]}``."""
    if action not in ACTIONS:
        raise ValidationFailed({"action": [f"one of {', '.join(ACTIONS)}"]})
    ids = list(dict.fromkeys(requirement_ids))
    rows = {r.id: r for r in db.scalars(select(CollectionRequirement).where(
        CollectionRequirement.collection_id == collection.id, CollectionRequirement.id.in_(ids)))} if ids else {}  # fmt: skip
    note = (reason or "").strip()[:64] or "user"
    now, items, done = utcnow(), [], 0
    for rid in ids:
        row = rows.get(rid)
        if row is None:
            items.append({"requirement_id": str(rid), "ok": False, "state": None,
                          "message": "This requirement isn't in the collection."})  # fmt: skip
            continue
        if action == "restore":
            row.state, row.exclusion_reason = "eligible", None
        else:
            row.state, row.exclusion_reason = ("excluded" if action == "exclude" else "ignored"), note
        row.decided_by_id, row.state_changed_at = user.id, now
        done += 1
        items.append({"requirement_id": str(rid), "ok": True, "state": row.state, "message": None})
    db.flush()
    if done:
        history.record(db, collection, "requirement_restored" if action == "restore" else "requirement_excluded",
                       actor_id=user.id, details={"count": done, "action": action}, merge=True)  # fmt: skip
        from sonara.services.collections import completeness, missing

        for step in (
            lambda: completeness.recompute(db, collection),
            lambda: missing.for_collection(db, collection),
        ):
            with contextlib.suppress(NotSupported):  # the identity and acquisition parts recompute when built
                step()
        events.publish(db, collection, "collection.updated", {"change": "requirements", "changed": ["state"]})
    return {"items": items}
