"""Music new to every participant (decisions §7.6; builder BG): job kind ``discover`` (key ``discover:<blend id>``), rows in
``blend_discoveries``, signals ``discovery_created``.

Where it looks:

* the library: music nobody here has played, by artists somebody likes, by artists like those, other recordings of
  songs somebody likes, and a little that is something different;
* what Discover already found for participants, as far as it started from an artist that person shares here;
* outside, when the Blend (``rules.external_discoveries``) and the server allow it: one search at the configured providers
  for the whole Blend, at most once a day, with a few of everybody's artists and the genres they have in common.

"New to everyone" is checked against what each participant shares: their profile and, with ``history`` and ``tracks`` on,
their plays from the day on that they let count. Artists someone has hidden, recordings someone dismissed, votes and the
Blend's content rules hold for all of it. A provider that doesn't answer becomes a warning of the job.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import BlendArchived, BlendRefreshTooSoon
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import (
    Artist,
    Blend,
    BlendDiscovery,
    BlendJob,
    BlendLedgerEntry,
    BlendMember,
    DiscoveryCandidate,
    DiscoveryFeedback,
    ListeningEvent,
    RecommendationHide,
    User,
)
from sonara.services import imported_history, private_sessions, restrictions
from sonara.services.blend import (
    access,
    config,
    generate_modes,
    generate_plan,
    generate_pools,
    jobs,
    ledger,
    registry,
    signals,
    taste,
    tick,
    voting,
)
from sonara.services.blend.generate_facts import Catalog, Facts
from sonara.services.blend.generate_filters import Filters
from sonara.services.blend.generate_scoring import Voice, voices
from sonara.services.blend.jobs import JobContext
from sonara.services.external_discovery import engine
from sonara.services.external_discovery import sources as providers
from sonara.services.library.text import fold
from sonara.services.timemachine import keys, sealing
from sonara.services.timemachine.preferences import zone_name
from sonara.services.timemachine.strategies import seed_for

logger = logging.getLogger(__name__)

__all__ = ["ask", "first", "look", "run"]

PER_RUN = 40  # new discoveries per run
PER_ARTIST = 2
KEPT = 200  # undecided ones a Blend keeps
KEPT_FOR = timedelta(days=60)
LOOK_AGAIN = timedelta(days=7)  # Blends without a new playlist get new discoveries this often
SEEDS = 6  # artists asked about outside
SIMILAR = 5  # artists looked at for each of them
GENRES = 2  # genres people have in common that are asked about outside
POOLS = {"similar_artists": 1.0, "related_recordings": 1.0, "exploration": 0.3}


@dataclass
class Found:
    """One recording that may be new to everyone here. ``source``: ``library``, or the provider that named it."""

    key: str
    reason: str
    members: tuple[uuid.UUID, ...]
    seed: dict[str, str] | None
    strength: float
    source: str = "library"


@jobs.handler("discover")
def run(ctx: JobContext) -> dict[str, Any]:
    """The ``discover`` job."""
    db, blend, now = ctx.db, ctx.blend, utcnow()
    settings = config.load(blend)
    finder = _Finder(db, blend, settings, now)
    found = finder.in_library()
    found += finder.from_discover()
    wants = settings.rules.external_discoveries
    if wants and not config.settings(db).external_discovery:
        finder.warnings.append("external_off")
    elif wants and finder.voices and ledger.once(db, blend.id, "outside_search", period=now.date()):
        ctx.checkpoint(step="outside", percent=40)
        sources = providers.available(db)
        for n, source in enumerate(sources):
            found += finder.at(source, sources)
            ctx.checkpoint(step="outside", percent=min(80, 45 + 5 * n))
    ctx.checkpoint(step="writing", percent=85)
    chosen = finder.choose(found)
    blend = ctx.lock_blend()
    if generate_plan.who_shares(db, blend) != finder.shared:  # someone left or shares less now: start over
        ctx.wait("people", retry_in=timedelta(seconds=15))
    ids = finder.store(chosen)
    _trim(db, blend, now)
    return {
        "found": len(ids),
        "warnings": [registry.warning(code) for code in dict.fromkeys(finder.warnings)],
    }


def first(db: Session, blend: Blend, settings: config.BlendConfig, *, now: datetime) -> int:
    """Before a Blend's first playlist: look through the library at once (nothing outside), so a mode that lives from
    new music has some. Does nothing when the mode has no use for it or there are discoveries already."""
    pools = generate_modes.strategy(settings.mode, settings.rules).pools
    if "discoveries" not in pools or not settings.rules.allow_unfamiliar:
        return 0
    if db.scalar(select(BlendDiscovery.id).where(BlendDiscovery.blend_id == blend.id).limit(1)) is not None:
        return 0
    finder = _Finder(db, blend, settings, now)
    return len(finder.store(finder.choose(finder.in_library())))


def look(db: Session, blend: Blend, *, actor: User | None = None, now: datetime | None = None) -> BlendJob:
    """Queue a search for new music (or return the one that is on its way). The caller checks who may."""
    ledger.once(db, blend.id, "discover", period=(now or utcnow()).date())
    return jobs.create(
        db, "discover", blend_id=blend.id, job_key=f"discover:{blend.id}",
        origin="user" if actor is not None else "system", actor_id=actor.id if actor is not None else None,
    )  # fmt: skip


def ask(db: Session, blend: Blend, user: User, *, now: datetime | None = None) -> BlendJob:
    """Someone wants new music now: the search that is on its way, or a new one (BlendArchived; BlendRefreshTooSoon
    shortly after the last). The caller checks that they may (need ``generate``)."""
    now = now or utcnow()
    if blend.status not in jobs.OPEN_BLEND:
        raise BlendArchived(jobs.CLOSED, details={"status": blend.status})
    current = jobs.active(db, f"discover:{blend.id}")
    if current is not None:
        return current
    last = db.scalar(
        select(BlendJob.finished_at)
        .where(BlendJob.blend_id == blend.id, BlendJob.kind == "discover", BlendJob.status == "completed")
        .order_by(BlendJob.finished_at.desc())
        .limit(1)
    )
    wait = timedelta(minutes=config.settings(db).manual_cooldown_minutes)
    if last is not None and last + wait > now:
        raise BlendRefreshTooSoon(
            "Sonara just looked for new music for this Blend. Try again a little later.",
            details={"retry_at": utc_iso(last + wait)},
        )
    return look(db, blend, actor=user, now=now)


@signals.on("generated", order=320)
def _after_playlist(db: Session, blend: Blend, data: signals.Generated) -> None:
    """A new playlist took from the discoveries: look for more, at most once a day."""
    if not ledger.seen(db, blend.id, "discover", period=utcnow().date()):
        look(db, blend)


@tick.step("discoveries.look", every=timedelta(hours=6), order=320)
def _look_again(db: Session, now: datetime) -> int:
    """Blends nothing was looked for in the last week (their playlists are made by hand, or rarely)."""
    lately = (
        select(BlendLedgerEntry.id)
        .where(BlendLedgerEntry.blend_id == Blend.id, BlendLedgerEntry.kind == "discover",
               BlendLedgerEntry.created_at > now - LOOK_AGAIN)
        .exists()
    )  # fmt: skip
    due = db.scalars(
        select(Blend)
        .where(Blend.status == "active", Blend.current_snapshot_id.is_not(None), ~lately)
        .order_by(Blend.id)
        .limit(20)
    ).all()
    for blend in due:
        look(db, blend, now=now)
    return len(due)


class _Finder:
    """One search. Everything personal is read for the people who share it, once, at the start."""

    def __init__(self, db: Session, blend: Blend, settings: config.BlendConfig, now: datetime) -> None:
        self.db, self.blend, self.settings, self.now = db, blend, settings, now
        self.rules = settings.rules
        self.shared = generate_plan.who_shares(db, blend)
        self.tastes = taste.for_blend(db, blend, purpose="generation", today=now.date())
        self.catalog = Catalog(db, sound=config.settings(db).advanced_analysis)
        self.voices: list[Voice] = voices(self.tastes.values(), self.catalog)
        self.sources = generate_pools.Sources(
            db,
            blend,
            self.catalog,
            self.voices,
            self.tastes,
            PER_RUN,
            seed_for(0, str(blend.id), str(now.date())),
        )
        self.filters = Filters(self.rules, voting.blocked(db, blend), now)
        self.warnings: list[str] = [
            w for t in self.tastes.values() for w in t.warnings if w == "stale_profile"
        ]
        self.no_artists, self.hidden, self.dismissed = self._unwanted()
        people = [
            m.user_id for m in access.members(db, blend.id) if m.user_id is not None and m.role != "viewer"
        ]
        self.clean = any(
            (rules := restrictions.of(u)).active and rules.hide_explicit
            for u in db.scalars(select(User).where(User.id.in_(people)))
        )

    def _unwanted(self) -> tuple[set[str], set[str], set[str]]:
        """Artists (folded names, and ids of those in the library) and recordings (keys) that someone here hid or dismissed
        elsewhere in Sonara. Only for people who share what they like and don't: nobody else learns whose it was."""
        ids = [m.user_id for m in taste.allowing(self.db, self.blend, "artists") if m.user_id is not None]
        artists: set[str] = set()
        hidden: set[str] = set()
        recordings: set[str] = set()
        if ids:
            for artist_id, name in self.db.execute(
                select(Artist.id, Artist.name_normalized)
                .join(RecommendationHide, RecommendationHide.entity_id == Artist.id)
                .where(RecommendationHide.entity_type == "artist", RecommendationHide.user_id.in_(ids))
            ):
                hidden.add(str(artist_id))
                artists.add(name)
            artists.update(
                self.db.scalars(
                    select(DiscoveryFeedback.subject_key).where(
                        DiscoveryFeedback.user_id.in_(ids), DiscoveryFeedback.subject == "artist",
                        DiscoveryFeedback.action.in_(("hide", "dislike")),
                    )
                )
            )  # fmt: skip
        ids = [m.user_id for m in taste.allowing(self.db, self.blend, "tracks") if m.user_id is not None]
        if ids:
            dismissed = self.db.scalars(
                select(DiscoveryFeedback.subject_key).where(
                    DiscoveryFeedback.user_id.in_(ids), DiscoveryFeedback.subject == "recording",
                    DiscoveryFeedback.action.in_(engine.DISMISSING),
                )
            )  # fmt: skip
            recordings.update(f"x:{key}" for key in dismissed)
            tracks = self.db.scalars(
                select(RecommendationHide.entity_id).where(
                    RecommendationHide.user_id.in_(ids), RecommendationHide.entity_type == "track"
                )
            )
            recordings.update(f"t:{i}" for i in tracks)
        return artists, hidden, recordings

    # --- where it looks -----------------------------------------------------------------------------------------------

    def in_library(self) -> list[Found]:
        """Library music nobody here knows (``generate_pools`` finds it; a random pick when nothing is known about
        anyone's taste)."""
        pools = POOLS if self.voices else {"exploration": 1.0}
        out = []
        for candidate in generate_pools.gather(self.sources, pools):
            if not candidate.facts.here:
                continue
            for origin in candidate.origins.values():
                seed = dict(origin.seed) if origin.seed else None
                out.append(
                    Found(
                        candidate.key,
                        origin.reason,
                        origin.members,
                        seed,
                        pools[origin.pool] * origin.strength,
                    )
                )
        return out

    def from_discover(self) -> list[Found]:
        """What Discover found for participants because of an artist they share here as one they like."""
        if not (self.rules.external_discoveries and config.settings(self.db).external_discovery):
            return []
        out = []
        for voice in self.voices:
            user_id = voice.taste.user_id
            if user_id is None or not voice.taste.allows("artists"):
                continue
            ids = generate_pools.seed_artists(voice, 200)
            names = self.catalog.artist_names(ids)
            by_name = {fold(names[i]): i for i in ids if i in names}
            rows = self.db.execute(
                select(DiscoveryCandidate.recording_id, DiscoveryCandidate.seed, DiscoveryCandidate.score,
                       DiscoveryCandidate.providers)
                .where(DiscoveryCandidate.user_id == user_id, DiscoveryCandidate.status == "new",
                       DiscoveryCandidate.section == "because", DiscoveryCandidate.seed.is_not(None))
                .order_by(DiscoveryCandidate.score.desc(), DiscoveryCandidate.recording_id)
                .limit(100)
            )  # fmt: skip
            for recording_id, seed, score, via in rows:
                artist_id = by_name.get(fold(seed or ""))
                if artist_id is None:
                    continue
                about = {"kind": "artist", "id": artist_id, "label": names[artist_id]}
                source = str(via[0]) if via else "outside"
                out.append(
                    Found(f"x:{recording_id}", "discovery", self._fans(artist_id), about,
                          min(1.0, float(score)) * voice.artists[artist_id], source)
                )  # fmt: skip
        return out

    def _fans(self, artist_id: str) -> tuple[uuid.UUID, ...]:
        return tuple(v.id for v in self.voices if v.artists.get(artist_id, 0.0) >= generate_pools.LIKES)

    def _seeds(self) -> list[tuple[str, str, float]]:
        """``(artist id, name, weight)`` of the artists to ask about: what several people like first, then each person's
        own in turn."""
        ranked = [generate_pools.seed_artists(v, SEEDS) for v in self.voices]
        counts = Counter(a for ids in ranked for a in ids)
        shared = sorted((a for a, n in counts.items() if n > 1), key=lambda a: (-counts[a], a))[: SEEDS // 2]
        order = [*shared, *(ids[n] for n in range(SEEDS) for ids in ranked if n < len(ids))]
        names = self.catalog.artist_names(order)
        weights = {a: max(v.artists.get(a, 0.0) for v in self.voices) for a in order}
        return [(a, names[a], weights[a]) for a in dict.fromkeys(order) if a in names][:SEEDS]

    def _genres(self) -> list[tuple[str, str]]:
        """``(genre id, name)`` of the genres most people here share."""
        together = {
            g: sum(v.genres.get(g, 0.0) for v in self.voices) / len(self.voices)
            for g in {g for v in self.voices for g in v.genres}
            if sum(1 for v in self.voices if v.genres.get(g, 0.0) >= 0.3) > 1
        }
        best = sorted(together, key=lambda g: (-together[g], g))[:GENRES]
        names = self.catalog.genre_names(best)
        return [(g, names[g]) for g in best if g in names]

    def at(self, source: providers.Source, others: list[providers.Source]) -> list[Found]:
        """Ask one provider: artists like the seeds with their best-known tracks, and what is popular in the genres people
        share. Never raises: what it couldn't answer is a warning."""
        out: list[Found] = []
        for rank, (artist_id, name, weight) in enumerate(self._seeds()):
            about = {"kind": "artist", "id": artist_id, "label": name}
            for n, artist in enumerate(source.similar_artists(name, limit=SIMILAR + 3)[:SIMILAR]):
                if fold(artist.name) in self.no_artists:
                    continue
                strength = weight * (1 - 0.08 * rank) * (1 - 0.08 * n)
                for m, track in enumerate(engine._tracks_for(artist, source, others, PER_ARTIST)):
                    self._outside(out, track, source, self._fans(artist_id), about, strength - 0.1 * m)
            if rank < SEEDS // 2:  # (a module's service names tracks instead of artists)
                for n, track in enumerate(source.recommendations(f"artist:{name}", limit=8)):
                    self._outside(out, track, source, self._fans(artist_id), about, weight * (0.9 - 0.05 * n))
        for genre_id, name in self._genres():
            about = {"kind": "genre", "id": genre_id, "label": name}
            fans = tuple(v.id for v in self.voices if v.genres.get(genre_id, 0.0) >= 0.3)
            for n, track in enumerate(source.genre_tracks(name, limit=12)):
                self._outside(out, track, source, fans, about, 0.6 - 0.03 * n, genres=[name])
        if source.errors:
            logger.info("a provider had trouble during a Blend search",
                        extra={"provider": source.id, "errors": len(source.errors)})  # fmt: skip
            self.warnings.append(f"provider_unavailable:{source.name}")
        return out

    def _outside(
        self, out: list[Found], track: Any, source: providers.Source, members: tuple[uuid.UUID, ...],
        seed: dict[str, str], strength: float, *, genres: list[str] | None = None,
    ) -> None:  # fmt: skip
        from sonara.services.versions.detect import parse

        if not track.title or not track.artists or any(fold(a) in self.no_artists for a in track.artists):
            return
        if parse(track.title).slugs & set(self.rules.versions.exclude):
            return
        row = engine.upsert_recording(self.db, track, genres)
        if row.local_track_id is None:
            row.local_track_id, row.matched_at = engine.match_local(self.db, row), self.now
        where = "library" if row.local_track_id is not None else source.id
        out.append(Found(f"x:{row.id}", "discovery", members, seed, max(0.05, strength), where))

    # --- choosing -----------------------------------------------------------------------------------------------------

    def choose(self, found: Iterable[Found]) -> list[tuple[Found, Facts, float]]:
        """The best that are new to everyone, at most two of one artist."""
        offers = list(found)
        self.catalog.load(f.key for f in offers)
        best: dict[str, tuple[Found, Facts, float]] = {}
        for offer in offers:
            facts = self.catalog.get(offer.key)
            if facts is None or not self._may(offer, facts):
                continue
            score = self._score(offer, facts)
            mine = best.get(facts.key)
            if mine is None or score > mine[2]:
                best[facts.key] = (offer, facts, score)
        there = set(
            self.db.scalars(
                select(BlendDiscovery.recording_key).where(BlendDiscovery.blend_id == self.blend.id)
            )
        )
        rows = [best[k] for k in best if k not in there]
        known = self._played([facts for _, facts, _ in rows])
        rows = [r for r in rows if r[1].key not in known]
        rows.sort(key=lambda r: (-r[2], r[1].key))
        artists: Counter[str] = Counter()
        same: set[str] = set()
        out = []
        for row in rows:
            by, ids = row[1].by, row[1].same | {f"w:{w}" for w in row[1].works}
            if any(artists[a] >= PER_ARTIST for a in by) or same & ids:
                continue
            artists.update(by)
            same |= ids
            out.append(row)
            if len(out) >= PER_RUN:
                break
        return out

    def _may(self, offer: Found, facts: Facts) -> bool:
        if facts.key in self.dismissed or offer.key in self.dismissed:
            return False
        if self.clean and (facts.explicit or "explicit" in facts.versions):
            return False
        if facts.track_id is not None and not facts.here:
            return False
        names = {fold(a) for a in (facts.artist or "").split(", ") if a} if facts.track_id is None else set()
        if names & self.no_artists or self.hidden.intersection(facts.by):
            return False
        if any(v.fit(facts).disliked for v in self.voices):
            return False
        return self.filters.content(facts) is None and self.sources.nobody_knows(facts.key)

    def _score(self, offer: Found, facts: Facts) -> float:
        if not self.voices:
            return offer.strength
        fits = {v.id: v.fit(facts) for v in self.voices}
        mean = sum(f.score for f in fits.values()) / len(fits)
        wide = sum(1 for f in fits.values() if f.score >= 0.2) / len(fits)
        return round(min(1.0, 0.45 * offer.strength + 0.4 * mean + 0.15 * wide), 4)

    def _played(self, rows: list[Facts]) -> set[str]:
        """Those of these recordings someone has played, as far as each person lets the Blend know."""
        tracks = {f.track_id: f.key for f in rows if f.track_id is not None}
        outside = {f.external_id: f.key for f in rows if f.external_id is not None}
        out: set[str] = set()
        if not rows:
            return out
        for member in taste.allowing(self.db, self.blend, "history", "tracks"):
            user = self.db.get(User, member.user_id) if member.user_id is not None else None
            if user is None:
                continue
            what = []
            if tracks:
                what.append(in_values(ListeningEvent.track_id, list(tracks)))
            if outside:
                what.append(in_values(ListeningEvent.external_recording_id, list(outside)))
            found = self.db.execute(
                select(ListeningEvent.track_id, ListeningEvent.external_recording_id)
                .where(ListeningEvent.user_id == user.id, ListeningEvent.counted.is_(True), or_(*what),
                       *self._allowed_plays(member, user))
                .distinct()
            )  # fmt: skip
            for track_id, external_id in found:
                out.update(tracks[i] for i in (track_id,) if i in tracks)
                out.update(outside[i] for i in (external_id,) if i in outside)
            since = self._since(member, user)
            for row in sealing.recordings(self.db, user, tracks=tracks, keys_=[f"x:{i}" for i in outside],
                                          imported="recommendations", since=None if since is None else since.date(),
                                          private=config.Sharing.read(member.sharing).on("private_sessions")):  # fmt: skip
                if row.plays:
                    out.update(tracks[i] for i in (row.track_id,) if i in tracks)
                    out.update(outside[i] for i in (row.external_recording_id,) if i in outside)
        return out

    def _since(self, member: BlendMember, user: User) -> datetime | None:
        """From when on their plays count here (None: all of them)."""
        found = (
            [] if config.Sharing.read(member.sharing).on("historical") else [self.now - timedelta(days=365)]
        )
        if member.history_from is not None:
            zone = ZoneInfo(zone_name(self.db, user))
            found.append(datetime.combine(member.history_from, time(), tzinfo=zone))
        return max(found, default=None)

    def _allowed_plays(self, member: BlendMember, user: User) -> list[Any]:
        sharing = config.Sharing.read(member.sharing)
        where = imported_history.conditions(self.db, user, "recommendations")
        if not sharing.on("private_sessions"):
            where.append(private_sessions.exclude())
        since = self._since(member, user)
        if since is not None:
            where.append(ListeningEvent.started_at >= since)
        return where

    # --- storing ------------------------------------------------------------------------------------------------------

    def store(self, chosen: Iterable[tuple[Found, Facts, float]]) -> list[uuid.UUID]:
        """Write them (one that is there already stays as it is) and say so once for all of them."""
        ids: list[uuid.UUID] = []
        for offer, facts, score in chosen:
            sources: dict[str, Any] = {"members": [str(i) for i in offer.members]}
            if offer.seed:
                sources["seed"] = offer.seed
            stored = self.db.execute(
                insert(BlendDiscovery)
                .values(
                    id=uuid.uuid4(), blend_id=self.blend.id, recording_key=facts.key, track_id=facts.track_id,
                    external_recording_id=keys.external_id(facts.key), title=facts.title, artist=facts.artist,
                    album=facts.album, duration_ms=facts.duration_ms, source=offer.source[:32], reason=offer.reason,
                    sources=sources, score=score, status="new", first_shown_at=self.now,
                )
                .on_conflict_do_nothing(index_elements=["blend_id", "recording_key"])
                .returning(BlendDiscovery.id)
            ).scalar()  # fmt: skip
            if stored is not None:
                ids.append(stored)
        if ids:
            signals.send(self.db, self.blend, "discovery_created", discovery_ids=tuple(ids))
            self._remember(ids)
        return ids

    def _remember(self, ids: list[uuid.UUID]) -> None:
        """What the Blend recommends to each of its people, for their own Insights (Phase 43; never fails)."""
        from sonara.services.insights.discovery import offers

        found = self.db.scalars(
            select(BlendDiscovery.recording_key).where(in_values(BlendDiscovery.id, ids))
        ).all()
        songs = [k for k in found if k[:2] in ("t:", "x:")]
        people = self.db.scalars(select(User).join(BlendMember, BlendMember.user_id == User.id).where(
            BlendMember.blend_id == self.blend.id, BlendMember.status == "active"))  # fmt: skip
        for person in people.all():
            offers.record(self.db, person, "blend", [offers.Offer(k, "blend_discovery", f"blend:{self.blend.id}")
                                                     for k in songs])  # fmt: skip


def _spoken(state: voting.VoteState | None) -> bool:
    """Whether anybody said something about it that counts by now."""
    return state is not None and any(
        (state.likes, state.loves, state.dislikes, state.skips, state.more, state.less, state.vetoes,
         state.approvals, state.rejections)
    )  # fmt: skip


def _trim(db: Session, blend: Blend, now: datetime) -> int:
    """Forget old discoveries nobody did anything with, so there is room for new ones."""
    idle = db.execute(
        select(BlendDiscovery.id, BlendDiscovery.recording_key, BlendDiscovery.first_shown_at)
        .where(BlendDiscovery.blend_id == blend.id, BlendDiscovery.status == "new",
               BlendDiscovery.everyone_liked_at.is_(None))
        .order_by(BlendDiscovery.first_shown_at.desc(), BlendDiscovery.score.desc(), BlendDiscovery.id)
    ).all()  # fmt: skip
    if len(idle) <= KEPT and not any(row.first_shown_at < now - KEPT_FOR for row in idle):
        return 0
    states = voting.state(db, blend, [row.recording_key for row in idle])
    silent = [row for row in idle if not _spoken(states.get(row.recording_key))]
    gone = [row.id for n, row in enumerate(silent) if n >= KEPT or row.first_shown_at < now - KEPT_FOR]
    if gone:
        db.execute(delete(BlendDiscovery).where(BlendDiscovery.id.in_(gone)))
    return len(gone)
