"""Sonara Watch (Phase 37, WR release intelligence) with a database: one release found through MusicBrainz and Deezer
(one group, one announcement; editions together, mixes and other selections apart), dates with their history,
conflicts and precision, delays, cancellations and withdrawals, partial releases and pre-released singles, releases
indexed late, the release-day step, the release-week retry curve, quality fallbacks handed to Sonara Quality once,
progressive album completion without a second download, regional availability from MusicBrainz's release events,
acquisition permissions, tracklist changes, and the release queries with content restrictions. Providers are fakes;
WN's notifications and reminders are stood in for at their seams (``notify.send``, ``reminders.reschedule``); time
comes from Watch's clock seam."""

from __future__ import annotations

import json
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    AudioFile,
    CatalogChangeEvent,
    Collection,
    CollectionHistory,
    CollectionProfile,
    CollectionRequirement,
    DownloadJob,
    ExternalCatalogReference,
    FollowedArtist,
    MissingRecording,
    QualityProfile,
    ReleaseAvailability,
    ReleaseDateHistory,
    ReleaseEdition,
    ReleaseEditionTrack,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
)
from sonara.providers.catalog.base import Capability, ExternalCollection, ExternalTrack, NotFoundError
from sonara.services.collections import (
    acquire,
    announce,
    catalog,
    limits,
    monitoring,
    refresh,
    requirements,
    service,
)
from sonara.services.watch import (
    availability,
    changes,
    clock,
    lifecycle,
    notify,
    preferences,
    releases,
    reminders,
)
from sonara.services.watch.types import item_key
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
NOW = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)


def day(n: int) -> str:
    """The catalog date ``n`` days from the frozen today."""
    return (NOW.date() + timedelta(days=n)).isoformat()


def isrc(n: int) -> str:
    return f"GBWTC27{n:05d}"


def mbrec(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


def mbid(n: int) -> str:
    return f"{n:08d}-1111-4000-8000-000000000000"


# --- fakes and seams -----------------------------------------------------------------------------------------------


@dataclass
class Fake:
    """A catalog provider answering from memory."""

    id: str
    capabilities: frozenset[Capability]
    discography: list[ExternalCollection] = field(default_factory=list)
    releases: dict[str, ExternalCollection] = field(default_factory=dict)

    def available(self) -> bool:
        return True

    def supports(self, capability: Capability) -> bool:
        return capability in self.capabilities

    def get_artist_discography(self, artist_id: str, *, release_types: Any = None, limit: int = 100,
                               offset: int = 0) -> list[ExternalCollection]:  # fmt: skip
        return self.discography[offset : offset + limit]

    def get_release_group(self, group_id: str) -> ExternalCollection:
        return next(g for g in self.discography if g.id == group_id)

    def get_release(self, release_id: str) -> ExternalCollection:
        if release_id not in self.releases:
            raise NotFoundError("The service doesn't list it any more.")
        return self.releases[release_id]

    def get_upcoming_releases(self, artist_id: str, *, limit: int = 50) -> list[ExternalCollection]:
        return []


@pytest.fixture
def catalogs(monkeypatch: pytest.MonkeyPatch) -> dict[str, Fake]:
    from sonara.providers.catalog import registry

    fakes = {
        "musicbrainz": Fake("musicbrainz", frozenset({Capability.ARTIST_DISCOGRAPHY, Capability.RELEASE_GROUPS,
                                                      Capability.RELEASE_TRACKLISTS})),
        "deezer": Fake("deezer", frozenset({Capability.ARTIST_DISCOGRAPHY, Capability.RELEASE_TRACKLISTS})),
    }  # fmt: skip
    monkeypatch.setattr(registry, "get", lambda provider_id: fakes.get(provider_id))
    monkeypatch.setattr(catalog, "_provider", lambda provider_id: fakes.get(provider_id))
    return fakes


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch) -> dict[str, datetime]:
    """Watch's clock, frozen at ``NOW`` (move it with ``at["now"] = …``)."""
    state = {"now": NOW}
    monkeypatch.setattr(clock, "now", lambda: state["now"])
    return state


def tick(at: dict[str, datetime]) -> None:
    at["now"] += timedelta(minutes=1)


@dataclass
class Seams:
    """What WN's notification and reminder seams were asked to do."""

    sent: list[dict[str, Any]] = field(default_factory=list)
    rescheduled: list[tuple[uuid.UUID, str]] = field(default_factory=list)


@pytest.fixture
def seams(monkeypatch: pytest.MonkeyPatch) -> Seams:
    found = Seams()

    def send(db: Session, user: Any, kind: str, *, subject_key: str, title: str, body: str | None = None,
             variant: str = "", link: str | None = None, data: dict[str, Any] | None = None,
             severity: str = "info") -> Any:  # fmt: skip
        found.sent.append({"user_id": user.id if isinstance(user, User) else user, "kind": kind,
                           "subject_key": subject_key, "title": title, "body": body, "variant": variant,
                           "link": link, "data": dict(data or {})})  # fmt: skip
        return SimpleNamespace(id=uuid.uuid4())

    def reschedule(db: Session, release_group_id: uuid.UUID, *, reason: str = "date_changed") -> int:
        found.rescheduled.append((release_group_id, reason))
        return 1

    monkeypatch.setattr(notify, "send", send)
    monkeypatch.setattr(reminders, "reschedule", reschedule)
    return found


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services import hooks

    seen: list[tuple[str, dict[str, Any]]] = []
    original = hooks.emit

    def spy(
        db: Session, event_type: str, payload: dict[str, Any], *, user_id: uuid.UUID | None = None
    ) -> int:
        seen.append((event_type, payload))
        return original(db, event_type, payload, user_id=user_id)

    monkeypatch.setattr(hooks, "emit", spy)
    return seen


@pytest.fixture
def server(app: Any, client: TestClient, db: Session, music_dir: Any) -> dict[str, Any]:
    admin = complete_setup(client)
    for name in ("sam", "lea", "kid"):
        r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1",
                                             "display_name": name.title(), "roles": ["user"]})  # fmt: skip
        assert r.status_code == 201, r.text
    settings = admin.get(f"{API}/settings/collections").json()
    r = admin.put(f"{API}/settings/collections", json={**settings, "monitoring_enabled": True})
    assert r.status_code == 200, r.text
    r = admin.post(f"{API}/library/roots", json={"name": "Music", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    return {"admin": admin, "app": app, "root_id": uuid.UUID(r.json()["id"])}


# --- helpers -------------------------------------------------------------------------------------------------------


def person(db: Session, name: str) -> User:
    row = db.scalar(select(User).where(User.username == name))
    assert row is not None
    return row


def band(db: Session, name: str = "Band") -> Artist:
    row = Artist(name=name, sort_name=name, name_normalized=name.lower(), musicbrainz_id=uuid.uuid4())
    db.add(row)
    db.commit()
    return row


def monitor(db: Session, who: str, artist: Artist, **values: Any) -> FollowedArtist:
    user = person(db, who)
    monitoring.monitor_artist(db, user, artist.id, values)
    db.commit()
    follow = monitoring.find_follow(db, user.id, artist)
    assert follow is not None
    return follow


def mb_ref(db: Session, artist: Artist) -> ExternalCatalogReference:
    ref = db.get(ExternalCatalogReference, ("musicbrainz", "artist", str(artist.musicbrainz_id)))
    assert ref is not None
    return ref


def budget() -> limits.CatalogBudget:
    return limits.CatalogBudget(run_left=100, day_left=1000)


def group_of(ident: str, title: str, when: str | None, *, kind: str = "album", secondary: list[str] | None = None,
             editions: list[ExternalCollection] | None = None, genres: list[str] | None = None,
             owner: str = "Band") -> ExternalCollection:  # fmt: skip
    return ExternalCollection("musicbrainz", "release_group", ident, title, owner=owner, release_date=when,
                              release_type=kind, secondary_types=secondary or [], editions=editions or [],
                              genres=genres or [])  # fmt: skip


def edition_of(ident: str, title: str, when: str | None, *, provider: str = "musicbrainz", group: str | None = None,
               status: str = "official", kind: str = "album", secondary: list[str] | None = None,
               tracks: list[tuple[Any, ...]] | None = None, events: list[tuple[str, str | None]] | None = None,
               label: str | None = None, catalog_number: str | None = None, owner: str = "Band",
               artwork: str | None = None) -> ExternalCollection:  # fmt: skip
    """An edition; ``tracks`` are (position, title, isrc, MusicBrainz recording[, credited artist])."""
    rows = [ExternalTrack(provider, t[3] or f"{ident}-{t[0]}", t[1], artists=[t[4] if len(t) > 4 else owner],
                          duration_ms=200_000, isrc=t[2], disc_number=1, position=t[0], musicbrainz_recording_id=t[3],
                          isrcs=[t[2]] if t[2] else [])
            for t in tracks or []]  # fmt: skip
    return ExternalCollection(provider, "album", ident, title, owner=owner, release_date=when, release_type=kind,
                              secondary_types=secondary or [], status=status, release_group_id=group,
                              total=len(rows) or None, tracks=rows, release_events=list(events or []), label=label,
                              catalog_number=catalog_number, artwork_url=artwork)  # fmt: skip


def library_track(db: Session, root_id: uuid.UUID, title: str, *, artist: Artist, code: str | None = None,
                  recording: str | None = None, explicit: bool = False) -> Track:  # fmt: skip
    track = Track(title=title, title_normalized=title.lower(), isrc=code, duration_ms=200_000, available=True,
                  explicit=explicit, musicbrainz_recording_id=uuid.UUID(recording) if recording else None,
                  search_text=f"{title.lower()} {artist.name.lower()}")  # fmt: skip
    db.add(track)
    db.flush()
    db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
    audio = AudioFile(track_id=track.id, library_root_id=root_id, relative_path=f"{track.id}.mp3", size_bytes=8_000_000,
                      mtime=utcnow(), codec="mp3", container="mp3", bitrate_kbps=320, sample_rate_hz=44100,
                      duration_ms=200_000, lossless=False, status="present")  # fmt: skip
    db.add(audio)
    db.flush()
    track.primary_audio_file_id = audio.id
    db.flush()
    return track


def release_collection(db: Session, user: User, group: ReleaseGroup) -> Collection:
    """The person's monitored collection of a release (requirements built from the stored catalog)."""
    collection = service.create(db, user, kind="release_group", name=group.title,
                                definition={"release_group_id": str(group.id)})  # fmt: skip
    collection.monitoring = "selected"
    db.flush()
    requirements.rebuild(db, collection)
    db.commit()
    return collection


def reqs_of(db: Session, collection: Collection) -> dict[str, CollectionRequirement]:
    db.expire_all()
    return {r.title or "": r for r in db.scalars(select(CollectionRequirement).where(
        CollectionRequirement.collection_id == collection.id))}  # fmt: skip


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return raw, login(raw, name, f"{name}-password-1")


# --- 53.7: one release through several providers ---------------------------------------------------------------------


def test_one_release_found_by_musicbrainz_and_deezer_is_one_group_announced_once(
    server: dict[str, Any], db: Session, at: dict[str, datetime], seams: Seams, emitted: list[Any],
    catalogs: dict[str, Fake],
) -> None:  # fmt: skip
    mb, dz = catalogs["musicbrainz"], catalogs["deezer"]
    artist = band(db)
    monitor(db, "sam", artist, mode="full")
    ref = mb_ref(db, artist)
    ref.fetched_at = utcnow() - timedelta(days=8)  # not the first refresh: what's new to Sonara is news
    dz_ref = ExternalCatalogReference(provider="deezer", kind="artist", external_id="4050205", artist_id=artist.id,
                                      state="ok", fetched_at=utcnow() - timedelta(days=8))  # fmt: skip
    db.add(dz_ref)
    db.commit()
    soon = day(26)
    mb.discography = [group_of(mbid(1), "Soon", soon, editions=[
        edition_of(mbid(11), "Soon", soon, group=mbid(1)),
        edition_of(mbid(12), "Soon (Deluxe Edition)", soon, group=mbid(1))])]  # fmt: skip
    result = refresh._counts()
    refresh.refresh_reference(db, ref, budget(), result)
    db.commit()
    dz.discography = [edition_of("302127", "Soon (Deluxe Edition)", soon, provider="deezer"),
                      edition_of("302128", "Soon", soon, provider="deezer"),
                      edition_of("302129", "Soon (Remixes)", day(40), provider="deezer")]  # fmt: skip
    refresh.refresh_reference(db, dz_ref, budget(), result)
    db.commit()

    groups = {g.title: g for g in db.scalars(select(ReleaseGroup).where(ReleaseGroup.artist_id == artist.id))}
    assert set(groups) == {"Soon", "Soon (Remixes)"}  # the remixes are another release
    soon_group, remixes = groups["Soon"], groups["Soon (Remixes)"]
    assert {"musicbrainz", "deezer"} <= set(soon_group.provenance)
    assert soon_group.provenance["deezer"]["date"] == soon and soon_group.first_release_date == soon
    assert (soon_group.lifecycle, soon_group.date_precision, soon_group.date_confidence) == (
        "scheduled", "day", "catalog")  # fmt: skip
    titles = {
        e.title
        for e in db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == soon_group.id))
    }
    assert "Soon (Deluxe Edition)" in titles and "Soon (Remixes)" not in titles
    # one announcement per release, however many services list it
    sam = person(db, "sam")
    assert Counter((s["user_id"], s["subject_key"]) for s in seams.sent) == {
        (sam.id, item_key("rg", soon_group.id)): 1, (sam.id, item_key("rg", remixes.id)): 1}  # fmt: skip
    assert {(s["kind"], s["variant"]) for s in seams.sent} == {("release_announced", "upcoming_release")}
    assert seams.sent[0]["link"] == f"/watch/releases/{soon_group.id}"
    assert [p["title"] for e, p in emitted if e == "release.discovered"] == ["Soon", "Soon (Remixes)"]
    additions = list(db.scalars(select(CatalogChangeEvent).where(CatalogChangeEvent.change_type == "addition",
                                                                 CatalogChangeEvent.release_group_id == soon_group.id)))  # fmt: skip
    # Deezer's first listing of the release (two albums) is a baseline, not two new editions
    assert [(a.subject_kind, a.is_new_release) for a in additions] == [("release_group", True)]
    refresh.refresh_reference(db, dz_ref, budget(), result)  # the same listing again: nothing new
    db.commit()
    assert len(seams.sent) == 2
    # a week later Deezer lists another edition: a catalog addition, not another announcement
    at["now"] = NOW + timedelta(days=7)
    emitted.clear()
    dz.discography.append(edition_of("302130", "Soon (Tour Edition)", soon, provider="deezer"))
    refresh.refresh_reference(db, dz_ref, budget(), result)
    db.commit()
    assert len(seams.sent) == 2
    added = db.scalar(select(CatalogChangeEvent).where(CatalogChangeEvent.change_type == "addition",
                                                       CatalogChangeEvent.subject_kind == "edition"))  # fmt: skip
    assert added is not None and added.release_group_id == soon_group.id and added.provider == "deezer"
    assert [(p["change_type"], p["subject_kind"]) for e, p in emitted if e == "watch.catalog_changed"] == [
        ("addition", "edition")]  # fmt: skip


def test_a_differently_titled_album_with_the_same_recordings_joins_and_other_selections_stay_apart(
    server: dict[str, Any], db: Session, at: dict[str, datetime],
) -> None:  # fmt: skip
    artist = band(db)
    group = catalog.store_release_group(db, "musicbrainz", group_of(mbid(2), "Northern Lights", day(-60)),
                                        artist_id=artist.id)  # fmt: skip
    songs = [(n, f"Song {n}", isrc(n), mbrec(n)) for n in (1, 2, 3, 4)]
    catalog.store_release(db, "musicbrainz", edition_of(mbid(21), "Northern Lights", day(-60), group=mbid(2),
                                                        tracks=songs))  # fmt: skip
    # Deezer's album has another title but the same recordings: the same release (ISRC overlap)
    same = catalog.store_release(db, "deezer", edition_of(
        "9001", "Northern Lights: Complete", day(-60), provider="deezer",
        tracks=[(n, f"Song {n}", isrc(n), None) for n in (1, 2, 3, 4)]))  # fmt: skip
    # a compilation sharing two recordings and remixes with their own ISRCs are other releases
    best = catalog.store_release(db, "deezer", edition_of(
        "9002", "The Best Of", day(-10), provider="deezer", secondary=["compilation"],
        tracks=[(1, "Song 1", isrc(1), None), (2, "Song 2", isrc(2), None), (3, "Other 7", isrc(7), None),
                (4, "Other 8", isrc(8), None), (5, "Other 9", isrc(9), None)]))  # fmt: skip
    mixes = catalog.store_release(db, "deezer", edition_of(
        "9003", "Northern Lights (Remixes)", day(-5), provider="deezer",
        tracks=[(n, f"Song {n} (Remix)", isrc(10 + n), None) for n in (1, 2, 3, 4)]))  # fmt: skip
    db.commit()
    assert same.release_group_id == group.id
    assert best.release_group_id not in (None, group.id)
    assert mixes.release_group_id not in (None, group.id, best.release_group_id)
    assert (
        db.scalar(select(func.count()).select_from(ReleaseGroup).where(ReleaseGroup.artist_id == artist.id))
        == 3
    )


# --- 53.8, 53.16: dates, history, conflicts, precision ---------------------------------------------------------------


def test_date_changes_keep_history_both_sides_of_a_conflict_and_their_precision(
    server: dict[str, Any], db: Session, at: dict[str, datetime], seams: Seams, emitted: list[Any],
) -> None:  # fmt: skip
    artist = band(db)
    monitor(db, "sam", artist, mode="full")
    sam = person(db, "sam")
    month = day(75)[:7]
    first, second = f"{month}-10", f"{month}-24"
    elsewhere = (date.fromisoformat(f"{month}-01") + timedelta(days=40)).isoformat()

    def store(provider: str, found: ExternalCollection) -> ReleaseGroup:
        tick(at)
        stored = catalog.store_release_group(db, provider, found, artist_id=artist.id)
        db.commit()
        return stored

    group = store("musicbrainz", group_of(mbid(3), "Aurora", month))
    assert (group.first_release_date, group.date_precision, group.date_confidence, group.lifecycle) == (
        month, "month", "catalog", "announced")  # fmt: skip
    # Deezer gives a day inside that month: MusicBrainz's month stays (never a day it didn't give), no conflict
    store("deezer", edition_of("400001", "Aurora", first, provider="deezer"))
    assert (group.first_release_date, group.date_precision, group.date_confidence) == (
        month,
        "month",
        "catalog",
    )
    assert db.scalar(select(func.count()).select_from(ReleaseDateHistory)) == 0
    # Deezer moves to another month: a conflict, both sides visible, the shown date unchanged
    store("deezer", edition_of("400001", "Aurora", elsewhere, provider="deezer"))
    assert (group.first_release_date, group.date_confidence, group.lifecycle) == (
        month,
        "conflicting",
        "announced",
    )
    conflict = db.scalar(select(ReleaseDateHistory).where(ReleaseDateHistory.edition_id.is_(None)))
    assert conflict is not None
    assert (conflict.provider, conflict.old_value, conflict.new_value, conflict.confidence) == (
        "deezer", first, elsewhere, "conflicting")  # fmt: skip
    assert seams.sent == [] and seams.rescheduled == []
    # MusicBrainz gives the day: the shown date changes (history first), people hear of it, reminders move
    store("musicbrainz", group_of(mbid(3), "Aurora", first))
    assert (group.first_release_date, group.date_precision, group.lifecycle) == (first, "day", "scheduled")
    assert [(s["kind"], s["user_id"]) for s in seams.sent] == [("release_date_changed", sam.id)]
    assert seams.rescheduled == [(group.id, "date_changed")]
    # a later day: delayed
    store("musicbrainz", group_of(mbid(3), "Aurora", second))
    assert group.lifecycle == "delayed"
    assert seams.sent[-1]["kind"] == "release_delayed" and seams.rescheduled[-1] == (group.id, "delayed")
    delayed = [p for e, p in emitted if e == "watch.release_delayed"]
    assert [(p["old_date"], p["new_date"]) for p in delayed] == [(first, second)]
    assert len([e for e, _ in emitted if e == "watch.release_date_changed"]) == 2
    # back to the earlier day: scheduled again
    store("musicbrainz", group_of(mbid(3), "Aurora", first))
    assert group.lifecycle == "scheduled" and seams.sent[-1]["kind"] == "release_date_changed"
    assert seams.rescheduled[-1] == (group.id, "date_changed")
    # the history: every shown date oldest first, with the other side of the conflict
    admin: ApiClient = server["admin"]
    body = admin.get(f"{API}/watch/releases/{group.id}/history").json()
    shown = [(d["provider"], d["old_value"], d["new_value"], d["confidence"])
             for d in body["dates"] if d["edition_id"] is None]  # fmt: skip
    assert shown == [("deezer", first, elsewhere, "conflicting"), ("musicbrainz", month, first, "conflicting"),
                     ("musicbrainz", first, second, "conflicting"), ("musicbrainz", second, first, "conflicting")]  # fmt: skip
    assert {(c["change_type"], c["field"]) for c in body["changes"]} >= {
        ("update", "date"),
        ("lifecycle", "lifecycle"),
    }
    detail = admin.get(f"{API}/watch/releases/{group.id}").json()
    summary = detail["summary"]
    assert (summary["date"], summary["date_precision"], summary["date_confidence"], summary["lifecycle"]) == (
        first, "day", "conflicting", "scheduled")  # fmt: skip
    sources = {(s["provider"], s["kind"]): s for s in detail["sources"]}
    assert sources[("musicbrainz", "release_group")]["date"] == first and ("deezer", "release") in sources
    # a provider without groups: its own date for it
    assert sources[("deezer", "release")]["date"] == elsewhere
    assert "url" not in json.dumps(detail["sources"])


def test_month_and_year_dates_are_not_out_before_their_period_ends(
    server: dict[str, Any], db: Session, at: dict[str, datetime], seams: Seams, emitted: list[Any],
) -> None:  # fmt: skip
    artist = band(db)
    monitor(db, "sam", artist, mode="full")
    year, month = str(NOW.year), NOW.date().isoformat()[:7]
    by_year = catalog.store_release_group(
        db, "musicbrainz", group_of(mbid(4), "Someday", year), artist_id=artist.id
    )
    by_month = catalog.store_release_group(db, "musicbrainz", group_of(mbid(5), "This Month", month),
                                           artist_id=artist.id)  # fmt: skip
    db.commit()
    assert (by_year.lifecycle, by_year.date_precision, by_month.lifecycle, by_month.date_precision) == (
        "announced", "year", "announced", "month")  # fmt: skip
    assert lifecycle.advance(db) == []  # neither period has ended (WC11)
    # a provider lists the month's release with its whole tracklist: it's out (decisions 8), still dated by month
    tick(at)
    catalog.store_release(db, "musicbrainz", edition_of(mbid(51), "This Month", month, group=mbid(5),
                                                        tracks=[(1, "One", isrc(51), mbrec(51))]))  # fmt: skip
    db.commit()
    assert (by_month.lifecycle, by_month.first_release_date) == ("available", month)
    assert [str(p["release_group_id"]) for e, p in emitted if e == "watch.release_available"] == [
        str(by_month.id)
    ]
    assert [(s["kind"], s["title"]) for s in seams.sent] == [
        ("release_available", "Band released This Month")
    ]
    lifecycle_event = db.scalar(select(CatalogChangeEvent).where(CatalogChangeEvent.change_type == "lifecycle",
                                                                 CatalogChangeEvent.release_group_id == by_month.id))  # fmt: skip
    assert lifecycle_event is not None and lifecycle_event.details["reason"] == "tracklist_listed"
    # the year ends: released (its own day: no time zone stated, so UTC)
    at["now"] = datetime(NOW.year + 1, 1, 1, 0, 30, tzinfo=UTC)
    made = lifecycle.advance(db)
    db.commit()
    assert [(t.release_group_id, t.before, t.after) for t in made] == [(by_year.id, "announced", "released")]
    db.refresh(by_year)
    assert by_year.first_release_date == year and by_year.released_at is not None
    assert seams.sent[-1]["kind"] == "release_available"


# --- 53.9: the lifecycle -------------------------------------------------------------------------------------------


def test_partially_released_then_released_on_its_day(
    server: dict[str, Any], db: Session, at: dict[str, datetime], seams: Seams, emitted: list[Any],
) -> None:  # fmt: skip
    artist = band(db)
    monitor(db, "sam", artist, mode="full")
    when = day(10)
    standard = edition_of(mbid(61), "Tides", when, group=mbid(6))
    tides = catalog.store_release_group(db, "musicbrainz", group_of(mbid(6), "Tides", when, editions=[standard]),
                                        artist_id=artist.id)  # fmt: skip
    db.commit()
    assert tides.lifecycle == "scheduled"
    tick(at)
    japan = edition_of(mbid(62), "Tides (Japan Edition)", day(-1), group=mbid(6), events=[("JP", day(-1))])
    catalog.store_release_group(db, "musicbrainz", group_of(mbid(6), "Tides", when, editions=[standard, japan]),
                                artist_id=artist.id)  # fmt: skip
    db.commit()
    assert tides.lifecycle == "partially_released" and seams.sent == []  # not "released" news yet
    event = db.scalar(select(CatalogChangeEvent).where(CatalogChangeEvent.change_type == "lifecycle",
                                                       CatalogChangeEvent.release_group_id == tides.id))  # fmt: skip
    assert event is not None and (event.old_value, event.new_value, event.details["reason"]) == (
        "scheduled", "partially_released", "edition_released")  # fmt: skip
    # the new edition is a catalog addition (MusicBrainz listed the release's editions before)
    assert db.scalar(select(CatalogChangeEvent).where(CatalogChangeEvent.change_type == "addition",
                                                      CatalogChangeEvent.subject_kind == "edition")) is not None  # fmt: skip
    at["now"] = NOW + timedelta(days=10)
    made = lifecycle.advance(db)
    db.commit()
    assert [(t.before, t.after, t.reason) for t in made] == [
        ("partially_released", "released", "date_passed")
    ]
    assert [s["kind"] for s in seams.sent] == ["release_available"]
    assert [p["lifecycle"] for e, p in emitted if e == "watch.release_available"] == ["released"]
    history = db.scalar(select(CollectionHistory).where(CollectionHistory.action == "release_available"))
    assert (
        history is not None
        and history.user_id == person(db, "sam").id
        and history.release_group_id == tides.id
    )
    assert lifecycle.advance(db) == []  # once


def test_cancelled_and_withdrawn_releases(
    server: dict[str, Any], db: Session, at: dict[str, datetime], seams: Seams, emitted: list[Any],
) -> None:  # fmt: skip
    artist = band(db)
    monitor(db, "sam", artist, mode="full")

    def listing(ident: int, title: str, when: str, status: str = "official") -> ReleaseGroup:
        tick(at)
        found = group_of(mbid(ident), title, when, editions=[
            edition_of(mbid(ident * 10 + 1), title, when, group=mbid(ident), status=status)])  # fmt: skip
        stored = catalog.store_release_group(db, "musicbrainz", found, artist_id=artist.id)
        db.commit()
        return stored

    gone = listing(7, "Gone", day(30))
    assert gone.lifecycle == "scheduled"
    listing(7, "Gone", day(30), status="cancelled")
    assert gone.lifecycle == "cancelled"
    assert [(s["kind"], s["title"]) for s in seams.sent] == [("release_cancelled", "Gone was cancelled")]
    assert seams.rescheduled == [(gone.id, "cancelled")]
    cancelled = [p for e, p in emitted if e == "watch.release_cancelled"]
    assert [(p["previous_lifecycle"], p["lifecycle"]) for p in cancelled] == [("scheduled", "cancelled")]
    old = listing(8, "Old", day(-100))
    assert old.lifecycle == "released"
    listing(8, "Old", day(-100), status="withdrawn")
    assert old.lifecycle == "withdrawn" and seams.sent[-1]["title"] == "Old was withdrawn"
    assert seams.rescheduled[-1] == (old.id, "cancelled")
    # nothing reappears on the release-day step
    at["now"] = NOW + timedelta(days=40)
    assert lifecycle.advance(db) == []
    assert (gone.lifecycle, old.lifecycle) == ("cancelled", "withdrawn")


# --- 53.36: releases indexed late; 53.12 release day ---------------------------------------------------------------


def test_an_old_release_found_late_is_catalog_news_not_a_new_release(
    server: dict[str, Any], db: Session, at: dict[str, datetime], seams: Seams, emitted: list[Any],
    catalogs: dict[str, Fake], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    rebuilt: list[uuid.UUID] = []
    monkeypatch.setattr(refresh, "REBUILDS_PER_RUN", 1)
    monkeypatch.setattr(refresh, "_fetch_tracklist", lambda *a, **k: None)
    monkeypatch.setattr(refresh, "rebuild", lambda db, collection, result, **k: rebuilt.append(collection.id))
    artist = band(db)
    sam_follow = monitor(db, "sam", artist, mode="full")
    lea_follow = monitor(db, "lea", artist, mode="full")
    ref = mb_ref(db, artist)
    ref.fetched_at = utcnow() - timedelta(days=8)
    db.commit()
    catalogs["musicbrainz"].discography = [group_of(mbid(9), "Debut", day(-400)), group_of(mbid(10), "Fresh", day(-3)),
                                           group_of(mbid(11), "Untitled Project", None)]  # fmt: skip
    result = refresh._counts()
    refresh.refresh_reference(db, ref, budget(), result)
    db.commit()
    assert (result["new_releases"], result["upcoming"], result["older_releases"], result["undated_releases"]) == (
        1, 0, 1, 1)  # fmt: skip
    by_title = {
        g.title: g for g in db.scalars(select(ReleaseGroup).where(ReleaseGroup.artist_id == artist.id))
    }
    debut, fresh, undated = by_title["Debut"], by_title["Fresh"], by_title["Untitled Project"]
    assert sorted(p["title"] for e, p in emitted if e == "release.discovered") == [
        "Fresh",
        "Untitled Project",
    ]
    sam, lea = person(db, "sam"), person(db, "lea")
    assert sorted((str(s["user_id"]), s["variant"], s["subject_key"]) for s in seams.sent) == sorted(
        [(str(sam.id), "new_release", item_key("rg", fresh.id)), (str(lea.id), "new_release", item_key("rg", fresh.id))])  # fmt: skip
    additions = {e.release_group_id: e for e in db.scalars(select(CatalogChangeEvent).where(
        CatalogChangeEvent.change_type == "addition", CatalogChangeEvent.subject_kind == "release_group"))}  # fmt: skip
    assert additions[debut.id].is_new_release is False and additions[debut.id].details["kind"] == "older"
    assert additions[fresh.id].is_new_release is True
    assert (
        additions[undated.id].is_new_release is False
        and additions[undated.id].details["date_unknown"] is True
    )
    history = list(
        db.scalars(select(CollectionHistory).where(CollectionHistory.action == "older_release_discovered"))
    )
    assert sorted(str(h.user_id) for h in history) == sorted([str(sam.id), str(lea.id)])
    assert {h.release_group_id for h in history} == {debut.id}
    assert db.scalar(select(func.count()).select_from(CollectionHistory).where(
        CollectionHistory.action == "release_discovered", CollectionHistory.release_group_id == debut.id)) == 0  # fmt: skip
    # requirements for one collection now, the other one on the next pass (WC7)
    assert len(rebuilt) == 1 and len(result["rebuild_deferred"]) == 1
    assert {rebuilt[0], uuid.UUID(result["rebuild_deferred"][0])} == {
        sam_follow.collection_id,
        lea_follow.collection_id,
    }
    # the Discovery Inbox tells them apart
    kinds = {i.release_group_id: i.kind for i in changes.inbox_items(db, sam, since=None, limit=50)}
    assert (kinds[debut.id], kinds[fresh.id], kinds[undated.id]) == (
        "older_release",
        "new_release",
        "catalog_addition",
    )


# --- 53.14: progressive completion; 53.13 acquisition ----------------------------------------------------------------


def test_singles_count_before_album_day_and_nothing_downloads_twice(
    server: dict[str, Any], db: Session, at: dict[str, datetime], seams: Seams,
) -> None:  # fmt: skip
    admin_user = person(db, "admin")
    artist = band(db)
    album_day = day(20)
    album = catalog.store_release_group(db, "musicbrainz", group_of(mbid(12), "Long Player", album_day, editions=[
        edition_of(mbid(121), "Long Player", album_day, group=mbid(12))]), artist_id=artist.id)  # fmt: skip
    catalog.store_release(db, "musicbrainz", edition_of(mbid(121), "Long Player", album_day, group=mbid(12), tracks=[
        (n, f"Song {n}", isrc(n), mbrec(n)) for n in (1, 2, 3)]))  # fmt: skip
    db.commit()
    assert album.lifecycle == "scheduled"
    single = catalog.store_release_group(db, "musicbrainz", group_of(mbid(13), "Song 1", day(-3), kind="single", editions=[
        edition_of(mbid(131), "Song 1", day(-3), group=mbid(13), kind="single")]), artist_id=artist.id)  # fmt: skip
    catalog.store_release(db, "musicbrainz", edition_of(mbid(131), "Song 1", day(-3), group=mbid(13), kind="single",
                                                        tracks=[(1, "Song 1", isrc(1), mbrec(1))]))  # fmt: skip
    db.commit()
    assert single.lifecycle == "available"  # out, with its tracklist listed
    slots = {s.position: s for s in db.scalars(select(ReleaseEditionTrack).join(
        ReleaseEdition, ReleaseEdition.id == ReleaseEditionTrack.edition_id).where(
        ReleaseEdition.release_group_id == album.id))}  # fmt: skip
    assert {p: s.available_since for p, s in slots.items()} == {1: day(-3), 2: album_day, 3: album_day}
    # the album isn't out, its single is: pre-release (WC22), as soon as the single is known
    db.refresh(album)
    assert album.lifecycle == "pre_release"
    event = db.scalar(select(CatalogChangeEvent).where(CatalogChangeEvent.change_type == "lifecycle",
                                                       CatalogChangeEvent.release_group_id == album.id))  # fmt: skip
    assert event is not None and event.details["reason"] == "single_out"
    # the album's collection wants the single's recording now and the rest on album day
    album_collection = release_collection(db, admin_user, album)
    reqs = reqs_of(db, album_collection)
    assert {t: (r.state, r.exclusion_reason) for t, r in reqs.items()} == {
        "Song 1": ("eligible", None), "Song 2": ("excluded", "mode:not_released_yet"),
        "Song 3": ("excluded", "mode:not_released_yet")}  # fmt: skip
    detail = releases.detail(db, admin_user, album.id)
    assert [(t.position, t.state, t.available_since) for t in detail.tracks] == [
        (1, "missing", day(-3)), (2, "upcoming", None), (3, "upcoming", None)]  # fmt: skip
    assert detail.completion is not None
    assert (detail.completion["owned"], detail.completion["released"], detail.completion["total"],
            detail.completion["partial"]) == (0, 1, 3, True)  # fmt: skip
    assert releases.metrics(db, admin_user)["newly_discovered_recordings"] == 1
    # the single's collection wants the same recording: one missing recording, one download
    single_collection = release_collection(db, admin_user, single)
    shared = reqs_of(db, single_collection)["Song 1"].missing_recording_id
    assert shared is not None and reqs_of(db, album_collection)["Song 1"].missing_recording_id == shared
    m = db.get(MissingRecording, shared)
    assert m is not None
    job = DownloadJob(job_key=f"test:{m.id}", provider="youtube", source_kind="video", source_id="single01",
                      source_url="https://www.youtube.com/watch?v=single01", state="downloading")  # fmt: skip
    db.add(job)
    db.flush()
    m.download_job_id, m.status = job.id, "acquiring"
    db.commit()
    answer = acquire.request(db, admin_user, m, collection=album_collection)
    assert answer["outcome"] == "duplicate_avoided"
    # album day: the rest becomes wanted, the single's recording keeps its one download
    at["now"] = datetime.combine(date.fromisoformat(album_day), datetime.min.time(), tzinfo=UTC) + timedelta(
        hours=1
    )
    result = refresh._counts()
    announce._release_day(db, result)
    db.commit()
    assert result["release_day"] == 1 and result["transitions"] >= 1
    db.refresh(album)
    assert album.lifecycle == "available"  # its tracklist is listed
    # the person monitoring the release (its collection) hears it's out
    assert [(s["kind"], s["user_id"]) for s in seams.sent] == [("release_available", admin_user.id)]
    reqs = reqs_of(db, album_collection)
    assert {t: r.state for t, r in reqs.items()} == {
        "Song 1": "eligible",
        "Song 2": "eligible",
        "Song 3": "eligible",
    }
    assert reqs["Song 1"].missing_recording_id == shared
    identity = reqs["Song 1"].identity_key
    assert db.scalar(select(func.count()).select_from(MissingRecording).where(
        MissingRecording.identity_key == identity)) == 1  # fmt: skip
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 1


def test_release_week_searches_follow_the_retry_curve(server: dict[str, Any], db: Session,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services.external_discovery import finding

    monkeypatch.setattr(finding, "find", lambda db, **kw: ([], []))
    today = utcnow().date()

    def recording(title: str, when: str) -> MissingRecording:
        group = ReleaseGroup(title=title, title_key=title.lower(), first_release_date=when)
        db.add(group)
        db.flush()
        edition = ReleaseEdition(
            title=title, release_group_id=group.id, release_date=when, catalog_state="complete"
        )
        db.add(edition)
        db.flush()
        row = MissingRecording(
            identity_key=f"ext:{uuid.uuid4()}", title=title, artist_name="Band", edition_id=edition.id
        )
        db.add(row)
        db.flush()
        return row

    fresh = recording("Fresh", today.isoformat())
    waits = []
    for _ in range(5):
        acquire.search(db, fresh)
        assert fresh.next_retry_at is not None and fresh.last_searched_at is not None
        waits.append(round((fresh.next_retry_at - fresh.last_searched_at).total_seconds() / 3600))
    # 1 h, 6 h, 24 h, 72 h after release (decisions 8), then the normal cadence; the curve's empty searches don't
    # count toward "unavailable"
    assert waits == [1, 6, 24, 72, 24]
    assert fresh.empty_searches == 1 and fresh.status == "missing"
    fresh.next_retry_at = utcnow() - timedelta(minutes=1)
    assert acquire._curve_due(db, fresh, utcnow())
    # outside the release week, and a month date (no release day): the normal cadence
    for row in (
        recording("Older", (today - timedelta(days=30)).isoformat()),
        recording("Someday", today.isoformat()[:7]),
    ):
        acquire.search(db, row)
        assert row.empty_searches == 1 and row.next_retry_at - row.last_searched_at == timedelta(days=1)  # type: ignore[operator]
        assert not acquire._curve_due(db, row, utcnow())


def test_release_week_acquisition_keeps_permissions_and_a_listing_is_never_a_source(
    server: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.services.external_discovery import finding

    monkeypatch.setattr(finding, "find", lambda db, **kw: ([], []))
    today = utcnow().date().isoformat()
    group = ReleaseGroup(title="Fresh", title_key="fresh", first_release_date=today, lifecycle="available")
    db.add(group)
    db.flush()
    edition = ReleaseEdition(
        title="Fresh", release_group_id=group.id, release_date=today, catalog_state="complete"
    )
    db.add(edition)
    db.flush()
    rows = [MissingRecording(identity_key=f"ext:{uuid.uuid4()}", title=f"Fresh {n}", artist_name="Band",
                             edition_id=edition.id) for n in (1, 2)]  # fmt: skip
    db.add_all(rows)
    db.commit()
    # no acquisition.request: a wishlist entry, nothing downloaded
    sam = person(db, "sam")
    assert not sam.has_permission("acquisition.request")
    assert acquire.request(db, sam, rows[0])["outcome"] == "wishlisted"
    # an administrator asks: the catalog listing isn't a source, so nothing is requested until one is found
    answer = acquire.request(db, person(db, "admin"), rows[1])
    assert answer["outcome"] == "no_source"
    assert rows[1].next_retry_at - rows[1].last_searched_at == timedelta(hours=1)  # type: ignore[operator]
    db.commit()
    assert db.scalar(select(func.count()).select_from(DownloadJob)) == 0


def test_a_quality_fallback_goes_to_quality_once_and_the_second_collection_shares_the_download(
    server: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from sonara.models import QualityWatch
    from sonara.services.external_discovery import wishlist
    from sonara.services.quality import candidates
    from sonara.services.quality import collections as qc

    admin: ApiClient = server["admin"]
    profile = QualityProfile(name="Lossless, temporary fallbacks", scope="system",
                             settings={"fallback": {"mode": "temporary"}})  # fmt: skip
    db.add(profile)
    db.commit()
    r = admin.post(f"{API}/collection-profiles", json={"name": "Quality wanted",
                                                       "settings": {"quality": {"profile_id": str(profile.id)}}})  # fmt: skip
    assert r.status_code == 201, r.text
    cprofile = r.json()["id"]
    ids = []
    for name in ("Fresh releases", "Everything by Band"):
        r = admin.post(f"{API}/collections", json={"kind": "custom", "name": name})
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
        assert admin.patch(f"{API}/collections/{ids[-1]}", json={"profile_id": cprofile}).status_code == 200
    first, second = (db.get(Collection, uuid.UUID(i)) for i in ids)
    assert first is not None and second is not None
    source = {"url": "https://www.youtube.com/watch?v=fallback01", "authorized": True, "score": 95, "fits": True,
              "title": "Fresh Song"}  # fmt: skip
    m = MissingRecording(identity_key=f"isrc:{isrc(99)}", title="Fresh Song", artist_name="Band",
                         source_candidates=[source], last_searched_at=utcnow())  # fmt: skip
    db.add(m)
    db.commit()
    monkeypatch.setattr(candidates, "select_for_acquisition", lambda found, p: {
        "decision": "temporary", "entry": source, "reason": "Only a lossy source so far."}, raising=False)  # fmt: skip
    asked: list[dict[str, Any]] = []

    def acquire_stub(db: Session, user: User, item: Any, url: str, **kw: Any) -> None:
        job = DownloadJob(job_key=f"test:{url}", provider="youtube", source_kind="video", source_id="fallback01",
                          source_url=url, state="queued", origin=kw.get("origin"), requested_by_id=user.id)  # fmt: skip
        db.add(job)
        db.flush()
        item.download_job_id = job.id
        asked.append({"url": url, **kw})

    monkeypatch.setattr(wishlist, "acquire", acquire_stub)
    admin_user = person(db, "admin")
    assert acquire.request(db, admin_user, m, collection=first)["outcome"] == "requested"
    assert acquire.request(db, admin_user, m, collection=second)["outcome"] == "duplicate_avoided"
    db.commit()
    assert len(asked) == 1 and asked[0]["origin"]["quality_fallback"] is True
    # it arrives: Quality's one upgrade queue gets one entry, whichever collections wanted it
    artist = band(db)
    track = library_track(db, server["root_id"], "Fresh Song", artist=artist, code=isrc(99))
    origin = dict(asked[0]["origin"])
    assert qc.after_acquired(db, first, [track.id], fallbacks={track.id: origin}) == 1
    qc.after_acquired(db, second, [track.id], fallbacks={track.id: origin})
    db.commit()
    entries = list(db.scalars(select(QualityWatch).where(QualityWatch.track_id == track.id)))
    assert [(e.status, e.reason) for e in entries] == [("active", "temporary_fallback")]


# --- 53.15: regional availability ------------------------------------------------------------------------------------


def test_release_events_become_regional_rows_in_the_persons_order(
    server: dict[str, Any], db: Session, at: dict[str, datetime],
) -> None:  # fmt: skip
    artist = band(db)
    when = day(5)

    def listing(first_events: list[tuple[str, str | None]]) -> ReleaseGroup:
        stored = catalog.store_release_group(db, "musicbrainz", group_of(mbid(14), "Worldwide", day(-2), editions=[
            edition_of(mbid(141), "Worldwide", day(-2), group=mbid(14), events=first_events),
            edition_of(mbid(142), "Worldwide (Deluxe)", when, group=mbid(14), events=[("JP", when), ("US", day(30))]),
        ]), artist_id=artist.id)  # fmt: skip
        db.commit()
        return stored

    group = listing([("JP", day(-2)), ("XW", when), ("GB", when), ("DE", None)])
    rows = list(
        db.scalars(select(ReleaseAvailability).where(ReleaseAvailability.release_group_id == group.id))
    )
    assert sorted((r.region, r.available_from or "", r.state, r.provider) for r in rows) == [
        ("DE", "", "available", "musicbrainz"), ("GB", when, "scheduled", "musicbrainz"),
        ("JP", day(-2), "available", "musicbrainz"), ("JP", when, "scheduled", "musicbrainz"),
        ("US", day(30), "scheduled", "musicbrainz"), ("XW", when, "scheduled", "musicbrainz")]  # fmt: skip
    sam = person(db, "sam")
    preferences.update(db, sam, {"regions": ["US", "JP"]})
    db.commit()
    regions = availability.for_release(db, sam, group.id)
    assert [(r.region, r.state, r.available_from, r.preferred) for r in regions] == [
        ("US", "scheduled", day(30), True), ("JP", "available", day(-2), True), ("XW", "scheduled", when, False),
        ("GB", "scheduled", when, False), ("DE", "available", None, False)]  # fmt: skip
    # a region nobody listed stays unknown: no row
    assert "FR" not in {r.region for r in regions}
    # a profile's regions come first (the profile of sam's follow of the artist), then the preferences'
    uk_first = CollectionProfile(owner_id=sam.id, created_by_id=sam.id, scope="personal", name="UK first",
                                 settings={"regions": ["GB"]}, origin="user")  # fmt: skip
    db.add(uk_first)
    db.flush()
    db.add(FollowedArtist(user_id=sam.id, name=artist.name, name_key=artist.name.lower(), artist_id=artist.id,
                          followed=True, followed_at=utcnow(), profile_id=uk_first.id))  # fmt: skip
    db.commit()
    assert availability.preferred_regions(db, sam, group) == ["GB", "US", "JP"]
    ordered = [(r.region, r.preferred) for r in availability.for_release(db, sam, group.id)]
    assert ordered[:4] == [("GB", True), ("US", True), ("JP", True), ("XW", False)]
    # someone else's profile and follow don't change their order
    assert next(r.region for r in availability.for_release(db, person(db, "admin"), group.id)) == "XW"
    # dates pass between refreshes; a listing that drops a region drops its row
    at["now"] = NOW + timedelta(days=5)
    tick(at)
    listing([("JP", day(-2)), ("XW", when), ("GB", when)])
    admin: ApiClient = server["admin"]
    items = admin.get(f"{API}/watch/releases/{group.id}/availability").json()["items"]
    states = {i["region"]: i["state"] for i in items}
    assert states == {"XW": "available", "GB": "available", "JP": "available", "US": "scheduled"}
    detail = admin.get(f"{API}/watch/releases/{group.id}").json()
    assert [r["region"] for r in detail["regions"]] == [i["region"] for i in items]


# --- 53.16: tracklist changes, labels, artwork, listings that go away ------------------------------------------------


def test_tracklist_changes_labels_artwork_and_a_listing_that_went_away(
    server: dict[str, Any], db: Session, at: dict[str, datetime], catalogs: dict[str, Fake],
) -> None:  # fmt: skip
    artist = band(db)
    when = day(15)
    catalog.store_release_group(db, "musicbrainz", group_of(mbid(15), "Changes", when, editions=[
        edition_of(mbid(151), "Changes", when, group=mbid(15))]), artist_id=artist.id)  # fmt: skip
    three = [(n, f"Song {n}", isrc(150 + n), mbrec(150 + n)) for n in (1, 2, 3)]

    def store(tracks: list[tuple[Any, ...]], **kw: Any) -> ReleaseEdition:
        tick(at)
        stored = catalog.store_release(db, "musicbrainz", edition_of(mbid(151), "Changes", when, group=mbid(15),
                                                                     tracks=tracks, **kw))  # fmt: skip
        db.commit()
        return stored

    def events(**where: Any) -> list[CatalogChangeEvent]:
        stmt = select(CatalogChangeEvent).where(
            *(getattr(CatalogChangeEvent, k) == v for k, v in where.items())
        )
        return list(db.scalars(stmt.order_by(CatalogChangeEvent.observed_at)))

    edition = store(
        three, label="Warp Records", catalog_number="WARP001", artwork="https://coverartarchive.org/a.jpg"
    )
    assert (edition.label, edition.catalog_number) == ("Warp Records", "WARP001")
    # an upcoming release's first tracklist is news
    assert [(e.subject_kind, e.field) for e in events(change_type="addition")] == [("edition", "tracklist")]
    store([*three, (4, "Song 4", isrc(154), mbrec(154))], label="Warp Records")
    added = events(change_type="addition", subject_kind="track")
    assert len(added) == 1 and added[0].details["positions"] == [
        {"disc": 1, "position": 4, "title": "Song 4"}
    ]
    store(
        three, label="Warp", artwork="https://coverartarchive.org/b.jpg"
    )  # position 4 dropped before release
    removed = events(change_type="update", subject_kind="track")
    assert len(removed) == 1 and removed[0].details["removed"] == [
        {"disc": 1, "position": 4, "title": "Song 4"}
    ]
    assert [(e.field, e.old_value, e.new_value) for e in events(change_type="correction", field="label")] == [
        ("label", "Warp Records", "Warp")]  # fmt: skip
    artwork = events(field="artwork")
    assert len(artwork) == 1 and "http" not in json.dumps([artwork[0].old_value, artwork[0].new_value,
                                                          artwork[0].details])  # fmt: skip
    store([three[0], (2, "Song 2", isrc(152), mbrec(152), "Band & Guest"), three[2]])
    credits = events(change_type="correction", field="credits")
    assert len(credits) == 1 and credits[0].details["positions"][0]["new"] == "Band & Guest"
    # an old release's first tracklist isn't news
    catalog.store_release_group(db, "musicbrainz", group_of(mbid(16), "Classic", day(-900), editions=[
        edition_of(mbid(161), "Classic", day(-900), group=mbid(16))]), artist_id=artist.id)  # fmt: skip
    catalog.store_release(db, "musicbrainz", edition_of(mbid(161), "Classic", day(-900), group=mbid(16),
                                                        tracks=[(1, "Old Song", isrc(160), mbrec(160))]))  # fmt: skip
    db.commit()
    classic = db.scalar(select(ReleaseGroup).where(ReleaseGroup.title == "Classic"))
    assert classic is not None and events(release_group_id=classic.id, change_type="addition") == []
    # the service no longer lists the edition: a removal event; the edition and its tracklist stay
    ref = db.get(ExternalCatalogReference, ("musicbrainz", "release", mbid(151)))
    assert ref is not None and ref.state == "ok"
    assert catalog.fetch_release(db, edition, budget=budget()) is False
    db.commit()
    [gone] = events(change_type="removal")
    assert (gone.subject_kind, gone.field, gone.edition_id) == ("edition", "listing", edition.id)
    assert db.scalar(select(func.count()).select_from(ReleaseEditionTrack).where(
        ReleaseEditionTrack.edition_id == edition.id)) == 3  # fmt: skip


# --- the release queries and content restrictions (WX22) -------------------------------------------------------------


def test_release_queries_filter_page_and_respect_restrictions(
    server: dict[str, Any], db: Session, at: dict[str, datetime],
) -> None:  # fmt: skip
    admin: ApiClient = server["admin"]
    clean, rude = band(db, "Clean Band"), band(db, "Rude Band")
    library_track(db, server["root_id"], "Nice", artist=clean)
    library_track(db, server["root_id"], "Naughty", artist=rude, explicit=True)
    db.commit()
    monitor(db, "admin", clean, mode="full")
    later_year = str(NOW.year + 2)

    def store(ident: int, title: str, when: str, artist: Artist | None, **kw: Any) -> ReleaseGroup:
        editions = kw.pop("editions", None)
        found = group_of(
            mbid(ident), title, when, owner=artist.name if artist else "Stranger", editions=editions, **kw
        )
        stored = catalog.store_release_group(
            db, "musicbrainz", found, artist_id=artist.id if artist else None
        )
        db.commit()
        return stored

    nice = store(17, "Nice Album", day(10), clean, genres=["IDM"], editions=[
        edition_of(mbid(171), "Nice Album", day(10), group=mbid(17), label="Warp Records", owner="Clean Band")])  # fmt: skip
    rude_album = store(18, "Rude Album", day(-5), rude)
    outside = store(19, "Outside Album", day(40), None)
    explicit = store(20, "Explicit Only", day(-50), clean, editions=[
        edition_of(mbid(201), "Explicit Only (Explicit)", day(-50), group=mbid(20), owner="Clean Band")])  # fmt: skip
    single = store(21, "Single Thing", later_year, clean, kind="single")
    every = {nice.id, rude_album.id, outside.id, explicit.id, single.id}

    def titles(api: ApiClient, **params: Any) -> list[str]:
        r = api.get(f"{API}/watch/releases", params=params)
        assert r.status_code == 200, r.text
        return [i["title"] for i in r.json()["items"]]

    assert set(titles(admin)) == {
        "Nice Album",
        "Rude Album",
        "Outside Album",
        "Explicit Only",
        "Single Thing",
    }
    assert titles(admin, lifecycle="scheduled", sort="date") == ["Nice Album", "Outside Album"]
    assert set(titles(admin, upcoming="true")) == {"Nice Album", "Outside Album", "Single Thing"}
    assert titles(admin, confirmed="false") == ["Single Thing"]  # a year: provisional
    assert set(titles(admin, confirmed="true")) == {
        "Nice Album",
        "Rude Album",
        "Outside Album",
        "Explicit Only",
    }
    assert titles(admin, primary_type="single") == ["Single Thing"]
    assert set(titles(admin, followed="true")) == {"Nice Album", "Explicit Only", "Single Thing"}
    assert set(titles(admin, artist_id=str(clean.id))) == {"Nice Album", "Explicit Only", "Single Thing"}
    assert titles(admin, label="warp") == ["Nice Album"] and titles(admin, genre="IDM") == ["Nice Album"]
    assert titles(admin, date_from=day(1), date_to=day(30)) == ["Nice Album"]
    assert titles(admin, q="outside") == ["Outside Album"]
    assert admin.get(f"{API}/watch/releases", params={"lifecycle": "nope"}).status_code == 422
    # keyset pages, oldest date first
    seen: list[str] = []
    cursor = None
    for _ in range(5):
        params: dict[str, Any] = {"sort": "date", "limit": 2, **({"cursor": cursor} if cursor else {})}
        body = admin.get(f"{API}/watch/releases", params=params).json()
        seen += [i["title"] for i in body["items"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert seen == ["Explicit Only", "Rude Album", "Nice Album", "Outside Album", "Single Thing"]
    first = admin.get(f"{API}/watch/releases", params={"q": "nice"}).json()["items"][0]
    assert (first["followed"], first["monitored"], first["owned"], first["date_precision"]) == (
        True,
        True,
        False,
        "day",
    )
    # someone who hides explicit music sees neither the artist with only explicit tracks nor a release whose every
    # edition is explicit, in lists, details, history or availability
    kid = person(db, "kid")
    kid.restrictions = {"hide_explicit": True}
    db.commit()
    kid_client, kid_api = _as(server["app"], "kid")
    try:
        assert set(titles(kid_api)) == {"Nice Album", "Outside Album", "Single Thing"}
        for hidden in (rude_album, explicit):
            for suffix in ("", "/history", "/availability"):
                assert kid_api.get(f"{API}/watch/releases/{hidden.id}{suffix}").status_code == 404
        assert kid_api.get(f"{API}/watch/releases/{nice.id}").status_code == 200
    finally:
        kid_client.__exit__(None, None, None)
    assert {s.release_group_id for s in releases.summaries(db, kid, list(every))} == {
        nice.id,
        outside.id,
        single.id,
    }
    assert not releases.may_see(db, kid, rude_album) and releases.may_see(db, kid, outside)


def test_change_event_details_are_plain_text(server: dict[str, Any], db: Session) -> None:
    """Provider strings in catalog change events (track titles, credit names, edition labels) reach the Discovery
    Inbox and the activity log: they're stored as plain text of at most 300 characters (5.14)."""
    group = ReleaseGroup(title="Night", title_key="night", primary_type="album")
    db.add(group)
    db.flush()
    edition = ReleaseEdition(release_group_id=group.id, title="Night")
    db.add(edition)
    db.flush()
    event_id = catalog._changed(
        db, "correction", "edition", ("correction", "edition", edition.id, "label", "x"), group=group, edition=edition,
        field="label", old="<b>Old</b> Label", new="<script>alert(1)</script>Night Label",
        details={"positions": [{"title": "<i>Song</i> one", "n": 1}], "credits": ["<a href='x'>Ana</a>"],
                 "label": "L" * 400},
    )  # fmt: skip
    row = db.get(CatalogChangeEvent, event_id)
    assert row is not None
    assert (row.old_value, row.new_value) == ("Old Label", "Night Label")
    assert row.details["positions"] == [{"title": "Song one", "n": 1}] and row.details["credits"] == ["Ana"]
    assert len(row.details["label"]) <= 300
