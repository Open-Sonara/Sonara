"""Scrobbling (Phase 43): the services' rules, names, signatures and sentences, without a database."""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest

from sonara.services.scrobble import accounts, registry, sender
from sonara.services.scrobble.clients import lastfm, listenbrainz

LASTFM = registry.SERVICES["lastfm"]
LB = registry.SERVICES["listenbrainz"]


@pytest.mark.parametrize(
    ("service", "played_ms", "duration_ms", "expected"),
    [
        (LASTFM, 30_000, 30_000, False),  # "longer than 30 seconds"
        (LASTFM, 15_500, 31_000, True),
        (LASTFM, 30_000, 200_000, False),  # a play for Sonara, not for them: half comes first
        (LASTFM, 100_000, 200_000, True),
        (LASTFM, 240_000, 3_600_000, True),  # four minutes of an hour
        (LASTFM, 239_999, 3_600_000, False),
        (LB, 10_000, 20_000, True),  # no minimum length there
        (LB, 9_999, 20_000, False),
        (LB, 240_000, None, True),  # an unknown length needs four minutes
        (LB, 100_000, None, False),
    ],
)
def test_the_services_own_rule(
    service: registry.Service, played_ms: int, duration_ms: int | None, expected: bool
) -> None:
    assert registry.long_enough(service, played_ms, duration_ms) is expected


def test_last_fm_signature_orders_names_by_their_bytes() -> None:
    params = {f"artist[{i}]": f"a{i}" for i in range(12)}
    params |= {"method": "track.scrobble", "api_key": "k", "sk": "s"}
    # [10] and [11] come before [2], and the secret is hashed as UTF-8
    text = "api_keyk" + "".join(f"artist[{i}]a{i}" for i in (0, 10, 11, 1, 2, 3, 4, 5, 6, 7, 8, 9))
    expected = hashlib.md5(
        (text + "methodtrack.scrobblesksübersecret").encode(), usedforsecurity=False
    ).hexdigest()
    assert lastfm.signature(params, "übersecret") == expected


def test_unknown_values_are_left_out() -> None:
    play = {"artist": "Ana", "title": "Song", "started": 1}
    assert lastfm._track(play, index=3) == {"artist[3]": "Ana", "track[3]": "Song"}
    meta = listenbrainz.metadata({**play, "duration_ms": 1234, "artist_mbids": []})
    assert set(meta) == {"artist_name", "track_name", "additional_info"}
    assert meta["additional_info"]["duration_ms"] == 1234
    assert "artist_mbids" not in meta["additional_info"] and "duration" not in meta["additional_info"]


def test_every_reason_has_a_sentence_without_a_hole() -> None:
    for code in registry.REASONS:
        text = registry.sentence(code, "Last.fm")
        assert text and "{" not in text and text.endswith(".")
    assert registry.sentence(None, "Last.fm") is None
    assert registry.sentence("made up", "Last.fm")  # an unknown code never breaks the page


@pytest.mark.parametrize(
    "given",
    [
        "https://maloja.example/apis/listenbrainz",
        "https://maloja.example/apis/listenbrainz/",
        "https://maloja.example/apis/listenbrainz/1",
        "https://maloja.example/apis/listenbrainz/1/submit-listens",
    ],
)
def test_addresses_people_copy(given: str) -> None:
    assert accounts.normal_address(given) == "https://maloja.example/apis/listenbrainz"


def test_the_wait_grows_and_spreads() -> None:
    for n in range(1, 12):
        exact = min(timedelta(minutes=2 ** (n - 1)), sender.LONGEST_WAIT)
        assert exact <= sender.backoff(n) <= exact * 1.2 + timedelta(seconds=1)
    assert len({sender.backoff(1) for _ in range(20)}) > 1
    # what the service asked for, whatever happened before
    assert timedelta(seconds=10) <= sender.backoff(5, 10) <= timedelta(seconds=12)
