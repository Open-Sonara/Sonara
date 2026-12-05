"""WR: regional availability (§53.15). MusicBrainz release events (country + date per release) become
``release_availability`` rows per edition (provider ``musicbrainz``); providers that state availability per region add
theirs. Unknown is the default and never stored. Release views list the person's regions first
(:func:`preferred_regions`: a profile's ``regions`` when the profile resolved for the release sets them, then
``preferences.watch.regions``). Regions order this list only: a release's own date stays the catalog's.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from sonara.models import Collection, FollowedArtist, ReleaseAvailability, ReleaseEdition, ReleaseGroup, User
from sonara.services.watch import clock, types


@dataclass(slots=True, frozen=True)
class ReleaseEvent:
    """One region's release of an edition as a provider gives it (MusicBrainz ``release-events``)."""

    region: str  # ISO 3166-1 alpha-2, XW (worldwide), XE (Europe)
    date: str | None  # YYYY, YYYY-MM or YYYY-MM-DD


@dataclass(slots=True)
class RegionAvailability:
    """A release group's availability in one region (editions folded; the earliest date wins)."""

    region: str
    state: str  # available, unavailable, preorder, scheduled
    available_from: str | None
    providers: list[str] = field(default_factory=list)
    edition_ids: list[uuid.UUID] = field(default_factory=list)
    preferred: bool = False  # one of the person's regions


def _state(value: str | None, edition: ReleaseEdition | None, today: date) -> str:
    """``available`` once the region's date passed (a month or a year once it ended; an event without a date
    follows its edition's date), ``scheduled`` before."""
    from sonara.services.watch import lifecycle

    when = value or (edition.release_date if edition is not None else None)
    return "available" if lifecycle.date_out(when, today) else "scheduled"


def store_release_events(db: Session, edition: ReleaseEdition, events: list[ReleaseEvent], *,
                         provider: str) -> int:  # fmt: skip
    """Replace one provider's rows for ``edition`` with ``events`` (state from the date through the clock seam).
    Returns the rows written."""
    if edition.id is None:
        db.flush()
    today = clock.today_utc()
    wanted: dict[str, str | None] = {}
    for event in events:
        region = (event.region or "").strip().upper()[:8]
        if region and region not in wanted:
            wanted[region] = event.date if types.date_precision(event.date) != "unknown" else None
    existing = {row.region: row for row in db.scalars(select(ReleaseAvailability).where(
        ReleaseAvailability.edition_id == edition.id, ReleaseAvailability.provider == provider))}  # fmt: skip
    now = clock.now()
    for region, stale in existing.items():
        if region not in wanted:
            db.delete(stale)
    written = 0
    for region, when in wanted.items():
        row = existing.get(region)
        if row is None:
            row = ReleaseAvailability(
                edition_id=edition.id, provider=provider[:24], region=region, state="scheduled"
            )
            db.add(row)
        row.release_group_id = edition.release_group_id
        row.available_from = when
        row.state = _state(when, edition, today)
        row.checked_at = now
        written += 1
    db.flush()
    return written


def preferred_regions(db: Session, user: User, group: ReleaseGroup) -> list[str]:
    """The person's regions for a release, most important first: the ``regions`` of the profile resolved for it
    (``watch.profiles.resolve``: their monitor of this release, else their follow of its artist, else their defaults:
    the default monitoring profile, then their Collections defaults) when one sets them, then their Watch preferences'
    regions."""
    from sonara.services.watch import preferences, profiles

    collection = db.scalar(select(Collection).where(
        Collection.owner_id == user.id, Collection.kind == "release_group", Collection.release_group_id == group.id,
        Collection.state == "active").limit(1))  # fmt: skip
    follow = None
    if collection is None:
        who: list[Any] = []
        if group.artist_id is not None:
            who.append(FollowedArtist.artist_id == group.artist_id)
        if group.musicbrainz_artist_id is not None:
            who.append(FollowedArtist.musicbrainz_artist_id == group.musicbrainz_artist_id)
        if who:
            follow = db.scalar(select(FollowedArtist).where(FollowedArtist.user_id == user.id, or_(*who))
                               .order_by(FollowedArtist.created_at).limit(1))  # fmt: skip
    found = profiles.resolve(db, user, follow=follow, collection=collection, keys=["regions"]).get("regions")
    chosen = [str(r) for r in (found.value if found is not None else None) or []]
    mine = preferences.get(db, user).regions
    return list(dict.fromkeys([*chosen, *mine]))


def for_release(db: Session, user: User, release_group_id: uuid.UUID) -> list[RegionAvailability]:
    """A release group's availability by region, the person's regions first (:func:`preferred_regions`)."""
    from sonara.services.watch import lifecycle, releases

    group = releases.visible_group(db, user, release_group_id)
    editions = {e.id: e for e in db.scalars(select(ReleaseEdition).where(
        ReleaseEdition.release_group_id == release_group_id))}  # fmt: skip
    clauses = [
        and_(
            ReleaseAvailability.edition_id.is_(None), ReleaseAvailability.release_group_id == release_group_id
        )
    ]
    if editions:
        clauses.append(ReleaseAvailability.edition_id.in_(list(editions)))
    rows = list(db.scalars(select(ReleaseAvailability).where(or_(*clauses))))
    today = clock.today_utc()
    found: dict[str, RegionAvailability] = {}
    for row in rows:
        edition = editions.get(row.edition_id) if row.edition_id else None
        if edition is not None and edition.status in ("cancelled", "withdrawn"):
            continue
        state = row.state
        if state in ("scheduled", "available"):
            state = _state(row.available_from, edition, today)  # dates pass between refreshes
        item = found.get(row.region)
        if item is None:
            item = found[row.region] = RegionAvailability(region=row.region, state=state,
                                                          available_from=row.available_from)  # fmt: skip
        else:
            if _RANK.get(state, 0) > _RANK.get(item.state, 0):
                item.state = state
            if row.available_from and (item.available_from is None or (lifecycle.passes_on(row.available_from) or
                                       date.max) < (lifecycle.passes_on(item.available_from) or date.max)):  # fmt: skip
                item.available_from = row.available_from
        if row.provider not in item.providers:
            item.providers.append(row.provider)
        if row.edition_id is not None and row.edition_id not in item.edition_ids:
            item.edition_ids.append(row.edition_id)
    mine = preferred_regions(db, user, group)
    for item in found.values():
        item.preferred = item.region in mine

    def order(item: RegionAvailability) -> tuple[Any, ...]:
        first = (lifecycle.period(item.available_from) or (date.max, date.max))[0]
        return (0 if item.preferred else 1, mine.index(item.region) if item.preferred else 0,
                {"XW": 0, "XE": 1}.get(item.region, 2), first, item.region)  # fmt: skip

    return sorted(found.values(), key=order)


_RANK = {"available": 3, "preorder": 2, "scheduled": 1, "unavailable": 0}


__all__ = ["RegionAvailability", "ReleaseEvent", "for_release", "preferred_regions", "store_release_events"]
