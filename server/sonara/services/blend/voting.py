"""Votes and what they decide (decisions §9.2; builder BV). What people say is stored by ``feedback``, what they leave out
by ``exclusions``; this module reads both and applies the Blend's rule (``config.Voting``).

**Who counts.** The people who may vote now (``access.members(need="vote")``): active participants with an active
account, and guests with valid access when the role matrix lets them. A vote of someone who is deactivated or became a
viewer stays stored and counts again when they are back; one of someone who left is deleted.

**Rules**

* ``none`` (or voting turned off): votes remove nothing.
* ``any``: one veto. ``threshold``: that many people who dislike or veto it (a number, at most everybody, or a share of
  the people who may vote, rounded up). The recording leaves the playlist at once.
* ``majority`` (more than half of the people who may vote), ``unanimous`` (all of them), ``host`` (the owner): a proposal
  needs approval. It is turned down as soon as it can't be approved anymore, or when the time is over.

**What a rule is about** (``applies_to``): suggestions only; also discoveries; or everything in the playlist. With an
approval rule on everything, a generated track stays while its vote is open (``open_days`` from the day it came in)
and is left out of the next playlist unless it was approved. Tracks somebody added or pinned don't need approval,
but a vote against them counts.

**Anonymous votes** count from the next tick on (``feedback``), so every function here leaves out the ones that wait.

**A voting extension** (decisions §12.3) is asked by a generation, never by a request: :func:`for_extension` is what it
gets, :func:`delegated` what it said. What it leaves out stays out of that playlist. It speaks for the people whose votes it
was given (those who allow extensions): under an approval rule, a track it keeps counts as approved by them, and everyone
else's votes go through the rule as before, so a track stays when both agree. Vetoes under ``any`` and ``threshold`` take a
track out of the current playlist at once, by Sonara's own rule, so in a generation they keep counting for everyone.
"""

from __future__ import annotations

import logging
import math
import uuid
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Literal

from sqlalchemy import ColumnElement, delete, func, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendExclusion,
    BlendFeedback,
    BlendLedgerEntry,
    BlendSuggestion,
)
from sonara.services.blend import access, config, ledger, recordings, service, signals, tick
from sonara.services.timemachine import keys as keys_of

__all__ = [
    "APPROVAL_RULES",
    "REMOVAL_RULES",
    "Blocked",
    "Delegated",
    "Standing",
    "VoteState",
    "Voters",
    "blocked",
    "blocked_now",
    "delegated",
    "for_extension",
    "hold",
    "needed",
    "settle",
    "standings",
    "state",
    "verdict",
    "voters",
    "waiting",
]

logger = logging.getLogger(__name__)

APPROVAL_RULES = ("majority", "unanimous", "host")  # a proposal needs votes for it
REMOVAL_RULES = ("any", "threshold")  # votes against take a track out
HELD = "votes_held"  # ledger: this Blend has votes or exclusions for the next tick to publish
_SETTLING = "sonara_blend_settling"  # in ``Session.info`` while :func:`settle` says that votes changed

Verdict = Literal["approved", "rejected", "vetoed"]


@dataclass(frozen=True)
class Blocked:
    """What may not be in the playlist now: vetoes that count, people's exclusions and the Blend's own. Never says
    whose. Genres include everything below an excluded one."""

    recordings: frozenset[str] = frozenset()  # recording keys
    works: frozenset[uuid.UUID] = frozenset()  # compositions
    artists: frozenset[uuid.UUID] = frozenset()
    genres: frozenset[uuid.UUID] = frozenset()
    languages: frozenset[str] = frozenset()
    version_types: frozenset[str] = frozenset()
    explicit: bool = False


@dataclass(frozen=True)
class VoteState:
    """How one recording stands. ``vetoed``: the Blend's veto rule is met."""

    state: Literal["none", "open", "approved", "rejected", "vetoed"] = "none"
    likes: int = 0
    loves: int = 0
    dislikes: int = 0
    skips: int = 0
    more: int = 0
    less: int = 0
    vetoes: int = 0
    approvals: int = 0
    rejections: int = 0
    eligible: int = 0


@dataclass(frozen=True)
class Voters:
    """Who may vote now. ``owner``: the host's membership, when they are there."""

    ids: frozenset[uuid.UUID] = frozenset()
    owner: uuid.UUID | None = None

    @property
    def count(self) -> int:
        return len(self.ids)


Votes = dict[uuid.UUID, dict[str, str]]  # {member id: {aspect: value}}


@dataclass(frozen=True)
class Delegated:
    """What a voting extension decided for one generation (:func:`delegated`). ``out``: recording keys it leaves out, with
    their variants; ``kept``: the (canonical) keys it keeps; ``counted``: the members it speaks for."""

    out: frozenset[str] = frozenset()
    kept: frozenset[str] = frozenset()
    counted: frozenset[uuid.UUID] = frozenset()


@dataclass(frozen=True)
class _Subject:
    """What a recording is in this Blend, which decides whether a rule is about it and since when."""

    suggested: bool = False  # ever
    pending: bool = False  # a suggestion is open, until ``closes_at``
    closes_at: datetime | None = None
    discovered_at: datetime | None = None
    playing_since: datetime | None = None  # generated, in the current playlist, neither added nor pinned
    by_hand: bool = False


@dataclass(frozen=True)
class Standing:
    """How a recording stands, with what led to it. ``votes`` names members: for the server only."""

    state: VoteState = VoteState()
    in_scope: bool = False  # whether the Blend's rule is about this recording
    closes_at: datetime | None = None
    votes: Mapping[uuid.UUID, Mapping[str, str]] = field(default_factory=dict)
    undecided: bool = (
        False  # its time is over and nobody decided (a generated track leaves with the next playlist)
    )


# --- reading votes ----------------------------------------------------------------------------------------------------


def voters(db: Session, blend: Blend) -> Voters:
    rows = access.members(db, blend.id, need="vote")
    return Voters(frozenset(m.id for m in rows), next((m.id for m in rows if m.role == "owner"), None))


def _votes(db: Session, blend: Blend, who: Voters, keys: Iterable[str] | None = None) -> dict[str, Votes]:
    """The votes that count, by canonical key (``keys`` None: of every recording). When someone voted on the outside
    recording and on its track, the later vote counts."""
    if not who.ids:
        return {}
    query = (
        select(BlendFeedback.member_id, BlendFeedback.recording_key, BlendFeedback.aspect, BlendFeedback.value)
        .where(BlendFeedback.blend_id == blend.id, BlendFeedback.held.is_(False),
               BlendFeedback.member_id.in_(who.ids))
        .order_by(BlendFeedback.updated_at, BlendFeedback.id)
    )  # fmt: skip
    if keys is not None:
        wanted = recordings.variants(db, keys)
        if not wanted:
            return {}
        query = query.where(in_values(BlendFeedback.recording_key, wanted))
    rows = db.execute(query).all()
    stands = recordings.canonical(db, {row[1] for row in rows})
    out: dict[str, Votes] = defaultdict(lambda: defaultdict(dict))
    for member_id, key, aspect, value in rows:
        out[stands[key]][member_id][aspect] = value
    return out


def _subjects(db: Session, blend: Blend, keys: Iterable[str] | None = None) -> dict[str, _Subject]:
    """What the recordings are here, by canonical key (``keys`` None: everything the rules could be about)."""
    wanted = recordings.variants(db, keys) if keys is not None else None

    def only(query: Any, column: Any) -> Any:
        return query if wanted is None else query.where(in_values(column, wanted))

    suggested = db.execute(
        only(
            select(BlendSuggestion.recording_key, BlendSuggestion.status, BlendSuggestion.closes_at).where(
                BlendSuggestion.blend_id == blend.id),
            BlendSuggestion.recording_key)
    ).all()  # fmt: skip
    discovered = db.execute(
        only(
            select(BlendDiscovery.recording_key, BlendDiscovery.first_shown_at).where(
                BlendDiscovery.blend_id == blend.id),
            BlendDiscovery.recording_key)
    ).all()  # fmt: skip
    by_hand = db.scalars(
        only(select(BlendCurated.recording_key).where(BlendCurated.blend_id == blend.id), BlendCurated.recording_key)
    ).all()  # fmt: skip
    playing: Sequence[Any] = []
    if blend.current_snapshot_id is not None:
        playing = db.execute(
            only(
                select(BlendEntry.recording_key, BlendEntry.first_added_at).where(
                    BlendEntry.snapshot_id == blend.current_snapshot_id, BlendEntry.removed_at.is_(None)),
                BlendEntry.recording_key)
        ).all()  # fmt: skip
    stands = recordings.canonical(
        db, {*(r[0] for r in suggested), *(r[0] for r in discovered), *by_hand, *(r[0] for r in playing)}
    )
    out: dict[str, _Subject] = defaultdict(_Subject)
    for key, status, closes_at in suggested:
        out[stands[key]] = replace(out[stands[key]], suggested=True)
        if status == "pending":
            out[stands[key]] = replace(out[stands[key]], pending=True, closes_at=closes_at)
    for key, at in discovered:
        out[stands[key]] = replace(out[stands[key]], discovered_at=at)
    for key in by_hand:
        out[stands[key]] = replace(out[stands[key]], by_hand=True)
    for key, at in playing:
        if not out[stands[key]].by_hand:
            out[stands[key]] = replace(out[stands[key]], playing_since=at)
    return out


def _in_scope(voting: config.Voting, it: _Subject) -> bool:
    if not voting.enabled or voting.rule == "none":
        return False
    if voting.applies_to == "everything" or it.suggested:
        return True
    return voting.applies_to == "discoveries" and it.discovered_at is not None


# --- the rules ---------------------------------------------------------------------------------------------------------


def needed(voting: config.Voting, count: int) -> int:
    """How many votes decide: for an approval (the host's own for ``host``), or against for a removal; 0: no rule."""
    if not voting.enabled or voting.rule == "none" or count == 0:
        return 0
    if voting.rule == "majority":
        return count // 2 + 1
    if voting.rule == "unanimous":
        return count
    if voting.rule == "threshold":
        limit = voting.threshold
        wanted = limit.value if limit.unit == "votes" else math.ceil(count * limit.value / 100)
        return max(1, min(wanted, count))
    return 1


def verdict(
    voting: config.Voting, votes: Mapping[uuid.UUID, Mapping[str, str]], who: Voters
) -> Verdict | None:
    """What these votes decide (None: nothing yet)."""
    wanted = needed(voting, who.count)
    if not wanted:
        return None
    cast = {m: v for m, v in votes.items() if m in who.ids}
    if voting.rule == "any":
        return "vetoed" if any("veto" in v for v in cast.values()) else None
    if voting.rule == "threshold":
        against = sum("veto" in v or v.get("reaction") == "dislike" for v in cast.values())
        return "vetoed" if against >= wanted else None
    # a veto given under an earlier rule is a vote against
    no = {m for m, v in cast.items() if "veto" in v or v.get("approval") == "reject"}
    yes = {m for m, v in cast.items() if v.get("approval") == "approve"} - no
    if voting.rule == "host":
        return "approved" if who.owner in yes else "rejected" if who.owner in no else None
    if len(yes) >= wanted:
        return "approved"
    return "rejected" if who.count - len(no) < wanted else None


def _counts(votes: Votes, eligible: int) -> VoteState:
    values = [value for cast in votes.values() for value in cast.values()]
    return VoteState(
        likes=values.count("like"), loves=values.count("love"), dislikes=values.count("dislike"),
        skips=values.count("skip"), more=values.count("more"), less=values.count("less"),
        vetoes=values.count("veto"), approvals=values.count("approve"), rejections=values.count("reject"),
        eligible=eligible,
    )  # fmt: skip


def _standing(voting: config.Voting, it: _Subject, votes: Votes, who: Voters, now: datetime) -> Standing:
    counted = _counts(votes, who.count)
    if not _in_scope(voting, it):
        return Standing(counted, votes=votes)
    decided = verdict(voting, votes, who)
    if decided is not None:
        return Standing(replace(counted, state=decided), True, it.closes_at, votes)
    if voting.rule not in APPROVAL_RULES:
        return Standing(counted, True, it.closes_at, votes)
    days = timedelta(days=voting.open_days)
    closes: datetime | None = None
    if it.pending:
        closes = it.closes_at
    elif it.by_hand:
        return Standing(counted, True, None, votes)
    elif it.playing_since is not None and voting.applies_to == "everything":
        closes = it.playing_since + days
    elif it.discovered_at is not None and voting.applies_to != "suggestions":
        closes = it.discovered_at + days
    else:
        return Standing(counted, True, None, votes)
    over = closes is not None and now >= closes
    return Standing(
        replace(counted, state="rejected" if over else "open"), True, closes, votes, undecided=over
    )


def standings(
    db: Session, blend: Blend, keys: Iterable[str], *, now: datetime | None = None, who: Voters | None = None
) -> dict[str, Standing]:
    """:func:`state` with what led to it (for this package)."""
    asked = list(dict.fromkeys(keys))
    if not asked:
        return {}
    who = who if who is not None else voters(db, blend)
    votes = _votes(db, blend, who, asked)
    subjects = _subjects(db, blend, asked)
    stands = recordings.canonical(db, asked)
    voting, at = config.load(blend).voting, now or utcnow()
    return {
        key: _standing(voting, subjects.get(stands[key], _Subject()), votes.get(stands[key], {}), who, at)
        for key in asked
    }


def state(db: Session, blend: Blend, keys: Iterable[str]) -> dict[str, VoteState]:
    """How these recordings stand, by key (a key nobody voted on has an empty state)."""
    return {key: it.state for key, it in standings(db, blend, keys).items()}


# --- what stays out ---------------------------------------------------------------------------------------------------


def _voted_out(
    db: Session,
    blend: Blend,
    now: datetime,
    *,
    only_vetoed: bool,
    keys: Collection[str] | None,
    delegated: Delegated | None = None,
) -> set[str]:
    """Keys (with their variants) that votes keep out (``keys``: of these). ``delegated``: what a voting extension said
    in a generation (:class:`Delegated`)."""
    voting = config.load(blend).voting
    if not voting.enabled or voting.rule == "none":
        return set()
    who = voters(db, blend)
    votes = _votes(db, blend, who, keys)
    subjects = _subjects(db, blend, keys)
    out = set()
    for key in votes.keys() | subjects.keys():
        it = subjects.get(key, _Subject())
        found = _standing(voting, it, _spoken_for(voting, key, votes.get(key, {}), delegated), who, now)
        if found.state.state == "vetoed" or (
            found.state.state == "rejected"
            and not only_vetoed
            # when nobody decided in time, only a generated track leaves: suggestions and discoveries aren't in yet
            and (not found.undecided or (it.playing_since is not None and not it.pending))
        ):
            out.add(key)
    if delegated is not None:
        out |= delegated.out
    return recordings.variants(db, out)


def _spoken_for(voting: config.Voting, key: str, votes: Votes, delegated: Delegated | None) -> Votes:
    """The votes on one recording with a voting extension's word in place of the people it speaks for: where it kept the
    track under an approval rule, they approve it."""
    if delegated is None or voting.rule not in APPROVAL_RULES or key not in delegated.kept:
        return votes
    others = {m: v for m, v in votes.items() if m not in delegated.counted}
    return {**others, **{m: {"approval": "approve"} for m in delegated.counted}}


def _excluded(db: Session, blend: Blend, *, personal: bool) -> list[BlendExclusion]:
    today = func.date(func.timezone(blend.timezone, func.now()))
    whose: ColumnElement[bool] = BlendExclusion.member_id.is_(None)
    if personal:
        ids = voters(db, blend).ids
        whose = or_(whose, BlendExclusion.member_id.in_(ids) & BlendExclusion.held.is_(False))
    return list(
        db.scalars(
            select(BlendExclusion).where(
                BlendExclusion.blend_id == blend.id, whose,
                or_(BlendExclusion.until.is_(None), BlendExclusion.until >= today))
        )
    )  # fmt: skip


def _collect(db: Session, voted_out: set[str], rows: list[BlendExclusion]) -> Blocked:
    by_kind: dict[str, list[BlendExclusion]] = defaultdict(list)
    for row in rows:
        by_kind[row.kind].append(row)

    def ids(kind: str) -> frozenset[uuid.UUID]:
        return frozenset(row.ref_id for row in by_kind[kind] if row.ref_id is not None)

    return Blocked(
        recordings=frozenset(voted_out | recordings.variants(db, [r.ref_key for r in by_kind["recording"]])),
        works=ids("work"), artists=ids("artist"),
        genres=recordings.with_subgenres(db, ids("genre")),
        languages=frozenset(r.ref_key for r in by_kind["language"]),
        version_types=frozenset(r.ref_key for r in by_kind["version_type"]),
        explicit=bool(by_kind["explicit"]),
    )  # fmt: skip


def blocked(
    db: Session, blend: Blend, *, keys: Collection[str] | None = None, delegated: Delegated | None = None
) -> Blocked:
    """What stays out, for generation, discoveries, suggestions and curation. ``keys``: weigh the votes on these
    recordings only (exclusions are complete either way). ``delegated``: what a voting extension said, for the generated
    part of a new playlist only (requests never ask one)."""
    out = _voted_out(db, blend, utcnow(), only_vetoed=False, keys=keys, delegated=delegated)
    return _collect(db, out, _excluded(db, blend, personal=True))


def blocked_now(db: Session, blend: Blend, *, keys: Collection[str] | None = None) -> Blocked:
    """What leaves the current playlist at once: vetoes and the Blend's own exclusions. The rest of :func:`blocked`
    (votes against a proposal, what single people leave out) waits for the next playlist, so one person can't thin
    out everybody's current one."""
    out = _voted_out(db, blend, utcnow(), only_vetoed=True, keys=keys)
    return _collect(db, out, _excluded(db, blend, personal=False))


def waiting(db: Session, blend: Blend, *, now: datetime | None = None) -> frozenset[str]:
    """Discoveries a generation may not pick yet, because this Blend's rule wants them approved first. Empty unless an
    approval rule applies to discoveries only: with ``everything`` they are voted on in the playlist."""
    voting = config.load(blend).voting
    if not voting.enabled or voting.rule not in APPROVAL_RULES or voting.applies_to != "discoveries":
        return frozenset()
    keys = db.scalars(select(BlendDiscovery.recording_key).where(BlendDiscovery.blend_id == blend.id)).all()
    found = standings(db, blend, keys, now=now)
    return frozenset(recordings.variants(db, [k for k, it in found.items() if it.state.state != "approved"]))


# --- a voting extension -------------------------------------------------------------------------------------------


def for_extension(db: Session, blend: Blend) -> dict[str, Any]:
    """What a ``voting`` extension is asked with (``extensions.run``): the votes that count now, ``{key: {member id:
    [values]}}`` with the recordings voted on last first (an extension hears about the first 500), and everyone who may
    vote. ``extensions`` passes on only those who allow extensions, as counts."""
    who = voters(db, blend)
    if not who.ids:
        return {"votes": {}, "voters": []}
    rows = db.execute(
        select(BlendFeedback.member_id, BlendFeedback.recording_key, BlendFeedback.aspect, BlendFeedback.value,
               BlendFeedback.updated_at)
        .where(BlendFeedback.blend_id == blend.id, BlendFeedback.held.is_(False),
               BlendFeedback.member_id.in_(who.ids))
        .order_by(BlendFeedback.updated_at, BlendFeedback.id)
    ).all()  # fmt: skip
    stands = recordings.canonical(db, {row[1] for row in rows})
    said: dict[str, Votes] = defaultdict(lambda: defaultdict(dict))
    last: dict[str, datetime] = {}
    for member_id, key, aspect, value, at in rows:
        said[stands[key]][member_id][aspect] = value  # (the later vote on the outside recording or its track)
        last[stands[key]] = max(at, last.get(stands[key], at))
    order = sorted(said, key=lambda k: (-last[k].timestamp(), k))
    return {
        "votes": {k: {m: sorted(v.values()) for m, v in said[k].items()} for k in order},
        "voters": sorted(who.ids, key=str),
    }


def delegated(db: Session, data: Mapping[str, Any]) -> Delegated:
    """A voting extension's answer (``Answer.data``: ``{keep: {key: bool}, counted}``) as :class:`Delegated`. A key it
    didn't mention is left to the Blend's own rule."""
    keep: Mapping[str, bool] = data.get("keep") or {}
    stands = recordings.canonical(db, keep)
    return Delegated(
        out=frozenset(recordings.variants(db, [k for k, v in keep.items() if v is False])),
        kept=frozenset(stands[k] for k, v in keep.items() if v is True),
        counted=frozenset(data.get("counted") or ()),
    )


# --- what follows from a vote -----------------------------------------------------------------------------------------


def settle(
    db: Session,
    blend: Blend,
    keys: Iterable[str],
    *,
    anonymous: bool = False,
    actor_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> None:
    """Say that votes on ``keys`` count from now on (the Blend's row is locked) and draw the consequences: take out what is
    vetoed, decide suggestions, notice what everyone likes. ``anonymous``: from the tick, for votes that were held; nothing
    then names or hints at an account."""
    now = now or utcnow()
    changed = sorted(set(recordings.canonical(db, keys).values()))
    if not changed or blend.status not in service.OPEN:
        return
    db.info[_SETTLING] = True
    try:
        for key in changed:
            signals.send(db, blend, "feedback_changed", recording_key=key, anonymous=anonymous,
                         actor_id=None if anonymous else actor_id)  # fmt: skip
    finally:
        db.info.pop(_SETTLING, None)
    _follow(db, blend, changed, now)


def _follow(db: Session, blend: Blend, changed: Collection[str], now: datetime) -> None:
    from sonara.services.blend import curation, suggestions

    service.mark_dirty(db, [blend.id], "feedback", now=now)
    who = voters(db, blend)
    found = standings(db, blend, changed, now=now, who=who)
    suggestions.decide_by_vote(db, blend, keys=changed, now=now)
    curation.apply(db, blend)
    _everyone_likes(db, blend, found, who, now)


@signals.on("feedback_changed", order=600)
def _settle_others(db: Session, blend: Blend, data: signals.FeedbackChanged) -> None:
    """Votes written without :func:`feedback.give` (the page for guests writes its own rows) have the same consequences:
    at once, or with the next tick when they are anonymous."""
    if db.info.get(_SETTLING) or blend.status not in service.OPEN:
        return
    changed = sorted(set(recordings.canonical(db, [data.recording_key]).values()))
    if not data.anonymous:
        db.refresh(blend, with_for_update=True)  # whoever wrote the row may not have locked the Blend
        _follow(db, blend, changed, utcnow())
        return
    for key in changed:
        hold(db, blend, key)
    db.execute(  # a row of this very transaction, which nobody has seen yet: it counts from the tick on
        update(BlendFeedback)
        .where(BlendFeedback.blend_id == blend.id, BlendFeedback.anonymous.is_(True),
               BlendFeedback.held.is_(False), BlendFeedback.created_at == func.now(),
               in_values(BlendFeedback.recording_key, recordings.variants(db, changed)))
        .values(held=True, updated_at=BlendFeedback.updated_at)
    )  # fmt: skip


def _everyone_likes(
    db: Session, blend: Blend, found: Mapping[str, Standing], who: Voters, now: datetime
) -> None:
    """``shared_favorite`` once per recording, ``discovery_liked`` each time more people like a discovery."""
    liked = {key: n for key, it in found.items() if (n := it.state.likes + it.state.loves)}
    if not liked:
        return
    rows = db.scalars(
        select(BlendDiscovery).where(BlendDiscovery.blend_id == blend.id,
                                     in_values(BlendDiscovery.recording_key, recordings.variants(db, liked)))
    ).all()  # fmt: skip
    stands = recordings.canonical(db, {d.recording_key for d in rows})
    discoveries = {stands[d.recording_key]: d for d in rows}
    for key, likes in sorted(liked.items()):
        track_id = keys_of.track_id(key)
        everyone = who.count >= 2 and likes == who.count
        discovery = discoveries.get(key)
        if discovery is not None:
            if everyone and discovery.everyone_liked_at is None:
                discovery.everyone_liked_at = now
            if _more_than_before(db, blend, discovery.id, likes):
                signals.send(db, blend, "discovery_liked", discovery_id=discovery.id,
                             recording_key=discovery.recording_key, track_id=track_id, likes=likes,
                             participants=who.count, state=discovery.status)  # fmt: skip
        if everyone and _first_time(db, blend, key):
            signals.send(
                db, blend, "shared_favorite", recording_key=key, track_id=track_id, participants=who.count
            )


def _first_time(db: Session, blend: Blend, key: str) -> bool:
    """Claim a shared favorite. One row per recording, also when it got another key by coming into the library (milestones
    and "like together" count these rows)."""
    other_keys = recordings.variants(db, [key]) - {key}
    if any(ledger.seen(db, blend.id, "shared_favorite", other) for other in other_keys):
        return False
    return ledger.once(db, blend.id, "shared_favorite", key)


def _more_than_before(db: Session, blend: Blend, discovery_id: uuid.UUID, likes: int) -> bool:
    """Whether more people like it than were ever announced."""
    told = db.scalar(
        select(BlendLedgerEntry)
        .where(BlendLedgerEntry.blend_id == blend.id, BlendLedgerEntry.kind == "discovery_liked",
               BlendLedgerEntry.subject_key == str(discovery_id))
        .with_for_update()
    )  # fmt: skip
    if told is None:
        return ledger.once(db, blend.id, "discovery_liked", discovery_id, data={"likes": likes})
    if int((told.data or {}).get("likes") or 0) >= likes:
        return False
    told.data = {"likes": likes}
    return True


def hold(db: Session, blend: Blend, key: str = "") -> None:
    """Something in this Blend waits for the next tick. The note never says whose, and the Blend's own row stays as it is:
    its ``updated_at`` is shown. ``key``: a recording to look at again then, for a vote that isn't stored as held."""
    ledger.once(db, blend.id, HELD, key)


@signals.on("updated", order=50)
def _rules_changed(db: Session, blend: Blend, data: signals.Updated) -> None:
    """A new voting rule, or other people who may vote, can change what stands at once."""
    if {"voting", "permissions"} & set(data.fields) and blend.status in service.OPEN:
        from sonara.services.blend import curation, suggestions

        suggestions.decide_by_vote(db, blend)
        curation.apply(db, blend)


# --- the tick ---------------------------------------------------------------------------------------------------------


def _each(db: Session, blends: Iterable[Blend], step: str, work: Any) -> int:
    """Run ``work(blend)`` for each in a savepoint: one that fails is logged and waits for the next tick."""
    done = 0
    for blend in blends:
        try:
            with db.begin_nested():
                work(blend)
            done += 1
        except Exception:
            if signals.strict:
                raise
            logger.exception(
                "a Blend's votes couldn't be handled", extra={"blend_id": str(blend.id), "step": step}
            )
    return done


@tick.step("votes.publish", order=43)
def _publish(db: Session, now: datetime) -> int:
    """From now on the votes and exclusions people gave without their name count, with everything that follows."""
    from sonara.services.blend import exclusions, feedback

    since = (
        select(func.min(BlendLedgerEntry.created_at))
        .where(BlendLedgerEntry.blend_id == Blend.id, BlendLedgerEntry.kind == HELD)
        .scalar_subquery()
    )
    blends = db.scalars(
        select(Blend)
        .where(since.is_not(None))
        .order_by(since)
        .limit(tick.PER_STEP)
        .with_for_update(skip_locked=True, of=Blend)
    ).all()

    def publish(blend: Blend) -> None:
        noted = db.scalars(
            delete(BlendLedgerEntry)
            .where(BlendLedgerEntry.blend_id == blend.id, BlendLedgerEntry.kind == HELD)
            .returning(BlendLedgerEntry.subject_key)
        ).all()
        keys = {*feedback.publish(db, blend), *(key for key in noted if key)}
        if exclusions.publish(db, blend) and not keys:
            service.mark_dirty(db, [blend.id], "feedback", now=now)
        settle(db, blend, keys, anonymous=True, now=now)

    return _each(db, blends, "votes.publish", publish)


@tick.step("votes.close", order=46)
def _close(db: Session, now: datetime) -> int:
    """Decide suggestions whose votes are enough by now (someone left, paused or came back) or whose time is over. What
    nobody voted on is closed by ``suggestions.expire``."""
    from sonara.services.blend import suggestions

    open_vote = (
        select(BlendSuggestion.id)
        .where(BlendSuggestion.blend_id == Blend.id, BlendSuggestion.status == "pending")
        .exists()
    )
    blends = db.scalars(
        select(Blend)
        .where(open_vote, Blend.status.in_(service.OPEN), Blend.voting["rule"].astext != "none")
        .order_by(func.random())  # with more than one tick handles, everybody gets their turn
        .limit(tick.PER_STEP)
        .with_for_update(skip_locked=True, of=Blend)
    ).all()
    decided = 0

    def close(blend: Blend) -> None:
        nonlocal decided
        decided += suggestions.decide_by_vote(db, blend, now=now)

    _each(db, blends, "votes.close", close)
    return decided
