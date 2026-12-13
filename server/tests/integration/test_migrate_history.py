"""Sonara Migration (Phase 38), builder MH: imported listening history and play counts through the real engine.

Exact timestamps (Spotify's end times turned into start times, the precision kept), unknown durations never counted
as listening time, play counts kept as counts (150 plays stay 150 plays) and combined with native plays without
double counting, conservative dedupe across ListenBrainz, Last.fm and Spotify (genuine repeats kept, ambiguous plays
separate or in review), idempotent re-runs, the imported-history preference across statistics, Rewind and a direct
reader, years before 2000, stale Rewind reports, milestones that only native plays earn, one event per batch (none per
play), rollback, ``/me/history`` labels, and the memory a large import uses.

Identity matching (builder MI) isn't merged yet: ``tests.history_helpers.by_title_and_isrc`` stands in for it.
"""

from __future__ import annotations

import io
import json
import os
import socket
import time
import tracemalloc
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.db.session import get_sessionmaker
from sonara.models import (
    ImportedPlayStatistic,
    LibraryScan,
    ListeningEvent,
    ListeningEventSource,
    MigrationJob,
    MigrationJobStage,
    MigrationPlan,
    MigrationReviewItem,
    MigrationSource,
    RewindReport,
    Track,
    User,
    UserTrackStatistics,
)
from sonara.services import hooks, playback, privacy
from sonara.services.flow import entities
from sonara.services.library import scanner
from sonara.services.migrate import aggregates, engine, history, journal, plans, sources, uploads
from sonara.services.migrate.adapters import lastfm as lastfm_adapter
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CategoryEstimate,
    ConnectionResult,
    Page,
    Scope,
    Support,
)
from sonara.services.migrate.records import AggregateRecord, ListenRecord, TrackRecord
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.history_helpers import by_title_and_isrc

pytestmark = pytest.mark.integration
API = "/api/v1"
SONGS = {  # title: (artist, seconds)
    "Teardrop": ("Massive Attack", 330),
    "Roads": ("Portishead", 300),
    "Dancing Queen": ("ABBA", 230),
    "Waterloo": ("ABBA", 165),
}


# --- a source that hands the engine exactly the records a test wants ----------------------------------------------


class _Feed(BaseAdapter):
    """A personal source whose records are whatever ``FEEDS[account_ref]`` holds (a list, or a callable returning an
    iterator for very large feeds). Pages of ``PAGE`` records; nothing is contacted."""

    id: ClassVar[str] = "history_feed"
    name: ClassVar[str] = "History feed"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("username",)
    categories: ClassVar[dict[str, Support]] = {"history": Support("full"), "play_counts": Support("full")}
    FEEDS: ClassVar[dict[str, Any]] = {}
    PAGE: ClassVar[int] = 1000

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        return ConnectionResult(ok=True, account_ref=ctx.source.account_ref)

    def _records(self, ctx: AdapterContext, category: str) -> Iterator[Any]:
        feed = self.FEEDS.get(ctx.source.account_ref or "", [])
        wanted = ListenRecord if category == "history" else AggregateRecord
        for record in feed() if callable(feed) else feed:
            if isinstance(record, wanted):
                yield record

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        feed = self.FEEDS.get(ctx.source.account_ref or "", [])
        return CategoryEstimate(category=category, records=None if callable(feed) else sum(
            1 for _ in self._records(ctx, category)))  # fmt: skip

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        start = int((cursor or {}).get("n", 0))
        page: list[Any] = []
        n = 0
        for n, record in enumerate(self._records(ctx, category), start=1):
            if n <= start:
                continue
            page.append(record)
            if len(page) == self.PAGE:
                yield Page(records=page, cursor={"n": n})
                page = []
        yield Page(records=page, cursor=None)


@pytest.fixture
def feed() -> Iterator[dict[str, Any]]:
    registry.register(_Feed())
    _Feed.FEEDS = {}
    try:
        yield _Feed.FEEDS
    finally:
        registry.unregister("history_feed")
        _Feed.FEEDS = {}


def listen(title: str, at: datetime, *, sid: str | None = None, played_ms: int | None = None,
           precision: str = "second", counted: bool | None = None) -> ListenRecord:  # fmt: skip
    artist = SONGS.get(title, ("Nobody", 0))[0]
    return ListenRecord(source_event_id=sid or f"{title}@{at.isoformat()}", started_at=at,
                        track=TrackRecord(source_id=title, title=title, artists=[artist]), time_precision=precision,  # type: ignore[arg-type]
                        played_ms=played_ms, counted=counted)  # fmt: skip


def counts(title: str, plays: int, as_of: datetime, *, skips: int = 0) -> AggregateRecord:
    artist = SONGS[title][0]
    return AggregateRecord(source_key=f"track:{title}", track=TrackRecord(source_id=title, title=title, artists=[artist]),
                           as_of=as_of, play_count=plays, skip_count=skips, last_played_at=as_of - timedelta(days=1))  # fmt: skip


# --- the library and helpers ----------------------------------------------------------------------------------------


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    for i, (title, (artist, seconds)) in enumerate(SONGS.items()):
        make_mp3(music_dir / f"{i}.mp3", title=title, artist=artist, album=f"{artist} LP", seconds=seconds)
    admin = complete_setup(client)
    assert admin.post(f"{API}/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    tracks = {t.title: t.id for t in db.scalars(select(Track))}
    resolved = by_title_and_isrc(monkeypatch)
    return {"admin": admin, "user": user, "user_id": user.id, "tracks": tracks, "resolved": resolved}


def native(
    db: Session, user_id: uuid.UUID, track_id: uuid.UUID, at: datetime, *, played_ms: int = 200_000
) -> None:
    db.add(ListeningEvent(user_id=user_id, track_id=track_id, client_event_id=f"native-{uuid.uuid4()}", started_at=at,
                          ended_at=at + timedelta(milliseconds=played_ms), played_ms=played_ms, duration_ms=played_ms,
                          counted=True, completed=True))  # fmt: skip


def source(db: Session, user: User, adapter: str, account: str | None = None, *, upload_ids: list[uuid.UUID] | None = None,
           name: str | None = None) -> MigrationSource:  # fmt: skip
    return sources.create(db, user, adapter=adapter, name=name or f"{adapter} {account or ''}".strip(),
                          account_ref=account, upload_ids=upload_ids)  # fmt: skip


def plan_for(db: Session, user: User, src: MigrationSource, categories: dict[str, Any]) -> MigrationPlan:
    return plans.create(db, user, source_id=src.id, categories=categories)


def run(
    db: Session, user: User, plan: MigrationPlan, *, kind: str = "import", expect: str = "completed"
) -> MigrationJob:
    """A job of the plan through the real engine: preview, approval of what the preview showed, the work."""
    job = engine.create_job(db, plan, user, kind=kind)
    db.commit()
    assert engine.run(job.id, worker_id="test") == "ready"
    db.expire_all()
    job = db.get(MigrationJob, job.id)
    assert job is not None and job.preview_fingerprint
    engine.approve(db, job, user, preview_fingerprint=job.preview_fingerprint)
    db.commit()
    outcome = engine.run(job.id, worker_id="test")
    db.expire_all()
    done = db.get(MigrationJob, job.id)
    assert done is not None
    if outcome != expect:
        failures = [(st.stage, st.category, st.error, st.failures) for st in
                    db.scalars(select(MigrationJobStage).where(MigrationJobStage.job_id == job.id))]  # fmt: skip
        raise AssertionError(f"{outcome} != {expect}: {done.error} {failures}")
    return done


def history_plan(db: Session, user: User, src: MigrationSource, **options: Any) -> MigrationPlan:
    return plan_for(db, user, src, {"history": {"enabled": True, "options": options}})


def events_of(db: Session, user_id: uuid.UUID) -> list[ListeningEvent]:
    return list(db.scalars(select(ListeningEvent).where(ListeningEvent.user_id == user_id)
                           .order_by(ListeningEvent.started_at, ListeningEvent.created_at)))  # fmt: skip


def stat(db: Session, user_id: uuid.UUID, track_id: uuid.UUID) -> UserTrackStatistics | None:
    db.expire_all()
    return db.get(UserTrackStatistics, (user_id, track_id))


def overview(admin: ApiClient, **params: Any) -> dict[str, Any]:
    r = admin.get(f"{API}/statistics/overview", params=params)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Every hook event, as if something listened to all of them."""
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        hooks, "emit", lambda db, event_type, payload, **_: seen.append((event_type, payload))
    )
    monkeypatch.setattr(hooks, "wanted", lambda db, event_type: True)
    return seen


# --- Spotify: exact times, precision, unknown durations, stale Rewind, /me/history -------------------------------


def _spotify_extended(entries: list[tuple[str, str, int, bool | None]]) -> bytes:
    rows = []
    for title, ended, ms, skipped in entries:
        artist = SONGS[title][0]
        rows.append({"ts": ended, "username": "secret-user", "platform": "Android OS 14 (Pixel)", "ms_played": ms,
                     "conn_country": "SE", "ip_addr_decrypted": "203.0.113.9", "user_agent_decrypted": "Agent",
                     "master_metadata_track_name": title, "master_metadata_album_artist_name": artist,
                     "master_metadata_album_album_name": f"{artist} LP",
                     "spotify_track_uri": f"spotify:track:{(title.replace(' ', '') * 6)[:22]}", "episode_name": None,
                     "episode_show_name": None, "spotify_episode_uri": None, "reason_start": "trackdone",
                     "reason_end": "trackdone", "shuffle": False, "skipped": skipped, "offline": False,
                     "incognito_mode": False})  # fmt: skip
    return json.dumps(rows).encode()


def test_spotify_history_keeps_exact_times_precision_and_goes_stale_in_rewind(
    lib: dict[str, Any], db: Session, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    admin, user, tracks = lib["admin"], lib["user"], lib["tracks"]
    # 2021: six native plays in June make a Rewind, stored once looked at
    for day in range(6):
        native(db, user.id, tracks["Roads"], datetime(2021, 6, 1 + day, 20, tzinfo=UTC))
    privacy.rebuild_track_statistics(db, user.id)
    db.commit()
    year = admin.get(f"{API}/rewind/2021").json()
    assert (year["stored"], year["stale"], year["totals"]["plays"]) == (True, False, 6)
    june = admin.get(f"{API}/rewind/2021-06").json()
    assert june["stored"] and not june["stale"]

    extended = _spotify_extended([
        ("Dancing Queen", "2021-03-01T12:03:30Z", 210_000, None),  # ended 12:03:30 after 210 s: began 12:00:00
        ("Waterloo", "2021-03-01T12:04:00.000Z", 4_512, True),  # a skip, 4.5 s
    ])  # fmt: skip
    account = json.dumps([{"endTime": "2021-03-02 21:15", "artistName": "ABBA", "trackName": "Dancing Queen",
                           "msPlayed": 185_000}]).encode()  # fmt: skip
    rows = [uploads.receive(db, user, "Streaming_History_Audio_2021_0.json", io.BytesIO(extended))]
    spotify = source(db, user, "spotify_export", upload_ids=[u.id for u in rows], name="Spotify export")
    minute_rows = [uploads.receive(db, user, "StreamingHistory_music_0.json", io.BytesIO(account))]
    minutes = source(
        db, user, "spotify_export", upload_ids=[u.id for u in minute_rows], name="Spotify account data"
    )
    db.commit()
    emitted.clear()
    job = run(db, user, history_plan(db, user, spotify))
    assert (job.counters["imported"], job.counters["failed"]) == (2, 0)
    # one migration.records_imported for the batch; no playback or listening event per play
    types = [t for t, _ in emitted]
    assert types.count("migration.records_imported") == 1
    assert not [t for t in types if t.startswith(("listening.", "playback.", "track."))]

    queen, waterloo = [e for e in events_of(db, user.id) if e.origin is not None]
    assert queen.started_at == datetime(2021, 3, 1, 12, 0, 0, tzinfo=UTC)
    assert (queen.played_ms, queen.duration_source, queen.time_precision) == (210_000, "source", "second")
    assert queen.counted and queen.origin == "migration" and queen.migration_source_id == spotify.id
    assert queen.device_label == "Android OS 14 (Pixel)" and queen.track_id == tracks["Dancing Queen"]
    # exact to the millisecond
    assert waterloo.started_at == datetime(2021, 3, 1, 12, 3, 55, 488_000, tzinfo=UTC)
    assert waterloo.skipped and not waterloo.counted  # 4.5 s of 165 s: Sonara's own rule
    assert (waterloo.title_snapshot, waterloo.artist_snapshot) == (None, None)  # matched: no snapshot names

    # account data: names only, to the minute
    run(db, user, history_plan(db, user, minutes))
    minute = next(e for e in events_of(db, user.id) if e.migration_source_id == minutes.id)
    assert (
        minute.started_at == datetime(2021, 3, 2, 21, 11, 55, tzinfo=UTC)
        and minute.time_precision == "minute"
    )

    # the stored 2021 report is stale; June's isn't (no imported plays in June)
    year = admin.get(f"{API}/rewind/2021").json()
    assert (year["stale"], year["totals"]["plays"]) == (True, 6) and year["stale_at"]
    assert not admin.get(f"{API}/rewind/2021-06").json()["stale"]
    march = db.scalar(
        select(RewindReport).where(RewindReport.user_id == user.id, RewindReport.period_key == "2021")
    )
    assert march is not None and march.stale_at is not None
    # "Update with imported history"
    updated = admin.post(f"{API}/rewind/2021/regenerate").json()
    assert (updated["stale"], updated["totals"]["plays"]) == (False, 8)  # Waterloo's skip isn't a play
    assert updated["coverage"]["imported_events"] == 3

    # statistics say where the numbers come from
    stats = overview(admin, range="all")
    cov = stats["coverage"]
    assert (cov["native_events"], cov["imported_events"], cov["unknown_duration_events"]) == (6, 3, 0)
    assert stats["listening_ms"] == 6 * 200_000 + 210_000 + 4_512 + 185_000
    # /me/history labels imported plays
    items = admin.get(f"{API}/me/history", params={"limit": 50}).json()["items"]
    imported = [i for i in items if i["imported"]]
    assert {i["imported_from"] for i in imported} == {"Spotify export", "Spotify account data"}
    assert {i["time_precision"] for i in imported} == {"second", "minute"} and all(
        i["duration_known"] for i in imported
    )
    assert not any(i["imported"] for i in items if i["track"]["title"] == "Roads")


def test_unknown_durations_are_plays_without_listening_time(
    lib: dict[str, Any], db: Session, feed: dict[str, Any]
) -> None:
    admin, user = lib["admin"], lib["user"]
    at = datetime(2026, 2, 1, 10, tzinfo=UTC)
    feed["me"] = [listen("Teardrop", at + timedelta(hours=i)) for i in range(4)]
    feed["me"].append(listen("Not In Library", at + timedelta(hours=9)))
    src = source(db, user, "history_feed", "me", name="Scrobbles")
    db.commit()
    job = run(db, user, history_plan(db, user, src))
    assert job.counters["imported"] == 5
    events = events_of(db, user.id)
    assert all(e.played_ms == 0 and e.duration_source == "unknown" and e.counted for e in events)
    assert events[-1].track_id is None and events[-1].title_snapshot == "Not In Library"
    stats = overview(admin, range="all")
    assert (stats["plays"], stats["listening_ms"]) == (5, 0)
    cov = stats["coverage"]
    assert (cov["unknown_duration_events"], cov["unknown_duration_plays"], cov["unmatched_events"]) == (
        5,
        5,
        1,
    )
    length = db.scalar(select(Track.duration_ms).where(Track.id == lib["tracks"]["Teardrop"]))
    assert cov["estimated_listening_ms"] == 4 * length  # the tracks' lengths, labelled as an estimate
    assert "unknown_durations" in cov["notes"] and cov["incomplete"]
    teardrop = stat(db, user.id, lib["tracks"]["Teardrop"])
    assert teardrop is not None and (teardrop.play_count, teardrop.total_listened_ms) == (4, 0)


# --- play counts: counts stay counts, combined with native plays without double counting -------------------------


def test_play_counts_stay_counts_and_combine_with_native_plays(
    lib: dict[str, Any], db: Session, feed: dict[str, Any], emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    admin, user, tracks = lib["admin"], lib["user"], lib["tracks"]
    teardrop = tracks["Teardrop"]
    june = datetime(2026, 6, 1, tzinfo=UTC)
    feed["one"] = [counts("Teardrop", 150, june, skips=3), counts("Roads", 9, june)]
    one = source(db, user, "history_feed", "one", name="Counts one")
    db.commit()
    plan = plan_for(db, user, one, {"play_counts": {"enabled": True}})
    job = run(db, user, plan)
    assert job.counters["imported"] == 2
    assert db.scalar(select(func.count()).select_from(ListeningEvent)) == 0  # no plays invented
    row = stat(db, user.id, teardrop)
    assert row is not None and (row.play_count, row.imported_play_count, row.skip_count) == (150, 150, 3)
    assert not [t for t, _ in emitted if t == "listening.milestone"]
    stats = overview(admin, range="all")
    assert stats["plays"] == 0  # no dates: never in a period's numbers
    assert stats["coverage"]["imported_aggregates"] == {
        "plays": 159,
        "tracks": 2,
        "sources": 1,
        "counted": True,
    }
    assert "undated_plays" in stats["coverage"]["notes"]

    # native plays: one before the counts were taken (already in them), two after
    native(db, user.id, teardrop, june - timedelta(days=10))
    native(db, user.id, teardrop, june + timedelta(days=10))
    native(db, user.id, teardrop, june + timedelta(days=11))
    privacy.rebuild_track_statistics(db, user.id)
    db.commit()
    row = stat(db, user.id, teardrop)
    assert row is not None and (row.play_count, row.imported_play_count) == (152, 149)

    # a second source holding the same plays: the larger total wins, they're not summed
    feed["two"] = [counts("Teardrop", 100, june)]
    two = source(db, user, "history_feed", "two", name="Counts two")
    db.commit()
    run(db, user, plan_for(db, user, two, {"play_counts": {"enabled": True}}))
    row = stat(db, user.id, teardrop)
    assert row is not None and row.play_count == 152

    # re-running with the same counts changes nothing; older counts never overwrite newer ones; newer ones update
    again = run(db, user, plan)
    assert (again.counters["imported"], again.counters["merged"], again.counters["skipped"]) == (0, 0, 2)
    feed["one"] = [counts("Teardrop", 140, june - timedelta(days=5))]
    run(db, user, plan)
    row = stat(db, user.id, teardrop)
    assert row is not None and row.play_count == 152
    august = datetime(2026, 8, 1, tzinfo=UTC)
    feed["one"] = [counts("Teardrop", 160, august)]
    newer = run(db, user, plan)
    assert newer.counters["merged"] == 1
    row = stat(db, user.id, teardrop)
    assert row is not None and (row.play_count, row.imported_play_count) == (160, 157)
    kept = db.scalar(select(ImportedPlayStatistic).where(ImportedPlayStatistic.source_id == one.id,
                                                         ImportedPlayStatistic.track_id == teardrop))  # fmt: skip
    assert kept is not None and kept.play_count == 160 and kept.as_of == august

    # milestones: Roads has 9 imported plays; a native play makes 10 combined, but only 1 native: no milestone
    emitted.clear()
    outcome = playback.record_event(
        db,
        user,
        client_event_id="live-1",
        track_id=tracks["Roads"],
        started_at=datetime.now(UTC) - timedelta(minutes=5),
        played_ms=250_000,
        final=True,
    )
    db.commit()
    assert outcome.counted, outcome
    roads = stat(db, user.id, tracks["Roads"])
    assert roads is not None and (roads.play_count, roads.imported_play_count) == (10, 9)
    assert not [p for t, p in emitted if t == "listening.milestone" and p.get("kind") == "track_plays"]

    # rollback of the newest job: Teardrop's counts go back to what they were before it
    entries = journal.entries(db, newer.id, tables=["imported_play_statistics"])
    assert [e.op for e in entries] == ["updated"]
    outcome = aggregates.rollback(db, newer, entries, dry_run=False)
    db.commit()
    assert outcome.reverted == [entries[0].id] and not outcome.kept_modified
    kept = db.scalar(select(ImportedPlayStatistic).where(ImportedPlayStatistic.source_id == one.id,
                                                         ImportedPlayStatistic.track_id == teardrop))  # fmt: skip
    assert kept is not None and (kept.play_count, kept.as_of) == (150, june)
    row = stat(db, user.id, teardrop)
    assert row is not None and row.play_count == 152


# --- dedupe across ListenBrainz, Last.fm and Spotify ------------------------------------------------------------


T = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)


class _Services:
    """ListenBrainz and Last.fm as their APIs answer (newest first; ``max_ts``/``min_ts`` and ``from``/``to``)."""

    def __init__(self) -> None:
        self.listens: list[tuple[str, datetime]] = []
        self.scrobbles: list[tuple[str, datetime]] = []
        self.listen_queries: list[dict[str, str]] = []
        self.lastfm_error: int | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host") or request.url.host
        params = dict(request.url.params)
        if host == "api.listenbrainz.org":
            items = sorted(self.listens, key=lambda x: -x[1].timestamp())
            if request.url.path.endswith("/listen-count"):
                return httpx.Response(200, json={"payload": {"count": len(items)}})
            self.listen_queries.append(params)
            if "max_ts" in params:
                items = [x for x in items if x[1].timestamp() < int(params["max_ts"])]
            if "min_ts" in params:
                items = [x for x in items if x[1].timestamp() > int(params["min_ts"])]
            items = items[: int(params.get("count", 100))]
            return httpx.Response(200, json={"payload": {"count": len(items), "listens": [
                {"listened_at": int(at.timestamp()), "recording_msid": f"msid-{title}-{int(at.timestamp())}",
                 "track_metadata": {"track_name": title, "artist_name": SONGS[title][0]}} for title, at in items]}})  # fmt: skip
        if host == "ws.audioscrobbler.com":
            if self.lastfm_error is not None:
                return httpx.Response(
                    403, json={"error": self.lastfm_error, "message": "Last.fm Pro required"}
                )
            method = params["method"]
            if method == "user.getinfo":
                return httpx.Response(
                    200, json={"user": {"name": "fm", "playcount": str(len(self.scrobbles))}}
                )
            assert method == "user.getrecenttracks"
            start, end = int(params.get("from", 0)), int(params.get("to", 2**40))
            window = sorted(
                [s for s in self.scrobbles if start <= s[1].timestamp() <= end],
                key=lambda x: -x[1].timestamp(),
            )
            limit, page = int(params.get("limit", 50)), int(params.get("page", 1))
            chunk = window[(page - 1) * limit : page * limit]
            pages = max(1, -(-len(window) // limit))
            return httpx.Response(200, json={"recenttracks": {"track": [
                {"artist": {"mbid": "", "#text": SONGS[title][0]}, "album": {"mbid": "", "#text": ""}, "mbid": "",
                 "name": title, "date": {"uts": str(int(at.timestamp()))}} for title, at in chunk],
                "@attr": {"user": "fm", "page": str(page), "perPage": str(limit), "totalPages": str(pages),
                          "total": str(len(window))}}})  # fmt: skip
        return httpx.Response(404)


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> _Services:
    fake = _Services()
    monkeypatch.setattr(outbound, "resolver", lambda host, port, **_: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                                                        ("93.184.216.34", port))])  # fmt: skip
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(lastfm_adapter, "_key", lambda: "operator-key")
    return fake


def test_overlapping_sources_are_deduped_conservatively(
    lib: dict[str, Any], db: Session, services: _Services, feed: dict[str, Any]
) -> None:
    user, tracks = lib["user"], lib["tracks"]
    hour, two = timedelta(hours=1), timedelta(hours=2)
    native(db, user.id, tracks["Roads"], T + hour, played_ms=290_000)
    privacy.rebuild_track_statistics(db, user.id)
    services.listens = [
        ("Teardrop", T),
        ("Teardrop", T + timedelta(seconds=90)),  # a genuine repeat inside one source
        ("Roads", T + hour + timedelta(seconds=20)),  # the native play
        ("Dancing Queen", T + two),
    ]
    lb = source(db, user, "listenbrainz", "lbuser", name="ListenBrainz")
    db.commit()
    lb_job = run(db, user, history_plan(db, user, lb))
    assert (lb_job.counters["imported"], lb_job.counters["merged"]) == (3, 1)

    services.scrobbles = [
        # 45 s from both ListenBrainz plays: ambiguous, kept separate
        ("Teardrop", T + timedelta(seconds=45)),
        ("Dancing Queen", T + two + timedelta(seconds=30)),  # one candidate: merged
        ("Roads", T + hour + timedelta(seconds=50)),  # the native play again (already linked to ListenBrainz)
        ("Teardrop", T + timedelta(seconds=10_000)),  # nothing near: new
    ]
    fm = source(db, user, "lastfm", "fmuser", name="Last.fm")
    db.commit()
    fm_plan = history_plan(db, user, fm)
    fm_job = run(db, user, fm_plan)
    assert (fm_job.counters["imported"], fm_job.counters["merged"]) == (2, 2)
    assert db.scalar(select(func.count()).select_from(MigrationReviewItem)) == 0  # "separate" is the default

    extended = _spotify_extended([
        ("Dancing Queen", (T + two + timedelta(seconds=5 + 200)).isoformat().replace("+00:00", "Z"), 200_000, None),
        ("Dancing Queen", (T + two + timedelta(seconds=125 + 15)).isoformat().replace("+00:00", "Z"), 15_000, True),
        ("Teardrop", (T + timedelta(seconds=10_003 + 300)).isoformat().replace("+00:00", "Z"), 300_000, None),
        ("Roads", (T + hour + timedelta(seconds=10 + 10)).isoformat().replace("+00:00", "Z"), 10_000, True),
    ])  # fmt: skip
    rows = [uploads.receive(db, user, "Streaming_History_Audio_2026_0.json", io.BytesIO(extended))]
    spotify = source(db, user, "spotify_export", upload_ids=[u.id for u in rows], name="Spotify")
    db.commit()
    sp_job = run(db, user, history_plan(db, user, spotify))
    # the first Dancing Queen and Teardrop merge; the repeat 2 minutes later and the 10-second Roads (the native play
    # lasted 290 s) are other plays
    assert (sp_job.counters["imported"], sp_job.counters["merged"]) == (2, 2)

    events = events_of(db, user.id)
    assert len(events) == 1 + 3 + 2 + 2
    links = db.scalar(select(func.count()).select_from(ListeningEventSource))
    assert links == 4 + 4 + 4
    queen = [e for e in events if e.track_id == tracks["Dancing Queen"]]
    assert len(queen) == 2
    sources_of_first = set(db.scalars(select(ListeningEventSource.source_id)
                                      .where(ListeningEventSource.event_id == queen[0].id)))  # fmt: skip
    assert sources_of_first == {lb.id, fm.id, spotify.id} and queen[0].migration_source_id == lb.id
    native_roads = next(e for e in events if e.origin is None)
    assert set(db.scalars(select(ListeningEventSource.source_id)
                          .where(ListeningEventSource.event_id == native_roads.id))) == {lb.id, fm.id}  # fmt: skip
    # 2 from ListenBrainz, the ambiguous one and the late one (merged)
    assert len([e for e in events if e.track_id == tracks["Teardrop"]]) == 4
    teardrop = stat(db, user.id, tracks["Teardrop"])
    assert teardrop is not None and (teardrop.play_count, teardrop.imported_play_count) == (4, 4)

    # re-running an import adds nothing
    again = run(db, user, fm_plan)
    assert (again.counters["imported"], again.counters["merged"], again.counters["skipped"]) == (0, 0, 4)
    assert len(events_of(db, user.id)) == 8
    assert db.scalar(select(func.count()).select_from(ListeningEventSource)) == 12

    # an ambiguous play with "review": kept separate and put in the review queue with the candidates
    feed["amb"] = [listen("Teardrop", T + timedelta(seconds=40), sid="amb-1")]
    amb = source(db, user, "history_feed", "amb", name="Another scrobbler")
    db.commit()
    # the ambiguous play waits in review
    amb_job = run(db, user, history_plan(db, user, amb, ambiguous="review"), expect="completed_with_errors")
    assert (amb_job.counters["imported"], amb_job.counters["review"]) == (1, 1)
    item = db.scalar(select(MigrationReviewItem).where(MigrationReviewItem.kind == "ambiguous_listen"))
    assert item is not None and item.owner_id == user.id and len(item.payload["candidates"]) >= 2

    # "already contains": a source whose period another source covers adds no plays there, only merges
    feed["copy"] = [listen("Waterloo", T + timedelta(minutes=30), sid="c-1"),
                    listen("Waterloo", T + timedelta(days=40), sid="c-2")]  # fmt: skip
    copy = source(db, user, "history_feed", "copy", name="Copy of ListenBrainz")
    db.commit()
    copy_job = run(db, user, history_plan(db, user, copy, already_contains=[str(lb.id)]))
    assert (copy_job.counters["imported"], copy_job.counters["skipped"]) == (1, 1)

    # rolling back the ListenBrainz import: its own plays go, the plays others merged into stay (handed over)
    removed = history.remove_job_events(db, lb_job)
    db.commit()
    assert removed == 2  # Teardrop twice; Dancing Queen is kept for Last.fm and Spotify
    db.expire_all()
    first_queen = db.get(ListeningEvent, queen[0].id)
    assert first_queen is not None and first_queen.migration_source_id == fm.id
    assert lb.id not in set(db.scalars(select(ListeningEventSource.source_id)))
    assert db.get(ListeningEvent, native_roads.id) is not None  # native plays are never deleted
    teardrop = stat(db, user.id, tracks["Teardrop"])
    assert teardrop is not None and teardrop.play_count == 3  # the Last.fm, ambiguous-review and late plays
    assert history.remove_job_events(db, lb_job) == 0  # idempotent


def test_lastfm_error_33_is_reported_not_retried(
    lib: dict[str, Any], db: Session, services: _Services
) -> None:
    """Last.fm's error 33 (the API key's owner needs Last.fm Pro, decisions §19): the preview says why history can't
    be read, nothing is imported, and tag lookups pause too."""
    from sonara.providers.metadata import lastfm as lastfm_api

    user = lib["user"]
    services.lastfm_error = 33
    services.scrobbles = [("Teardrop", T)]
    fm = source(db, user, "lastfm", "fmuser", name="Last.fm")
    db.commit()
    try:
        job = engine.create_job(db, history_plan(db, user, fm), user)
        db.commit()
        assert engine.run(job.id, worker_id="test") == "ready"
        db.expire_all()
        job = db.get(MigrationJob, job.id)
        assert job is not None
        line = job.preview["categories"]["history"]
        assert "Pro" in (line.get("unavailable") or "") or "Pro" in json.dumps(line), line
        assert lastfm_api.pro_required() is True  # tag lookups pause for a day instead of failing one by one
        assert db.scalar(select(func.count()).select_from(ListeningEvent)) == 0
    finally:
        lastfm_api.clear_pro_required()


# --- what imported history counts for ----------------------------------------------------------------------------


def test_imported_history_preference_applies_to_statistics_rewind_and_readers(
    lib: dict[str, Any], db: Session, feed: dict[str, Any]
) -> None:
    admin, user, tracks = lib["admin"], lib["user"], lib["tracks"]
    nov = datetime(2026, 11, 3, 18, tzinfo=UTC)  # inside the last 90 days and a finished month
    for i in range(2):
        native(db, user.id, tracks["Roads"], nov + timedelta(days=i))
    feed["one"] = [listen("Teardrop", nov + timedelta(days=i, hours=1)) for i in range(4)]
    feed["two"] = [listen("Dancing Queen", nov + timedelta(days=i, hours=2)) for i in range(3)]
    one = source(db, user, "history_feed", "one", name="One")
    two = source(db, user, "history_feed", "two", name="Two")
    db.commit()
    run(db, user, history_plan(db, user, one))
    run(db, user, history_plan(db, user, two))

    prefs = admin.get(f"{API}/me/history/imported").json()
    assert prefs["preferences"] == {"statistics": True, "rewind": True, "recommendations": True,
                                    "timemachine": True, "excluded_source_ids": []}  # fmt: skip
    assert {(s["name"], s["events"], s["excluded"]) for s in prefs["sources"]} == {
        ("One", 4, False),
        ("Two", 3, False),
    }
    month = {"range": "all", "year": 2026, "month": 11}

    def artists() -> set[uuid.UUID]:  # Flow's "top artist" fact (a direct reader of listening_events)
        with get_sessionmaker()() as fresh:
            return entities.top_artists(fresh, fresh.get(User, user.id))

    assert overview(admin, **month)["plays"] == 9
    assert len(artists()) == 3
    report = admin.get(f"{API}/rewind/2026-11").json()
    assert report["totals"]["plays"] == 9

    # one source left out of everything
    r = admin.put(f"{API}/me/history/imported", json={"excluded_source_ids": [str(one.id)]})
    assert r.status_code == 200 and r.json()["preferences"]["excluded_source_ids"] == [str(one.id)]
    stats = overview(admin, **month)
    assert stats["plays"] == 5 and stats["coverage"]["excluded_events"] == 4
    assert "imported_excluded" in stats["coverage"]["notes"]
    assert len(artists()) == 2

    # imported history off for statistics only: Rewind and recommendations keep it
    admin.put(f"{API}/me/history/imported", json={"statistics": False, "excluded_source_ids": []})
    stats = overview(admin, **month)
    assert stats["plays"] == 2 and stats["coverage"]["imported_included"] is False
    assert admin.post(f"{API}/rewind/2026-11/regenerate").json()["totals"]["plays"] == 9
    assert len(artists()) == 3

    # off for Rewind and recommendations too
    admin.put(f"{API}/me/history/imported", json={"rewind": False, "recommendations": False})
    assert admin.post(f"{API}/rewind/2026-11/regenerate").json()["totals"]["plays"] == 2
    assert len(artists()) == 1
    # native plays always count; per-track totals keep imported history (one number per track, its share beside it)
    teardrop = stat(db, user.id, tracks["Teardrop"])
    assert teardrop is not None and (teardrop.play_count, teardrop.imported_play_count) == (4, 4)

    # validation, and the key is server-managed (not writable through the general preferences)
    assert admin.put(f"{API}/me/history/imported", json={"excluded_source_ids": ["nope"]}).status_code == 422
    assert admin.put(f"{API}/me/history/imported", json={"other": True}).status_code == 422
    r = admin.put(
        f"{API}/me/preferences", json={"preferences": {"history": {"imported": {"statistics": True}}}}
    )
    assert r.status_code == 200 and r.json()["preferences"]["history"]["imported"]["statistics"] is False
    assert admin.get(f"{API}/me/history/imported").json()["preferences"]["statistics"] is False


def test_years_before_2000_have_statistics_and_rewind(
    lib: dict[str, Any], db: Session, feed: dict[str, Any]
) -> None:
    admin, user = lib["admin"], lib["user"]
    feed["old"] = [listen("Teardrop", datetime(1985, 6, 1 + i, 21, tzinfo=UTC)) for i in range(6)]
    feed["old"].append(listen("Roads", datetime(1969, 12, 31, 23, tzinfo=UTC)))  # before 1970: refused
    old = source(db, user, "history_feed", "old", name="Old diary")
    db.commit()
    job = run(db, user, history_plan(db, user, old), expect="completed_with_errors")
    assert (job.counters["imported"], job.counters["failed"]) == (6, 1)
    stats = overview(admin, range="all", year=1985)
    assert stats["plays"] == 6 and stats["period"]["first_day"] == "1985-01-01"
    assert 1985 in [p["year"] for p in admin.get(f"{API}/statistics/wrapped/periods").json()["items"]]
    assert admin.get(f"{API}/statistics/wrapped", params={"year": 1985}).status_code == 200
    rewind = admin.get(f"{API}/rewind/1985").json()
    assert rewind["available"] and rewind["totals"]["plays"] == 6 and rewind["stored"]
    assert "1985" in json.dumps(admin.get(f"{API}/rewind/periods").json())
    assert admin.get(f"{API}/statistics/overview", params={"range": "all", "year": 1969}).status_code == 422
    assert admin.get(f"{API}/rewind/1969").status_code == 422


def test_imports_mark_time_machine_months_and_queue_one_rebuild(
    lib: dict[str, Any], db: Session, feed: dict[str, Any], dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    """Phase 41: an import marks the months its plays land in (per batch, widened by a day) and queues one
    ``aggregate`` job when it ends; the rebuilt rollups answer like the raw events."""
    from sonara.models import TimeMachineDirty
    from sonara.services.timemachine import aggregates as timemachine_aggregates
    from sonara.services.timemachine import history as timemachine_history
    from tests.timemachine_helpers import run_jobs_inline

    user, teardrop = lib["user"], lib["tracks"]["Teardrop"]
    native(db, user.id, teardrop, datetime(2025, 1, 10, 12, tzinfo=UTC))
    db.commit()
    timemachine_aggregates.rebuild_now(db, user)
    dispatched.clear()
    feed["tm"] = [listen("Teardrop", datetime(2025, 3, 10, 12, tzinfo=UTC)),
                  listen("Teardrop", datetime(2025, 7, 1, 12, tzinfo=UTC))]  # fmt: skip
    src = source(db, user, "history_feed", "tm", name="Diary")
    db.commit()
    run(db, user, history_plan(db, user, src))
    marked = set(db.scalars(select(TimeMachineDirty.month).where(TimeMachineDirty.user_id == user.id)))
    # the batches mark the plays' months; the end of the import marks the job's whole (UTC) months, widened
    assert (
        {datetime(2025, m, 1).date() for m in (3, 7)}
        <= marked
        <= {datetime(2025, m, 1).date() for m in range(2, 9)}
    )
    assert sum(1 for name, _ in dispatched if name == "timemachine.job") == 1
    assert run_jobs_inline(dispatched) == ["completed"]
    assert not set(db.scalars(select(TimeMachineDirty.month).where(TimeMachineDirty.user_id == user.id)))
    sc = timemachine_history.scope(db, user, ensure=False)
    rows = timemachine_history.recordings(db, sc, datetime(2025, 1, 1).date(), datetime(2025, 12, 31).date())
    assert [(r.key, r.plays) for r in rows] == [(f"t:{teardrop}", 3)]


# --- large imports: bounded memory, batched work ----------------------------------------------------------------


def _synthetic(n: int, start: datetime) -> Any:
    titles = list(SONGS) + [f"Missing {k}" for k in range(20)]

    def generate() -> Iterator[ListenRecord]:
        for i in range(n):
            title = titles[i % len(titles)]
            yield listen(
                title, start + timedelta(minutes=4 * i), sid=f"s{i}", played_ms=180_000 if i % 3 else None
            )

    return generate


def _peak_rss() -> int:
    """The process's peak resident memory in bytes (0 when it can't be read)."""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                            ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]  # fmt: skip

            counters = Counters()
            counters.cb = ctypes.sizeof(Counters)
            kernel32, psapi = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")  # type: ignore[attr-defined]
            kernel32.GetCurrentProcess.restype = wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            if psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
                return int(counters.PeakWorkingSetSize)
            return 0
        import resource

        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
    except Exception:
        return 0


def _import_synthetic(db: Session, user: User, n: int, start: datetime, name: str, *,
                      trace: bool) -> tuple[MigrationJob, float, int]:  # fmt: skip
    _Feed.FEEDS[name] = _synthetic(n, start)
    src = source(db, user, "history_feed", name, name=name)
    db.commit()
    plan = history_plan(db, user, src)
    if trace:
        tracemalloc.start()
    began = time.perf_counter()
    try:
        job = run(db, user, plan)
        peak = tracemalloc.get_traced_memory()[1] if trace else 0
    finally:
        tracemalloc.stop()
    return job, time.perf_counter() - began, peak


def test_a_large_import_stays_within_memory_bounds(
    lib: dict[str, Any], db: Session, feed: dict[str, Any], emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    """A scaled run of the 1,000,000-event import (docs/BENCHMARKS.md has the full-size numbers): records stream
    page by page, so the memory an import needs doesn't grow with the size of the history: four times the plays
    peak at far less than twice the memory. ``SONARA_HISTORY_BENCHMARK=<n>`` instead runs one import of n events
    without tracing memory (tracing slows Python down) and prints the throughput and the process's peak memory."""
    user = lib["user"]
    benchmark = int(os.environ.get("SONARA_HISTORY_BENCHMARK", "0") or 0)
    if benchmark:
        emitted.clear()
        before = _peak_rss()
        job, elapsed, _ = _import_synthetic(
            db, user, benchmark, datetime(1990, 1, 1, tzinfo=UTC), "bench", trace=False
        )
        assert job.counters["imported"] == benchmark
        print(f"\nhistory import: {benchmark:,} events in {elapsed:.1f} s ({benchmark / elapsed:,.0f}/s), "
              f"peak process memory {before / 2**20:.0f} MiB before the import, {_peak_rss() / 2**20:.0f} MiB after")  # fmt: skip
        return

    small, _, small_peak = _import_synthetic(
        db, user, 3_000, datetime(2010, 1, 1, tzinfo=UTC), "small", trace=True
    )
    emitted.clear()
    n = 12_000
    job, elapsed, peak = _import_synthetic(db, user, n, datetime(2014, 1, 1, tzinfo=UTC), "large", trace=True)
    print(f"\nhistory import: 3,000 events peaked at {small_peak / 2**20:.1f} MiB traced, {n:,} events at "
          f"{peak / 2**20:.1f} MiB ({elapsed:.1f} s while tracing)")  # fmt: skip
    assert small.counters["imported"] == 3_000 and job.counters["imported"] == n
    assert (
        db.scalar(select(func.count()).select_from(ListeningEvent).where(ListeningEvent.user_id == user.id))
        == n + 3_000
    )
    assert peak < small_peak * 2, (small_peak, peak)  # streamed: not proportional to the history's size
    batches = [t for t, _ in emitted].count("migration.records_imported")
    assert batches == n // 1000  # one event per batch of 1,000, none per play
    assert sum(lib["resolved"][-batches:]) <= batches * 24  # one lookup per distinct recording per batch
    teardrop = stat(db, user.id, lib["tracks"]["Teardrop"])
    assert teardrop is not None and teardrop.play_count == len(range(0, 3_000, 24)) + len(range(0, n, 24))
