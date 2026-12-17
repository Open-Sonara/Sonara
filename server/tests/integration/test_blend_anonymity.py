"""Sonara Blend (Phase 42): anonymous votes stay anonymous (decisions §9.2, audit-people BP8).

Two ways to give somebody away are tested on everything the server has: **what** is written or sent, and **when**.

* *When:* after the request and before the next tick, nothing anybody else can look at is any different: every answer of
  every ``/blends`` route is the same to the letter, no event, hook, signal or log line came, and only the tables that
  hold the vote itself changed.
* *What:* the same votes are cast by different people in otherwise equal Blends. Everything the others get to see, and
  every row written anywhere else in the database, has to be equal whoever it was.

The same two are tested for guests, who rate and vote on a page of their own, through the routes it uses.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.db.base import Base
from sonara.models import Blend, BlendExclusion, BlendFeedback, BlendJob, BlendMember, Track, User
from sonara.services.blend import guests, naming, tick, voting
from tests import blend_helpers as h
from tests import blend_voting_helpers as v
from tests.blend_guests_helpers import Visitor, link, ok
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

API = "/api/v1"
NAMES = ("ana", "ben", "cleo", "dan", "eve")
UUID = re.compile(r"[0-9a-f]{8}-?(?:[0-9a-f]{4}-?){3}[0-9a-f]{12}")
REQUEST = re.compile(r'"request_id":"[^"]*"')
TIME = re.compile(
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?|datetime\.datetime\([^)]*\)\)?"
)
# Where a vote is kept, with its author. Nothing but ``feedback`` and ``exclusions`` reads them.
HOME = {"blend_feedback", "blend_exclusions", "blend_guests"}
# The author's own session, which says when they were last here, whatever they did.
PRESENCE = {"sessions", "users"}


@dataclass
class World:
    """A Blend of ``NAMES[:size]``; Ana owns it and looks at everything."""

    db: Session
    app: Any
    people: dict[str, User]
    apis: dict[str, ApiClient]
    blend: Blend
    songs: dict[str, Track]
    logs: list[str] = field(default_factory=list)
    guests: dict[str, Visitor] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return f"{API}/blends/{self.blend.id}"

    def answers(self, who: str) -> dict[str, str]:
        """Every GET under ``/blends`` this person can ask for this Blend."""
        out = {}
        for path, methods in self.app.openapi()["paths"].items():
            if "get" not in methods or not path.startswith(f"{API}/blends"):
                continue
            filled = path.replace("{blend_id}", str(self.blend.id))
            if "{" in filled:
                continue
            for query in ("", "?status=all") if path.endswith("/suggestions") else ("",):
                response = self.apis[who].get(filled + query)
                assert response.status_code in (200, 403, 404, 409, 422), f"{path}: {response.status_code}"
                out[path + query] = REQUEST.sub("", response.text)  # an error's own id
        return out

    def rows(self) -> dict[str, set[str]]:
        """The whole database."""
        self.db.rollback()
        out = {}
        for table in Base.metadata.sorted_tables:
            out[table.name] = {str(dict(row._mapping)) for row in self.db.execute(select(table))}
        self.db.rollback()
        return out

    def plain(self, text: str) -> str:
        """``text`` without what differs between two equal worlds: ids of the Blend's things become names, times go."""
        known = {str(self.blend.id): "<blend>"}
        for member in self.db.scalars(select(BlendMember).where(BlendMember.blend_id == self.blend.id)):
            who = next((n for n, u in self.people.items() if u.id == member.user_id), None)
            known[str(member.id)] = f"<member {who}>" if who else "<guest>"
        known |= {str(song.id): f"<song {title}>" for title, song in self.songs.items()}
        known |= {str(user.id): f"<user {name}>" for name, user in self.people.items()}
        text = UUID.sub(lambda m: known.get(m[0], "<id>"), text)
        return TIME.sub("<time>", text)


@contextmanager
def _logged(caplog: pytest.LogCaptureFixture) -> Iterator[list[str]]:
    """Everything Sonara logs inside the block, with the fields beside the message."""
    standard = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {"message", "asctime"}
    caplog.clear()
    lines: list[str] = []
    with caplog.at_level(logging.DEBUG, logger="sonara"):
        yield lines
        for record in caplog.records:
            if record.name.startswith("sonara"):
                more = {k: str(val) for k, val in record.__dict__.items() if k not in standard}
                lines.append(f"{record.name} {record.getMessage()} {json.dumps(more, sort_keys=True)}")


@pytest.fixture
def apis(client: TestClient, app: Any, db: Session, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from sonara.services.blend.taste import profile

    monkeypatch.setattr(profile, "own", lambda db, user: None)  # nobody has a taste profile yet (builder BT)
    complete_setup(client)
    people = {name: h.make_user(db, name) for name in NAMES}
    return {"app": app, "people": people,
            "apis": {name: login(TestClient(app), name, h.PASSWORD) for name in NAMES}}  # fmt: skip


def _world(db: Session, apis: dict[str, Any], size: int, rule: str = "any") -> World:
    names = NAMES[:size]
    people = {name: apis["people"][name] for name in names}
    songs = {t: h.song(db, t, artist=f"{t} band") for t in ("One", "Two", "Three", "Four")}
    blend = h.make_blend(db, *people.values(), settings=v.rules(rule))
    ana = h.member(db, blend, people["ana"])
    h.snapshot(db, blend, [h.entry(songs[t], members=[ana]) for t in ("One", "Two", "Three")])
    v.suggest(db, blend, people["ana"], songs["Four"], note="For the drive")
    get_redis().delete(f"blend:feedback:{blend.id}")  # "votes changed" comes once every few seconds at most
    return World(db, apis["app"], people, {n: apis["apis"][n] for n in names}, blend, songs)


def _cast(world: World, who: str, rule: str = "any") -> None:
    """Every kind of thing one can say without a name, through the API."""
    api, votes = (
        world.apis[who],
        [("One", "reaction", "dislike"), ("Two", "reaction", "love"), ("Three", "steer", "less")],
    )
    votes += (
        [("One", "veto", "veto"), ("Four", "veto", "veto")]
        if rule == "any"
        else [("Four", "approval", "reject")]
    )
    for title, aspect, value in votes:
        response = api.post(f"{world.url}/feedback", json={"recording_key": v.key(world.songs[title]), "aspect": aspect,
                                                           "value": value, "anonymous": True})  # fmt: skip
        assert response.status_code == 200, response.text
        assert response.json()["you"]["pending"] and response.json()["you"][aspect] == value
    response = api.post(
        f"{world.url}/exclusions",
        json={"kind": "artist", "ref": str(world.songs["Three"].display_artists[0].id)},
    )
    assert response.status_code == 201 and response.json()["pending"], response.text


@pytest.mark.parametrize("rule", ["any", "majority"])
@pytest.mark.parametrize("size", [2, 3, 5])
def test_nothing_shows_when_it_is_cast(
    db: Session, apis: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, size: int, rule: str
) -> None:  # fmt: skip
    world = _world(db, apis, size, rule)
    caster = NAMES[size - 1]
    others = [n for n in world.people if n != caster]
    seen_before, rows_before = {n: world.answers(n) for n in others}, world.rows()
    with h.recorded_signals() as told, h.recorded_events(monkeypatch) as events, _logged(caplog) as logs:
        _cast(world, caster, rule)
    rows = world.rows()
    changed = {name for name in rows if rows[name] != rows_before[name]}
    assert changed <= HOME | PRESENCE | {"blend_ledger"}
    note = "".join(rows["blend_ledger"] - rows_before["blend_ledger"])
    member = h.member(db, world.blend, world.people[caster])
    assert "votes_held" in note and str(member.id) not in note and str(member.user_id) not in note
    assert told.sent == [] and events.realtime == [] and events.hooks == []
    assert not [line for line in logs if "votes" in line or "feedback" in line or str(member.id) in line]
    for name in others:
        assert world.answers(name) == seen_before[name], name


@pytest.mark.parametrize("rule", ["any", "majority"])
@pytest.mark.parametrize("size", [3, 5])
def test_nobody_can_tell_who_it_was(
    db: Session, apis: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, size: int, rule: str
) -> None:  # fmt: skip
    found: dict[str, dict[str, Any]] = {}
    for caster in NAMES[1:size]:
        db.execute(delete(Blend))  # the world before: it would be in the list of Blends
        db.commit()
        world = _world(db, apis, size, rule)
        before = world.rows()
        with h.recorded_signals() as told, h.recorded_events(monkeypatch) as events, _logged(caplog) as logs:
            _cast(world, caster, rule)
            v.run_tick(db)
        rows = world.rows()
        new = {n: sorted(map(world.plain, rows[n] - before[n])) for n in rows if n not in HOME | PRESENCE}
        for data in (data for _, data in told.sent):
            assert data.actor_id is None
        found[caster] = {
            "answers": {path: world.plain(text) for path, text in world.answers("ana").items()},
            "rows": {name: values for name, values in new.items() if values},
            "signals": [world.plain(f"{name} {data}") for name, data in told.sent],
            "realtime": sorted(world.plain(str((sorted(map(str, to)), kind, data))) for to, kind, data in events.realtime),
            "hooks": sorted(world.plain(str(sent)) for sent in events.hooks),
            "logs": sorted(map(world.plain, logs)),
        }  # fmt: skip
        assert v.playing(db, world.blend) == (["Two", "Three"] if rule == "any" else ["One", "Two", "Three"])
        totals = json.loads(world.answers("ana")[f"{API}/blends/{{blend_id}}/votes"])["items"]
        assert [t["named"] for t in totals] == [[]] * len(totals)
        assert "feedback_changed" in told.names and events.of("blend.feedback.updated")
    first = found[NAMES[1]]
    for caster, what in found.items():
        for kind, value in what.items():
            assert value == first[kind], f"{kind} tells {caster} from {NAMES[1]}"


def test_taking_it_back_and_changing_it_wait_too(db: Session, apis: dict[str, Any]) -> None:
    world = _world(db, apis, 3)
    blend, cleo, (one, two) = world.blend, world.people["cleo"], (world.songs["One"], world.songs["Two"])
    v.say(db, blend, cleo, one, "veto", anonymous=True)
    v.say(db, blend, cleo, two, "like", anonymous=True)
    v.run_tick(db)
    assert v.playing(db, blend) == ["Two", "Three"]
    seen = world.answers("ana")
    with h.recorded_signals() as told:
        v.unsay(db, blend, cleo, one, "veto")
        v.say(db, blend, cleo, two, "dislike", anonymous=True)
    assert told.sent == [] and world.answers("ana") == seen
    mine = json.loads(world.answers("cleo")[f"{API}/blends/{{blend_id}}/votes"])
    (about_two,) = [i["you"] for i in mine["items"] if i["key"] == v.key(two)]
    assert about_two["reaction"] == "dislike" and about_two["pending"]  # they see what they did
    v.run_tick(db)
    assert v.playing(db, blend) == ["One", "Two", "Three"]
    assert (v.standing(db, blend, two).likes, v.standing(db, blend, two).dislikes) == (0, 1)
    assert not db.scalars(select(BlendFeedback).where(BlendFeedback.aspect == "veto")).all()
    assert v.run_tick(db)["votes.publish"] == 0


def test_a_vote_with_a_name_changed_to_one_without(db: Session, apis: dict[str, Any]) -> None:
    """What they said with their name stays until the change counts: a name that goes at once would tell the moment."""
    world = _world(db, apis, 5)
    blend, cleo, two = world.blend, world.people["cleo"], world.songs["Two"]
    v.say(db, blend, cleo, two, "like")
    seen = world.answers("ana")
    assert [p["name"] for p in _about(world, "ana", "Two")["named"]] == ["Cleo"]
    v.say(db, blend, cleo, two, "dislike", anonymous=True)
    assert world.answers("ana") == seen
    mine = _about(world, "cleo", "Two")["you"]
    assert mine["reaction"] == "dislike" and mine["anonymous"] and mine["pending"]
    v.run_tick(db)
    about = _about(world, "ana", "Two")
    assert about["named"] == [] and (about["totals"]["likes"], about["totals"]["dislikes"]) == (0, 1)
    v.say(db, blend, cleo, two, "dislike")  # with their name after all
    assert [p["reaction"] for p in _about(world, "ana", "Two")["named"]] == ["dislike"]
    v.say(db, blend, cleo, two, "dislike", anonymous=True)  # the same without it: the name goes now
    assert _about(world, "ana", "Two")["named"] == [] and not _about(world, "cleo", "Two")["you"]["pending"]


def test_a_vote_taken_back_before_anyone_saw_it_never_was(db: Session, apis: dict[str, Any]) -> None:
    world = _world(db, apis, 3)
    v.say(db, world.blend, world.people["cleo"], world.songs["One"], "veto", anonymous=True)
    v.unsay(db, world.blend, world.people["cleo"], world.songs["One"], "veto")
    with h.recorded_signals() as told:
        v.run_tick(db)
    assert told.sent == [] and v.playing(db, world.blend) == ["One", "Two", "Three"]


def test_a_playlist_made_in_between_doesnt_know_yet(db: Session, apis: dict[str, Any]) -> None:
    """Otherwise pressing "refresh" right after somebody was online would show what they had against."""
    world = _world(db, apis, 3)
    v.say(db, world.blend, world.people["cleo"], world.songs["One"], "veto", anonymous=True)
    world.apis["cleo"].post(
        f"{world.url}/exclusions", json={"kind": "recording", "ref": v.key(world.songs["Two"])}
    )
    assert voting.blocked(db, world.blend) == voting.Blocked()
    v.run_tick(db)
    assert voting.blocked(db, world.blend).recordings == {
        v.key(world.songs["One"]),
        v.key(world.songs["Two"]),
    }


@pytest.mark.parametrize("how", ["anonymous", "attribution"])
def test_people_without_a_name_always_vote_without_it(db: Session, apis: dict[str, Any], how: str) -> None:
    world = _world(db, apis, 3)
    cleo = world.people["cleo"]
    h.share(db, world.blend, cleo, **({"anonymous": True} if how == "anonymous" else {"attribution": False}))
    with h.recorded_signals() as told:
        assert not v.say(db, world.blend, cleo, world.songs["One"], "dislike")
    assert told.sent == [] and v.standing(db, world.blend, world.songs["One"]).dislikes == 0
    v.run_tick(db)
    assert v.standing(db, world.blend, world.songs["One"]).dislikes == 1
    h.share(
        db, world.blend, cleo, anonymous=False, attribution=True
    )  # showing their name later doesn't name old votes
    assert _about(world, "ana", "One")["named"] == []
    rule = json.loads(world.answers("cleo")[f"{API}/blends/{{blend_id}}/votes"])["rule"]
    assert rule["anonymous"]["allowed"] and not rule["anonymous"]["always"]


def _about(world: World, who: str, title: str) -> dict[str, Any]:
    body = world.apis[who].get(f"{world.url}/votes", params={"keys": [v.key(world.songs[title])]}).json()
    return next(i for i in body["items"] if i["key"] == v.key(world.songs[title]))


def test_names_beside_votes(db: Session, apis: dict[str, Any]) -> None:
    world = _world(db, apis, 5)
    blend, two = world.blend, world.songs["Two"]
    v.say(db, blend, world.people["ben"], two, "love")
    v.say(db, blend, world.people["ben"], two, "more")
    v.say(db, blend, world.people["dan"], two, "dislike")
    ben = h.member(db, blend, world.people["ben"])
    assert _about(world, "ana", "Two")["named"] == [
        {"member_id": str(ben.id), "name": "Ben", "color": ben.color, "reaction": "love", "steer": "more", "veto": None,
         "approval": None},
        {"member_id": str(h.member(db, blend, world.people["dan"]).id), "name": "Dan", "color": 3, "reaction": "dislike",
         "steer": None, "veto": None, "approval": None},
    ]  # fmt: skip
    mine = _about(world, "ben", "Two")
    assert mine["you"] == {"reaction": "love", "steer": "more", "veto": None, "approval": None, "anonymous": False,
                           "pending": False}  # fmt: skip
    assert [p["name"] for p in mine["named"]] == ["Dan"]
    h.share(db, blend, world.people["dan"], attribution=False)  # turned off after the fact: gone at once
    assert [p["name"] for p in _about(world, "ana", "Two")["named"]] == ["Ben"]
    h.leave(db, blend, world.people["ben"])
    assert _about(world, "ana", "Two")["named"] == []


def test_names_go_when_they_would_tell_the_rest(db: Session, apis: dict[str, Any]) -> None:
    """Of five people, Ben, Dan and Eve said something with their names. The one vote without a name would be Cleo's."""
    world = _world(db, apis, 5)
    blend, two = world.blend, world.songs["Two"]
    v.say(db, blend, world.people["cleo"], two, "dislike", anonymous=True)
    v.run_tick(db)
    v.say(db, blend, world.people["ben"], two, "like")
    v.say(db, blend, world.people["dan"], two, "like")
    assert [p["name"] for p in _about(world, "ana", "Two")["named"]] == ["Ben", "Dan"]  # Cleo or Eve
    v.say(db, blend, world.people["eve"], two, "like")
    about = _about(world, "ana", "Two")
    assert about["named"] == [] and about["totals"]["likes"] == 3 and about["totals"]["dislikes"] == 1
    assert [p["name"] for p in _about(world, "cleo", "Two")["named"]] == [
        "Ben",
        "Dan",
        "Eve",
    ]  # it's their own


def test_in_a_blend_of_two_it_is_offered_with_a_warning(db: Session, apis: dict[str, Any]) -> None:
    world = _world(db, apis, 2)
    rule = world.apis["ben"].get(f"{world.url}/votes").json()["rule"]
    assert rule["anonymous"] == {"allowed": True, "always": False,
                                 "note": "With only two people voting, the other one will know it was you."}  # fmt: skip
    _cast(world, "ben")
    v.run_tick(db)
    about = _about(world, "ana", "One")
    assert about["totals"]["vetoes"] == 1 and about["named"] == []
    for size, note in ((3, True), (5, False)):
        other = _world(db, apis, size)
        assert bool(other.apis["ben"].get(f"{other.url}/votes").json()["rule"]["anonymous"]["note"]) == note


def test_a_blend_that_takes_no_anonymous_votes(db: Session, apis: dict[str, Any]) -> None:
    world = _world(db, apis, 3)
    world.blend.voting = {**world.blend.voting, "anonymous_vetoes": False}
    db.commit()
    body = {"recording_key": v.key(world.songs["One"]), "aspect": "veto", "value": "veto", "anonymous": True}
    assert world.apis["cleo"].post(f"{world.url}/feedback", json=body).status_code == 422
    # a person's own switch is stronger than the Blend's rule
    h.share(db, world.blend, world.people["cleo"], attribution=False)
    assert (
        world.apis["cleo"].post(f"{world.url}/feedback", json={**body, "anonymous": False}).status_code == 200
    )
    assert v.playing(db, world.blend) == ["One", "Two", "Three"]
    v.run_tick(db)
    assert v.playing(db, world.blend) == ["Two", "Three"] and _about(world, "ana", "One")["named"] == []


def test_what_follows_from_it_waits_as_well(db: Session, apis: dict[str, Any]) -> None:
    """An approval and a shared favorite come from the tick when the vote that decided had no name."""
    world = _world(db, apis, 3, "majority")
    blend, people, four, two = world.blend, world.people, world.songs["Four"], world.songs["Two"]
    v.say(db, blend, people["ana"], two, "like")
    v.say(db, blend, people["ben"], two, "like")
    row = v.discovery(db, blend, h.make_external(db, "New", ["Someone"]))
    with h.recorded_signals() as told:
        v.say(db, blend, people["cleo"], four, "approve", anonymous=True)
        v.say(db, blend, people["cleo"], two, "love", anonymous=True)
        v.say(db, blend, people["cleo"], row.recording_key, "like", anonymous=True)
    assert told.sent == [] and v.suggestions_of(db, blend)[0].status == "pending"
    with h.recorded_signals() as told:
        v.run_tick(db)
    assert {"approved", "shared_favorite", "discovery_liked"} <= set(told.names)
    assert told.of("approved")[0].by_vote and told.of("approved")[0].actor_id is None
    assert v.suggestions_of(db, blend)[0].status == "approved"


def test_a_suggestion_without_a_name_doesnt_come_with_one(db: Session, apis: dict[str, Any]) -> None:
    """Suggesting is voting for it. That vote must not name who suggested it, whatever the Blend says about votes."""
    world = _world(db, apis, 5, "majority")
    world.blend.voting = {**world.blend.voting, "anonymous_vetoes": False}
    db.commit()
    track = h.song(db, "Five")
    body = {"recording_key": v.key(track), "hide_name": True}
    made = world.apis["cleo"].post(f"{world.url}/suggestions", json=body)
    assert made.status_code == 201, made.text
    assert made.json()["by"]["name"] == "You" and made.json()["votes"]["you"]["approval"] == "approve"
    v.run_tick(db)
    shown = world.apis["ana"].get(f"{world.url}/suggestions").json()["items"][0]
    assert shown["by"] == {"member_id": None, "name": "A participant", "color": None, "you": False}
    assert shown["votes"]["totals"]["approvals"] == 1 and shown["votes"]["named"] == []


def test_exclusions_of_others_dont_exist(db: Session, apis: dict[str, Any]) -> None:
    world = _world(db, apis, 3)
    url, cleo, ana = f"{world.url}/exclusions", world.apis["cleo"], world.apis["ana"]
    made = cleo.post(url, json={"kind": "recording", "ref": v.key(world.songs["One"])}).json()
    v.run_tick(db)
    assert [i["id"] for i in cleo.get(url).json()["items"]] == [made["id"]]
    assert ana.get(url).json() == {"items": [], "hidden": 0, "can_configure": True}
    assert ana.delete(f"{url}/{made['id']}").status_code == 404
    refused = ana.post(f"{world.url}/curated", json={"recording_keys": [v.key(world.songs["One"])]}).json()
    assert refused["skipped"][0]["reason"] == "This track is left out of this Blend at the moment."
    assert cleo.delete(f"{url}/{made['id']}").status_code == 204
    assert cleo.get(url).json()["items"] == []
    assert voting.blocked(db, world.blend).recordings  # until the tick
    v.run_tick(db)
    assert not voting.blocked(db, world.blend).recordings and db.scalar(select(BlendExclusion)) is None


# --- guests ---------------------------------------------------------------------------------------------------------------

PAGES = ("/me", "/me/tracks", "/me/votes", "/me/options")


def _party(
    db: Session, apis: dict[str, Any], size: int, rule: str, *names: str, vote: bool = True, **choice: bool
) -> World:
    """A Blend of ``size`` people and these guests, who came in through a link. ``vote``: whether guests may."""
    world = _world(db, apis, size, rule)
    h.set_settings(db, guests_enabled=True)
    blend = world.blend
    blend.allow_guests = True
    blend.permissions = {**blend.permissions, "guest": {"vote": vote}}
    db.commit()
    for name in names:
        world.guests[name] = Visitor(world.app)
        ok(world.guests[name].join(link(db, blend), name, **choice), 201)
    blend.dirty_since, blend.dirty_reasons = None, []
    db.commit()
    get_redis().flushdb()  # limits of visitors
    return world


def _rates(world: World, who: str, *, votes: bool = False, **ratings: int | None) -> None:
    """A guest rates these songs, and is for what is voted on (``votes``)."""
    visitor = world.guests[who]
    refs = {t["title"]: t["ref"] for t in ok(visitor.get("/me/tracks"))["items"]}
    for title, rating in ratings.items():
        ok(visitor.put("/me/ratings", json={"ref": refs[title], "rating": rating}), 204)
        assert {t["title"]: t["rating"] for t in ok(visitor.get("/me/tracks"))["items"]}[title] == rating
    if votes:
        (open_,) = [i for i in ok(visitor.get("/me/votes"))["items"] if i["title"] == "Four"]
        ok(visitor.put("/me/votes", json={"ref": open_["ref"], "vote": "approve"}), 204)
        assert [i["vote"] for i in ok(visitor.get("/me/votes"))["items"]] == ["approve"]


def _pages(visitor: Visitor) -> list[Any]:
    return [ok(visitor.get(path)) for path in PAGES]


@pytest.mark.parametrize("choice", [{"anonymous": True}, {"attribution": False}])
@pytest.mark.parametrize("rule", ["threshold", "majority", "none"])
def test_nothing_shows_when_a_guest_rates_and_votes(
    db: Session, apis: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    rule: str, choice: dict[str, bool],
) -> None:  # fmt: skip
    """The first rating, one of 3, a vote, then a change of what counts already and everything taken back. ``none``:
    where guests can't vote, their ratings count as their taste only."""
    applies_to = "suggestions" if rule == "majority" else "everything"
    world = _party(db, apis, 3, rule, "Gil", "Gus", vote=rule != "none", **choice)
    world.blend.voting = {**world.blend.voting, "applies_to": applies_to}
    db.commit()
    gil = world.guests["Gil"]
    steps: list[Any] = [
        lambda: _rates(world, "Gil", votes=rule == "majority", One=3, Two=5, Three=1),
        lambda: _rates(world, "Gil", One=1, Two=3, Three=None),
        lambda: ok(gil.patch("/me/music", json={"clear": ["ratings"]})),
    ]
    for step in steps:
        seen, rows_before = {n: world.answers(n) for n in world.people}, world.rows()
        also = _pages(world.guests["Gus"])
        with h.recorded_signals() as told, h.recorded_events(monkeypatch) as events, _logged(caplog) as logs:
            step()
        rows = world.rows()
        assert {n for n in rows if rows[n] != rows_before[n]} <= {
            "blend_feedback",
            "blend_guests",
            "blend_ledger",
        }
        note = "".join(rows["blend_ledger"] - rows_before["blend_ledger"])
        member = str(gil.member_id(db))
        assert "votes_held" in note and member not in note
        assert told.sent == [] and events.realtime == [] and events.hooks == []
        assert not [line for line in logs if "votes" in line or "feedback" in line or member in line]
        for name in world.people:
            assert world.answers(name) == seen[name], name
        assert _pages(world.guests["Gus"]) == also
        row = gil.row(db)
        assert row.next_ratings is not None
        waiting, before = guests.rated(row), guests.stored(row).ratings
        assert waiting != before  # a playlist made now doesn't know them
        with h.recorded_signals() as told:
            v.run_tick(db)
        row = gil.row(db)
        assert guests.stored(row).ratings == waiting and row.next_ratings is None
        assert all(data.actor_id is None for _, data in told.sent)
        db.refresh(world.blend)
        assert world.blend.dirty_reasons == ["feedback"]  # the same for votes and ratings
        world.blend.dirty_since, world.blend.dirty_reasons = None, []
        db.commit()


@pytest.mark.parametrize("rule", ["threshold", "majority"])
def test_nobody_can_tell_which_guest_it_was(
    db: Session, apis: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, rule: str
) -> None:  # fmt: skip
    """Nor that it was a guest: Cleo, who takes part without a name, says the same on the website."""
    found: dict[str, dict[str, Any]] = {}
    for caster in ("Gil", "Gus", "cleo"):
        db.execute(delete(Blend))
        db.commit()
        world = _party(db, apis, 3, rule, "Gil", "Gus", anonymous=True)
        h.share(db, world.blend, world.people["cleo"], anonymous=True)
        if rule == "majority":
            world.blend.voting = {**world.blend.voting, "applies_to": "suggestions"}
        db.commit()
        before = world.rows()
        with h.recorded_signals() as told, h.recorded_events(monkeypatch) as events, _logged(caplog) as logs:
            if caster == "cleo":
                said = [("One", "reaction", "dislike"), ("Two", "reaction", "love")]
                for title, aspect, value in [
                    *said,
                    *([("Four", "approval", "approve")] if rule == "majority" else []),
                ]:
                    what = {"recording_key": v.key(world.songs[title]), "aspect": aspect, "value": value}
                    ok(world.apis["cleo"].post(f"{world.url}/feedback", json=what))
            else:
                _rates(world, caster, votes=rule == "majority", One=1, Two=5)
            v.run_tick(db)
        rows = world.rows()
        new = {n: sorted(map(world.plain, rows[n] - before[n])) for n in rows if n not in HOME | PRESENCE}
        found[caster] = {
            "answers": {path: world.plain(text) for path, text in world.answers("ana").items()},
            "guest": [world.plain(re.sub(r"sig=[^\"']+|'ref': '[^']+'", "", str(page))) for page in
                      _pages(world.guests["Gus" if caster == "Gil" else "Gil"])] if caster != "cleo" else None,
            "rows": {name: values for name, values in new.items() if values},
            "signals": [world.plain(f"{name} {data}") for name, data in told.sent],
            "realtime": sorted(world.plain(str((sorted(map(str, to)), kind, data))) for to, kind, data in events.realtime),
            "hooks": sorted(world.plain(str(sent)) for sent in events.hooks),
            "logs": sorted(map(world.plain, logs)),
        }  # fmt: skip
        assert "feedback_changed" in told.names and events.of("blend.feedback.updated")
    for caster, what in found.items():
        for kind, value in what.items():
            if value is not None and kind != "guest":
                assert value == found["Gil"][kind], f"{kind} tells {caster} from Gil"
    assert found["Gil"]["guest"] == [text.replace("Gil", "Gus") for text in found["Gus"]["guest"]]


@pytest.mark.parametrize("way", ["leaves", "is removed", "runs out"])
def test_a_guest_without_a_name_who_goes(db: Session, apis: dict[str, Any], way: str) -> None:
    """Their votes go with them, like everybody's. Nothing tells whether there were any that nobody had seen yet."""
    found = []
    for rated in (False, True):
        db.execute(delete(Blend))
        db.commit()
        world = _party(db, apis, 3, "threshold", "Gil", anonymous=True)
        gil = world.guests["Gil"]
        member_id = gil.member_id(db)
        if rated:
            _rates(world, "Gil", One=1, Two=5)
        with h.recorded_signals() as told:
            if way == "leaves":
                ok(gil.delete("/me"), 204)
            elif way == "is removed":
                ok(world.apis["ana"].delete(f"{world.url}/guests/{member_id}"), 204)
            else:
                gil.row(db).expires_at = world.blend.created_at
                db.commit()
                tick.run(only="guests.expire")
        db.refresh(world.blend)
        assert world.blend.dirty_reasons == ["leave"]
        assert db.scalar(select(BlendFeedback)) is None
        (job,) = db.scalars(select(BlendJob).where(BlendJob.blend_id == world.blend.id)).all()
        assert job.kind == "member_cleanup"  # what a job that was running writes about them goes too
        with h.recorded_signals() as later:
            v.run_tick(db)
        assert later.sent == []
        found.append((
            {path: world.plain(text) for path, text in world.answers("ana").items()},
            [world.plain(f"{name} {data}") for name, data in told.sent],
        ))  # fmt: skip
    assert found[0] == found[1]


def test_leaving_takes_everything_along(db: Session, apis: dict[str, Any]) -> None:
    world = _world(db, apis, 3)
    _cast(world, "cleo")
    member = h.leave(db, world.blend, world.people["cleo"])
    with h.recorded_signals() as told:
        v.run_tick(db)  # the note that something waits is still there, and finds nothing
    assert "feedback_changed" not in told.names
    assert db.scalar(select(BlendFeedback)) is None and db.scalar(select(BlendExclusion)) is None
    people = naming.people(db, world.blend, world.people["ana"])
    assert member.id not in people.present
