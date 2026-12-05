"""Announcing releases (moved out of ``refresh.py`` in Phase 37 so release intelligence and the refresh pass can
change apart; ``refresh`` re-exports every name, so existing imports keep working).

* :func:`announce_releases`: the §51.24 flow for an artist's new release groups (identity, eligibility and exclusions
  per monitor, tracklist, notification, requirements and acquisition behaviour);
* :func:`eligible`: why a release isn't for a monitor;
* :func:`_notify_people`: one notification per person monitoring something;
* :func:`_release_day`: requirements left out because their release wasn't out yet come back on release day;
* :func:`stored_new_releases`: Discover's "New Releases From Artists You Follow" from stored catalog rows.

Days come from Sonara Watch's clock (``services/watch/clock.py``): shared transitions and shared group keys use UTC
(decisions 7). Release intelligence (Sonara Watch's lifecycle, precision and change events) builds on this module.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Artist,
    Collection,
    CollectionRequirement,
    FollowedArtist,
    ReleaseEdition,
    ReleaseEditionTrack,
    ReleaseGroup,
)
from sonara.services.collections import events, history
from sonara.services.collections.base import settings
from sonara.services.settings import CollectionSettings
from sonara.services.watch import clock

if TYPE_CHECKING:
    from sonara.services.collections.refresh import Monitor


def _notify_people(db: Session, monitors: list[Monitor], event: str, title: str, body: str, *,
                   data: dict[str, Any], group_key: str) -> int:  # fmt: skip
    from sonara.services.collections import digest, monitoring

    sent = 0
    seen: set[uuid.UUID] = set()
    for m in monitors:
        if m.user is None or m.user.id in seen:
            continue
        seen.add(m.user.id)
        if m.follow is not None and not m.follow.notify:
            continue
        if m.follow is None and m.collection is not None and not monitoring.effective_for_collection(
                db, m.collection)["notify"].value:  # fmt: skip
            continue
        if digest.notify(db, m.user.id, event, title, body, data=data, group_key=group_key):
            sent += 1
    return sent


def eligible(db: Session, group: ReleaseGroup, m: Monitor, cfg: CollectionSettings) -> str | None:
    """Why a release isn't for this monitor (None: it is): the release types, the mode (existing or future by the
    day monitoring began, studio albums) and the exclusion rules."""
    from sonara.services.collections import exclusions, monitoring
    from sonara.services.collections.refresh import _group_item, release_type_fits

    if m.follow is not None and m.user is not None:
        eff = monitoring.effective_for_follow(db, m.user, m.follow, cfg=cfg)
        started = m.follow.monitoring_started_at
    elif m.collection is not None:
        eff = monitoring.effective_for_collection(db, m.collection, cfg=cfg)
        started = m.collection.created_at
    else:
        return "no_monitor"
    if not release_type_fits(group.primary_type, group.secondary_types, eff["release_types"].value):
        return "release_type"
    item = _group_item(group)
    mode = {"started": started.date().isoformat() if started else None, "existing": bool(eff["existing"].value),
            "future": bool(eff["future"].value), "studio": eff["mode"].value == "studio", "bonus": True,
            "alternatives": True, "videos": True}  # fmt: skip
    reason = exclusions.mode_reason(item, mode)
    if reason and reason != "mode:not_released_yet":
        return reason
    if m.collection is not None:
        rules, ctx = exclusions._rules_for(db, m.collection)
        reason = exclusions.reason_for(item, rules, ctx)
        if reason:
            return reason
    return None


def announce_releases(db: Session, artist_id: uuid.UUID, groups: list[ReleaseGroup], *, provider: str | None,
                      budget: Any, result: dict[str, Any]) -> None:  # fmt: skip
    """The 51.24 flow for an artist's new release groups: verify the identity, check each monitor's eligibility and
    exclusions, create requirements (the tracklist first, within the budget), notify and apply acquisition."""
    from sonara.services.collections.refresh import (
        REBUILDS_PER_RUN,
        _fetch_tracklist,
        _main_edition,
        artist_monitors,
        is_upcoming,
        rebuild,
    )

    cfg = settings(db)
    artist = db.get(Artist, artist_id)
    monitors = artist_monitors(db, artist_id)
    today = clock.today_utc().isoformat()
    touched: dict[uuid.UUID, Collection] = {}
    for group in groups:
        # 1. identity: the release came from this artist's catalog identity and names itself
        if not group.title or (
            group.artist_id not in (None, artist_id)
            and not (
                artist and artist.musicbrainz_id and group.musicbrainz_artist_id == artist.musicbrainz_id
            )
        ):
            result["skipped"] += 1
            continue
        upcoming = is_upcoming(group.first_release_date, today)
        result["upcoming" if upcoming else "new_releases"] += 1
        name = artist.name if artist else (group.artist_name or "")
        events.emit(db, "release.discovered", None, {
            "release_group_id": str(group.id), "title": group.title, "artist_id": str(artist_id), "artist": name,
            "release_type": group.primary_type, "release_date": group.first_release_date, "upcoming": upcoming,
            "provider": provider})  # fmt: skip
        wanted = []
        for m in monitors:
            # 2-3. eligibility and exclusions, per monitor
            why = eligible(db, group, m, cfg)
            if why is not None:
                result["ineligible"] += 1
                continue
            wanted.append(m)
            if m.user is not None:
                history.record(db, m.collection, "release_discovered", user_id=m.user.id,
                               verified=group.musicbrainz_release_group_id is not None,
                               details={"release_group_id": str(group.id), "title": group.title, "artist": name,
                                        "artist_id": str(artist_id), "release_date": group.first_release_date,
                                        "upcoming": upcoming})  # fmt: skip
            if m.collection is not None and not upcoming:
                touched[m.collection.id] = m.collection
        if not wanted:
            continue
        # 4. the tracklist, so requirements are exact (announced releases stay placeholders)
        if not upcoming:
            _fetch_tracklist(db, _main_edition(db, group), budget, result)
        # 5. notify
        kind = (group.primary_type or "release").replace("_", " ")
        when = f", {group.first_release_date}" if group.first_release_date else ""
        result["notified"] += _notify_people(
            db, wanted, "upcoming_release" if upcoming else "new_release",
            f"{name} announced {group.title}" if upcoming else f"New release from {name}",
            f"{group.title} ({kind}{when})" + (". It isn't available yet." if upcoming else "."),
            data={"artist_id": str(artist_id), "release_group_id": str(group.id), "upcoming": upcoming,
                  **({"collection_id": str(wanted[0].collection.id)} if wanted[0].collection is not None else {})},
            group_key=f"collections-release:{artist_id}:{today}")  # fmt: skip
    # 4 and 6. requirements, then the acquisition mode, once per collection
    for collection in list(touched.values())[:REBUILDS_PER_RUN]:
        rebuild(db, collection, result)
        events.publish(db, collection, "collection.updated", {"change": "stats"})


def _release_day(db: Session, result: dict[str, Any]) -> None:
    """Requirements left out because their release wasn't out yet come back on release day."""
    from sonara.services.collections import exclusions
    from sonara.services.collections.refresh import RELEASE_DAY_PER_RUN, rebuild

    today = clock.today_utc().isoformat()
    released = func.coalesce(ReleaseEdition.release_date, ReleaseGroup.first_release_date)
    ids = list(db.scalars(select(CollectionRequirement.collection_id).join(
        ReleaseEdition, ReleaseEdition.id == CollectionRequirement.edition_id).outerjoin(
        ReleaseGroup, ReleaseGroup.id == ReleaseEdition.release_group_id).where(
        CollectionRequirement.exclusion_reason == "mode:not_released_yet", released <= today,
        func.length(released) >= 4).distinct().limit(RELEASE_DAY_PER_RUN)))  # fmt: skip
    for collection in db.scalars(select(Collection).where(Collection.id.in_(ids))) if ids else []:
        if exclusions.evaluate(db, collection):
            result["release_day"] += 1
            rebuild(db, collection, result)


def stored_new_releases(db: Session, follows: Iterable[FollowedArtist], *, days: int,
                        per_release: int = 3) -> list[tuple[FollowedArtist, Any]]:  # fmt: skip
    """Tracks of releases of the followed artists dated in the last ``days`` days, from stored catalog rows (a few
    per release, in tracklist order), as Discover's external tracks."""
    from sonara.models import ExternalRecordingIdentifier
    from sonara.providers.catalog.base import ExternalTrack
    from sonara.services.collections.refresh import _main_edition

    by_artist = {f.artist_id: f for f in follows if f.artist_id is not None}
    if not by_artist:
        return []
    today = clock.today_utc()
    since = (today - timedelta(days=days)).isoformat()
    groups = list(db.scalars(select(ReleaseGroup).where(
        ReleaseGroup.artist_id.in_(list(by_artist)), func.length(ReleaseGroup.first_release_date) == 10,
        ReleaseGroup.first_release_date >= since, ReleaseGroup.first_release_date <= today.isoformat(),
    ).order_by(ReleaseGroup.first_release_date.desc()).limit(50)))  # fmt: skip
    out: list[tuple[FollowedArtist, Any]] = []
    for group in groups:
        follow = by_artist[group.artist_id]  # type: ignore[index]
        edition = _main_edition(db, group)
        if edition is None:
            continue
        slots = db.scalars(select(ReleaseEditionTrack).where(ReleaseEditionTrack.edition_id == edition.id,
                                                             ReleaseEditionTrack.media_kind == "audio")
                           .order_by(ReleaseEditionTrack.disc_number, ReleaseEditionTrack.position).limit(per_release))  # fmt: skip
        for slot in slots:
            provider, ident, url = None, None, None
            if slot.external_recording_id is not None:
                known = db.scalar(select(ExternalRecordingIdentifier).where(
                    ExternalRecordingIdentifier.recording_id == slot.external_recording_id).limit(1))  # fmt: skip
                if known is not None:
                    provider, ident, url = known.provider, known.external_id, known.url
            if ident is None and slot.musicbrainz_recording_id is not None:
                provider, ident = "musicbrainz", str(slot.musicbrainz_recording_id)
            if ident is None or provider is None:
                continue
            out.append((follow, ExternalTrack(
                provider=provider, id=ident, title=slot.title, artists=[slot.artist_name or group.artist_name or follow.name],
                album=group.title, duration_ms=slot.length_ms, isrc=slot.isrc, release_year=group.first_release_year,
                url=url, artwork_url=edition.artwork_url, disc_number=slot.disc_number, position=slot.position,
                musicbrainz_recording_id=str(slot.musicbrainz_recording_id) if slot.musicbrainz_recording_id else None)))  # fmt: skip
    return out


__all__ = ["_notify_people", "_release_day", "announce_releases", "eligible", "stored_new_releases"]
