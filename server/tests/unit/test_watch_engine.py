"""Sonara Watch (Phase 37), the engine (WE), without a database: ListenBrainz's fresh-releases answer, rate-limit
detection, release-day parsing, per-provider caps in the hot counters, and what providers can't do."""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from sonara.providers.catalog import listenbrainz
from sonara.providers.catalog.base import ProviderError
from sonara.services.watch import providers, schedule, usage


@pytest.fixture(autouse=True)
def _fresh_usage() -> None:
    usage._pending.clear()


def test_fresh_releases_are_parsed_as_plain_text_and_need_an_artist() -> None:
    artist, group = uuid.uuid4(), uuid.uuid4()
    found = listenbrainz.parse({"payload": {"releases": [
        {"artist_mbids": [str(artist), "not-a-uuid"], "release_group_mbid": str(group), "release_mbid": None,
         "release_name": "<script>x</script>New &amp; <b>Bold</b>", "release_date": "2026-12-04",
         "release_group_primary_type": "Album"},
        {"artist_mbids": [], "release_name": "Nobody"},  # no artist identity: left out
        {"artist_mbids": [str(artist)], "release_name": "Some day", "release_date": "soon"},
        "junk",
    ]}})  # fmt: skip
    assert len(found) == 2
    first = found[0]
    assert (
        first.artist_mbids == (artist,) and first.release_group_mbid == group and first.release_mbid is None
    )
    assert "<" not in first.title and "Bold" in first.title and "&amp;" not in first.title
    assert first.release_date == "2026-12-04" and first.primary_type == "Album"
    assert found[1].release_date is None  # never a day that wasn't given
    with pytest.raises(ProviderError):
        listenbrainz.parse({"error": "nope"})


def test_rate_limits_and_release_days() -> None:
    assert schedule.rate_limited("deezer", "deezer is busy (HTTP 429)")
    assert schedule.rate_limited("musicbrainz", "MusicBrainz is busy (HTTP 503); will retry later")
    assert not schedule.rate_limited("deezer", "deezer is busy (HTTP 503)")
    assert not schedule.rate_limited("musicbrainz", "musicbrainz has no such item")
    assert schedule.parse_day("2027-03-14") == date(2027, 3, 14)
    assert schedule.parse_day("2027-03") == date(2027, 3, 1)
    assert schedule.parse_day("2027") == date(2027, 1, 1)
    assert schedule.parse_day(None) is None and schedule.parse_day("someday") is None


def test_provider_caps_reserve_within_the_day() -> None:
    assert usage.reserve("deezer", 2, 3) and not usage.reserve("deezer", 2, 3)  # nothing counted when refused
    assert usage.reserve("deezer", 1, 3) and not usage.reserve("deezer", 1, 3)
    assert usage.hot()["deezer"]["requests"] == 3
    # what the rollup stored survives a Redis restart
    assert not usage.reserve("musicbrainz", 1, 10, floor=10)
    assert not usage.reserve("musicbrainz", 1, 0)  # a cap of 0 turns the provider off for monitoring
    usage.record("musicbrainz", errors=1, throttled=1)
    assert usage.hot()["musicbrainz"] == {"requests": 0, "errors": 1, "throttled": 1}


def test_what_providers_cant_do_is_said_for_known_capabilities() -> None:
    from sonara.providers.catalog.base import Capability

    known = {str(c) for c in Capability}
    for provider, reasons in providers.UNAVAILABLE.items():
        assert reasons, provider
        for capability, reason in reasons.items():
            assert capability in known, (provider, capability)
            assert reason.endswith("."), (provider, capability)
    assert set(providers.WATCH_CAPABILITIES) <= known


def test_no_provider_says_it_both_can_and_cant_do_something() -> None:
    # TIDAL follows public playlists since Phase 37: its old "imported once" reason contradicted its capability
    for provider, reasons in providers.UNAVAILABLE.items():
        assert not set(reasons) & set(providers.capabilities(provider)), provider
