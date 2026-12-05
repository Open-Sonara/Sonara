"""Sonara Quality (Phase 36), QU with a database: provider searches recorded as candidates (claims labelled claimed,
wrong recordings excluded, the profile's fallback mode applied), temporary fallbacks entering the watchlist, another
mastering always going to a person, a higher bitrate alone never an upgrade, Quality's own search budget with backoff
and HTTP 429 pauses kept in the database (so monitoring resumes after a restart), automatic upgrades off by default
and inside the shared automatic-acquisition limiter, requests without ``acquisition.request`` never downloading, the
Inbox's quarantined better copies (default behaviour unchanged), one active upgrade per track, and the routes.

QP's profiles and evaluator and QL's upgrade start are other builders' work: they're stood in for by
``tests.quality_upgrade_stubs`` with their documented signatures (contracts §1.2). Provider searches never reach the
network: ``finding``'s searchers and yt-dlp's format description are replaced."""

from __future__ import annotations

import os
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, Forbidden
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    AudioFeatures,
    AudioFile,
    DownloadJob,
    InboxItem,
    LibraryRoot,
    LibraryScan,
    QualityHistory,
    QualityJob,
    QualityUpgradeCandidate,
    QualityWatch,
    Track,
    TrackArtist,
    User,
)
from sonara.providers.acquisition.base import SourceRef
from sonara.providers.catalog.base import Unavailable
from sonara.providers.metadata import musicbrainz as mb
from sonara.services.analysis import decode
from sonara.services.analysis import fingerprint as fp
from sonara.services.analysis import service as analysis
from sonara.services.collections import limits
from sonara.services.external_discovery import finding
from sonara.services.inbox import service as inbox
from sonara.services.library import scanner
from sonara.services.quality import candidates, claims, events, jobs, monitor, review, status, watch
from sonara.services.quality.base import QualityConflict
from sonara.services.quality.base import settings as quality_settings
from sonara.services.settings import CollectionSettings, get_group, put_group
from tests import quality_upgrade_stubs as stubs
from tests.audio import make_flac, make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
API = "/api/v1"
TITLE, ARTIST = "Night Drive", "Mira Vale"
OPUS = {"acodec": "opus", "abr": 160, "asr": 48000, "audio_channels": 2}


# --- helpers ----------------------------------------------------------------------------------------------------------


def _admin(db: Session) -> User:
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return user


def _person(admin: ApiClient, name: str, role: str) -> None:
    r = admin.post(f"{API}/users", json={"username": name, "password": f"{name}-password-1", "display_name": name.title(),
                                         "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    raw = TestClient(app, base_url="http://testserver")
    raw.__enter__()
    return raw, login(raw, name, f"{name}-password-1")


def _track(db: Session, title: str, artist: Artist | None = None) -> Track:
    track = Track(title=title, title_normalized=title.lower(), search_text=title.lower(), duration_ms=200_000)
    db.add(track)
    db.flush()
    if artist is not None:
        db.add(TrackArtist(track_id=track.id, artist_id=artist.id, role="primary", position=0))
        db.flush()
        db.expire(track)
    return track


def _file(db: Session, root: LibraryRoot, track: Track, name: str, *, codec: str = "mp3", bitrate: int = 256,
          lossless: bool = False) -> AudioFile:  # fmt: skip
    audio = AudioFile(track_id=track.id, library_root_id=root.id, relative_path=name, size_bytes=8_000_000,
                      mtime=utcnow(), codec=codec, container=codec, bitrate_kbps=bitrate, sample_rate_hz=44100,
                      duration_ms=200_000, lossless=lossless, status="present")  # fmt: skip
    db.add(audio)
    db.flush()
    return audio


def _quality(db: Session, **values: Any) -> None:
    put_group(db, "quality", {**quality_settings(db).model_dump(), **values})
    db.commit()


def _download(db: Session, key: str, origin: dict[str, Any], **kw: Any) -> DownloadJob:
    job = DownloadJob(job_key=key, provider="youtube", source_kind="video", source_id=key, source_url=f"https://x/{key}",
                      origin=origin, **kw)  # fmt: skip
    db.add(job)
    db.flush()
    return job


def _run(db: Session, track: Track, user: User | None = None) -> QualityJob:
    """A recording's upgrade search, queued and run by a worker (in its own session)."""
    job = candidates.request_search(db, user, track.id)
    db.commit()
    jobs.run(job.id)
    db.expire_all()
    done = db.get(QualityJob, job.id)
    assert done is not None
    return done


def _rows(db: Session, track: Track) -> list[QualityUpgradeCandidate]:
    return list(db.scalars(select(QualityUpgradeCandidate).where(QualityUpgradeCandidate.track_id == track.id)
                           .order_by(QualityUpgradeCandidate.created_at)))  # fmt: skip


def _history(db: Session, action: str) -> list[QualityHistory]:
    return list(db.scalars(select(QualityHistory).where(QualityHistory.action == action)))


def video(video_id: str, title: str, *, artist: str | None = ARTIST, seconds: int | None = 200,
          score: int = 95, authorized: bool = True) -> dict[str, Any]:  # fmt: skip
    ref = SourceRef("youtube", "video", video_id, f"https://www.youtube.com/watch?v={video_id}")
    return finding._entry(ref, "youtube", "YouTube", title=title, artist=artist, channel=artist, duration_s=seconds,
                          score=score, authorized=authorized, note=None)  # fmt: skip


def archive_file(name: str, title: str, fmt: str, *, seconds: int = 200, score: int = 95) -> dict[str, Any]:
    ref = SourceRef(
        "internet_archive", "track", f"nightdrive/{name}", f"https://archive.org/download/nightdrive/{name}"
    )
    raw = {"format": fmt, "length": str(seconds), "source": "original"}
    return finding._entry(ref, "internet_archive", "Internet Archive", title=title, artist=ARTIST, channel=None,
                          duration_s=seconds, score=score, authorized=True, note=None,
                          claims=claims.normalize(raw, provider="internet_archive"))  # fmt: skip


class Search:
    """The providers ``finding`` asks, without the network: results and failures per provider, and what yt-dlp would
    say about each video's download format."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.results: dict[str, list[dict[str, Any]]] = {"youtube": [], "internet_archive": []}
        self.errors: dict[str, Exception] = {}
        self.formats: dict[str, dict[str, Any]] = {}
        self.calls: list[str] = []
        self.described: list[str] = []
        monkeypatch.setattr(finding, "searchable", lambda db: list(self.results))
        monkeypatch.setattr(
            finding, "_youtube", lambda db, wanted, query, any_source=False: self._answer("youtube")
        )
        monkeypatch.setattr(finding, "_archive", lambda db, wanted, query: self._answer("internet_archive"))
        monkeypatch.setattr(claims, "_ytdlp_json", self._describe)

    def _answer(self, provider: str) -> list[dict[str, Any]]:
        self.calls.append(provider)
        if provider in self.errors:
            raise self.errors[provider]
        return [dict(e) for e in self.results[provider]]

    def _describe(self, url: str) -> dict[str, Any]:
        self.described.append(url)
        return self.formats.get(url, {})


@pytest.fixture
def world(client: TestClient, db: Session, music_dir: Path, dispatched: list[Any]) -> dict[str, Any]:
    """Mira Vale's "Night Drive" (3:20) as a 256 kbps MP3: a temporary fallback under the stand-in profile."""
    api = complete_setup(client)
    r = api.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    assert root is not None
    artist = Artist(name=ARTIST, sort_name=ARTIST, name_normalized=ARTIST.lower())
    db.add(artist)
    db.flush()
    track = _track(db, TITLE, artist)
    current = _file(db, root, track, "night-drive.mp3")
    track.primary_audio_file_id = current.id
    db.commit()
    return {
        "api": api,
        "admin": _admin(db),
        "root": root,
        "track": track,
        "current": current,
        "artist": artist,
    }


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """Hook events (``events.emit``) and real-time events (``events.publish``) as they're sent."""
    from sonara.services import hooks

    out: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        hooks,
        "emit",
        lambda session, event, payload, *, user_id=None: out.append((event, payload)) or 0,
    )
    real = events.publish

    def publish(db: Session, event_type: str, payload: dict[str, Any], *, user_ids: Any = None) -> None:
        out.append((event_type, payload))
        real(db, event_type, payload, user_ids=user_ids)

    monkeypatch.setattr(events, "publish", publish)
    return out


# --- searching: claims, identity first, the profile ----------------------------------------------------------------


def test_search_records_candidates_and_excludes_other_recordings(world: dict[str, Any], db: Session,
                                                                 monkeypatch: pytest.MonkeyPatch,
                                                                 seen: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    track, admin = world["track"], world["admin"]
    search = Search(monkeypatch)
    search.results["youtube"] = [
        video("officialvid", TITLE, score=100),
        video("liveversion", f"{TITLE} (Live)", score=70),
        video("coverbyfan1", f"{TITLE} (Cover)", artist="Someone Else", score=60),
        video("remixbydj01", f"{TITLE} (Remix)", score=70),
        video("nightcore01", f"{TITLE} (Nightcore)", seconds=160, score=70),
    ]
    search.formats["https://www.youtube.com/watch?v=officialvid"] = OPUS
    search.results["internet_archive"] = [archive_file("night-drive.flac", TITLE, "24bit Flac")]
    entry = watch.request(db, admin, track.id)
    db.commit()

    job = _run(db, track)
    assert job.state == "completed", job.error
    # one unit for the search and one per YouTube result described (the two closest)
    assert job.result["units"] == 3 and job.result["day"] == monitor.today()
    assert job.result["providers"] == {"youtube": "ok", "internet_archive": "ok"} and job.result["new"] == 2
    assert search.described == ["https://www.youtube.com/watch?v=officialvid",
                                "https://www.youtube.com/watch?v=liveversion"]  # fmt: skip
    rows = _rows(db, track)
    by_title = {r.title: r for r in rows if r.title != TITLE}
    for title in (f"{TITLE} (Live)", f"{TITLE} (Cover)", f"{TITLE} (Remix)", f"{TITLE} (Nightcore)"):
        row = by_title[title]
        assert (row.state, row.match["verdict"]) == ("excluded", "different"), (title, row.reason)
        assert "another version" in (row.reason or ""), row.reason
    flac = next(r for r in rows if r.provider == "internet_archive")
    opus = next(r for r in rows if r.source_key == "youtube:video:officialvid")
    # what the sources claim, labelled claimed: nothing is measured before a download
    assert flac.claimed == {"codec": "flac", "container": "flac", "lossless": True, "bit_depth": 24,
                            "duration_ms": 200_000, "format": "24bit Flac", "source": "archive_original",
                            "provider": "internet_archive"}  # fmt: skip
    assert (
        opus.claimed["codec"] == "opus" and opus.claimed["source"] == "yt_dlp_format" and opus.measured == {}
    )
    for row, tier in ((flac, "lossless"), (opus, "opus")):
        assert row.state == "found" and row.match["verdict"] == "same" and row.match["mastering"] == "unknown"
        assert (
            row.improvement["assessed"]
            and row.improvement["eligible"]
            and row.improvement["tier"]["key"] == tier
        )
        assert row.watch_id == entry.id and row.expires_at is not None
    assert status.get(db, track.id).upgrade_available is True  # type: ignore[union-attr]
    entry = db.get(QualityWatch, entry.id)
    assert entry is not None and (entry.attempts, entry.empty_searches) == (1, 0) and entry.failure is None
    announced = [p for e, p in seen if e == "quality.upgrade_available"]
    assert sorted(p["tier_key"] for p in announced) == ["lossless", "opus"]
    assert all(p["current_tier_key"] == "mp3_high" and p["source"] == "provider" for p in announced)
    assert not any("url" in payload or "path" in payload for _, payload in seen)
    assert [e for e, _ in seen].count("quality.candidates_changed") == 1  # once for the whole search
    assert len(_history(db, "upgrade_discovered")) == 2

    # found again: nothing new is announced, and an empty search backs off
    seen.clear()
    again = _run(db, track)
    assert again.result["new"] == 0 and len(_rows(db, track)) == 6
    assert not [e for e, _ in seen if e == "quality.upgrade_available"]
    entry = db.get(QualityWatch, entry.id)
    assert entry is not None and entry.empty_searches == 1
    assert entry.next_search_at is not None and entry.last_searched_at is not None
    assert entry.next_search_at - entry.last_searched_at == timedelta(hours=24)

    # rejected for good: never offered again
    candidates.reject(db, admin, flac, permanently=True, reason="Not this upload")
    db.commit()
    _run(db, track)
    flac = db.get(QualityUpgradeCandidate, flac.id)
    assert flac is not None and flac.state == "rejected" and flac.rejected_permanently
    listed = world["api"].get(f"{API}/quality/upgrades").json()["items"]
    assert [i["id"] for i in listed] == [str(opus.id)]
    assert listed[0]["track"] == {"id": str(track.id), "title": TITLE, "artist": ARTIST,
                                  "primary_audio_file_id": str(world["current"].id)}  # fmt: skip


@pytest.mark.parametrize(("mode", "state", "review_reason"), [("strict", "excluded", None),
                                                               ("ask", "review", "ask_before_fallback"),
                                                               ("temporary", "found", None)])  # fmt: skip
def test_the_profile_fallback_mode_decides_below_the_preferred_tier(world: dict[str, Any], db: Session,
                                                                    monkeypatch: pytest.MonkeyPatch,
                                                                    seen: list[tuple[str, dict[str, Any]]], mode: str,
                                                                    state: str, review_reason: str | None) -> None:  # fmt: skip
    stubs.install(monkeypatch, mode)
    search = Search(monkeypatch)
    search.results["youtube"] = [video("officialvid", TITLE, score=100)]
    search.formats["https://www.youtube.com/watch?v=officialvid"] = OPUS
    _run(db, world["track"])
    (row,) = _rows(db, world["track"])
    assert row.improvement["tier"]["kind"] == "acceptable" and row.improvement["fallback_mode"] == mode
    assert (row.state, row.improvement["review_reason"]) == (state, review_reason), row.reason
    if mode == "strict":
        assert row.reason == "The profile is strict: only its preferred quality is accepted."
    fallback = [p for e, p in seen if e == "quality.fallback_available"]
    # an acceptable copy and nothing preferred: a fallback is available (not under a strict profile)
    assert fallback == ([] if mode == "strict" else [{"track_id": str(world["track"].id), "candidate_id": str(row.id),
                                                      "tier_key": "opus", "tier_kind": "acceptable"}])  # fmt: skip
    assert bool([e for e, _ in seen if e == "quality.approval_required"]) is (mode == "ask")


def test_a_temporary_fallback_enters_the_watchlist(world: dict[str, Any], db: Session,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    track, admin, artist = world["track"], world["admin"], world["artist"]
    # an acquisition took a temporary fallback (candidates.select_for_acquisition said "temporary")
    entry = watch.fallback_acquired(db, track.id, origin={"kind": "collection"})
    db.commit()
    assert entry is not None
    row = status.get(db, track.id)
    assert row is not None and row.temporary and row.dirty and row.monitoring == "manual"
    assert (entry.reason, entry.status, entry.request_only, entry.requested_by_id) == (
        "temporary_fallback", "active", False, None)  # fmt: skip
    assert _history(db, "upgrade_requested")[0].details["reason"] == "temporary_fallback"
    page = world["api"].get(f"{API}/quality/fallbacks").json()
    assert [(i["track_id"], i["watch_status"], i["monitoring"]) for i in page["items"]] == [
        (str(track.id), "active", "manual")]  # fmt: skip

    # monitoring's sweep: recordings QP assessed as temporary fallbacks enter the list, unless a person ended their
    # monitoring or accepted the fallback
    assessed = _track(db, "Second Song", artist)
    status.ensure(db, assessed.id).tier_kind = "temporary"
    ended = _track(db, "Third Song", artist)
    watch.request(db, admin, ended.id)
    watch.disable_monitoring(db, admin, ended.id)
    status.ensure(db, ended.id).tier_kind = "temporary"
    accepted = _track(db, "Fourth Song", artist)
    accepted_row = status.ensure(db, accepted.id)
    accepted_row.temporary, accepted_row.accepted_permanently = True, True
    db.commit()
    assert monitor.run(db) == {"skipped": "disabled"}  # monitoring is off by default
    _quality(db, monitoring_enabled=True)
    summary = monitor.run(db)
    db.commit()
    assert summary["fallbacks_watched"] == 1 and summary["queued"] == 2
    added = watch.active_for(db, assessed.id)
    assert added is not None and added.reason == "temporary_fallback"
    assert watch.active_for(db, ended.id) is None and watch.active_for(db, accepted.id) is None
    assert watch.fallback_acquired(db, accepted.id) is None  # accepted for good: not watched again


# --- masterings, bitrates ------------------------------------------------------------------------------------------


def test_another_mastering_goes_to_review_and_is_never_automatic(world: dict[str, Any], db: Session,
                                                                 monkeypatch: pytest.MonkeyPatch,
                                                                 seen: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    calls = stubs.install_upgrade(monkeypatch)
    track, admin, api = world["track"], world["admin"], world["api"]
    _quality(db, auto_upgrade_enabled=True)
    entry = watch.enable_monitoring(db, admin, track.id, mode="auto")
    db.commit()
    search = Search(monkeypatch)
    search.results["internet_archive"] = [
        archive_file("night-drive-2015.flac", f"{TITLE} (2015 Remaster)", "Flac")
    ]

    job = _run(db, track)
    (row,) = _rows(db, track)
    assert (row.state, row.improvement["review_reason"]) == ("review", "mastering_different")
    assert (
        row.match["mastering"] == "different" and row.improvement["eligible"]
    )  # better, still a person's call
    assert calls == [] and "auto_upgrade" not in job.result
    entry = db.get(QualityWatch, entry.id)
    assert entry is not None and candidates.auto_upgrade(db, entry) is None
    assert ("quality.approval_required", {"track_id": str(track.id), "candidate_id": str(row.id),
                                          "quality_job_id": None, "reason": "mastering_different"}) in seen  # fmt: skip
    assert ("quality.review_changed", {"count": 1}) in seen
    queue = api.get(f"{API}/quality/reviews").json()["items"]
    assert [(i["id"], i["review_reason"]) for i in queue] == [(str(row.id), "mastering_different")]

    # a person approves it: QL's pipeline starts with them as the actor
    r = api.post(f"{API}/quality/reviews/{row.id}", json={"decision": "approve"})
    assert r.status_code == 200, r.text
    assert r.json()["job"]["kind"] == "upgrade" and r.json()["candidate"]["state"] == "approved"
    assert [c["user"].id for c in calls] == [admin.id]
    assert _history(db, "upgrade_approved")[0].details["candidate_id"] == str(row.id)

    # another file of the recording that measures as another mastering: review too
    db.expire_all()
    track = db.get(Track, track.id)
    assert track is not None
    other = _file(
        db, world["root"], track, "night-drive-master.flac", codec="flac", bitrate=1000, lossless=True
    )
    for audio, lufs, lra in ((world["current"], -14.0, 9.0), (other, -8.0, 4.0)):
        db.add(AudioFeatures(audio_file_id=audio.id, analyzer_version=1, status="ok", file_size=8_000_000,
                             file_mtime=utcnow(), loudness_lufs=lufs, loudness_range_lu=lra, peak_dbfs=-0.3))  # fmt: skip
    db.flush()
    (library,) = candidates.local(db, track.id)
    assert (library.source, library.state, library.improvement["review_reason"]) == (
        "library", "review", "mastering_different")  # fmt: skip
    assert "Another mastering" in " ".join(library.match["reasons"])


def test_a_higher_bitrate_alone_is_not_an_upgrade(world: dict[str, Any], db: Session,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    track, root = world["track"], world["root"]
    higher = _file(db, root, track, "night-drive-320.mp3", bitrate=320)
    db.commit()
    (row,) = candidates.local(db, track.id)
    assert row.audio_file_id == higher.id and row.state == "excluded"
    assert row.reason == "A higher bitrate or sample rate alone isn't an improvement."
    assert row.improvement["eligible"] is False and row.match["method"] == "library"
    assert status.get(db, track.id) is None  # nothing to flag
    lossless = _file(db, root, track, "night-drive.flac", codec="flac", bitrate=1000, lossless=True)
    rows = {r.audio_file_id: r for r in candidates.local(db, track.id)}
    assert rows[lossless.id].state == "found" and rows[lossless.id].improvement["eligible"] is True
    assert status.get(db, track.id).upgrade_available is True  # type: ignore[union-attr]


# --- budgets, backoff, rate limits, restarts -----------------------------------------------------------------------


def test_search_budget_backoff_and_attempt_cap(world: dict[str, Any], db: Session,
                                               monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    _quality(db, searches_per_day=2, max_search_attempts=2)
    search = Search(monkeypatch)  # nothing anywhere
    track = world["track"]
    entry = watch.request(db, world["admin"], track.id)
    db.commit()

    first = _run(db, track)
    entry = db.get(QualityWatch, entry.id)
    assert entry is not None and first.result["units"] == 1
    assert (entry.attempts, entry.empty_searches, entry.status) == (1, 1, "active")
    assert entry.next_search_at - entry.last_searched_at == timedelta(hours=24)  # type: ignore[operator]
    _run(db, track)
    entry = db.get(QualityWatch, entry.id)
    assert entry is not None and entry.empty_searches == 2
    # the attempt cap stops the entry (backoff would have doubled to 48 hours)
    assert (entry.status, entry.stopped_reason, entry.next_search_at) == ("exhausted", "max_attempts", None)
    assert status.get(db, track.id).monitoring == "off"  # type: ignore[union-attr]

    # today's budget is spent: a manual search waits for the next UTC day without asking anyone
    asked = len(search.calls)
    assert monitor.units_left(db) == 0
    third = _run(db, track, world["admin"])
    assert (third.state, third.waiting_for) == ("waiting", "budget") and len(search.calls) == asked
    assert third.next_attempt_at == monitor.resets_at()
    budget = world["api"].get(f"{API}/quality/monitoring/budget").json()
    assert (budget["searches_left"], budget["used_today"], budget["searches_per_day"]) == (0, 2, 2)
    assert budget["per_provider"]["youtube"]["searches_today"] == 2
    watch.request(db, world["admin"], _track(db, "Another Song").id)
    _quality(db, monitoring_enabled=True)
    summary = monitor.run(db)
    assert summary["budget_exhausted"] is True and summary["queued"] == 0


def _searched(db: Session, at: datetime, providers: dict[str, str]) -> None:
    job, _ = jobs.create(db, "search", user=None, enqueue=False)
    job.state = "completed"
    job.result = {"day": monitor.today(at), "searched_at": at.isoformat(), "units": 0, "providers": providers}
    db.flush()


def test_a_provider_answering_429_is_left_out_for_a_while(world: dict[str, Any], db: Session,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    track = world["track"]
    search = Search(monkeypatch)
    search.results["youtube"] = [video("officialvid", TITLE, score=100)]
    search.formats["https://www.youtube.com/watch?v=officialvid"] = OPUS
    search.errors["internet_archive"] = Unavailable("Internet Archive is busy (HTTP 429)")
    entry = watch.request(db, world["admin"], track.id)
    db.commit()

    first = _run(db, track)
    assert first.result["providers"] == {"youtube": "ok", "internet_archive": "rate_limited"}
    searched_at = datetime.fromisoformat(first.result["searched_at"])
    blocked = monitor.blocked_providers(db)
    assert blocked == {"internet_archive": searched_at + timedelta(minutes=15)}
    budget = world["api"].get(f"{API}/quality/monitoring/budget").json()
    assert budget["used_today"] == 2  # the search and one description
    archive = budget["per_provider"]["internet_archive"]
    assert archive["blocked_until"] is not None and archive["last_outcome"] == "rate_limited"

    second = _run(db, track)
    assert search.calls.count("internet_archive") == 1 and second.result["blocked"] == ["internet_archive"]
    assert second.result["providers"] == {"youtube": "ok"}

    # every provider failing keeps the last state and looks again later
    search.errors["youtube"] = OSError("network is unreachable")
    before = db.get(QualityWatch, entry.id)
    assert before is not None
    attempts = before.attempts
    _run(db, track)
    entry = db.get(QualityWatch, entry.id)
    assert entry is not None and entry.attempts == attempts and entry.status == "active"
    assert entry.failure is not None and entry.failure["reason"] == "providers_failed"
    assert (
        entry.failure["providers"] == {"youtube": "error"} and "internet_archive" in entry.failure["blocked"]
    )
    assert [r.state for r in _rows(db, track)] == ["found"]  # what was found stays offered

    # a second 429 in a row doubles the pause; the first good answer ends it
    later = searched_at + timedelta(minutes=20)
    _searched(db, later, {"internet_archive": "rate_limited"})
    assert monitor.blocked_providers(db, later + timedelta(minutes=1))[
        "internet_archive"
    ] == later + timedelta(minutes=30)
    _searched(db, later + timedelta(minutes=40), {"internet_archive": "ok"})
    assert "internet_archive" not in monitor.blocked_providers(db, later + timedelta(minutes=41))


def test_monitoring_resumes_after_a_restart(world: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch,
                                            dispatched: list[tuple[str, dict[str, Any]]]) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    Search(monkeypatch)
    _quality(db, monitoring_enabled=True)
    track = world["track"]
    entry_id = watch.request(db, None, track.id, reason="below_target").id
    db.commit()
    first = monitor.run(db)
    db.commit()
    assert (first["due"], first["queued"], first["searches_left"]) == (1, 1, 200)
    job_id = db.scalar(select(QualityJob.id).where(QualityJob.kind == "search"))
    assert ("quality.job", {"job_id": str(job_id)}) in dispatched

    # the worker restarts before running it: the next pass finds the same queued job instead of adding one
    db.close()
    assert monitor.run(db)["queued"] == 0
    db.commit()
    assert db.scalar(select(func.count()).select_from(QualityJob).where(QualityJob.kind == "search")) == 1
    assert jobs.run(job_id) == "completed"
    db.expire_all()
    entry = db.get(QualityWatch, entry_id)
    assert entry is not None and entry.attempts == 1 and entry.next_search_at > utcnow()  # type: ignore[operator]
    later = monitor.run(db)
    assert (later["due"], later["queued"]) == (0, 0)
    assert monitor.used_today(db) == 1  # the budget is counted in the database, not in a worker's memory

    # due again: the pass picks the entry up from its stored state
    entry.next_search_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert monitor.run(db)["queued"] == 1


# --- automatic upgrades, permissions -------------------------------------------------------------------------------


def test_automatic_upgrades_are_off_by_default_and_share_the_limiter(world: dict[str, Any], db: Session,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    calls = stubs.install_upgrade(monkeypatch)
    search = Search(monkeypatch)
    search.results["internet_archive"] = [archive_file("night-drive.flac", TITLE, "Flac")]
    track, admin = world["track"], world["admin"]
    assert quality_settings(db).auto_upgrade_enabled is False
    entry_id = watch.enable_monitoring(db, admin, track.id, mode="auto").id
    db.commit()
    first = _run(db, track)
    assert calls == [] and "auto_upgrade" not in first.result  # off: offered, not started
    assert [r.state for r in _rows(db, track)] == ["found"]

    # on, but the shared limiter is full; Collections' own switch is off, and upgrades still count
    _quality(db, auto_upgrade_enabled=True)
    caps = get_group(db, "collections", CollectionSettings).model_dump()
    put_group(
        db,
        "collections",
        {**caps, "max_auto_acquisitions_per_day": 1, "max_auto_acquisitions_per_user_day": 1},
    )
    counted = _download(db, "quality-1", {"kind": limits.QUALITY_KIND, "automatic": True}, state="completed")
    db.commit()
    assert limits.automatic_problem(db, None) is None  # other automations keep their earlier limits
    assert "limit for today" in (limits.automatic_problem(db, None, kind=limits.QUALITY_KIND) or "")
    # the download itself is refused as well: acquisition counts an automatic upgrade whatever Collections says
    from sonara.services import acquisition

    with pytest.raises(Conflict) as refused:
        acquisition.request(db, None, "https://www.youtube.com/watch?v=aaaaaaaaaaa", automatic=True,
                            origin={"kind": limits.QUALITY_KIND, "automatic": True})  # fmt: skip
    assert (refused.value.details or {}).get("reason") == "limit"
    entry = db.get(QualityWatch, entry_id)
    assert entry is not None and candidates.auto_upgrade(db, entry) == "deferred"
    assert entry.deferred_reason == "budget" and calls == []

    # downloads in flight for Collections share the concurrency limit
    db.delete(counted)
    for n in range(2):
        _download(db, f"collection-{n}", {"kind": "collection", "collection_id": str(uuid.uuid4())})
    db.flush()
    assert limits.automatic_upgrade_room(db).reason == "concurrent_acquisitions"
    assert candidates.auto_upgrade(db, entry) == "deferred" and calls == []

    # room again: the next monitoring pass starts it, as Sonara (no person)
    for job in db.scalars(select(DownloadJob)):
        db.delete(job)
    db.commit()
    _quality(db, monitoring_enabled=True)
    summary = monitor.run(db)
    db.commit()
    assert summary["upgrades_started"] == 1 and len(calls) == 1 and calls[0]["user"] is None
    entry = db.get(QualityWatch, entry_id)
    assert entry is not None and entry.deferred_reason is None
    (approved,) = _history(db, "upgrade_approved")
    assert approved.details["automatic"] is True and approved.actor_id is None


def test_automatic_upgrades_the_monitor_retries_keep_the_workflow_origin(world: dict[str, Any], db: Session,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """A workflow turned monitoring on (the entry keeps the step's origin); the upgrade the monitoring pass starts
    later, once the shared limiter has room, carries that origin, so it stays inside the workflow's chain limits."""
    stubs.install(monkeypatch)
    calls = stubs.install_upgrade(monkeypatch)
    track, admin = world["track"], world["admin"]
    flow = {"execution_id": str(uuid.uuid4()), "workflow_id": str(uuid.uuid4()),
            "correlation_id": str(uuid.uuid4()), "depth": 1, "ancestry": [], "test": False}  # fmt: skip
    entry = watch.enable_monitoring(db, admin, track.id, mode="auto", origin=flow)
    assert entry.origin == flow
    candidate = QualityUpgradeCandidate(
        track_id=track.id, source="provider", provider="internet_archive", source_key="internet_archive:track:nd/1",
        url="https://archive.org/download/nd/night-drive.flac", title=TITLE, state="found",
        claimed={"codec": "flac", "lossless": True},
        improvement={"assessed": True, "eligible": True, "requires_approval": False, "shared": True},
        match={"verdict": "same", "mastering": "same"},
    )  # fmt: skip
    db.add(candidate)
    entry.deferred_reason = "budget"  # the limiter had no room when the search found it
    db.commit()
    _quality(db, auto_upgrade_enabled=True, monitoring_enabled=True)
    summary = monitor.run(db)
    db.commit()
    assert summary["upgrades_started"] == 1 and len(calls) == 1, summary
    assert calls[0]["user"] is None and calls[0]["origin"] == flow
    job = db.get(QualityJob, calls[0]["job_id"])
    assert job is not None and job.origin == flow
    (approved,) = _history(db, "upgrade_approved")
    assert approved.origin == flow


def test_requests_without_acquisition_permission_never_download(app: Any, world: dict[str, Any], db: Session,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    calls = stubs.install_upgrade(monkeypatch)
    search = Search(monkeypatch)
    search.results["internet_archive"] = [archive_file("night-drive.flac", TITLE, "Flac")]
    _quality(db, auto_upgrade_enabled=True)
    track = world["track"]
    _person(world["api"], "sam", "user")
    raw, sam = _as(app, "sam")
    try:
        r = sam.post(f"{API}/tracks/{track.id}/quality/request-upgrade", json={})
        assert r.status_code == 200, r.text
        assert (r.json()["request_only"], r.json()["monitoring"], r.json()["reason"]) == (
            True,
            "manual",
            "requested",
        )
        assert sam.put(f"{API}/tracks/{track.id}/quality/monitor", json={"mode": "auto"}).status_code == 403
        _run(db, track)
        (row,) = _rows(db, track)
        assert row.state == "found" and row.improvement["eligible"]
        status_row = status.get(db, track.id)
        assert status_row is not None
        status_row.monitoring = "auto"  # even monitored automatically, a request stays a request
        db.commit()
        entry = watch.active_for(db, track.id)
        assert entry is not None and entry.request_only and candidates.auto_upgrade(db, entry) is None
        assert sam.post(f"{API}/quality/upgrades/{row.id}/approve").status_code == 403
        assert (
            sam.post(f"{API}/quality/upgrades/{row.id}/reject", json={"permanently": True}).status_code == 403
        )
        r = sam.post(f"{API}/quality/upgrades/{row.id}/reject", json={"reason": "Not now"})
        assert r.status_code == 200 and r.json()["state"] == "rejected" and r.json()["reason"] == "Not now"
    finally:
        raw.__exit__(None, None, None)
    # managing Quality isn't enough to approve a download without permission to request acquisitions
    db.expire_all()
    row = db.get(QualityUpgradeCandidate, row.id)
    assert row is not None
    manager = SimpleNamespace(id=world["admin"].id, has_permission=lambda code: code != "acquisition.request")
    with pytest.raises(Forbidden) as caught:
        candidates.approve(db, manager, row)  # type: ignore[arg-type]
    assert caught.value.details == {"missing": ["acquisition.request"]}
    with pytest.raises(Forbidden):
        review.decide(db, manager, row, "keep_both")  # type: ignore[arg-type]
    assert calls == []
    # someone who may download asks too: the one entry may download now
    entry = watch.request(db, world["admin"], track.id)
    assert entry.request_only is False and entry.requested_by_id == world["admin"].id


def test_one_active_upgrade_per_track(
    world: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    stubs.install(monkeypatch)
    calls = stubs.install_upgrade(monkeypatch)
    track, admin, api, root = world["track"], world["admin"], world["api"], world["root"]
    first = watch.request(db, None, track.id, reason="below_target")
    stronger = watch.request(db, admin, track.id)
    weaker = watch.request(db, None, track.id, reason="temporary_fallback")
    db.commit()
    assert first.id == stronger.id == weaker.id and weaker.reason == "requested"
    assert (
        db.scalar(select(func.count()).select_from(QualityWatch).where(QualityWatch.track_id == track.id))
        == 1
    )
    searches = {
        api.post(f"{API}/tracks/{track.id}/quality/search-upgrades").json()["job"]["id"] for _ in range(2)
    }
    assert len(searches) == 1  # one search of a recording at a time
    a = _file(db, root, track, "night-drive-a.flac", codec="flac", bitrate=1000, lossless=True)
    b = _file(db, root, track, "night-drive-b.flac", codec="flac", bitrate=1100, lossless=True)
    rows = {r.audio_file_id: r for r in candidates.local(db, track.id)}
    db.commit()
    assert rows[a.id].state == rows[b.id].state == "found"
    r = api.post(f"{API}/quality/upgrades/{rows[a.id].id}/approve")
    assert r.status_code == 202, r.text
    busy = api.post(f"{API}/quality/upgrades/{rows[b.id].id}/approve")
    assert busy.status_code == 409 and busy.json()["error"]["details"]["reason"] == "track_busy"
    assert len(calls) == 1
    with pytest.raises(QualityConflict):
        watch.request(db, admin, _accepted(db, track).id)


def _accepted(db: Session, track: Track) -> Track:
    row = status.ensure(db, track.id)
    row.accepted_permanently = True
    db.flush()
    return track


# --- the Inbox -------------------------------------------------------------------------------------------------------

RNG = np.random.default_rng(36)
SONG = RNG.integers(0, 2**32, 900, dtype=np.uint64).astype(np.uint32)


def _age(root: Path) -> None:
    stamp = time.time() - 3600
    for path in root.rglob("*"):
        if path.is_file():
            os.utime(path, (stamp, stamp))


@pytest.fixture
def inbox_env(client: TestClient, music_dir: Path, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
              dispatched: list[Any]) -> dict[str, Any]:  # fmt: skip
    """The Inbox on (as in ``test_inbox``) with "Real Name" in the library as an MP3 whose fingerprint is known."""
    monkeypatch.setattr(get_settings(), "inbox_dir", tmp_path / "inbox")
    monkeypatch.setattr(get_settings(), "quarantine_dir", tmp_path / "quarantine")
    monkeypatch.setattr(get_settings(), "videos_dir", tmp_path / "videos")
    (tmp_path / "inbox").mkdir()
    offset = {"s": 0.0}
    monkeypatch.setattr(inbox, "_clock", lambda: time.time() + offset["s"])
    monkeypatch.setattr(mb, "transport", httpx.MockTransport(lambda request: httpx.Response(404, json={})))
    monkeypatch.setattr(mb, "MIN_INTERVAL_MS", 0)
    prints = {"real.mp3": SONG, "real.flac": SONG.copy()}
    others: dict[str, np.ndarray] = {}

    def fake(path: Path) -> tuple[float, np.ndarray]:
        if path.name in prints:
            return 4.0, prints[path.name]
        return 4.0, others.setdefault(
            str(path), RNG.integers(0, 2**32, 900, dtype=np.uint64).astype(np.uint32)
        )

    monkeypatch.setattr(fp, "fingerprint_file", fake)
    monkeypatch.setattr(fp, "fpcalc_binary", lambda: "fpcalc")
    monkeypatch.setattr(decode, "ffmpeg_binary", lambda: None)
    admin = complete_setup(client)
    main = admin.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir / "Main"), "managed": True,
                                                    "create": True}).json()  # fmt: skip
    current = admin.get(f"{API}/settings/inbox").json()
    r = admin.put(f"{API}/settings/inbox", json={**current, "enabled": True, "stable_seconds": 60,
                                                 "default_root_id": main["id"]})  # fmt: skip
    assert r.status_code == 200, r.text
    make_mp3(music_dir / "Main" / "tagged" / "real.mp3", title="Real Name", artist="Somebody", album="Hits",
             seconds=4.0)  # fmt: skip
    assert admin.post(f"{API}/library/scan", json={"kind": "full"}).status_code == 202
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id, "test-worker")
    analysis.run_pending()  # the library file's fingerprint goes into the database
    track = db.scalar(select(Track).where(Track.title == "Real Name"))
    assert track is not None

    def drop() -> InboxItem:
        """A FLAC of the same recording arrives in the Inbox."""
        make_flac(tmp_path / "inbox" / "purchase" / "real.flac",
                  tags={"title": "Real Name", "artist": "Somebody", "album": "Hits"}, seconds=4.0)  # fmt: skip
        _age(tmp_path / "inbox")
        assert admin.get(f"{API}/inbox/status").status_code == 200
        offset["s"] += 3600
        inbox.run_pending()
        db.expire_all()
        item = db.scalar(select(InboxItem).where(InboxItem.source_path == "purchase/real.flac"))
        assert item is not None
        return item

    return {"track": track, "drop": drop, "admin": admin}


def test_the_inbox_offers_a_better_copy_without_changing_what_it_does(inbox_env: dict[str, Any], db: Session,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    item = inbox_env["drop"]()
    # the Inbox did exactly what it always does
    assert (item.status, item.reason, item.details["duplicate_tier"]) == ("quarantined", "duplicate", 2)
    assert item.error == "This recording is already in the library."
    assert "quality_candidate_id" not in item.details
    # and the quarantined file is an upgrade candidate, promoted only through the verified pipeline
    (row,) = _rows(db, inbox_env["track"])
    assert (row.source, row.state, row.inbox_item_id, row.provider) == ("inbox", "found", item.id, "inbox")
    assert row.claimed["codec"] == "flac" and row.claimed["lossless"] is True
    assert row.claimed["source"] == "file_header"
    assert row.match["verdict"] == "same" and row.match["method"] == "fingerprint"
    assert row.improvement["eligible"] is True


def test_the_inbox_setting_sends_better_copies_to_quality_review(inbox_env: dict[str, Any], db: Session,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    _quality(db, inbox_candidates_to_review=True)
    item = inbox_env["drop"]()
    assert (item.status, item.reason) == ("quarantined", "duplicate")  # still held safely in quarantine
    (row,) = _rows(db, inbox_env["track"])
    assert (row.state, row.improvement["review_reason"]) == ("review", "inbox")
    assert item.details["quality_candidate_id"] == str(row.id)
    assert (item.error or "").startswith("Held in quarantine for Quality review")
    queue = inbox_env["admin"].get(f"{API}/quality/reviews?reason=inbox").json()["items"]
    assert [i["id"] for i in queue] == [str(row.id)]


# --- routes ----------------------------------------------------------------------------------------------------------


def test_routes_permissions_shapes_and_the_pipeline(app: Any, world: dict[str, Any], db: Session,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    api, track, root, current = world["api"], world["track"], world["root"], world["current"]
    _person(api, "sam", "user")
    _person(api, "kid", "restricted")
    lossless = _file(db, root, track, "night-drive.flac", codec="flac", bitrate=1000, lossless=True)
    _file(db, root, track, "night-drive-320.mp3", bitrate=320)
    candidates.local(db, track.id)
    db.commit()
    reads = ("/quality/upgrades", "/quality/watchlist", "/quality/reviews", "/quality/fallbacks",
             f"/tracks/{track.id}/quality/upgrades", f"/tracks/{track.id}/quality/candidates")  # fmt: skip
    raw, kid = _as(app, "kid")
    try:
        for path in reads:
            assert kid.get(f"{API}{path}").status_code == 403, path
    finally:
        raw.__exit__(None, None, None)
    raw, sam = _as(app, "sam")
    try:
        for path in reads:
            assert sam.get(f"{API}{path}").status_code == 200, path
        page = sam.get(f"{API}/quality/upgrades").json()
        (item,) = page["items"]
        assert item["audio_file_id"] == str(lossless.id) and item["claimed"]["codec"] == "flac"
        assert (
            item["source"] == "library" and item["track"]["artist"] == ARTIST and page["next_cursor"] is None
        )
        first = sam.get(f"{API}/tracks/{track.id}/quality/candidates?open_only=false&limit=1").json()
        assert len(first["items"]) == 1 and first["next_cursor"]
        rest = sam.get(f"{API}/tracks/{track.id}/quality/candidates?open_only=false&limit=1&cursor="
                       f"{first['next_cursor']}").json()  # fmt: skip
        assert len(rest["items"]) == 1 and rest["items"][0]["id"] != first["items"][0]["id"]
        assert sam.get(f"{API}/quality/monitoring/budget").status_code == 403
        assert sam.put(f"{API}/tracks/{track.id}/quality/pinned-mastering",
                       json={"mastering": "current"}).status_code == 403  # fmt: skip
        assert sam.post(f"{API}/quality/upgrades/{item['id']}/approve").status_code == 403
        # a person without quality.manage may watch a recording, as a request
        upgrades = sam.get(f"{API}/tracks/{track.id}/quality/upgrades").json()
        assert upgrades == {"track_id": str(track.id), "monitoring": "off", "pinned_mastering": None,
                            "upgrade_available": True, "accepted_permanently": False, "watch": None}  # fmt: skip
        r = sam.put(f"{API}/tracks/{track.id}/quality/monitor", json={"mode": "manual"})
        assert (
            r.status_code == 200 and r.json()["request_only"] is True and r.json()["monitoring"] == "manual"
        )
        watched = sam.get(f"{API}/quality/watchlist").json()["items"]
        assert [(w["track"]["title"], w["status"], w["upgrade_available"]) for w in watched] == [
            (TITLE, "active", True)
        ]
    finally:
        raw.__exit__(None, None, None)

    budget = api.get(f"{API}/quality/monitoring/budget").json()
    assert (budget["searches_left"], budget["monitoring_enabled"], budget["auto_upgrade_enabled"]) == (
        200,
        False,
        False,
    )
    # approving starts QL's upgrade pipeline: 202 with the upgrade job, one per recording
    r = api.post(f"{API}/quality/upgrades/{item['id']}/approve")
    assert r.status_code == 202, r.text
    started = r.json()["job"]
    assert started["kind"] == "upgrade" and started["state"] == "queued"
    assert api.get(f"{API}/quality/upgrades/{item['id']}").json()["state"] == "approved"
    again = api.post(f"{API}/quality/upgrades/{item['id']}/approve")
    assert again.status_code == 202 and again.json()["job"]["id"] == started["id"]  # the same job
    # pinning a mastering
    pinned = api.put(f"{API}/tracks/{track.id}/quality/pinned-mastering", json={"mastering": "current"})
    assert pinned.status_code == 200 and pinned.json()["pinned_mastering"] == f"file:{current.id}"
    assert api.put(f"{API}/tracks/{track.id}/quality/pinned-mastering",
                   json={"mastering": f"file:{uuid.uuid4()}"}).status_code == 422  # fmt: skip
    assert api.put(f"{API}/tracks/{track.id}/quality/pinned-mastering",
                   json={"mastering": None}).json()["pinned_mastering"] is None  # fmt: skip
    assert len(_history(db, "mastering_pinned")) == 2
    # monitoring off again (someone else asked: managing Quality allows it)
    assert api.delete(f"{API}/tracks/{track.id}/quality/monitor").status_code == 204
    after = api.get(f"{API}/tracks/{track.id}/quality/upgrades").json()
    assert after["monitoring"] == "off" and after["watch"] is None
    assert (
        api.get(f"{API}/quality/watchlist?status=stopped").json()["items"][0]["stopped_reason"] == "disabled"
    )
    # accepted for good: no searches, no requests
    _accepted(db, track)
    db.commit()
    for method, path in (("post", "search-upgrades"), ("post", "request-upgrade")):
        r = getattr(api, method)(f"{API}/tracks/{track.id}/quality/{path}", json={})
        assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "accepted_permanently", path
    assert api.get(f"{API}/tracks/{uuid.uuid4()}/quality/upgrades").status_code == 404


def test_watching_rules_restrictions_and_decisions_waiting_for_approval(app: Any, world: dict[str, Any], db: Session,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    stubs.install(monkeypatch)
    api, track, root = world["api"], world["track"], world["root"]
    _person(api, "sam", "user")
    _person(api, "kid", "user")
    monitor_route = f"{API}/tracks/{track.id}/quality/monitor"
    # automatic upgrades, allowed by someone who manages Quality, stay until such a person changes them
    assert api.put(monitor_route, json={"mode": "auto"}).status_code == 200
    raw, sam = _as(app, "sam")
    try:
        # asking for monitoring changes nothing (it's monitored already); turning it off is refused
        on = sam.put(monitor_route, json={"mode": "manual"})
        assert on.status_code == 200 and on.json()["monitoring"] == "auto"
        off = sam.delete(monitor_route)
        assert off.status_code == 403 and off.json()["error"]["details"]["missing"] == ["quality.manage"]
        assert sam.get(f"{API}/tracks/{track.id}/quality/upgrades").json()["monitoring"] == "auto"
    finally:
        raw.__exit__(None, None, None)
    # someone else's request is stopped only by a manager; a person's own request by themselves
    assert api.put(monitor_route, json={"mode": "manual"}).status_code == 200
    raw, sam = _as(app, "sam")
    try:
        assert sam.delete(monitor_route).status_code == 403
    finally:
        raw.__exit__(None, None, None)
    assert api.delete(monitor_route).status_code == 204
    raw, sam = _as(app, "sam")
    try:
        assert sam.put(monitor_route, json={"mode": "manual"}).status_code == 200
        assert sam.delete(monitor_route).status_code == 204
        assert sam.put(monitor_route, json={"mode": "manual"}).status_code == 200  # on the watchlist again
    finally:
        raw.__exit__(None, None, None)
    # a downloaded file waiting for approval: only a manager declines it (the list says so)
    lossless = _file(db, root, track, "night-drive.flac", codec="flac", bitrate=1000, lossless=True)
    candidate = QualityUpgradeCandidate(track_id=track.id, source="library", source_key=f"library:{lossless.id}",
                                        audio_file_id=lossless.id, state="review", claimed={"codec": "flac"},
                                        match={"verdict": "same"}, measured={}, improvement={})  # fmt: skip
    db.add(candidate)
    db.flush()
    db.add(QualityJob(kind="upgrade", state="waiting", waiting_for="approval", track_id=track.id,
                      candidate_id=candidate.id, job_key=f"quality:track:{track.id}",
                      created_by_id=world["admin"].id))  # fmt: skip
    db.commit()
    raw, sam = _as(app, "sam")
    try:
        assert sam.get(f"{API}/quality/upgrades/{candidate.id}").json()["awaiting_approval"] is True
        assert [c["awaiting_approval"] for c in sam.get(f"{API}/quality/reviews").json()["items"]] == [True]
        r = sam.post(f"{API}/quality/upgrades/{candidate.id}/reject", json={})
        assert r.status_code == 403 and r.json()["error"]["details"]["missing"] == ["quality.manage"]
    finally:
        raw.__exit__(None, None, None)
    # content restrictions: nothing about a recording kid can't see
    kid_user = db.scalar(select(User).where(User.username == "kid"))
    assert kid_user is not None
    kid_user.restrictions, track.explicit = {"hide_explicit": True, "library_root_ids": []}, True
    db.commit()
    raw, kid = _as(app, "kid")
    try:
        for path in ("/quality/upgrades", "/quality/watchlist", "/quality/reviews",
                     f"/tracks/{track.id}/quality/candidates"):  # fmt: skip
            assert kid.get(f"{API}{path}").json()["items"] == [], path
        for path in (f"/quality/upgrades/{candidate.id}", f"/tracks/{track.id}/quality/upgrades"):
            assert kid.get(f"{API}{path}").status_code == 404, path
        # nor can kid act on it: every write route on a recording answers 404 like the reads
        base = f"{API}/tracks/{track.id}/quality"
        for method, path in (("post", "search-upgrades"), ("post", "request-upgrade"), ("put", "monitor"),
                             ("delete", "monitor"), ("post", "analyze"), ("post", "verify"),
                             ("post", "accept-fallback"), ("post", "approve-fallback")):  # fmt: skip
            r = (
                kid.delete(f"{base}/{path}")
                if method == "delete"
                else getattr(kid, method)(f"{base}/{path}", json={})
            )
            assert r.status_code == 404, (method, path, r.status_code)
    finally:
        raw.__exit__(None, None, None)
    raw, sam = _as(app, "sam")
    try:
        assert len(sam.get(f"{API}/quality/watchlist", params={"status": "active"}).json()["items"]) == 1
        assert len(sam.get(f"{API}/quality/upgrades").json()["items"]) == 1
    finally:
        raw.__exit__(None, None, None)
