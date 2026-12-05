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

Phase 37 (WR): a release new to Sonara is announced by what its date says (precision-aware, ``watch/lifecycle``):

* still to come → "X announced T" (an ``addition`` change event, ``is_new_release``);
* out in the last :data:`NEW_RELEASE_DAYS` → "New release from X" (the same);
* out for longer → a *newly discovered older release* (WC33): no "New release" notification and no
  ``release.discovered``; an ``addition`` change event with ``is_new_release`` false and history
  ``older_release_discovered``, so it shows in catalog changes, the activity log and the Discovery Inbox;
* undated → recorded (history ``release_discovered``, a change event), never called new.

Notifications go through Sonara Watch's ``notify.send`` (kind ``release_announced``, category ``watch``); new editions
of a monitored release keep Collections' notification (``refresh.refresh_group_reference``). Requirements are rebuilt for at most ``refresh.REBUILDS_PER_RUN``
collections per call; the others are listed in ``result["rebuild_deferred"]`` for the next pass (WC7).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, func, or_, select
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

NEW_RELEASE_DAYS = 30  # out longer than this when first seen: a newly discovered older release, not a new one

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


def classify(db: Session, group: ReleaseGroup) -> str:
    """What a release new to Sonara is, by its date (precision-aware, the release's own day through the clock seam):
    ``upcoming``, ``new`` (out in the last :data:`NEW_RELEASE_DAYS`), ``older`` (out for longer, or cancelled or
    withdrawn) or ``undated``."""
    from sonara.services.watch import lifecycle

    state, _ = lifecycle.derive(db, group, sticky=False)
    if state in ("cancelled", "withdrawn"):
        return "older"
    if not group.first_release_date or lifecycle.period(group.first_release_date) is None:
        return "undated"
    if state in lifecycle.UPCOMING:
        return "upcoming"
    return (
        "new"
        if lifecycle.recent(group.first_release_date, clock.release_today(group), days=NEW_RELEASE_DAYS)
        else "older"
    )


def _record_addition(db: Session, group: ReleaseGroup, kind: str, provider: str | None) -> None:
    """The shared change event of a release new to Sonara (once however many monitors) and ``watch.catalog_changed``."""
    from sonara.services.watch import changes
    from sonara.services.watch import events as watch_events

    fresh = kind in ("upcoming", "new")
    event_id = changes.record(
        db, change_type="addition", subject_kind="release_group", key=changes.dedupe_key("addition", "release_group", group.id),
        title=group.title, provider=provider, confidence=group.date_confidence, is_new_release=fresh,
        artist_id=group.artist_id, musicbrainz_artist_id=group.musicbrainz_artist_id, release_group_id=group.id,
        source_kind="release_group" if group.musicbrainz_release_group_id else None,
        source_id=str(group.musicbrainz_release_group_id) if group.musicbrainz_release_group_id else None,
        details={"date": group.first_release_date, "date_precision": group.date_precision, "kind": kind,
                 **({"date_unknown": True} if kind == "undated" else {})},
    )  # fmt: skip
    if event_id is not None:
        watch_events.emit_system(db, "watch.catalog_changed", {
            "change_event_id": event_id, "change_type": "addition", "subject_kind": "release_group", "field": None,
            "release_group_id": group.id, "edition_id": None, "artist_id": group.artist_id,
            "musicbrainz_artist_id": group.musicbrainz_artist_id, "provider": provider,
            "confidence": group.date_confidence, "is_new_release": fresh})  # fmt: skip


def profile_action(db: Session, m: Monitor, group: ReleaseGroup, kind: str) -> str | None:
    """What the monitor's monitoring profile says to do with this newly found release (Sonara Watch's per-type
    ``actions`` map, §53.3: ``auto``, ``ask``, ``wishlist``, ``notify`` or ``ignore``, already lowered to what the
    effective acquisition mode and the administrator's limits allow), or None when no level of the monitor's profile
    chain has an actions map: then Collections' own behaviour applies (notify, and the collection's acquisition
    mode). ``kind`` is :func:`classify`'s; an older release uses the ``older_release`` action when one is set."""
    from sonara.services.watch import profiles

    if m.user is None or (m.follow is None and m.collection is None):
        return None
    resolved = profiles.resolve(db, m.user, follow=m.follow, collection=m.collection)
    actions = resolved.get("actions")
    if actions is None or not actions.value:
        return None
    word = profiles.release_word(group.primary_type, list(group.secondary_types or []))
    if kind == "older" and "older_release" in actions.value:
        word = "older_release"
    return str(profiles.action_for(resolved, word))


def _announce(db: Session, monitors: list[Monitor], group: ReleaseGroup, event: str, title: str, body: str, *,
              data: dict[str, Any]) -> int:  # fmt: skip
    """One notification per person monitoring (their follow's or collection's ``notify`` honoured) through Sonara
    Watch (kind ``release_announced``, variant the Collections event): its ledger sends it once per person and release
    however many providers or passes announce it, it's held for the person's Watch digest, and someone whose content
    restrictions hide the release isn't told. Returns how many were sent now."""
    from sonara.services.collections import monitoring
    from sonara.services.watch import notify
    from sonara.services.watch.types import item_key

    people = []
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
        people.append(m.user)
    sent = 0
    for user in people:
        note = notify.send(db, user, "release_announced", subject_key=item_key("rg", group.id), title=title,
                           body=body, variant=event, link=f"/watch/releases/{group.id}", data=data)  # fmt: skip
        sent += note is not None
    return sent


def announce_releases(db: Session, artist_id: uuid.UUID | None, groups: list[ReleaseGroup], *, provider: str | None,
                      budget: Any, result: dict[str, Any]) -> None:  # fmt: skip
    """The 51.24 flow for an artist's new release groups: verify the identity, check each monitor's eligibility and
    exclusions, create requirements (the tracklist first, within the budget), notify and apply acquisition. Releases
    out for longer than :data:`NEW_RELEASE_DAYS` are newly discovered older releases, never "new" (WC33)."""
    from sonara.services.collections.refresh import (
        REBUILDS_PER_RUN,
        _fetch_tracklist,
        _main_edition,
        artist_monitors,
        rebuild,
    )
    from sonara.services.watch import history as watch_history

    cfg = settings(db)
    # an artist outside the library comes with artist_id None (its monitors are found through the reference)
    artist = db.get(Artist, artist_id) if artist_id is not None else None
    monitors = artist_monitors(db, artist_id)
    shown_id = str(artist_id) if artist_id is not None else None
    followed_name = next((m.follow.name for m in monitors if m.follow is not None and m.follow.name), "")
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
        kind = classify(db, group)
        upcoming = kind == "upcoming"
        if kind in ("older", "undated"):  # counted apart: neither is a new release
            counter = "older_releases" if kind == "older" else "undated_releases"
            result[counter] = result.get(counter, 0) + 1
        else:
            result["upcoming" if upcoming else "new_releases"] += 1
        name = artist.name if artist else (group.artist_name or followed_name)
        _record_addition(db, group, kind, provider)
        if kind != "older":
            events.emit(db, "release.discovered", None, {
                "release_group_id": str(group.id), "title": group.title, "artist_id": shown_id, "artist": name,
                "release_type": group.primary_type, "release_date": group.first_release_date, "upcoming": upcoming,
                "provider": provider})  # fmt: skip
        wanted = []
        told = []  # the monitors who are told (a profile's actions map may say ignore)
        for m in monitors:
            # 2-3. eligibility and exclusions, per monitor
            why = eligible(db, group, m, cfg)
            if why is not None:
                result["ineligible"] += 1
                continue
            wanted.append(m)
            action = profile_action(db, m, group, kind)
            if action == "ignore":
                result["ignored"] = result.get("ignored", 0) + 1
            else:
                told.append(m)
            if m.user is not None:
                details = {"release_group_id": str(group.id), "title": group.title, "artist": name,
                           "artist_id": shown_id, "release_date": group.first_release_date,
                           "upcoming": upcoming,
                           **({"action": action} if action is not None else {})}  # fmt: skip
                if kind == "older":
                    watch_history.record(db, "older_release_discovered", user_id=m.user.id, collection=m.collection,
                                         release_group_id=group.id, details=details,
                                         verified=group.musicbrainz_release_group_id is not None)  # fmt: skip
                else:
                    history.record(db, m.collection, "release_discovered", user_id=m.user.id,
                                   verified=group.musicbrainz_release_group_id is not None, details=details)  # fmt: skip
            if m.collection is not None and not upcoming:
                touched[m.collection.id] = m.collection
        if not wanted:
            continue
        # 4. the tracklist, so requirements are exact (announced releases stay placeholders)
        if not upcoming:
            _fetch_tracklist(db, _main_edition(db, group), budget, result)
        if kind not in ("upcoming", "new") or not told:
            continue  # older and undated releases aren't news: they show in catalog changes and the activity
        # 5. notify (requirements and acquisition follow the profile's action through acquire.effective_mode)
        words = (group.primary_type or "release").replace("_", " ")
        when = f", {group.first_release_date}" if group.first_release_date else ""
        result["notified"] += _announce(
            db, told, group, "upcoming_release" if upcoming else "new_release",
            f"{name} announced {group.title}" if upcoming else f"New release from {name}",
            f"{group.title} ({words}{when})" + (". It isn't available yet." if upcoming else "."),
            data={"artist_id": shown_id, "musicbrainz_artist_id": group.musicbrainz_artist_id,
                  "release_group_id": str(group.id), "upcoming": upcoming,
                  **({"collection_id": str(told[0].collection.id)} if told[0].collection is not None else {})})  # fmt: skip
    # 4 and 6. requirements, then the acquisition mode, once per collection; the rest wait for the next pass (WC7)
    pending = list(touched.values())
    for collection in pending[:REBUILDS_PER_RUN]:
        rebuild(db, collection, result)
        events.publish(db, collection, "collection.updated", {"change": "stats"})
    if len(pending) > REBUILDS_PER_RUN:
        deferred = result.setdefault("rebuild_deferred", [])
        deferred.extend(str(c.id) for c in pending[REBUILDS_PER_RUN:] if str(c.id) not in deferred)


def _release_day(db: Session, result: dict[str, Any]) -> None:
    """Release day: releases whose date passed (or whose editions changed) move on in their lifecycle (Sonara
    Watch's ``lifecycle.advance``: change events, ``watch.release_available`` …), and requirements left out because
    their release wasn't out come back once it is: a day date on its day, a month or a year once it ended (or began,
    when a provider lists the tracklist), a recording already out on an earlier release (a single, WC22) at once
    (decisions 8, WC11, WC32). Eligible means searched for on authorized sources; the date alone is never a
    source."""
    from sonara.services.collections import exclusions
    from sonara.services.collections.refresh import RELEASE_DAY_PER_RUN, rebuild
    from sonara.services.watch import lifecycle

    made = lifecycle.advance(db, limit=200)
    if made:
        result["transitions"] = result.get("transitions", 0) + len(made)
    today = clock.today_utc()
    listed = ReleaseEdition.catalog_state == "complete"
    out = or_(
        lifecycle.out_clause(ReleaseEdition.release_date, today, listed=listed),
        lifecycle.out_clause(ReleaseEdition.available_since, today, listed=listed),
        and_(ReleaseEdition.release_date.is_(None),
             lifecycle.out_clause(ReleaseGroup.first_release_date, today, listed=listed)),
        lifecycle.out_clause(ReleaseEditionTrack.available_since, today),
    )  # fmt: skip
    ids = list(db.scalars(select(CollectionRequirement.collection_id).join(
        ReleaseEdition, ReleaseEdition.id == CollectionRequirement.edition_id).outerjoin(
        ReleaseGroup, ReleaseGroup.id == ReleaseEdition.release_group_id).outerjoin(
        ReleaseEditionTrack, ReleaseEditionTrack.id == CollectionRequirement.edition_track_id).where(
        CollectionRequirement.exclusion_reason == "mode:not_released_yet", out).distinct().limit(RELEASE_DAY_PER_RUN)))  # fmt: skip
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


__all__ = [
    "NEW_RELEASE_DAYS",
    "_notify_people",
    "_release_day",
    "announce_releases",
    "classify",
    "eligible",
    "profile_action",
    "stored_new_releases",
]
