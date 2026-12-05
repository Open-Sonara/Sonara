"""WE: batched detection (decisions 3). Once a day (``watch.detect``, setting ``watch.batch_detection``), ListenBrainz
``explore/fresh-releases`` (past and future, ``watch.batch_detection_days`` ≤ 90) is intersected in SQL with the
MusicBrainz artists automatically monitored, and their artist references are marked due with high priority; full
discography walks then run on a long, priority-weighted cycle. It only runs while an automatic monitor with a
MusicBrainz artist exists (:func:`wanted`), so a server that never monitors makes no request. The endpoint needs no
token (verified: ListenBrainz rate limits it per IP and caches it publicly), so the setting defaults on.

Only release groups Sonara doesn't know yet count: an artist whose fresh releases are all stored isn't marked. A
refused budget (the ListenBrainz cap, the day's total, a 429 block) defers detection to the next day; a provider
failure is counted on the Provider Status page. Nothing is announced from ListenBrainz's answer: the marked artists'
own references are refreshed (the identity check, eligibility and notifications run there).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from sonara.models import Artist, Collection, ExternalCatalogReference, FollowedArtist, ReleaseGroup
from sonara.services.watch import clock, schedule, usage
from sonara.services.watch.base import settings
from sonara.services.watch.types import RequestBudget

PROVIDER = "listenbrainz"
CHUNK = 5000  # ids per query (Postgres takes at most 65535 parameters)


@dataclass(slots=True, frozen=True)
class FreshRelease:
    """One entry of ListenBrainz's fresh releases (only what's used)."""

    release_group_mbid: uuid.UUID | None
    release_mbid: uuid.UUID | None
    artist_mbids: tuple[uuid.UUID, ...]
    title: str
    release_date: str | None  # YYYY-MM-DD


def _automatic() -> tuple[str, ...]:
    from sonara.services.collections.refresh import AUTOMATIC

    return AUTOMATIC


def wanted(db: Session) -> bool:
    """Whether batched detection has anything to look for (an automatic, unpaused monitor with a MusicBrainz artist).
    One indexed lookup."""
    follows = exists().where(FollowedArtist.monitoring.notin_(_automatic()), FollowedArtist.monitoring_paused_at.is_(None),
                             FollowedArtist.musicbrainz_artist_id.isnot(None))  # fmt: skip
    collections = exists().where(Collection.kind == "artist", Collection.state == "active",
                                 Collection.monitoring.notin_(_automatic()), Artist.id == Collection.artist_id,
                                 Artist.musicbrainz_id.isnot(None))  # fmt: skip
    return bool(db.scalar(select(follows | collections)))


def fetch_fresh_releases(budget: RequestBudget, *, days: int) -> list[FreshRelease]:
    """ListenBrainz's fresh releases within ``days`` before and after today (one budgeted request). Empty when the
    budget refuses the request (the budget says why); ``ProviderError`` when ListenBrainz fails."""
    from sonara.providers.catalog import listenbrainz

    if not budget.spend(PROVIDER, 1):
        return []
    found = listenbrainz.fresh_releases(days=days, around=clock.today_utc())
    return [FreshRelease(release_group_mbid=e.release_group_mbid, release_mbid=e.release_mbid,
                         artist_mbids=e.artist_mbids, title=e.title, release_date=e.release_date) for e in found]  # fmt: skip


def _chunks(values: Iterable[Any]) -> Iterator[list[Any]]:
    batch: list[Any] = []
    for value in values:
        batch.append(value)
        if len(batch) >= CHUNK:
            yield batch
            batch = []
    if batch:
        yield batch


def new_artists(db: Session, found: list[FreshRelease]) -> set[str]:
    """MusicBrainz artists (as strings) with a fresh release group Sonara doesn't know yet."""
    groups = {r.release_group_mbid for r in found if r.release_group_mbid is not None}
    known: set[uuid.UUID] = set()
    for batch in _chunks(sorted(groups, key=str)):
        known |= set(db.scalars(select(ReleaseGroup.musicbrainz_release_group_id).where(
            ReleaseGroup.musicbrainz_release_group_id.in_(batch))))  # fmt: skip
    return {str(a) for r in found if r.release_group_mbid is None or r.release_group_mbid not in known
            for a in r.artist_mbids}  # fmt: skip


def run(db: Session) -> dict[str, Any]:
    """``watch.detect``: fetch, intersect with monitored MusicBrainz artists, mark their references due (priority
    raised). Returns counts (``fetched``, ``matched``, ``marked``)."""
    from sonara.providers.catalog.base import ProviderError
    from sonara.services.collections import refresh
    from sonara.services.providers import disabled

    cfg = settings(db)
    if not cfg.batch_detection:
        return {"skipped": "batch_detection_off"}
    if not wanted(db):
        return {"skipped": "nothing_to_do"}
    if PROVIDER in disabled(db):
        return {"skipped": "provider_disabled"}
    spent = schedule.pass_budget(db)
    result: dict[str, Any] = {"fetched": 0, "matched": 0, "marked": 0}
    try:
        found = fetch_fresh_releases(spent, days=cfg.batch_detection_days)
    except ProviderError as exc:
        schedule.note_failure(db, spent, PROVIDER, str(exc))
        usage.rollup(db)
        return {**result, "failed": 1}
    if spent.refused:
        schedule.quota_reached(db, spent, deferred=1)
        usage.rollup(db)
        return {**result, "deferred": 1}
    result["fetched"] = len(found)
    artists = new_artists(db, found)
    if artists:
        refresh.ensure_identity_references(db, musicbrainz_ids=artists)
    now = clock.now()
    for batch in _chunks(sorted(artists)):
        refs = db.scalars(select(ExternalCatalogReference).where(
            ExternalCatalogReference.provider == "musicbrainz", ExternalCatalogReference.kind == "artist",
            ExternalCatalogReference.external_id.in_(batch), refresh.monitored_clause(automatic=True),
        ).with_for_update(skip_locked=True))  # fmt: skip
        for ref in refs:
            result["matched"] += 1
            changed = False
            if ref.next_refresh_at is None or ref.next_refresh_at > now:
                ref.next_refresh_at, changed = now, True
            if (ref.priority or 0) < schedule.DETECTED:
                ref.priority, changed = schedule.DETECTED, True
            if changed:
                ref.details = {**(ref.details or {}), "detected_at": now.isoformat()}
                result["marked"] += 1
    db.flush()
    usage.rollup(db)
    return result


__all__ = ["FreshRelease", "fetch_fresh_releases", "new_artists", "run", "wanted"]
