"""The condition field catalogue: fields conditions can test (``track.genre``, ``listening.play_count`` …).

Each field has a value type (which decides its operators), a group for the editor, the entity it reads (if any)
and a loader. Adding a field is one function::

    @field("track.bpm", "BPM", group="Audio characteristics", type="number", entity="track")
    def _bpm(ctx: EvalContext) -> Any:
        track = ctx.entity("track")
        return track.get("bpm") if track else None

Loaders return plain JSON values (dates as ISO text, durations in seconds, sizes in bytes, lists of text) or
``None`` when there's nothing to compare ("does not exist"). They see the run's :class:`EvalContext`:
``ctx.entity(kind)`` (the trigger's entity, or the item ``logic.filter`` is testing), ``ctx.owner`` (whose
listening counts, ``None`` for system workflows), ``ctx.db``, ``ctx.now`` and ``ctx.local_now()``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from sonara.services.flow.context import EvalContext
from sonara.services.flow.entities import as_uuid

ValueType = Literal["text", "number", "boolean", "date", "duration", "bytes", "list", "enum"]
VALUE_TYPES: tuple[ValueType, ...] = (
    "text",
    "number",
    "boolean",
    "date",
    "duration",
    "bytes",
    "list",
    "enum",
)

_PRESENCE = ("exists", "not_exists")
_EMPTINESS = ("empty", "not_empty")
_ORDER = ("gt", "lt", "gte", "lte", "between")
OPERATORS: dict[str, tuple[str, ...]] = {
    "text": (
        "eq",
        "ne",
        "contains",
        "not_contains",
        "starts_with",
        "ends_with",
        "matches",
        *_ORDER,
        *_EMPTINESS,
        *_PRESENCE,
    ),
    "number": ("eq", "ne", *_ORDER, *_PRESENCE),
    "duration": ("eq", "ne", *_ORDER, *_PRESENCE),
    "bytes": ("eq", "ne", *_ORDER, *_PRESENCE),
    "boolean": ("eq", "ne", *_PRESENCE),
    "date": ("eq", "ne", *_ORDER, "in_last", "not_in_last", *_PRESENCE),
    "list": ("contains", "not_contains", "matches", *_EMPTINESS, *_PRESENCE),
    "enum": ("eq", "ne", *_PRESENCE),
}
ALL_OPERATORS = ("eq", "ne", "contains", "not_contains", "starts_with", "ends_with", "gt", "lt", "gte", "lte",
                 "between", "exists", "not_exists", "empty", "not_empty", "matches", "in_last", "not_in_last")  # fmt: skip

FieldLoader = Callable[[EvalContext], Any]


@dataclass(frozen=True, slots=True)
class FieldSpec:
    id: str
    label: str
    group: str
    type: ValueType
    loader: FieldLoader
    entity: str | None = None
    options: tuple[tuple[str, str], ...] | None = None  # (value, label) for enums

    @property
    def operators(self) -> tuple[str, ...]:
        return OPERATORS[self.type]

    def out(self) -> dict[str, Any]:
        data: dict[str, Any] = {"id": self.id, "label": self.label, "group": self.group, "type": self.type,
                                "operators": list(self.operators), "entity": self.entity}  # fmt: skip
        if self.options is not None:
            data["options"] = [{"value": v, "label": label} for v, label in self.options]
        return data


FIELDS: dict[str, FieldSpec] = {}


def field(
    field_id: str,
    label: str,
    *,
    group: str,
    type: ValueType,
    entity: str | None = None,
    options: tuple[tuple[str, str], ...] | None = None,
) -> Callable[[FieldLoader], FieldLoader]:
    """Register a catalogue field (see the module docstring)."""
    if type not in OPERATORS:
        raise ValueError(f"unknown field type {type}")

    def decorator(loader: FieldLoader) -> FieldLoader:
        FIELDS[field_id] = FieldSpec(field_id, label, group, type, loader, entity, options)
        return loader

    return decorator


def catalogue() -> list[dict[str, Any]]:
    return [spec.out() for spec in sorted(FIELDS.values(), key=lambda s: (s.group, s.label))]


# --- starter fields (the triggers builder adds the rest of §49.5) ---------------------------------------------


def _track_value(ctx: EvalContext, key: str) -> Any:
    track = ctx.entity("track")
    return track.get(key) if track else None


@field("track.title", "Title", group="Music metadata", type="text", entity="track")
def _title(ctx: EvalContext) -> Any:
    return _track_value(ctx, "title")


@field("track.artist", "Artist", group="Music metadata", type="text", entity="track")
def _artist(ctx: EvalContext) -> Any:
    return _track_value(ctx, "artist")


@field("track.album", "Album", group="Music metadata", type="text", entity="track")
def _album(ctx: EvalContext) -> Any:
    return _track_value(ctx, "album")


@field("track.genre", "Genre", group="Music metadata", type="list", entity="track")
def _genre(ctx: EvalContext) -> Any:
    return _track_value(ctx, "genres")


@field("track.duration", "Duration", group="Audio characteristics", type="duration", entity="track")
def _duration(ctx: EvalContext) -> Any:
    return _track_value(ctx, "duration")


@field("listening.play_count", "Play count", group="Listening behavior", type="number", entity="track")
def _play_count(ctx: EvalContext) -> Any:
    from sonara.models import UserTrackStatistics

    track = ctx.entity("track")
    track_id = as_uuid(track.get("id")) if track else None
    if track_id is None or ctx.owner is None or ctx.db is None:
        return None
    stats = ctx.db.get(UserTrackStatistics, (ctx.owner.id, track_id))
    return stats.play_count if stats else 0


@field("system.time_of_day", "Time of day", group="System information", type="text")
def _time_of_day(ctx: EvalContext) -> Any:
    return ctx.local_now().strftime("%H:%M")


DAYS = (("mon", "Monday"), ("tue", "Tuesday"), ("wed", "Wednesday"), ("thu", "Thursday"), ("fri", "Friday"),
        ("sat", "Saturday"), ("sun", "Sunday"))  # fmt: skip


@field("system.day_of_week", "Day of week", group="System information", type="enum", options=DAYS)
def _day_of_week(ctx: EvalContext) -> Any:
    return DAYS[ctx.local_now().weekday()][0]
