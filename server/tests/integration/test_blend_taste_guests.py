"""Sonara Blend (Phase 42): the document a person takes along (decisions §6.3) and what guests bring and enter
(``taste.from_guest``, §6.2)."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import BlendGuest, User
from sonara.services import restrictions
from sonara.services.blend import registry, taste
from sonara.services.blend.config import Sharing
from sonara.services.blend.taste import exchange, guest
from sonara.services.blend.taste.document import GuestInput, TasteProfile
from tests import blend_helpers as h
from tests.blend_taste_helpers import key

ALL = Sharing(**dict.fromkeys(registry.SWITCHES, True))


def _given(**entered: Any) -> dict[str, Any]:
    return GuestInput.model_validate(entered).model_dump(mode="json")


def _profile(db: Session, **entered: Any) -> TasteProfile:
    return guest.profile(db, _given(**entered))


# --- the document ---------------------------------------------------------------------------------------------------


@pytest.fixture
def ana(db: Session) -> User:
    person = h.make_user(db, "ana")
    ada = h.make_artist(db, "Ada")
    ada.musicbrainz_id = uuid.UUID(int=7)
    rock = h.genre(db, "Rock")
    track = h.song(db, "One", artist=ada, genres=[rock])
    track.isrc, track.explicit = "USABC1234567", True
    weak = h.song(db, "Weak", artist=ada)
    outside = h.make_external(db, "Outside", ["Zed"])
    h.store_profile(db, person, h.make_profile(
        tracks={track: 0.9, outside: 0.5, weak: 0.1}, artists={ada: 0.8, h.make_artist(db, "Bo"): 0.2},
        genres={rock: 1}, subgenres={h.genre(db, "Grunge thing", rock): 0.5}, decades={"1990": 1}, languages={"en": 1},
        explicit="clean", mode="prefer_types", preferred_types=["live"], sound={"energy": 0.71234, "bpm": 121.4},
        dislikes=[h.make_artist(db, "Never")],
    ))  # fmt: skip
    return person


def test_it_holds_names_and_weights_and_nothing_else(db: Session, ana: User) -> None:
    document = exchange.export(db, ana, ALL, days=30)
    assert set(document) == set(exchange.Document.model_fields)
    assert document["artists"] == [{"name": "Ada", "mbid": str(uuid.UUID(int=7)), "weight": 1.0},
                                   {"name": "Bo", "mbid": None, "weight": 0.25}]  # fmt: skip
    assert document["recordings"] == [
        {"title": "One", "artist": "Ada", "mbid": None, "isrc": "USABC1234567", "weight": 1.0},
        {"title": "Outside", "artist": "Zed", "mbid": document["recordings"][1]["mbid"], "isrc": None, "weight": 0.56},
    ]  # fmt: skip
    assert {g["name"] for g in document["genres"]} == {"Rock", "Grunge thing"}
    assert document["versions"] == {
        "mode": "prefer_types",
        "preferred": ["live"],
        "excluded": [],
        "explicit": "clean",
    }
    assert document["features"] == {"bpm": 121.0, "energy": 0.71, "danceability": None, "loudness": None}
    text = json.dumps(document)
    for private in ("plays", "likes", "dislikes", "Never", str(ana.id), "first_on", "last_on", "Weak"):
        assert private not in text
    assert exchange.parse(text) == document


def test_only_what_they_chose_is_in_it(db: Session, ana: User) -> None:
    only = Sharing(**{**dict.fromkeys(registry.SWITCHES, False), "genres": True, "history": True})
    document = exchange.export(db, ana, only, days=1)
    assert document["artists"] == document["recordings"] == [] and document["genres"]
    assert document["versions"]["explicit"] is None and "clean" not in json.dumps(document)
    assert document["consent"]["artists"] is False and document["consent"]["genres"] is True
    said = Sharing(**{**dict.fromkeys(registry.SWITCHES, False), "genres": True})
    assert exchange.export(db, ana, said, days=1)["features"] is None  # nothing from plays


def test_restrictions_and_missing_profiles(db: Session, ana: User) -> None:
    ana.restrictions = {"hide_explicit": True}
    db.commit()
    titles = [r["title"] for r in exchange.export(db, ana, ALL, days=1)["recordings"]]
    assert titles == ["Outside"]  # the explicit one may not be seen by them anymore
    with pytest.raises(Conflict):
        exchange.export(db, h.make_user(db, "ben"), ALL, days=1)
    with pytest.raises(ValidationFailed):
        exchange.export(db, ana, Sharing(**dict.fromkeys(registry.SWITCHES, False)), days=1)
    with pytest.raises(ValidationFailed):
        exchange.export(db, ana, ALL, days=0)


# --- guests ---------------------------------------------------------------------------------------------------------


def test_what_a_guest_enters_becomes_a_taste(db: Session) -> None:
    ada, rock = h.make_artist(db, "Ada"), h.genre(db, "Rock")
    sub = h.genre(db, "Grunge thing", rock)
    one, two, three = (h.song(db, t, artist=ada, genres=[sub], year=1994) for t in ("One", "Two", "Three"))
    found = _profile(
        db,
        artists=[{"name": "ADA"}, {"name": "Somebody else"}, {"name": "x", "id": str(uuid.uuid4())}],
        genres=[str(sub.id), str(uuid.uuid4())],
        ratings=[{"key": key(one), "rating": 5}, {"key": key(two), "rating": 1}, {"key": f"t:{uuid.uuid4()}", "rating": 5}],
        tracks=[{"title": "three", "artist": "ada"}, {"title": "Unknown song", "artist": "Nobody"}],
        answers={"discovery": "new", "energy": "calm", "versions": "original", "explicit": "clean", "decades": [1994],
                 "languages": ["english"]},
    )  # fmt: skip
    assert found.basis.source == "chosen" and found.basis.plays == 0
    assert all(w.empty for w in found.windows.values())
    assert {a.key for a in found.affinities} == {key(one), key(three)}
    assert found.dislikes.tracks == [key(two)] and set(found.likes.tracks) == {key(one), key(three)}
    assert found.chosen.of("artists") == {str(ada.id): 1.0} and str(ada.id) in found.likes.artists
    assert set(found.chosen.of("genres")) == {str(rock.id)} and set(found.chosen.of("subgenres")) == {
        str(sub.id)
    }
    assert found.chosen.of("decades") == {"1990": 1.0} and found.chosen.of("languages") == {"en": 1.0}
    assert found.habits.discovery == 0.6 and found.chosen.sound["energy"] == 0.3
    assert (found.versions.mode, found.versions.explicit) == ("prefer_original", "clean")
    assert TasteProfile.from_json(found.to_json()).affinities == found.affinities


def test_nothing_entered_is_nothing_known(db: Session) -> None:
    found = _profile(db)
    assert found.empty and found.confidence == 0
    assert guest.profile(db, {"artists": "everything"}).empty  # a damaged row


def test_a_document_is_matched_with_this_library(db: Session, ana: User) -> None:
    document = exchange.export(db, ana, ALL, days=30)
    found = _profile(db, document=document)
    one = next(a for a in found.affinities if a.key.startswith("t:"))
    assert one.liked and one.rating is None
    assert len(found.chosen.of("artists")) == 2 and found.versions.preferred_types == ["live"]
    assert found.chosen.of("decades") == {"1990": 1.0} and found.chosen.sound["bpm"] == 121.0
    late = {**document, "issued_at": (utcnow() - timedelta(days=9)).isoformat(),
            "expires_at": (utcnow() - timedelta(days=1)).isoformat()}  # fmt: skip
    assert _profile(
        db, document=late
    ).empty  # past its end nothing of it counts, also where it was uploaded before


def test_tracks_are_found_by_isrc_before_names(db: Session) -> None:
    right = h.song(db, "Song", artist="Ada")
    right.isrc = "USABC1234567"
    h.song(db, "Same title", artist="One")
    h.song(db, "Same title", artist="Two")
    db.commit()
    wanted = [("Other title", "Someone", "USABC1234567", None), ("song", "ADA", None, None), ("Same title", None, None, None),
              ("Song", None, None, None), ("Song", "Somebody else", None, None)]  # fmt: skip
    assert guest.match_tracks(db, wanted) == [right.id, right.id, None, right.id, None]


def test_the_gate_reads_guests_the_same_for_every_viewer(db: Session) -> None:
    host = h.make_user(db, "host")
    blend = h.make_blend(db, host)
    track = h.song(db, "One", artist="Ada", explicit=True)
    row = h.guest(
        db, blend, "Gil", taste=GuestInput.model_validate({"ratings": [{"key": key(track), "rating": 5}]})
    )
    host.restrictions = {"hide_explicit": True}
    db.commit()
    with restrictions.scoped(db, host):
        seen = taste.for_blend(db, blend, purpose="generation")[row.id]
    assert [a.key for a in seen.profile.affinities] == [key(track)] and not seen.missing
    assert seen.user_id is None and seen.kind == "guest" and seen.profile.basis.source == "chosen"
    card = db.get(BlendGuest, row.id)
    assert card is not None
    card.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert row.id not in taste.for_blend(db, blend, purpose="generation")
