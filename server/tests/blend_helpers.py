"""Sonara Blend test helpers (Phase 42). Nothing here contacts the internet; rows are inserted directly and committed.

**People and music** (people, artists, albums, plays and imports come from ``timemachine_helpers`` and are re-exported)

* ``make_user(db, "ana", role="user"|"restricted", tz=…, hide_explicit=False)``, ``make_external``, ``make_source``,
  ``Play`` + ``seed_events(db, user, plays)`` (native, imported, day precision), ``rebuild_now(db, user)`` (rollups).
* ``song(db, title, artist=…, genres=[…], year=…, versions=[…], moods=[…], languages=[…], bpm=…, energy=…,
  danceability=…, camelot=…, explicit=…, work=…, file=True, remote=False)``: a library track with what taste reads.
* ``genre(db, name, parent=None)``, ``work(db, title, *tracks)`` (a composition with confirmed recordings),
  ``like(db, user, track|album|artist…)``, ``rate(db, user, track, 5)``.
* ``plays(db, user, track, n, days_ago=3, every=1)``: n counted plays, the last ``days_ago`` days ago.
* ``private_session(db, user, start, end)``: a window of private listening (``private_sessions``).

**Blends**

* ``make_blend(db, owner, *people, type_="group", settings=…, sharing=…)``: a Blend with everyone in it.
* ``join(db, blend, user, role="participant", sharing={…}, anonymous=False, history_from=None, weight=None)``: a
  membership with consent, without signals (``members.join`` is the real way). ``sharing`` changes the defaults: only
  what differs. ``guest(db, blend, "Gwen", taste=GuestInput(…))``: a guest member (``guest_taste(monkeypatch)`` gives
  guests a profile until ``taste.from_guest`` is built).
* ``member(db, blend, user)``, ``share(db, blend, user, history=False)`` (turn switches on or off, no signals),
  ``leave(db, blend, user)`` (``members.erase``), ``deactivate(db, user)``.
* ``keep(db, blend, user, [track, …])``: that person's kept playlist (kind ``blend``) with these tracks.
* ``snapshot(db, blend, [entry(track, "member_favorite", members=[m], …), …], current=True)``.
* ``set_settings(db, max_tracks=50)`` (server group ``blend``), ``set_preferences(db, user, …)``.

**Taste**

* ``make_profile(tracks={track: 0.9}, artists={artist: 3}, genres={…}, plays=400, …)``: a ``TasteProfile`` without any
  history; ``store_profile(db, user, profile, since=None, with_private=False, stale=False)`` puts it where the gate reads.

**What happened**

* ``run_jobs_inline(dispatched)``: run the queued Blend jobs in-process until none are left; their statuses.
* ``with recorded_signals() as seen:`` … ``seen.names``, ``seen.of("generated")``.
* ``with recorded_events(monkeypatch) as seen:`` realtime events ``seen.realtime`` [(user ids, type, payload)] and hook
  events ``seen.hooks`` [(name, payload, user id)].
* ``foundation_only(monkeypatch)``: only the foundation's signal handlers and tick steps run. For tests that compare
  everything that was sent or queued: they must not change when another area adds a handler.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioFeatures,
    AudioFile,
    Blend,
    BlendEntry,
    BlendGuest,
    BlendMember,
    BlendSnapshot,
    BlendTasteProfile,
    Composition,
    ExternalRecording,
    Favorite,
    Genre,
    LibraryRoot,
    ListeningEvent,
    Mood,
    Playlist,
    PrivateSession,
    RecordingRelationship,
    RecordingVersionAssignment,
    StorageLocation,
    StorageProvider,
    Track,
    TrackGenre,
    TrackLanguage,
    TrackMood,
    User,
    UserRating,
)
from sonara.services.blend.taste.document import (
    Basis,
    Discovered,
    Forgotten,
    GuestInput,
    Habits,
    Said,
    TasteProfile,
    TrackAffinity,
    VersionTaste,
    Window,
)
from tests.timemachine_helpers import (
    EAST,
    PASSWORD,
    WEST,
    Play,
    make_album,
    make_artist,
    make_external,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    seed_aggregate,
    seed_events,
    set_timezone,
)

__all__ = [
    "EAST",
    "PASSWORD",
    "WEST",
    "Play",
    "deactivate",
    "entry",
    "genre",
    "guest",
    "guest_taste",
    "join",
    "keep",
    "leave",
    "like",
    "make_album",
    "make_artist",
    "make_blend",
    "make_external",
    "make_profile",
    "make_source",
    "make_track",
    "make_user",
    "member",
    "plays",
    "private_session",
    "rate",
    "rebuild_now",
    "recorded_events",
    "recorded_signals",
    "run_jobs_inline",
    "seed_aggregate",
    "seed_events",
    "set_preferences",
    "set_settings",
    "set_timezone",
    "share",
    "snapshot",
    "song",
    "store_profile",
    "work",
]


# --- music ----------------------------------------------------------------------------------------------------------


def genre(db: Session, name: str, parent: Genre | str | None = None) -> Genre:
    """The genre called ``name``: one of Sonara's own, or a new one under ``parent``."""
    found = db.scalar(select(Genre).where(Genre.name == name))
    if found is not None:
        return found
    above = genre(db, parent) if isinstance(parent, str) else parent
    row = Genre(name=name, slug=name.lower().replace(" ", "-"), parent_id=above.id if above else None)
    db.add(row)
    db.flush()
    return row


def _root(db: Session, *, remote: bool) -> LibraryRoot:
    """A library root no file is really in (one local, one on remote storage)."""
    from sonara.services.storage import media

    name = "Blend remote" if remote else "Blend local"
    found = db.scalar(select(LibraryRoot).where(LibraryRoot.name == name))
    if found is not None:
        return found
    provider = StorageProvider(
        name=name, kind="s3" if remote else "local", flavor="aws" if remote else "local"
    )
    db.add(provider)
    db.flush()
    location = StorageLocation(provider_id=provider.id, name=name, purpose="library", enabled=True,
                               health_status="healthy", bucket="music" if remote else None)  # fmt: skip
    db.add(location)
    db.flush()
    path = f"{media.REMOTE_ROOT_PREFIX}{location.id}" if remote else f"/blend-test/{uuid.uuid4().hex}"
    row = LibraryRoot(name=name, path=path, read_only=True, storage_location_id=location.id)
    db.add(row)
    db.flush()
    media.invalidate_remote_flag()
    return row


def song(
    db: Session,
    title: str,
    *,
    artist: Artist | str = "Artist",
    album: Album | str | None = None,
    featured: Sequence[Artist | str] = (),
    genres: Iterable[Genre | str] = (),
    year: int | None = None,
    versions: Iterable[str] = (),
    moods: Iterable[str] = (),
    languages: Iterable[str] = (),
    bpm: float | None = None,
    energy: float | None = None,
    danceability: float | None = None,
    camelot: str | None = None,
    explicit: bool = False,
    duration_ms: int | None = 200_000,
    work: Composition | None = None,  # from work(): another recording of that song
    file: bool = False,
    remote: bool = False,
    available: bool = True,
) -> Track:
    """A library track with whatever taste looks at. Audio features and ``remote`` need a file row (made as needed)."""
    track = make_track(db, title, artist=artist, album=album, featured=featured, explicit=explicit,
                       duration_ms=duration_ms)  # fmt: skip
    track.release_year, track.available = year, available
    for g in genres:
        db.add(
            TrackGenre(
                track_id=track.id, genre_id=(genre(db, g) if isinstance(g, str) else g).id, source="embedded"
            )
        )
    for slug in versions:
        db.add(RecordingVersionAssignment(track_id=track.id, version_slug=slug, status="confirmed", origin="user",
                                          confidence=1.0))  # fmt: skip
    for slug in moods:
        mood = db.scalar(select(Mood).where(Mood.slug == slug))
        assert mood is not None, f"no mood {slug}"
        db.add(TrackMood(track_id=track.id, mood_id=mood.id, source="accepted"))
    for code in languages:
        db.add(TrackLanguage(track_id=track.id, language=code, source="user", status="known"))
    features = {"bpm": bpm, "energy": energy, "danceability": danceability, "camelot": camelot}
    if file or remote or any(v is not None for v in features.values()):
        audio = AudioFile(track_id=track.id, library_root_id=_root(db, remote=remote).id,
                          relative_path=f"{track.id}.flac", size_bytes=1000, mtime=datetime(2024, 1, 1, tzinfo=UTC),
                          codec="flac", container="flac")  # fmt: skip
        db.add(audio)
        db.flush()
        track.primary_audio_file_id = audio.id
        if any(v is not None for v in features.values()):
            db.add(AudioFeatures(audio_file_id=audio.id, analyzer_version=2, status="ok", file_size=1000,
                                 file_mtime=audio.mtime, **features))  # fmt: skip
    if work is not None:
        _recording_of(db, track, work)
    db.commit()
    return track


def _recording_of(db: Session, track: Track, composition: Composition) -> None:
    db.add(RecordingRelationship(track_id=track.id, kind="recording_of", composition_id=composition.id,
                                 status="confirmed", origin="user", confidence=1.0))  # fmt: skip


def work(db: Session, title: str, *tracks: Track) -> Composition:
    """A song with these recordings of it (confirmed links). The first is the original."""
    row = Composition(title=title, title_normalized=title.lower(), verified=True,
                      original_track_id=tracks[0].id if tracks else None)  # fmt: skip
    db.add(row)
    db.flush()
    for track in tracks:
        _recording_of(db, track, row)
    db.commit()
    return row


def like(db: Session, user: User, *things: Track | Album | Artist, at: datetime | None = None) -> None:
    for thing in things:
        kind = {Track: "track", Album: "album", Artist: "artist"}[type(thing)]
        db.add(Favorite(user_id=user.id, entity_type=kind, entity_id=thing.id, created_at=at or utcnow()))
    db.commit()


def rate(db: Session, user: User, track: Track, rating: int) -> None:
    db.add(UserRating(user_id=user.id, track_id=track.id, rating=rating))
    db.commit()


def plays(
    db: Session,
    user: User,
    track: Track | ExternalRecording,
    n: int = 1,
    *,
    days_ago: float = 3,
    every: float = 1,
    blend: Blend | None = None,
    **play: Any,
) -> list[uuid.UUID]:
    """``n`` counted plays, the last one ``days_ago`` days ago, one every ``every`` days before that. ``blend``: played
    from that Blend. Other arguments as in ``Play`` (``source=…``, ``skipped=True``, ``counted=False``)."""
    last = utcnow() - timedelta(days=days_ago)
    what = {"track": track} if isinstance(track, Track) else {"external": track, "title": track.title}
    ids = seed_events(db, user, [Play(at=last - timedelta(days=every * i), **what, **play) for i in range(n)])
    if blend is not None:
        for event in db.scalars(select(ListeningEvent).where(ListeningEvent.id.in_(ids))):
            event.context_type, event.context_id = "blend", blend.id
        db.commit()
    return ids


def private_session(db: Session, user: User, start: datetime, end: datetime) -> PrivateSession:
    row = PrivateSession(user_id=user.id, started_at=start, ends_at=end)
    db.add(row)
    db.commit()
    return row


def deactivate(db: Session, user: User) -> None:
    user.is_active = False
    db.commit()


# --- settings -------------------------------------------------------------------------------------------------------


def set_settings(db: Session, **values: Any) -> None:
    """Change the server's ``blend`` settings group (validated, committed, cache forgotten)."""
    from sonara.services import settings as settings_service
    from sonara.services.blend import config
    from sonara.services.settings import BlendSettings

    current = settings_service.get_group(db, "blend", BlendSettings).model_dump()
    settings_service.put_group(db, "blend", BlendSettings.model_validate({**current, **values}))
    db.commit()
    config.invalidate()


def set_preferences(db: Session, user: User, **changes: Any) -> None:
    """Change the person's Blend preferences (validated, committed)."""
    from sonara.services.blend import preferences

    preferences.update(db, user, changes)
    db.commit()


# --- Blends ---------------------------------------------------------------------------------------------------------


def _choices(sharing: Mapping[str, bool] | None, anonymous: bool, history_from: date | None) -> Any:
    from sonara.services.blend import config, consent

    switches = {**config.Sharing().model_dump(), **(sharing or {})}
    return consent.Choices(sharing=config.Sharing(**switches), anonymous=anonymous, history_from=history_from)


def make_blend(
    db: Session,
    owner: User,
    *people: User,
    type_: str = "group",
    name: str = "Our Blend",
    settings: Mapping[str, Any] | None = None,
    sharing: Mapping[str, bool] | None = None,
    timezone: str | None = "UTC",
    expires_at: datetime | None = None,
    allow_guests: bool = False,
    now: datetime | None = None,
) -> Blend:
    """A Blend owned by ``owner`` with ``people`` as participants. ``sharing``: everyone's switches that differ from the
    defaults. Its reasons to refresh are cleared, so a test starts from a Blend nothing is planned for."""
    from sonara.services.blend import service

    blend = service.create(db, owner, name=name, type_=type_, choices=_choices(sharing, False, None),
                           settings=settings, timezone=timezone, expires_at=expires_at, allow_guests=allow_guests,
                           now=now)  # fmt: skip
    for n, person in enumerate(people, start=1):
        _add(db, blend, person, role="participant", choices=_choices(sharing, False, None),
             joined_at=(now or utcnow()) + timedelta(microseconds=n))  # fmt: skip
    blend.dirty_since, blend.dirty_reasons = None, []
    db.commit()
    return blend


def _add(db: Session, blend: Blend, user: User, *, role: str, choices: Any, joined_at: datetime,
         weight: float | None = None) -> BlendMember:  # fmt: skip
    from sonara.services.blend import consent, members

    row = BlendMember(blend_id=blend.id, user_id=user.id, role=role, color=members.next_color(db, blend.id),
                      joined_at=joined_at, weight=weight)  # fmt: skip
    db.add(row)
    db.flush()
    consent.record(db, blend, row, choices, now=utcnow())
    return row


def join(
    db: Session,
    blend: Blend,
    user: User,
    *,
    role: str = "participant",
    sharing: Mapping[str, bool] | None = None,
    anonymous: bool = False,
    history_from: date | None = None,
    weight: float | None = None,
    joined_at: datetime | None = None,
) -> BlendMember:
    """Put someone into a Blend with these switches (no checks, no signals)."""
    row = _add(db, blend, user, role=role, choices=_choices(sharing, anonymous, None),
               joined_at=joined_at or utcnow(), weight=weight)  # fmt: skip
    row.history_from = history_from  # as given, also a day in the past
    db.commit()
    return row


def member(db: Session, blend: Blend, user: User) -> BlendMember:
    row = db.scalar(
        select(BlendMember)
        .where(BlendMember.blend_id == blend.id, BlendMember.user_id == user.id, BlendMember.status == "active")
        .execution_options(populate_existing=True)
    )  # fmt: skip
    assert row is not None, f"{user.username} isn't in {blend.name}"
    return row


def share(
    db: Session, blend: Blend, user: User, *, anonymous: bool | None = None, **switches: bool
) -> BlendMember:
    """Turn switches on or off for someone (nothing is told or refreshed: ``consent.change`` does that)."""
    from sonara.services.blend import config

    row = member(db, blend, user)
    config.Sharing(**switches)  # a typo fails here
    row.sharing = {**row.sharing, **switches}
    if anonymous is not None:
        row.anonymous = anonymous
    db.commit()
    return row


def leave(db: Session, blend: Blend, user: User, *, status: str = "left") -> BlendMember:
    from sonara.services.blend import members

    row = member(db, blend, user)
    members.erase(db, blend, row, status=status)
    db.commit()
    return row


def keep(db: Session, blend: Blend, user: User, tracks: Sequence[Track] = ()) -> Playlist:
    """The playlist a Blend keeps for someone, with these tracks."""
    from sonara.services import playlists

    row = playlists.create_playlist(db, user, name=blend.name)
    if tracks:
        playlists.add_tracks(db, row, user, track_ids=[t.id for t in tracks])
    row.kind = "blend"
    me = member(db, blend, user)
    me.keep_playlist, me.playlist_id = True, row.id
    db.commit()
    return row


def guest(
    db: Session,
    blend: Blend,
    name: str = "Guest",
    *,
    taste: GuestInput | None = None,
    sharing: Mapping[str, bool] | None = None,
    expires_in: timedelta = timedelta(days=7),
) -> BlendMember:
    """A guest in a Blend. Their token is ``sbg_test-<member id>`` (stored as its SHA-256)."""
    import hashlib

    from sonara.services.blend import consent, members

    row = BlendMember(blend_id=blend.id, kind="guest", role="guest", color=members.next_color(db, blend.id))
    db.add(row)
    db.flush()
    token = f"sbg_test-{row.id}"
    db.add(BlendGuest(member_id=row.id, display_name=name, token_hash=hashlib.sha256(token.encode()).digest(),
                      taste=(taste or GuestInput()).model_dump(mode="json"), consent_at=utcnow(),
                      expires_at=utcnow() + expires_in))  # fmt: skip
    db.flush()
    consent.record(db, blend, row, _choices(sharing, False, None))
    db.commit()
    return row


def guest_taste(monkeypatch: pytest.MonkeyPatch, profile: TasteProfile | None = None) -> None:
    """Stand in for ``taste.from_guest`` (builder BT): every guest gets ``profile``, or one made of the genres, artists
    with an id and rated tracks they entered."""
    from sonara.services.blend import taste

    def build(db: Session, row: BlendGuest) -> TasteProfile:
        if profile is not None:
            return profile
        given = GuestInput.model_validate(row.taste or {})
        rated = {r.key: r.rating for r in given.ratings}
        out = make_profile(artists={str(a.id): 1.0 for a in given.artists if a.id}, plays=0,
                           genres={str(g): 1.0 for g in given.genres}, source="chosen")  # fmt: skip
        out.affinities = [TrackAffinity(key=k, rating=v, liked=v >= 4) for k, v in rated.items() if v >= 3]
        out.dislikes = Said(tracks=[k for k, v in rated.items() if v <= 2])
        return out

    monkeypatch.setattr(taste, "from_guest", build)


def entry(
    what: Track | ExternalRecording | str,
    reason: str = "member_favorite",
    *,
    members: Iterable[BlendMember | uuid.UUID] = (),
    section: str = "generated",
    pinned: bool = False,
    title: str | None = None,
    artist: str | None = None,
    **sources: Any,
) -> BlendEntry:
    """An entry for :func:`snapshot`: a track, an outside recording or a recording key, why, and whose taste."""
    key, track_id, external_id = what, None, None
    if isinstance(what, Track):
        key, track_id = f"t:{what.id}", what.id
        title, artist = title or what.title, artist or ", ".join(a.name for a in what.display_artists)
    elif isinstance(what, ExternalRecording):
        key, external_id = f"x:{what.id}", what.id
        title, artist = title or what.title, artist or ", ".join(what.artists)
    ids = [str(m.id if isinstance(m, BlendMember) else m) for m in members]
    return BlendEntry(recording_key=str(key), track_id=track_id, external_recording_id=external_id, title=title,
                      artist=artist, reason=reason, section=section, pinned=pinned,
                      sources={"members": ids, **sources})  # fmt: skip


def snapshot(
    db: Session,
    blend: Blend,
    entries: Sequence[BlendEntry],
    *,
    current: bool = True,
    kind: str = "generated",
    trigger: str = "manual",
    at: datetime | None = None,
) -> BlendSnapshot:
    """A snapshot with these entries in order; ``current``: it is the Blend's playlist (the last one ends)."""
    at = at or utcnow()
    number = len(db.scalars(select(BlendSnapshot.id).where(BlendSnapshot.blend_id == blend.id)).all()) + 1
    row = BlendSnapshot(blend_id=blend.id, number=number, kind=kind, trigger=trigger, created_at=at)
    db.add(row)
    db.flush()
    for position, item in enumerate(entries):
        item.snapshot_id, item.position, item.first_added_at = row.id, position, at
        db.add(item)
    if current:
        before = db.get(BlendSnapshot, blend.current_snapshot_id) if blend.current_snapshot_id else None
        if before is not None:
            before.current_to = at
        row.current_from = at
        blend.current_snapshot_id, blend.last_generated_at = row.id, at
    db.commit()
    return row


# --- taste ----------------------------------------------------------------------------------------------------------

Weights = Mapping[Any, float]


def _ids(weights: Weights) -> dict[str, float]:
    return {str(getattr(k, "id", k)): float(v) for k, v in weights.items()}


def make_profile(
    *,
    tracks: Mapping[Any, float | TrackAffinity] | None = None,
    artists: Weights | None = None,
    albums: Weights | None = None,
    genres: Weights | None = None,
    subgenres: Weights | None = None,
    decades: Weights | None = None,
    languages: Weights | None = None,
    moods: Weights | None = None,
    version_types: Weights | None = None,
    keys: Weights | None = None,
    sound: Mapping[str, float] | None = None,
    plays: int = 400,
    likes: Iterable[Any] = (),
    dislikes: Iterable[Any] = (),
    discovered: Iterable[Any] = (),
    forgotten: Iterable[Any] = (),
    explicit: str = "any",
    mode: str = "include_all",
    preferred_types: Sequence[str] = (),
    excluded_types: Sequence[str] = (),
    habits: Habits | None = None,
    source: Any = "time_machine",
    warnings: Sequence[str] = (),
    today: date | None = None,
    since: date | None = None,
    with_private: bool = False,
) -> TasteProfile:
    """A taste profile without any history behind it, as ``taste/profile.py`` would store one: ``tracks`` are affinities
    0 to 1 (or whole ``TrackAffinity``), the other weights go into every window and, for what was said, ``chosen``.
    Ids: rows, uuids or strings. ``likes``/``dislikes``: tracks, albums, artists or genres. With ``source="chosen"``
    (a guest) nothing is in the windows."""
    today = today or utcnow().date()
    played = source != "chosen" and plays > 0
    dims = {"artists": artists, "albums": albums, "genres": genres, "subgenres": subgenres, "decades": decades,
            "languages": languages, "moods": moods, "version_types": version_types, "keys": keys}  # fmt: skip

    def window(part: float) -> Window:
        out = Window(plays=int(plays * part), listened_ms=int(plays * part) * 180_000,
                     recordings=min(len(tracks or {}), int(plays * part)), sound=dict(sound or {}),
                     sound_known=1.0 if sound else 0.0)  # fmt: skip
        for name, weights in dims.items():
            if weights:
                out.put(name, _ids(weights))
        return out

    affinities = []
    for key, value in (tracks or {}).items():
        if isinstance(value, TrackAffinity):
            affinities.append(value)
            continue
        name = (
            key
            if isinstance(key, str)
            else f"{'x' if isinstance(key, ExternalRecording) else 't'}:{getattr(key, 'id', key)}"
        )
        n = max(1, round(value * 40)) if played else 0
        affinities.append(
            TrackAffinity(key=name, now=value if played else 0, year=value if played else 0,
                          earlier=value if played else 0, plays=n, plays_year=n // 2, completion=0.9 if played else None,
                          liked=not played, first_on=today - timedelta(days=800) if played else None,
                          last_on=today - timedelta(days=5) if played else None)
        )  # fmt: skip
    chosen = Window(plays=0, listened_ms=0)
    for name, weights in dims.items():
        if weights and name in ("artists", "albums", "genres", "decades", "languages"):
            chosen.put(name, _ids(weights))
    liked = _said(likes)
    return TasteProfile(
        windows={"now": window(0.2), "year": window(0.4), "earlier": window(0.4)}
        if played
        else {w: Window() for w in ("now", "year", "earlier")},
        chosen=chosen,
        affinities=affinities,
        likes=liked,
        dislikes=_said(dislikes),
        versions=VersionTaste(mode, list(preferred_types), list(excluded_types), explicit),
        habits=habits or (Habits(0.9, 0.1, 0.6, 0.2, 0.5, 12.0) if played else Habits()),
        discovered=[Discovered(_key(t), today - timedelta(days=20), 0.8) for t in discovered],
        forgotten=[Forgotten(_key(t), today - timedelta(days=700), 60, 0.8, today.year - 3) for t in forgotten],
        basis=Basis(source=source, plays=plays if played else 0, plays_year=plays * 6 // 10 if played else 0,
                    likes=liked.count + (0 if played else len(affinities)),
                    first_on=today - timedelta(days=900) if played else None,
                    last_on=today - timedelta(days=2) if played else None, warnings=list(warnings)),
        since=since,
        with_private=with_private,
    )  # fmt: skip


def _key(thing: Any) -> str:
    if isinstance(thing, str):
        return thing
    return f"{'x' if isinstance(thing, ExternalRecording) else 't'}:{thing.id}"


def _said(things: Iterable[Any]) -> Said:
    out = Said()
    for thing in things:
        if isinstance(thing, Track | ExternalRecording):
            out.tracks.append(_key(thing))
        else:
            {Album: out.albums, Artist: out.artists, Genre: out.genres}[type(thing)].append(str(thing.id))
    return out


def store_profile(
    db: Session,
    user: User,
    profile: TasteProfile | None = None,
    *,
    since: date | None = None,
    with_private: bool = False,
    stale: bool = False,
    status: str = "ready",
) -> BlendTasteProfile:
    """Store a profile for the gate to read (default: an ordinary one). ``since`` and ``with_private`` name the variant. It
    looks like what would be built now (the cache key and algorithm of ``taste.profile``), so nothing builds it again until
    something it rests on changes, or ``stale``."""
    from sonara.services.blend.taste import profile as profiles

    profile = profile if profile is not None else make_profile()
    profile.since, profile.with_private = since, with_private
    row = db.scalar(
        select(BlendTasteProfile).where(BlendTasteProfile.user_id == user.id,
                                        BlendTasteProfile.since.is_not_distinct_from(since),
                                        BlendTasteProfile.with_private.is_(with_private))
    ) or BlendTasteProfile(user_id=user.id, since=since, with_private=with_private)  # fmt: skip
    row.data, row.status = profile.to_json(), status
    row.confidence, row.plays = profile.confidence, profile.basis.plays or 0
    row.cache_key, row.built_at = profiles.cache_key(db, user, since, with_private), utcnow()
    row.algorithm_version, row.stale_since = profiles.ALGORITHM, utcnow() if stale else None
    db.add(row)
    db.commit()
    return row


# --- what happened --------------------------------------------------------------------------------------------------


def run_jobs_inline(dispatched: list[tuple[str, dict[str, Any]]], *, limit: int = 100) -> list[str]:
    """Run the captured ``blend.job`` messages in this process (new ones included); returns their statuses."""
    from sonara.services.blend import jobs

    statuses: list[str] = []
    for _ in range(limit):
        index = next((i for i, (name, _) in enumerate(dispatched) if name == jobs.TASK), None)
        if index is None:
            return statuses
        _, kwargs = dispatched.pop(index)
        statuses.append(jobs.run(uuid.UUID(kwargs["job_id"]), worker_id="test"))
    raise AssertionError(f"more than {limit} Blend job runs: is a job re-enqueueing itself forever?")


run_jobs_inline.__test__ = False  # type: ignore[attr-defined]


@dataclass
class Signals:
    sent: list[tuple[str, Any]] = field(default_factory=list)

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.sent]

    def of(self, name: str) -> list[Any]:
        return [data for sent, data in self.sent if sent == name]


@contextmanager
def recorded_signals() -> Iterator[Signals]:
    """Every Blend signal sent inside the block, in order, with its payload."""
    from sonara.services.blend import signals

    seen = Signals()
    recorders = []
    for name in signals.PAYLOADS:

        def record(db: Session, blend: Blend, data: Any, *, _name: str = name) -> None:
            seen.sent.append((_name, data))

        record.__qualname__ = f"recorded_signals.{name}"
        recorders.append(signals.on(name, order=-1000)(record))
    try:
        yield seen
    finally:
        for recorder in recorders:
            signals.off(recorder)


def foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave out the signal handlers and tick steps of the other areas for this test (in an autouse fixture)."""
    from sonara.services.blend import jobs, signals, tick

    jobs.load_modules()
    kept = {
        n: [r for r in rows if r.fn.__module__ == "sonara.services.blend.events"]
        for n, rows in signals._handlers.items()
    }
    monkeypatch.setattr(signals, "_handlers", kept)
    steps = {n: s for n, s in tick._steps.items() if s.fn.__module__ == "sonara.services.blend.tick"}
    monkeypatch.setattr(tick, "_steps", steps)


@dataclass
class Events:
    """``realtime``: ``(user ids, type, payload)``; ``hooks``: ``(name, payload, user id)``."""

    realtime: list[tuple[list[uuid.UUID], str, dict[str, Any]]] = field(default_factory=list)
    hooks: list[tuple[str, dict[str, Any], uuid.UUID | None]] = field(default_factory=list)

    def of(self, event_type: str) -> list[dict[str, Any]]:
        return [payload for _, sent, payload in self.realtime if sent == event_type]

    def hook(self, name: str) -> list[dict[str, Any]]:
        return [payload for sent, payload, _ in self.hooks if sent == name]


@contextmanager
def recorded_events(monkeypatch: pytest.MonkeyPatch) -> Iterator[Events]:
    """Realtime and hook events Blend sends inside the block, as they are handed over (before the commit)."""
    from sonara.services import events as realtime
    from sonara.services import hooks

    seen = Events()
    real_after_commit, real_emit = realtime.after_commit, hooks.emit

    def after_commit(
        db: Session, user_ids: Any, event_type: str, payload: Any = None, *args: Any, **kw: Any
    ) -> None:
        seen.realtime.append((list(user_ids), event_type, dict(payload or {})))
        real_after_commit(db, user_ids, event_type, payload, *args, **kw)

    def emit(db: Session, name: str, payload: dict[str, Any], *args: Any, **kw: Any) -> Any:
        seen.hooks.append((name, dict(payload), kw.get("user_id")))
        return real_emit(db, name, payload, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(realtime, "after_commit", after_commit)
        patch.setattr(hooks, "emit", emit)
        yield seen
