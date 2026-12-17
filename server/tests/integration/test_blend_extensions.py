"""Sonara Blend (Phase 42), what modules add to Blends (decisions §12.3): who and what a module is told about (people who
allow it, by references, as proportions), that answers are read strictly and translated back, that a module that fails or
was turned off is replaced by Sonara's own way, who chooses extensions, and taste profiles people turn on for themselves."""

from __future__ import annotations

import base64
import io
import json
import uuid
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from PIL.PngImagePlugin import PngInfo
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendJob, Module, ModuleHealthRecord, ModulePermission, User
from sonara.services.blend import config, extensions, jobs, preferences, taste
from sonara.services.blend.extensions import Candidate
from sonara.services.blend.taste.document import Habits
from tests import blend_helpers as h
from tests.blend_automation_helpers import (
    MODULE_ID,
    FakeBlendModule,
    blender,
    choose,
    extension,
    install,
)
from tests.helpers import complete_setup, login

__all__ = ["blender"]

pytestmark = pytest.mark.integration

API = "/api/v1"
BLENDS = f"{API}/blends"
KINDS = [k for k in extensions.KINDS if k != "taste_profile"]
OK: dict[str, Any] = {  # an answer that says nothing, for every kind
    "compatibility": {"overall": None},
    "strategy": lambda body: {"scores": {r["ref"]: 0.5 for r in body["recordings"]}},
    "rule": {"exclude": []},
    "voting": {"keep": {}},
    "statistics": {"cards": []},
    "challenge": {"questions": []},
    "artwork": {"png": ""},
}


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


@pytest.fixture
def four(db: Session) -> dict[str, Any]:
    """Ana (owner), Ben and Cleo (anonymous) allow extensions, Dora doesn't. Everyone has a taste of their own."""
    people: dict[str, User] = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "dora")}
    blend = h.make_blend(db, people["ana"], people["ben"], name="Ana and Ben on the road")
    h.join(db, blend, people["cleo"], anonymous=True)
    h.join(db, blend, people["dora"])
    for name in ("ana", "ben", "cleo"):
        h.share(db, blend, people[name], modules=True)
    tracks, artists, albums = {}, {}, {}
    rock, jazz = h.genre(db, "Rock"), h.genre(db, "Jazz")
    for n, name in enumerate(people):
        artists[name] = h.make_artist(db, f"Favorite of {name}")
        albums[name] = h.make_album(db, f"Album {name}", artists[name])
        tracks[name] = h.song(db, f"Song {name}", artist=artists[name], album=albums[name])
        h.store_profile(db, people[name], h.make_profile(
            tracks={tracks[name]: 0.9}, artists={artists[name]: 3, artists["ana"]: 1 + n}, albums={albums[name]: 1},
            genres={rock: 1 + n, jazz: 2}, decades={"1990": 1}, languages={"en": 1}, moods={"calm": 1},
            version_types={"live": 1}, sound={"bpm": 121.7, "energy": 0.6421, "loudness": -8.3}, plays=431 + n,
            habits=Habits(0.91, 0.12, 0.57, 0.23, 0.48, 13.7)))  # fmt: skip
    return {"blend": blend, "members": {n: h.member(db, blend, u).id for n, u in people.items()}, "tracks": tracks,
            "artists": artists, "albums": albums, "rock": rock, "jazz": jazz, **people}  # fmt: skip


def _candidates(four: dict[str, Any]) -> list[Candidate]:
    members = four["members"]
    return [Candidate(key=f"t:{track.id}", weights={members["dora"]: 0.777, members["ana"]: 0.25, members[name]: 0.9},
                      artist_id=four["artists"][name].id, genres=(four["rock"].id,), decade=1994, language="en",
                      version_type="live", bpm=121.7, energy=0.6421, loudness=-8.3)
            for name, track in four["tracks"].items()]  # fmt: skip


def _payload(four: dict[str, Any], kind: str) -> dict[str, Any]:
    key = f"t:{four['tracks']['ana'].id}"
    votes = {key: dict.fromkeys(four["members"].values(), "like")}
    return {
        "compatibility": {},
        "strategy": {"candidates": _candidates(four), "length": 20},
        "rule": {"candidates": _candidates(four), "length": 20},
        "voting": {"votes": votes, "voters": list(four["members"].values())},
        "statistics": {},
        "challenge": {"candidates": _candidates(four), "count": 3},
        "artwork": {"size": 512, "colors": ["#102030", "red; drop"]},
    }[kind]


def _use(
    db: Session, four: dict[str, Any], blender: FakeBlendModule, kind: str, answer: Any = None, **spec: Any
) -> None:
    install(db, extension(kind, "it", **spec))
    blender.answers["it"] = OK[kind] if answer is None else answer
    choose(db, four["blend"], "it")


def _ask(db: Session, four: dict[str, Any], kind: str, **changes: Any) -> list[extensions.Answer]:
    db.commit()
    return extensions.run(db, four["blend"], kind, {**_payload(four, kind), **changes})


# --- what a module is told ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_a_module_gets_no_names_ids_titles_or_counts(
    four: dict[str, Any], db: Session, blender: FakeBlendModule, kind: str
) -> None:
    _use(db, four, blender, kind)
    _ask(db, four, kind)
    (call,) = blender.calls
    assert call["user"] is None and call["path"] == f"/sonara/v1/blend/it/{extensions.BLEND_KINDS[kind]}"
    said = call["raw"] + json.dumps(call["headers"])
    for name in ("ana", "ben", "cleo", "dora"):
        person: User = four[name]
        for secret in (
            person.username, person.display_name or person.username, str(person.id), str(four["members"][name]),
            f"Song {name}", f"Favorite of {name}", f"Album {name}", str(four["tracks"][name].id),
            str(four["artists"][name].id), str(four["albums"][name].id),
        ):  # fmt: skip
            assert secret.lower() not in said.lower(), secret
    assert str(four["blend"].id) not in said and "road" not in said.lower()
    body = call["body"]
    assert set(body) <= {"version", "kind", "blend", "config", "participants", "recordings", "length", "count", "voters",
                         "size", "colors"}  # fmt: skip
    assert body["version"] == 1 and body["kind"] == kind
    assert body["blend"] == {"type": "group", "mode": "balanced"}  # and not that there are four people
    for count in ("431", "432", "433", "434", "13.7", "0.777", "121.7", "0.6421", "1994"):
        assert count not in call["raw"], count
    db.expire_all()
    logged = "\n".join(str(r.detail) for r in db.scalars(select(ModuleHealthRecord)))
    assert "road" not in logged and str(four["ana"].id) not in logged and "m1" not in logged


def test_only_people_who_allow_extensions_and_only_what_else_they_allow(
    four: dict[str, Any], db: Session, blender: FakeBlendModule
) -> None:
    _use(db, four, blender, "statistics")

    def people() -> list[dict[str, Any]]:
        blender.calls.clear()
        _ask(db, four, "statistics")
        found: list[dict[str, Any]] = blender.calls[-1]["body"]["participants"] if blender.calls else []
        return found

    assert [p["ref"] for p in people()] == ["m1", "m2", "m3"]  # Dora doesn't allow them
    assert all(
        abs(sum(p["artists"].values()) - 1) < 0.01 and p["genres"].keys() == {"Rock", "Jazz"}
        for p in people()
    )
    assert all(
        p["confidence"] == 0.9 for p in people()
    )  # tenths: an exact one would give away how often they play
    assert all(p["sound"] == {"bpm": 120.0, "energy": 0.6, "loudness": -8.0} for p in people())
    h.share(db, four["blend"], four["ben"], artists=False)
    assert sorted(len(p["artists"]) for p in people()) == [0, 1, 2]
    h.share(db, four["blend"], four["ben"], genres=False)
    without = next(p for p in people() if not p["artists"])
    assert not without["genres"] and not without["decades"] and not without["sound"] and without["albums"]
    h.share(db, four["blend"], four["ben"], history=False)
    assert next(p for p in people() if not p["artists"])["habits"] == {}
    h.share(db, four["blend"], four["ben"], statistics=False)  # a statistic is about numbers
    assert len(people()) == 2
    h.share(db, four["blend"], four["cleo"], modules=False)
    assert len(people()) == 1
    h.leave(db, four["blend"], four["ana"])
    assert people() == []


@pytest.mark.parametrize(
    ("kind", "there"),
    [("compatibility", 3), ("strategy", 3), ("statistics", 3), ("challenge", 2), ("artwork", 3)],
)
def test_who_is_in_a_request(
    four: dict[str, Any], db: Session, blender: FakeBlendModule, kind: str, there: int
) -> None:
    """Questions are about people, so the anonymous one isn't in them."""
    _use(db, four, blender, kind)
    _ask(db, four, kind)
    assert len(blender.calls[0]["body"]["participants"]) == there
    h.share(db, four["blend"], four["ben"], compatibility=False, statistics=False)
    _ask(db, four, kind)
    fewer = {"compatibility": 2, "statistics": 2, "challenge": 1}
    assert len(blender.calls[1]["body"]["participants"]) == fewer.get(kind, there)


def test_weights_and_votes_of_the_others_stay_here(
    four: dict[str, Any], db: Session, blender: FakeBlendModule
) -> None:
    _use(db, four, blender, "rule")
    _ask(db, four, "rule")
    sent = blender.calls[0]["body"]["recordings"]
    assert len(sent) == 4 and {w for r in sent for w in r["weights"]} == {"m1", "m2", "m3"}
    assert sorted(
        sorted(r["weights"].values()) for r in sent
    ) == [  # for Dora's song only Ana's weight is left
        [0.25],
        [0.25, 0.9],
        [0.25, 0.9],
        [0.9],
    ]
    assert all(
        set(r) == {"ref", "artist", "genres", "decade", "language", "version_type", "in_library", "sound", "weights"}
        and r["decade"] == 1990 and r["genres"] == ["Rock"] for r in sent
    )  # fmt: skip


def test_votes_are_counted_without_saying_whose(
    four: dict[str, Any], db: Session, blender: FakeBlendModule
) -> None:
    m, (a, b) = four["members"], (f"t:{four['tracks'][n].id}" for n in ("ana", "ben"))
    votes = {a: {m["ana"]: ["like", "more"], m["ben"]: "veto", m["dora"]: "veto"}, b: {m["dora"]: "dislike"}}
    _use(db, four, blender, "voting",
         lambda body: {"keep": {r["ref"]: not r["counts"].get("veto") for r in body["recordings"]}})  # fmt: skip
    (answer,) = _ask(db, four, "voting", votes=votes)
    body = blender.calls[0]["body"]
    assert body["voters"] == 3 and "participants" not in body
    assert sorted(json.dumps(r["counts"], sort_keys=True) for r in body["recordings"]) == [
        '{"like": 1, "more": 1, "veto": 1}',
        "{}",  # Dora's vote isn't told, but isn't lost either:
    ]
    assert answer.data == {"keep": {a: False, b: True}, "counted": {m["ana"], m["ben"], m["cleo"]}}


def test_nobody_to_speak_about_is_no_call_and_no_warning(
    four: dict[str, Any], db: Session, blender: FakeBlendModule
) -> None:
    for name in ("ana", "ben"):
        h.share(db, four["blend"], four[name], modules=False)
    _use(db, four, blender, "compatibility")  # Cleo alone has nobody to be compared with
    assert _ask(db, four, "compatibility") == []
    h.share(db, four["blend"], four["cleo"], modules=False)
    install(db, *(extension(k) for k in KINDS), module_id="community.example.other", secret=blender.secret)
    choose(db, four["blend"], *(f"my_{k}" for k in KINDS), module_id="community.example.other")
    assert all(_ask(db, four, kind) == [] for kind in KINDS)
    assert blender.calls == []


def test_refs_say_nothing_about_order(four: dict[str, Any], db: Session, blender: FakeBlendModule) -> None:
    """Refs don't follow who joined first or what Sonara ranks first; the same request has the same ones."""
    _use(db, four, blender, "strategy")
    _ask(db, four, "strategy")
    _ask(db, four, "strategy", candidates=list(reversed(_candidates(four))))
    first, second = (c["body"]["recordings"] for c in blender.calls)
    assert first == second


# --- what may come back ---------------------------------------------------------------------------------------------


def test_answers_come_back_as_ids(four: dict[str, Any], db: Session, blender: FakeBlendModule) -> None:
    members = four["members"]
    _use(db, four, blender, "strategy", lambda body: {"scores": {"r1": 0.75, "r3": 1}, "note": "ignored"})
    (answer,) = _ask(db, four, "strategy")
    assert (answer.key, answer.label, answer.warning, answer.module_id) == (
        "it",
        "My strategy",
        None,
        MODULE_ID,
    )
    assert set(answer.data) == {f"t:{t.id}" for t in four["tracks"].values()}
    assert sorted(answer.data.values()) == [0.0, 0.0, 0.75, 1]
    by_weight = {
        tuple(sorted(r["weights"].values())): r["ref"] for r in blender.calls[0]["body"]["recordings"]
    }
    doras = by_weight[(0.25,)]
    assert answer.data[f"t:{four['tracks']['dora'].id}"] == {"r1": 0.75, "r3": 1}.get(doras, 0.0)

    install(db, extension("rule", "drop"), extension("rule", "keep"), extension("compatibility", "score"),
            extension("statistics", "cards"), extension("challenge", "quiz"),
            module_id="community.example.more", secret=blender.secret)  # fmt: skip
    choose(db, four["blend"], "drop", "keep", "score", "cards", "quiz", module_id="community.example.more")
    blender.answers |= {
        "drop": lambda body: {"exclude": [r["ref"] for r in body["recordings"] if list(r["weights"].values()) == [0.25]]},
        "keep": {"exclude": []},
        "score": {"overall": 71.6, "categories": {"artists": 12.2, "habits": None},
                  "pairs": [{"members": ["m1", "m2"], "overall": 40}]},
        "cards": {"cards": [{"label": "<b>Loudest</b>", "value": 12.5, "member": "m1"},
                            {"label": "Shared", "value": "Rock\n\n", "detail": "x" * 900}]},
        "quiz": {"questions": [{"prompt": "Who likes this most?", "correct": 1,
                                "options": [{"member": "m1"}, {"member": "m2"}]},
                               {"prompt": "Which one?", "correct": 0, "explanation": "Because.",
                                "options": [{"recording": "r1"}, {"text": "None of them"}]}]},
    }  # fmt: skip
    dropped, kept = _ask(db, four, "rule")
    assert dropped.data == {f"t:{four['tracks']['dora'].id}"} and kept.data == frozenset()
    (score,) = _ask(db, four, "compatibility")
    assert score.data["overall"] == 72 and score.data["categories"] == {"artists": 12, "habits": None}
    assert set(score.data["pairs"][0]["members"]) < set(members.values())
    (cards,) = _ask(db, four, "statistics")
    assert cards.data[0]["label"] == "Loudest" and cards.data[0]["value"] == "12.5"
    assert cards.data[0]["member_id"] in members.values()
    assert cards.data[1]["value"] == "Rock" and len(cards.data[1]["detail"]) == 200
    (quiz,) = _ask(db, four, "challenge")
    who, which = quiz.data
    assert {o["member_id"] for o in who["options"]} == {members["ana"], members["ben"]}
    assert which["options"][0]["key"].startswith("t:") and which["options"][1] == {"text": "None of them"}


BAD = [
    ("compatibility", {"overall": 101}),
    ("compatibility", {"overall": "71"}),
    ("compatibility", {}),
    ("compatibility", {"overall": 5, "categories": {"stars": 5}}),
    ("compatibility", {"overall": 5, "pairs": [{"members": ["m1", "m9"]}]}),
    ("compatibility", {"overall": 5, "pairs": [{"members": ["m1", "m1"]}]}),
    ("compatibility", {"overall": 5, "pairs": [{"members": ["m1", "m2"]}, {"members": ["m2", "m1"]}]}),
    ("strategy", {"scores": {}}),
    ("strategy", {"scores": {"r1": 1.5}}),
    ("strategy", {"scores": {"r99": 0.5}}),
    ("strategy", {"scores": {"r1": True}}),
    ("rule", {"exclude": ["r99"]}),
    ("rule", {"exclude": "r1"}),
    ("voting", {"keep": {"r1": "yes"}}),
    ("voting", {"keep": {"r99": True}}),
    ("statistics", {"cards": [{"label": "", "value": 1}]}),
    ("statistics", {"cards": [{"label": "<i></i>", "value": 1}]}),
    ("statistics", {"cards": [{"label": "x", "value": 1, "member": "Ana"}]}),
    ("statistics", {"cards": [{"label": "x", "value": 1}] * 13}),
    ("challenge", {"questions": [{"prompt": "?", "options": [{"text": "a"}], "correct": 0}]}),
    ("challenge", {"questions": [{"prompt": "?", "options": [{"text": "a"}, {"text": "b"}], "correct": 2}]}),
    ("challenge", {"questions": [{"prompt": "?", "options": [{"text": "a"}, {"text": "a"}], "correct": 0}]}),
    (
        "challenge",
        {"questions": [{"prompt": "?", "options": [{"text": "a", "member": "m1"}, {}], "correct": 0}]},
    ),
    ("artwork", {"png": "not base64!"}),
    ("artwork", {"png": base64.b64encode(b"<svg/>").decode()}),
]


@pytest.mark.parametrize(("kind", "answer"), BAD)
def test_an_answer_that_does_not_fit_is_dropped_whole(
    four: dict[str, Any], db: Session, blender: FakeBlendModule, kind: str, answer: Any
) -> None:
    _use(db, four, blender, kind, answer)
    (got,) = _ask(db, four, kind)
    assert got.data is None and got.warning == "module_failed:it"
    assert len(blender.calls) == 1
    db.expire_all()
    last = db.scalars(select(ModuleHealthRecord).order_by(ModuleHealthRecord.id)).all()
    (logged,) = [r for r in last if r.status == "error"]
    assert "the answer doesn't fit" in str(logged.detail) and "Ana" not in str(logged.detail)


def _png(size: tuple[int, int] = (512, 512), fmt: str = "PNG", **extra: Any) -> str:
    out = io.BytesIO()
    mode = "RGB" if fmt == "JPEG" else "RGBA"
    Image.new(mode, size, (200, 30, 30, 128)[: len(mode)]).save(out, fmt, **extra)
    return base64.b64encode(out.getvalue()).decode()


def test_a_cover_is_drawn_again(four: dict[str, Any], db: Session, blender: FakeBlendModule) -> None:
    notes = PngInfo()
    notes.add_text("Comment", "tracking-pixel-42")
    _use(db, four, blender, "artwork", {"png": _png(pnginfo=notes)})
    (answer,) = _ask(db, four, "artwork")
    assert blender.calls[0]["body"]["size"] == 512 and blender.calls[0]["body"]["colors"] == ["#102030"]
    assert set(blender.calls[0]["body"]["participants"][0]) == {
        "ref", "confidence", "genres", "subgenres", "decades", "languages", "moods", "sound"}  # fmt: skip
    image = Image.open(io.BytesIO(answer.data))
    assert (image.format, image.size, image.mode) == ("PNG", (512, 512), "RGB")
    assert b"tracking" not in answer.data
    for bad in (_png((512, 300)), _png((100, 100)), _png((2100, 2100)), _png(fmt="JPEG")):
        blender.answers["it"] = {"png": bad}
        assert _ask(db, four, "artwork")[0].warning == "module_failed:it"


# --- modules that fail ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [500, 404, httpx.ReadTimeout("slow"), httpx.ConnectError("down"), b"<html>", b"[1, 2]",
     {"scores": {"r1": 0.5}, "blob": "x" * 400_000}],
)  # fmt: skip
def test_failures_fall_back_with_a_warning(
    four: dict[str, Any], db: Session, blender: FakeBlendModule, answer: Any
) -> None:
    _use(db, four, blender, "strategy", answer)
    assert _ask(db, four, "strategy") == [
        extensions.Answer("it", "My strategy", None, "module_failed:it", MODULE_ID)
    ]


def test_the_time_limit_is_the_extensions_own(
    four: dict[str, Any], db: Session, blender: FakeBlendModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.core import outbound

    seen: list[float] = []
    send = outbound.send

    def watched(*args: Any, **kw: Any) -> Any:
        seen.append(kw["timeout"])
        return send(*args, **kw)

    monkeypatch.setattr(outbound, "send", watched)
    _use(db, four, blender, "rule", timeout_ms=750)
    _ask(db, four, "rule")
    assert seen == [0.75]


def test_a_module_that_keeps_failing_is_left_alone_for_a_while(
    four: dict[str, Any], db: Session, blender: FakeBlendModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.modules import client

    paused: list[str] = []
    monkeypatch.setattr(client, "_pause", paused.append)
    monkeypatch.setattr(client, "_paused", lambda module_id: module_id in paused)
    _use(db, four, blender, "rule", 500)
    for _ in range(client.PAUSE_AFTER + 3):
        assert _ask(db, four, "rule")[0].warning == "module_failed:it"
    assert len(blender.calls) == client.PAUSE_AFTER


@pytest.mark.parametrize("how", ["disabled", "permission", "settings", "removed"])
def test_a_module_that_was_turned_off_is_not_asked(
    four: dict[str, Any], db: Session, blender: FakeBlendModule, how: str
) -> None:
    _use(db, four, blender, "rule", fields={"depth": {"type": "integer", "title": "Depth", "required": True}})
    choose(db, four["blend"], ("it", {"depth": 3}))
    assert _ask(db, four, "rule")[0].warning is None and blender.calls.pop()["body"]["config"] == {"depth": 3}
    module = db.get(Module, MODULE_ID)
    assert module is not None
    if how == "disabled":
        module.status = "disabled"
    elif how == "permission":
        row = db.get(ModulePermission, (MODULE_ID, "blend:extend"))
        assert row is not None
        row.status = "denied"
    elif how == "settings":  # a new version asks for something else
        fields = {"level": {"type": "integer", "title": "Level", "required": True}}
        module.manifest = {"blend_extensions": [extension("rule", "it", fields=fields)]}
    else:
        db.delete(module)
    db.commit()
    expected = [] if how == "removed" else ["module_failed:it"]
    assert [a.warning for a in _ask(db, four, "rule")] == expected
    assert blender.calls == []
    (shown,) = extensions.used(db, four["blend"], configure=True)["items"]
    assert (shown["available"], shown["reason"]) == (False, how)


def test_extensions_are_asked_outside_of_transactions(
    four: dict[str, Any], db: Session, blender: FakeBlendModule
) -> None:
    """Also when nothing is chosen, so a misplaced call shows in the first test that reaches it."""
    blend: Blend = four["blend"]
    assert extensions.run(db, blend, "rule", _payload(four, "rule")) == []
    db.scalar(select(Blend.id).where(Blend.id == blend.id).with_for_update())
    with pytest.raises(RuntimeError, match="commit first"):
        extensions.run(db, blend, "rule", _payload(four, "rule"))
    db.rollback()
    for kind, payload in (
        ("rule", {}),
        ("statistics", {"names": ["Ana"]}),
        ("taste_profile", {}),
        ("nope", {}),
    ):
        with pytest.raises(ValueError, match="extension"):
            extensions.run(db, blend, kind, payload)


def test_a_job_asks_between_checkpoint_and_lock(
    four: dict[str, Any],
    db: Session,
    blender: FakeBlendModule,
    dispatched: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Where generation calls extensions: the module is asked while nothing is locked, and its log is kept."""
    _use(db, four, blender, "rule")
    got: list[Any] = []

    def run(ctx: jobs.JobContext) -> dict[str, Any]:
        ctx.checkpoint(step="scoring", percent=40)
        assert ctx.blend is not None
        got.extend(extensions.run(ctx.db, ctx.blend, "rule", _payload(four, "rule")))
        blend = ctx.lock_blend()
        with pytest.raises(RuntimeError, match="commit first"):
            extensions.run(ctx.db, blend, "rule", _payload(four, "rule"))
        return {}

    jobs.load_modules()
    monkeypatch.setitem(jobs._handlers, "generate", run)
    job = jobs.request_refresh(db, four["blend"], "manual", actor=four["ana"])
    assert job is not None
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    done = db.get(BlendJob, job.id)
    assert done is not None and done.status == "completed", done
    assert [a.data for a in got] == [frozenset()] and len(blender.calls) == 1
    logged = db.scalars(select(ModuleHealthRecord).where(ModuleHealthRecord.kind == "call")).all()
    assert [(r.status, r.detail) for r in logged] == [("ok", "POST /blend/it/filter")]


# --- choosing -------------------------------------------------------------------------------------------------------


@pytest.fixture
def web(client: TestClient, app: Any, four: dict[str, Any]) -> dict[str, Any]:
    admin = complete_setup(client)
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in ("ana", "ben")}
    return {"admin": admin, "url": f"{BLENDS}/{four['blend'].id}", **apis}


def _set(api: Any, url: str, *items: dict[str, Any], **rules: Any) -> Any:
    return api.patch(url, json={"settings": {"rules": {"extensions": list(items), **rules}}})


def test_choosing_extensions(four: dict[str, Any], web: dict[str, Any], db: Session) -> None:
    depth = {"depth": {"type": "integer", "title": "Depth", "minimum": 1, "default": 2}}
    install(db, extension("strategy", "wild", fields=depth), extension("strategy", "calm"),
            extension("rule", "short"), extension("taste_profile", "outside"))  # fmt: skip
    ana, ben, url = web["ana"], web["ben"], web["url"]

    def item(key: str, **settings: Any) -> dict[str, Any]:
        return {"module_id": MODULE_ID, "key": key, "config": settings}

    def refused(*items: dict[str, Any]) -> dict[str, Any]:
        response = _set(ana, url, *items)
        assert response.status_code == 422, response.text
        fields: dict[str, Any] = response.json()["error"]["details"]["fields"]
        return fields

    assert refused({"module_id": "community.example.none", "key": "x"}).keys() == {"rules.extensions.0"}
    assert refused(item("nope")).keys() == {"rules.extensions.0"}
    assert refused(item("wild"), item("calm")).keys() == {"rules.extensions.1"}  # one strategy at a time
    assert refused(item("short"), item("short")).keys() == {"rules.extensions.1"}
    assert "themselves" in refused(item("outside"))["rules.extensions.0"][0]
    wrong = refused(item("wild", depth=0), item("short", nope=True))
    assert wrong == {"rules.extensions.0.config.depth": ["At least 1."],
                     "rules.extensions.1.config.nope": ["The extension has no such setting."]}  # fmt: skip
    assert _set(ben, url, item("short")).status_code == 403  # a participant doesn't choose
    assert _set(ana, url, item("wild", depth=4), item("short")).status_code == 200

    shown = ana.get(f"{url}/extensions").json()
    assert shown["can_change"] is True
    assert [(i["key"], i["kind"], i["available"], i["failed"], i["reason"], i["config"]) for i in shown["items"]] == [
        ("wild", "strategy", True, False, None, {"depth": 4}), ("short", "rule", True, False, None, {})]  # fmt: skip
    theirs = ben.get(f"{url}/extensions").json()
    assert theirs["can_change"] is False and [i["label"] for i in theirs["items"]] == [
        "My strategy",
        "My rule",
    ]
    assert all(not {"config", "reason"} & set(i) for i in theirs["items"])

    # A module that is turned off for a while keeps nobody from changing the rest, but can't be chosen newly.
    module = db.get(Module, MODULE_ID)
    assert module is not None
    module.status = "disabled"
    db.commit()
    assert _set(ana, url, item("wild", depth=4), item("short"), artist_max=2).status_code == 200
    assert refused(item("wild", depth=5), item("short")).keys() == {"rules.extensions.0"}
    assert _set(ana, url).status_code == 200
    assert ana.get(f"{url}/extensions").json()["items"] == []


def test_the_blend_shows_which_extension_did_not_answer(
    four: dict[str, Any], web: dict[str, Any], db: Session
) -> None:
    install(db, extension("strategy", "wild"), extension("rule", "short"))
    choose(db, four["blend"], "wild", "short")
    row = h.snapshot(db, four["blend"], [h.entry(four["tracks"]["ana"])])
    row.warnings = [{"code": "module_failed:wild"}, {"code": "not_enough_tracks"}]
    db.commit()
    shown = web["ben"].get(f"{web['url']}/extensions").json()["items"]
    assert [(i["key"], i["failed"]) for i in shown] == [("wild", True), ("short", False)]


def test_what_is_offered(
    four: dict[str, Any], web: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Any] = []
    monkeypatch.setattr(taste, "mark_stale", lambda db, user_id: asked.append(user_id))
    monkeypatch.setattr(taste, "ensure", lambda db, ids: asked.append(list(ids)) or 0)
    install(db, extension("rule", "short"), extension("taste_profile", "outside"))
    install(db, extension("rule"), module_id="community.example.off", status="disabled")
    install(db, extension("rule"), module_id="community.example.denied", granted=False)
    body = web["ana"].get(f"{BLENDS}/extensions").json()
    assert [k["id"] for k in body["kinds"]] == list(extensions.KINDS)
    assert {k["id"] for k in body["kinds"] if k["single"]} == set(extensions.SINGLE)
    assert [(i["module_id"], i["key"], i["on"]) for i in body["items"]] == [
        (MODULE_ID, "short", None),
        (MODULE_ID, "outside", False),
    ]
    changed = web["ana"].put(f"{BLENDS}/preferences", json={"modules": [MODULE_ID]})
    assert changed.status_code == 200, changed.text
    assert asked == [four["ana"].id, [four["ana"].id]]  # their taste is built again with it
    web["ana"].put(f"{BLENDS}/preferences", json={"modules": [MODULE_ID], "allow_invites": False})
    assert len(asked) == 2
    assert [i["on"] for i in web["ana"].get(f"{BLENDS}/extensions").json()["items"]] == [None, True]
    assert [i["on"] for i in web["ben"].get(f"{BLENDS}/extensions").json()["items"]] == [None, False]


# --- one person's taste ---------------------------------------------------------------------------------------------


def test_a_taste_profile_is_each_persons_own_choice(
    four: dict[str, Any], db: Session, blender: FakeBlendModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(taste, "mark_stale", lambda db, user_id: None)
    monkeypatch.setattr(taste, "ensure", lambda db, ids: 0)
    install(db, extension("taste_profile", "outside"))
    ana, ben = four["ana"], four["ben"]
    twin = h.make_artist(db, "Twin")
    blender.answers["outside"] = {
        "artists": [{"name": "FAVORITE of ana", "weight": 3}, {"id": str(twin.id), "weight": 1},
                    {"name": "Nobody has this", "weight": 50}, {"musicbrainz_id": str(uuid.uuid4()), "weight": 9}],
        "genres": [{"name": "rock", "weight": 2}, {"name": "JAZZ", "weight": 2}, {"name": "Unheard", "weight": 7}],
        "decades": {"1990": 4}, "languages": {"English": 1, "de": 1, "??": 4}, "moods": {"calm": 1, "unheard": 9},
    }  # fmt: skip
    db.commit()
    assert extensions.for_person(db, ana) == [] and blender.calls == []
    preferences.update(db, ana, {"modules": [MODULE_ID]})
    db.commit()
    (answer,) = extensions.for_person(db, ana)
    assert extensions.for_person(db, ben) == []  # Ana's choice is nobody else's
    (call,) = blender.calls
    assert call["body"] == {"version": 1, "kind": "taste_profile"} and call["user"] == str(ana.id)
    assert call["path"] == "/sonara/v1/blend/outside/profile"
    assert answer.data == {
        "artists": {str(four["artists"]["ana"].id): 0.75, str(twin.id): 0.25},
        "genres": {str(i): 0.5 for i in sorted((four["rock"].id, four["jazz"].id), key=str)},
        "decades": {"1990": 1.0},
        "languages": {"de": 0.5, "en": 0.5},
        "moods": {"peaceful": 1.0},  # as this server calls it
    }
    for bad in ({"decades": {"94": 1}}, {"artists": [{"name": "x", "weight": -1}]}, {"genres": "rock"}):
        blender.answers["outside"] = bad
        (failed,) = extensions.for_person(db, ana)
        assert failed.data is None and failed.warning == "module_failed:outside"
    asked = len(blender.calls)
    h.deactivate(db, ana)
    assert extensions.for_person(db, ana) == []
    ana.is_active = True
    preferences.update(db, ana, {"modules": []})
    db.commit()
    assert extensions.for_person(db, ana) == [] and len(blender.calls) == asked


def test_no_blend_can_use_a_taste_profile(
    four: dict[str, Any], db: Session, blender: FakeBlendModule
) -> None:
    """Not even one whose stored rules name it."""
    install(db, extension("taste_profile", "outside"))
    choose(db, four["blend"], "outside")
    assert [(e, p) for _, e, p in extensions.chosen(db, four["blend"])] == [(None, "removed")]
    for kind in KINDS:
        assert _ask(db, four, kind) == []
    assert blender.calls == []


# --- installing one -------------------------------------------------------------------------------------------------


MANIFEST: dict[str, Any] = {
    "id": MODULE_ID, "name": "Blender", "version": "1.0.0", "description": "Rules for Blends.", "sonara_api_version": "1",
    "minimum_sonara_version": "0.1.0", "runtime": "container", "entrypoint": "http://blender:8080",
    "permissions": ["blend:extend"],
    "blend_extensions": [{"key": "short", "kind": "rule", "label": "Short songs", "timeout_ms": 1500,
                          "fields": {"minutes": {"type": "integer", "title": "Longest (minutes)", "default": 4}}}],
}  # fmt: skip


def test_a_module_is_reviewed_before_it_is_offered(
    four: dict[str, Any], web: dict[str, Any], db: Session, blender: FakeBlendModule
) -> None:
    admin, ana, url = web["admin"], web["ana"], web["url"]
    checked = admin.post(f"{API}/modules/validate", json={"manifest": MANIFEST}).json()
    (asked,) = [p for p in checked["permissions"] if p["id"] == "blend:extend"]
    assert "without names" in asked["description"]
    assert admin.post(f"{API}/modules", json={"manifest": MANIFEST}).status_code == 201

    def offered() -> list[str]:
        return [i["label"] for i in ana.get(f"{BLENDS}/extensions").json()["items"]]

    assert offered() == []
    admin.post(f"{API}/modules/{MODULE_ID}/permissions", json={"grant": ["blend:extend"], "deny": []})
    enabled = admin.post(f"{API}/modules/{MODULE_ID}/enable")
    assert enabled.status_code == 200, enabled.text
    assert offered() == ["Short songs"]
    chosen = _set(ana, url, {"module_id": MODULE_ID, "key": "short"})
    assert chosen.status_code == 200, chosen.text
    db.expire_all()
    db.commit()
    blend = db.get(Blend, four["blend"].id)
    assert blend is not None and config.load(blend).rules.extensions[0].key == "short"
    blender.answers["short"] = {"exclude": []}
    (answer,) = extensions.run(db, blend, "rule", _payload(four, "rule"))
    assert answer.data == frozenset() and blender.calls[-1]["body"]["config"] == {"minutes": 4}
    admin.post(f"{API}/modules/{MODULE_ID}/disable")
    assert offered() == []
