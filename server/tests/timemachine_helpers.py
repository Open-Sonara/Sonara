"""Sonara Time Machine test helpers (Phase 41). Nothing here contacts the internet; history is inserted directly.

* ``make_user(db, name, role="user", tz=None, hide_explicit=False)``: a committed person (``accounts.create_user``),
  with a preference time zone and a library restriction if asked.
* ``make_artist``, ``make_album``, ``make_track(db, title, artist=…, album=…, featured=[…], duration_ms=…,
  explicit=…)``: library rows with credits (``track_artists`` primary then featured).
* ``make_source(db, owner, name="Spotify")``: a migration source (imported events and totals point at it).
* ``make_external(db, title, artists, album=None)``: an external recording (``x:`` keys).
* ``Play`` + ``seed_events(db, user, plays)``: listening events in bulk: native or imported (``source``: a
  ``MigrationSource``, its id, or ``"imported"`` for a source that's gone), ``precision`` ``second``/``minute``/
  ``day`` (day precision stores midnight UTC of the date, as the importers do), ``played_ms=None`` for an unknown
  duration, unmatched plays with snapshots (``title``/``artist``/``album``) and/or an external recording, and what a
  play says about itself (device, client, context, ``event_id``/``continued_by``…). Commits.
* ``seed_aggregate(db, user, source, plays=…, track=…, title=…, artist=…, first_played=…, last_played=…)``: an
  imported total (``imported_play_statistics``). Commits.
* ``rebuild_now(db, user, now=None)``: build the person's rollups in this session (``aggregates.rebuild_now``).
* ``forget_rollups(db, user)``: drop the person's rollups and state (reads go raw again): compare raw and rollup
  answers with ``both_ways(db, user, read)``, which returns ``(raw, rolled)`` for ``read(db, scope)``.
* ``run_jobs_inline(dispatched)``: run the captured ``timemachine.job`` messages in-process until none are left.
* ``set_timezone(db, user, tz)``, ``set_prefs(db, user, **changes)``, ``set_settings(db, **values)``.
* ``WEST`` (America/Los_Angeles), ``EAST`` (Pacific/Auckland): time zones for day-boundary tests.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artist,
    ExternalRecording,
    ImportedPlayStatistic,
    ListeningEvent,
    ListeningHour,
    ListeningSession,
    MigrationSource,
    TimeMachineDay,
    TimeMachineDirty,
    TimeMachineMonth,
    TimeMachineState,
    Track,
    TrackArtist,
    User,
    UserPreferences,
)

WEST = "America/Los_Angeles"
EAST = "Pacific/Auckland"
PASSWORD = "time-machine-password-1"

__all__ = [
    "EAST",
    "PASSWORD",
    "WEST",
    "Play",
    "both_ways",
    "forget_rollups",
    "make_album",
    "make_artist",
    "make_external",
    "make_source",
    "make_track",
    "make_user",
    "rebuild_now",
    "run_jobs_inline",
    "seed_aggregate",
    "seed_events",
    "set_prefs",
    "set_settings",
    "set_timezone",
]


def make_user(db: Session, name: str = "listener", *, role: str = "user", tz: str | None = None,
              hide_explicit: bool = False) -> User:  # fmt: skip
    from sonara.services import accounts

    user = accounts.create_user(db, username=name, password=PASSWORD, display_name=name.title(), email=None,
                                role_codes=[role])  # fmt: skip
    if hide_explicit:
        user.restrictions = {"hide_explicit": True}
    db.flush()
    if tz is not None:
        set_timezone(db, user, tz)
    db.commit()
    return user


def set_timezone(db: Session, user: User, tz: str | None) -> None:
    prefs = db.get(UserPreferences, user.id)
    if prefs is None:
        prefs = UserPreferences(user_id=user.id)
        db.add(prefs)
    prefs.timezone = tz
    db.commit()


def set_prefs(db: Session, user: User, **changes: Any) -> None:
    """Change the person's Time Machine preferences (validated, committed)."""
    from sonara.services.timemachine import preferences

    preferences.update(db, user, changes)
    db.commit()


def set_settings(db: Session, **values: Any) -> None:
    """Change the server's ``timemachine`` settings group (validated, committed, cache forgotten)."""
    from sonara.services import settings as settings_service
    from sonara.services.settings import TimeMachineSettings
    from sonara.services.timemachine import config

    current = settings_service.get_group(db, "timemachine", TimeMachineSettings).model_dump()
    settings_service.put_group(db, "timemachine", TimeMachineSettings.model_validate({**current, **values}))
    db.commit()
    config.invalidate()


def make_artist(db: Session, name: str) -> Artist:
    """The artist called ``name`` (created when there's none: names are unique without a MusicBrainz id)."""
    existing = db.scalar(
        select(Artist).where(Artist.name_normalized == name.lower(), Artist.musicbrainz_id.is_(None))
    )
    if existing is not None:
        return existing
    row = Artist(name=name, sort_name=name, name_normalized=name.lower())
    db.add(row)
    db.flush()
    return row


def make_album(db: Session, title: str, artist: Artist | str) -> Album:
    owner = artist if isinstance(artist, Artist) else make_artist(db, artist)
    row = Album(title=title, title_normalized=title.lower(), album_artist_id=owner.id)
    db.add(row)
    db.flush()
    return row


def make_track(
    db: Session,
    title: str,
    *,
    artist: Artist | str = "Artist",
    album: Album | str | None = None,
    featured: Sequence[Artist | str] = (),
    duration_ms: int | None = 200_000,
    explicit: bool = False,
) -> Track:
    primary = artist if isinstance(artist, Artist) else make_artist(db, artist)
    record = album if isinstance(album, Album) or album is None else make_album(db, album, primary)
    track = Track(title=title, title_normalized=title.lower(), album_id=record.id if record else None,
                  duration_ms=duration_ms, explicit=explicit)  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=primary.id, role="primary", position=0))
    for n, other in enumerate(featured, start=1):
        row = other if isinstance(other, Artist) else make_artist(db, other)
        db.add(TrackArtist(track_id=track.id, artist_id=row.id, role="featured", position=n))
    db.commit()
    return track


def make_source(db: Session, owner: User, name: str = "Spotify", adapter: str = "spotify") -> MigrationSource:
    row = MigrationSource(adapter=adapter, name=name, owner_id=owner.id)
    db.add(row)
    db.commit()
    return row


def make_external(
    db: Session, title: str, artists: Sequence[str], album: str | None = None
) -> ExternalRecording:
    row = ExternalRecording(title=title, artists=list(artists), album=album, title_key=title.lower(),
                            artist_key=", ".join(artists).lower())  # fmt: skip
    db.add(row)
    db.commit()
    return row


@dataclass
class Play:
    """One listening event to insert. ``at``: an aware datetime, or a date for day precision (stored at midnight
    UTC). ``played_ms=None``: the source gave no duration (``duration_source='unknown'``, ``played_ms`` 0)."""

    at: datetime | date
    track: Track | uuid.UUID | None = None
    played_ms: int | None = 180_000
    counted: bool = True
    skipped: bool = False
    completed: bool | None = None
    precision: str = "second"
    source: MigrationSource | uuid.UUID | str | None = None  # None: native
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    external: ExternalRecording | uuid.UUID | None = None
    device_label: str | None = None
    # what a play says about itself since 1.15 (migration 0102)
    device_id: uuid.UUID | None = None
    client: str | None = None
    context_type: str | None = None
    source_kind: str | None = None
    delivered: dict[str, Any] | None = None
    wall_ms: int | None = None
    covered_ms: int | None = None
    start_position_ms: int | None = None
    detail: dict[str, Any] | None = None
    event_id: str | None = None  # client_event_id (made up when not given)
    continued_by: str | None = None  # the event_id it went on as
    duration_ms: int | None = None  # the track's length as the event knows it (default: 200 s with a track)


def _instant(at: datetime | date, precision: str) -> datetime:
    if isinstance(at, datetime):
        if at.tzinfo is None:
            raise ValueError("Play.at must be timezone-aware")
        if precision == "day":
            return datetime.combine(at.astimezone(UTC).date(), time.min, tzinfo=UTC)
        return at
    return datetime.combine(at, time.min, tzinfo=UTC)


def seed_events(db: Session, user: User, plays: Iterable[Play]) -> list[uuid.UUID]:
    """Insert ``plays`` for ``user`` (bulk; committed). Returns their ids in order."""
    rows: list[dict[str, Any]] = []
    for n, p in enumerate(plays):
        precision = "day" if isinstance(p.at, date) and not isinstance(p.at, datetime) else p.precision
        started = _instant(p.at, precision)
        track_id = p.track.id if isinstance(p.track, Track) else p.track
        ext_id = p.external.id if isinstance(p.external, ExternalRecording) else p.external
        source = p.source
        origin = None
        source_id = None
        if source is not None:
            origin = "migration"
            if isinstance(source, MigrationSource):
                source_id = source.id
            elif isinstance(source, uuid.UUID):
                source_id = source
        played = p.played_ms
        row_id = uuid.uuid4()
        rows.append({
            "id": row_id, "user_id": user.id, "track_id": track_id,
            "client_event_id": p.event_id or f"tm-{row_id.hex}-{n}",
            "started_at": started,
            "ended_at": started + timedelta(milliseconds=played) if played is not None and precision != "day" else None,
            "played_ms": played if played is not None else 0,
            "duration_ms": p.duration_ms or (200_000 if track_id else None),
            "counted": p.counted, "completed": p.completed if p.completed is not None else (p.counted and not p.skipped),
            "skipped": p.skipped, "origin": origin, "migration_source_id": source_id,
            "time_precision": None if origin is None and precision == "second" else precision,
            "duration_source": ("unknown" if played is None else "source") if origin else None,
            "device_label": p.device_label, "title_snapshot": p.title, "artist_snapshot": p.artist,
            "album_snapshot": p.album, "external_recording_id": ext_id, "device_id": p.device_id, "client": p.client,
            "context_type": p.context_type, "source_kind": p.source_kind, "delivered": p.delivered,
            "wall_ms": p.wall_ms, "covered_ms": p.covered_ms, "continued_by": p.continued_by,
            "start_position_ms": p.start_position_ms, "detail": p.detail,
        })  # fmt: skip
    for start in range(0, len(rows), 1000):
        db.execute(insert(ListeningEvent), rows[start : start + 1000])
    db.commit()
    return [r["id"] for r in rows]


def seed_aggregate(
    db: Session,
    user: User,
    source: MigrationSource,
    *,
    plays: int = 10,
    track: Track | None = None,
    title: str | None = None,
    artist: str | None = None,
    first_played: datetime | None = None,
    last_played: datetime | None = None,
    listened_ms: int | None = None,
) -> ImportedPlayStatistic:
    row = ImportedPlayStatistic(user_id=user.id, source_id=source.id, source_key=f"tm-{uuid.uuid4().hex}",
                                track_id=track.id if track else None, title_snapshot=title, artist_snapshot=artist,
                                play_count=plays, first_played_at=first_played, last_played_at=last_played,
                                listened_ms=listened_ms)  # fmt: skip
    db.add(row)
    db.commit()
    return row


def rebuild_now(db: Session, user: User, *, now: datetime | None = None) -> dict[str, Any]:
    """Build the person's rollups now, in this session (commits)."""
    from sonara.services.timemachine import aggregates

    return aggregates.rebuild_now(db, user, now=now)


def forget_rollups(db: Session, user: User) -> None:
    """Drop the person's rollups, dirty months and state: reads go raw (and the next ``scope`` starts over)."""
    for model in (
        TimeMachineDay,
        TimeMachineMonth,
        ListeningHour,
        ListeningSession,
        TimeMachineDirty,
        TimeMachineState,
    ):
        db.execute(delete(model).where(model.user_id == user.id))
    db.commit()


def both_ways[T](db: Session, user: User, read: Callable[[Session, Any], T], *, now: datetime | None = None
              ) -> tuple[T, T]:  # fmt: skip
    """``read(db, scope)`` answered from raw events only, then after a full rollup build: ``(raw, rolled)``."""
    from sonara.services.timemachine import history

    forget_rollups(db, user)
    raw = read(db, history.scope(db, user, ensure=False, now=now))
    rebuild_now(db, user, now=now)
    sc = history.scope(db, user, ensure=False, now=now)
    assert sc.complete_through is not None
    return raw, read(db, sc)


def run_jobs_inline(dispatched: list[tuple[str, dict[str, Any]]], *, limit: int = 100) -> list[str]:
    """Run the captured ``timemachine.job`` messages in this process (new ones included); returns their statuses."""
    from sonara.services.timemachine import jobs

    statuses: list[str] = []
    for _ in range(limit):
        index = next((i for i, (name, _) in enumerate(dispatched) if name == jobs.TASK), None)
        if index is None:
            return statuses
        _, kwargs = dispatched.pop(index)
        statuses.append(jobs.run(uuid.UUID(kwargs["job_id"]), worker_id="test"))
    raise AssertionError(f"more than {limit} Time Machine job runs: is a job re-enqueueing itself forever?")


run_jobs_inline.__test__ = False  # type: ignore[attr-defined]
