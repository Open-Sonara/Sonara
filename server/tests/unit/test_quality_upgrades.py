"""Sonara Quality (Phase 36), QU without a database: provider claims (normalized, labelled claimed, never from
catalog availability), profile-aware acquisition decisions (preferred, acceptable, temporary fallback, ask, best
available, existing recording only, strict rejection), how a candidate's state is decided (identity first; another
mastering goes to review), the mastering comparison (unknown without measures), search backoff and HTTP 429
detection, and the yt-dlp description arguments."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from sonara.providers.acquisition.base import SourceRef
from sonara.providers.catalog.base import Unavailable
from sonara.services.external_discovery import finding
from sonara.services.quality import candidates, claims, facts, monitor, verify
from sonara.services.quality.types import EffectiveProfile, MatchResult
from tests import quality_upgrade_stubs as stubs

# --- claims ---------------------------------------------------------------------------------------------------------


def test_youtube_claims_describe_the_format_the_download_keeps() -> None:
    raw = {"duration": 213.4, "acodec": "none", "requested_formats": [
        {"acodec": "none", "vcodec": "avc1", "format_id": "137"},
        {"acodec": "opus", "abr": 129.5, "asr": 48000, "audio_channels": 2, "filesize": 3_400_000,
         "format_id": "251"}]}  # fmt: skip
    got = claims.normalize(raw, provider="youtube")
    assert got == {"codec": "opus", "container": "ogg", "bitrate_kbps": 130, "sample_rate_hz": 48000, "channels": 2,
                   "lossless": False, "size_bytes": 3_400_000, "duration_ms": 213_400, "format": "251",
                   "source": "yt_dlp_format", "provider": "youtube"}  # fmt: skip
    aac = claims.normalize({"acodec": "mp4a.40.2", "abr": 128, "ext": "m4a"}, provider="youtube")
    assert (aac["codec"], aac["codec_profile"], aac["container"]) == ("aac", "lc", "mp4")
    # a search result says nothing about formats: only the provider, no quality claim
    assert claims.normalize({}, provider="youtube") == {"provider": "youtube"}


def test_archive_jamendo_soundcloud_and_feed_claims() -> None:
    flac = claims.normalize({"format": "24bit Flac", "size": "52000000", "length": "3:25", "source": "original"},
                            provider="internet_archive")  # fmt: skip
    assert flac == {"codec": "flac", "container": "flac", "lossless": True, "bit_depth": 24, "size_bytes": 52_000_000,
                    "duration_ms": 205_000, "format": "24bit Flac", "source": "archive_original",
                    "provider": "internet_archive"}  # fmt: skip
    mp3 = claims.normalize({"format": "128Kbps MP3", "length": "205.3", "source": "derivative"},
                           provider="internet_archive")  # fmt: skip
    assert (mp3["codec"], mp3["bitrate_kbps"], mp3["source"]) == ("mp3", 128, "archive_derivative")
    jamendo = claims.normalize({"audiodownload_allowed": True, "audiodownload": "https://x/y.mp3", "duration": 200},
                               provider="jamendo")  # fmt: skip
    assert (jamendo["codec"], jamendo["format"], jamendo["lossless"]) == ("mp3", "mp32", False)
    # no download offered: availability in the catalog claims nothing about quality
    assert claims.normalize({"audiodownload_allowed": False, "duration": 200}, provider="jamendo") == {
        "provider": "jamendo"}  # fmt: skip
    sc = claims.normalize({"downloadable": True, "original_format": "wav", "original_content_size": 40_000_000,
                           "duration": 200_000}, provider="soundcloud")  # fmt: skip
    assert (sc["codec"], sc["container"], sc["lossless"], sc["size_bytes"]) == (
        "pcm",
        "wav",
        True,
        40_000_000,
    )
    assert claims.normalize({"downloadable": False, "original_format": "wav"}, provider="soundcloud") == {
        "provider": "soundcloud"}  # fmt: skip
    feed = claims.normalize({"mime": "audio/mpeg", "length": "4000000"}, provider="feed")
    assert (feed["codec"], feed["size_bytes"], feed["source"]) == ("mp3", 4_000_000, "feed_enclosure")
    assert claims.normalize({"anything": 1}, provider="someone_else") == {"provider": "someone_else"}


def test_file_header_claims_and_facts_are_claimed() -> None:
    got = claims.normalize({"codec": "pcm_s24le", "container": "mov", "bitrate_kbps": 2304, "sample_rate_hz": 48000,
                            "bit_depth": 24, "channels": 2, "lossless": True, "duration_ms": 1000}, provider="inbox")  # fmt: skip
    assert (got["codec"], got["container"], got["source"]) == ("pcm", "mp4", "file_header")
    f = facts.from_claims(got)
    assert f.codec.provenance == "claimed" and f.lossless.value is True and f.provenance_source == "inbox"
    assert claims.clean({"codec": "mp3", "url": "https://x", "path": "/a", "bitrate_kbps": None}) == {
        "codec": "mp3"
    }


def test_describe_asks_ytdlp_for_the_download_format(monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.providers.acquisition import registry

    seen: list[list[str]] = []

    class FakeYouTube:
        id = "youtube"

        def parse(self, url: str) -> SourceRef:
            assert url == "https://youtu.be/abcdefghijk"
            return SourceRef("youtube", "video", "abcdefghijk", "https://www.youtube.com/watch?v=abcdefghijk")

        def _run_json(self, args: list[str], workdir: Any) -> dict[str, Any]:
            seen.append(args)
            return {"acodec": "opus", "abr": 160, "asr": 48000}

    monkeypatch.setattr(registry, "_providers", {"youtube": FakeYouTube()})
    got = claims.describe_url("youtube", "https://youtu.be/abcdefghijk")
    assert got["codec"] == "opus" and got["bitrate_kbps"] == 160
    assert seen == [["--dump-single-json", "--no-playlist", "--skip-download", "-f", "bestaudio/best", "--",
                     "https://www.youtube.com/watch?v=abcdefghijk"]]  # fmt: skip
    # other providers' claims come with the search: nothing to fetch
    assert claims.describe_url("jamendo", "https://jamendo.com/track/1") == {"provider": "jamendo"}


# --- acquisition decisions (52.12) ------------------------------------------------------------------------------------


def _hit(codec: str, *, bitrate: int | None = None, authorized: bool = True, score: int = 95,
         name: str | None = None) -> dict[str, Any]:  # fmt: skip
    claimed = {"codec": codec, "provider": "internet_archive"}
    if bitrate:
        claimed["bitrate_kbps"] = bitrate
    return {"url": f"https://archive.org/details/x/{name or codec}", "provider": "internet_archive",
            "title": "Song", "score": score, "authorized": authorized, "claims": claimed}  # fmt: skip


@pytest.fixture
def evaluator(monkeypatch: pytest.MonkeyPatch) -> None:
    stubs.install(monkeypatch)


@pytest.mark.usefixtures("evaluator")
def test_preferred_quality_is_acquired_first() -> None:
    found = [_hit("mp3", bitrate=320), _hit("opus"), _hit("flac")]
    for mode in ("strict", "acceptable", "temporary", "ask", "best_available", "existing_only"):
        choice = candidates.select_for_acquisition(found, stubs.profile(mode))
        assert choice["decision"] == "acquire", mode
        assert choice["entry"]["claims"]["codec"] == "flac" and choice["tier"]["kind"] == "preferred"
    assert [e["claims"]["codec"] for e, _ in candidates.rank_found(found, stubs.profile())] == [
        "flac",
        "opus",
        "mp3",
    ]


@pytest.mark.usefixtures("evaluator")
def test_fallback_decisions_follow_the_profile() -> None:
    acceptable = [_hit("opus")]
    temporary = [_hit("mp3", bitrate=256)]
    decide = candidates.select_for_acquisition
    assert decide(acceptable, stubs.profile("acceptable"))["decision"] == "acquire"
    assert decide(temporary, stubs.profile("acceptable"))["decision"] == "none"
    assert decide(temporary, stubs.profile("temporary"))["decision"] == "temporary"
    assert decide(temporary, stubs.profile("best_available"))["decision"] == "temporary"
    asked = decide(acceptable, stubs.profile("ask"))
    assert (
        asked["decision"] == "ask"
        and asked["entry"] is None
        and asked["alternatives"][0]["tier"]["kind"] == "acceptable"
    )
    assert decide(acceptable, stubs.profile("existing_only"))["decision"] == "acquire"
    assert decide(temporary, stubs.profile("existing_only"))["decision"] == "none"
    # below the minimum is never taken, whatever the mode
    assert decide([_hit("mp3", bitrate=128)], stubs.profile("best_available"))["decision"] == "none"
    # unauthorized results and results too far from the recording are never acquired
    assert decide([_hit("flac", authorized=False)], stubs.profile())["decision"] == "none"
    assert decide([_hit("flac", score=60)], stubs.profile())["decision"] == "none"
    # without a profile: today's behaviour (the finder's best authorized result)
    plain = decide([_hit("mp3", bitrate=128, name="a"), _hit("flac", name="b")], EffectiveProfile.none())
    assert plain["decision"] == "acquire" and plain["entry"]["url"].endswith("/a")


@pytest.mark.usefixtures("evaluator")
def test_strict_profiles_reject_anything_but_the_preferred_tier() -> None:
    strict = stubs.profile("strict")
    found = [_hit("opus"), _hit("mp3", bitrate=320), {"url": "https://youtu.be/x", "provider": "youtube",
                                                      "score": 99, "authorized": True, "claims": {"provider": "youtube"}}]  # fmt: skip
    assert candidates.rank_found(found, strict) == []
    choice = candidates.select_for_acquisition(found, strict)
    assert choice["decision"] == "none" and choice["entry"] is None
    # a temporary-fallback profile takes an unknown-quality result only as a temporary fallback
    youtube_only = [found[2]]
    assert (
        candidates.select_for_acquisition(youtube_only, stubs.profile("temporary"))["decision"] == "temporary"
    )
    assert candidates.select_for_acquisition(youtube_only, stubs.profile("acceptable"))["decision"] == "ask"


# --- deciding a candidate's state -----------------------------------------------------------------------------------


def _row(source: str = "provider") -> Any:
    return SimpleNamespace(source=source)


def _assessed(
    kind: str | None, *, eligible: bool = True, approval: bool = False, mode: str = "temporary"
) -> dict[str, Any]:
    return {"assessed": True, "eligible": eligible, "requires_approval": approval, "fallback_mode": mode,
            "tier": {"key": kind, "rank": 0, "kind": kind} if kind else None, "reasons": ["why"]}  # fmt: skip


SAME = MatchResult("same", 0.97, "unknown", "title_duration")


def test_candidate_states_identity_first_then_the_profile() -> None:
    decide = candidates._decide
    cover = MatchResult(
        "different", 0.0, "unknown", "version", ("It's another version (cover), not this recording.",)
    )
    assert decide(_row(), cover, _assessed("preferred"), force_review=False)[0:2] == (
        "excluded", "It's another version (cover), not this recording.")  # fmt: skip
    assert decide(_row(), SAME, _assessed("preferred"), force_review=False) == ("found", None, None)
    assert decide(_row(), SAME, _assessed("rejected"), force_review=False)[0] == "excluded"
    assert decide(_row(), SAME, _assessed("acceptable", mode="strict"), force_review=False)[0] == "excluded"
    assert (
        decide(_row(), SAME, _assessed("acceptable", mode="existing_only"), force_review=False)[0]
        == "excluded"
    )
    assert (
        decide(_row("inbox"), SAME, _assessed("acceptable", mode="existing_only"), force_review=False)[0]
        == "found"
    )
    assert decide(_row(), SAME, _assessed("preferred", eligible=False), force_review=False)[0:2] == (
        "excluded",
        "why",
    )
    assert (
        decide(_row(), SAME, _assessed("acceptable", mode="ask"), force_review=False)[2]
        == "ask_before_fallback"
    )
    assert decide(_row(), SAME, _assessed("preferred", approval=True), force_review=False)[2] == "profile"
    unsure = MatchResult("review", 0.85, "unknown", "title_duration")
    assert decide(_row(), unsure, _assessed("preferred"), force_review=False)[2] == "low_confidence"
    assert decide(_row("inbox"), SAME, _assessed("preferred"), force_review=True)[2] == "inbox"
    # not assessed (no evaluator yet): listed, never excluded or eligible
    not_assessed = {"assessed": False, "eligible": False, "requires_approval": False}
    assert decide(_row(), SAME, not_assessed, force_review=False) == ("found", None, None)


def test_another_mastering_always_goes_to_review() -> None:
    remaster = MatchResult("review", 0.5, "different", "version", ("mastered again",))
    state, _, why = candidates._decide(_row(), remaster, _assessed("preferred"), force_review=False)
    assert (state, why) == ("review", "mastering_different")
    measured_other = MatchResult("same", 0.95, "different", "library")
    assert candidates._decide(_row("library"), measured_other, _assessed("preferred"), force_review=False)[2] == (
        "mastering_different")  # fmt: skip


def test_mastering_comparison_is_unknown_without_measures() -> None:
    assert verify.compare_mastering(None, {"loudness": -9.0})[0] == "unknown"
    assert verify.compare_mastering({"loudness": -9.0}, None)[0] == "unknown"
    assert (
        verify.compare_mastering({"loudness": -9.0, "range": 6.0}, {"loudness": -9.4, "range": 6.5})[0]
        == "same"
    )
    assert (
        verify.compare_mastering({"loudness": -14.0, "range": 9.0}, {"loudness": -8.0, "range": 4.0})[0]
        == "different"
    )


# --- monitoring -----------------------------------------------------------------------------------------------------


def test_backoff_doubles_up_to_the_maximum() -> None:
    assert monitor.backoff(1, hours=24, max_days=30) == timedelta(hours=24)
    assert monitor.backoff(2, hours=24, max_days=30) == timedelta(hours=48)
    assert monitor.backoff(4, hours=24, max_days=30) == timedelta(days=8)
    assert monitor.backoff(9, hours=24, max_days=30) == timedelta(days=30)
    assert monitor.backoff(500, hours=24, max_days=30) == timedelta(days=30)


def test_the_watchlist_reasons_are_what_sonara_produces() -> None:
    """A damaged or suspected file is watched through its profile (below its desired tier), never under a reason of
    its own: nothing produces "integrity" or "suspected_transcode", so nothing accepts or ranks them either."""
    import uuid

    from sonara.core.errors import ValidationFailed
    from sonara.models.quality import WATCH_REASONS
    from sonara.services.quality import watch

    assert set(WATCH_REASONS) == set(watch.REASON_STRENGTH)
    assert set(monitor.AUTOMATIC_REASONS) <= set(WATCH_REASONS)
    for reason in ("integrity", "suspected_transcode"):
        assert reason not in WATCH_REASONS
        with pytest.raises(ValidationFailed):
            watch.request(None, None, uuid.uuid4(), reason=reason)  # type: ignore[arg-type]


def test_http_429_is_a_rate_limit_not_an_outage() -> None:
    assert finding.rate_limited(Unavailable("jamendo is busy (HTTP 429)"))
    assert finding.rate_limited(Exception("Temporary problem: HTTP Error 429: Too Many Requests"))
    assert not finding.rate_limited(Unavailable("jamendo is busy (HTTP 503)"))
    assert not finding.rate_limited(OSError("connection reset"))


def test_problem_messages_never_keep_links() -> None:
    assert candidates._clean_text("youtube: failed for https://www.youtube.com/watch?v=x now") == (
        "youtube: failed for <link> now")  # fmt: skip
