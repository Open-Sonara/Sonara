"""Sonara Blend (Phase 42): the taste document, its size limits and its way through JSON."""

from __future__ import annotations

import json
import uuid
from datetime import date

import pytest
from pydantic import ValidationError

from sonara.services.blend.taste import document as doc
from tests.blend_helpers import make_profile


def test_round_trip_keeps_everything() -> None:
    track, artist = f"t:{uuid.uuid4()}", uuid.uuid4()
    profile = make_profile(
        tracks={track: 0.8, f"x:{uuid.uuid4()}": 0.4}, artists={artist: 3, uuid.uuid4(): 1}, genres={"g": 1},
        decades={"1990": 1}, sound={"bpm": 120.5, "energy": 0.7}, likes=[], explicit="clean", mode="prefer_types",
        preferred_types=["remix"], excluded_types=["live"], discovered=[track], forgotten=[track],
        warnings=["history_paused"], since=date(2027, 1, 1), with_private=True,
    )  # fmt: skip
    profile.affinities[0].work_id = uuid.uuid4()
    stored = json.loads(json.dumps(profile.to_json()))
    again = doc.TasteProfile.from_json(stored)
    assert again.to_json() == stored
    assert again.since == date(2027, 1, 1) and again.with_private and again.versions.explicit == "clean"
    assert (
        again.affinities[0].track_id == uuid.UUID(track[2:])
        and again.affinities[0].external_recording_id is None
    )
    assert again.window("now").of("artists")[str(artist)] == 0.75
    assert again.window("now").known["artists"] == 1.0 and "languages" not in again.window("now").known
    assert 0.7 < again.affinities[0].score < 1 and again.confidence == profile.confidence


def test_another_shape_is_refused() -> None:
    with pytest.raises(ValueError, match="version"):
        doc.TasteProfile.from_json({**make_profile().to_json(), "version": 99})
    with pytest.raises(ValueError, match="version"):
        doc.TasteProfile.from_json({})


def test_size_limits_keep_the_strongest() -> None:
    profile = make_profile(tracks={f"t:{uuid.uuid4()}": i / 2000 for i in range(2000)},
                           artists={uuid.uuid4(): i + 1 for i in range(900)}, likes=[])  # fmt: skip
    profile.likes.tracks = [f"t:{uuid.uuid4()}" for _ in range(6000)]
    stored = profile.to_json()
    assert len(stored["affinities"]) == doc.MAX_AFFINITIES and len(stored["likes"]["tracks"]) == doc.MAX_SAID
    scores = [a.score for a in profile.affinities]
    assert scores == sorted(scores, reverse=True)
    kept = stored["windows"]["now"]["shares"]["artists"]
    assert len(kept) == doc.MAX_SHARES["artists"]
    assert sum(kept.values()) < 1  # a share is of everything, also of what isn't kept
    assert len(json.dumps(stored)) < 1_200_000


def test_shares_and_confidence() -> None:
    assert doc.shares({"a": 3, "b": 1, "c": 0, "d": -2}) == {"a": 0.75, "b": 0.25}
    assert doc.shares({}) == {} and doc.shares({"a": 0}) == {}
    assert doc.shares({"a": 2, "b": 1, "c": 1}, top=1) == {"a": 0.5}
    assert doc.confidence(0, 0) == 0 and doc.confidence(50, 0) == 0.5 and doc.confidence(0, 10) == 0.5
    assert doc.confidence(None, None) == 0 and doc.confidence(5000, 0) > 0.98


def test_score_comes_from_the_parts() -> None:
    played = doc.TrackAffinity("t:1", now=1, year=1, earlier=1, completion=1.0)
    assert played.score == 1 and doc.TrackAffinity("t:1", liked=True).score == pytest.approx(doc.SAID_LIKED)
    early = doc.TrackAffinity("t:1", earlier=1)
    assert early.score == pytest.approx(0.15) and doc.TrackAffinity("t:1", earlier=1, liked=True).score > 0.6
    skipped = doc.TrackAffinity("t:1", now=1, completion=0.0)
    assert skipped.score < doc.TrackAffinity("t:1", now=1, completion=1.0).score


def test_blended_distribution() -> None:
    profile = make_profile(artists={"a": 1}, plays=100)
    profile.windows["now"].put("artists", {"b": 1})
    mixed = profile.blended("artists")
    assert sum(mixed.values()) == pytest.approx(1) and mixed["a"] > mixed["b"] > 0.3
    assert profile.blended("artists", {"now": 1}) == {"b": 1.0}
    assert profile.blended("genres") == {}


def test_guest_input_is_strict() -> None:
    given = doc.GuestInput.model_validate({"artists": [{"name": " Ada "}], "answers": {"energy": "calm"}})
    assert given.artists[0].name == "Ada" and not given.empty and doc.GuestInput().empty
    for wrong in ({"artists": [{"name": ""}]}, {"ratings": [{"key": "nope", "rating": 3}]}, {"email": "x"},
                  {"tracks": [{"title": "x"}] * 501}, {"answers": {"energy": "loud"}}):  # fmt: skip
        with pytest.raises(ValidationError):
            doc.GuestInput.model_validate(wrong)
