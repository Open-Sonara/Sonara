"""Working out a Blend's next playlist (decisions §7.1). :func:`make` reads tastes, votes, what people added and the
library, and returns a :class:`Plan`; it writes nothing. The ``generate`` job stores the plan as a snapshot, the
``preview`` job shows what other rules would change.

Same inputs and seed, same plan: candidates come in the order of their recording keys, ties are broken by key, and all
variety comes from the seed. Every person's taste comes from ``taste.for_blend`` (their switches applied); what they may
play comes from their own library restrictions, read for one person at a time.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import combinations
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Blend,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendGuest,
    BlendMember,
    BlendSnapshot,
    BlendSuggestion,
    Track,
    User,
)
from sonara.services import restrictions
from sonara.services.blend import (
    access,
    config,
    curation,
    generate_extensions,
    generate_fairness,
    generate_order,
    generate_pools,
    registry,
    taste,
    voting,
)
from sonara.services.blend.generate_facts import Catalog, Facts
from sonara.services.blend.generate_filters import UNKNOWN_SOUND, Filters, played_then
from sonara.services.blend.generate_modes import FAMILIAR, UNFAMILIAR, Strategy, strategy
from sonara.services.blend.generate_pick import Limits, Pick, Picker, Room
from sonara.services.blend.generate_pools import Candidate, Origin, Sources
from sonara.services.blend.generate_scoring import Fit, voices
from sonara.services.blend.taste import analysis, marks
from sonara.services.timemachine.strategies import MAX_SEED, seed_for

logger = logging.getLogger(__name__)

__all__ = ["Cannot", "Plan", "Row", "library_signature", "make", "needs_approval", "who_shares"]

APPROVAL_RULES = ("majority", "unanimous", "host")
STALE_DAYS = 28  # a track that has been in the playlist this long counts STALE_COST less than a fresh one
STALE_COST = 0.3
VARIETY = 0.1  # how far the seed moves a track up or down
STAYED = 0.4  # how strongly a track no source offers anymore still counts
LITTLE_IN_COMMON = 0.08
FOUND = ("bridges", "discoveries", "exploration")  # pools whose tracks may be like nothing anybody plays
FOUND_WORTH = 0.3
LEAST = 0.001  # what a track an extension puts last is still worth
# Reasons a track keeps while it stays although its source doesn't offer it this time; the others are found out again.
KEEPS = ("similar_artist", "related_recording", "bridge", "discovery", "exploration", "member_habits")


class Step(Protocol):
    def __call__(self, *, step: str, percent: int) -> object: ...


def _no_step(*, step: str, percent: int) -> None:
    del step, percent


class Cannot(Exception):
    """There is nothing to make a playlist from: ``code`` of ``registry.FAILURE_HINTS`` and what people are told."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class Row:
    """One entry of the new playlist. ``since``: since when it's in the playlist; ``is_new``: it isn't yet."""

    key: str
    section: str
    reason: str
    sources: dict[str, Any]
    since: datetime
    is_new: bool
    pinned: bool = False
    track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_ms: int | None = None


@dataclass
class Plan:
    """``participants``: for each contributing member the part of the playlist they should get (``weight``) and got
    (``share``). ``marks``: their taste as it was (``taste.marks``). ``hand``: what people had added and pinned when the
    plan was made. ``facts``: what is known about its recordings."""

    rows: list[Row] = field(default_factory=list)
    participants: list[dict[str, Any]] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)
    counts: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    config: dict[str, Any] = field(default_factory=dict)
    seed: int = 0
    marks: dict[uuid.UUID, str] = field(default_factory=dict)
    hand: list[curation.CuratedRow] = field(default_factory=list)
    facts: dict[str, Facts] = field(default_factory=dict)


def needs_approval(settings: config.BlendConfig, what: str) -> bool:
    """Whether the voting rule asks for an approval of ``discoveries`` before they come in, or of ``everything`` while
    it's in the playlist (discoveries then come in like the rest and are voted on there)."""
    rules = settings.voting
    return rules.enabled and rules.rule in APPROVAL_RULES and rules.applies_to == what


def who_shares(db: Session, blend: Blend) -> str:
    """A fingerprint of who takes part with which switches, as the database has them now (a job's session goes on holding
    the rows it has read). Work that began under another one is made again: nothing is stored or shown that someone had
    meanwhile taken back."""
    rows = db.execute(
        select(BlendMember.id, BlendMember.role, BlendMember.sharing, BlendMember.history_from,
               BlendMember.consented_at, BlendMember.anonymous, User.is_active, BlendGuest.revoked_at)
        .outerjoin(User, User.id == BlendMember.user_id)
        .outerjoin(BlendGuest, BlendGuest.member_id == BlendMember.id)
        .where(BlendMember.blend_id == blend.id, BlendMember.status == "active")
        .order_by(BlendMember.id)
    )  # fmt: skip
    people = [[v if isinstance(v, dict | bool) else str(v) for v in row] for row in rows]
    return hashlib.sha256(json.dumps(people, sort_keys=True).encode()).hexdigest()


def library_signature(db: Session) -> dict[str, Any]:
    """What the library holds: how many tracks, and when the latest was added."""
    count, newest = db.execute(
        select(func.count(Track.id), func.max(Track.added_at)).where(Track.available.is_(True))
    ).one()
    return {"tracks": int(count), "newest": newest.isoformat() if newest is not None else None}


def make(
    db: Session,
    blend: Blend,
    settings: config.BlendConfig,
    entries: Sequence[BlendEntry],
    *,
    seed: int,
    now: datetime,
    step: Step = _no_step,
) -> Plan:
    """The next playlist under these settings; ``entries`` are the ones in it now. Raises :class:`Cannot`.
    ``step(step=…, percent=…)`` is called between units of work (a job's ``checkpoint``)."""
    return _Maker(db, blend, settings, entries, seed=seed, now=now, step=step).make()


class _Maker:
    def __init__(
        self, db: Session, blend: Blend, settings: config.BlendConfig, entries: Sequence[BlendEntry], *,
        seed: int, now: datetime, step: Step,
    ) -> None:  # fmt: skip
        self.db, self.blend, self.settings, self.entries = db, blend, settings, list(entries)
        self.seed, self.now, self.step = seed, now, step
        self.rules = settings.rules
        self.limits = config.settings(db)
        listens = any(
            v is not None for v in self.rules.sound.model_dump().values()
        )  # (a rule holds on any server)
        self.catalog = Catalog(db, sound=self.limits.advanced_analysis or listens)
        self.warnings: list[str] = []
        self.modules = generate_extensions.Said()  # what the Blend's extensions answered

    def warn(self, *codes: str) -> None:
        self.warnings += [c for c in dict.fromkeys(codes) if c not in self.warnings]

    def make(self) -> Plan:
        db, blend = self.db, self.blend
        self.tastes = taste.for_blend(db, blend, purpose="generation", today=self.now.date())
        self.voices = voices(self.tastes.values(), self.catalog)
        self.hand = curation.rows(db, blend)
        self.blocked = voting.blocked(db, blend)
        if not self.tastes and not self.hand:
            raise Cannot("no_participants", "Nobody here shares what they like, so there's nothing to go by.")
        for t in self.tastes.values():
            self.warn(*t.warnings)
        self._warn_about_people()
        self.catalog.load([*(r.key for r in self.hand), *(e.recording_key for e in self.entries)])
        self.since = {self.catalog.canonical(e.recording_key): e.first_added_at for e in self.entries}
        self.strategy = self._strategy()
        self.filters = Filters(self.rules, self.blocked, self.now, away=self._away(), then=self._then())
        self.step(step="sources", percent=20)

        equal = self.strategy.equal
        weights = generate_fairness.weigh(db, blend, self.settings.weighting, self.voices, equal=equal)
        guaranteed = equal or self.settings.weighting not in generate_fairness.UNGUARDED
        self.target = generate_fairness.shares(weights, guaranteed=guaranteed)
        candidates = self._candidates()
        self.step(step="choosing", percent=60)
        picker = self._pick(candidates)
        return self._plan(picker)

    def _warn_about_people(self) -> None:
        paused = self.db.scalar(
            select(BlendMember.id)
            .join(User, User.id == BlendMember.user_id)
            .where(BlendMember.blend_id == self.blend.id, BlendMember.status == "active",
                   BlendMember.role != "viewer", User.is_active.is_(False))
            .limit(1)
        )  # fmt: skip
        if paused is not None:
            self.warn("participants_paused")
        if self.rules.external_discoveries and not self.limits.external_discovery:
            self.warn("external_off")

    def _strategy(self) -> Strategy:
        found = strategy(self.settings.mode, self.rules, turns=self.settings.weighting == "round_robin")
        if (
            not self.voices
        ):  # nothing is known about anyone: a varied pick from the library, where that's allowed
            pools = {"discoveries": 1.0, "exploration": 1.0} if self.rules.allow_unfamiliar else {}
            return replace(found, pools=pools, familiarity=0.0)
        if found.familiarity >= 1:
            return replace(found, pools={p: w for p, w in found.pools.items() if p in FAMILIAR})
        if found.familiarity <= 0:
            return replace(found, pools={p: w for p, w in found.pools.items() if p in UNFAMILIAR})
        return found

    def _then(self) -> frozenset[str] | None:
        if not self.strategy.nostalgic:
            return None
        played = played_then(self.voices, self.rules.nostalgia)
        return frozenset(self.catalog.canonical(k) for k in played)

    def _away(self) -> frozenset[str]:
        """What left the playlist within ``no_repeat_days``, and what was taken out of it by hand."""
        out: set[str] = set()
        if self.blend.current_snapshot_id is not None:
            removed = select(BlendEntry.recording_key).where(
                BlendEntry.snapshot_id == self.blend.current_snapshot_id, BlendEntry.removed_at.is_not(None)
            )
            out.update(self.db.scalars(removed))
        if self.rules.no_repeat_days:
            first = self.now - timedelta(days=self.rules.no_repeat_days)
            left = (
                select(BlendEntry.recording_key)
                .join(BlendSnapshot, BlendSnapshot.id == BlendEntry.snapshot_id)
                .where(BlendSnapshot.blend_id == self.blend.id, BlendSnapshot.current_from.is_not(None),
                       BlendSnapshot.current_to > first)
                .distinct()
            )  # fmt: skip
            out.update(self.db.scalars(left))
        self.catalog.load(out)
        return frozenset(self.catalog.canonical(k) for k in out) - frozenset(self.since)

    # --- candidates ---------------------------------------------------------------------------------------------------

    def _candidates(self) -> list[Candidate]:
        self.sources = Sources(
            self.db, self.blend, self.catalog, self.voices, self.tastes, self._room().wanted, self.seed,
            nostalgic=self.strategy.nostalgic, waiting=self._waiting(),
        )  # fmt: skip
        found = {c.key: c for c in generate_pools.gather(self.sources, self.strategy.pools)}
        self._keep_current(found)
        self.filters.seen = self._seen(found)
        self.turned_down = self._turned_down()
        allowed = [
            c
            for key, c in sorted(found.items())
            if key not in self.turned_down and self.filters.check(c.facts, current=c.current) is None
        ]
        states = voting.state(self.db, self.blend, [c.key for c in allowed])
        steer = self._steering()
        needs_vote = needs_approval(self.settings, "everything")
        scored = []
        for c in allowed:
            state = states.get(c.key) or voting.VoteState()
            if state.state == "vetoed" or (needs_vote and c.current and self._unapproved(c, state)):
                continue  # (what was voted down is in ``blocked``; a proposal nobody decided about isn't)
            c.fits = self._fits(c)
            c.parts = generate_fairness.credit(c.fits)
            c.value = self._worth(c)
            if c.value > 0:
                scored.append((c, state))
        self._ask_extensions([c for c, _ in scored])
        out = []
        for c, state in scored:
            if not self.modules.allows(c.key):
                continue
            c.value = max(LEAST, self.modules.scores.get(c.key, c.value))
            c.value *= _voted(state) * steer(c.facts) * self._fresh(c) * self._chance(c.key)
            if self.filters.needs_sound and not c.facts.analyzed:
                c.value *= UNKNOWN_SOUND
            out.append(c)
        logger.debug(
            "blend candidates",
            extra={"blend_id": str(self.blend.id), "found": len(found), "left": len(out),
                   "dropped": dict(self.filters.dropped)},
        )  # fmt: skip
        return out

    def _ask_extensions(self, candidates: list[Candidate]) -> None:
        """What the Blend's extensions leave out and how they rate the rest. They may take seconds, so everything is
        committed first and nothing is locked."""
        if not self.rules.extensions or not candidates:
            return
        self.step(step="extensions", percent=45)
        self.modules = generate_extensions.ask(
            self.db, self.blend, self.rules, candidates, length=self._room().wanted,
            sharing={t.member_id for t in self.tastes.values() if t.allows("modules")},
        )  # fmt: skip
        self.warn(*self.modules.warnings)

    def _worth(self, candidate: Candidate) -> float:
        """What the mode makes of everyone's opinion. Music that was found for this Blend, connects its tastes or is
        simply something different is worth a little even when nothing tells who would like it."""
        if not self.voices:
            return 0.5
        value = self.strategy.combine(candidate.fits, self.target)
        if any(f.disliked for f in candidate.fits.values()):
            return value
        found = [o.strength for p, o in candidate.origins.items() if p in FOUND]
        return max(value, FOUND_WORTH * max(found, default=0.0))

    def _turned_down(self) -> set[str]:
        """Discoveries that were turned down here, as long as nobody in the Blend got to like them on their own."""
        keys = self.db.scalars(
            select(BlendDiscovery.recording_key).where(
                BlendDiscovery.blend_id == self.blend.id, BlendDiscovery.status == "rejected"
            )
        ).all()
        self.catalog.load(keys)
        found = {self.catalog.canonical(k) for k in keys}
        return {k for k in found if not self.sources.liked_by(k)}

    def _chance(self, key: str) -> float:
        return 1 - VARIETY + 2 * VARIETY * seed_for(self.seed, key) / MAX_SEED

    def _waiting(self) -> frozenset[str]:
        """Discoveries that may not come in yet, because people have to approve them first."""
        if not needs_approval(self.settings, "discoveries"):
            return frozenset()
        keys = self.db.scalars(
            select(BlendDiscovery.recording_key).where(BlendDiscovery.blend_id == self.blend.id)
        ).all()
        return frozenset(
            k for k, s in voting.state(self.db, self.blend, keys).items() if s.state != "approved"
        )

    def _keep_current(self, found: dict[str, Candidate]) -> None:
        """The tracks that are in the playlist now and may stay. One that no source offers this time keeps its reason as
        long as that still holds: nobody's taste goes on counting after they left or stopped sharing it."""
        here = {v.id for v in self.voices}
        for entry in self.entries:
            key = self.catalog.canonical(entry.recording_key)
            facts = self.catalog.get(key)
            if entry.section != "generated" or facts is None:
                continue
            if key in found:
                found[key].current = True
                continue
            told = entry.sources or {}
            pool = str(told.get("pool") or "")
            named = list(told.get("members") or [])
            members = tuple(i for i in here if str(i) in named)
            liked = self.sources.liked_by(key)
            if entry.reason in KEEPS and pool in self.strategy.pools and self.sources.nobody_knows(key):
                if named and not members:
                    continue
                origin = Origin(pool, entry.reason, tuple(sorted(members, key=str)), told.get("seed") or None,
                                strength=STAYED)  # fmt: skip
            elif liked and "own_favorites" in self.strategy.pools:
                origin = Origin("own_favorites", "member_favorite", liked, strength=STAYED)
            else:
                continue
            found[key] = Candidate(facts, {origin.pool: origin}, current=True)

    def _fits(self, candidate: Candidate) -> dict[uuid.UUID, Fit]:
        """Everyone's opinion. Whoever a source offers the track for likes it at least as much as the source says: a
        forgotten favorite has no plays lately, and still is one."""
        fits = {v.id: v.fit(candidate.facts) for v in self.voices}
        for origin in candidate.origins.values():
            for member_id in origin.members:
                fit = fits.get(member_id)
                if fit is not None and not fit.disliked and fit.score < 0.6 * origin.strength:
                    fits[member_id] = Fit(0.6 * origin.strength, fit.known, False)
        return fits

    def _seen(self, wanted: Iterable[str]) -> dict[uuid.UUID, set[str]]:
        """What each participant with a restricted library may have. A guest hears what the owner hears. Where one person
        with the whole library is enough, nobody has to be asked."""
        mode = self.rules.availability
        if mode == "any":
            return {}
        ids = [m.user_id for m in access.members(self.db, self.blend.id) if m.role != "viewer" and m.user_id]
        people = list(self.db.scalars(select(User).where(User.id.in_(ids)).order_by(User.id)))
        # (their restrictions, not the rows: those may be gone or read again after the next checkpoint)
        self.restricted = {u.id: rules for u in people if (rules := restrictions.of(u)).active}
        if mode != "everyone" and len(self.restricted) < len(people):
            return {}
        keys = list(wanted)
        return {i: self.catalog.seen_by(rules, keys) for i, rules in self.restricted.items()}

    def _unapproved(self, candidate: Candidate, state: voting.VoteState) -> bool:
        """Where people vote on everything, a generated track stays while the vote is open and leaves with the next
        playlist unless it was approved."""
        if state.state in ("approved", "open"):
            return False
        since = self.since.get(candidate.key)
        return since is None or since + timedelta(days=self.settings.voting.open_days) <= self.now

    def _fresh(self, candidate: Candidate) -> float:
        since = self.since.get(candidate.key) if candidate.current else None
        if since is None:
            return 1.0
        days = max(0.0, (self.now - since) / timedelta(days=1))
        return 1 - STALE_COST * min(1.0, days / STALE_DAYS)

    def _steering(self) -> Callable[[Facts], float]:
        """ "More like this" and "less like this" move the artists and genres of the tracks they were said about. Only
        ``voting`` knows which votes count by now, so it's asked about everything the Blend has shown."""
        states = voting.state(self.db, self.blend, self._shown())
        wishes = {k: (s.more - s.less) / max(1, s.eligible) for k, s in states.items() if s.more != s.less}
        if not wishes:
            return lambda facts: 1.0
        self.catalog.load(sorted(wishes))
        artists: defaultdict[str, float] = defaultdict(float)
        genres: defaultdict[str, list[float]] = defaultdict(list)
        # (one recording may have been shown under two keys, with the same votes)
        for key, wish in sorted({self.catalog.canonical(k): w for k, w in wishes.items()}.items()):
            facts = self.catalog.get(key)
            if facts is None:
                continue
            for artist_id in facts.by:
                artists[artist_id] += wish
            for genre_id in facts.genres:
                genres[genre_id].append(wish)

        def factor(facts: Facts) -> float:
            by = max((artists[a] for a in facts.by if a in artists), key=abs, default=0.0)
            like = [sum(genres[g]) / len(genres[g]) for g in facts.genres if g in genres]
            near = sum(like) / len(facts.genres) if like else 0.0
            return max(0.3, 1 + 0.4 * _between(by) + 0.25 * _between(near))

        return factor

    def _shown(self) -> list[str]:
        """Every recording of the Blend's playlists, discoveries, suggestions and additions."""
        listed = (
            select(BlendEntry.recording_key)
            .join(BlendSnapshot, BlendSnapshot.id == BlendEntry.snapshot_id)
            .where(BlendSnapshot.blend_id == self.blend.id)
        )
        others = [
            select(table.recording_key).where(table.blend_id == self.blend.id)
            for table in (BlendDiscovery, BlendSuggestion, BlendCurated)
        ]
        return sorted(self.db.scalars(listed.union(*others)))

    # --- picking ------------------------------------------------------------------------------------------------------

    def _room(self) -> Room:
        length = self.rules.length
        return Room(length.unit, length.value, most=self.limits.max_tracks)

    def _pick(self, candidates: list[Candidate]) -> Picker:
        room, limits = self._room(), Limits(self.rules)
        self.by_hand: list[Row] = []
        self.pins: dict[str, curation.CuratedRow] = {}
        pinned: list[Candidate] = []
        offered = {c.key: c for c in candidates}
        for row in self.hand:
            facts = self.catalog.get(row.key)
            key = self.catalog.canonical(row.key)
            if (
                (facts is not None and self.filters.content(facts) is not None)
                or key in limits.keys
                or key in self.pins
            ):
                continue
            if row.kind == "pinned" and facts is not None:
                self.pins[key] = row
                pinned.append(self._pinned(facts, offered.get(key)))
                continue
            self.by_hand.append(self._hand_row(row, facts))
            room.add(facts)
            if facts is not None:
                limits.add(facts)
        picker = Picker(
            [c for c in candidates if c.key not in self.pins], strategy=self.strategy, rules=self.rules,
            target=self.target, room=room, limits=limits, versions=self._versions(candidates),
        )  # fmt: skip
        for candidate in pinned:
            picker.pin(candidate)
        picker.run(current=sum(1 for e in self.entries if e.section == "generated" and not e.pinned))
        return picker

    def _pinned(self, facts: Facts, candidate: Candidate | None) -> Candidate:
        out = candidate or Candidate(facts, {}, current=facts.key in self.since)
        out.fits = out.fits or {v.id: v.fit(facts) for v in self.voices}
        out.parts = out.parts or generate_fairness.credit(out.fits)
        return out

    def _versions(
        self, candidates: Sequence[Candidate]
    ) -> Callable[[Candidate, str | None], list[Candidate]]:
        """Which recording of a song to take for whoever likes one of them: the one the group as a whole prefers
        (``analysis.group_version``), or two when groups of participants clearly differ and the rules allow it."""
        offered = {c.key: c for c in candidates}
        songs = self.catalog.versions_of(sorted({c.facts.works[0] for c in candidates if c.facts.works}))
        self.catalog.load(k for found in songs.values() for k in found)
        both = self.rules.versions.choice == "both"
        chosen: dict[str, list[Candidate]] = {}

        def choose(candidate: Candidate, pool: str | None) -> list[Candidate]:
            work = candidate.facts.works[0]
            if pool in ("related_recordings", "bridges") or len(songs.get(work, [])) < 2 or not self.voices:
                return [candidate]  # (another version is the point of those two)
            if work not in chosen:
                best = analysis.group_version(self.db, self.tastes, uuid.UUID(work), allow_two=both)
                ids = [i for i in (best.track_id, best.other) if i is not None] if best is not None else []
                chosen[work] = [c for c in (self._version(f"t:{i}", offered) for i in ids) if c is not None]
            return chosen[work] or [candidate]

        return choose

    def _version(self, key: str, offered: Mapping[str, Candidate]) -> Candidate | None:
        """Another version as a candidate, if everything that holds for candidates holds for it."""
        if key in offered:
            return offered[key]
        self.catalog.load([key])
        facts = self.catalog.get(key)
        if facts is None or key in self.turned_down or not self.modules.allows(key):
            return None
        for user_id, seen in self.filters.seen.items():
            seen.update(self.catalog.seen_by(self.restricted[user_id], [key]))
        out = Candidate(facts, {}, current=key in self.since)
        if self.filters.check(facts, current=out.current) is not None:
            return None
        state = voting.state(self.db, self.blend, [key]).get(key) or voting.VoteState()
        if state.state == "vetoed":
            return None
        out.fits = {v.id: v.fit(facts) for v in self.voices}
        out.parts = generate_fairness.credit(out.fits)
        out.value = self.strategy.combine(out.fits, self.target)
        return out

    # --- the result ---------------------------------------------------------------------------------------------------

    def _hand_row(self, row: curation.CuratedRow, facts: Facts | None) -> Row:
        key = self.catalog.canonical(row.key)
        since = self.since.get(key)
        track_id, external_id = generate_pools.ids_of(key)
        return Row(
            key=key, section="curated" if row.kind == "added" else "generated", reason=row.reason,
            sources=dict(row.sources), since=since or self.now, is_new=since is None, pinned=row.kind == "pinned",
            track_id=track_id, external_recording_id=external_id, title=facts.title if facts else row.title,
            artist=facts.artist if facts else row.artist, album=facts.album if facts else row.album,
            duration_ms=facts.duration_ms if facts else row.duration_ms,
        )  # fmt: skip

    def _row(self, pick: Pick) -> Row:
        facts = pick.candidate.facts
        since = self.since.get(facts.key)
        reason, sources = self._why(pick)
        return Row(
            key=facts.key, section="generated", reason=reason, sources=sources, since=since or self.now,
            is_new=since is None, pinned=pick.pinned, track_id=facts.track_id, external_recording_id=facts.external_id,
            title=facts.title, artist=facts.artist, album=facts.album, duration_ms=facts.duration_ms,
        )  # fmt: skip

    def _why(self, pick: Pick) -> tuple[str, dict[str, Any]]:
        """The reason a track is stored with, and everyone it is true for; never a number (decisions §7.3)."""
        key = pick.candidate.key
        if pick.pinned:
            return self.pins[key].reason, dict(self.pins[key].sources)
        origin = self._origin(pick)
        sources: dict[str, Any] = {
            "members": [str(i) for i in origin.members],
            "pool": pick.pool or origin.pool,
        }
        if origin.seed:
            sources["seed"] = dict(origin.seed)
        if origin.year is not None:
            sources["year"] = origin.year
        return origin.reason, sources

    def _origin(self, pick: Pick) -> Origin:
        if pick.instead_of is None or len(self.sources.liked_by(pick.candidate.key)) > 1:
            return generate_pools.reason_for(pick.candidate, pick.pool, self.sources)
        liked = self.sources.liked_by(pick.candidate.key)
        if liked:
            return Origin("own_favorites", "member_favorite", liked)
        original = pick.instead_of.facts
        fans = self.sources.liked_by(original.key)
        if not fans or original.track_id is None:
            return generate_pools.reason_for(pick.instead_of, pick.pool, self.sources)
        about = {"kind": "track", "id": str(original.track_id), "label": original.title or ""}
        return Origin("related_recordings", "related_recording", fans, about)

    def _plan(self, picker: Picker) -> Plan:
        picks = generate_order.arrange(picker.picks, self.rules.order, seed=seed_for(self.seed, "order"))
        self.by_hand.sort(key=lambda r: r.section != "curated")
        rows = [*self.by_hand, *(self._row(p) for p in picks)]
        if not rows:
            raise self._nothing()
        self._warn_about(picker)
        got = picker.tally.shares()
        known = sum(1 for p in picks if p.candidate.known)
        return Plan(
            rows=rows,
            participants=[
                {"member_id": str(i), "weight": round(self.target.get(i, 0.0), 4), "share": round(got.get(i, 0.0), 4),
                 "confidence": round(t.confidence, 2)}
                for i, t in self.tastes.items()
            ],
            coverage={"participants": len(self.tastes), "contributing": len(self.voices),
                      "library": library_signature(self.db)},
            counts={
                "tracks": len(rows),
                "new": sum(1 for r in rows if r.is_new),
                "curated": sum(1 for r in rows if r.section == "curated"),
                "pinned": sum(1 for r in rows if r.pinned),
                "known": known,
                "unknown": len(picks) - known,
                "duration_ms": sum(r.duration_ms or 0 for r in rows),
                "reasons": dict(sorted(Counter(r.reason for r in rows).items())),
            },
            warnings=self.warnings,
            config={"mode": self.settings.mode, "weighting": self.settings.weighting,
                    "rules": self.rules.model_dump(mode="json")},
            seed=self.seed,
            marks={i: marks.mark(t) for i, t in self.tastes.items()},
            hand=self.hand,
            facts={r.key: f for r in rows if (f := self.catalog.get(r.key)) is not None},
        )  # fmt: skip

    def _nothing(self) -> Cannot:
        if self.db.scalar(select(Track.id).where(Track.available.is_(True)).limit(1)) is None:
            return Cannot("empty_library", "The library has no music yet.")
        if not self.voices:
            return Cannot("no_participants", "Nothing is known yet about what the people in this Blend like.")
        return Cannot("no_tracks", "No track fits this Blend's rules and can be played by the people in it.")

    def _warn_about(self, picker: Picker) -> None:
        if not picker.room.full:
            self.warn("not_enough_tracks")
        if len(self.voices) > 1 and not any(
            len(self.sources.liked_by(p.candidate.key)) > 1 for p in picker.picks
        ):
            pairs = [generate_fairness.overlap(a, b) for a, b in combinations(self.voices, 2)]
            if sum(pairs) / len(pairs) < LITTLE_IN_COMMON:
                self.warn("few_shared_interests")
        if self.catalog.sound and (self.filters.needs_sound or self.rules.order == "smooth"):
            heard = [p for p in picker.picks if p.candidate.facts.track_id is not None]
            if sum(1 for p in heard if not p.candidate.facts.analyzed) > len(heard) / 2:
                self.warn("analysis_missing")


def _voted(state: voting.VoteState) -> float:
    """Likes and loves raise a track, dislikes and skips lower it (spec 57.14), measured against everyone who may
    vote."""
    people = max(1, state.eligible)
    up = min(1.0, (state.likes + 2 * state.loves) / people)
    down = min(1.0, (2 * state.dislikes + state.skips) / people)
    return 1 + 0.3 * up - 0.6 * down


def _between(value: float) -> float:
    return max(-1.0, min(1.0, value))


assert set(KEEPS) <= set(registry.REASONS)
