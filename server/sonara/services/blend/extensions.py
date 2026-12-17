"""What modules add to a Blend (decisions §12.3; builder BA): the manifest's ``blend_extensions``, permission
``blend:extend``.

**Who chooses.** Whoever may configure a Blend picks extensions in ``rules.extensions`` (:func:`problems` checks the choice).
One kind is different: a ``taste_profile`` belongs to one person, who turns the module on for themselves
(``preferences.modules``); no Blend chooses it and nobody else sees it.

**Who calls.** :func:`run` and :func:`for_person`, from jobs only, never from a request and never while the session has
uncommitted changes or row locks (a module may take ten seconds; RuntimeError otherwise, also when nothing is chosen, so the
first test of a call finds it). In a job: after ``ctx.checkpoint()`` and before ``ctx.lock_blend()``. The calls use their own
short database sessions; the caller's is only read.

**What a module gets.** Only people who have the switch ``modules`` on, and what their other switches allow
(``taste.for_blend(purpose="module")``). Nobody's name, account, role or share of the Blend; people, recordings, artists and
albums are references (``m1``, ``r1``, ``a1``, ``b1``) that mean something in this one call only. Tastes are proportions, never
numbers of plays. The Blend's name, id and number of participants aren't sent either. :func:`run` takes and returns real ids
and translates them here, so a caller can't send more by mistake.

The kinds, each with its operation, what ``payload`` holds for :func:`run` and what ``Answer.data`` is:

* ``compatibility`` (``score``): nothing → ``{overall, categories: {code: score}, pairs: [{members: (id, id), overall,
  categories}]}``, scores from 0 to 100 or None (not enough to say);
* ``strategy`` (``rank``): ``candidates`` (a list of :class:`Candidate`) and ``length`` (tracks wanted) → ``{key: 0 to 1}`` for
  every candidate that was sent (the first :data:`MAX_CANDIDATES`; one the module left out has 0);
* ``rule`` (``filter``): the same → a frozenset of the keys to leave out;
* ``voting`` (``decide``): ``votes`` (``{key: {member id: value or values}}``) and ``voters`` (member ids) → ``{keep: {key: bool},
  counted: frozenset of member ids}``. The module sees how many people said what, of those who allow extensions;
  everyone else's votes (who isn't in ``counted``) go through the built-in rule, and a track stays when both agree;
* ``statistics`` (``cards``): nothing → ``[{label, value, detail, member_id}]``, plain text;
* ``challenge`` (``questions``): ``candidates`` and ``count`` → ``[{prompt, options: [{text} or {member_id} or {key}], correct,
  explanation}]``. Names and titles are put in when somebody looks, as that person may see them;
* ``artwork`` (``draw``): ``size`` and maybe ``colors`` (``#rrggbb``) → the bytes of a square PNG, drawn again by Sonara;
* ``taste_profile`` (``profile``): through :func:`for_person` → ``{artists, genres, decades, languages, moods}``, each ``{id:
  share}``, to count with what the person said (``TasteProfile.chosen``).

**When a module fails** (it doesn't answer in time, answers with an error or with something that doesn't fit, it was turned
off, its permission was taken away, the settings no longer fit its form), its answer has the warning ``module_failed:<key>``
and no data: use the built-in way and pass the warning on. Nothing of a bad answer is used. A call that has nobody to speak
about (nobody allows extensions) isn't made and gives no answer, which says nothing about anyone.

**Whoever stores an answer** keeps ``Answer.about`` with it, and looks at it when the answer is read (``told``): people who
take back what the module was told about them aren't in it anymore.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import logging
import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Annotated, Any

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.text import plain_text
from sonara.models import Artist, Blend, BlendMember, BlendSnapshot, Genre, Module, User
from sonara.services.blend import config, registry
from sonara.services.blend.config import ExtensionChoice
from sonara.services.blend.registry import Label
from sonara.services.blend.taste.document import WINDOWS, MemberTaste, shares
from sonara.services.modules.manifest import (
    BLEND_KINDS,
    BLEND_PERMISSION,
    BLEND_TIMEOUT_MS,
)

logger = logging.getLogger("sonara.blend.extensions")

VERSION = 1  # of the calls below (``version`` in every request); goes up when one changes in a way modules must know
PATH = "/blend/{key}/{operation}"
KINDS: dict[str, Label] = {
    "compatibility": Label("Compatibility", "Scores how much the participants' music has in common."),
    "strategy": Label("Recommendation strategy", "Rates the tracks a new playlist is chosen from."),
    "rule": Label("Playlist rule", "Leaves tracks out of a new playlist."),
    "voting": Label("Voting", "Decides from the votes which tracks stay."),
    "statistics": Label("Statistics", "Adds numbers and facts to the Blend's statistics."),
    "challenge": Label("Challenges", "Writes questions for the Blend's challenges."),
    "artwork": Label("Cover", "Draws the Blend's cover."),
    "taste_profile": Label("Taste profile", "Adds what it knows about your taste. Each person turns it on for themselves."),
}  # fmt: skip
assert set(KINDS) == set(BLEND_KINDS)
PERSONAL = "taste_profile"
SINGLE = ("compatibility", "strategy", "voting", "artwork")  # a Blend uses at most one of these kinds

# The switches a participant needs on besides ``modules``, and the parts of their taste a kind is sent.
NEEDS: dict[str, frozenset[str]] = {
    "compatibility": frozenset({"compatibility"}),
    "statistics": frozenset({"statistics"}),
    "challenge": frozenset({"statistics", "attribution"}),  # questions are about who listens to what
}
_ALL = ("artists", "albums", "genres", "subgenres", "decades", "languages", "moods", "keys", "version_types")
_SOUNDS = ("genres", "subgenres", "decades", "languages", "moods")
PARTS: dict[str, tuple[str, ...]] = {
    "compatibility": (*_ALL, "recordings", "sound", "habits"),
    "strategy": (*_ALL, "sound", "habits"),
    "rule": (),
    "voting": (),
    "statistics": (*_ALL, "sound", "habits"),
    "challenge": (*_ALL, "recordings", "sound"),
    "artwork": (*_SOUNDS, "sound"),
}
TOP = {"artists": 100, "albums": 50, "genres": 30, "subgenres": 50, "decades": 15, "languages": 15, "moods": 30, "keys": 24,
       "version_types": 20, "recordings": 200}  # fmt: skip
VOTES = ("like", "love", "dislike", "skip", "more", "less", "veto", "approve", "reject")

MAX_CANDIDATES = 500
MAX_CARDS, MAX_QUESTIONS, MAX_OPTIONS = 12, 20, 6
MAX_ANSWER_BYTES = 300_000
MAX_IMAGE_ANSWER_BYTES = 1_000_000  # client.MAX_BYTES; base64 takes a third of it
IMAGE_SIZES = (256, 2048)

__all__ = [
    "KINDS",
    "MAX_CANDIDATES",
    "PATH",
    "PERSONAL",
    "SINGLE",
    "VERSION",
    "Answer",
    "Candidate",
    "Extension",
    "chosen",
    "declared",
    "for_person",
    "listing",
    "offered",
    "problems",
    "run",
    "used",
]


@dataclass(frozen=True)
class Answer:
    """One extension's validated answer (``data``), or a ``warning`` code (``module_failed:<key>``) when it failed:
    use the built-in way then and pass the warning on. ``about``: who the module was told about (``told.note``)."""

    key: str
    label: str
    data: Any = None
    warning: str | None = None
    module_id: str = ""
    # kept beside the answer, not part of it
    about: Mapping[str, Mapping[str, Any]] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class Extension:
    """An extension an installed module declares. ``problem``: why it can't be used now (``disabled``, ``permission``)."""

    module_id: str
    module_name: str
    key: str
    kind: str
    label: str
    description: str
    fields: dict[str, dict[str, Any]]
    timeout_ms: int
    problem: str | None = None

    def out(self) -> dict[str, Any]:
        return {"module_id": self.module_id, "module_name": self.module_name, "key": self.key, "kind": self.kind,
                "label": self.label, "description": self.description}  # fmt: skip


@dataclass(frozen=True)
class Candidate:
    """A recording a new playlist may be chosen from. ``weights``: how much each participant is expected to like it, 0 to
    1 (only those who allow extensions are sent). Measured sound is sent rounded, so it doesn't tell which recording it is."""

    key: str
    weights: Mapping[uuid.UUID, float] = field(default_factory=dict)
    artist_id: uuid.UUID | None = None
    genres: Sequence[uuid.UUID] = ()
    decade: int | None = None
    language: str | None = None
    version_type: str | None = None
    in_library: bool = True
    bpm: float | None = None
    energy: float | None = None
    danceability: float | None = None
    loudness: float | None = None


# --- what is installed and chosen -----------------------------------------------------------------------------------


def declared(db: Session) -> list[Extension]:
    """Every extension of every installed module, usable or not, by module and label."""
    from sonara.services.modules import service

    out: list[Extension] = []
    for module in db.scalars(select(Module).order_by(Module.name, Module.id)):
        specs = (module.manifest or {}).get("blend_extensions") or []
        if not specs:
            continue
        problem = None
        if module.status != "enabled":
            problem = "disabled"
        elif BLEND_PERMISSION not in service.granted(db, module.id):
            problem = "permission"
        for spec in specs:
            if not isinstance(spec, dict) or not spec.get("key") or spec.get("kind") not in BLEND_KINDS:
                continue
            lowest, highest, usual = BLEND_TIMEOUT_MS
            out.append(Extension(
                module_id=module.id, module_name=plain_text(module.name, 100), key=str(spec["key"]), kind=spec["kind"],
                label=plain_text(spec.get("label"), 60) or str(spec["key"]),
                description=plain_text(spec.get("description"), 300), fields=dict(spec.get("fields") or {}),
                timeout_ms=min(highest, max(lowest, int(spec.get("timeout_ms") or usual))), problem=problem))  # fmt: skip
    return out


def offered(db: Session) -> list[Extension]:
    """The extensions that can be used now."""
    return [e for e in declared(db) if e.problem is None]


def _settings(extension: Extension, given: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """The extension's settings with its defaults, and what's wrong with them by field."""
    from sonara.services.modules import service

    values: dict[str, Any] = {}
    wrong = {str(k): "The extension has no such setting." for k in given if k not in extension.fields}
    for name, spec in extension.fields.items():
        value = given.get(name, spec.get("default"))
        problem = service.check_value(spec, value)
        if problem:
            wrong[name] = problem[:1].upper() + problem[1:] + "."
        elif value is not None:
            values[name] = value
    return values, wrong


def problems(
    db: Session, choices: Sequence[ExtensionChoice], before: Iterable[ExtensionChoice] = ()
) -> dict[str, list[str]]:
    """What's wrong with a Blend's chosen extensions, by field (for ``config.check``). A choice that was there before
    and hasn't changed is left alone: a module that is turned off for a day keeps nobody from changing the rules."""
    out: dict[str, list[str]] = {}
    if not choices:
        return out
    known = list(before)
    found = {(e.module_id, e.key): e for e in declared(db)}
    seen: set[tuple[str, str]] = set()
    kinds: set[str] = set()
    for n, choice in enumerate(choices):
        name, at = f"rules.extensions.{n}", (choice.module_id, choice.key)
        extension = found.get(at)
        if at in seen:
            out.setdefault(name, []).append("This extension is chosen twice.")
        seen.add(at)
        if extension is not None and extension.kind in SINGLE:
            if extension.kind in kinds:
                out.setdefault(name, []).append(
                    f"A Blend uses one extension for {KINDS[extension.kind].label.lower()}."
                )
            kinds.add(extension.kind)
        if choice in known:
            continue
        if extension is None or extension.problem is not None:
            out.setdefault(name, []).append("No enabled module on this server offers this extension.")
            continue
        if extension.kind == PERSONAL:
            out.setdefault(name, []).append("Each person turns this on for themselves, under My taste.")
            continue
        for key, problem in _settings(extension, choice.config)[1].items():
            out.setdefault(f"{name}.config.{key}", []).append(problem)
    return out


def chosen(db: Session, blend: Blend) -> list[tuple[ExtensionChoice, Extension | None, str | None]]:
    """The Blend's choices with the extension each one stands for and why it can't be used (None: it can): ``removed``,
    ``disabled``, ``permission``, ``settings``."""
    choices = config.load(blend).rules.extensions
    if not choices:
        return []
    found = {(e.module_id, e.key): e for e in declared(db)}
    out: list[tuple[ExtensionChoice, Extension | None, str | None]] = []
    for choice in choices:
        extension = found.get((choice.module_id, choice.key))
        if extension is None or extension.kind == PERSONAL:
            out.append((choice, None, "removed"))
        elif extension.problem is not None:
            out.append((choice, extension, extension.problem))
        else:
            wrong = _settings(extension, choice.config)[1]
            out.append((choice, extension, "settings" if wrong else None))
    return out


def listing(db: Session, user: User) -> dict[str, Any]:
    """``GET /blends/extensions``: the kinds, and what enabled modules offer."""
    from sonara.services.blend import preferences

    mine = set(preferences.get(db, user).modules)
    kinds = [
        {**label.out(kind), "single": kind in SINGLE, "personal": kind == PERSONAL}
        for kind, label in KINDS.items()
    ]
    items = [
        {**e.out(), "fields": e.fields, "on": e.module_id in mine if e.kind == PERSONAL else None}
        for e in offered(db)
    ]
    return {"kinds": kinds, "items": items}


def used(db: Session, blend: Blend, *, configure: bool) -> dict[str, Any]:
    """``GET /blends/{id}/extensions``: the Blend's choices. ``config`` and ``reason`` for people with ``configure`` only.
    ``failed``: it didn't answer for the current playlist, or when it was last asked for statistics."""
    from sonara.services.blend import module_cards

    snapshot = db.get(BlendSnapshot, blend.current_snapshot_id) if blend.current_snapshot_id else None
    warnings = {w.get("code") for w in (snapshot.warnings if snapshot is not None else None) or []}
    warnings |= module_cards.warnings(db, blend)
    items = []
    for choice, extension, problem in chosen(db, blend):
        item: dict[str, Any] = (
            extension.out()
            if extension is not None
            else {"module_id": choice.module_id, "module_name": None, "key": choice.key, "kind": None, "label": choice.key,
                  "description": ""}
        )  # fmt: skip
        item["available"] = problem is None
        item["failed"] = f"module_failed:{choice.key}" in warnings
        if configure:
            item |= {"reason": problem, "config": choice.config}
        items.append(item)
    return {"items": items, "can_change": configure}


# --- references -----------------------------------------------------------------------------------------------------


class _Refs:
    """Short names for ids, for one call: ``m1``, ``r1``… Which id gets which says nothing (they're handed out in the order
    of a hash, not by when someone joined or how well a track fits)."""

    def __init__(self, prefix: str, ids: Iterable[Any], salt: str) -> None:
        unique = {str(i): i for i in ids}
        order = sorted(unique, key=lambda i: hashlib.sha256(f"{salt}:{i}".encode()).digest())
        self.by_id = {i: f"{prefix}{n}" for n, i in enumerate(order, 1)}
        self.by_ref = {ref: unique[i] for i, ref in self.by_id.items()}

    def ref(self, value: Any) -> str | None:
        return self.by_id.get(str(value))


class _BadAnswer(Exception):
    """An answer that doesn't fit; ``str()`` says where and why, without repeating what the module sent."""


@dataclass
class _Call:
    """One call to one module: who and what the references in it stand for."""

    people: _Refs
    recordings: _Refs
    request: dict[str, Any]

    def person(self, ref: Any, where: str) -> uuid.UUID:
        if not isinstance(ref, str) or ref not in self.people.by_ref:
            raise _BadAnswer(f"{where}: not a participant of this request")
        value: uuid.UUID = self.people.by_ref[ref]
        return value

    def recording(self, ref: Any, where: str) -> str:
        if not isinstance(ref, str) or ref not in self.recordings.by_ref:
            raise _BadAnswer(f"{where}: not a recording of this request")
        return str(self.recordings.by_ref[ref])


# --- what is sent ---------------------------------------------------------------------------------------------------


def _people(db: Session, members: Sequence[BlendMember], kind: str) -> dict[uuid.UUID, MemberTaste]:
    """Those of these participants this kind of extension may work with, by their switches."""
    from sonara.services.blend import taste

    needs = NEEDS.get(kind, frozenset())
    found = taste.for_members(db, members, purpose="module")
    return {
        i: t
        for i, t in found.items()
        if needs <= t.sharing and not (kind == "challenge" and t.anonymous)  # a question would point at them
    }


def _names(db: Session, tastes: Iterable[MemberTaste], candidates: Iterable[Candidate]) -> dict[str, str]:
    wanted: set[uuid.UUID] = set()
    for taste in tastes:
        for dimension in ("genres", "subgenres"):
            for value in taste.profile.blended(dimension):
                try:
                    wanted.add(uuid.UUID(value))
                except ValueError:
                    continue
    for candidate in candidates:
        wanted.update(candidate.genres)
    if not wanted:
        return {}
    return {str(i): name for i, name in db.execute(select(Genre.id, Genre.name).where(Genre.id.in_(wanted)))}


def _rounded(weights: Mapping[str, float], top: int) -> dict[str, float]:
    ordered = sorted(weights.items(), key=lambda row: (-row[1], row[0]))[:top]
    return {k: round(v, 3) for k, v in ordered if round(v, 3) > 0}


def _sound(values: Mapping[str, float | None]) -> dict[str, float]:
    """Measured sound, rounded: the tempo to 5 BPM, loudness to 2 dB, the rest (0 to 1) to a tenth."""
    out: dict[str, float] = {}
    for name in ("bpm", "energy", "danceability", "loudness"):
        value = values.get(name)
        if value is None:
            continue
        step = {"bpm": 5, "loudness": 2}.get(name)
        out[name] = float(round(value / step) * step) if step else round(min(1.0, max(0.0, value)), 1)
    return out


def _taste(
    taste: MemberTaste, kind: str, names: Mapping[str, str], refs: Mapping[str, _Refs]
) -> dict[str, Any]:
    """One participant's taste as proportions. ``confidence`` in tenths: an exact one would give the number of plays."""
    parts, profile = PARTS[kind], taste.profile
    out: dict[str, Any] = {"confidence": round(taste.confidence, 1)}
    for dimension in _ALL:
        if dimension not in parts:
            continue
        values: dict[str, float] = {}
        for value, share in profile.blended(dimension).items():
            shown: str | None = value
            if dimension in refs:
                shown = refs[dimension].ref(value)
            elif dimension in ("genres", "subgenres"):
                shown = names.get(value)
            if shown:
                values[shown] = values.get(shown, 0.0) + share
        out[dimension] = _rounded(values, TOP[dimension])
    if "recordings" in parts:
        strongest = sorted(profile.affinities, key=lambda a: (-a.score, a.key))[: TOP["recordings"]]
        out["recordings"] = _rounded(
            {ref: min(1.0, a.score) for a in strongest if (ref := refs["recordings"].ref(a.key))},
            TOP["recordings"],
        )
    if "sound" in parts:
        windows = (*(profile.window(name) for name in WINDOWS), profile.chosen)
        latest = next((w.sound for w in windows if w.sound), {})
        out["sound"] = _sound(latest)
    if "habits" in parts:
        out["habits"] = {
            name: round(value, 1)
            for name in ("completion", "skips", "repeats", "discovery", "diversity")
            if (value := getattr(profile.habits, name)) is not None
        }
    return out


def _candidate(candidate: Candidate, names: Mapping[str, str], refs: Mapping[str, _Refs]) -> dict[str, Any]:
    weights = {ref: round(min(1.0, max(0.0, float(w))), 3)
               for i, w in candidate.weights.items() if (ref := refs["people"].ref(i))}  # fmt: skip
    return {
        "ref": refs["recordings"].ref(candidate.key),
        "artist": refs["artists"].ref(candidate.artist_id) if candidate.artist_id else None,
        "genres": sorted({names[str(g)] for g in candidate.genres if str(g) in names}),
        "decade": candidate.decade // 10 * 10 if candidate.decade else None,
        "language": candidate.language,
        "version_type": candidate.version_type,
        "in_library": candidate.in_library,
        "sound": _sound({n: getattr(candidate, n) for n in ("bpm", "energy", "danceability", "loudness")}),
        "weights": dict(sorted(weights.items())),
    }


def _votes(payload: Mapping[str, Any], people: _Refs, recordings: _Refs) -> dict[str, Any]:
    """Votes as counts, of the people who allow extensions only (Sonara counts the others' itself)."""
    tracks = []
    for key, by in payload["votes"].items():
        counts = dict.fromkeys(VOTES, 0)
        for member_id, values in by.items():
            if people.ref(member_id) is None:
                continue
            for value in {values} if isinstance(values, str) else set(values):
                if value not in counts:
                    raise ValueError(f"unknown vote {value!r}")
                counts[value] += 1
        ref = recordings.ref(key)
        if ref is not None:
            tracks.append({"ref": ref, "counts": {k: n for k, n in counts.items() if n}})
    voters = sum(1 for i in {str(v) for v in payload["voters"]} if people.ref(i) is not None)
    return {"recordings": sorted(tracks, key=lambda t: int(t["ref"][1:])), "voters": voters}


def _build(
    db: Session,
    blend: Blend,
    extension: Extension,
    tastes: Mapping[uuid.UUID, MemberTaste],
    payload: Mapping[str, Any],
) -> _Call:
    """The request of one call. Takes known parts of ``payload`` only (unknown ones are a mistake of the caller)."""
    kind = extension.kind
    candidates: list[Candidate] = list(payload.get("candidates") or ())[:MAX_CANDIDATES]
    salt = f"{extension.module_id}:{blend.id}"
    keys: list[str] = [c.key for c in candidates]
    if kind == "voting":
        keys = list(payload["votes"])[:MAX_CANDIDATES]
    elif "recordings" in PARTS[kind]:
        for taste in tastes.values():
            strongest = sorted(taste.profile.affinities, key=lambda a: (-a.score, a.key))
            keys += [a.key for a in strongest[: TOP["recordings"]]]
    artists: set[str] = {str(c.artist_id) for c in candidates if c.artist_id}
    albums: set[str] = set()
    if "artists" in PARTS[kind]:
        artists.update(a for t in tastes.values() for a in t.profile.blended("artists"))
        albums.update(a for t in tastes.values() for a in t.profile.blended("albums"))
    refs = {"people": _Refs("m", tastes, salt), "recordings": _Refs("r", keys, salt),
            "artists": _Refs("a", artists, salt), "albums": _Refs("b", albums, salt)}  # fmt: skip
    names = _names(db, tastes.values() if PARTS[kind] else (), candidates)
    settings = config.load(blend)
    request: dict[str, Any] = {
        "version": VERSION,
        "kind": kind,
        "blend": {"type": blend.type, "mode": settings.mode},
    }
    if PARTS[kind]:
        people = [{"ref": refs["people"].ref(i), **_taste(t, kind, names, refs)} for i, t in tastes.items()]
        request["participants"] = sorted(people, key=lambda p: int(p["ref"][1:]))
    if kind in ("strategy", "rule", "challenge"):
        sent = [_candidate(c, names, refs) for c in candidates]
        request["recordings"] = sorted(sent, key=lambda c: int(c["ref"][1:]))
    if kind in ("strategy", "rule"):
        request["length"] = int(payload["length"])
    elif kind == "challenge":
        request["count"] = min(MAX_QUESTIONS, max(1, int(payload["count"])))
    elif kind == "voting":
        request.update(_votes(payload, refs["people"], refs["recordings"]))
    elif kind == "artwork":
        lowest, highest = IMAGE_SIZES
        request["size"] = min(highest, max(lowest, int(payload["size"])))
        request["colors"] = [c for c in payload.get("colors") or () if re.fullmatch(r"#[0-9a-fA-F]{6}", c)][
            :12
        ]
    return _Call(refs["people"], refs["recordings"], request)


PAYLOADS: dict[str, tuple[frozenset[str], frozenset[str]]] = {  # kind → what it must have, what it may have
    "compatibility": (frozenset(), frozenset()),
    "strategy": (frozenset({"candidates", "length"}), frozenset()),
    "rule": (frozenset({"candidates", "length"}), frozenset()),
    "voting": (frozenset({"votes", "voters"}), frozenset()),
    "statistics": (frozenset(), frozenset()),
    "challenge": (frozenset({"candidates", "count"}), frozenset()),
    "artwork": (frozenset({"size"}), frozenset({"colors"})),
}


# --- what may come back ---------------------------------------------------------------------------------------------


class _Shape(BaseModel):
    """Answers are read strictly (a number in quotes isn't a number); fields Sonara doesn't know are left out."""

    model_config = ConfigDict(extra="ignore", strict=True, allow_inf_nan=False)


Score = Annotated[float, Field(ge=0, le=100)] | None
Part = Annotated[float, Field(ge=0, le=1)]
Ref = Annotated[str, Field(max_length=16)]
Weight = Annotated[float, Field(ge=0, le=1_000_000)]


class _Pair(_Shape):
    members: list[Ref] = Field(min_length=2, max_length=2)
    overall: Score = None
    categories: dict[str, Score] = Field(default_factory=dict, max_length=50)


class _Compatibility(_Shape):
    overall: Score
    categories: dict[str, Score] = Field(default_factory=dict, max_length=50)
    pairs: list[_Pair] = Field(default_factory=list, max_length=5000)


class _Strategy(_Shape):
    scores: dict[Ref, Part] = Field(min_length=1, max_length=MAX_CANDIDATES)


class _Rule(_Shape):
    exclude: list[Ref] = Field(max_length=MAX_CANDIDATES)


class _Voting(_Shape):
    keep: dict[Ref, bool] = Field(max_length=MAX_CANDIDATES)


class _Card(_Shape):
    label: str = Field(min_length=1, max_length=200)
    value: str | int | float
    detail: str | None = Field(default=None, max_length=1000)
    member: Ref | None = None


class _Statistics(_Shape):
    cards: list[_Card] = Field(max_length=MAX_CARDS)


class _Option(_Shape):
    text: str | None = Field(default=None, min_length=1, max_length=200)
    member: Ref | None = None
    recording: Ref | None = None


class _Question(_Shape):
    prompt: str = Field(min_length=1, max_length=500)
    options: list[_Option] = Field(min_length=2, max_length=MAX_OPTIONS)
    correct: int = Field(ge=0, lt=MAX_OPTIONS)
    explanation: str | None = Field(default=None, max_length=1000)


class _Challenge(_Shape):
    questions: list[_Question] = Field(max_length=MAX_QUESTIONS)


class _Artwork(_Shape):
    png: str = Field(min_length=1)


class _Known(_Shape):
    """Something a taste-profile extension names: by its id in Sonara, its MusicBrainz id, or its name."""

    id: str | None = Field(default=None, max_length=64)
    musicbrainz_id: str | None = Field(default=None, max_length=64)
    name: str | None = Field(default=None, max_length=500)
    weight: Weight


class _Profile(_Shape):
    artists: list[_Known] = Field(default_factory=list, max_length=500)
    genres: list[_Known] = Field(default_factory=list, max_length=100)
    decades: dict[str, Weight] = Field(default_factory=dict, max_length=30)
    languages: dict[str, Weight] = Field(default_factory=dict, max_length=60)
    moods: dict[str, Weight] = Field(default_factory=dict, max_length=100)


def _line(value: Any, limit: int, where: str) -> str:
    """Plain text with something in it."""
    shown = plain_text(value, limit)
    if not shown:
        raise _BadAnswer(f"{where}: needs text")
    return shown


def _score(value: float | None) -> int | None:
    return None if value is None else round(value)


def _categories(values: Mapping[str, float | None], where: str) -> dict[str, int | None]:
    unknown = sorted(set(values) - set(registry.COMPATIBILITY_CATEGORIES))
    if unknown:
        raise _BadAnswer(f"{where}: unknown category")
    return {code: _score(v) for code, v in values.items()}


def _read_compatibility(call: _Call, answer: _Compatibility) -> dict[str, Any]:
    pairs, seen = [], set()
    for n, pair in enumerate(answer.pairs):
        where = f"pairs.{n}"
        a, b = (call.person(ref, f"{where}.members") for ref in pair.members)
        both = frozenset((a, b))
        if a == b or both in seen:
            raise _BadAnswer(f"{where}: the same people twice")
        seen.add(both)
        pairs.append({"members": (a, b), "overall": _score(pair.overall),
                      "categories": _categories(pair.categories, f"{where}.categories")})  # fmt: skip
    return {"overall": _score(answer.overall), "categories": _categories(answer.categories, "categories"),
            "pairs": pairs}  # fmt: skip


def _read_strategy(call: _Call, answer: _Strategy) -> dict[str, float]:
    given = {call.recording(ref, "scores"): value for ref, value in answer.scores.items()}
    return {str(key): given.get(str(key), 0.0) for key in call.recordings.by_ref.values()}


def _read_rule(call: _Call, answer: _Rule) -> frozenset[str]:
    return frozenset(call.recording(ref, "exclude") for ref in answer.exclude)


def _read_voting(call: _Call, answer: _Voting) -> dict[str, Any]:
    keep = {call.recording(ref, "keep"): value for ref, value in answer.keep.items()}
    return {"keep": keep, "counted": frozenset(call.people.by_ref.values())}


def _read_statistics(call: _Call, answer: _Statistics) -> list[dict[str, Any]]:
    out = []
    for n, card in enumerate(answer.cards):
        where = f"cards.{n}"
        value = card.value if isinstance(card.value, str) else f"{card.value:,.10g}"
        out.append({"label": _line(card.label, 60, f"{where}.label"), "value": _line(value, 80, f"{where}.value"),
                    "detail": plain_text(card.detail, 200) or None,
                    "member_id": call.person(card.member, f"{where}.member") if card.member else None})  # fmt: skip
    return out


def _read_challenge(call: _Call, answer: _Challenge) -> list[dict[str, Any]]:
    out = []
    for n, question in enumerate(answer.questions):
        where = f"questions.{n}"
        options: list[dict[str, Any]] = []
        for i, option in enumerate(question.options):
            at = f"{where}.options.{i}"
            if [option.text, option.member, option.recording].count(None) != 2:
                raise _BadAnswer(f"{at}: one of text, member and recording")
            if option.member is not None:
                options.append({"member_id": call.person(option.member, at)})
            elif option.recording is not None:
                options.append({"key": call.recording(option.recording, at)})
            else:
                options.append({"text": _line(option.text, 120, at)})
        if any(option in options[:i] for i, option in enumerate(options)):
            raise _BadAnswer(f"{where}: an option is there twice")
        if question.correct >= len(options):
            raise _BadAnswer(f"{where}.correct: no such option")
        out.append({"prompt": _line(question.prompt, 200, f"{where}.prompt"), "options": options,
                    "correct": question.correct, "explanation": plain_text(question.explanation, 300) or None})  # fmt: skip
    return out


def _read_artwork(call: _Call, answer: _Artwork) -> bytes:
    """The picture drawn again by Sonara: only its pixels are kept, nothing else that was in the file."""
    from sonara.services.library.artwork import InvalidImage, open_image

    try:
        data = base64.b64decode(answer.png, validate=True)
        image, mime, _ = open_image(data)
    except (binascii.Error, ValueError, InvalidImage):
        raise _BadAnswer("png: not a picture Sonara can read") from None
    lowest, highest = IMAGE_SIZES
    if mime != "image/png":
        raise _BadAnswer("png: not a PNG")
    if image.width != image.height or not lowest <= image.width <= highest:
        raise _BadAnswer(f"png: a square of {lowest} to {highest} pixels")
    drawn = image.convert("RGBA")
    canvas = Image.new("RGB", drawn.size)  # what is transparent becomes black
    canvas.paste(drawn, mask=drawn.getchannel("A"))
    out = io.BytesIO()
    canvas.save(out, "PNG", optimize=True)
    return out.getvalue()


_READ: dict[str, tuple[type[_Shape], Callable[[_Call, Any], Any]]] = {
    "compatibility": (_Compatibility, _read_compatibility),
    "strategy": (_Strategy, _read_strategy),
    "rule": (_Rule, _read_rule),
    "voting": (_Voting, _read_voting),
    "statistics": (_Statistics, _read_statistics),
    "challenge": (_Challenge, _read_challenge),
    "artwork": (_Artwork, _read_artwork),
}


# --- calling --------------------------------------------------------------------------------------------------------


def _nothing_open(db: Session) -> None:
    """RuntimeError when the session's transaction has written or locked anything (PostgreSQL gave it an id then)."""
    if db.scalar(text("SELECT pg_current_xact_id_if_assigned()::text")) is not None:
        raise RuntimeError(
            "Blend extensions are asked outside of transactions with changes or locks: commit first (ctx.checkpoint)"
        )


def _ask(
    extension: Extension,
    request: Mapping[str, Any],
    read: Callable[[dict[str, Any]], Any],
    *,
    user_id: uuid.UUID | None = None,
) -> Answer:
    """One call in its own database session (the module's log is kept even when the job fails later)."""
    from sonara.db.session import get_sessionmaker
    from sonara.services.modules import client

    failed = Answer(extension.key, extension.label, warning=f"module_failed:{extension.key}", module_id=extension.module_id)  # fmt: skip
    path = PATH.format(key=extension.key, operation=BLEND_KINDS[extension.kind])
    most = MAX_IMAGE_ANSWER_BYTES if extension.kind == "artwork" else MAX_ANSWER_BYTES
    with get_sessionmaker()() as own:
        module = own.get(Module, extension.module_id)
        if module is None:
            return failed
        try:
            answer = client.call(own, module, "POST", path, dict(request), kind="call",
                                 timeout=extension.timeout_ms / 1000, user_id=user_id, max_bytes=most)  # fmt: skip
        except client.ModuleCallError as exc:
            own.commit()
            logger.info("Blend extension %s of %s failed: %s", extension.key, extension.module_id, exc.code)
            return failed
        try:
            data = read(answer)
        except ValidationError as exc:
            first = exc.errors(include_input=False, include_url=False, include_context=False)[0]
            wrong = f"{'.'.join(str(p) for p in first['loc']) or 'answer'}: {first['msg']}"
        except _BadAnswer as exc:
            wrong = str(exc)
        else:
            own.commit()
            return Answer(extension.key, extension.label, data=data, module_id=extension.module_id)
        client.record(own, module, "call", "error", f"POST {path}: the answer doesn't fit: {wrong}")
        own.commit()
    return failed


def run(db: Session, blend: Blend, kind: str, payload: Mapping[str, Any]) -> list[Answer]:
    """Ask the extensions of ``kind`` the Blend's owner chose (``rules.extensions``); none chosen: an empty list at once.
    Call it from jobs only (it talks to modules), with everything committed. ``payload``: see the list above; real member
    ids and recording keys, which this function replaces by references, leaving out who has the ``modules`` switch off.
    ``blend`` should be as fresh as the last checkpoint: people's switches are read again here."""
    from sonara.services.blend import access, told

    if kind not in PAYLOADS:
        raise ValueError(f"unknown kind of Blend extension {kind!r} (one of {', '.join(PAYLOADS)})")
    must, may = PAYLOADS[kind]
    if not must <= set(payload) <= must | may:
        raise ValueError(f"a {kind} extension takes {', '.join(sorted(must | may)) or 'no payload'}")
    _nothing_open(db)
    out: list[Answer] = []
    tastes: dict[uuid.UUID, MemberTaste] | None = None
    about: dict[str, dict[str, Any]] = {}
    for choice, extension, problem in chosen(db, blend):
        if extension is None or extension.kind != kind:
            continue
        if problem is not None:
            out.append(Answer(extension.key, extension.label, warning=f"module_failed:{extension.key}",
                              module_id=extension.module_id))  # fmt: skip
            continue
        if tastes is None:
            members = access.members(db, blend.id)
            tastes = _people(db, members, kind)
            about = told.note(m for m in members if m.id in tastes)
        if len(tastes) < (2 if kind == "compatibility" else 1):
            continue
        call = _build(db, blend, extension, tastes, payload)
        if kind in ("strategy", "rule", "voting") and not call.recordings.by_ref:
            continue
        shape, read = _READ[kind]
        config_ = _settings(extension, choice.config)[0]

        def check(answer: dict[str, Any], shape: Any = shape, read: Any = read, call: _Call = call) -> Any:
            return read(call, shape.model_validate(answer))

        out.append(replace(_ask(extension, {**call.request, "config": config_}, check), about=about))
    return out


# --- one person's taste ---------------------------------------------------------------------------------------------


def for_person(db: Session, user: User) -> list[Answer]:
    """What the modules this person turned on for themselves (``preferences.modules``) know about their taste, for their
    ``profile`` job: ``data`` is ``{dimension: {id: share}}`` (artists and genres as ids, what this server doesn't have left
    out), to be counted with what they said (``TasteProfile.chosen``), under the same switches. The request has the
    person's id, as every call a module gets on somebody's behalf, and nothing else."""
    from sonara.services.blend import preferences

    _nothing_open(db)
    wanted = set(preferences.get(db, user).modules)
    out: list[Answer] = []
    if not wanted or not user.is_active:
        return out
    for extension in offered(db):
        if extension.kind == PERSONAL and extension.module_id in wanted:
            request = {"version": VERSION, "kind": PERSONAL}
            out.append(_ask(extension, request, lambda answer: _read_profile(db, _Profile.model_validate(answer)),
                            user_id=user.id))  # fmt: skip
    return out


def _uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(value) if value else None
    except ValueError:
        return None


def _artists(db: Session, items: Iterable[_Known]) -> dict[str, float]:
    """Weights by artist id. A name that several artists have stands for none of them."""
    from sonara.services.library.text import fold

    items = list(items)
    ids = {i for item in items if (i := _uuid(item.id))}
    mbids = {i for item in items if (i := _uuid(item.musicbrainz_id))}
    names = {n for item in items if (n := fold(item.name))}
    known = set(db.scalars(select(Artist.id).where(Artist.id.in_(ids)))) if ids else set()
    by_mbid: dict[uuid.UUID | None, uuid.UUID] = {}
    if mbids:
        rows = db.execute(select(Artist.musicbrainz_id, Artist.id).where(Artist.musicbrainz_id.in_(mbids)))
        by_mbid = {row.musicbrainz_id: row.id for row in rows}
    by_name: dict[str, uuid.UUID] = {}
    if names:
        named = db.execute(
            select(Artist.name_normalized, func.array_agg(Artist.id))
            .where(Artist.name_normalized.in_(names))
            .group_by(Artist.name_normalized)
        )
        by_name = {name: found[0] for name, found in named if len(found) == 1}
    out: dict[str, float] = {}
    for item in items:
        given, mbid = _uuid(item.id), _uuid(item.musicbrainz_id)
        found = (given if given in known else None) or by_mbid.get(mbid) or by_name.get(fold(item.name))
        if found is not None:
            out[str(found)] = out.get(str(found), 0.0) + item.weight
    return out


def _genres(db: Session, items: Sequence[_Known]) -> dict[str, float]:
    from sonara.services.metadata.genres import GenreIndex, genre_key

    if not items:
        return {}
    index = GenreIndex.load(db)
    out: dict[str, float] = {}
    for item in items:
        given = _uuid(item.id)
        found = given if given in index.parents else index.keys.get(genre_key(item.name or ""))
        if found is not None:
            out[str(found)] = out.get(str(found), 0.0) + item.weight
    return out


def _read_profile(db: Session, answer: _Profile) -> dict[str, dict[str, float]]:
    from sonara.services.metadata.categories import MoodIndex, mood_key, normalize_language

    decades: dict[str, float] = {}
    for value, weight in answer.decades.items():
        if not re.fullmatch(r"(1[89]|20)\d0", value):
            raise _BadAnswer("decades: years like 1990")
        decades[value] = weight
    languages: dict[str, float] = {}
    for value, weight in answer.languages.items():
        code = normalize_language(value)
        if code is not None:
            languages[code] = languages.get(code, 0.0) + weight
    moods: dict[str, float] = {}
    if answer.moods:
        index = MoodIndex.load(db)
        slugs = {mood_id: slug for slug, mood_id in index.by_slug.items()}
        for value, weight in answer.moods.items():
            mood_id = index.keys.get(mood_key(value)) or index.by_slug.get(value)
            if mood_id is not None:
                slug = slugs[mood_id]
                moods[slug] = moods.get(slug, 0.0) + weight
    found = {"artists": _artists(db, answer.artists), "genres": _genres(db, answer.genres), "decades": decades,
             "languages": languages, "moods": moods}  # fmt: skip
    return {dimension: shares(weights) for dimension, weights in found.items() if weights}
