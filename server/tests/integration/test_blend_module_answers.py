"""Sonara Blend (Phase 42): what modules say about a Blend and is kept. Their statistics, asked for once a day and read with
everyone's choices as they are then, and their questions in challenges, asked for by a job (decisions §12.3, §57.27)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import BlendChallenge, BlendJob, BlendLedgerEntry, Module, User
from sonara.services.blend import (
    challenge_questions,
    challenges,
    extensions,
    influence,
    module_cards,
    period,
    registry,
    statistics,
    withdrawn,
)
from sonara.services.blend.challenges import Wanted
from tests import blend_experience_helpers as x
from tests import blend_helpers as h
from tests.blend_automation_helpers import MODULE_ID, FakeBlendModule, blender, choose, extension, install
from tests.helpers import complete_setup, login

__all__ = ["blender"]

pytestmark = pytest.mark.integration

DECADES = {"ana": "1990", "ben": "1980", "cleo": "1970"}  # how the module's answers tell people apart


@pytest.fixture
def four(db: Session) -> SimpleNamespace:
    """Ana (owner), Ben and Cleo allow extensions, Dora doesn't; everyone shows their name. Six tracks are in the playlist."""
    users: dict[str, User] = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "dora")}
    blend = x.make_blend(db, *users.values(), age=100)
    tracks = [h.song(db, f"Track {n}", artist=f"Artist {n}", genres=["Rock"]) for n in range(6)]
    ids = {n: h.member(db, blend, u).id for n, u in users.items()}
    h.snapshot(
        db,
        blend,
        [h.entry(t, members=[h.member(db, blend, users["ana"])]) for t in tracks],
        at=x.days_ago(90),
    )
    for name, decade in DECADES.items():
        h.share(db, blend, users[name], modules=True)
        h.store_profile(db, users[name], h.make_profile(tracks={tracks[0]: 0.9}, decades={decade: 1}))
    return SimpleNamespace(db=db, blend=blend, tracks=tracks, ids=ids, **users)


def _refs(body: dict[str, Any]) -> dict[str, str]:
    """Who the participants of a request are, by name."""
    names = {decade: name for name, decade in DECADES.items()}
    return {names[next(iter(p["decades"]))]: p["ref"] for p in body["participants"]}


# --- statistics -------------------------------------------------------------------------------------------------------


def _facts(body: dict[str, Any]) -> dict[str, Any]:
    """A card about each person, and one about all of them."""
    cards = [{"label": "Decade", "value": f"of {name}", "detail": "More than any other", "member": ref}
             for name, ref in _refs(body).items()]  # fmt: skip
    return {"cards": [*cards, {"label": "Together", "value": 3}]}


def _use(t: SimpleNamespace, blender: FakeBlendModule, answer: Any = None) -> None:
    install(t.db, extension("statistics", "facts", label="Fun facts"))
    blender.answers["facts"] = answer if answer is not None else _facts
    choose(t.db, t.blend, "facts")


def _daily(t: SimpleNamespace) -> BlendJob:
    job, _ = influence.start(t.db, t.blend)
    done = x.finish(t.db, job)
    assert done.status == "completed", done.error
    return done


def _modules(t: SimpleNamespace, viewer: User) -> list[dict[str, Any]]:
    t.db.expire_all()
    found: list[dict[str, Any]] = statistics.of_blend(t.db, t.blend, viewer, period.parse(t.blend, "all"))[
        "modules"
    ]
    return found


def _seen(t: SimpleNamespace, viewer: User) -> dict[str | None, str]:
    """``{who: value}`` of the cards somebody sees (None: about nobody in particular)."""
    return {
        c["person"]["name"] if c["person"] else None: c["value"]
        for m in _modules(t, viewer)
        for c in m["cards"]
    }


def _kept(t: SimpleNamespace) -> str:
    """Everything that is stored of it."""
    t.db.expire_all()
    rows = t.db.scalars(select(BlendLedgerEntry).where(BlendLedgerEntry.kind == module_cards.KIND)).all()
    assert len(rows) <= 1
    return json.dumps([r.data for r in rows])


def test_cards_from_the_daily_job(four: SimpleNamespace, blender: FakeBlendModule) -> None:
    t = four
    assert _modules(t, t.ana) == []
    _use(t, blender)
    assert _modules(t, t.ana) == [] and blender.calls == []  # reading asks nobody
    _daily(t)
    assert len(blender.calls) == 1 and len(_refs(blender.calls[0]["body"])) == 3  # not about Dora
    (shown,) = _modules(t, t.ana)
    assert (shown["module_id"], shown["module_name"], shown["key"]) == (MODULE_ID, "Blender", "facts")
    assert shown["label"] == "Fun facts" and shown["warning"] is None and shown["as_of"]
    mine = next(c for c in shown["cards"] if c["person"] and c["person"]["you"])
    assert mine == {"label": "Decade", "value": "of ana", "detail": "More than any other",
                    "person": {"member_id": str(t.ids["ana"]), "name": "You", "color": mine["person"]["color"], "you": True}}  # fmt: skip
    assert _seen(t, t.ana) == {"You": "of ana", "Ben": "of ben", "Cleo": "of cleo", None: "3"}
    assert _seen(t, t.dora) == {"Ana": "of ana", "Ben": "of ben", "Cleo": "of cleo", None: "3"}
    assert "Ben" not in _kept(t)  # ids only
    # the next answer replaces it
    blender.answers["facts"] = {"cards": [{"label": "New", "value": "fact"}]}
    _daily(t)
    assert _seen(t, t.ana) == {None: "fact"}
    # an extension the Blend doesn't use anymore isn't shown, and the job clears it away
    choose(t.db, t.blend)
    assert _modules(t, t.ana) == [] and _kept(t) != "[]"
    _daily(t)
    assert _kept(t) == "[]"


WITHDRAWN: dict[str, Callable[[SimpleNamespace], Any]] = {
    "statistics": lambda t: x.change(t.db, t.blend, t.ben, statistics=False),
    "modules": lambda t: x.change(t.db, t.blend, t.ben, modules=False),
    "artists": lambda t: x.change(t.db, t.blend, t.ben, artists=False),
    "history": lambda t: x.change(t.db, t.blend, t.ben, history_from=date(2026, 1, 1)),
    "left": lambda t: x.gone(t.db, t.blend, t.ben),
    "removed": lambda t: x.gone(t.db, t.blend, t.ben, removed=True),
}


@pytest.mark.parametrize("how", WITHDRAWN)
def test_whoever_takes_something_back_isnt_in_the_cards(
    four: SimpleNamespace, blender: FakeBlendModule, how: str
) -> None:
    """Neither in those about them nor in those about everyone, which may rest on them; the others' stay."""
    t = four
    _use(t, blender)
    _daily(t)
    assert str(t.ids["ben"]) in _kept(t)
    WITHDRAWN[how](t)
    assert _seen(t, t.ana) == {"You": "of ana", "Cleo": "of cleo"}
    assert str(t.ids["ben"]) not in _kept(t) and "of ben" not in _kept(t) and "Together" not in _kept(t)
    if how in ("statistics", "modules", "artists"):
        x.change(t.db, t.blend, t.ben, **{how: True})
        assert _seen(t, t.ana) == {
            "You": "of ana",
            "Cleo": "of cleo",
        }  # it's not back before the module is asked again
        _daily(t)
        assert _seen(t, t.ana) == {"You": "of ana", "Ben": "of ben", "Cleo": "of cleo", None: "3"}


def test_choices_are_looked_at_when_the_cards_are_read(
    four: SimpleNamespace, blender: FakeBlendModule
) -> None:
    """Also when nothing was deleted (no signal), and for as long as an account is turned off."""
    t = four
    _use(t, blender)
    _daily(t)
    everything = {"You": "of ana", "Ben": "of ben", "Cleo": "of cleo", None: "3"}
    h.share(t.db, t.blend, t.ben, statistics=False)
    assert _seen(t, t.ana) == {"You": "of ana", "Cleo": "of cleo"}
    h.share(t.db, t.blend, t.ben, statistics=True)
    assert _seen(t, t.ana) == everything
    h.share(t.db, t.blend, t.ben, attribution=False)  # one person without a name: nobody else is mentioned
    assert _seen(t, t.ana) == {"You": "of ana", None: "3"}
    assert _seen(t, t.ben) == {
        "Ana": "of ana",
        "You": "of ben",
        "Cleo": "of cleo",
        None: "3",
    }  # Ben knows who it is
    h.share(t.db, t.blend, t.ben, attribution=True)
    h.deactivate(t.db, t.ben)
    assert _seen(t, t.ana) == {"You": "of ana", "Cleo": "of cleo"}
    x.change(t.db, t.blend, t.cleo, tracks=False)  # what Cleo takes back doesn't delete Ben's
    assert _seen(t, t.ana) == {"You": "of ana"} and "of ben" in _kept(t)
    t.ben.is_active = True
    t.db.commit()
    assert _seen(t, t.ana) == {"You": "of ana", "Ben": "of ben"}


def test_deleted_history_takes_the_cards_with_it(four: SimpleNamespace, blender: FakeBlendModule) -> None:
    t = four
    _use(t, blender)
    _daily(t)
    withdrawn.history_deleted(t.db, t.ben.id)
    t.db.commit()
    assert _seen(t, t.ana) == {"You": "of ana", "Cleo": "of cleo"} and "of ben" not in _kept(t)


@pytest.mark.parametrize("how", WITHDRAWN)
def test_somebody_takes_something_back_while_the_module_answers(
    four: SimpleNamespace, blender: FakeBlendModule, how: str
) -> None:
    t = four

    def answer(body: dict[str, Any]) -> dict[str, Any]:
        WITHDRAWN[how](t)
        return _facts(body)

    _use(t, blender, answer)
    _daily(t)
    assert len(_refs(blender.calls[0]["body"])) == 3
    assert "of ben" not in _kept(t) and "Together" not in _kept(t) and "of cleo" in _kept(t)


def test_a_module_that_doesnt_answer(four: SimpleNamespace, blender: FakeBlendModule) -> None:
    t = four
    _use(t, blender)
    _daily(t)
    blender.answers["facts"] = 500
    _daily(t)  # the job goes on
    (shown,) = _modules(t, t.ben)
    assert (
        shown["cards"] == [] and shown["warning"]["code"] == "module_failed:facts"
    )  # nothing old as if it were new
    assert extensions.used(t.db, t.blend, configure=False)["items"][0]["failed"] is True
    module = t.db.get(Module, MODULE_ID)
    assert module is not None
    module.status = "disabled"
    t.db.commit()
    assert _modules(t, t.ben) == []


# --- questions --------------------------------------------------------------------------------------------------------


def _quiz(body: dict[str, Any]) -> dict[str, Any]:
    """Who likes the oldest music, which of two tracks, and one with words only."""
    who, music = _refs(body), [r["ref"] for r in body["recordings"]]
    return {"questions": [
        {"prompt": "Whose music is the oldest?", "options": [{"member": who[n]} for n in ("ana", "cleo")], "correct": 1,
         "explanation": "It's from the seventies."},
        {"prompt": "Which of these is livelier?", "options": [{"recording": music[0]}, {"recording": music[1]}], "correct": 0},
        {"prompt": "How many of you like the eighties?", "options": [{"text": "One"}, {"text": "Two"}], "correct": 0},
        {"prompt": "Whose music is the newest?", "options": [{"member": who[n]} for n in ("ana", "ben")], "correct": 0},
    ]}  # fmt: skip


def _asks(t: SimpleNamespace, blender: FakeBlendModule, answer: Any = None) -> None:
    install(t.db, extension("challenge", "quiz", label="A quiz"))
    blender.answers["quiz"] = answer if answer is not None else _quiz
    choose(t.db, t.blend, "quiz")


def _make(t: SimpleNamespace, user: User | None = None, kind: str = "module", **wanted: Any) -> BlendJob:
    user = user or t.ana
    job = challenges.ask_modules(
        t.db, t.blend, user, h.member(t.db, t.blend, user).id, Wanted(kind, modules=True, **wanted)
    )
    return x.finish(t.db, job)


def _made(t: SimpleNamespace, job: BlendJob) -> BlendChallenge:
    assert job.status == "completed", job.error
    found = t.db.get(BlendChallenge, uuid.UUID(job.result["challenge_id"]))
    assert found is not None
    return found


def _written(t: SimpleNamespace, challenge: BlendChallenge, viewer: User) -> list[dict[str, Any] | None]:
    from sonara.services.blend import naming

    t.db.expire_all()
    people = naming.people(t.db, t.blend, viewer)
    return [a.question for a in challenge_questions.write(t.db, t.blend, viewer, people, challenge.questions)]


def test_a_quiz_by_a_module(
    client: TestClient, app: Any, four: SimpleNamespace, blender: FakeBlendModule
) -> None:
    """Through the site: 202 with the job, then a challenge like any other whose questions say who wrote them."""
    t = four
    complete_setup(client)
    ana, ben = (login(TestClient(app), n, h.PASSWORD) for n in ("ana", "ben"))
    url = f"/api/v1/blends/{t.blend.id}/challenges"
    refused = ana.post(url, json={"kind": "module"})
    assert refused.status_code == 422 and "no extension" in refused.text
    assert ana.post(url, json={"kind": "who_added", "modules": True}).status_code == 422
    assert ana.post(url, json={"kind": "like_together", "modules": True}).status_code == 422
    assert ana.get(url).json()["modules"] is False
    _asks(t, blender)
    listed = ana.get(url).json()
    assert listed["modules"] is True and [k["id"] for k in listed["kinds"] if k["quiz"]][-1] == "module"
    accepted = ana.post(url, json={"kind": "module", "count": 4})
    assert accepted.status_code == 202, accepted.text
    job = accepted.json()["job"]
    assert job["kind"] == "challenge" and job["label"] == registry.JOB_LABELS["challenge"] and job["yours"]
    assert (
        ana.post(url, json={"kind": "module"}).json()["job"]["id"] == job["id"]
    )  # two clicks are one challenge
    assert blender.calls == []  # nobody is asked in a request
    row = t.db.get(BlendJob, uuid.UUID(job["id"]))
    assert row is not None
    result = x.finish(t.db, row).result
    assert (result["questions"], result["from_modules"], result["warnings"]) == (4, 4, [])
    raw = blender.calls[0]["raw"]
    assert not [
        n for n in ("Ana", "Ben", "Track", "Artist", str(t.blend.id), str(t.tracks[0].id)) if n in raw
    ]
    assert len(blender.calls[0]["body"]["recordings"]) == 6 and blender.calls[0]["body"]["count"] == 4

    made = f"{url}/{result['challenge_id']}"
    started = ben.post(f"{made}/start")
    assert started.status_code == 200, started.text
    assert started.json()["kind"] == "module" and started.json()["questions"] == 4
    first = ben.get(f"{made}/questions/0").json()
    assert first["prompt"] == "Whose music is the oldest?" and first["type"] == "module"
    assert [c["label"] for c in first["choices"]] == ["Ana", "Cleo"] and first["result"] is None
    assert first["source"] == {"module_id": MODULE_ID, "module_name": "Blender"}
    answered = ben.post(f"{made}/answers", json={"question": 0, "choice": 1}).json()
    assert answered["correct"] and answered["explanation"] == "It's from the seventies."
    second = ben.get(f"{made}/questions/1").json()
    assert all(c["label"].startswith("Track ") for c in second["choices"])
    wrong = ben.post(f"{made}/answers", json={"question": 1, "choice": 1}).json()
    assert not wrong["correct"] and wrong["explanation"] == f"The answer is {second['choices'][0]['label']}."
    assert [c["label"] for c in ben.get(f"{made}/questions/2").json()["choices"]] == ["One", "Two"]


def test_questions_of_modules_between_sonaras_own(four: SimpleNamespace, blender: FakeBlendModule) -> None:
    t = four
    for n, name in ((0, "ana"), (1, "ben"), (2, "cleo"), (3, "ben"), (4, "cleo")):
        x.added(t.db, h.member(t.db, t.blend, getattr(t, name)), t.tracks[n])
    _asks(t, blender)
    job = _make(t, kind="who_added", count=5)
    kinds = [q["kind"] for q in _made(t, job).questions]
    assert sorted(kinds) == ["module"] * 2 + ["who_added"] * 3 and job.result["from_modules"] == 2
    assert all(
        q is None or q["source"] is None or q["type"] == "module" for q in _written(t, _made(t, job), t.dora)
    )
    blender.answers["quiz"] = 500  # then Sonara's own, and it says so
    job = _make(t, kind="who_added", count=5)
    assert {q["kind"] for q in _made(t, job).questions} == {"who_added"} and len(_made(t, job).questions) == 5
    assert [w["code"] for w in job.result["warnings"]] == ["module_failed:quiz"] and job.result[
        "from_modules"
    ] == 0
    # when somebody leaves, the questions they're a choice in go: with three people that's all of them
    made = _made(t, job).id
    x.gone(t.db, t.blend, t.ben)
    t.db.expire_all()
    assert t.db.get(BlendChallenge, made) is None


def test_a_quiz_that_cant_be_made_says_why(four: SimpleNamespace, blender: FakeBlendModule) -> None:
    t = four
    _asks(t, blender, 500)
    job = _make(t)
    assert job.status == "failed" and job.result["code"] == "no_questions"
    assert job.error == "The extension didn't answer, so there are no questions."
    blender.answers["quiz"] = {"questions": []}
    assert _make(t).error == challenges.NOT_ENOUGH["module"]
    blender.answers["quiz"] = _quiz
    for user in (t.ana, t.ben, t.cleo):
        h.share(t.db, t.blend, user, attribution=False)
    calls = len(blender.calls)
    assert _make(t).error == challenges.NOBODY_TO_ASK_ABOUT and len(blender.calls) == calls
    assert t.db.scalar(select(func.count()).select_from(BlendChallenge)) == 0
    assert {"no_questions", "not_a_participant"} <= set(registry.FAILURE_HINTS)
    choose(t.db, t.blend)
    with pytest.raises(ValidationFailed):
        _make(t)


def test_questions_only_about_music_everyone_may_see(four: SimpleNamespace, blender: FakeBlendModule) -> None:
    """A module knows tracks people like that aren't in the playlist, too."""
    t = four
    hidden = h.song(t.db, "Not for Kid", artist="Somebody", explicit=True)
    h.store_profile(t.db, t.ana, h.make_profile(tracks={hidden: 0.9}, decades={"1990": 1}))
    kid = x.restricted(t.db, "kid")
    h.join(t.db, t.blend, kid, joined_at=x.days_ago(50))

    def answer(body: dict[str, Any]) -> dict[str, Any]:
        known = [r["ref"] for r in body["recordings"]]
        ana = next(p for p in body["participants"] if p["ref"] == _refs(body)["ana"])
        (theirs,) = set(ana["recordings"]) - set(known)
        about_it = {
            "prompt": "Which is loud?",
            "options": [{"recording": theirs}, {"recording": known[0]}],
            "correct": 0,
        }
        return {"questions": [about_it, *_quiz(body)["questions"]]}

    _asks(t, blender, answer)
    challenge = _made(t, _make(t, count=10))
    assert len(challenge.questions) == 4 and str(hidden.id) not in json.dumps(challenge.questions)
    assert None not in _written(t, challenge, kid)


@pytest.mark.parametrize("how", WITHDRAWN)
def test_questions_of_modules_about_people_who_take_something_back(
    four: SimpleNamespace, blender: FakeBlendModule, how: str
) -> None:
    """Those with them among the choices go, and those without people, which may rest on everyone the module was told about."""
    t = four
    _asks(t, blender)
    challenge = _made(t, _make(t, count=4))
    assert None not in _written(t, challenge, t.dora)
    WITHDRAWN[how](t)
    t.db.expire_all()
    left = [q["prompt"] for q in challenge.questions if not q.get("void")]
    assert left == ["Whose music is the oldest?"]
    assert (
        str(t.ids["ben"]) not in json.dumps(challenge.questions) and t.ids["ben"] not in challenge.subject_ids
    )
    assert [q["prompt"] if q else None for q in _written(t, challenge, t.ana)] == [*left, None, None, None]


def test_questions_of_modules_without_a_signal_and_after_deleted_history(
    four: SimpleNamespace, blender: FakeBlendModule
) -> None:
    t = four
    _asks(t, blender)
    challenge = _made(t, _make(t, count=4))
    h.share(t.db, t.blend, t.ben, genres=False)
    assert [q is None for q in _written(t, challenge, t.ana)] == [False, True, True, True]
    h.share(t.db, t.blend, t.ben, genres=True)
    assert None not in _written(t, challenge, t.ana)
    withdrawn.history_deleted(t.db, t.cleo.id)
    t.db.commit()
    assert [q["prompt"] if q else None for q in _written(t, challenge, t.ana)] == [None, None, None, "Whose music is the newest?"]  # fmt: skip


@pytest.mark.parametrize("how", WITHDRAWN)
def test_somebody_takes_something_back_while_questions_are_written(
    four: SimpleNamespace, blender: FakeBlendModule, how: str
) -> None:
    t = four

    def answer(body: dict[str, Any]) -> dict[str, Any]:
        WITHDRAWN[how](t)
        oldest = _quiz(body)["questions"][0]
        return {
            "questions": [
                *_quiz(body)["questions"],
                {**oldest, "prompt": "Again?"},
                {**oldest, "prompt": "Once more?"},
            ]
        }

    _asks(t, blender, answer)
    challenge = _made(t, _make(t, count=10))
    assert [q["prompt"] for q in challenge.questions] == [
        "Whose music is the oldest?",
        "Again?",
        "Once more?",
    ]


def test_choices_that_read_the_same_make_no_question(four: SimpleNamespace, blender: FakeBlendModule) -> None:
    t = four
    twin = h.song(t.db, "Track 0", artist="Artist 0", genres=["Rock"])
    h.snapshot(t.db, t.blend, [h.entry(s, members=[]) for s in (*t.tracks, twin)])
    answer = extensions.Answer(
        "quiz", "A quiz", module_id=MODULE_ID, about={str(i): {"on": ["modules"], "from": None} for i in (t.ids["ana"], t.ids["ben"])},
        data=[{"prompt": p, "options": o, "correct": 0, "explanation": None} for p, o in (
            ("Same song", [{"key": f"t:{t.tracks[0].id}"}, {"key": f"t:{twin.id}"}]),
            ("Same words", [{"text": "Jazz"}, {"text": "jazz"}]),
            ("Outside", [{"key": f"x:{uuid.uuid4()}"}, {"key": f"t:{twin.id}"}]),
            ("Fine", [{"key": f"t:{t.tracks[1].id}"}, {"text": "None of them"}]),
        )])  # fmt: skip
    found = challenge_questions.from_modules(t.db, t.blend, [answer], 10)
    assert [q["prompt"] for q in found] == ["Fine"]
    assert found[0]["members"] == sorted(str(t.ids[n]) for n in ("ana", "ben"))
