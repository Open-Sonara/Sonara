"""Keeping taste profiles (decisions §6.1, §6.2): which ones are needed, when they're out of date, and the job that
builds them. What is in a profile is ``build.py``'s; reading one for a Blend is ``gate.py``'s.

**One row per variant in use** (``gate.variants_in_use``: the start day and whether private plays count). The job
``profile`` (key ``profile:<user id>``) builds the missing and out-of-date ones of one person, in their scope. While a
variant is built again its old document stays and is served as stale; a new variant is ready before an unused one goes.

**When a profile is out of date.** :func:`mark_stale` only notes that something it rests on changed (a like, an import, a
deletion): one cheap statement, never in the play path. Whether a profile really is out of date says its **cache key**,
in two halves: what a person said or decided, their sources, exclusions and counted months; and how far their plays have
gone. A change in the first half rebuilds the profile, new plays alone at most every :data:`PLAYS_AGAIN`. The hourly tick
step compares the keys of everyone who takes part in a Blend.

**Deleted listening must not come back.** :func:`history_deleted` empties the person's documents in the deleting
transaction. A job that read plays before that notices at the end that its row isn't the one it started with, and starts
over.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendGuest,
    BlendJob,
    BlendMember,
    BlendTasteProfile,
    DiscoveryFeedback,
    Favorite,
    ListeningEvent,
    PrivateSession,
    PublicProfile,
    RecommendationHide,
    TimeMachineMonth,
    User,
    UserDiscoveryPreferences,
    UserRating,
)
from sonara.services.blend import config, jobs, registry
from sonara.services.blend.taste import _queue, document
from sonara.services.blend.taste import build as builder
from sonara.services.blend.taste.document import TasteProfile
from sonara.services.blend.taste.gate import variants_in_use

logger = logging.getLogger("sonara.blend.taste")

__all__ = [
    "PLAYS_AGAIN",
    "SIGNIFICANT",
    "cache_key",
    "drop_unused",
    "ensure",
    "from_guest",
    "history_changed",
    "history_deleted",
    "job_key",
    "mark_stale",
    "moved",
    "own",
    "own_row",
    "prune",
    "rebuild_own",
    "refresh",
    "stale",
    "touched",
    "tracks_changed",
]

ALGORITHM = registry.ALGORITHM_VERSIONS["profile"]
PLAYS_AGAIN = timedelta(hours=6)  # new plays alone rebuild a profile at most this often
RETRY_FAILED = timedelta(hours=1)
OWN_KEPT = timedelta(days=1)  # a profile no Blend reads, built for its person to look at
SIGNIFICANT = 0.15  # how far a taste moves before Blends are out of date
ATTEMPTS = 3
ROUNDS = 5
PEOPLE_PER_STEP = 200
ANCHOR = "anchor"  # an extra key of ``data``: the shares the Blends were last told about
GIVEN = "given"  # another: the mark of what modules knew when it was built
_ANCHORED = {"artists": 200, "genres": 60}

Variant = tuple[date | None, bool]
_PLAIN: Variant = (None, False)


def job_key(user_id: uuid.UUID) -> str:
    return f"profile:{user_id}"


# --- is it out of date? ---------------------------------------------------------------------------------------------


def _digest(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


@dataclass(frozen=True)
class _Marks:
    """The part of the cache keys that is the same for every variant of a person (read once)."""

    said: dict[str, Any]


def _marks(db: Session, user: User) -> _Marks:
    from sonara.services import imported_history
    from sonara.services.versions import prefs

    def newest(column: Any, owner: Any, *where: Any) -> list[Any]:
        count, latest = db.execute(
            select(func.count(), func.max(column)).where(owner == user.id, *where)
        ).one()
        return [int(count), latest]

    versions = prefs.load(db, user)
    profile = db.execute(
        select(PublicProfile.hidden_artist_ids, PublicProfile.private_until).where(
            PublicProfile.user_id == user.id
        )
    ).first()
    return _Marks({
        "history": user.history_enabled,
        "imported": imported_history.get(db, user).model_dump(mode="json"),
        "favorites": newest(Favorite.created_at, Favorite.user_id, Favorite.entity_type != "playlist"),
        "ratings": newest(UserRating.updated_at, UserRating.user_id),
        "hides": newest(RecommendationHide.created_at, RecommendationHide.user_id),
        "feedback": newest(DiscoveryFeedback.created_at, DiscoveryFeedback.user_id),
        "interests": db.scalar(
            select(UserDiscoveryPreferences.updated_at).where(UserDiscoveryPreferences.user_id == user.id)
        ),
        "versions": [versions.mode, versions.preferred_types, versions.excluded_types, versions.explicit],
        "hidden": sorted(map(str, profile[0] or ())) if profile is not None else [],
        "private_until": profile[1] if profile is not None else None,
        "private": newest(PrivateSession.ends_at, PrivateSession.user_id),
    })  # fmt: skip


def cache_key(
    db: Session, user: User, since: date | None, with_private: bool, *, marks: _Marks | None = None,
    now: datetime | None = None, given: str = "",
) -> str:  # fmt: skip
    """What a profile rests on, as 32 characters for what was said, decided and counted, and 32 for how far the plays have
    gone. Cheap: counts and latest dates only. ``given``: the :func:`mark_of` what modules know about them. Only the job asks
    modules; whoever else needs the key takes the mark the profile was built with (``data[GIVEN]``)."""
    from sonara.services.timemachine import history

    now = now or utcnow()
    rd = builder.reading(db, user, since=since, with_private=with_private, now=now)
    sc = rd.sc
    ex = sc.exclusions
    first = _digest({
        "said": (marks or _marks(db, user)).said, "given": given, "variant": [since, with_private], "algorithm": ALGORITHM,
        "document": document.VERSION, "scope": sc.cache_key, "source": rd.source, "time_machine": rd.time_machine,
        "warnings": rd.warnings, "sources": [sc.sources.imported, sorted(sc.sources.excluded)],
        "restrictions": sc.restrictions.out(),
        "exclusions": [sorted(map(str, ex.track_ids)), sorted(map(str, ex.external_ids)), sorted(ex.snapshot_keys),
                       ex.ranges],
    })  # fmt: skip
    # Months that are counted can't change without changing the first half; the rest is read raw.
    unread = rd.floor if rd.source == "recent_plays" else sc.complete_through
    start = rd.now_start if unread is None else min(rd.now_start, unread)
    count, latest = db.execute(
        select(func.count(), func.max(ListeningEvent.created_at)).where(
            ListeningEvent.user_id == user.id,
            ListeningEvent.started_at >= history.event_bounds(start, start)[0],
        )
    ).one()
    # The windows move with the calendar: every day for someone who listens, every week otherwise (which also picks up
    # corrected genres and new analyses).
    year, week, _ = sc.today.isocalendar()
    second = _digest({
        "plays": [int(count), latest],
        "calendar": sc.today if latest is not None and now - latest < timedelta(days=document.NOW_DAYS)
        else [year, week],
    })  # fmt: skip
    return first + second


def mark_of(given: builder.Given) -> str:
    """What modules know about someone, as a part of the cache key (empty when they know nothing)."""
    return _digest(given) if given else ""


def _given(row: BlendTasteProfile | None) -> str:
    return str((row.data or {}).get(GIVEN) or "") if row is not None else ""


def _needs(row: BlendTasteProfile | None, key: str, now: datetime) -> bool:
    """Whether a row has to be built again to be what ``key`` says."""
    if row is None or not row.data or row.status != "ready" or row.algorithm_version != ALGORITHM:
        return True
    if row.cache_key == key:
        return False
    return row.cache_key[:32] != key[:32] or row.built_at is None or now - row.built_at >= PLAYS_AGAIN


def stale(row: BlendTasteProfile) -> bool:
    return row.stale_since is not None or row.status != "ready"


def _rows(db: Session, user_ids: Iterable[uuid.UUID]) -> dict[tuple[uuid.UUID, Variant], BlendTasteProfile]:
    return {
        (r.user_id, (r.since, r.with_private)): r
        for r in db.scalars(
            select(BlendTasteProfile)
            .where(BlendTasteProfile.user_id.in_(list(user_ids)))
            .execution_options(populate_existing=True)
        )
    }


def _gave_up(row: BlendTasteProfile | None, now: datetime) -> bool:
    """Building it failed a moment ago: nobody should wait for another try."""
    return (
        row is not None
        and row.status == "failed"
        and row.stale_since is not None
        and now - row.stale_since < RETRY_FAILED
    )


# --- what the rest of Sonara calls ----------------------------------------------------------------------------------


def ensure(db: Session, user_ids: Iterable[uuid.UUID]) -> int:
    """Queue a ``profile`` job for everyone here whose profiles in use are missing or stale (at most one active per
    person). Returns how many of them aren't up to date yet: a job that needs them waits
    (``ctx.wait("profiles", retry_in=…)``) or goes on without, with the warning ``for_blend`` gives. Someone whose
    profile couldn't be built within the last hour isn't waited for."""
    now = utcnow()
    ids = sorted(set(user_ids))
    if not ids:
        return 0
    ids = list(
        db.scalars(select(User.id).where(User.id.in_(ids), User.is_active.is_(True)).order_by(User.id))
    )
    wanted = variants_in_use(db, ids)
    db.flush()
    rows = _rows(db, ids)
    enabled = config.enabled(db)
    pending = 0
    for user_id in ids:
        for v in wanted[user_id]:
            row = rows.get((user_id, v))
            if row is not None and row.data and not stale(row) and row.algorithm_version == ALGORITHM:
                continue
            if _gave_up(row, now):
                continue
            pending += 1
            if enabled:
                _queue.ask(db, "profile", job_key(user_id), user_id=user_id)
            break
    return pending


def mark_stale(db: Session, user_id: uuid.UUID) -> None:
    """Something their profile rests on changed (plays were counted, a like, an import, history was deleted): cheap, the
    hourly step of ``blend.tick`` rebuilds what really changed. Does nothing for people without profiles."""
    db.execute(
        update(BlendTasteProfile)
        .where(BlendTasteProfile.user_id == user_id)
        .values(stale_since=utcnow())
        .execution_options(synchronize_session=False)
    )


def touched(db: Session, user_ids: Iterable[uuid.UUID] | None) -> None:
    """Something these people's profiles rest on changed (None: possibly everybody's, such as a merge of two artists).
    One statement; people without a profile aren't affected."""
    stmt = update(BlendTasteProfile).values(stale_since=utcnow()).execution_options(synchronize_session=False)
    if user_ids is not None:
        ids = list(set(user_ids))
        if not ids:
            return
        stmt = stmt.where(in_values(BlendTasteProfile.user_id, ids))
    db.execute(stmt)


def history_changed(db: Session, user_id: uuid.UUID) -> None:
    """Old plays of theirs changed (an import, an undone import, linked or merged recordings): their profiles are surely
    out of date, also when neither counts nor dates show it, and what a running job read of them isn't kept."""
    db.execute(
        update(BlendTasteProfile)
        .where(BlendTasteProfile.user_id == user_id)
        .values(stale_since=utcnow(), cache_key="")
        .execution_options(synchronize_session=False)
    )


def tracks_changed(db: Session, track_ids: Iterable[uuid.UUID]) -> None:
    """These tracks are about to be merged into others or deleted for good: :func:`history_changed` for everyone who
    played, liked or rated one. Call it before the change."""
    ids = list(dict.fromkeys(track_ids))
    if not ids:
        return
    p = BlendTasteProfile
    db.execute(
        update(p)
        .where(
            or_(
                select(ListeningEvent.id)
                .where(ListeningEvent.user_id == p.user_id, in_values(ListeningEvent.track_id, ids))
                .exists(),
                select(TimeMachineMonth.user_id)  # plays that are only left in sums
                .where(
                    TimeMachineMonth.user_id == p.user_id,
                    TimeMachineMonth.sealed,
                    in_values(TimeMachineMonth.track_id, ids),
                )
                .exists(),
                select(Favorite.user_id)
                .where(
                    Favorite.user_id == p.user_id,
                    Favorite.entity_type == "track",
                    in_values(Favorite.entity_id, ids),
                )
                .exists(),
                select(UserRating.user_id)
                .where(UserRating.user_id == p.user_id, in_values(UserRating.track_id, ids))
                .exists(),
            )
        )
        .values(stale_since=utcnow(), cache_key="")
        .execution_options(synchronize_session=False)
    )


def history_deleted(db: Session, user_id: uuid.UUID) -> None:
    """Their listening history was deleted, all of it or a part: what was derived from it goes at once, in the same
    transaction, and is built again from what remains."""
    from sonara.services.blend.taste import analysis, compatibility

    db.execute(
        update(BlendTasteProfile)
        .where(BlendTasteProfile.user_id == user_id)
        .values(data={}, cache_key="", status="building", confidence=0, plays=0, built_at=None, error=None,
                stale_since=utcnow())
        .execution_options(synchronize_session=False)
    )  # fmt: skip
    compatibility.forget_shared(db, user_id)
    analysis.forget(db, user_id=user_id)
    ensure(db, [user_id])


def drop_unused(db: Session, user_id: uuid.UUID) -> int:
    """Delete the person's profiles no membership reads anymore (they left, or turned switches off). Returns how
    many."""
    db.flush()
    used = variants_in_use(db, [user_id])[user_id]
    gone = [r.id for (_, v), r in _rows(db, [user_id]).items() if v not in used]
    if gone:
        db.execute(delete(BlendTasteProfile).where(BlendTasteProfile.id.in_(gone)))
    return len(gone)


def from_guest(db: Session, guest: BlendGuest) -> TasteProfile:
    """A guest's taste from what they entered (``document.GuestInput`` in ``guest.taste``): everything in ``chosen``,
    ``affinities`` (likes and ratings) and ``likes``/``dislikes``; basis ``chosen``. Called by the gate, which applies the
    guest's switches like anyone's."""
    from sonara.services.blend.taste import guest as guests

    return guests.profile(db, guest.taste or {})


def own_row(db: Session, user: User) -> BlendTasteProfile | None:
    """The row of the person's own full profile (every play that isn't private)."""
    return db.scalar(
        select(BlendTasteProfile)
        .where(
            BlendTasteProfile.user_id == user.id,
            BlendTasteProfile.since.is_(None),
            BlendTasteProfile.with_private.is_(False),
        )
        .execution_options(populate_existing=True)
    )


def own(db: Session, user: User) -> TasteProfile | None:
    """The person's own full profile, for ``GET /blends/taste`` only (None: not built yet)."""
    row = own_row(db, user)
    if row is None or not row.data:
        return None
    try:
        return TasteProfile.from_json(row.data)
    except (ValueError, KeyError, TypeError):
        return None  # an older shape: built again


def rebuild_own(db: Session, user: User) -> BlendJob:
    """Build the person's profiles again now, the full one for them to look at included. Returns the job."""
    return _queue.ask(db, "profile", job_key(user.id), params={"own": True, "force": True}, user_id=user.id,
                      origin="user", actor_id=user.id, priority=10)  # fmt: skip


# --- the job --------------------------------------------------------------------------------------------------------


@jobs.handler("profile")
def run(ctx: jobs.JobContext) -> dict[str, Any]:
    """Build what is missing or out of date of one person's profiles, tell the Blends whose participant's taste moved, and
    have their similarity compared again."""
    from sonara.services.timemachine import aggregates
    from sonara.services.timemachine import config as tm_config

    db, user_id = ctx.db, ctx.user.id
    if not ctx.user.is_active:
        return {"built": 0}
    if tm_config.enabled(db):
        aggregates.ensure_state(
            db, ctx.user
        )  # what opening Time Machine does: older plays are counted from now on
    built = 0
    force = bool(ctx.params.get("force"))
    for _ in range(ROUNDS):
        done, told = _round(ctx, user_id, force=force)
        built, force = built + done, False
        if done:
            _after(db, user_id, told)
        db.commit()  # (other jobs' rows are let go before this one's is locked)
        if not _queue.asked_again(ctx):
            break
    return {"built": built}


def asked_modules(db: Session, user: User) -> builder.Given:
    """What the modules a person turned on for themselves know about their taste. One that fails doesn't count, and nothing
    says so where others can see it: it would tell them which module someone uses."""
    from sonara.services.blend import extensions

    return builder.from_modules(extensions.for_person(db, user))


def _round(ctx: jobs.JobContext, user_id: uuid.UUID, *, force: bool) -> tuple[int, set[uuid.UUID]]:
    """Build everything that is out of date now: how many profiles, and the Blends to tell because a taste moved.
    The account is read anew (``ctx.user``) after every checkpoint: it may have been deleted or changed."""
    db = ctx.db
    told: set[uuid.UUID] = set()
    built = 0
    ctx.checkpoint(step="profile")
    given = asked_modules(db, ctx.user)  # (nothing is uncommitted or locked here: a module may take its time)
    wanted = set(variants_in_use(db, [user_id])[user_id])
    if ctx.params.get("own"):
        wanted.add(_PLAIN)
    old = _out_of_date(db, ctx.user, wanted, everything=force, given=mark_of(given))
    for v in sorted(old, key=lambda v: (v[0] or date.min, v[1])):
        moved_far = _build_one(ctx, user_id, v, given)
        if moved_far is None:
            continue
        built += 1
        if moved_far:
            told |= _blends_reading(db, user_id, v)
        ctx.checkpoint(built=built)
    used = variants_in_use(db, [user_id])[user_id]
    for (_, v), row in _rows(db, [user_id]).items():
        if (
            v not in used and v != _PLAIN
        ):  # (the full one may be theirs to look at: it goes with the hourly step)
            db.delete(row)
    ctx.checkpoint()  # the rows are free before any Blend is locked
    return built, told


def _out_of_date(
    db: Session, user: User, wanted: set[Variant], *, everything: bool, given: str = ""
) -> list[Variant]:
    """Which variants to build. One that was only marked stale and rests on the same as before is fine again."""
    now = utcnow()
    rows = _rows(db, [user.id])
    marks = _marks(db, user)
    out = []
    for v in wanted:
        row = rows.get((user.id, v))
        if everything or row is None or not row.data:
            out.append(v)
            continue
        key = cache_key(db, user, *v, marks=marks, now=now, given=given)
        if row.status == "ready" and row.algorithm_version == ALGORITHM and row.cache_key == key:
            row.stale_since = None
        elif stale(row) or _needs(row, key, now):
            out.append(v)
    db.flush()
    return out


def _lock_row(db: Session, user_id: uuid.UUID, v: Variant) -> BlendTasteProfile | None:
    return db.scalar(
        select(BlendTasteProfile)
        .where(
            BlendTasteProfile.user_id == user_id,
            BlendTasteProfile.since.is_not_distinct_from(v[0]),
            BlendTasteProfile.with_private.is_(v[1]),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def _build_one(ctx: jobs.JobContext, user_id: uuid.UUID, v: Variant, given: builder.Given) -> bool | None:
    """Build and store one variant. Returns whether the taste moved far from what Blends were told last, or None when
    nothing was stored (the row went away meanwhile)."""
    db = ctx.db
    for _ in range(ATTEMPTS):
        started = utcnow()
        token = f"building:{uuid.uuid4().hex}"
        row = _lock_row(db, user_id, v)
        if row is None:
            row = BlendTasteProfile(user_id=user_id, since=v[0], with_private=v[1], stale_since=started)
            db.add(row)
        row.cache_key, row.error = token, None
        if not row.data:
            row.status = "building"
        ctx.checkpoint()
        user = ctx.user
        try:
            with ctx.as_person(user):
                key = cache_key(db, user, *v, given=mark_of(given))
                profile = builder.build(db, user, since=v[0], with_private=v[1], given=given)
        except Exception as exc:
            db.rollback()
            _failed(db, user_id, v, token, exc)
            raise
        row = _lock_row(db, user_id, v)
        if row is None:
            return None  # they left, or turned it off
        if row.cache_key != token:
            ctx.checkpoint()  # listening was deleted while this read it: what was read must not be kept
            continue
        before = row.data or {}
        data = profile.to_json()
        far = moved(before.get(ANCHOR), profile) > SIGNIFICANT
        data[ANCHOR] = _anchor(profile) if far or not before.get(ANCHOR) else before[ANCHOR]
        data[GIVEN] = mark_of(given)
        row.data, row.cache_key, row.status, row.error = data, key, "ready", None
        row.confidence, row.plays = profile.confidence, profile.basis.plays or 0
        row.algorithm_version, row.built_at = ALGORITHM, utcnow()
        if row.stale_since is not None and row.stale_since <= started:
            row.stale_since = None  # (else something changed while it was built: the next round looks again)
        db.flush()
        return far
    return ctx.wait("history", retry_in=timedelta(minutes=2))  # it keeps changing: an import is running


def _failed(db: Session, user_id: uuid.UUID, v: Variant, token: str, exc: Exception) -> None:
    """The old document stays; nobody waits for this one for an hour. The log has the details, the row only the kind."""
    logger.exception("a taste profile could not be built")
    row = _lock_row(db, user_id, v)
    if row is not None and row.cache_key == token:
        row.status, row.error, row.cache_key, row.stale_since = "failed", type(exc).__name__, "", utcnow()
    db.commit()


# --- what follows from a new profile --------------------------------------------------------------------------------


def _anchor(profile: TasteProfile) -> dict[str, dict[str, float]]:
    out = {}
    for dimension, top in _ANCHORED.items():
        shares = profile.blended(dimension)
        out[dimension] = {k: round(shares[k], 4) for k in list(shares)[:top]}
    return out


def moved(anchor: dict[str, dict[str, float]] | None, profile: TasteProfile) -> float:
    """How far a taste is from what Blends were told last: 0 the same, 1 nothing in common. The first profile (or the
    first after a deletion) counts as far; what only one of the two says anything about isn't compared."""
    from sonara.services.timemachine.analytics import jensen_shannon

    if not anchor:
        return 0.0 if profile.empty else 1.0
    now = _anchor(profile)
    found = [jensen_shannon(anchor[d], now[d]) for d in _ANCHORED if anchor.get(d) and now[d]]
    if found:
        return sum(found) / len(found)
    return 1.0 if any(now.values()) or any(anchor.values()) else 0.0


def _blends_reading(db: Session, user_id: uuid.UUID, v: Variant) -> set[uuid.UUID]:
    """The open Blends where the person takes part with this variant."""
    from sonara.services.blend.taste.gate import variant

    rows = db.scalars(
        select(BlendMember)
        .join(Blend, Blend.id == BlendMember.blend_id)
        .where(BlendMember.user_id == user_id, BlendMember.status == "active", BlendMember.role != "viewer",
               BlendMember.consented_at.is_not(None), Blend.status.in_(jobs.OPEN_BLEND))
    ).all()  # fmt: skip
    return {
        m.blend_id for m in rows if config.Sharing.read(m.sharing).contributes and variant(m) == (user_id, *v)
    }


def _after(db: Session, user_id: uuid.UUID, told: set[uuid.UUID]) -> None:
    """New profiles: playlists made from the old ones are out of date where the taste moved far, and every Blend the person
    takes part in compares its people again."""
    from sonara.services.blend import service
    from sonara.services.blend.taste import compatibility

    if told:
        made = db.scalars(select(Blend.id).where(Blend.id.in_(told), Blend.last_generated_at.is_not(None)))
        service.mark_dirty(db, list(made), "taste")
    ids = db.scalars(
        select(BlendMember.blend_id)
        .join(Blend, Blend.id == BlendMember.blend_id)
        .where(BlendMember.user_id == user_id, BlendMember.status == "active", BlendMember.role != "viewer",
               Blend.status.in_(jobs.OPEN_BLEND))
        .order_by(BlendMember.blend_id)
    ).all()  # fmt: skip
    for blend_id in ids:
        compatibility.request(db, blend_id)


# --- the hourly steps -----------------------------------------------------------------------------------------------


def refresh(db: Session, now: datetime) -> int:
    """Queue a ``profile`` job for everyone who takes part in an open Blend and whose profile isn't what it would be now.
    In a server with more people than one step handles, each hour takes others."""
    hour = now.strftime("%Y%m%d%H")
    everyone = (
        select(BlendMember.user_id)
        .join(Blend, Blend.id == BlendMember.blend_id)
        .join(User, User.id == BlendMember.user_id)
        .where(BlendMember.status == "active", BlendMember.role != "viewer", Blend.status.in_(jobs.OPEN_BLEND),
               User.is_active.is_(True))
        .distinct()
        .subquery()
    )  # fmt: skip
    ids = list(
        db.scalars(
            select(everyone.c.user_id)
            .order_by(func.md5(func.concat(everyone.c.user_id, hour)))
            .limit(PEOPLE_PER_STEP)
        )
    )
    wanted = variants_in_use(db, ids)
    rows = _rows(db, ids)
    queued = 0
    for user_id in ids:
        user = db.get(User, user_id)
        if user is None or not wanted[user_id] or jobs.active(db, job_key(user_id)) is not None:
            continue
        marks = _marks(db, user)
        needed = False
        for v in wanted[user_id]:
            row = rows.get((user_id, v))
            if _gave_up(row, now):
                continue
            key = cache_key(db, user, *v, marks=marks, now=now, given=_given(row))
            if row is None or not row.data or _needs(row, key, now):
                needed = True
                if row is not None and row.stale_since is None:
                    row.stale_since = now
            elif row.stale_since is not None and row.cache_key == key:
                row.stale_since = None
        if needed:
            jobs.create_or_get(db, "profile", user_id=user_id, job_key=job_key(user_id))
            queued += 1
    db.flush()
    return queued


def prune(db: Session, now: datetime) -> int:
    """Delete profiles no Blend reads: at once, and the full one a person built to look at after a day."""
    ids = list(db.scalars(select(BlendTasteProfile.user_id).distinct()))
    wanted = variants_in_use(db, ids)
    gone = [
        row.id
        for (user_id, v), row in _rows(db, ids).items()
        if v not in wanted[user_id]
        and (v != _PLAIN or (row.built_at or row.stale_since or now) < now - OWN_KEPT)
        and jobs.active(db, job_key(user_id)) is None
    ]
    if gone:
        db.execute(delete(BlendTasteProfile).where(BlendTasteProfile.id.in_(gone)))
    return len(gone)
