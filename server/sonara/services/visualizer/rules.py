"""Rules: "when this plays here, show that" (``visualizer_rules``). The first enabled one by ``position`` that fits decides;
``picking`` asks.

**Conditions** are ``{"all": [...]}`` or ``{"any": [...]}`` of ``{"field", "op", "value"}`` and of groups like it, three levels
deep. ``{"all": []}`` always fits. :data:`FIELDS` lists what a condition can ask and how; ``GET /visualizer/rules/fields``
gives it to the page that builds them. Values of a field with several are alternatives: ``genre is [Metal, Rock]`` fits either.

What a condition doesn't know doesn't fit: a song without a tempo is neither slow nor fast, and without a song nothing about
songs fits, ``is_not`` included. With a song, ``is_not`` fits when none of its values is there.

**An action** chooses a preset or a collection, and can set where colors come from, intensity, brightness and the mode.

Ids of songs, albums, artists and genres in a rule follow when two become one (``merges``). A thing that is gone, or that the
person can no longer see, doesn't fit any more; the rule stays and says so.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import Field as PydanticField
from pydantic import ValidationError, model_validator
from sqlalchemy import Text, cast, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.text import storable
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Blend,
    Device,
    Genre,
    Mood,
    Playlist,
    RecordingVersionType,
    Theme,
    TimeMachineChapter,
    TimeMachineEra,
    Track,
    User,
    VisualizerCollection,
    VisualizerRule,
)
from sonara.models import Collection as MusicCollection
from sonara.services.visualizer import collections, presets, refs
from sonara.services.visualizer.preferences import Hex, _Part, problems

__all__ = [
    "DEFAULT_THEME", "FIELDS", "MAX", "Action", "Condition", "Facts", "Field", "Group", "Names", "Read", "Trace", "because",
    "create", "delete", "draft", "get", "listed", "listing", "look", "names_of", "order", "read", "read_action", "read_conditions", "sentence",
    "then", "trace", "unnamed", "update", "vocabulary", "words",
]  # fmt: skip

MAX = 200  # of a person
MAX_CONDITIONS, MAX_DEPTH, MAX_VALUES = 20, 3, 50
DEFAULT_THEME = collections.DEFAULT_THEME

SCREENS = {"small": "Small (a phone)", "tv": "Large, seen from afar (a television)", "vertical": "Upright"}
WEEKDAYS = {"mon": "Monday", "tue": "Tuesday", "wed": "Wednesday", "thu": "Thursday", "fri": "Friday", "sat": "Saturday",
            "sun": "Sunday"}  # fmt: skip
DEVICE_TYPES = {"browser": "Browser", "desktop": "Desktop app", "mobile": "Phone", "tablet": "Tablet", "tv": "Television",
                "speaker": "Speaker", "other": "Something else"}  # fmt: skip


# --- what can be asked --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Field:
    """``kind``: ``things`` (ids of ``of``), ``choices``, ``number``, ``yes_no`` or ``time``. ``song``: it's about what plays."""

    name: str
    label: str
    kind: str
    help: str = ""
    song: bool = True
    of: str = ""
    choices: Mapping[str, str] | None = None
    low: float = 0
    high: float = 0
    unit: str = ""


IS = ("is", "is_not")
_OPS = {
    "things": IS,
    "choices": IS,
    "number": ("at_least", "at_most", "between"),
    "yes_no": ("is",),
    "time": ("between",),
}

FIELDS: dict[str, Field] = {
    f.name: f
    for f in (
        Field("track", "Song", "things", of="track"),
        Field("artist", "Artist", "things", "Any of the song's artists.", of="artist"),
        Field("album", "Album", "things", of="album"),
        Field("genre", "Genre", "things", "Its sub-genres count too.", of="genre"),
        Field("mood", "Mood or activity", "things", of="mood"),
        Field("playlist", "Playlist", "things", "While it's played from this playlist.", of="playlist"),
        Field("collection", "Collection", "things", "Songs of this collection, and what is played from it.",
              of="collection"),
        Field("blend", "Blend", "things", "While it's played from this Blend.", of="blend"),
        Field("era", "Time Machine", "things", "While it's played from this era or chapter of yours.", of="era"),
        Field("version", "Kind of version", "choices", "Nightcore, live, remix …"),
        Field("bpm", "Tempo", "number", low=20, high=400, unit="BPM"),
        Field("energy", "Energy", "number", "From 0 (calm) to 1 (intense).", low=0, high=1),
        Field("year", "Year", "number", "When the album first came out, else the song's own year.", low=1000, high=2200),
        Field("decade", "Decade", "choices"),
        Field("has_video", "Has a music video", "yes_no"),
        Field("has_synced_lyrics", "Has synced lyrics", "yes_no"),
        Field("time", "Time of day", "time", "Your own time. 22:00 to 06:00 goes past midnight.", song=False),
        Field("weekday", "Day of the week", "choices", song=False, choices=WEEKDAYS),
        Field("device", "Device", "things", song=False, of="device"),
        Field("device_type", "Kind of device", "choices", song=False, choices=DEVICE_TYPES),
        Field("theme", "Theme", "choices", "The look of Sonara that is on.", song=False),
        Field("screen", "Screen", "choices", song=False, choices=SCREENS),
    )
}  # fmt: skip


def _decades() -> dict[str, str]:
    spans = {f"{y}s": f"{y}s" for y in range(1950, utcnow().year + 1, 10)}
    return {"before-1950": "Before 1950", **spans, "unknown": "Unknown year"}


def vocabulary(db: Session) -> list[dict[str, Any]]:
    """The fields with everything a page needs to offer them."""
    kinds = select(RecordingVersionType.slug, RecordingVersionType.name).where(RecordingVersionType.active)
    themes = select(Theme.id, Theme.name).where(Theme.enabled).order_by(Theme.name)
    more: dict[str, Mapping[str, str]] = {
        "version": dict(db.execute(kinds.order_by(RecordingVersionType.name)).tuples().all()),
        "decade": _decades(),
        "theme": {DEFAULT_THEME: "Sonara's own", **dict(db.execute(themes).tuples().all())},
    }
    found = []
    for f in FIELDS.values():
        choices = f.choices if f.choices is not None else more.get(f.name)
        number = f.kind == "number"
        found.append({
            "field": f.name, "label": f.label, "help": f.help, "kind": f.kind, "ops": list(_OPS[f.kind]),
            "needs_song": f.song, "of": f.of or None, "unit": f.unit or None,
            "min": f.low if number else None, "max": f.high if number else None,
            "choices": [{"value": k, "label": v} for k, v in choices.items()] if choices is not None else None,
        })  # fmt: skip
    return found


# --- a rule's conditions ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Condition:
    field: str
    op: str
    value: Any  # things and choices: a list; number: one or [low, high]; yes_no: a bool; time: ["22:00", "06:00"]

    def plain(self) -> dict[str, Any]:
        return {"field": self.field, "op": self.op, "value": self.value}


@dataclass(frozen=True, slots=True)
class Group:
    every: bool  # all of them, else any
    parts: tuple[Condition | Group, ...]

    def plain(self) -> dict[str, Any]:
        return {"all" if self.every else "any": [p.plain() for p in self.parts]}

    def conditions(self) -> Iterator[Condition]:
        for part in self.parts:
            if isinstance(part, Condition):
                yield part
            else:
                yield from part.conditions()


_TIME = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
_DECADE = re.compile(r"before-1950|unknown|(?:19[5-9]|2[01][0-9])0s")


class _Reader:
    """Reads a tree somebody sent and collects what is wrong with it."""

    def __init__(self) -> None:
        self.wrong: dict[str, list[str]] = {}
        self.count = 0

    def bad(self, at: str, said: str) -> None:
        if len(self.wrong) < 20:
            self.wrong.setdefault(at[:200], []).append(said)

    def group(self, raw: Any, at: str, depth: int) -> Group | None:
        if not isinstance(raw, Mapping) or len(raw) != 1 or next(iter(raw)) not in ("all", "any"):
            self.bad(at, 'has to be {"all": [conditions]} or {"any": [conditions]}')
            return None
        key = next(iter(raw))
        items = raw[key]
        if not isinstance(items, list):
            self.bad(f"{at}.{key}", "has to be a list of conditions")
            return None
        if depth >= MAX_DEPTH:
            self.bad(at, f"goes too deep: at most {MAX_DEPTH} levels of groups")
            return None
        if not items and (depth or key == "any"):
            self.bad(f"{at}.{key}", "has no condition")
            return None
        parts: list[Condition | Group | None] = []
        for n, item in enumerate(items):
            where = f"{at}.{key}.{n}"
            self.count += 1
            if self.count > MAX_CONDITIONS:  # groups count too, or a list of empty ones could be endless
                self.bad("conditions", f"has too many conditions: at most {MAX_CONDITIONS}")
                return None
            if isinstance(item, Mapping) and "field" not in item and ("all" in item or "any" in item):
                parts.append(self.group(item, where, depth + 1))
            else:
                parts.append(self.condition(item, where))
        return Group(key == "all", tuple(p for p in parts if p is not None))

    def condition(self, raw: Any, at: str) -> Condition | None:
        if not isinstance(raw, Mapping):
            self.bad(at, "has to be a condition: a field, an op and a value")
            return None
        name, op = raw.get("field"), raw.get("op", "is")
        known = FIELDS.get(name) if isinstance(name, str) else None
        if known is None:
            self.bad(f"{at}.field", f"isn't something a rule can ask for: one of {', '.join(FIELDS)}")
            return None
        ops = _OPS[known.kind]
        if op not in ops:
            self.bad(f"{at}.op", f"doesn't fit {known.label.lower()}: one of {', '.join(ops)}")
            return None
        extra = [str(k)[:40] for k in raw if k not in ("field", "op", "value")]
        if extra:
            self.bad(f"{at}.{extra[0]}", "isn't part of a condition")
            return None
        value = _VALUES[known.kind](self, known, op, raw.get("value"), f"{at}.value")
        return Condition(known.name, str(op), value) if value is not None else None

    def several(self, raw: Any, at: str, what: str) -> list[Any] | None:
        values = raw if isinstance(raw, list) else [raw] if raw is not None else []
        if not values:
            self.bad(at, f"is missing: choose {what}")
        elif len(values) > MAX_VALUES:
            self.bad(at, f"has too many: at most {MAX_VALUES}")
        else:
            return values
        return None

    def things(self, known: Field, op: str, raw: Any, at: str) -> list[str] | None:
        values = self.several(raw, at, f"at least one {known.label.lower()}")
        if values is None:
            return None
        try:
            return list(dict.fromkeys(str(uuid.UUID(v)) for v in values))
        except (AttributeError, TypeError, ValueError):
            self.bad(at, "has to be ids")
            return None

    def choices(self, known: Field, op: str, raw: Any, at: str) -> list[str] | None:
        values = self.several(raw, at, "at least one")
        if values is None:
            return None
        if not all(isinstance(v, str) and 0 < len(v) <= 64 for v in values):
            self.bad(at, "has to be a list of words")
            return None
        unknown = [v for v in values if v not in known.choices] if known.choices is not None else []
        if unknown:
            self.bad(at, f"{unknown[0]!r} isn't one of {', '.join(known.choices or ())}")
            return None
        if known.name == "decade" and not all(_DECADE.fullmatch(v) for v in values):
            self.bad(at, "use before-1950, a decade such as 1990s, or unknown")
            return None
        return list(dict.fromkeys(values))

    def number(self, known: Field, op: str, raw: Any, at: str) -> float | list[float] | None:
        if op == "between" and not (isinstance(raw, list) and len(raw) == 2):
            self.bad(at, "needs two numbers: from and to")
            return None
        values = raw if op == "between" else [raw]
        for v in values:
            if isinstance(v, bool) or not isinstance(v, int | float) or not known.low <= v <= known.high:
                self.bad(at, f"has to be a number from {known.low:g} to {known.high:g}")
                return None
        if op != "between":
            return float(values[0])
        if values[0] > values[1]:
            self.bad(at, "goes from the lower to the higher number")
            return None
        return [float(v) for v in values]

    def yes_no(self, known: Field, op: str, raw: Any, at: str) -> bool | None:
        if isinstance(raw, bool):
            return raw
        self.bad(at, "has to be true or false")
        return None

    def time(self, known: Field, op: str, raw: Any, at: str) -> list[str] | None:
        if not (
            isinstance(raw, list)
            and len(raw) == 2
            and all(isinstance(v, str) and _TIME.fullmatch(v) for v in raw)
        ):
            self.bad(at, "needs two times like 22:00 and 06:00")
            return None
        if raw[0] == raw[1]:
            self.bad(at, "begins and ends at the same time")
            return None
        return list(raw)


_VALUES: dict[str, Callable[[_Reader, Field, str, Any, str], Any]] = {
    "things": _Reader.things, "choices": _Reader.choices, "number": _Reader.number, "yes_no": _Reader.yes_no,
    "time": _Reader.time,
}  # fmt: skip


def read_conditions(raw: Any, at: str = "conditions") -> Group:
    """ValidationFailed with a path and a sentence per problem."""
    reader = _Reader()
    found = reader.group(raw, at, 0)
    if reader.wrong or found is None:
        raise ValidationFailed(reader.wrong or {at: ["isn't a set of conditions"]})
    return found


def _stored(raw: Any) -> Group | None:
    try:
        return read_conditions(raw)
    except ValidationFailed:
        return None


# --- what a rule does -----------------------------------------------------------------------------------------------------------


class Action(_Part):
    """``palette``: where colors come from (``custom``: ``colors``). ``intensity`` and ``brightness`` never go beyond what the
    person set for themselves. ``mode``: the music video instead of a picture, or the slow display."""

    preset: refs.PresetRef | None = None
    collection: uuid.UUID | None = None
    palette: (
        Literal["preset", "artwork", "playlist", "theme", "custom", "genre", "time", "procedural"] | None
    ) = None
    colors: list[Hex] = PydanticField(default_factory=list, max_length=6)
    intensity: float | None = PydanticField(default=None, ge=0, le=1)
    brightness: float | None = PydanticField(default=None, ge=0.1, le=1)
    mode: Literal["video", "ambient"] | None = None

    @model_validator(mode="after")
    def _fits(self) -> Action:
        if self.preset is not None and self.collection is not None:
            raise ValueError("choose a preset or a collection, not both")
        if self.palette == "custom" and len(self.colors) < 2:
            raise ValueError("own colors need at least two")
        if self.palette != "custom" and self.colors:
            raise ValueError("colors go with your own colors only")
        if not self.model_dump(exclude_none=True, exclude={"colors"}):
            raise ValueError("does nothing: choose a preset, a collection, colors, or how strong it is")
        return self


def read_action(raw: Any, at: str = "action") -> Action:
    try:
        return Action.model_validate(raw)
    except ValidationError as exc:
        found = (problems(exc).details or {})["fields"]
        raise ValidationFailed({at if k == "settings" else f"{at}.{k}": v for k, v in found.items()}) from exc


# --- names ------------------------------------------------------------------------------------------------------------------------

#: (kind of thing, id) → its name, only of what this person can see
Names = dict[tuple[str, str], str]
_Look = Callable[[Session, User, list[uuid.UUID]], Iterable[tuple[uuid.UUID, str]]]


def _titles(model: Any, column: Any, *where: Any) -> _Look:
    def look_up(db: Session, user: User, ids: list[uuid.UUID]) -> Iterable[tuple[uuid.UUID, str]]:
        return db.execute(select(model.id, column).where(in_values(model.id, ids), *where)).tuples().all()

    return look_up


def _playlists(db: Session, user: User, ids: list[uuid.UUID]) -> Iterable[tuple[uuid.UUID, str]]:
    from sonara.services import playlists

    return _titles(Playlist, Playlist.name, playlists.visible_clause(user))(db, user, ids)


def _collections(db: Session, user: User, ids: list[uuid.UUID]) -> Iterable[tuple[uuid.UUID, str]]:
    from sonara.services.collections import access

    return _titles(MusicCollection, MusicCollection.name, access.visible(user))(db, user, ids)


def _blends(db: Session, user: User, ids: list[uuid.UUID]) -> Iterable[tuple[uuid.UUID, str]]:
    from sonara.services.blend import access

    return _titles(Blend, Blend.name, access.visible(user))(db, user, ids)


def _eras(db: Session, user: User, ids: list[uuid.UUID]) -> Iterable[tuple[uuid.UUID, str]]:
    eras = _titles(TimeMachineEra, TimeMachineEra.title, TimeMachineEra.user_id == user.id)(db, user, ids)
    mine = TimeMachineChapter.user_id == user.id
    return [*eras, *_titles(TimeMachineChapter, TimeMachineChapter.title, mine)(db, user, ids)]


def _devices(db: Session, user: User, ids: list[uuid.UUID]) -> Iterable[tuple[uuid.UUID, str]]:
    return _titles(Device, Device.name, Device.user_id == user.id)(db, user, ids)


_NAMED: dict[str, _Look] = {
    "track": _titles(Track, Track.title, Track.deleted_at.is_(None)),
    "artist": _titles(Artist, Artist.name),
    "album": _titles(Album, Album.title),
    "genre": _titles(Genre, Genre.name),
    "mood": _titles(Mood, Mood.name),
    "playlist": _playlists,
    "collection": _collections,
    "blend": _blends,
    "era": _eras,
    "device": _devices,
}


def names_of(db: Session, user: User, conditions: Iterable[Condition]) -> Names:
    """The names of everything these conditions name. What is gone or hidden from this person isn't in it."""
    wanted: dict[str, set[str]] = defaultdict(set)
    for c in conditions:
        if FIELDS[c.field].kind == "things" or c.field in ("version", "theme"):
            wanted[FIELDS[c.field].of or c.field] |= set(c.value)
    found: Names = {}
    for kind, ids in wanted.items():
        if kind == "version":
            kinds = select(RecordingVersionType.slug, RecordingVersionType.name)
            found |= {
                (kind, s): n for s, n in db.execute(kinds.where(RecordingVersionType.slug.in_(ids))).tuples()
            }
        elif kind == "theme":
            found |= {
                (kind, s): n
                for s, n in db.execute(select(Theme.id, Theme.name).where(Theme.id.in_(ids))).tuples()
            }
            found[(kind, DEFAULT_THEME)] = "Sonara's own"
        else:
            found |= {(kind, str(i)): name for i, name in _NAMED[kind](db, user, [uuid.UUID(i) for i in ids])}
    return found


def _word(c: Condition, value: str, names: Names) -> str:
    known = FIELDS[c.field]
    if known.kind == "things":
        return names.get((known.of, value), "something that is gone")
    if known.choices is not None:
        return known.choices[value]
    if c.field == "decade":
        return {"before-1950": "before 1950", "unknown": "an unknown year"}.get(value, value)
    return names.get((c.field, value), value)


def words(c: Condition, names: Names, only: Collection[str] | None = None) -> str:
    """A condition as a person reads it: "Genre is Metal or Rock". ``only``: just these of its values."""
    known = FIELDS[c.field]
    if known.kind == "yes_no":
        return known.label if c.value else f"{known.label}: no"
    if known.kind == "time":
        return f"{known.label} is between {c.value[0]} and {c.value[1]}"
    if known.kind == "number":
        unit = f" {known.unit}" if known.unit else ""
        if c.op == "between":
            return f"{known.label} is between {c.value[0]:g} and {c.value[1]:g}{unit}"
        return f"{known.label} is at {'least' if c.op == 'at_least' else 'most'} {c.value:g}{unit}"
    return f"{known.label} is{' not' if c.op == 'is_not' else ''} {listed(c, names, only, 'or')}"


def listed(c: Condition, names: Names, only: Collection[str] | None = None, last: str = "and") -> str:
    """The values of a condition by name: "Metal, Rock and 3 more"."""
    values = [_word(c, v, names) for v in c.value if only is None or v in only]
    shown = values[:4] + ([f"{len(values) - 4} more"] if len(values) > 4 else [])
    return f" {last} ".join([", ".join(shown[:-1]), shown[-1]] if len(shown) > 1 else shown)


def sentence(group: Group, names: Names) -> str:
    """The conditions as a sentence: "Genre is Metal and Time of day is between 22:00 and 06:00"."""
    if not group.parts:
        return "Always"
    said = []
    for part in group.parts:
        if isinstance(part, Condition):
            said.append(words(part, names))
        else:
            inner = sentence(part, names)
            said.append(f"({inner})" if len(part.parts) > 1 and len(group.parts) > 1 else inner)
    return (" and " if group.every else " or ").join(said)


# --- does it fit? ------------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Facts:
    """What is known of a moment (``picking.gather``). ``song``: whether something plays. ``has``: field → its values;
    ``numbers``: tempo, energy, year; ``flags``: yes or no; ``minute``: of the day, in the person's own time. What nobody
    knows is missing."""

    song: bool = False
    has: dict[str, set[str]] = field(default_factory=dict)
    numbers: dict[str, float] = field(default_factory=dict)
    flags: dict[str, bool] = field(default_factory=dict)
    minute: int | None = None


@dataclass(frozen=True, slots=True)
class Trace:
    """How one condition came out. ``hits``: which of its values were there."""

    condition: Condition
    fits: bool
    hits: tuple[str, ...] = ()


def _minutes(value: str) -> int:
    return int(value[:2]) * 60 + int(value[3:])


def _check(c: Condition, facts: Facts) -> Trace:
    known = FIELDS[c.field]
    if known.song and not facts.song:
        return Trace(c, False)
    if known.kind in ("things", "choices"):
        hits = tuple(v for v in c.value if v in facts.has.get(c.field, ()))
        return Trace(c, bool(hits) if c.op == "is" else not hits, hits)
    if known.kind == "yes_no":
        there = facts.flags.get(c.field)
        return Trace(c, there is not None and there == c.value)
    if known.kind == "time":
        if facts.minute is None:
            return Trace(c, False)
        first, last = map(_minutes, c.value)
        if first < last:
            return Trace(c, first <= facts.minute < last)
        return Trace(c, facts.minute >= first or facts.minute < last)
    number = facts.numbers.get(c.field)
    if number is None:
        return Trace(c, False)
    if c.op == "between":
        return Trace(c, c.value[0] <= number <= c.value[1])
    return Trace(c, number >= c.value if c.op == "at_least" else number <= c.value)


def trace(group: Group, facts: Facts) -> tuple[bool, list[Trace]]:
    """(whether it fits, how each condition came out). Every condition is looked at: a page shows all of them."""
    fits, seen = [], []
    for part in group.parts:
        if isinstance(part, Condition):
            found = _check(part, facts)
            fits.append(found.fits)
            seen.append(found)
        else:
            inner, below = trace(part, facts)
            fits.append(inner)
            seen += below
    return (all(fits) if group.every else any(fits)), seen


def because(traces: Sequence[Trace], names: Names) -> str:
    """What made it fit, in short: "genre Metal, tempo at least 140 BPM"."""
    said = []
    for t in traces:
        if not t.fits:
            continue
        text = words(t.condition, names, t.hits if t.condition.op == "is" and t.hits else None)
        text = (
            text.replace(" is not ", " not ", 1)
            if t.condition.op == "is_not"
            else text.replace(" is ", " ", 1)
        )
        said.append(text[:1].lower() + text[1:])
    return ", ".join(said[:3]) if said else "it always fits"


# --- keeping them -------------------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Read:
    """A stored rule taken apart. ``conditions`` or ``action`` None: something this version can't read; it never fits."""

    row: VisualizerRule
    conditions: Group | None
    action: Action | None


def read(row: VisualizerRule) -> Read:
    try:
        action: Action | None = read_action(row.action)
    except ValidationFailed:
        action = None
    return Read(row, _stored(row.conditions), action)


def listing(
    db: Session, user: User, *, about: tuple[str, uuid.UUID] | None = None, enabled: bool = False
) -> list[Read]:
    """The person's rules in their order. ``about``: only those that ask for this thing in this field (the page of a playlist
    shows which rules concern it). ``enabled``: only those that are on."""
    model = VisualizerRule
    stmt = select(model).where(model.user_id == user.id).order_by(model.position, model.created_at, model.id)
    if enabled:
        stmt = stmt.where(model.enabled)
    if about is None:
        return [read(r) for r in db.scalars(stmt)]
    name, wanted = about[0], str(about[1])
    if name not in FIELDS or not FIELDS[name].of:
        raise ValidationFailed({"field": [f"one of {', '.join(n for n, f in FIELDS.items() if f.of)}"]})
    found = [read(r) for r in db.scalars(stmt.where(cast(model.conditions, Text).contains(wanted)))]

    def names_it(group: Group | None) -> bool:
        return group is not None and any(
            c.field == name and c.op == "is" and wanted in c.value for c in group.conditions()
        )

    return [r for r in found if names_it(r.conditions)]


def get(db: Session, user: User, rule_id: uuid.UUID, *, lock: bool = False) -> VisualizerRule:
    stmt = select(VisualizerRule).where(VisualizerRule.user_id == user.id, VisualizerRule.id == rule_id)
    row = db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise NotFound("Rule not found.")
    return row


def _check_conditions(db: Session, user: User, raw: Any, before: Any = None) -> tuple[Group, Names]:
    """Conditions of this person: what they add has to exist and be theirs to see. What was there already may be gone."""
    found = read_conditions(raw)
    old = _stored(before) if before is not None else None
    there = {
        (c.field, v) for c in (old.conditions() if old else ()) if isinstance(c.value, list) for v in c.value
    }
    names = names_of(db, user, found.conditions())
    wrong: list[str] = []
    for c in found.conditions():
        known = FIELDS[c.field]
        if known.kind != "things" and c.field not in ("version", "theme"):
            continue
        if any((known.of or c.field, v) not in names and (c.field, v) not in there for v in c.value):
            label = known.label.lower()
            wrong.append(f"names {'an' if label[0] in 'aeiou' else 'a'} {label} that isn't there")
    if wrong:
        raise ValidationFailed({"conditions": list(dict.fromkeys(wrong))})
    return found, names


def _check_action(db: Session, user: User, raw: Any, before: Any = None) -> Action:
    action = read_action(raw)
    old = before if isinstance(before, dict) else {}
    if action.preset is not None and action.preset != old.get("preset"):
        presets.readable(db, user, action.preset, field="action.preset")
    if action.collection is not None and str(action.collection) != old.get("collection"):
        presets.check_collection(db, user, action.collection, field="action.collection")
    return action


def _name(value: str | None, group: Group, names: Names) -> str:
    text = " ".join(storable(value or "").split())
    if len(text) > 100:
        raise ValidationFailed({"name": ["is too long: at most 100 characters"]})
    return text or sentence(group, names)[:100]


def unnamed(row: VisualizerRule, group: Group, names: Names) -> bool:
    """Whether it's called after its conditions because nobody gave it a name."""
    return row.name == sentence(group, names)[:100]


def _plain(action: Action) -> dict[str, Any]:
    return action.model_dump(mode="json", exclude_none=True, exclude_defaults=True)


def create(
    db: Session, user: User, *, conditions: Any, action: Any, name: str | None = None, enabled: bool = True,
    first: bool = False,
) -> VisualizerRule:  # fmt: skip
    """A new one, behind the others (``first``: before them). Without a name it's called after its conditions."""
    group, names = _check_conditions(db, user, conditions)
    wanted = _check_action(db, user, action)
    presets.lock_person(db, user.id)
    model = VisualizerRule
    count, high = db.execute(
        select(func.count(), func.max(model.position)).where(model.user_id == user.id)
    ).one()
    if count >= MAX:
        raise Conflict(
            f"You can keep {MAX} rules. Delete one you no longer need.",
            details={"limit": MAX, "reason": "limit"},
        )
    if first:
        for n, r in enumerate(listing(db, user), start=1):
            r.row.position = n
    row = VisualizerRule(user_id=user.id, name=_name(name, group, names), enabled=enabled, conditions=group.plain(),
                         action=_plain(wanted), position=0 if first or not count else high + 1)  # fmt: skip
    db.add(row)
    db.flush()
    db.refresh(row)
    presets.told(db, user.id, "rules", rule_id=row.id)
    return row


def update(
    db: Session, user: User, rule_id: uuid.UUID, *, conditions: Any = None, action: Any = None, name: str | None = None,
    enabled: bool | None = None,
) -> VisualizerRule:  # fmt: skip
    """What isn't given stays. An empty name calls it after its conditions again; one that is called so already is called
    after its new ones."""
    row = get(db, user, rule_id, lock=True)
    if conditions is not None:
        before = _stored(row.conditions)
        if before is None or unnamed(row, before, names_of(db, user, before.conditions())):
            name = name or ""
        row.conditions = _check_conditions(db, user, conditions, row.conditions)[0].plain()
    if action is not None:
        row.action = _plain(_check_action(db, user, action, row.action))
    if name is not None:
        group = _stored(row.conditions) or Group(True, ())
        row.name = _name(name, group, names_of(db, user, group.conditions()))
    if enabled is not None:
        row.enabled = enabled
    db.flush()
    db.refresh(row)
    presets.told(db, user.id, "rules", rule_id=row.id)
    return row


def delete(db: Session, user: User, rule_id: uuid.UUID) -> None:
    db.delete(get(db, user, rule_id, lock=True))
    db.flush()
    presets.told(db, user.id, "rules", rule_id=rule_id)


def draft(db: Session, user: User, conditions: Any, action: Any = None) -> Read:
    """A rule that isn't kept, to try it out. Without an action only its conditions are asked."""
    group, names = _check_conditions(db, user, conditions)
    wanted = _check_action(db, user, action) if action is not None else Action.model_construct()
    row = VisualizerRule(name=_name(None, group, names), enabled=True, conditions=group.plain(), action={})
    return Read(row, group, wanted)


def order(db: Session, user: User, ids: Sequence[uuid.UUID]) -> None:
    """Put them in this order. Those that aren't named (somebody just made one elsewhere) come behind, in the order they had."""
    presets.lock_person(db, user.id)
    rows = {r.row.id: r.row for r in listing(db, user)}
    if set(ids) - set(rows):
        raise ValidationFailed({"ids": ["names a rule that isn't there"]})
    if len(set(ids)) != len(ids):
        raise ValidationFailed({"ids": ["names a rule twice"]})
    for position, ident in enumerate([*ids, *(i for i in rows if i not in set(ids))]):
        if rows[ident].position != position:
            rows[ident].position = position
    db.flush()
    presets.told(db, user.id, "rules")


# --- as answers ---------------------------------------------------------------------------------------------------------------------

_PALETTES = {"preset": "the preset's own colors", "artwork": "colors of the cover", "playlist": "colors of the playlist",
             "theme": "colors of the theme", "custom": "your own colors", "genre": "colors by genre",
             "time": "colors by the time of day", "procedural": "colors that change by themselves"}  # fmt: skip


def then(action: Action, preset: str | None, collection: str | None) -> str:
    """What a rule does, in words: "Pulse, colors of the cover, intensity 80 %"."""
    said = []
    if action.preset:
        said.append(preset or "a preset that is gone")
    if action.collection:
        said.append(f"presets from {collection}" if collection else "a collection that is gone")
    if action.mode:
        said.append("the music video" if action.mode == "video" else "ambient mode")
    if action.palette:
        said.append(_PALETTES[action.palette])
    for name in ("intensity", "brightness"):
        value = getattr(action, name)
        if value is not None:
            said.append(f"{name} {value * 100:.0f} %")
    return ", ".join(said)


@dataclass(slots=True)
class Shown:
    """A rule as a page shows it. ``names``: id → name of what the conditions name. ``problem``: ``missing`` (its preset or
    collection is gone or no longer shared), ``category`` (its preset is in a category the person switched off) or
    ``unreadable``; such a rule is passed over."""

    rule: Read
    when: str | None
    then: str | None
    names: dict[str, str]
    preset: Any
    collection: str | None
    problem: str | None


def look(db: Session, user: User, found: Sequence[Read]) -> list[Shown]:
    from sonara.services.visualizer import preferences

    names = names_of(
        db, user, [c for r in found if r.conditions is not None for c in r.conditions.conditions()]
    )
    briefs = presets.brief(db, user, {r.action.preset for r in found if r.action and r.action.preset})
    wanted = {r.action.collection for r in found if r.action and r.action.collection}
    titles: dict[uuid.UUID, str] = {}
    if wanted:
        model = VisualizerCollection
        stmt = select(model.id, model.name).where(in_values(model.id, wanted), collections.visible(user))
        titles = dict(db.execute(stmt).tuples().all())
    off = preferences.get(db, user).disabled_categories
    listed = []
    for r in found:
        brief = briefs.get(r.action.preset) if r.action and r.action.preset else None
        title = titles.get(r.action.collection) if r.action and r.action.collection else None
        problem = None
        if r.conditions is None or r.action is None:
            problem = "unreadable"
        elif (r.action.preset and brief is None) or (r.action.collection and title is None):
            problem = "missing"
        elif brief is not None and brief.category in off:
            problem = "category"
        things: dict[str, str] = {}
        for c in r.conditions.conditions() if r.conditions else ():
            if of := FIELDS[c.field].of:
                things |= {v: names[(of, v)] for v in c.value if (of, v) in names}
        listed.append(Shown(
            r, sentence(r.conditions, names) if r.conditions else None,
            then(r.action, brief.name if brief else None, title) if r.action else None, things, brief, title, problem,
        ))  # fmt: skip
    return listed
