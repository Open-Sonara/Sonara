"""Sonara Blend (Phase 42): artists like others, asked for many artists at once and kept for a while (spec 57.38,
recommendation result caching): the same answers as one by one, dropped when the library changes, and only facts of
the library in them."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Artist, Track
from sonara.services import restrictions
from sonara.services.blend import generate_pools
from sonara.services.blend.taste import bridging
from sonara.services.metadata import editor, genres
from tests import blend_helpers as h
from tests.blend_generation_helpers import plan, scene

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def nothing_kept() -> Iterator[None]:
    bridging._KEPT.clear()
    yield
    bridging._KEPT.clear()


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many artists the library was asked about, each time it was."""
    out: list[int] = []
    real = bridging._Alike.answers

    def answers(self: Any, groups: Any, limit: int) -> Any:
        out.append(len(groups))
        return real(self, groups, limit)

    monkeypatch.setattr(bridging._Alike, "answers", answers)
    return out


def _library(db: Session) -> dict[str, Any]:
    metal = h.genre(db, "Metal")
    doom, sludge = h.genre(db, "Doom thing", parent=metal), h.genre(db, "Sludge thing", parent=metal)
    names = ("Seed", "Near", "Other", "Far", "Friend")
    seed, near, other, far, friend = (h.make_artist(db, n) for n in names)
    for i in range(3):
        h.song(db, f"S{i}", artist=seed, genres=[doom], moods=["dark"])
        h.song(db, f"N{i}", artist=near, genres=[doom], moods=["dark"])
        h.song(db, f"F{i}", artist=far, genres=[sludge])
    h.song(db, "Friends", artist=seed, featured=[friend], genres=[doom])
    db.commit()
    return {"doom": doom, "sludge": sludge, **{a.name.lower(): a for a in (seed, near, other, far, friend)}}


def test_each_artist_gets_the_answer_it_gets_alone(db: Session) -> None:
    lib = _library(db)
    asked_about = [lib["seed"].id, lib["near"].id, lib["far"].id, lib["friend"].id, uuid.uuid4()]
    together = bridging.similar_to_each(db, asked_about, limit=12)
    assert list(together) == asked_about
    for artist_id in asked_about:
        alone = bridging.similar_artists(db, [artist_id], limit=12)
        assert together[artist_id] == alone and list(together[artist_id]) == list(alone)
    assert set(together[lib["seed"].id]) == {lib["near"].id, lib["friend"].id}
    assert together[asked_about[-1]] == {}
    # several artists asked about together are one group, as before
    group = bridging.similar_artists(db, [lib["seed"].id, lib["near"].id])
    assert lib["seed"].id not in group and lib["near"].id not in group and lib["friend"].id in group


def test_kept_until_the_library_changes(db: Session, asked: list[int], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    lib = _library(db)
    seed, near, other, far = lib["seed"], lib["near"], lib["other"], lib["far"]
    admin = h.make_user(db, "admin", role="admin")

    def like() -> dict[uuid.UUID, float]:
        return bridging.similar_to_each(db, [seed.id], limit=12)[seed.id]

    first = like()
    assert near.id in first and like() == first and asked == [1]  # kept: the library wasn't asked again
    found = like()
    found.clear()  # (what the caller does with its answer doesn't change what is kept)
    assert like() == first and asked == [1]

    def changed() -> dict[uuid.UUID, float]:
        """The library is asked again (once), and the answer is what it says now."""
        before = len(asked)
        found = like()
        assert len(asked) == before + 1 and like() == found and len(asked) == before + 1
        assert found == bridging.similar_artists(db, [seed.id], limit=12)
        return found

    # a track added
    added = h.song(db, "O1", artist=other, genres=[lib["doom"]])
    db.commit()
    assert other.id in changed()
    # a track removed
    added.deleted_at = utcnow()
    db.commit()
    assert other.id not in changed()
    # artists merged
    editor.merge_artists(db, admin, other, [near.id])
    db.commit()
    merged = changed()
    assert near.id not in merged and other.id in merged and far.id not in merged
    # genres merged: Far's sludge is doom now
    genres.merge_genres(db, lib["doom"], [lib["sludge"].id])
    db.commit()
    assert far.id in changed()
    # and after a while, whatever happened
    monkeypatch.setattr(bridging, "KEPT_S", 0)
    before = len(asked)
    like()
    assert len(asked) == before + 1


def test_kept_answers_hold_facts_of_the_library_only(db: Session, asked: list[int]) -> None:
    lib = _library(db)
    listener = h.make_user(db, "listener")
    stamp = bridging.library_stamp(db)
    near_track = db.scalar(select(Track).where(Track.title == "N0"))
    assert near_track is not None
    h.plays(db, listener, near_track, 30)
    h.like(db, listener, near_track, lib["far"])
    db.commit()
    assert bridging.library_stamp(db) == stamp  # what people play or like isn't what it's kept by

    # a playlist of two people who like what Seed and Far make
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    rock, jazz = scene(db, "rock", artists=4, each=4), scene(db, "jazz", artists=4, each=4)
    h.store_profile(db, ana, h.make_profile(artists={lib["seed"]: 1.0, **dict.fromkeys(rock.artists, 0.8)},
                                            genres={rock.genre: 1.0}))  # fmt: skip
    h.store_profile(db, ben, h.make_profile(artists={lib["far"]: 1.0, **dict.fromkeys(jazz.artists, 0.8)},
                                            genres={jazz.genre: 1.0}))  # fmt: skip
    blend = h.make_blend(db, ana, ben)
    made = plan(db, blend)
    assert made.rows and asked
    kept = dict(bridging._KEPT._answers)
    assert kept
    artists = set(db.scalars(select(Artist.id)))
    for (artist_id, limit), (_, answer) in kept.items():
        assert artist_id in artists and limit == generate_pools.SIMILAR_EACH
        assert all(a in artists and isinstance(v, float) for a, v in answer.items())
        assert answer == bridging.similar_artists(db, [artist_id], limit=limit)  # the same for whoever asks
    members = [h.member(db, blend, person).id for person in (ana, ben)]
    people = {str(i) for i in (ana.id, ben.id, listener.id, blend.id, *members)}
    assert not any(p in repr(kept) for p in people)

    # someone's restricted session neither takes from it nor adds to it
    bridging._KEPT.clear()
    restricted = h.make_user(db, "kid", hide_explicit=True)
    before = len(asked)
    with restrictions.scoped(db, restricted):
        for _ in range(2):
            bridging.similar_to_each(db, [lib["seed"].id], limit=12)
    assert len(asked) == before + 2 and len(bridging._KEPT) == 0
