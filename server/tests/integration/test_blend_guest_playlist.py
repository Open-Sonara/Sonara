"""What a guest enters shapes a real playlist (Phase 42, decisions §6.2): artists, genres, a list, a taste document and
ratings go through the guest page and ``taste.from_guest`` into the generation job, and are gone from the next playlist
when the guest leaves or their time is over. Only real code."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import BlendDiscovery, BlendGuest
from sonara.services.blend import generate, registry, tick
from sonara.services.blend.config import Sharing
from sonara.services.blend.taste import exchange
from tests import blend_helpers as h
from tests.blend_generation_helpers import Scene, fan, scene
from tests.blend_generation_helpers import generate as run
from tests.blend_guests_helpers import Visitor, link, ok, party

pytestmark = pytest.mark.integration

Dispatched = list[tuple[str, dict[str, Any]]]
ALL = Sharing(**dict.fromkeys(registry.SWITCHES, True))


@pytest.fixture
def garden(app: Any, db: Session, dispatched: Dispatched) -> dict[str, Any]:
    """Ana likes rock and Ben folk; soul, jazz, pop and disco are nobody's here. Dana (no member) likes disco and took
    her taste along as a document. The Blend has its first playlist."""
    ana, ben, dana = (h.make_user(db, n) for n in ("ana", "ben", "dana"))
    scenes = {n: scene(db, n, genre=g) for n, g in (("rock", None), ("folk", None), ("soul", "Soul"),
                                                    ("jazz", "Jazz"), ("pop", "Pop"), ("disco", None))}  # fmt: skip
    h.store_profile(db, ana, fan(scenes["rock"]))
    h.store_profile(db, ben, fan(scenes["folk"]))
    h.store_profile(db, dana, fan(scenes["disco"]))
    document = exchange.export(db, dana, ALL, days=30)
    blend = party(
        db, ana, ben, settings={"rules": {"length": {"unit": "tracks", "value": 30}, "artist_max": 6}}
    )
    assert run(db, blend, dispatched).status == "completed"
    return {"ana": ana, "ben": ben, "blend": blend, "document": document, "app": app, **scenes}


def theirs(scenes: dict[str, Any], *names: str) -> set[str]:
    return {f"t:{t.id}" for n in names for t in scenes[n].all}


def playing(db: Session, blend: Any) -> list[Any]:
    db.expire_all()
    return generate.current(db, db.get_one(type(blend), blend.id))


def enter(db: Session, garden: dict[str, Any], visitor: Visitor, *kinds: str) -> str | None:
    """Join and enter these kinds of things (``artists``, ``genres``, ``list``, ``document``, ``ratings``) through the
    guest page; returns the key of the track they rated 5, if they did."""
    assert visitor.join(link(db, garden["blend"]), "Gwen").status_code == 201
    if "artists" in kinds:
        ok(visitor.patch("/me/music", json={"artists": [{"name": garden["soul"].artists[0].name}]}))
    if "genres" in kinds:
        ok(visitor.patch("/me/music", json={"genres": ["jazz"]}))
    if "list" in kinds:
        pop: Scene = garden["pop"]
        rows = "\n".join(f"{a.name} - {t.title}" for a in pop.artists[:2] for t in pop.tracks[a.id][:3])
        assert ok(visitor.post("/me/music/import", json={"text": rows}))["tracks"] == 6
    if "document" in kinds:
        text = json.dumps(garden["document"])
        assert ok(visitor.post("/me/music/import", json={"text": text}))["kind"] == "profile"
    rated = None
    if "ratings" in kinds:
        tracks = ok(visitor.get("/me/tracks"))["items"]
        ok(visitor.put("/me/ratings", json={"ref": tracks[-1]["ref"], "rating": 5}), 204)
        (rating,) = visitor.row(db).taste["ratings"]
        assert rating["rating"] == 5
        rated = str(rating["key"])
    db.expire_all()
    assert db.get_one(type(garden["blend"]), garden["blend"].id).dirty_reasons  # (a new playlist is due)
    return rated


def found(db: Session, blend: Any) -> list[BlendDiscovery]:
    """The Blend's discoveries."""
    db.expire_all()
    return list(db.scalars(select(BlendDiscovery).where(BlendDiscovery.blend_id == blend.id)))


def named(rows: list[Any], member_id: str) -> list[Any]:
    return [r for r in rows if member_id in (r.sources or {}).get("members", [])]


SHOWS = {"artists": "soul", "genres": "jazz", "list": "pop", "document": "disco"}


@pytest.mark.parametrize("kind", [*SHOWS, "ratings"])
def test_each_thing_a_guest_enters_counts(
    garden: dict[str, Any], db: Session, dispatched: Dispatched, kind: str
) -> None:
    blend, visitor = garden["blend"], Visitor(garden["app"])
    rated = enter(db, garden, visitor, kind)
    member_id = str(visitor.member_id(db))
    assert run(db, blend, dispatched).status == "completed"
    rows = playing(db, blend)
    keys = {r.recording_key for r in rows}
    if kind in SHOWS:
        assert keys & theirs(garden, SHOWS[kind]), [r.title for r in rows]
    else:
        assert rated in {r.recording_key for r in named(rows, member_id)}  # it stays, also for their sake
    if kind != "genres":  # (what a genre brings in is discoveries, which name nobody)
        assert named(rows, member_id)


@pytest.mark.parametrize("ending", ["leaves", "time is over"])
def test_what_a_guest_enters_is_gone_when_they_go(
    garden: dict[str, Any], db: Session, dispatched: Dispatched, ending: str
) -> None:
    blend, visitor = garden["blend"], Visitor(garden["app"])
    before = {row.recording_key for row in found(db, blend)}
    enter(db, garden, visitor, "artists", "genres", "list", "document", "ratings")
    member_id = str(visitor.member_id(db))
    assert run(db, blend, dispatched).status == "completed"
    rows = playing(db, blend)
    # how many tracks name the guest depends on the seed (the Blend's random id); what matters is that some do
    assert named(rows, member_id)
    assert len({r.recording_key for r in rows} & theirs(garden, "soul", "jazz", "pop", "disco")) >= 5

    if ending == "leaves":
        ok(visitor.delete("/me"), 204)
    else:
        db.execute(update(BlendGuest).where(BlendGuest.member_id == visitor.member_id(db))
                   .values(expires_at=utcnow() - timedelta(minutes=1)))  # fmt: skip
        db.commit()
        tick.run(only="guests.expire")
    db.expire_all()
    assert run(db, blend, dispatched).status == "completed"
    after = playing(db, blend)
    assert not named(after, member_id)
    # what was found for them alone went with them; "something different" names nobody and is the Blend's
    assert all(not row.sources.get("members") for row in found(db, blend) if row.recording_key not in before)
    nobodys = {row.recording_key for row in found(db, blend) if row.reason == "exploration"}
    assert {r.recording_key for r in after} <= theirs(garden, "rock", "folk") | before | nobodys
