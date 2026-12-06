"""Storage routing (contract §10): where new content goes, what's copied after import, and the condition engine that
routing rules, migration filters, tiering and rule previews share.

Rules (``storage_routing_rules``) have an action:

* ``place``: new content of the rule's type goes to its location (:func:`choose_location`, :func:`choose_root`);
* ``replicate``: content is copied to the location as an extra copy, right after import (``schedule=on_import``,
  :func:`after_import`) or on a schedule (``jobs.tiering``);
* ``migrate``: content moves to the location on a schedule (tiering; ``jobs.tiering``).

Rules are tried by ``priority`` (lower first). For lossless files, ``lossless`` rules are tried before ``audio``
rules. A rule's location is used only while it's enabled, healthy (circuit closed, not unavailable), read-write,
accepts the content type (``media_types``; empty accepts everything) and has quota left; otherwise the next rule is
tried, then the default. ``acquisition_temp`` and ``transcode_cache`` only ever route to local locations
(:func:`local_dir`).

Conditions
----------
The same tree as Flow conditions: ``{"all": [...]}``, ``{"any": [...]}``, ``{"not": {...}}`` and leaves
``{"field", "op", "value"}`` over the storage field catalogue (:data:`FIELDS`, ``GET /storage/rules/fields``).
Operator names are Flow's (comparisons are Flow's :func:`sonara.services.flow.conditions.apply`); enum fields add
``in`` / ``not_in`` (a list of values). Durations for ``in_last`` / ``not_in_last`` are **seconds** (text such as
``30d`` is accepted too), like Flow. Text comparisons ignore case; ``matches`` is Flow's bounded ``*``/``?`` glob.
Trees are bounded (depth 10, 100 comparisons, 50 children per group). An empty tree matches everything.

Local-only servers pay one cached check (no rules, nothing to do): :func:`choose_location`, :func:`choose_root`
and :func:`after_import` return at once while no enabled rule of that action exists.

Phase 34: files a library scan finds follow ``on_import`` replication rules too (:func:`after_import_many`, called
by the scanner per checkpoint), and so do new music video files (:func:`after_import_video`, ``video`` rules).

Phase 35 (Sonara Collections): the fields ``collection`` (the file's recording belongs to a collection: it satisfies
one of its eligible requirements), ``album_complete`` (its album is complete as Collections counts it) and
``monitored_artist`` (someone monitors one of its artists) make collection replication policies ordinary rules: "copy
this collection's new recordings to R2 on import", "keep completed albums on two providers". The ``collection``
options are system and shared collections (personal ones are private).
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from sqlalchemy import distinct, exists, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioFile,
    Favorite,
    Genre,
    LibraryRoot,
    RecordingVersionAssignment,
    RecordingVersionType,
    StorageLocation,
    StorageProvider,
    StorageRoutingRule,
    Tag,
    Track,
    TrackArtist,
    TrackGenre,
    TrackTag,
    User,
    UserTrackStatistics,
)
from sonara.models.storage import ROUTABLE_CONTENT_TYPES
from sonara.services.storage import health

logger = logging.getLogger("sonara.storage.routing")

LOCAL_ONLY_TYPES = frozenset({"acquisition_temp", "transcode_cache"})
AUDIO_TYPES = frozenset({"audio", "lossless", "archived"})
LOCAL_SUBFOLDERS = {"acquisition_temp": "acquisition-temp", "transcode_cache": "transcode-cache"}


@dataclass
class RouteContext:
    content_type: str
    codec: str | None = None
    container: str | None = None
    bitrate_kbps: int | None = None
    size_bytes: int | None = None
    lossless: bool | None = None
    genres: list[str] = field(default_factory=list)
    artists: list[str] = field(default_factory=list)
    album: str | None = None
    library_root_id: uuid.UUID | None = None
    version_type: str | None = None
    play_count: int | None = None
    last_played_at: datetime | None = None
    favorite: bool | None = None
    tags: list[str] = field(default_factory=list)
    track_id: uuid.UUID | None = None
    # Added by the jobs builder (optional, so the contract's callers are unaffected): when the track was added.
    added_at: datetime | None = None
    # Phase 35 (B4): the collections the recording belongs to (ids as text), its album complete, a monitored artist
    collections: list[str] = field(default_factory=list)
    album_complete: bool | None = None
    monitored_artist: bool | None = None


# --- the field catalogue ------------------------------------------------------------------------------------------

WebType = Literal["text", "number", "bytes", "boolean", "date", "enum"]
Kind = Literal["text", "list", "number", "bytes", "boolean", "date", "enum", "format", "age"]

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
DATE_OPS = ("not_in_last", "in_last", "gt", "lt", "between", "exists", "not_exists")
ENUM_OPS = ("eq", "ne", "in", "not_in")
ALL_OPS = frozenset({*TEXT_OPS, *LIST_OPS, *NUMBER_OPS, *BOOLEAN_OPS, *DATE_OPS, *ENUM_OPS})
NO_VALUE = frozenset({"exists", "not_exists", "empty", "not_empty"})

FORMATS = (("mp3", "MP3"), ("aac", "AAC"), ("opus", "Opus"), ("vorbis", "Ogg Vorbis"), ("flac", "FLAC"),
           ("alac", "ALAC"), ("pcm", "PCM (WAV, AIFF)"), ("wav", "WAV"), ("aiff", "AIFF"), ("ape", "Monkey's Audio"),
           ("wavpack", "WavPack"), ("wma", "WMA"), ("wma_lossless", "WMA Lossless"), ("mpc", "Musepack"),
           ("dsd", "DSD"), ("mp4", "MP4 (container)"), ("ogg", "Ogg (container)"))  # fmt: skip
TIER_OPTIONS = (("hot", "Hot"), ("warm", "Warm"), ("cold", "Cold"), ("archive", "Archive"))

Options = tuple[tuple[str, str], ...] | Callable[[Session], list[tuple[str, str]]] | None


def _library_options(db: Session) -> list[tuple[str, str]]:
    return [(str(r.id), r.name) for r in db.scalars(select(LibraryRoot).order_by(LibraryRoot.name))]


def _location_options(db: Session) -> list[tuple[str, str]]:
    return [
        (str(loc.id), loc.name) for loc in db.scalars(select(StorageLocation).order_by(StorageLocation.name))
    ]


def _collection_options(db: Session) -> list[tuple[str, str]]:
    """System and shared collections (personal collections are private, so server rules can't name them)."""
    from sonara.models import Collection

    rows = db.execute(select(Collection.id, Collection.name, Collection.scope)
                      .where(Collection.scope.in_(("system", "shared")), Collection.state != "archived")
                      .order_by(Collection.name).limit(500))  # fmt: skip
    return [(str(cid), name if scope == "system" else f"{name} (shared)") for cid, name, scope in rows]


def _version_options(db: Session) -> list[tuple[str, str]]:
    rows = db.execute(select(RecordingVersionType.slug, RecordingVersionType.name)
                      .order_by(RecordingVersionType.position, RecordingVersionType.name))  # fmt: skip
    return [(slug, name) for slug, name in rows]


@dataclass(frozen=True)
class RuleField:
    id: str
    label: str
    type: WebType  # what the editor shows
    kind: Kind  # how it's compared
    ops: tuple[str, ...]
    help: str | None = None
    options: Options = None

    def out(self, db: Session) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "label": self.label, "type": self.type, "ops": list(self.ops)}
        if self.help:
            data["help"] = self.help
        options = self.options(db) if callable(self.options) else self.options
        if options is not None:
            data["options"] = [{"value": v, "label": label} for v, label in options]
        return data


_FIELD_LIST = (
    RuleField("format", "Format", "enum", "format", ENUM_OPS, "The codec or the container.", FORMATS),
    RuleField("bitrate_kbps", "Bitrate (kbps)", "number", "number", NUMBER_OPS),
    RuleField("size_bytes", "File size", "bytes", "bytes", NUMBER_OPS, "In bytes."),
    RuleField("lossless", "Lossless", "boolean", "boolean", BOOLEAN_OPS),
    RuleField("genre", "Genre", "text", "list", LIST_OPS, "One of the track's genres."),
    RuleField("artist", "Artist", "text", "list", LIST_OPS, "One of the track's artists (featured too)."),
    RuleField("album", "Album", "text", "text", TEXT_OPS),
    RuleField("library", "Library", "enum", "enum", ENUM_OPS, None, _library_options),
    RuleField("version_type", "Recording version", "enum", "enum", (*ENUM_OPS, "exists", "not_exists"),
              "Not set: an original recording.", _version_options),
    RuleField("play_count", "Play count", "number", "number", NUMBER_OPS, "Plays by everyone on this server."),
    RuleField("last_played_at", "Last played", "date", "date", DATE_OPS,
              "Periods are in seconds (30 days = 2592000). Never played counts as not within any period."),
    RuleField("favorite", "Favorite", "boolean", "boolean", BOOLEAN_OPS, "Liked by anyone on this server."),
    RuleField("tags", "Custom tags", "text", "list", LIST_OPS),
    RuleField("age_days", "Days since added", "number", "age", NUMBER_OPS),
    RuleField("added_at", "Added", "date", "date", DATE_OPS, "Periods are in seconds."),
    RuleField("location", "Stored on", "enum", "enum", ENUM_OPS, "Where the file's primary copy is now.",
              _location_options),
    RuleField("tier", "Storage tier", "enum", "enum", ENUM_OPS, "The tier of the location it's on now.",
              TIER_OPTIONS),
    RuleField("location_free_bytes", "Free space at the destination", "bytes", "bytes",
              ("gt", "gte", "lt", "lte", "exists", "not_exists"),
              "The rule's location: its quota left, or the free disk space of a folder. Unknown for remote "
              "locations without a quota."),
    # Phase 35 (B4): Sonara Collections
    RuleField("collection", "Collection", "enum", "enum", ENUM_OPS,
              "The recording belongs to the collection (it satisfies one of its requirements). System and shared "
              "collections are listed; replicate a personal collection from its page.", _collection_options),
    RuleField("album_complete", "Album is complete", "boolean", "boolean", BOOLEAN_OPS,
              "Every track of its album is in the library, as Sonara Collections counts it."),
    RuleField("monitored_artist", "Artist is monitored", "boolean", "boolean", BOOLEAN_OPS,
              "Someone on this server monitors one of its artists (Collections)."),
)  # fmt: skip
FIELDS: dict[str, RuleField] = {f.id: f for f in _FIELD_LIST}


def field_catalogue(db: Session) -> list[dict[str, Any]]:
    """``GET /storage/rules/fields``."""
    return [f.out(db) for f in _FIELD_LIST]


# --- validation ---------------------------------------------------------------------------------------------------

MAX_DEPTH = 10
MAX_COMPARISONS = 100
MAX_CHILDREN = 50
MAX_TEXT = 500
MAX_LIST = 100


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def validate_conditions(tree: Any) -> list[str]:
    """Problems with a condition tree (empty when it's fine). ``None`` and ``{}`` are fine: they match everything."""
    if tree is None or tree == {}:
        return []
    problems: list[str] = []
    counter = [0]
    _validate(tree, "", 0, counter, problems)
    return problems


def _validate(node: Any, path: str, depth: int, counter: list[int], problems: list[str]) -> None:
    where = f"{path}: " if path else ""
    if depth > MAX_DEPTH:
        problems.append(f"{where}conditions can be nested at most {MAX_DEPTH} levels deep")
        return
    if not isinstance(node, dict):
        problems.append(f"{where}a condition must be an object")
        return
    groups = [key for key in ("all", "any", "not") if key in node]
    if groups:
        if len(node) != 1:
            problems.append(f"{where}a group has exactly one of all, any or not")
            return
        key = groups[0]
        if key == "not":
            _validate(node["not"], f"{path}.not" if path else "not", depth + 1, counter, problems)
            return
        children = node[key]
        if not isinstance(children, list):
            problems.append(f"{where}“{key}” must be a list of conditions")
            return
        if len(children) > MAX_CHILDREN:
            problems.append(f"{where}a group can hold at most {MAX_CHILDREN} conditions")
            return
        for i, child in enumerate(children):
            _validate(child, f"{path}.{key}[{i}]" if path else f"{key}[{i}]", depth + 1, counter, problems)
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
    field_id = node.get("field")
    spec = FIELDS.get(field_id) if isinstance(field_id, str) else None
    if spec is None:
        problems.append(f"{where}choose one of the storage fields")
        return
    op = node.get("op")
    if op not in spec.ops:
        problems.append(f"{where}“{spec.label}” can't use the operator {op!r}")
        return
    if op in NO_VALUE:
        return
    problem = _value_problem(spec, str(op), node.get("value"))
    if problem:
        problems.append(f"{where}{problem}")


def _value_problem(spec: RuleField, op: str, value: Any) -> str | None:
    from sonara.services.flow.conditions import parse_duration
    from sonara.services.flow.expr import parse_date

    if value is None:
        return "enter a value to compare with"
    if op in ("in_last", "not_in_last"):
        seconds = parse_duration(value)
        return None if seconds is not None and seconds > 0 else "enter a period in seconds (more than zero)"
    if op in ("in", "not_in"):
        if not isinstance(value, list) or not value or len(value) > MAX_LIST:
            return f"choose 1 to {MAX_LIST} values"
        return (
            None
            if all(isinstance(v, str) and 0 < len(v) <= MAX_TEXT for v in value)
            else "values must be text"
        )
    if op == "between":
        if not isinstance(value, list) or len(value) != 2:
            return "“between” needs two values: [from, to]"
        return next((p for p in (_scalar_problem(spec, v, parse_date) for v in value) if p), None)
    return _scalar_problem(spec, value, parse_date)


def _scalar_problem(spec: RuleField, value: Any, parse_date: Callable[[Any], Any]) -> str | None:
    if spec.kind in ("number", "bytes", "age"):
        return None if _number(value) else "enter a number"
    if spec.kind == "boolean":
        return None if isinstance(value, bool) else "choose yes or no"
    if spec.kind == "date":
        return (
            None if isinstance(value, str) and parse_date(value) is not None else "enter a date (YYYY-MM-DD)"
        )
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT:
        return f"enter text of 1 to {MAX_TEXT} characters"
    return None


def fields_in(tree: Any) -> set[str]:
    """The fields a (valid) tree uses."""
    found: set[str] = set()

    def walk(node: Any, depth: int) -> None:
        if depth > MAX_DEPTH or not isinstance(node, dict):
            return
        for key in ("all", "any"):
            if isinstance(node.get(key), list):
                for child in node[key][:MAX_CHILDREN]:
                    walk(child, depth + 1)
                return
        if "not" in node:
            walk(node["not"], depth + 1)
            return
        if isinstance(node.get("field"), str):
            found.add(node["field"])

    walk(tree, 0)
    return found


# --- evaluation ---------------------------------------------------------------------------------------------------


class _Clock:
    """What Flow's comparison needs from its context: the time."""

    def __init__(self, now: datetime) -> None:
        self.now = now


class Evaluator:
    """Evaluates condition trees over route contexts. Caches per instance (one rule run, one preview): library roots
    and their locations, and destination free space."""

    def __init__(self, db: Session, *, now: datetime | None = None) -> None:
        self.db = db
        self.now = now or utcnow()
        self._roots: dict[uuid.UUID, tuple[uuid.UUID, str]] | None = None
        self._free: dict[uuid.UUID, int | None] = {}

    def _root_info(self, root_id: uuid.UUID | None) -> tuple[uuid.UUID, str] | None:
        if root_id is None:
            return None
        if self._roots is None:
            rows = self.db.execute(select(LibraryRoot.id, StorageLocation.id, StorageLocation.tier)
                                   .join(StorageLocation, StorageLocation.id == LibraryRoot.storage_location_id))  # fmt: skip
            self._roots = {rid: (lid, tier) for rid, lid, tier in rows}
        return self._roots.get(root_id)

    def free_bytes(self, location: StorageLocation | None) -> int | None:
        if location is None:
            return None
        if location.id not in self._free:
            self._free[location.id] = free_bytes(self.db, location)
        return self._free[location.id]

    def value(self, field_id: str, ctx: RouteContext, destination: StorageLocation | None) -> Any:
        if field_id == "format":
            return [v.lower() for v in (ctx.codec, ctx.container) if v]
        if field_id == "genre":
            return list(ctx.genres)
        if field_id == "artist":
            return list(ctx.artists)
        if field_id == "tags":
            return list(ctx.tags)
        if field_id == "collection":
            return list(ctx.collections)
        if field_id == "library":
            return str(ctx.library_root_id) if ctx.library_root_id else None
        if field_id in ("location", "tier"):
            info = self._root_info(ctx.library_root_id)
            if info is None:
                return None
            return str(info[0]) if field_id == "location" else info[1]
        if field_id == "age_days":
            return None if ctx.added_at is None else max(0, (self.now - ctx.added_at).days)
        if field_id == "location_free_bytes":
            return self.free_bytes(destination)
        attr = {"bitrate_kbps": "bitrate_kbps", "size_bytes": "size_bytes", "lossless": "lossless",
                "album": "album", "version_type": "version_type", "play_count": "play_count",
                "last_played_at": "last_played_at", "favorite": "favorite", "added_at": "added_at",
                "album_complete": "album_complete", "monitored_artist": "monitored_artist"}.get(field_id)  # fmt: skip
        return getattr(ctx, attr) if attr else None

    def matches(self, tree: Any, ctx: RouteContext, *, destination: StorageLocation | None = None) -> bool:
        if tree is None or tree == {}:
            return True
        return self._eval(tree, ctx, destination, 0)

    def _eval(self, node: Any, ctx: RouteContext, destination: StorageLocation | None, depth: int) -> bool:
        if depth > MAX_DEPTH or not isinstance(node, dict):
            return False
        if "all" in node:
            return all(self._eval(c, ctx, destination, depth + 1) for c in node["all"][:MAX_CHILDREN])
        if "any" in node:
            return any(self._eval(c, ctx, destination, depth + 1) for c in node["any"][:MAX_CHILDREN])
        if "not" in node:
            return not self._eval(node["not"], ctx, destination, depth + 1)
        field_id = node.get("field")
        spec = FIELDS.get(field_id) if isinstance(field_id, str) else None
        op = node.get("op")
        if spec is None or op not in spec.ops:
            return False  # validated on save; a field removed since never matches
        return self._compare(spec, str(op), self.value(spec.id, ctx, destination), node.get("value"))

    def _compare(self, spec: RuleField, op: str, actual: Any, value: Any) -> bool:
        from sonara.services.flow.conditions import apply
        from sonara.services.flow.context import EvalContext

        if spec.kind in ("format", "enum") and op in ("eq", "ne", "in", "not_in"):
            have = {
                str(v).casefold() for v in (actual if isinstance(actual, list) else [actual]) if v is not None
            }
            wanted = value if isinstance(value, list) else [value]
            hit = any(str(v).casefold() in have for v in wanted if v is not None)
            return hit if op in ("eq", "in") else not hit
        declared = {"format": "list", "age": "number"}.get(spec.kind, spec.kind)
        ctx = cast(EvalContext, _Clock(self.now))
        try:
            return bool(apply(op, actual, value, declared, ctx))
        except Exception:  # a value that can't be compared never matches (and never breaks a job)
            logger.debug("storage condition not comparable", extra={"field": spec.id, "op": op})
            return False


def matches(db: Session, tree: Any, ctx: RouteContext, *, destination: StorageLocation | None = None) -> bool:
    """Whether a condition tree holds for a context (``destination``: for ``location_free_bytes``)."""
    return Evaluator(db).matches(tree, ctx, destination=destination)


# --- locations ----------------------------------------------------------------------------------------------------


def _provider_kind(db: Session, location: StorageLocation) -> str | None:
    provider = db.get(StorageProvider, location.provider_id)
    return provider.kind if provider is not None else None


def free_bytes(db: Session, location: StorageLocation) -> int | None:
    """Room left on a location: its quota left, and for local folders also the disk's free space (the smaller).
    ``None`` when unknown (a remote location without a quota)."""
    left: int | None = None
    if location.quota_bytes:
        left = max(0, int(location.quota_bytes) - int(location.used_bytes or 0))
    if location.base_path and _provider_kind(db, location) == "local":
        with contextlib.suppress(OSError):
            disk = shutil.disk_usage(location.base_path).free
            left = disk if left is None else min(left, disk)
    return left


def accepts(location: StorageLocation, content_type: str) -> bool:
    """Whether a location takes content of a type (empty ``media_types``: everything)."""
    types = set(location.media_types or [])
    if not types:
        return True
    if content_type in types:
        return True
    return content_type == "lossless" and "audio" in types


def healthy(location: StorageLocation) -> bool:
    return location.enabled and location.health_status != "unavailable" and not health.is_open(location.id)


def unusable_reason(
    db: Session, location: StorageLocation, content_type: str, *, size: int | None = None
) -> str | None:
    """Why new content can't go to ``location`` now (None: it can)."""
    if not location.enabled:
        return "it's disabled"
    if location.mode != "read_write":
        return "it's read-only"
    if not healthy(location):
        return "it's unavailable right now"
    if not accepts(location, content_type):
        return "it doesn't take this kind of content"
    if content_type in LOCAL_ONLY_TYPES and _provider_kind(db, location) != "local":
        return "this kind of content needs a folder on this server"
    if location.quota_bytes:
        used = int(location.used_bytes or 0)
        if used + int(size or 0) >= int(location.quota_bytes):
            return "its quota is used up"
    if content_type in AUDIO_TYPES:
        root = db.scalar(select(LibraryRoot).where(LibraryRoot.storage_location_id == location.id))
        if root is not None and (root.read_only or not root.managed):
            return f"its library “{root.name}” isn't a managed, writable library"
    return None


# --- rules --------------------------------------------------------------------------------------------------------

_FLAG_TTL_S = 30.0
_flags: dict[str, tuple[float, bool]] = {}
_flags_lock = threading.Lock()


def invalidate() -> None:
    """Forget cached rule flags and local folders (after rules change; tests)."""
    with _flags_lock:
        _flags.clear()
        _local_dirs.clear()


def _any_rules(db: Session, action: str, *, on_import: bool = False) -> bool:
    key = f"{action}:{on_import}"
    with _flags_lock:
        cached = _flags.get(key)
        if cached is not None and time.monotonic() - cached[0] < _FLAG_TTL_S:
            return cached[1]
    stmt = exists().where(StorageRoutingRule.action == action, StorageRoutingRule.enabled.is_(True))
    if on_import:
        stmt = stmt.where(StorageRoutingRule.schedule == "on_import")
    value = bool(db.scalar(select(stmt)))
    with _flags_lock:
        _flags[key] = (time.monotonic(), value)
    return value


def content_types_for(ctx: RouteContext) -> tuple[str, ...]:
    """Rule content types tried for a context, in order (lossless rules first for lossless audio)."""
    if ctx.content_type == "lossless" or (ctx.content_type == "audio" and ctx.lossless):
        return ("lossless", "audio")
    return (ctx.content_type,)


def rules(db: Session, action: str, content_types: Sequence[str], *, schedule: str | None = None
          ) -> list[StorageRoutingRule]:  # fmt: skip
    """Enabled rules of an action for content types, in the order they're tried."""
    stmt = select(StorageRoutingRule).where(StorageRoutingRule.action == action,
                                            StorageRoutingRule.enabled.is_(True),
                                            StorageRoutingRule.content_type.in_(list(content_types)))  # fmt: skip
    if schedule is not None:
        stmt = stmt.where(StorageRoutingRule.schedule == schedule)
    found = list(db.scalars(stmt))
    order = {ct: i for i, ct in enumerate(content_types)}
    found.sort(key=lambda r: (order.get(r.content_type, 99), r.priority, r.created_at))
    return found


def choose_location(
    db: Session, ctx: RouteContext, *, default: StorageLocation | None
) -> StorageLocation | None:
    """Where new content of ``ctx.content_type`` goes: the first enabled ``place`` rule (by priority; ``lossless``
    rules before ``audio`` ones for lossless files) whose conditions match and whose location can take it now;
    otherwise ``default``."""
    if ctx.content_type not in ROUTABLE_CONTENT_TYPES or not _any_rules(db, "place"):
        return default
    evaluator = Evaluator(db)
    for rule in rules(db, "place", content_types_for(ctx)):
        location = db.get(StorageLocation, rule.location_id)
        if location is None:
            continue
        reason = unusable_reason(db, location, rule.content_type, size=ctx.size_bytes)
        if reason is not None:
            logger.info("storage rule skipped", extra={"rule_id": str(rule.id), "reason": reason})
            continue
        if evaluator.matches(rule.conditions, ctx, destination=location):
            return location
    return default


def choose_root(db: Session, ctx: RouteContext, *, default: LibraryRoot) -> LibraryRoot:
    """The library root new audio (``audio``, ``lossless``, ``archived``) is placed in: the root of the location
    :func:`choose_location` picks (a managed root is created on it when it has none), otherwise ``default``."""
    if ctx.content_type not in AUDIO_TYPES:
        return default
    location = choose_location(db, ctx, default=None)
    if location is None or location.id == default.storage_location_id:
        return default
    try:
        return ensure_root(db, location)
    except Conflict as exc:
        logger.info("storage rule location can't hold a library", extra={"location_id": str(location.id),
                                                                         "reason": exc.message})  # fmt: skip
        return default


def ensure_root(db: Session, location: StorageLocation, *, actor: User | None = None) -> LibraryRoot:
    """The library root of a location, creating a managed one when it has none (a general location becomes a
    library location). Local folders get a root at their folder; remote locations a ``storage://<id>`` root. New
    roots use the default organization template."""
    from sonara.services import audit
    from sonara.services.storage import media

    root = db.scalar(select(LibraryRoot).where(LibraryRoot.storage_location_id == location.id))
    if root is not None:
        return root
    if location.mode != "read_write":
        raise Conflict(f"The location “{location.name}” is read-only, so it can't hold a managed library.")
    if location.media_types and not (set(location.media_types) & AUDIO_TYPES):
        raise Conflict(f"The location “{location.name}” doesn't take audio.")
    kind = _provider_kind(db, location)
    if kind == "local":
        if not location.base_path:
            raise Conflict(f"The location “{location.name}” has no folder.")
        path = location.base_path
        Path(path).mkdir(parents=True, exist_ok=True)
    else:
        path = media.remote_root_path(location.id)
    root = LibraryRoot(name=location.name[:100], path=path, read_only=False, managed=True, enabled=True,
                       excluded_patterns=[], storage_location_id=location.id)  # fmt: skip
    db.add(root)
    location.purpose = "library"
    location.playback_allowed = True  # Phase 36: a library always plays
    db.flush()
    audit.record(db, "library_root.create", actor=actor, target_type="library_root", target_id=root.id,
                 details={"path": root.path, "managed": True, "storage_location_id": str(location.id),
                          "reason": "storage"})  # fmt: skip
    media.invalidate_remote_flag()
    return root


def in_migration() -> bool:
    """Phase 38 (Sonara Migration, MD25/MX15): whether a migration's work is running (``migrate.context.active``):
    files it adopts or imports follow no ``on_import`` rule and get no variants until an administrator approves
    replication for them after the job (``migrate.media.replicate_adopted``)."""
    from sonara.services.migrate import context as migration_context

    return migration_context.active() is not None


def after_import(db: Session, audio: AudioFile) -> None:
    """Run ``on_import`` replication rules for a file that just entered the library: each matching rule gets the file
    added to its open on-import replication job (one per rule, so imports in a row are copied together). Phase 34:
    its stored streaming variants are queued too when ``storage_streaming.variants_on_import`` is on. Nothing during
    a migration (:func:`in_migration`)."""
    from sonara.services.storage import variants

    if in_migration():
        return
    variants.after_import(db, audio)
    if not _any_rules(db, "replicate", on_import=True):
        return
    ctx = context_for(db, audio)
    found = rules(db, "replicate", content_types_for(ctx), schedule="on_import")
    if not found:
        return
    from sonara.services.storage.jobs import replication

    evaluator = Evaluator(db)
    primary_location = db.scalar(
        select(LibraryRoot.storage_location_id).where(LibraryRoot.id == audio.library_root_id)
    )
    for rule in found:
        location = db.get(StorageLocation, rule.location_id)
        if location is None or location.id == primary_location:
            continue
        if unusable_reason(db, location, rule.content_type, size=audio.size_bytes) is not None:
            continue
        if evaluator.matches(rule.conditions, ctx, destination=location):
            replication.add_on_import(db, rule, audio)


def after_import_many(db: Session, audio_ids: Collection[uuid.UUID]) -> int:
    """:func:`after_import` for many files at once (files a library scan found): the rules are read once and the
    contexts are built in batches. Returns how many files were added to on-import jobs. One cached check while no
    ``on_import`` rule exists. Nothing during a migration (:func:`in_migration`)."""
    if not audio_ids or in_migration() or not _any_rules(db, "replicate", on_import=True):
        return 0
    from sonara.services.storage.jobs import replication

    by_type = {ct: rules(db, "replicate", (ct,), schedule="on_import") for ct in ("audio", "lossless")}
    if not by_type["audio"] and not by_type["lossless"]:
        return 0
    evaluator = Evaluator(db)
    roots = {r.id: r.storage_location_id for r in db.scalars(select(LibraryRoot))}
    locations: dict[uuid.UUID, StorageLocation | None] = {}
    added = 0
    ids = list(dict.fromkeys(audio_ids))
    for start in range(0, len(ids), 1000):
        audios = list(db.scalars(select(AudioFile).where(AudioFile.id.in_(ids[start : start + 1000]),
                                                         AudioFile.status == "present")))  # fmt: skip
        contexts = contexts_for(db, audios)
        for audio in audios:
            ctx = contexts[audio.id]
            found = [*by_type["lossless"], *by_type["audio"]] if ctx.lossless else by_type["audio"]
            for rule in found:
                if rule.location_id not in locations:
                    locations[rule.location_id] = db.get(StorageLocation, rule.location_id)
                location = locations[rule.location_id]
                if location is None or location.id == roots.get(audio.library_root_id):
                    continue
                if unusable_reason(db, location, rule.content_type, size=audio.size_bytes) is not None:
                    continue
                if evaluator.matches(rule.conditions, ctx, destination=location) and \
                        replication.add_on_import(db, rule, audio) is not None:  # fmt: skip
                    added += 1
    return added


def after_import_video(db: Session, video: Any) -> int:
    """``on_import`` replication rules for a music video file that just arrived (an upload, a download or a file the
    videos folder scan found). Returns how many rules took it. Nothing during a migration (:func:`in_migration`)."""
    if in_migration() or not _any_rules(db, "replicate", on_import=True):
        return 0
    found = rules(db, "replicate", ("video",), schedule="on_import")
    if not found:
        return 0
    from sonara.services.storage.jobs import replication

    added = 0
    for rule in found:
        location = db.get(StorageLocation, rule.location_id)
        if location is None or location.id == video.storage_location_id:
            continue
        if unusable_reason(db, location, "video", size=video.size_bytes) is not None:
            continue
        if replication.add_on_import(db, rule, video) is not None:
            added += 1
    return added


# --- contexts -----------------------------------------------------------------------------------------------------


def context_for(db: Session, audio: AudioFile) -> RouteContext:
    """The routing context of an audio file, built from the database in one query."""
    return contexts_for(db, [audio])[audio.id]


def contexts_for(
    db: Session, audios: Sequence[AudioFile], *, fields: Collection[str] | None = None
) -> dict[uuid.UUID, RouteContext]:
    """Routing contexts of many audio files: one query per 1,000 tracks. ``fields`` limits what's read to what a
    condition tree uses (``None``: everything)."""
    out = {a.id: _base_context(a) for a in audios}
    track_ids = list(dict.fromkeys(a.track_id for a in audios if a.track_id is not None))
    if not track_ids:
        return out
    by_track: dict[uuid.UUID, dict[str, Any]] = {}
    for start in range(0, len(track_ids), 1000):
        by_track.update(_track_values(db, track_ids[start : start + 1000], fields))
    for audio in audios:
        values = by_track.get(audio.track_id) if audio.track_id else None
        if values:
            ctx = out[audio.id]
            for key, value in values.items():
                setattr(ctx, key, value)
    return out


def _base_context(audio: AudioFile) -> RouteContext:
    return RouteContext(content_type="lossless" if audio.lossless else "audio", codec=audio.codec,
                        container=audio.container, bitrate_kbps=audio.bitrate_kbps, size_bytes=audio.size_bytes,
                        lossless=audio.lossless, library_root_id=audio.library_root_id, track_id=audio.track_id)  # fmt: skip


_FIELD_SOURCES = {"artist": "artists", "genre": "genres", "tags": "tags", "version_type": "version_type",
                  "play_count": "play_count", "last_played_at": "last_played_at", "favorite": "favorite",
                  "album": "album", "age_days": "added_at", "added_at": "added_at", "collection": "collections",
                  "album_complete": "album_complete", "monitored_artist": "monitored_artist"}  # fmt: skip


def _track_values(
    db: Session, track_ids: list[uuid.UUID], fields: Collection[str] | None
) -> dict[uuid.UUID, dict[str, Any]]:
    wanted = set(_FIELD_SOURCES.values()) if fields is None else {_FIELD_SOURCES[f] for f in fields
                                                                  if f in _FIELD_SOURCES}  # fmt: skip
    columns: list[Any] = [Track.id, Track.added_at.label("added_at")]
    if "album" in wanted:
        columns.append(select(Album.title).where(Album.id == Track.album_id).correlate(Track)
                       .scalar_subquery().label("album"))  # fmt: skip
    if "artists" in wanted:
        columns.append(select(func.array_agg(Artist.name)).select_from(TrackArtist)
                       .join(Artist, Artist.id == TrackArtist.artist_id)
                       .where(TrackArtist.track_id == Track.id, TrackArtist.role.in_(("primary", "featured")))
                       .correlate(Track).scalar_subquery().label("artists"))  # fmt: skip
    if "genres" in wanted:
        columns.append(select(func.array_agg(distinct(Genre.name))).select_from(TrackGenre)
                       .join(Genre, Genre.id == TrackGenre.genre_id).where(TrackGenre.track_id == Track.id)
                       .correlate(Track).scalar_subquery().label("genres"))  # fmt: skip
    if "tags" in wanted:
        columns.append(select(func.array_agg(Tag.name)).select_from(TrackTag).join(Tag, Tag.id == TrackTag.tag_id)
                       .where(TrackTag.track_id == Track.id).correlate(Track).scalar_subquery().label("tags"))  # fmt: skip
    if "version_type" in wanted:
        columns.append(select(RecordingVersionAssignment.version_slug)
                       .where(RecordingVersionAssignment.track_id == Track.id,
                              RecordingVersionAssignment.status != "rejected")
                       .order_by((RecordingVersionAssignment.status == "confirmed").desc(),
                                 RecordingVersionAssignment.confidence.desc())
                       .limit(1).correlate(Track).scalar_subquery().label("version_type"))  # fmt: skip
    if "play_count" in wanted:
        columns.append(select(func.coalesce(func.sum(UserTrackStatistics.play_count), 0))
                       .where(UserTrackStatistics.track_id == Track.id).correlate(Track)
                       .scalar_subquery().label("play_count"))  # fmt: skip
    if "last_played_at" in wanted:
        columns.append(select(func.max(UserTrackStatistics.last_played_at))
                       .where(UserTrackStatistics.track_id == Track.id).correlate(Track)
                       .scalar_subquery().label("last_played_at"))  # fmt: skip
    if "favorite" in wanted:
        columns.append(exists().where(Favorite.entity_type == "track", Favorite.entity_id == Track.id)
                       .correlate(Track).label("favorite"))  # fmt: skip
    columns.extend(_collection_columns(wanted))  # Phase 35 (B4)
    out: dict[uuid.UUID, dict[str, Any]] = {}
    for row in db.execute(select(*columns).where(Track.id.in_(track_ids))).mappings():
        values: dict[str, Any] = {"added_at": row["added_at"]}
        for key in ("album", "version_type", "last_played_at"):
            if key in row:
                values[key] = row[key]
        for key in ("artists", "genres", "tags"):
            if key in row:
                values[key] = [v for v in (row[key] or []) if v]
        if "play_count" in row:
            values["play_count"] = int(row["play_count"] or 0)
        if "favorite" in row:
            values["favorite"] = bool(row["favorite"])
        if "collections" in row:
            values["collections"] = [str(v) for v in (row["collections"] or []) if v]
        for key in ("album_complete", "monitored_artist"):
            if key in row:
                values[key] = bool(row[key])
        out[row["id"]] = values
    return out


def _collection_columns(wanted: Collection[str]) -> list[Any]:
    """Phase 35 (B4): the Sonara Collections values of a track, as correlated subqueries (indexed lookups)."""
    from sonara.models import CollectionRequirement, FollowedArtist, ReleaseEditionStats

    columns: list[Any] = []
    if "collections" in wanted:
        columns.append(select(func.array_agg(distinct(CollectionRequirement.collection_id)))
                       .where(CollectionRequirement.satisfied_track_id == Track.id,
                              CollectionRequirement.state == "eligible",
                              CollectionRequirement.satisfaction.in_(("owned", "owned_quality_fail")),
                              CollectionRequirement.kind != "video")
                       .correlate(Track).scalar_subquery().label("collections"))  # fmt: skip
    if "album_complete" in wanted:
        columns.append(exists().where(ReleaseEditionStats.album_id == Track.album_id, ReleaseEditionStats.expected > 0,
                                      ReleaseEditionStats.missing == 0)
                       .correlate(Track).label("album_complete"))  # fmt: skip
    if "monitored_artist" in wanted:
        columns.append(exists().where(TrackArtist.track_id == Track.id,
                                      TrackArtist.role.in_(("primary", "featured")),
                                      FollowedArtist.artist_id == TrackArtist.artist_id,
                                      FollowedArtist.monitoring != "disabled")
                       .correlate(Track).label("monitored_artist"))  # fmt: skip
    return columns


# --- local-only content (downloads in progress, the transcode cache) ---------------------------------------------

_LOCAL_DIR_TTL_S = 300.0
_local_dirs: dict[str, tuple[float, Path]] = {}


def local_dir(db: Session, content_type: str, *, default: Path) -> Path:
    """The folder for ``acquisition_temp`` or ``transcode_cache``: a subfolder (``acquisition-temp``,
    ``transcode-cache``) of the local location a ``place`` rule picks, otherwise ``default`` (today's folders).
    Remote locations are never used for these (they must be fast local disk)."""
    if content_type not in LOCAL_ONLY_TYPES:
        raise ValueError(f"{content_type} isn't local-only content")
    location = choose_location(db, RouteContext(content_type=content_type), default=None)
    if location is None or not location.base_path or _provider_kind(db, location) != "local":
        return default
    folder = Path(location.base_path) / LOCAL_SUBFOLDERS[content_type]
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        logger.warning("storage folder unusable; using the default", extra={"location_id": str(location.id)})
        return default
    return folder


def local_dir_cached(content_type: str, *, default: Path) -> Path:
    """:func:`local_dir` resolved at most every five minutes per process (for code without a session at hand,
    such as the transcode cache). Falls back to ``default`` when the database can't be asked."""
    with _flags_lock:
        cached = _local_dirs.get(content_type)
        if cached is not None and time.monotonic() - cached[0] < _LOCAL_DIR_TTL_S:
            return cached[1]
    try:
        from sonara.db.session import session_scope

        with session_scope() as db:
            folder = local_dir(db, content_type, default=default)
    except Exception:
        logger.debug("storage folder lookup failed; using the default", exc_info=True)
        folder = default
    with _flags_lock:
        _local_dirs[content_type] = (time.monotonic(), folder)
    return folder


def schedule_interval(schedule: str | None) -> timedelta | None:
    return {"hourly": timedelta(hours=1), "daily": timedelta(days=1), "weekly": timedelta(weeks=1)}.get(
        schedule or ""
    )


def describe_rule_location(location: StorageLocation | None) -> dict[str, Any] | None:
    if location is None:
        return None
    return {"id": str(location.id), "name": location.name, "tier": location.tier}


def ids_in(values: Iterable[Any]) -> list[uuid.UUID]:
    """Valid UUIDs among ``values`` (others are ignored)."""
    out: list[uuid.UUID] = []
    for value in values:
        try:
            out.append(value if isinstance(value, uuid.UUID) else uuid.UUID(str(value)))
        except ValueError:
            continue
    return out


__all__ = [
    "FIELDS",
    "Evaluator",
    "RouteContext",
    "RuleField",
    "accepts",
    "after_import",
    "after_import_many",
    "after_import_video",
    "choose_location",
    "choose_root",
    "context_for",
    "contexts_for",
    "ensure_root",
    "field_catalogue",
    "fields_in",
    "free_bytes",
    "invalidate",
    "local_dir",
    "local_dir_cached",
    "matches",
    "rules",
    "unusable_reason",
    "validate_conditions",
]
