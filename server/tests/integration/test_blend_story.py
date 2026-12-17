"""A Group Blend from start to end as one story (Phase 42, integration part 2). Only real code: people use the routes,
jobs run the way the worker runs them (``jobs.run``), and what waits is woken as the scheduler does (``jobs.reconcile``,
``tick.run``). After every step: what each person, someone who isn't in it and an administrator of the server may see,
and that nothing names Cleo, who takes part without her name."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, Blend, BlendDiscovery, BlendJob, BlendMember, Notification
from sonara.services.blend import jobs, registry, tick
from sonara.services.blend.taste import profile
from tests import blend_helpers as h
from tests.blend_generation_helpers import Scene
from tests.blend_guests_helpers import Visitor
from tests.blend_people_helpers import choices
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

Dispatched = list[tuple[str, dict[str, Any]]]
BLENDS = "/api/v1/blends"
PEOPLE = ("ana", "ben", "cleo", "dan", "kid", "eve")  # Eve never joins


def library(db: Session, name: str, genre: str, *, artists: int = 4, each: int = 5) -> Scene:
    """Tracks with a file in a genre of Sonara's own."""
    row = h.genre(db, genre)
    people = [h.make_artist(db, f"{name} {n}") for n in range(artists)]
    tracks = {a.id: [h.song(db, f"{a.name} song {i}", artist=a, genres=[row], file=True) for i in range(each)]
              for a in people}  # fmt: skip
    return Scene(row, people, tracks)


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if status != 204 else None


class Story:
    def __init__(self, db: Session, app: Any, admin: ApiClient, dispatched: Dispatched) -> None:
        self.db, self.app, self.admin, self.dispatched = db, app, admin, dispatched
        self.users = {n: h.make_user(db, n, role="restricted" if n == "kid" else "user") for n in PEOPLE}
        self.api = {n: login(TestClient(app), n, h.PASSWORD) for n in PEOPLE}
        self.inside: set[str] = set()  # who is in it now
        self.guest: Visitor | None = None
        self.ended = False  # archived: the guest's page says so
        self.blend_id: uuid.UUID | None = None
        self.seen: list[str] = []

    @property
    def url(self) -> str:
        return f"{BLENDS}/{self.blend_id}"

    @property
    def blend(self) -> Blend:
        self.db.expire_all()
        return self.db.get_one(Blend, self.blend_id)

    def member(self, name: str) -> BlendMember:
        return h.member(self.db, self.blend, self.users[name])

    # --- time passes ---------------------------------------------------------------------------------------------------

    def work(self) -> None:
        """Run every job as the worker would, wake what waits as the scheduler does, until nothing is left to do."""
        for _ in range(40):
            h.run_jobs_inline(self.dispatched)
            self.db.execute(
                update(BlendJob)
                .where(BlendJob.status == "waiting", BlendJob.next_attempt_at.is_not(None))
                .values(next_attempt_at=utcnow() - timedelta(seconds=1))
            )
            jobs.reconcile(self.db)
            self.db.commit()
            if not any(name == jobs.TASK for name, _ in self.dispatched):
                break
        self.db.expire_all()
        active = self.db.scalars(
            select(BlendJob.kind).where(BlendJob.status.in_(registry.ACTIVE_JOB_STATUSES))
        ).all()
        assert not active, active

    def tick(self, only: str | None = None) -> None:
        tick.run(only=only) if only else tick.run()
        self.db.commit()
        self.work()

    # --- what people see ---------------------------------------------------------------------------------------------

    def look(self, step: str) -> dict[str, Any]:
        """What everyone sees now; checks who may see it and that nothing names Cleo. Returns Ana's views."""
        self.seen.append(step)
        views: dict[str, Any] = {}
        routes = (
            "",
            "/tracks",
            "/members",
            "/votes",
            "/suggestions",
            "/statistics",
            "/discoveries",
            "/exclusions",
            "/artwork",
        )
        for name in PEOPLE:
            api = self.api[name]
            for route in routes:
                response = api.get(f"{self.url}{route}")
                if name in self.inside:
                    assert response.status_code == 200, (step, name, route, response.text)
                    views[f"{name}{route}"] = response.json()
                else:
                    assert response.status_code == 404, (step, name, route, response.text)
            if name != "cleo":
                views[f"{name}:notifications"] = ok(api.get("/api/v1/notifications"))
        for route in ("", "/tracks", "/members", "/statistics"):
            assert self.admin.get(f"{self.url}{route}").status_code == 404, (step, route)  # not his
        if self.guest is not None and self.ended:
            for route in ("/me", "/me/tracks"):
                response = self.guest.get(route)
                assert response.status_code == 409, (step, route, response.text)
                assert response.json()["error"]["code"] == "blend_archived"
        elif self.guest is not None:
            views["guest"] = ok(self.guest.get("/me"))
            views["guest:tracks"] = ok(self.guest.get("/me/tracks"))
        self.nobody_names_cleo(step, views)
        return views

    def nobody_names_cleo(self, step: str, views: dict[str, Any]) -> None:
        cleo = self.users["cleo"]
        secret = (cleo.display_name or "", cleo.username, str(cleo.id))
        for where, body in views.items():
            if where.startswith("cleo"):
                continue
            text = json.dumps(body)
            for word in secret:
                assert word not in text, (step, where, word)
        self.db.expire_all()
        audit = self.db.scalars(
            select(AuditLog).where(AuditLog.target_id == str(self.blend_id), AuditLog.actor_id == cleo.id)
        ).all()
        assert [a.action for a in audit] == [], step
        for row in self.db.scalars(select(Notification).where(Notification.user_id != cleo.id)):
            text = json.dumps({"title": row.title, "body": row.body, "data": row.data}, default=str)
            for word in secret:
                assert word not in text, (step, "notification", word)


@pytest.fixture
def story(client: TestClient, app: Any, db: Session, dispatched: Dispatched) -> Story:
    admin = complete_setup(client)
    h.set_settings(db, guests_enabled=True, manual_cooldown_minutes=0)
    out = Story(db, app, admin, dispatched)
    db.expire_all()
    return out


def test_a_group_blend_from_start_to_end(story: Story, db: Session) -> None:
    rock = library(db, "rock", "Rock")
    folk = library(db, "folk", "Folk")
    jazz = library(db, "jazz", "Jazz")
    pop = library(db, "pop", "Pop")
    loud = rock.tracks[rock.artists[3].id]
    for track in loud:
        track.explicit = True
    story.users["kid"].restrictions = {"hide_explicit": True}
    db.commit()
    listened = {"ana": rock, "ben": folk, "cleo": jazz, "kid": rock, "dan": pop, "eve": pop}
    for name, where in listened.items():
        for n, track in enumerate(where.all):
            h.plays(db, story.users[name], track, 6 - n % 5, days_ago=2 + n % 7)

    # --- Ana makes a Group Blend and invites people by name and by link --------------------------------------------
    body = {"name": "Road trip", "type": "group", "choices": choices(), "allow_guests": True,
            "settings": {"voting": {"rule": "any", "applies_to": "everything"},
                         "rules": {"length": {"unit": "tracks", "value": 24}}}}  # fmt: skip
    created = ok(story.api["ana"].post(BLENDS, json=body), 201)
    story.blend_id = uuid.UUID(created["id"])
    story.inside = {"ana"}
    story.look("created")
    for name, role in (("ben", "participant"), ("kid", "participant"), ("dan", "viewer")):
        sent = {"user_id": str(story.users[name].id), "role": role}
        ok(story.api["ana"].post(f"{story.url}/invitations", json=sent), 201)
    link = ok(story.api["ana"].post(f"{story.url}/invitations", json={}), 201)["token"]
    story.look("invited")

    # --- they join, each their own way -----------------------------------------------------------------------------
    version = 1  # (what the Blend asks for hasn't changed)
    join = {"consent_version": version}
    ok(story.api["ben"].post(f"{story.url}/join", json={**join, "choices": choices()}))
    ok(story.api["kid"].post(f"{story.url}/join", json={**join, "choices": choices(compatibility=False)}))
    ok(story.api["dan"].post(f"{story.url}/join", json={**join, "choices": choices(), "viewer": True}))
    ok(
        story.api["cleo"].post(
            f"{story.url}/join", json={**join, "token": link, "choices": choices(anonymous=True)}
        )
    )
    story.inside = {"ana", "ben", "kid", "dan", "cleo"}
    guest_link = ok(story.api["ana"].post(f"{story.url}/guests", json={}), 201)["path"].split("#", 1)[1]
    story.guest = Visitor(story.app)
    assert story.guest.join(guest_link, "Gwen").status_code == 201
    ok(story.guest.patch("/me/music", json={"artists": [{"name": pop.artists[0].name}], "genres": ["pop"]}))
    seen = story.look("joined")
    names = {m["name"] for m in seen["ben/members"]["items"]}
    assert {"You", "Ana", "Kid", "Gwen (guest)", "Participant"} <= names and "Cleo" not in names
    assert seen["ana"]["me"]["role"] == "owner"

    # --- profiles and the first playlist ------------------------------------------------------------------------------
    ok(story.api["ana"].post(f"{story.url}/refresh"), 202)
    story.work()
    seen = story.look("first playlist")
    items = seen["ana/tracks"]["items"]
    assert len(items) == 24, len(items)
    shares = {p["name"] for p in seen["ana/tracks"]["shares"]["people"]}
    assert "Cleo" not in shares
    kid = story.api["kid"].get(f"{story.url}/tracks").json()
    assert {i["track"]["id"] for i in kid["items"] if i.get("track")}.isdisjoint({str(t.id) for t in loud})
    db.expire_all()
    marks = {
        m.user_id: m.taste_mark
        for m in db.scalars(select(BlendMember).where(BlendMember.blend_id == story.blend_id))
    }
    assert marks[story.users["ben"].id] and not marks[story.users["dan"].id]  # (a viewer gives nothing)
    for name in ("ana", "ben", "cleo", "kid"):
        assert profile.own(db, story.users[name]) is not None, name  # (the generation asked for them)
    assert seen["ana/artwork"]["state"] == "ready", seen["ana/artwork"]  # the cover, from the playlist
    titles = {i["track"]["title"] for i in items if i.get("track")}
    assert any(t.startswith("jazz") for t in titles)  # Cleo's taste is in it, without her name

    # --- votes, a veto, an exclusion ------------------------------------------------------------------------------------
    keys = [i["key"] for i in items]
    ok(
        story.api["ben"].post(
            f"{story.url}/feedback", json={"recording_key": keys[0], "aspect": "reaction", "value": "love"}
        )
    )
    ok(
        story.api["cleo"].post(
            f"{story.url}/feedback", json={"recording_key": keys[1], "aspect": "reaction", "value": "like"}
        )
    )
    ok(story.api["kid"].post(f"{story.url}/feedback", json={"recording_key": keys[2], "aspect": "reaction", "value": "dislike", "anonymous": True}))  # fmt: skip
    vetoed = keys[3]
    ok(
        story.api["ben"].post(
            f"{story.url}/feedback", json={"recording_key": vetoed, "aspect": "veto", "value": "veto"}
        )
    )
    seen = story.look("votes")
    assert vetoed not in [i["key"] for i in seen["ana/tracks"]["items"]]  # a veto acts at once
    ok(story.api["ana"].post(f"{story.url}/exclusions", json={"kind": "artist", "ref": str(folk.artists[0].id), "for": "blend"}), 201)  # fmt: skip
    seen = story.look("exclusion")
    gone = {str(t.id) for t in folk.tracks[folk.artists[0].id]}
    assert not {i["track"]["id"] for i in seen["ben/tracks"]["items"] if i.get("track")} & gone
    story.tick("votes.publish")  # (the vote without a name counts from the next tick on)
    story.look("held votes published")

    # --- a suggestion and its approval -------------------------------------------------------------------------------
    wish = pop.tracks[pop.artists[2].id][4]
    suggested = ok(story.api["ben"].post(f"{story.url}/suggestions", json={"recording_key": f"t:{wish.id}", "note": "For the drive"}), 201)  # fmt: skip
    ok(story.api["ana"].post(f"{story.url}/suggestions/{suggested['id']}/approve", json={}))
    seen = story.look("suggestion approved")
    assert f"t:{wish.id}" in [i["key"] for i in seen["ana/tracks"]["items"]]

    # --- a discovery everyone likes ------------------------------------------------------------------------------------
    story.work()
    found = ok(story.api["ana"].get(f"{story.url}/discoveries"))["items"]
    fresh = [
        d for d in found if d["in_playlist"] and d.get("track") and d["key"] not in keys[:4]
    ]  # not voted on yet
    assert fresh, "the first playlist brought discoveries"
    liked, title = fresh[0]["key"], fresh[0]["track"]["title"]
    for name in ("ana", "ben", "kid", "cleo"):
        ok(story.api[name].post(f"{story.url}/feedback", json={"recording_key": liked, "aspect": "reaction", "value": "like"}))  # fmt: skip
    assert story.guest is not None
    ref = next(t["ref"] for t in ok(story.guest.get("/me/tracks"))["items"] if t["title"] == title)
    ok(story.guest.put("/me/ratings", json={"ref": ref, "rating": 4}), 204)  # (4: a like)
    story.work()
    ballot = ok(story.api["ana"].get(f"{story.url}/votes", params={"keys": liked}))["items"][0]
    assert ballot["totals"]["likes"] == 4  # Cleo's vote without a name waits for the next tick
    story.tick("votes.publish")
    ballot = ok(story.api["ana"].get(f"{story.url}/votes", params={"keys": liked}))["items"][0]
    assert ballot["totals"]["likes"] == ballot["totals"]["eligible"] == 5
    assert ballot["named"] == []  # naming the four others would say what Cleo did
    db.expire_all()
    row = db.scalar(select(BlendDiscovery).where(BlendDiscovery.blend_id == story.blend_id, BlendDiscovery.recording_key == liked))  # fmt: skip
    assert row is not None and row.everyone_liked_at is not None, row
    story.look("discovery liked")

    # --- refresh, plays from the Blend, statistics, a recap ---------------------------------------------------------------
    ok(story.api["ana"].post(f"{story.url}/refresh"), 202)  # (participants may not by default)
    story.work()
    seen = story.look("refreshed")
    now_playing = [i for i in seen["ana/tracks"]["items"] if i.get("track")]
    assert vetoed not in [i["key"] for i in now_playing]
    for name in ("ana", "ben", "cleo"):
        for item in now_playing[:3]:
            track = db.get_one(type(rock.all[0]), uuid.UUID(item["track"]["id"]))
            h.plays(
                db, story.users[name], track, 2, days_ago=0, every=1e-6, blend=story.blend
            )  # (after joining)
    seen = story.look("played")
    counted = seen["ana/statistics"]["totals"]["plays"]
    assert counted >= 12, counted  # (Ana's and Ben's at least)
    for name in (
        "ana",
        "ben",
    ):  # Cleo takes part without her name, so nobody else is named either: it'd give her away
        assert [p["person"]["name"] for p in seen[f"{name}/statistics"]["people"]] == ["You"]
    recap = story.api["ana"].get(f"{story.url}/recaps/lifetime/all")
    assert recap.status_code in (200, 202), recap.text
    story.work()
    recap = ok(story.api["ben"].get(f"{story.url}/recaps/lifetime/all"))
    assert recap["recap"] is not None
    assert "Cleo" not in json.dumps(recap) and story.users["cleo"].username not in json.dumps(recap)
    story.look("recap")

    # --- Ben shares less, Kid leaves ----------------------------------------------------------------------------------------
    less = choices(statistics=False, attribution=False)
    ok(story.api["ben"].put(f"{story.url}/privacy", json={**less, "consent_version": version}))
    seen = story.look("ben shares less")
    assert seen["ana/statistics"]["totals"]["plays"] == counted - 6  # Ben's plays are out at once
    kid_member = story.member("kid").id
    ok(story.api["kid"].post(f"{story.url}/leave", json={"keep_playlist": False}), 204)
    story.inside.discard("kid")
    story.work()
    ok(story.api["ana"].post(f"{story.url}/refresh"), 202)
    story.work()
    seen = story.look("kid left")
    assert str(kid_member) not in json.dumps(seen["ana/tracks"])
    assert "Kid" not in {m.get("name") for m in seen["ana/members"]["items"]}

    # --- archive and delete ---------------------------------------------------------------------------------------------
    ok(story.api["ana"].post(f"{story.url}/archive"))
    story.ended = True
    seen = story.look("archived")
    assert story.api["ana"].post(f"{story.url}/refresh").json()["error"]["code"] == "blend_archived"
    ok(story.api["ana"].delete(story.url), 204)
    story.inside = set()
    assert story.guest is not None
    assert story.guest.get("/me").status_code == 401  # the guest went with the Blend
    story.guest = None
    story.look("deleted")
    db.expire_all()
    assert db.get(Blend, story.blend_id) is None or db.get_one(Blend, story.blend_id).status != "active"
