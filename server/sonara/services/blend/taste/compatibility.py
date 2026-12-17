"""Musical compatibility (decisions §6.5): how similar the music of two people, and of a whole Blend, is.

**A pair** is compared in the categories of ``registry.COMPATIBILITY_CATEGORIES``. Each gets a score from 0 (nothing in
common) to 100 (the same), or none, with the reason: **nothing known is never "different"**. A category needs both people
to share it, enough behind it on both sides, and the information itself (tags, analysis) for at least a fifth of what
they play. The pair's score is the weighted mean of what could be compared: at least three categories, one of them about
the music itself, and at least 50 plays or 10 likes on both sides. **The Blend's** score is the mean of its pairs.

* How music spreads over genres, decades, languages and versions is compared with Time Machine's Jensen-Shannon
  divergence. Artists, subgenres and tracks have long tails, so someone with 60 plays could never look like someone with a
  million: there, half of the score says how much of the music of one is in the list of the other, and the shorter list
  decides more.
* Only shares and parts are compared, never amounts, so how much someone listens changes nothing.
* Sound comes from Sonara's own analysis (``estimated``); what rests only on likes and choices is ``chosen``.

**Points.** The job ``compatibility`` stores one point per pair and day, and one for the Blend, when something changed.
Older days are never computed again. Each point keeps which switches it rests on, per person and category.

**Reading.** :func:`latest` and :func:`history` apply everyone's switches as they are *now*: a pair of someone who turned
compatibility off is gone, also from the mean, and a category that rested on something since turned off counts no more. Two
people are shown as a pair only to those who may know both names; what they have in common is named in the viewer's own
restrictions (:func:`out`).
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from itertools import combinations
from statistics import fmean
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendCompatibility, BlendMember, User
from sonara.services.blend import config, jobs, registry, signals
from sonara.services.blend.naming import People
from sonara.services.blend.taste import _queue
from sonara.services.blend.taste.document import DIMENSIONS, WINDOWS, MemberTaste
from sonara.services.blend.taste.fit import alike, average_sound, known_share
from sonara.services.blend.taste.gate import allowing, for_blend
from sonara.services.timemachine.analytics import MIN_KNOWN_SHARE, jensen_shannon

__all__ = [
    "REASONS",
    "WEIGHTS",
    "Latest",
    "Pair",
    "Score",
    "compare",
    "forget_shared",
    "history",
    "job_key",
    "latest",
    "out",
    "request",
]

logger = logging.getLogger(__name__)

ALGORITHM = registry.ALGORITHM_VERSIONS["compatibility"]

# How much each category counts in a pair's score.
WEIGHTS: dict[str, float] = {
    "artists": 0.22, "tracks": 0.12, "genres": 0.18, "subgenres": 0.10, "eras": 0.10, "sound": 0.10,
    "languages": 0.06, "habits": 0.04, "recordings": 0.04, "discovery": 0.04,
}  # fmt: skip
assert set(WEIGHTS) == set(registry.COMPATIBILITY_CATEGORIES)
MUSIC = (
    "artists",
    "tracks",
    "genres",
    "subgenres",
)  # one of these must be there, or a score says nothing about music
MIN_CATEGORIES = 3
MIN_CONFIDENCE = 0.5  # 50 plays or 10 likes (``document.confidence``)
MIN_CATEGORY_CONFIDENCE = 0.3  # about 20 plays or 5 likes
MIN_TRACKS = 5  # tracks known on both sides before "no shared tracks" means something
SAME_WORK = 0.6  # another recording of the same song, against 1 for the same recording
NEIGHBOR = 0.2  # how much of a decade's share also counts for the ones beside it
SHARED = 10  # things in common kept per category
WAITS = 5  # how often a comparison waits for profiles that are being built
WAIT = timedelta(minutes=2)
ROUNDS = 5

# Differences that count as "nothing in common" (people's averages lie close together; for sound: ``fit.SOUND_RANGE``).
_HABIT_RANGE = {"completion": 0.4, "skips": 0.3, "repeats": 0.5, "diversity": 0.5}
_DISCOVERY_RANGE = 0.5

REASONS: dict[str, str] = {
    "not_shared": "Not everyone here shares what this needs.",
    "too_little": "There isn't enough music to compare yet.",
    "not_known": "Too little of the music has the tags this needs.",
    "not_analyzed": "Too little of the music has been analyzed yet.",
    "no_history": "There isn't enough listening to compare yet.",
    "changed": "What people share changed since this was compared. It's compared again soon.",
    "few_categories": "There are too few things that could be compared.",
    "few_people": "Scores need at least two participants who allow them.",
    "waiting": "These people's music hasn't been compared yet.",
}

_WHOLE: tuple[uuid.UUID | None, uuid.UUID | None] = (None, None)  # the Blend's own points
_NOBODY = uuid.UUID(int=0)
# What the things in common of a category are (``_names``).
_NAMED = {"artists": "artists", "tracks": "tracks", "genres": "genres", "subgenres": "genres", "eras": "decades",
          "sound": "moods", "languages": "languages", "recordings": "version_types"}  # fmt: skip

NOTE_IMPORTED = "Imported listening history counts since this day."
NOTE_ALGORITHM = "Sonara compares music differently since this day."


# --- comparing two people (no database) -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Category:
    """One category of a pair. ``score`` None: not compared, ``reason`` says why (:data:`REASONS`). ``uses``: the
    switches each side's part rests on. ``shared``: what both have, strongest first: ids, recording keys or codes."""

    score: int | None
    reason: str | None = None
    basis: str = "measured"
    uses: tuple[tuple[str, ...], tuple[str, ...]] = ((), ())
    shared: tuple[str, ...] = ()


@dataclass(frozen=True)
class Pair:
    """The comparison of two people. ``module``: the key of the extension that scored them instead of Sonara."""

    score: float | None
    reason: str | None
    categories: dict[str, Category] = field(default_factory=dict)
    module: str | None = None


def _score(similarity: float) -> int:
    return round(100 * min(1.0, max(0.0, similarity)))


def _missing(a: MemberTaste, b: MemberTaste, *switches: str) -> str | None:
    """Why a category can't be compared at all, before looking at the music."""
    if not (a.allows(*switches) and b.allows(*switches)):
        return "not_shared"
    if min(a.confidence, b.confidence) < MIN_CATEGORY_CONFIDENCE:
        return "too_little"
    return None


def _rests_on(taste: MemberTaste, dimension: str | None, *, sound: bool = False) -> tuple[str, ...]:
    """The switches someone's side of a category rests on."""
    uses = [DIMENSIONS[dimension]] if dimension is not None else ["genres"] if sound else []
    for name in WINDOWS:
        window = taste.profile.window(name)
        if (window.sound if sound else window.of(dimension or "")) or (sound and window.of("moods")):
            uses.append("history")
            if name == "earlier":
                uses.append("historical")
    return _plays(taste, uses)


def _plays(taste: MemberTaste, uses: Iterable[str]) -> tuple[str, ...]:
    found = dict.fromkeys(uses)
    if "history" in found and taste.profile.with_private:
        found["private_sessions"] = None
    return tuple(found)


def _basis(*uses: Sequence[str]) -> str:
    return "measured" if all("history" in u for u in uses) else "chosen"


def _in_common(p: Mapping[str, float], q: Mapping[str, float]) -> tuple[str, ...]:
    both = sorted(p.keys() & q.keys(), key=lambda k: (-min(p[k], q[k]), k))
    return tuple(both[:SHARED])


def _covered(p: Mapping[str, float], q: Mapping[str, float]) -> float:
    """How much of the music of each is in the other's list, the part of the shorter list counting more: a short list
    can't have what a long one has, but the other way round it says what it says."""
    in_q = sum(v for k, v in p.items() if k in q) / sum(p.values())
    in_p = sum(v for k, v in q.items() if k in p) / sum(q.values())
    return (in_q * len(q) + in_p * len(p)) / (len(p) + len(q))


def _neighbors(decades: Mapping[str, float]) -> dict[str, float]:
    """Decades with a part of their share on the ones beside them: the nineties are closer to the eighties than to the
    fifties."""
    out: dict[str, float] = defaultdict(float)
    for decade, share in decades.items():
        out[decade] += share * (1 - 2 * NEIGHBOR)
        for other in (int(decade) - 10, int(decade) + 10):
            out[str(other)] += share * NEIGHBOR
    return out


def _spread(a: MemberTaste, b: MemberTaste, dimension: str, *, long_tail: bool = False) -> Category:
    """How alike two people's music spreads over the values of one dimension."""
    reason = _missing(a, b, DIMENSIONS[dimension])
    if reason is not None:
        return Category(None, reason)
    p, q = a.profile.blended(dimension), b.profile.blended(dimension)
    if (
        min(known_share(a.profile, dimension), known_share(b.profile, dimension)) < MIN_KNOWN_SHARE
        or not p
        or not q
    ):
        return Category(None, "not_known")
    uses = (_rests_on(a, dimension), _rests_on(b, dimension))
    if dimension == "decades":
        similarity = 1 - jensen_shannon(_neighbors(p), _neighbors(q))
    else:
        similarity = 1 - jensen_shannon(p, q)
    if long_tail:
        similarity = (similarity + _covered(p, q) ** 0.5) / 2
    return Category(_score(similarity), None, _basis(*uses), uses, _in_common(p, q))


def _tracks(a: MemberTaste, b: MemberTaste) -> Category:
    reason = _missing(a, b, "tracks")
    if reason is not None:
        return Category(None, reason)
    mine = {x.key: x for x in a.profile.affinities if x.score > 0}
    theirs = {x.key: x for x in b.profile.affinities if x.score > 0}
    if min(len(mine), len(theirs)) < MIN_TRACKS:
        return Category(None, "too_little")

    def covered(of: Mapping[str, Any], by: Mapping[str, Any]) -> float:
        works = {x.work_id for x in by.values() if x.work_id is not None}
        found = sum(
            x.score
            if k in by
            else SAME_WORK * x.score
            if x.work_id is not None and x.work_id in works
            else 0.0
            for k, x in of.items()
        )
        return float(found / sum(x.score for x in of.values()))

    n, m = len(mine), len(theirs)
    similarity = ((covered(mine, theirs) * m + covered(theirs, mine) * n) / (n + m)) ** 0.5
    works = {x.work_id: x for x in sorted(theirs.values(), key=lambda x: x.score) if x.work_id is not None}
    common: list[tuple[float, str]] = []
    for key, x in mine.items():
        other = theirs.get(key) or (works.get(x.work_id) if x.work_id is not None else None)
        if other is not None:
            common.append((min(x.score, other.score), key))
    shared = tuple(k for _, k in sorted(common, key=lambda row: (-row[0], row[1]))[:SHARED])

    def rests_on(taste: MemberTaste, of: Mapping[str, Any]) -> tuple[str, ...]:
        uses = ["tracks"]
        if any(x.now or x.year for x in of.values()):
            uses.append("history")
        if any(x.earlier for x in of.values()):
            uses += ["history", "historical"]
        return _plays(taste, uses)

    uses = (rests_on(a, mine), rests_on(b, theirs))
    return Category(_score(similarity), None, _basis(*uses), uses, shared)


def _sound(a: MemberTaste, b: MemberTaste) -> Category:
    """Energy, danceability, tempo, loudness and moods. All of it is estimated from the audio and the tags."""
    reason = _missing(a, b, "genres")
    if reason is not None:
        return Category(None, reason)
    parts: list[tuple[float, float]] = []  # (weight, similarity)
    (x, known_a), (y, known_b) = average_sound(a.profile), average_sound(b.profile)
    if min(known_a, known_b) >= MIN_KNOWN_SHARE and (likeness := alike(x, y)) is not None:
        parts.append((0.6, likeness))
    shared: tuple[str, ...] = ()
    if min(known_share(a.profile, "moods"), known_share(b.profile, "moods")) >= MIN_KNOWN_SHARE:
        p, q = a.profile.blended("moods"), b.profile.blended("moods")
        if p and q:
            parts.append((0.4, 1 - jensen_shannon(p, q)))
            shared = _in_common(p, q)
    if not parts:
        return Category(None, "not_analyzed")
    similarity = sum(w * s for w, s in parts) / sum(w for w, _ in parts)
    uses = (_rests_on(a, None, sound=True), _rests_on(b, None, sound=True))
    return Category(_score(similarity), None, "estimated", uses, shared)


def _habits(a: MemberTaste, b: MemberTaste) -> Category:
    reason = _missing(a, b, "history")
    if reason is not None:
        return Category(None, reason)
    far = []
    for name, span in _HABIT_RANGE.items():
        x, y = getattr(a.profile.habits, name), getattr(b.profile.habits, name)
        if x is not None and y is not None:
            far.append(min(1.0, abs(x - y) / span))
    if len(far) < 2:
        return Category(None, "no_history")
    uses = (_plays(a, ["history"]), _plays(b, ["history"]))
    return Category(_score(1 - fmean(far)), None, "measured", uses)


def _discovery(a: MemberTaste, b: MemberTaste) -> Category:
    reason = _missing(a, b, "history")
    if reason is not None:
        return Category(None, reason)
    x, y = a.profile.habits.discovery, b.profile.habits.discovery
    if x is None or y is None:
        return Category(None, "no_history")
    uses = (_plays(a, ["history"]), _plays(b, ["history"]))
    played = "chosen" not in (a.profile.basis.source, b.profile.basis.source)
    return Category(_score(1 - min(1.0, abs(x - y) / _DISCOVERY_RANGE)), None,
                    "measured" if played else "chosen", uses)  # fmt: skip


def _costs(taste: MemberTaste, types: Sequence[str]) -> list[float]:
    """How little someone wants each version type, 0 (as good as any) to 1 (excluded)."""
    from sonara.services.versions.prefs import Prefs

    versions = taste.profile.versions
    prefs = Prefs(
        versions.mode, versions.preferred_types, versions.excluded_types, versions.explicit or "any"
    )
    worst = max(1, len(prefs.preferred_types) + 1)
    return [1.0 if (cost := prefs.rank([t])[0]) == 99 else 0.8 * min(1.0, cost / worst) for t in types]


def _recordings(a: MemberTaste, b: MemberTaste) -> Category:
    """Whether two people want the same versions of songs: which they play, and what they said they prefer."""
    parts: list[tuple[float, float]] = []
    uses: list[list[str]] = [[], []]
    shared: tuple[str, ...] = ()
    if min(a.confidence, b.confidence) < MIN_CATEGORY_CONFIDENCE:
        return Category(None, "too_little")
    played = _spread(a, b, "version_types")
    types = set(a.profile.blended("version_types")) | set(b.profile.blended("version_types"))
    if played.score is not None:
        parts.append((0.6, played.score / 100))
        uses = [list(played.uses[0]), list(played.uses[1])]
        shared = played.shared
    chosen = False
    for taste in (a, b):
        versions = taste.profile.versions
        types |= {*versions.preferred_types, *versions.excluded_types}
        chosen = chosen or versions.mode != "include_all" or bool(versions.excluded_types)
    if chosen and types:
        order = sorted(types | {"original"})
        apart = [abs(x - y) for x, y in zip(_costs(a, order), _costs(b, order), strict=True)]
        parts.append((0.4, 1 - fmean(apart)))
    clean = [t.profile.versions.explicit for t in (a, b)]
    if None not in clean and clean != ["any", "any"]:
        parts.append((0.2, 1.0 if clean[0] == clean[1] else 0.5 if "any" in clean else 0.0))
        for side in uses:
            side.append("explicit_preference")
    if not parts:
        return Category(None, played.reason or "not_known")
    similarity = sum(w * s for w, s in parts) / sum(w for w, _ in parts)
    both = (tuple(uses[0]), tuple(uses[1]))
    return Category(_score(similarity), None, _basis(*both), both, shared)


def compare(a: MemberTaste, b: MemberTaste) -> Pair:
    """Compare two people. Says the same whichever comes first."""
    categories = {
        "artists": _spread(a, b, "artists", long_tail=True),
        "tracks": _tracks(a, b),
        "genres": _spread(a, b, "genres"),
        "subgenres": _spread(a, b, "subgenres", long_tail=True),
        "eras": _spread(a, b, "decades"),
        "sound": _sound(a, b),
        "languages": _spread(a, b, "languages"),
        "habits": _habits(a, b),
        "recordings": _recordings(a, b),
        "discovery": _discovery(a, b),
    }
    score, reason = _overall({c: v.score for c, v in categories.items()}, min(a.confidence, b.confidence))
    return Pair(score, reason, categories)


def by_module(
    compared: Mapping[tuple[uuid.UUID, uuid.UUID], Pair],
    tastes: Mapping[uuid.UUID, MemberTaste],
    answers: Iterable[Any],
) -> dict[tuple[uuid.UUID, uuid.UUID], Pair]:
    """The comparisons with the scores of the module a Blend's owner chose for it (the answers of
    ``extensions.run(…, "compatibility", {})``). Pairs it doesn't mention (it only gets people who allow extensions), categories
    it doesn't mention and everything when it failed keep Sonara's own scores. A module sees all that a person shares, so
    its scores rest on every switch they have on: turning one off takes them back."""
    out = dict(compared)
    for answer in answers:
        for given in (answer.data or {}).get("pairs") or ():
            x, y = sorted(given["members"])
            own = out.get((x, y))
            if own is None:
                continue
            uses = (tuple(sorted(tastes[x].sharing)), tuple(sorted(tastes[y].sharing)))
            categories = dict(own.categories)
            for code, score in given["categories"].items():
                if code in categories:
                    categories[code] = Category(score, None if score is not None else "too_little", "estimated", uses,
                                                categories[code].shared)  # fmt: skip
            overall = given["overall"]
            out[(x, y)] = Pair(overall, None if overall is not None else "too_little", categories, answer.key)
    return out


def _overall(scores: Mapping[str, int | None], confidence: float) -> tuple[float | None, str | None]:
    """A pair's score from its categories, or why there is none."""
    found = {c: s for c, s in scores.items() if s is not None and c in WEIGHTS}
    if confidence < MIN_CONFIDENCE:
        return None, "too_little"
    if len(found) < MIN_CATEGORIES or not any(c in found for c in MUSIC):
        return None, "few_categories"
    total = sum(WEIGHTS[c] for c in found)
    return round(sum(WEIGHTS[c] * s for c, s in found.items()) / total, 1), None


# --- the stored points ----------------------------------------------------------------------------------------------


def job_key(blend_id: uuid.UUID) -> str:
    return f"compatibility:{blend_id}"


def request(db: Session, blend_id: uuid.UUID) -> None:
    """Have a Blend's people compared again: profiles, switches or who is in it changed. Cheap; nothing happens while
    Blend is off or the Blend is closed."""
    if not config.enabled(db):
        return
    status = db.scalar(select(Blend.status).where(Blend.id == blend_id))
    if status in jobs.OPEN_BLEND:
        _queue.ask(db, "compatibility", job_key(blend_id), blend_id=blend_id)


def forget_shared(db: Session, user_id: uuid.UUID) -> None:
    """Someone's listening history was deleted: which artists and tracks they had in common with others goes at once.
    The scores stay until the comparison with their new profile."""
    mine = select(BlendMember.id).where(BlendMember.user_id == user_id)
    c = BlendCompatibility
    for row in db.scalars(select(c).where(or_(c.member_a.in_(mine), c.member_b.in_(mine)))):
        if any("shared" in value for value in (row.categories or {}).values()):
            row.categories = _plain(row.categories)
            row.basis = {**(row.basis or {}), "digest": ""}
    db.flush()


def _stored(pair: Pair, a: MemberTaste, b: MemberTaste) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(categories, basis)`` of a pair's row. ``uses`` and ``shared`` stay on the server."""
    categories = {
        code: {
            "score": c.score, "reason": c.reason, "basis": c.basis if c.score is not None else None,
            "weight": WEIGHTS[code],
            **({"uses": [list(c.uses[0]), list(c.uses[1])], "shared": list(c.shared)} if c.score is not None else {}),
        }
        for code, c in pair.categories.items()
    }  # fmt: skip
    basis = {
        "reason": pair.reason,
        "confidence": round(min(a.confidence, b.confidence), 2),
        "since": [str(t.profile.since) if t.profile.since else None for t in (a, b)],
        "imported": a.profile.basis.imported or b.profile.basis.imported,
        **({"module": pair.module, "overall": pair.score, "uses": [sorted(a.sharing), sorted(b.sharing)]}
           if pair.module else {}),
    }  # fmt: skip
    return categories, basis


def _digest(*values: Any) -> str:
    raw = json.dumps(values, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _today(blend: Blend, now: datetime) -> date:
    from sonara.services.blend.refresh import _zone

    return now.astimezone(_zone(blend.timezone)).date()


def _latest_rows(
    db: Session, blend_id: uuid.UUID, *where: Any
) -> dict[tuple[uuid.UUID | None, uuid.UUID | None], BlendCompatibility]:
    """The newest point of every pair, and of the Blend under ``(None, None)``."""
    c = BlendCompatibility
    rows = db.scalars(
        select(c)
        .where(c.blend_id == blend_id, *where)
        .ext(distinct_on(c.member_a, c.member_b))
        .order_by(c.member_a, c.member_b, c.day.desc())
        .execution_options(populate_existing=True)
    )
    return {(r.member_a, r.member_b): r for r in rows}


def _store(
    db: Session, blend: Blend, day: date, pair: tuple[uuid.UUID | None, uuid.UUID | None], score: float | None,
    categories: dict[str, Any], basis: dict[str, Any], last: BlendCompatibility | None,
) -> bool:  # fmt: skip
    """Add today's point, or replace it, when it says something new. Earlier days stay as they are."""
    basis = {**basis, "digest": _digest(score, categories, basis, ALGORITHM)}
    if last is not None and (last.basis or {}).get("digest") == basis["digest"]:
        return False
    note = None
    if last is not None:
        if last.algorithm_version != ALGORITHM or (last.basis or {}).get("module") != basis.get("module"):
            note = NOTE_ALGORITHM
        elif basis.get("imported") and not (last.basis or {}).get("imported"):
            note = NOTE_IMPORTED
    if last is not None and last.day >= day:
        row, note = last, note or last.note
    else:
        if last is not None:  # what they had in common is kept for the newest point only
            last.categories = _plain(last.categories or {})
        row = BlendCompatibility(blend_id=blend.id, member_a=pair[0], member_b=pair[1], day=day)
        db.add(row)
    row.score, row.categories, row.basis = score, categories, basis
    row.algorithm_version, row.note = ALGORITHM, note
    return True


@jobs.handler("compatibility")
def run(ctx: jobs.JobContext) -> dict[str, Any]:
    """Compare everyone who allows it with everyone else who does, and store what changed."""
    from sonara.services.blend import taste
    from sonara.services.blend.taste import analysis

    db = ctx.db
    pairs = 0
    warnings: list[str] = []
    for _ in range(ROUNDS):
        ctx.checkpoint(step="compatibility")
        people = [m.user_id for m in _allowed(db, ctx.blend).values() if m.user_id is not None]
        waited = int(ctx.progress.get("waited") or 0)
        pending = taste.ensure(db, people)
        db.commit()  # (the profile jobs' rows are let go before this job's is written)
        if pending and waited < WAITS:
            ctx.checkpoint(waited=waited + 1)
            ctx.wait("profiles", retry_in=WAIT)
        tastes = for_blend(db, ctx.blend, purpose="compatibility", today=_today(ctx.blend, utcnow()))
        ready = {i: t for i, t in tastes.items() if not t.missing}
        compared: dict[tuple[uuid.UUID, uuid.UUID], Pair] = {}
        for x, y in combinations(sorted(ready), 2):
            compared[(x, y)] = compare(ready[x], ready[y])
        ctx.checkpoint(step="analysis")
        try:  # kept, so that nobody has to wait for it; without it the scores still count
            analysis.prepare(db, ctx.blend)
        except Exception:
            logger.exception("could not prepare the analysis of a Blend")
            db.rollback()
        ctx.checkpoint()
        answers = asked_modules(
            db, ctx.blend
        )  # (nothing is uncommitted or locked here: a module may take its time)
        compared = by_module(compared, ready, answers)
        warnings = [a.warning for a in answers if a.warning]
        blend = ctx.lock_blend()
        pairs = _record(db, blend, ready, compared)
        if not _queue.asked_again(ctx):
            break
    return {"pairs": pairs, **({"warnings": warnings} if warnings else {})}


def asked_modules(db: Session, blend: Blend) -> list[Any]:
    """The scores of the module the Blend's owner chose for this (none chosen: an empty list)."""
    from sonara.services.blend import extensions

    return extensions.run(db, blend, "compatibility", {})


def _record(
    db: Session, blend: Blend, tastes: Mapping[uuid.UUID, MemberTaste],
    compared: Mapping[tuple[uuid.UUID, uuid.UUID], Pair],
) -> int:  # fmt: skip
    """Store today's points and tell about the Blend's new score. The Blend's row is locked: whoever changed their mind
    while the tastes were compared is left out here (and compared again by the job their change asked for)."""
    day = _today(blend, utcnow())
    members = _allowed(db, blend)
    same = {i for i, t in tastes.items() if i in members and _unchanged(t, members[i])}
    last = _latest_rows(db, blend.id)
    before = last.get(_WHOLE)
    told = before.score if before is not None else None  # (today's point is about to be replaced)
    stored = 0
    for (x, y), pair in compared.items():
        if x in same and y in same:
            categories, basis = _stored(pair, tastes[x], tastes[y])
            stored += _store(db, blend, day, (x, y), pair.score, categories, basis, last.get((x, y)))
    db.flush()
    pairs = [s for row in _latest_rows(db, blend.id).values() if (s := _seen(row, members)) is not None]
    whole = _mean(pairs)
    if whole.score is None and told is None:
        return stored  # still nothing to say
    categories = {
        c: {k: v[k] for k in ("score", "basis", "reason", "weight")} for c, v in whole.categories.items()
    }
    by = sorted({pair.module for pair in compared.values() if pair.module})
    basis = {
        "reason": whole.reason,
        "pairs": sum(s.score is not None for s in pairs),
        "imported": any(s.imported for s in pairs),
        **({"module": ", ".join(by)} if by else {}),  # (so the day another way of scoring began has its note)
    }
    _store(db, blend, day, _WHOLE, whole.score, categories, basis, before)
    db.flush()
    score = round(whole.score) if whole.score is not None else None
    previous = round(told) if told is not None else None
    if score != previous:
        signals.send(db, blend, "compatibility_updated", score=score, previous=previous)
    return stored


# --- reading them for one person ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Score:
    """One pair's (or with both members None the Blend's) point. ``score``: 0 to 100, None when there isn't enough to
    say (``reason``: :data:`REASONS`). ``categories``: ``{code: {"score", "reason", "basis", "weight"}}``
    (``registry.COMPATIBILITY_CATEGORIES``). ``note``: what else changed on that day."""

    member_a: uuid.UUID | None
    member_b: uuid.UUID | None
    score: float | None
    day: date
    categories: dict[str, Any] = field(default_factory=dict)
    reason: str | None = None
    note: str | None = None
    imported: bool = False


@dataclass(frozen=True)
class Latest:
    """What one viewer may see: the Blend's score with the lowest and highest pair, and the pairs of people who allow
    it now. ``unlisted``: pairs that count in the score but aren't shown, because someone in them isn't named."""

    overall: Score | None
    lowest: float | None = None
    highest: float | None = None
    pairs: tuple[Score, ...] = ()
    unlisted: int = 0
    reason: str | None = None  # why there is no score
    compared: int = 0  # people with a score


def _allowed(db: Session, blend: Blend) -> dict[uuid.UUID, BlendMember]:
    """Who may be compared now."""
    return {
        m.id: m for m in allowing(db, blend, "compatibility") if config.Sharing.read(m.sharing).contributes
    }


def _unchanged(taste: MemberTaste, member: BlendMember) -> bool:
    """Whether what was read of someone is still what they share."""
    sharing = config.Sharing.read(member.sharing)
    since = member.history_from if sharing.on("history") else None
    return taste.sharing == {n for n in registry.SWITCHES if sharing.on(n)} and taste.profile.since == since


def _still(member: BlendMember, uses: Iterable[str], since: str | None) -> bool:
    """Whether someone still shares everything their side of a category rests on."""
    uses = tuple(uses)
    if not config.Sharing.read(member.sharing).on(*(u for u in uses if u in registry.SWITCHES)):
        return False
    first = member.history_from
    return (
        "history" not in uses or first is None or (since is not None and date.fromisoformat(since) >= first)
    )


def _seen(row: BlendCompatibility, members: Mapping[uuid.UUID, BlendMember]) -> Score | None:
    """A pair's stored point as it counts now (None: someone in it left or doesn't allow it anymore)."""
    a, b = members.get(row.member_a or _NOBODY), members.get(row.member_b or _NOBODY)
    if a is None or b is None:
        return None
    basis = row.basis or {}
    since = basis.get("since") or [None, None]
    categories: dict[str, Any] = {}
    for code, value in (row.categories or {}).items():
        uses = value.get("uses") or ((), ())
        kept = {k: value.get(k) for k in ("score", "reason", "basis", "weight")}
        if kept["score"] is not None:
            if _still(a, uses[0], since[0]) and _still(b, uses[1], since[1]):
                kept["shared"] = list(value.get("shared") or ())
            else:
                kept.update(score=None, reason="changed", basis=None)
        categories[code] = kept
    score, reason = _overall(
        {c: v["score"] for c, v in categories.items()}, float(basis.get("confidence") or 0)
    )
    if basis.get("module"):  # its own overall score, while everything it may rest on is still shared
        uses = basis.get("uses") or ((), ())
        same = _still(a, uses[0], since[0]) and _still(b, uses[1], since[1])
        score, reason = (basis.get("overall"), basis.get("reason")) if same else (None, "changed")
    elif score is None and any(v["reason"] == "changed" for v in categories.values()):
        reason = "changed"
    return Score(a.id, b.id, score, row.day, categories, reason, row.note, bool(basis.get("imported")))


def _usual(reasons: Iterable[str | None]) -> str | None:
    """The most frequent reason."""
    counts: dict[str, int] = defaultdict(int)
    for reason in reasons:
        if reason is not None:
            counts[reason] += 1
    return max(sorted(counts), key=lambda r: counts[r]) if counts else None


def _mean(pairs: Sequence[Score]) -> Score:
    """The Blend's score: the mean of its pairs that have one, and the same for each category."""
    scored = [p for p in pairs if p.score is not None]
    day = max((p.day for p in pairs), default=utcnow().date())
    if not scored:
        reason = _usual(p.reason for p in pairs) or ("waiting" if not pairs else "too_little")
        return Score(None, None, None, day, {}, reason)
    categories: dict[str, Any] = {}
    for code in registry.COMPATIBILITY_CATEGORIES:
        found = [p.categories[code] for p in scored if code in p.categories]
        values = [c["score"] for c in found if c["score"] is not None]
        bases = {c["basis"] for c in found if c["score"] is not None}
        categories[code] = {
            "score": round(fmean(values)) if values else None,
            "reason": None if values else _usual(c["reason"] for c in found) or "too_little",
            "basis": next((b for b in ("estimated", "measured", "chosen") if b in bases), None),
            "weight": WEIGHTS[code],
        }
    score = round(fmean(p.score for p in scored if p.score is not None), 1)
    note = next((p.note for p in scored if p.note and p.day == day), None)
    return Score(None, None, score, day, categories, None, note, any(p.imported for p in scored))


def _load(db: Session, blend: Blend, viewer: User, people: People | None) -> tuple[Latest, People]:
    """:func:`latest` with what each pair has in common still in it (``categories[…]["shared"]``)."""
    from sonara.services.blend.naming import people as load_people

    people = people if people is not None else load_people(db, blend, viewer)
    members = _allowed(db, blend)
    c = BlendCompatibility
    rows = _latest_rows(db, blend.id, or_(c.member_a.is_(None), c.member_a.in_(list(members))))
    pairs = [s for pair, row in rows.items() if pair != _WHOLE and (s := _seen(row, members)) is not None]
    whole = _mean(pairs)
    if len(members) < 2:
        whole = replace(whole, reason="few_people")
    scored = [p for p in pairs if p.score is not None]
    shown = [p for p in pairs if all(_shown(people, i) for i in (p.member_a, p.member_b))]
    yours = {i for i, p in people.present.items() if p.you}
    shown.sort(key=lambda p: (p.member_a not in yours and p.member_b not in yours, -(p.score or -1.0),
                              str(p.member_a), str(p.member_b)))  # fmt: skip
    scores = [p.score for p in scored if p.score is not None]
    alone = people.guarded  # the lowest and highest would be about the one person who isn't named
    return (
        Latest(
            overall=whole if whole.score is not None else None,
            lowest=min(scores) if scores and not alone else None,
            highest=max(scores) if scores and not alone else None,
            pairs=tuple(shown),
            unlisted=sum(p not in shown for p in scored),
            reason=whole.reason,
            compared=len({i for p in scored for i in (p.member_a, p.member_b)}),
        ),
        people,
    )


def _shown(people: People, member_id: uuid.UUID | None) -> bool:
    person = people.present.get(member_id or _NOBODY)
    return person is not None and (person.you or person.name is not None)


def latest(db: Session, blend: Blend, viewer: User, *, people: People | None = None) -> Latest:
    """The latest stored scores, without anyone whose ``compatibility`` switch is off now. What people have in common
    isn't in it: that's named per viewer, see :func:`out`. ``people``: from ``naming.people``, for guests and API keys."""
    found, _ = _load(db, blend, viewer, people)
    return replace(found, pairs=tuple(replace(p, categories=_plain(p.categories)) for p in found.pairs))


def _plain(categories: Mapping[str, Any]) -> dict[str, Any]:
    return {c: {k: v for k, v in value.items() if k != "shared"} for c, value in categories.items()}


def history(db: Session, blend: Blend, first: date, last: date) -> list[Score]:
    """The Blend's score over time, oldest first: a point for every day, week (over 45 days) or month (over 400 days) in
    which something changed, made from the stored pairs of the people who allow it now. ``note`` as stored."""
    members = _allowed(db, blend)
    c = BlendCompatibility
    if len(members) < 2:
        return []
    length = (last - first).days
    step = "day" if length <= 45 else "week" if length <= 400 else "month"
    bucket = func.date_trunc(step, c.day)
    rows = db.scalars(
        select(c)
        .where(c.blend_id == blend.id, c.member_a.in_(list(members)), c.member_b.in_(list(members)), c.day <= last)
        .ext(distinct_on(c.member_a, c.member_b, bucket))
        .order_by(c.member_a, c.member_b, bucket, c.day.desc())
    ).all()  # fmt: skip
    changed: dict[date, list[Score]] = defaultdict(list)
    for row in rows:
        start = row.day if step == "day" else row.day - timedelta(days=row.day.weekday() if step == "week"
                                                                  else row.day.day - 1)  # fmt: skip
        score = _seen(row, members)
        if score is not None:
            changed[start].append(score)
    state: dict[tuple[uuid.UUID | None, uuid.UUID | None], Score] = {}
    points: list[Score] = []
    for start in sorted(changed):
        for score in changed[start]:
            state[(score.member_a, score.member_b)] = score
        point = _mean(list(state.values()))
        if point.score is not None and point.day >= first:
            note = next((s.note for s in changed[start] if s.note), None)
            points.append(replace(point, note=note))
    return points


# --- the answer of GET /blends/{id}/compatibility -------------------------------------------------------------------


def _reason(code: str | None) -> dict[str, str] | None:
    return {"code": code, "message": REASONS[code]} if code is not None else None


def _rounded(score: float | None) -> int | None:
    return round(score) if score is not None else None


def out(db: Session, blend: Blend, viewer: User, *, people: People | None = None) -> dict[str, Any]:
    """The scores as one viewer may see them. Names of artists, genres and tracks come from the viewer's own view of the
    library: what their restrictions hide isn't named."""
    from sonara.services.blend.naming import people as load_people
    from sonara.services.blend.taste import _names

    people = people if people is not None else load_people(db, blend, viewer)
    found, people = _load(db, blend, viewer, people)
    names = _names.Names(db, viewer, blend, people)
    for pair in found.pairs:
        for code, value in pair.categories.items():
            names.want(_NAMED.get(code), value.get("shared") or ())
    names.load()

    def category(code: str, value: Mapping[str, Any]) -> dict[str, Any]:
        label = registry.COMPATIBILITY_CATEGORIES[code]
        return {
            "id": code, "label": label.label, "description": label.description, "score": value["score"],
            "basis": value["basis"], "weight": value["weight"], "reason": _reason(value["reason"]),
            "shared": names.out(_NAMED.get(code), value.get("shared") or ()),
        }  # fmt: skip

    def categories(values: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [category(c, values[c]) for c in registry.COMPATIBILITY_CATEGORIES if c in values]

    def person(member_id: uuid.UUID | None) -> dict[str, Any]:
        p = people.present[member_id or _NOBODY]
        return {
            "member_id": str(p.member_id),
            "name": "You" if p.you else p.name,
            "color": p.color,
            "you": p.you,
        }

    overall = found.overall
    you = next((p for p in people.present.values() if p.you), None)
    return {
        "score": _rounded(overall.score) if overall else None,
        "reason": _reason(found.reason),
        "lowest": _rounded(found.lowest),
        "highest": _rounded(found.highest),
        "day": overall.day.isoformat() if overall else None,
        "note": overall.note if overall else None,
        "categories": categories(overall.categories) if overall else [],
        "pairs": [
            {
                "people": [person(i) for i in sorted((p.member_a, p.member_b), key=lambda i: not _is_you(people, i))],
                "score": _rounded(p.score), "reason": _reason(p.reason), "day": p.day.isoformat(), "note": p.note,
                "categories": categories(p.categories),
            }
            for p in found.pairs
        ],
        "unlisted_pairs": found.unlisted,
        "participants": people.contributing,
        "compared": found.compared,
        "you_allow": bool(you and you.role != "viewer" and "compatibility" in you.sharing),
        "updating": jobs.active(db, job_key(blend.id)) is not None,
        "algorithm_version": ALGORITHM,
    }  # fmt: skip


def _is_you(people: People, member_id: uuid.UUID | None) -> bool:
    person = people.present.get(member_id or _NOBODY)
    return person is not None and person.you
