"""Sonara Quality (Phase 36), QU with QP's real profiles, status and improvement rule: a shared profile's monitoring
settings drive the watchlist. ``monitoring.enabled`` puts the recordings below their desired tier on it (and turning
it off stops those entries, not people's); ``monitoring.policy`` decides when to stop (an acceptable tier, the
preferred mastering), what's offered (significant improvements only) and whether Sonara watches at all (never);
``monitoring.max_attempts`` caps searches per recording; ``mastering.preference`` decides which mastering is wanted.
A personal profile never creates shared entries. Provider searches never reach the network."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artist,
    LibraryRoot,
    QualityProfile,
    QualityProfileAssignment,
    QualityUpgradeCandidate,
    QualityWatch,
    Track,
    User,
)
from sonara.services.quality import candidates, monitor, policy, profiles, status, watch
from tests.helpers import complete_setup
from tests.integration.test_quality_upgrades import ARTIST, Search, _file, _quality, _run, _track

pytestmark = pytest.mark.integration
API = "/api/v1"
LADDER = [
    {"key": "lossless", "label": "Lossless", "kind": "preferred", "rules": [{"lossless": True}]},
    {"key": "high", "label": "High lossy", "kind": "acceptable",
     "rules": [{"codecs": ["mp3", "opus"], "min_bitrate_kbps": {"mp3": 256, "opus": 128}}]},
    {"key": "low", "label": "Low lossy", "kind": "temporary", "rules": [{"codecs": ["mp3", "opus"]}]},
]  # fmt: skip


@pytest.fixture
def home(client: TestClient, db: Session, music_dir: Path, dispatched: list[Any]) -> dict[str, Any]:
    """A library with Mira Vale, and the server's monitoring switch on."""
    api = complete_setup(client)
    r = api.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    root = db.get(LibraryRoot, uuid.UUID(r.json()["id"]))
    artist = Artist(name=ARTIST, sort_name=ARTIST, name_normalized=ARTIST.lower())
    db.add(artist)
    db.flush()
    admin = db.scalar(select(User).where(User.username == "admin"))
    assert root is not None and admin is not None
    _quality(db, monitoring_enabled=True)
    return {"api": api, "root": root, "artist": artist, "admin": admin}


def _song(home: dict[str, Any], db: Session, title: str, *, codec: str = "mp3", bitrate: int = 256,
          album: Album | None = None) -> Track:  # fmt: skip
    track = _track(db, title, home["artist"])
    if album is not None:
        track.album_id = album.id
    audio = _file(db, home["root"], track, f"{title.lower().replace(' ', '-')}.{codec}", codec=codec, bitrate=bitrate,
                  lossless=codec == "flac")  # fmt: skip
    track.primary_audio_file_id = audio.id
    db.flush()
    return track


def _album(home: dict[str, Any], db: Session, title: str, *, year: int | None, original: int | None) -> Album:
    album = Album(title=title, title_normalized=title.lower(), album_artist_id=home["artist"].id, release_year=year,
                  original_year=original)  # fmt: skip
    db.add(album)
    db.flush()
    return album


def _house(home: dict[str, Any], db: Session, **settings: Any) -> QualityProfile:
    """A shared profile governing the whole server."""
    profile = profiles.create(
        db, home["admin"], name="House", scope="system", settings={"tiers": LADDER, **settings}
    )
    db.add(QualityProfileAssignment(profile_id=profile.id, target_kind="server", target_id=None, priority=0))
    db.commit()
    return profile


def _change(home: dict[str, Any], db: Session, profile: QualityProfile, **sections: dict[str, Any]) -> None:
    """Change sections of a profile as the editor does (the recordings it governs are assessed again)."""
    settings = {**profile.settings, **{k: {**profile.settings[k], **v} for k, v in sections.items()}}
    profiles.update(db, home["admin"], profile, settings=settings)
    status.refresh_dirty(db)
    db.commit()


def _assess(db: Session, *tracks: Track) -> None:
    status.refresh(db, [t.id for t in tracks])
    db.commit()


def _entry(db: Session, track: Track) -> QualityWatch | None:
    db.expire_all()
    return watch.active_for(db, track.id)


def _last(db: Session, track: Track) -> QualityWatch:
    db.expire_all()
    found = db.scalar(select(QualityWatch).where(QualityWatch.track_id == track.id)
                      .order_by(QualityWatch.created_at.desc()).limit(1))  # fmt: skip
    assert found is not None
    return found


def _pass(db: Session) -> dict[str, Any]:
    summary = monitor.run(db)
    db.commit()
    return summary


# --- monitoring.enabled ---------------------------------------------------------------------------------------------


def test_a_shared_profile_with_monitoring_watches_what_is_below_its_desired_tier(home: dict[str, Any],
                                                                                 db: Session) -> None:  # fmt: skip
    below = _song(home, db, "Night Drive")  # 256 kbps MP3: acceptable, below the desired lossless tier
    done = _song(home, db, "Morning Light", codec="flac", bitrate=900)
    asked = _song(home, db, "Evening Rain")
    house = _house(home, db)  # monitoring off by default
    _assess(db, below, done, asked)
    watch.request(db, home["admin"], asked.id)
    db.commit()
    assert _pass(db)["profile_watched"] == 0 and _entry(db, below) is None

    _change(home, db, house, monitoring={"enabled": True})
    assert _pass(db)["profile_watched"] == 1
    entry = _entry(db, below)
    assert entry is not None
    assert (entry.reason, entry.requested_profile_id, entry.target_tier_rank, entry.request_only,
            entry.requested_by_id) == ("below_target", house.id, 0, False, None)  # fmt: skip
    # searched and offered, never downloaded automatically: monitoring is "manual" until a manager allows automatic
    assert status.get(db, below.id).monitoring == "manual"  # type: ignore[union-attr]
    assert candidates.auto_upgrade(db, entry) is None
    assert _entry(db, done) is None
    asked_entry = _entry(db, asked)
    assert asked_entry is not None and asked_entry.reason == "requested"  # a person's entry stays a person's
    assert _pass(db)["profile_watched"] == 0  # one entry per recording

    # monitoring off: the profile's entry stops, the one a person asked for stays
    _change(home, db, house, monitoring={"enabled": False})
    assert _pass(db)["profile_stopped"] == 1
    stopped = _last(db, below)
    assert (stopped.status, stopped.stopped_reason) == ("stopped", "profile_monitoring_off")
    assert _entry(db, asked) is not None
    # and on again: it's back
    _change(home, db, house, monitoring={"enabled": True})
    assert _pass(db)["profile_watched"] == 1 and _entry(db, below) is not None


def test_the_hourly_pass_starts_on_an_empty_watchlist(home: dict[str, Any], db: Session) -> None:
    """The ``quality.monitor`` schedule's guard: an empty watchlist doesn't keep a profile that looks for upgrades, or
    a temporary fallback, from being watched; officials assigned nowhere, a profile that doesn't look and a profile
    waiting for review don't start it."""
    from sonara.worker import tasks_quality as tasks

    profiles.ensure_official(db)  # Strict and Flexible Audiophile look for upgrades, but govern nothing here
    below = _song(home, db, "Night Drive")  # acceptable, below the desired lossless tier
    house = _house(home, db)  # monitoring off
    _assess(db, below)
    assert db.scalar(select(QualityWatch.id)) is None
    assert tasks.monitor.run() == {"skipped": "nothing_to_do"}
    _change(home, db, house, monitoring={"enabled": True})
    house.needs_review = True  # an imported profile nobody reviewed yet doesn't drive monitoring
    db.commit()
    assert tasks.monitor.run() == {"skipped": "nothing_to_do"}
    house.needs_review = False
    db.commit()
    summary = tasks.monitor.run()
    assert summary["profile_watched"] == 1 and summary["queued"] == 1, summary
    assert _entry(db, below) is not None

    # a temporary fallback under a profile that doesn't look for upgrades
    watch.stop(db, _entry(db, below), "person")  # type: ignore[arg-type]
    _change(home, db, house, monitoring={"enabled": False})
    low = _song(home, db, "Morning Light", bitrate=128)
    _assess(db, low)
    assert status.get(db, low.id).compliance == "temporary"  # type: ignore[union-attr]
    assert db.scalar(select(QualityWatch.id).where(QualityWatch.status == "active")) is None
    summary = tasks.monitor.run()
    assert summary["fallbacks_watched"] == 1, summary
    assert _entry(db, low) is not None and _entry(db, low).reason == "temporary_fallback"  # type: ignore[union-attr]
    # accepted permanently: nothing left to start the pass
    watch.stop(db, _entry(db, low), "accepted")  # type: ignore[arg-type]
    status.get(db, low.id).accepted_permanently = True  # type: ignore[union-attr]
    db.commit()
    assert tasks.monitor.run() == {"skipped": "nothing_to_do"}


def test_a_personal_profile_never_creates_shared_entries(home: dict[str, Any], db: Session) -> None:
    song = _song(home, db, "Night Drive")
    mine = profiles.create(db, home["admin"], name="Mine", scope="personal",
                           settings={"tiers": LADDER, "monitoring": {"enabled": True}})  # fmt: skip
    profiles.set_personal(db, home["admin"], mine.id)
    db.commit()
    _assess(db, song)
    assert status.get(db, song.id).compliance == "no_profile"  # type: ignore[union-attr]
    summary = _pass(db)
    assert summary["profile_watched"] == 0 and _entry(db, song) is None
    assert db.scalar(select(QualityWatch.id)) is None
    # the person sees their own profile, but it gives no shared monitoring
    own = profiles.effective(db, [song.id], user=home["admin"])[song.id]
    assert own.profile_id == mine.id and policy.of(own) == policy.DEFAULT
    assert policy.for_track(db, song.id) == policy.DEFAULT
    # asking through it is a request, never a shared replacement
    entry = watch.request(db, home["admin"], song.id, profile_id=mine.id)
    assert entry.request_only is True


# --- monitoring.policy ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["until_preferred", "stop_on_acceptable"])
def test_stop_on_acceptable_ends_at_an_acceptable_tier(home: dict[str, Any], db: Session, name: str) -> None:
    low = _song(home, db, "Night Drive", bitrate=128)  # a temporary fallback
    fine = _song(home, db, "Morning Light")  # acceptable
    _house(home, db, monitoring={"enabled": True, "policy": name})
    _assess(db, low, fine)
    _pass(db)
    entry = _entry(db, low)
    assert entry is not None and entry.reason == "temporary_fallback"
    assert (_entry(db, fine) is not None) is (name == "until_preferred")
    # the fallback gets an acceptable file
    better = _file(db, home["root"], low, "night-drive-320.mp3", bitrate=320)
    low.primary_audio_file_id = better.id
    db.commit()
    _assess(db, low)
    _pass(db)
    last = _last(db, low)
    if name == "stop_on_acceptable":
        assert (last.status, last.stopped_reason) == ("satisfied", "acceptable_reached")
    else:
        assert last.status == "active"  # still looking for the desired lossless tier


def test_never_watches_nothing_on_its_own_but_a_person_may_ask(home: dict[str, Any], db: Session) -> None:
    low = _song(home, db, "Night Drive", bitrate=128)
    fine = _song(home, db, "Morning Light")
    asked = _song(home, db, "Evening Rain")
    house = _house(home, db)
    _assess(db, low, fine, asked)
    _pass(db)
    fallback = _entry(db, low)
    assert fallback is not None and fallback.reason == "temporary_fallback"
    watch.request(db, home["admin"], asked.id)
    db.commit()

    _change(home, db, house, monitoring={"enabled": True, "policy": "never"})
    summary = _pass(db)
    assert summary["profile_stopped"] == 1 and summary["profile_watched"] == 0
    stopped = _last(db, low)
    assert (stopped.status, stopped.stopped_reason) == ("stopped", "profile_never")
    assert _entry(db, fine) is None and _entry(db, asked) is not None
    summary = _pass(db)  # the temporary fallback doesn't come back on its own
    assert summary["fallbacks_watched"] == 0 and _entry(db, low) is None


@pytest.mark.parametrize("name", ["until_preferred", "significant_only"])
def test_significant_only_offers_only_significant_improvements(
    home: dict[str, Any], db: Session, name: str
) -> None:
    song = _song(home, db, "Night Drive", bitrate=128)
    _house(home, db, monitoring={"enabled": True, "policy": name}, improvement={"bitrate_step_pct": 50})
    _assess(db, song)

    def offer(key: str, claimed: dict[str, Any]) -> QualityUpgradeCandidate:
        row, _ = candidates.record(db, song.id, source="provider", source_key=f"internet_archive:track:nd/{key}",
                                   provider="internet_archive", url=f"https://archive.org/download/nd/{key}",
                                   title="Night Drive", claimed={**claimed, "provider": "internet_archive"},
                                   evidence={"artist": ARTIST, "duration_s": 200})  # fmt: skip
        assert row is not None
        return row

    flac = offer("night-drive.flac", {"codec": "flac", "lossless": True, "sample_rate_hz": 44100})
    bigger = offer("night-drive-224.mp3", {"codec": "mp3", "bitrate_kbps": 224, "sample_rate_hz": 44100})
    db.commit()
    # two tiers better: significant; QP asks a person because its mastering can't be compared before download
    assert flac.improvement["significant"] is True and flac.improvement["monitoring_policy"] == name
    assert (flac.state, flac.improvement["review_reason"]) == ("review", "mastering_unknown")
    # the same tier with 75 % more bitrate: an improvement, not a significant one
    assert bigger.improvement["eligible"] is True and bigger.improvement["significant"] is False
    if name == "significant_only":
        assert bigger.state == "excluded" and (bigger.reason or "").startswith(
            "Not a significant improvement"
        )
    else:
        assert bigger.state == "review"


def test_preferred_mastering_goes_on_until_the_wanted_mastering(home: dict[str, Any], db: Session) -> None:
    remaster = _song(home, db, "Night Drive", codec="flac", bitrate=900)  # at the target, but a remaster
    remaster.version_tags = ["remaster"]
    first = _album(home, db, "Morning", year=1999, original=1999)
    original = _song(home, db, "Morning Light", codec="flac", bitrate=900, album=first)
    unknown = _song(home, db, "Evening Rain", codec="flac", bitrate=900)  # nothing says which mastering
    db.commit()
    _house(home, db, monitoring={"enabled": True, "policy": "preferred_mastering"},
           mastering={"preference": "original"})  # fmt: skip
    _assess(db, remaster, original, unknown)
    assert _pass(db)["profile_watched"] == 1
    entry = _entry(db, remaster)
    assert entry is not None and (entry.reason, entry.target_tier_rank) == ("mastering", 0)
    # the first release is the original; what Sonara can't tell apart isn't searched for
    assert _entry(db, original) is None and _entry(db, unknown) is None
    # at its target tier it stays on the list while it's known to be another mastering
    assert _pass(db)["closed"] == 0 and _entry(db, remaster) is not None
    # a manager pins the current mastering: the pinned one is the wanted one, so it's done
    watch.pin_mastering(db, home["admin"], remaster.id, "current")
    db.commit()
    assert _pass(db)["closed"] == 1
    last = _last(db, remaster)
    assert (last.status, last.stopped_reason) == ("satisfied", "target_reached")


# --- monitoring.max_attempts ------------------------------------------------------------------------------------------


def test_the_profile_caps_searches_per_recording(home: dict[str, Any], db: Session,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    _quality(db, monitoring_enabled=True, max_search_attempts=10)
    Search(monkeypatch)  # the providers answer, with nothing
    song = _song(home, db, "Night Drive")
    house = _house(home, db, monitoring={"max_attempts": 2})
    _assess(db, song)
    entry = watch.request(db, home["admin"], song.id)
    db.commit()
    _run(db, song)
    assert _entry(db, song) is not None
    _run(db, song)
    last = _last(db, song)
    assert last.id == entry.id and last.attempts == 2
    assert (last.status, last.stopped_reason) == ("exhausted", "max_attempts")
    # searched as often as allowed: the profile doesn't put it back on its own
    _change(home, db, house, monitoring={"enabled": True})
    assert _pass(db)["profile_watched"] == 0 and _entry(db, song) is None


# --- mastering.preference ---------------------------------------------------------------------------------------------


def test_the_mastering_preference_decides_what_is_offered(home: dict[str, Any], db: Session) -> None:
    album = _album(home, db, "Night Drive", year=2009, original=2009)  # the first release: the original
    song = _song(home, db, "Night Drive", album=album)
    house = _house(home, db, mastering={"preference": "original"})
    _assess(db, song)
    flac = {"codec": "flac", "lossless": True, "sample_rate_hz": 44100, "provider": "internet_archive"}

    def offer(key: str, title: str) -> QualityUpgradeCandidate:
        row, _ = candidates.record(db, song.id, source="provider", source_key=f"internet_archive:track:nd/{key}",
                                   provider="internet_archive", url=f"https://archive.org/download/nd/{key}",
                                   title=title, claimed=flac, evidence={"artist": ARTIST, "duration_s": 200})  # fmt: skip
        assert row is not None
        db.commit()
        return row

    # a remaster while the current file is known to be the original: set aside
    remaster = offer("remaster.flac", "Night Drive (2015 Remaster)")
    assert remaster.state == "excluded"
    assert (
        remaster.reason
        == "It's a remaster; the profile prefers the original mastering, which the current file is."
    )
    assert remaster.improvement["mastering_preference"]["effect"] == "exclude"
    # no marker: it may or may not be the original, so nothing changes and the note says so
    plain = offer("plain.flac", "Night Drive")
    assert plain.state == "review" and plain.improvement["review_reason"] == "mastering_unknown"
    note = plain.improvement["mastering_preference"]
    assert note["effect"] == "none" and "isn't known" in note["note"] and note["candidate"] is None

    # preferring a remaster: it's the one wanted, still a person's decision (never automatic)
    _change(home, db, house, mastering={"preference": "remastered"})
    remaster = offer("remaster.flac", "Night Drive (2015 Remaster)")
    assert (remaster.state, remaster.improvement["review_reason"]) == ("review", "mastering_different")
    assert (remaster.reason or "").startswith("It's a remaster, which the profile prefers.")
    assert "keep both is offered" in (remaster.reason or "")

    # the current file's mastering unknown (no release years): a known remaster under "original" goes to a person
    album.original_year = None
    db.commit()
    _change(home, db, house, mastering={"preference": "original"})
    remaster = offer("remaster.flac", "Night Drive (2015 Remaster)")
    assert (remaster.state, remaster.improvement["review_reason"]) == ("review", "mastering_different")
    assert "whether the current file is isn't known" in (remaster.reason or "")

    # keep the current mastering (the default): another mastering goes to review as before, no preference note
    _change(home, db, house, mastering={"preference": "keep_current"})
    remaster = offer("remaster.flac", "Night Drive (2015 Remaster)")
    assert (remaster.state, remaster.improvement["review_reason"]) == ("review", "mastering_different")
    assert "mastering_preference" not in remaster.improvement
    # a pinned mastering wins over the preference
    _change(home, db, house, mastering={"preference": "original"})
    watch.pin_mastering(db, home["admin"], song.id, "current")
    db.commit()
    remaster = offer("remaster.flac", "Night Drive (2015 Remaster)")
    assert remaster.state == "review" and "mastering_preference" not in remaster.improvement
