"""Sonara Blend (Phase 42), what people share: what they see before they agree, the preview of their own data, My
privacy (at once, also for what is stored already), deleted accounts and history, the export, demo guests and what Sonara
Vault applies again after a restore."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    Blend,
    BlendCompatibility,
    BlendConsent,
    BlendFeedback,
    BlendInfluence,
    BlendInvitation,
    BlendJob,
    BlendMember,
    BlendNote,
    BlendRecap,
    BlendTasteProfile,
    ListeningEvent,
    User,
)
from sonara.services import demo
from sonara.services.blend import (
    consent,
    generate,
    items,
    jobs,
    ledger,
    module_cards,
    naming,
    registry,
    signals,
    taste,
    tick,
    told,
)
from sonara.services.blend.taste import profile
from sonara.services.vault import deletions
from tests import blend_helpers as h
from tests import blend_people_helpers as p
from tests.blend_people_helpers import choices, error, ok
from tests.helpers import complete_setup, login
from tests.integration import recycle_helpers
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration
journal = recycle_helpers.journal

API = "/api/v1"
BLENDS = f"{API}/blends"
PREVIEW = f"{BLENDS}/privacy/preview"


@pytest.fixture(autouse=True)
def calls(monkeypatch: pytest.MonkeyPatch) -> p.Calls:
    h.foundation_only(monkeypatch)
    return p.neighbours(monkeypatch)


@pytest.fixture
def trio(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    """Ana's Blend with Ben and Cleo; Dan isn't in it."""
    admin = complete_setup(client)
    people = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "dan")}
    blend = h.make_blend(db, people["ana"], people["ben"], people["cleo"], name="Road trip")
    apis = {n: login(TestClient(app), n, h.PASSWORD) for n in people}
    return {"admin": admin, "blend": blend, "url": f"{BLENDS}/{blend.id}", **people, "api": apis}


def _put(world: dict[str, Any], who: str, version: int = 1, **changes: Any) -> Any:
    return world["api"][who].put(
        f"{world['url']}/privacy", json={**choices(**changes), "consent_version": version}
    )


def _shown(db: Session, blend: Blend, viewer: User) -> list[dict[str, Any]]:
    """The reasons of the playlist, as this person sees them now."""
    db.expire_all()
    rows = [items.EntryRow.of(e) for e in generate.current(db, blend)]
    found = items.resolve(db, viewer, blend, rows, people=naming.people(db, blend, viewer)).items
    return [item.out()["reason"] for item in found]


# --- before they agree --------------------------------------------------------------------------------------------------


def test_what_someone_sees_before_they_join(trio: dict[str, Any], db: Session) -> None:
    """What the Blend asks for and the person's own defaults; looking at it shares and stores nothing."""
    ana, dan, url = trio["api"]["ana"], trio["api"]["dan"], trio["url"]
    ok(
        ana.patch(
            url, json={"settings": {"sharing_request": {"statistics": False, "private_sessions": True}}}
        )
    )
    h.set_preferences(db, trio["dan"], sharing={**registry.SWITCH_DEFAULTS, "historical": False})
    h.store_profile(db, trio["dan"], h.make_profile(plays=400))
    token = ok(ana.post(f"{url}/invitations", json={}), 201)["token"]
    with h.recorded_signals() as seen:
        offer = ok(dan.get(f"{BLENDS}/invitations/{token}"))["consent"]
    assert seen.names == []
    switches = {s["id"]: s for s in offer["switches"]}
    assert list(switches) == list(registry.SWITCHES)
    assert all(set(s) == {"id", "label", "description", "requested", "suggested"} for s in switches.values())
    assert not switches["statistics"]["requested"] and not switches["statistics"]["suggested"]
    assert switches["private_sessions"]["requested"]
    assert not switches["private_sessions"]["suggested"]  # asked for, but not one of Dan's defaults
    assert switches["historical"]["requested"] and not switches["historical"]["suggested"]
    assert offer["suggested"]["sharing"] == {n: s["suggested"] for n, s in switches.items()}
    assert offer["suggested"]["anonymous"] is False and offer["suggested"]["history_from"] is None
    assert offer["anonymity"]["offered"]
    assert offer["notes"] == [registry.warning("private_plays_unknown")]
    assert offer["preview"]["status"] == "ready"
    assert db.scalar(select(func.count()).where(BlendMember.user_id == trio["dan"].id)) == 0
    assert db.scalar(select(func.count()).where(BlendConsent.user_id == trio["dan"].id)) == 0
    assert "Dan" not in ana.get(f"{url}/members").text


def test_staying_anonymous_is_offered_where_it_means_something(trio: dict[str, Any], db: Session) -> None:
    two = h.make_blend(db, trio["ana"], name="Two")
    url = f"{BLENDS}/{two.id}"
    token = ok(trio["api"]["ana"].post(f"{url}/invitations", json={"max_uses": 5}), 201)["token"]
    offer = ok(trio["api"]["dan"].get(f"{BLENDS}/invitations/{token}"))["consent"]["anonymity"]
    assert not offer["offered"] and "3 people" in offer["message"]
    h.join(db, two, trio["ben"])
    offer = ok(trio["api"]["dan"].get(f"{BLENDS}/invitations/{token}"))["consent"]["anonymity"]
    assert offer["offered"] and "small group" in offer["message"]


def test_the_preview_while_there_is_nothing(trio: dict[str, Any], db: Session) -> None:
    dan = trio["api"]["dan"]
    assert ok(dan.post(PREVIEW, json={"choices": choices()}))["status"] == "none"
    jobs.create(db, "profile", user_id=trio["dan"].id, job_key=f"profile:{trio['dan'].id}", enqueue=False)
    db.commit()
    assert ok(dan.post(PREVIEW, json={"choices": choices()}))["status"] == "building"
    nothing = ok(dan.post(PREVIEW, json={"choices": choices(artists=False, tracks=False, genres=False)}))
    assert nothing["status"] == "nothing_shared" and set(nothing) == {"status", "message"}
    error(dan.post(PREVIEW, json={"choices": {"sharing": {"artists": True}, "anonymous": False}}), 422)


@pytest.fixture
def known(trio: dict[str, Any], db: Session) -> dict[str, Any]:
    """Dan's taste is known: two songs, an album, an artist, a genre, an old favorite and something disliked."""
    ida = h.make_artist(db, "Ida")
    rock = h.genre(db, "Space Rock")
    one = h.song(db, "One", artist=ida, album="First")
    old = h.song(db, "Old one", artist=ida, explicit=True)
    bad = h.song(db, "Bad one", artist="Zed")
    profile = h.make_profile(
        tracks={one: 0.9, old: 0.7}, artists={ida: 1.0}, genres={rock: 1.0}, decades={"1990s": 1.0},
        languages={"en": 1.0}, moods={"calm": 1.0}, forgotten=[old], dislikes=[bad], likes=[ida], plays=400,
        explicit="any",
    )  # fmt: skip
    h.store_profile(db, trio["dan"], profile)
    return {**trio, "profile": profile, "one": one, "old": old}


def test_the_preview_shows_what_the_switches_leave(known: dict[str, Any], db: Session) -> None:
    dan = known["api"]["dan"]

    def look(**changes: Any) -> dict[str, Any]:
        body: dict[str, Any] = ok(dan.post(PREVIEW, json={"choices": choices(**changes)}))
        assert body["status"] == "ready"
        return body

    full = look()
    assert full["name"] == "Dan" and full["enough"] and not full["stale"]
    assert [a["name"] for a in full["artists"]] == ["Ida"]
    assert [t["title"] for t in full["tracks"]] == ["One", "Old one"] and full["tracks"][0]["artist"] == "Ida"
    assert [g["name"] for g in full["genres"]] == ["Space Rock"] and full["decades"] == ["1990s"]
    assert full["languages"] == ["en"] and [m["id"] for m in full["moods"]] == ["calm"]
    assert [t["title"] for t in full["forgotten"]] == ["Old one"] and full["explicit"] == "any"
    assert full["dislikes"] == {"tracks": 1, "albums": 0, "artists": 0, "genres": 0}
    assert full["statistics"]["plays"] == 400 and full["history"]["from"] < full["history"]["to"]

    assert look(artists=False)["artists"] == []
    without = look(tracks=False)
    assert without["tracks"] == without["albums"] == without["forgotten"] == []
    without = look(genres=False)
    assert without["genres"] == without["decades"] == without["languages"] == without["moods"] == []
    without = look(history=False)
    assert without["history"] is None and without["tracks"] == [] and without["forgotten"] == []
    assert look(historical=False)["forgotten"] == []
    assert look(statistics=False)["statistics"] is None
    assert look(explicit_preference=False)["explicit"] is None
    assert look(attribution=False)["name"] is None and look(anonymous=True)["name"] is None


def test_the_preview_is_what_the_blend_gets(known: dict[str, Any], db: Session) -> None:
    """The same choices in a Blend let out exactly the tracks the preview listed."""
    for changes in ({}, {"tracks": False}, {"history": False}, {"historical": False}):
        shown = ok(known["api"]["dan"].post(PREVIEW, json={"choices": choices(**changes)}))
        other = h.make_blend(db, known["dan"], sharing=changes)
        got = taste.for_blend(db, other, purpose="generation")
        seen = got[h.member(db, other, known["dan"]).id].profile
        assert [t["key"] for t in shown["tracks"]] == [a.key for a in seen.affinities]


def test_the_preview_of_only_some_listening(known: dict[str, Any], db: Session, calls: p.Calls) -> None:
    """From a day on, or with private sessions: only a profile that was made that way is shown, never a fuller one."""
    dan, day = known["api"]["dan"], utcnow().date()
    assert profile.own(db, known["dan"]) is not None  # (Dan's own profile is there, and fuller)
    later = {"choices": choices(history_from=day.isoformat())}
    private = {"choices": choices(private_sessions=True)}
    assert ok(dan.post(PREVIEW, json=later))["status"] == "none"
    assert ok(dan.post(PREVIEW, json=private))["status"] == "none"
    h.store_profile(db, known["dan"], h.make_profile(tracks={known["one"]: 0.2}, plays=3), since=day)
    body = ok(dan.post(PREVIEW, json=later))
    assert [t["title"] for t in body["tracks"]] == ["One"] and not body["enough"]
    assert [w["code"] for w in body["warnings"]] == ["limited_history"]


def test_the_preview_before_the_first_blend(trio: dict[str, Any], db: Session, calls: p.Calls) -> None:
    """Nothing is stored for a Blend yet, but the person had their own taste worked out for themselves."""
    one = h.song(db, "One")
    h.store_profile(db, trio["dan"], h.make_profile(tracks={one: 0.9}, plays=100))  # (his own, for himself)
    body = ok(trio["api"]["dan"].post(PREVIEW, json={"choices": choices()}))
    assert body["status"] == "ready" and [t["title"] for t in body["tracks"]] == ["One"]
    body = ok(trio["api"]["dan"].post(PREVIEW, json={"choices": choices(tracks=False)}))
    assert body["tracks"] == []


def test_the_preview_follows_library_restrictions(known: dict[str, Any], db: Session) -> None:
    known["dan"].restrictions = {"hide_explicit": True}
    db.commit()
    body = ok(known["api"]["dan"].post(PREVIEW, json={"choices": choices()}))
    assert [t["title"] for t in body["tracks"]] == ["One"] and body["forgotten"] == []


# --- My privacy ---------------------------------------------------------------------------------------------------------


def test_my_privacy(trio: dict[str, Any], db: Session) -> None:
    ben, url = trio["api"]["ben"], f"{trio['url']}/privacy"
    body = ok(ben.get(url))
    assert body["sharing"] == registry.SWITCH_DEFAULTS and not body["anonymous"] and body["in_use"]
    assert body["role"] == "participant" and not body["consent_outdated"] and body["consented_at"]
    assert body["consent"]["suggested"]["sharing"] == body["sharing"]  # starts from what they share now
    assert [r["version"] for r in body["records"]] == [1] and body["records"][0]["withdrawn_at"] is None
    day = utcnow().date().isoformat()
    changed = ok(_put(trio, "ben", history=False, anonymous=True, history_from=day))
    assert changed["sharing"]["history"] is False and changed["anonymous"]
    assert changed["history_from"] == day
    assert [r["withdrawn_at"] is None for r in changed["records"]] == [True, False]
    assert changed["records"][0]["sharing"]["history"] is False and changed["records"][0]["anonymous"]
    for who in ("ana", "dan"):  # each person has their own, and nobody anybody else's
        assert "history_from" not in trio["api"][who].get(f"{trio['url']}/members").text
    error(trio["api"]["dan"].get(url), 404)
    error(trio["admin"].get(url), 404)
    error(trio["admin"].put(url, json={**choices(), "consent_version": 1}), 404)
    error(ben.put(url, json=choices()), 422)
    error(ben.put(url, json={**choices(), "consent_version": 1, "user_id": str(trio["ana"].id)}), 422)


def test_others_learn_only_that_something_changed(trio: dict[str, Any], db: Session) -> None:
    ana, url = trio["api"]["ana"], trio["url"]
    before = ana.get(f"{url}/members").text
    with h.recorded_signals() as seen:
        ok(_put(trio, "ben", history=False, statistics=False))
    assert seen.names == ["consent_changed"]
    sent = seen.of("consent_changed")[0]
    assert set(sent.lowered) == {"history", "statistics"} and sent.raised == ()
    blend = trio["blend"]
    db.refresh(blend)
    assert blend.dirty_reasons == ["rules"]  # the same as for a change of the rules
    assert ana.get(f"{url}/members").text == before
    body = ana.get(url).text
    assert "consent_changed" not in body and "lowered" not in body
    assert db.scalar(select(func.count()).where(AuditLog.action.like("blend.%"))) == 0


def test_sharing_less_takes_back_what_was_stored(trio: dict[str, Any], db: Session, calls: p.Calls) -> None:
    """Scores and influence worked out from more than Ben shares now go at once; the others' stay."""
    blend, one = trio["blend"], h.song(db, "One")
    ana, ben, cleo = (h.member(db, blend, trio[n]) for n in ("ana", "ben", "cleo"))
    ben_id = ben.id
    p.everything_of(db, blend, ben, ana, one)
    low, high = sorted((ana.id, cleo.id))
    db.add(BlendCompatibility(blend_id=blend.id, member_a=low, member_b=high, day=date(2026, 5, 1), score=50))
    db.commit()
    h.store_profile(db, trio["ben"], h.make_profile(), with_private=True)

    ok(_put(trio, "ben", explicit_preference=False))  # says nothing about what was worked out
    assert {"scores", "influence"} <= set(p.left_of(db, ben_id))
    ok(_put(trio, "ben", history=False))
    left = p.left_of(db, ben_id)
    assert not {"scores", "influence"} & set(left)
    assert set(left) == {
        "feedback",
        "notes",
        "exclusions",
        "pending",
        "challenge_plays",
        "added",
        "pinned",
        "decided",
    }  # fmt: skip - what they said and did themselves is still theirs
    assert db.scalars(select(BlendCompatibility.score).order_by(BlendCompatibility.score)).all() == [50, 68]
    assert calls.dropped[-1] == trio["ben"].id
    profiles = select(func.count()).where(BlendTasteProfile.user_id == trio["ben"].id)
    assert db.scalar(profiles) == 0  # the one with private sessions isn't read by any Blend
    # and later days take back the same
    _scores(db, blend, ben, ana, date(2026, 5, 2))
    ok(_put(trio, "ben", history=False, history_from=utcnow().date().isoformat()))
    assert not {"scores", "influence"} & set(p.left_of(db, ben_id))


def test_which_switches_take_stored_numbers_back(trio: dict[str, Any], db: Session) -> None:
    """Every switch, turned off alone: what was worked out from listening goes, unless the switch isn't about that."""
    blend = trio["blend"]
    ana, ben = h.member(db, blend, trio["ana"]), h.member(db, blend, trio["ben"])
    all_on = dict.fromkeys(registry.SWITCHES, True)
    keeps = {
        "attribution",
        "explicit_preference",
        "modules",
    }  # a name, a version preference, who else may read
    for switch in registry.SWITCHES:
        ok(_put(trio, "ben", **all_on))
        db.execute(delete(BlendCompatibility))
        db.execute(delete(BlendInfluence))
        _scores(db, blend, ben, ana, date(2026, 5, 1))
        ok(_put(trio, "ben", **{**all_on, switch: False}))
        db.expire_all()
        left = {"scores", "influence"} & set(p.left_of(db, ben.id))
        assert left == ({"scores", "influence"} if switch in keeps else set()), switch


def test_a_blend_of_two_has_no_score_of_its_own(trio: dict[str, Any], db: Session) -> None:
    """With two people the Blend's score is theirs together, so it goes with the pair's."""
    two = h.make_blend(db, trio["ana"], trio["ben"], name="Two")
    p.everything_of(
        db, two, h.member(db, two, trio["ben"]), h.member(db, two, trio["ana"]), h.song(db, "One")
    )
    body = {**choices(compatibility=False), "consent_version": 1}
    ok(trio["api"]["ben"].put(f"{BLENDS}/{two.id}/privacy", json=body))
    assert db.scalar(select(func.count()).where(BlendCompatibility.blend_id == two.id)) == 0


def test_a_switch_hides_what_the_playlist_already_says(trio: dict[str, Any], db: Session) -> None:
    """The reasons of a playlist made before are written from what people share now."""
    blend = trio["blend"]
    ben, cleo = h.member(db, blend, trio["ben"]), h.member(db, blend, trio["cleo"])
    songs = [h.song(db, title) for title in ("Fav", "Lately", "Old", "Like", "Added", "Both")]
    h.snapshot(db, blend, [
        h.entry(songs[0], "member_favorite", members=[ben]),
        h.entry(songs[1], "recently_enjoyed", members=[ben]),
        h.entry(songs[2], "forgotten_favorite", members=[ben]),
        h.entry(songs[3], "similar_artist", members=[ben]),
        h.entry(songs[4], "curated", members=[ben], section="curated"),
        h.entry(songs[5], "shared_favorite", members=[ben, cleo]),
    ])  # fmt: skip
    texts = [r["text"] for r in _shown(db, blend, trio["ana"])]
    assert all("Ben" in text for text in texts), texts
    untold = {"code": "shared", "text": "Picked from what this Blend shares", "people": []}

    ok(_put(trio, "ben", historical=False))
    told = _shown(db, blend, trio["ana"])
    assert told[2] == untold and "Ben" in told[1]["text"] and "Ben" in told[0]["text"]
    ok(_put(trio, "ben", history=False))
    told = _shown(db, blend, trio["ana"])
    assert told[1] == told[2] == untold and "Ben" in told[0]["text"]
    ok(_put(trio, "ben", tracks=False, artists=False))
    told = _shown(db, blend, trio["ana"])
    assert told[0] == told[1] == told[2] == told[3] == untold
    assert "Ben" in told[4]["text"]  # added by hand, on purpose
    assert "Ben" not in str(told[5]) and "Cleo" in told[5]["text"]
    ok(_put(trio, "ben", attribution=False))
    for viewer in ("ana", "cleo"):
        told = _shown(db, blend, trio[viewer])
        assert "Ben" not in str(told) and str(ben.id) not in str(told)
        assert told[4]["text"] == "Added by a participant"
    ok(_put(trio, "ben", anonymous=True))
    assert "Ben" not in str(_shown(db, blend, trio["ana"]))
    assert "you" in _shown(db, blend, trio["ben"])[4]["text"]  # they still see their own
    ok(_put(trio, "ben"))
    assert [r["text"] for r in _shown(db, blend, trio["ana"])] == texts


def test_a_note_loses_its_name(trio: dict[str, Any], db: Session) -> None:
    """What is written beside things (notes, suggestions, influence) goes through ``naming.attribution``."""
    blend, one = trio["blend"], h.song(db, "One")
    ben = h.member(db, blend, trio["ben"])
    db.add(
        BlendNote(blend_id=blend.id, member_id=ben.id, recording_key=f"t:{one.id}", text="Our first dance")
    )
    db.commit()
    note = db.scalars(select(BlendNote)).one()

    def by(viewer: str) -> dict[str, Any]:
        db.expire_all()
        found = naming.attribution(naming.people(db, blend, trio[viewer]), note.member_id)
        assert found is not None
        return found

    assert by("ana")["name"] == "Ben"
    unnamed = {"member_id": None, "name": "A participant", "color": None, "you": False}
    ok(_put(trio, "ben", attribution=False))
    assert by("ana") == unnamed and by("ben")["name"] == "You"
    ok(_put(trio, "ben", anonymous=True))
    assert by("ana") == unnamed
    ok(_put(trio, "ben"))
    assert by("ana")["name"] == "Ben"


def test_what_the_blend_may_use_follows_at_once(trio: dict[str, Any], db: Session) -> None:
    """Without anything being built or made again in between."""
    blend, one = trio["blend"], h.song(db, "One", artist="Ida")
    h.store_profile(db, trio["ben"], h.make_profile(tracks={one: 0.9}, artists={one.display_artists[0]: 1.0}))
    ben = h.member(db, blend, trio["ben"]).id
    assert taste.for_blend(db, blend, purpose="generation")[ben].profile.affinities
    ok(_put(trio, "ben", tracks=False))
    db.expire_all()
    got = taste.for_blend(db, blend, purpose="generation")[ben].profile
    assert not got.affinities and got.windows["now"].of("artists")
    ok(_put(trio, "ben", compatibility=False))
    db.expire_all()
    assert ben not in taste.for_blend(db, blend, purpose="compatibility")
    ok(_put(trio, "ben", artists=False, tracks=False, genres=False))
    db.expire_all()
    assert ben not in taste.for_blend(db, blend, purpose="generation")
    assert not ok(trio["api"]["ben"].get(f"{trio['url']}/privacy"))["in_use"]


def test_when_the_blend_asks_for_more(trio: dict[str, Any], db: Session) -> None:
    """Nobody shares more by itself. Sharing less works without looking again; sharing more needs it."""
    ana, ben, url = trio["api"]["ana"], trio["api"]["ben"], trio["url"]
    ok(ana.patch(url, json={"settings": {"sharing_request": {"private_sessions": True, "modules": True}}}))
    mine = ok(ben.get(f"{url}/privacy"))
    assert mine["consent_outdated"] and mine["sharing"] == registry.SWITCH_DEFAULTS and mine["in_use"]
    assert mine["consent"]["consent_version"] == 2
    assert {s["id"] for s in mine["consent"]["switches"] if s["requested"] and not s["suggested"]} == {
        "private_sessions", "modules"}  # fmt: skip
    error(_put(trio, "ben", version=1, modules=True), 409, "blend_consent_required")
    assert ok(ben.get(f"{url}/privacy"))["sharing"]["modules"] is False
    less = ok(_put(trio, "ben", version=1, history=False))
    assert not less["sharing"]["history"] and less["consent_outdated"]
    assert less["records"][0]["version"] == 1  # what they agreed to, not what the Blend asks for now
    found = error(_put(trio, "ben", version=1), 409, "blend_consent_required")  # back on is more
    assert found["details"] == {"consent_version": 2}
    seen = ok(_put(trio, "ben", version=2, modules=True))
    assert not seen["consent_outdated"] and seen["sharing"]["modules"] and seen["records"][0]["version"] == 2


def test_naming_oneself_again_is_sharing_more() -> None:
    quiet = consent.Choices(anonymous=True, history_from=date(2026, 5, 1))
    assert consent.shares_more(quiet, consent.Choices(anonymous=False, history_from=date(2026, 5, 1)))
    assert consent.shares_more(quiet, consent.Choices(anonymous=True))
    assert consent.shares_more(quiet, consent.Choices(anonymous=True, history_from=date(2026, 4, 1)))
    assert not consent.shares_more(quiet, consent.Choices(anonymous=True, history_from=date(2026, 6, 1)))
    assert consent.shares_less(quiet, consent.Choices(anonymous=True, history_from=date(2026, 6, 1)))
    assert not consent.shares_less(quiet, consent.Choices(anonymous=False, history_from=date(2026, 5, 1)))


# --- accounts that go ---------------------------------------------------------------------------------------------------


def _delete_account(world: dict[str, Any], who: str) -> None:
    recent_database_point()  # Sonara Vault wants one before an account goes
    ok(world["admin"].delete(f"{API}/users/{world[who].id}"), 204)


def test_deleting_an_account(trio: dict[str, Any], db: Session, calls: p.Calls) -> None:
    """Ben's votes, notes and scores go with the account; tracks stay without a name. Works while Blend is off."""
    blend, one = trio["blend"], h.song(db, "One")
    ben_id, ben = trio["ben"].id, h.member(db, blend, trio["ben"])
    member_id = ben.id
    p.everything_of(db, blend, ben, h.member(db, blend, trio["ana"]), one)
    h.store_profile(db, trio["ben"])
    h.snapshot(db, blend, [h.entry(one, "curated", members=[ben], section="curated")])
    h.set_settings(db, enabled=False)
    with h.recorded_signals() as seen:
        _delete_account(trio, "ben")
    assert seen.names == ["member_left"] and seen.of("member_left")[0].participants == 2
    h.set_settings(db, enabled=True)
    assert set(p.left_of(db, member_id)) == {"added", "pinned", "decided"}
    db.expire_all()
    assert db.get(User, ben_id) is None
    row = db.get(BlendMember, member_id)
    assert row is not None and row.status == "left" and row.user_id is None and not row.sharing
    for table in (BlendTasteProfile, BlendConsent):
        assert db.scalar(select(func.count()).where(table.user_id == ben_id)) == 0
    assert _shown(db, blend, trio["ana"])[0]["text"] == "Added by a former participant"
    assert db.scalar(select(func.count()).where(BlendJob.kind == "member_cleanup")) == 1
    assert "leave" in blend.dirty_reasons


def test_deleting_the_owner_passes_the_blend_on(trio: dict[str, Any], db: Session) -> None:
    blend = trio["blend"]
    h.member(db, blend, trio["cleo"]).role = "administrator"
    alone = h.make_blend(db, trio["ana"], name="Alone")
    alone_id = alone.id
    with h.recorded_signals() as seen:
        _delete_account(trio, "ana")
    assert h.member(db, blend, trio["cleo"]).role == "owner"  # an administrator before a participant
    changed = seen.of("owner_changed")
    assert len(changed) == 1 and changed[0].reason == "account"
    db.expire_all()
    assert db.get(Blend, alone_id) is None
    owners = select(func.count()).where(
        BlendMember.blend_id == blend.id, BlendMember.role == "owner", BlendMember.status == "active"
    )
    assert db.scalar(owners) == 1
    assert ok(trio["api"]["cleo"].get(trio["url"]))["access"]["delete"]


def test_a_blend_goes_when_nobody_can_run_it(trio: dict[str, Any], db: Session) -> None:
    kid = h.make_user(db, "kid", role="restricted")
    family = h.make_blend(db, trio["dan"], kid, type_="family", name="Family")
    family_id = family.id
    _delete_account(trio, "dan")
    db.expire_all()
    assert db.get(Blend, family_id) is None
    record = db.scalars(select(BlendConsent).where(BlendConsent.user_id == kid.id)).one()
    assert record.withdrawn_at is not None and record.blend_name == "Family"


def test_a_turned_off_account_isnt_read(trio: dict[str, Any], db: Session) -> None:
    blend = trio["blend"]
    h.store_profile(db, trio["ben"])
    ben = h.member(db, blend, trio["ben"]).id
    assert ben in taste.for_blend(db, blend, purpose="generation")
    ok(trio["admin"].patch(f"{API}/users/{trio['ben'].id}", json={"is_active": False}))
    db.expire_all()
    assert ben not in taste.for_blend(db, blend, purpose="generation")
    assert h.member(db, blend, trio["ben"]).sharing["history"]  # their choices wait for them


def test_purged_demo_guests_leave_their_blends(trio: dict[str, Any], db: Session) -> None:
    """They can't join one; should one be in a Blend all the same, it leaves like anybody."""
    guest = h.make_user(db, "guest-1")
    guest.kind = demo.GUEST_KIND
    owned = h.make_blend(db, trio["dan"], name="Owned")
    h.member(db, owned, trio["dan"]).user_id = guest.id
    inside = h.join(db, trio["blend"], guest).id
    h.join(db, owned, trio["dan"])
    db.add(BlendFeedback(blend_id=trio["blend"].id, member_id=inside, aspect="veto", value="veto",
                         recording_key="t:x", title="X"))  # fmt: skip
    db.commit()
    assert demo.purge(db) == 1  # demo mode is off: every guest goes
    db.commit()
    db.expire_all()
    row = db.get(BlendMember, inside)
    assert row is not None and row.status == "left" and p.left_of(db, inside) == {}
    assert h.member(db, owned, trio["dan"]).role == "owner"


def test_every_way_out_is_announced(trio: dict[str, Any], db: Session) -> None:
    """Other areas delete what they stored about someone (recaps, challenges, reconstructions) when they hear
    ``member_left`` or ``member_removed``. By then the row leads to nobody, whichever way the person went."""
    api, url, blend = trio["api"], trio["url"], trio["blend"]
    people = {n: h.make_user(db, n) for n in ("eve", "fay", "gus")}
    ids = {n: h.join(db, blend, u).id for n, u in people.items()}
    ids |= {n: h.member(db, blend, trio[n]).id for n in ("ana", "ben", "cleo")}
    people["gus"].kind = demo.GUEST_KIND
    db.commit()
    seen_as: list[tuple[str, uuid.UUID, str, uuid.UUID | None]] = []

    def hear(db: Session, blend: Blend, data: Any) -> None:
        row = db.get(BlendMember, data.member_id, populate_existing=True)
        assert row is not None
        seen_as.append((type(data).__name__, data.member_id, row.status, row.user_id))

    signals.on("member_left", "member_removed", order=200)(hear)

    def heard(who: str, name: str = "MemberLeft", status: str = "left") -> None:
        assert seen_as == [(name, ids[who], status, None)], who
        seen_as.clear()

    ok(api["ben"].post(f"{url}/leave"), 204)
    heard("ben")
    ok(api["ana"].delete(f"{url}/members/{ids['cleo']}"), 204)
    heard("cleo", "MemberRemoved", "removed")
    assert demo.purge(db) == 1
    db.commit()
    heard("gus")
    _delete_account(trio, "ana")  # the owner: Eve takes over
    heard("ana")
    assert h.member(db, blend, people["eve"]).role == "owner"
    # an owner whose account went without any of this, as after a restore
    db.execute(update(BlendMember).where(BlendMember.id == ids["eve"]).values(user_id=None))
    db.execute(update(Blend).values(dirty_since=None, dirty_reasons=[]))
    db.commit()
    assert tick.run(only="blends.ownerless") == {"blends.ownerless": 1}
    heard("eve")
    assert h.member(db, blend, people["fay"]).role == "owner"
    db.refresh(blend)
    assert blend.dirty_reasons == ["leave"]  # what the playlist took from Eve goes as well


def test_every_change_of_choices_is_announced(trio: dict[str, Any], db: Session) -> None:
    """``consent_changed`` is also sent for what isn't a switch, and becoming a viewer is ``role_changed``: those take
    things back too."""
    ben, today = h.member(db, trio["blend"], trio["ben"]).id, utcnow().date().isoformat()
    for changes in ({"anonymous": True}, {"history_from": today}, {"attribution": False}, {}):
        with h.recorded_signals() as seen:
            ok(_put(trio, "ben", **changes))
        assert [s.member_id for s in seen.of("consent_changed")] == [ben], changes
    with h.recorded_signals() as seen:
        ok(trio["api"]["ana"].patch(f"{trio['url']}/members/{ben}", json={"role": "viewer"}))
    assert [(s.member_id, s.before, s.after) for s in seen.of("role_changed")] == [
        (ben, "participant", "viewer")
    ]


# --- deleted history ------------------------------------------------------------------------------------------------------


def _scores(db: Session, blend: Blend, a: BlendMember, b: BlendMember, *days: date) -> None:
    low, high = sorted((a.id, b.id))
    for day in days:
        db.add(BlendCompatibility(blend_id=blend.id, member_a=low, member_b=high, day=day, score=60))
        db.add(BlendCompatibility(blend_id=blend.id, day=day, score=61))
        db.add(BlendInfluence(
            blend_id=blend.id, listener_id=a.id, introducer_ids=[b.id], kind="first_play", certainty="confirmed",
            subject_key=f"s{day}", occurred_on=day, recording_key=f"t:{uuid.uuid4()}", title="X",
        ))  # fmt: skip
    db.commit()


def test_deleting_history_takes_what_blends_made_of_it(
    trio: dict[str, Any], db: Session, calls: p.Calls
) -> None:
    blend, one = trio["blend"], h.song(db, "One")
    ana, ben = h.member(db, blend, trio["ana"]), h.member(db, blend, trio["ben"])
    today = utcnow().date()
    old, new = today - timedelta(days=100), today - timedelta(days=5)
    _scores(db, blend, ben, ana, old, new)
    h.plays(db, trio["ben"], one, 3, days_ago=3)
    h.store_profile(db, trio["ben"])
    h.store_profile(db, trio["ana"])
    since = datetime.combine(today - timedelta(days=30), datetime.min.time(), tzinfo=UTC)
    sent = {"since": since.isoformat()}
    ok(trio["api"]["ben"].delete(f"{API}/me/history", params=sent), 204)
    pairs = select(BlendCompatibility.day).where(BlendCompatibility.member_a.is_not(None))
    assert db.scalars(pairs).all() == [old]
    assert db.scalars(select(BlendInfluence.occurred_on)).all() == [old]
    profiles = select(BlendTasteProfile.user_id)
    assert db.scalars(profiles).all() == [trio["ana"].id]  # gone, not marked stale: it would still say it
    assert calls.ensured == [trio["ben"].id]  # made again from what is left
    db.refresh(blend)
    assert blend.dirty_reasons == ["rules"]
    ok(trio["api"]["ben"].delete(f"{API}/me/history"), 204)
    assert db.scalars(pairs).all() == [] and db.scalars(select(BlendInfluence.id)).all() == []
    # the Blend's own scores are of three people
    assert db.scalar(select(func.count()).select_from(BlendCompatibility)) == 2


def test_deleting_history_without_a_blend(trio: dict[str, Any], db: Session, calls: p.Calls) -> None:
    h.store_profile(db, trio["dan"])
    ok(trio["api"]["dan"].delete(f"{API}/me/history"), 204)
    assert db.scalar(select(BlendTasteProfile.id)) is None and calls.ensured == []


@pytest.mark.usefixtures("journal", "vault_dir")
def test_vault_applies_both_again_after_a_restore(trio: dict[str, Any], db: Session) -> None:
    """An older point brings an account and deleted plays back: what Blends had from them goes again as well."""
    blend, one = trio["blend"], h.song(db, "One")
    ana, ben, cleo = (h.member(db, blend, trio[n]) for n in ("ana", "ben", "cleo"))
    ben_id, member_id = trio["ben"].id, ben.id
    point = utcnow()
    h.plays(db, trio["cleo"], one, 2)
    deletions.user_deleted(db, trio["ben"], actor_id=trio["ana"].id)
    deletions.history_deleted(db, trio["cleo"], since=None, actor_id=trio["cleo"].id)
    db.commit()
    p.everything_of(db, blend, ben, ana, one)
    _scores(db, blend, cleo, ana, utcnow().date())
    h.store_profile(db, trio["cleo"])
    # the plays are from before the deletion
    for event in db.scalars(select(ListeningEvent)):
        event.created_at = point
    db.commit()
    result = deletions.reapply(db, since=point - timedelta(minutes=1))
    db.commit()
    assert result["applied"] == {"user": 1, "listening_history": 1}, result
    db.expire_all()
    assert db.get(User, ben_id) is None and set(p.left_of(db, member_id)) == {"added", "pinned", "decided"}
    row = db.get(BlendMember, member_id)
    assert row is not None and row.status == "left"
    assert db.scalar(select(BlendTasteProfile.id)) is None
    assert db.scalar(select(func.count()).where(BlendCompatibility.member_a.is_not(None))) == 0


# --- the export ---------------------------------------------------------------------------------------------------------


def test_the_export_has_ones_own_blends(trio: dict[str, Any], db: Session) -> None:
    """Everything of Ben's, also what others aren't told (an anonymous veto), and nothing of anybody else."""
    blend, one = trio["blend"], h.song(db, "One", artist="Ida")
    ben, ana = h.member(db, blend, trio["ben"]), h.member(db, blend, trio["ana"])
    p.everything_of(db, blend, ben, ana, one)
    db.add(BlendFeedback(blend_id=blend.id, member_id=ana.id, aspect="reaction", value="love", title="Hers",
                         recording_key="t:y"))  # fmt: skip
    db.commit()
    h.store_profile(db, trio["ben"], h.make_profile(tracks={one: 0.5}))
    h.store_profile(db, trio["ana"])
    past = h.make_blend(db, trio["ana"], trio["ben"], name="Past one")
    h.leave(db, past, trio["ben"])
    ok(_put(trio, "ben", history=False))
    other = h.make_blend(db, trio["dan"], name="Asked")
    sent = {"user_id": str(trio["ben"].id), "message": "Join us"}
    ok(trio["api"]["dan"].post(f"{BLENDS}/{other.id}/invitations", json=sent), 201)

    raw = trio["api"]["ben"].get(f"{API}/me/export")
    assert raw.status_code == 200, raw.text
    data = json.loads(raw.text)["blends"]
    assert set(data) == {"blends", "consents", "invitations", "taste"}
    [mine] = data["blends"]
    assert (mine["name"], mine["role"], mine["sharing"]["history"]) == ("Road trip", "participant", False)
    assert {(v["aspect"], v["anonymous"], v["title"]) for v in mine["votes"]} == {
        ("veto", True, "One"),
        ("reaction", False, "One"),
    }
    assert mine["notes"][0]["text"] == "Our first dance" and len(mine["suggestions"]) == 2
    assert mine["exclusions"][0]["label"] == "Loud Band" and len(mine["added_tracks"]) == 2
    assert mine["challenges"] == [{**mine["challenges"][0], "score": 3, "of": 5}]
    assert [c["blend"] for c in data["consents"]] == ["Road trip", "Past one", "Road trip"]
    assert [c["withdrawn_at"] is None for c in data["consents"]] == [True, False, False]
    assert [(i["blend"], i["message"]) for i in data["invitations"]] == [("Asked", "Join us")]
    assert len(data["taste"]) == 1 and data["taste"][0]["data"]
    text = json.dumps(data)
    for name in ("ana", "cleo", "dan"):
        assert str(trio[name].id) not in text and f'"{name}"' not in text.lower()
        if name != "dan":
            assert str(h.member(db, blend, trio[name]).id) not in text
    assert "Hers" not in text and not {"compatibility", "scores"} & set(mine)
    # what was found through the Blend rested on Ben's listening, which he doesn't share anymore
    assert mine["influence"] == {"found": [], "found_through_you": {"confirmed": 0, "inferred": 0}}
    assert (mine["recaps"], mine["module_statistics"]) == ([], [])
    nobody = json.loads(trio["api"]["cleo"].get(f"{API}/me/export").text)["blends"]
    assert len(nobody["blends"]) == 1 and nobody["blends"][0]["votes"] == [] and nobody["taste"] == []


def test_the_export_has_what_was_found_about_one(trio: dict[str, Any], db: Session) -> None:
    """What Ben found through the Blend (not who it came from), how much others found through him, his own part of its
    recaps and what extensions said about him; nothing of Ana's or Cleo's, not even who liked a track with him."""
    blend, one, two = trio["blend"], h.song(db, "One", artist="Ida"), h.song(db, "Two", artist="Ida")
    ana, ben, cleo = (h.member(db, blend, trio[n]) for n in ("ana", "ben", "cleo"))
    day, what = (
        date(2026, 5, 1),
        {"blend_id": blend.id, "certainty": "confirmed", "occurred_on": date(2026, 5, 1)},
    )

    def on(track: Any) -> dict[str, Any]:
        return {
            "recording_key": f"t:{track.id}",
            "track_id": track.id,
            "title": track.title,
            "subject_key": str(track.id),
        }

    db.add_all([
        BlendInfluence(listener_id=ben.id, introducer_ids=[ana.id], kind="first_play", evidence={"plays": 3}, **on(one),
                       **what),
        BlendInfluence(listener_id=ana.id, introducer_ids=[ben.id], kind="liked", **on(two), **what),
        BlendInfluence(listener_id=cleo.id, introducer_ids=[ana.id], kind="liked", **on(two), **what),
    ])  # fmt: skip
    me, her = str(ben.id), str(ana.id)
    db.add(BlendRecap(
        blend_id=blend.id, kind="month", period_key="2026-05", finalized=True, generated_at=utcnow(),
        data={"version": 1, "members": {me: {"plays": 5, "listened_ms": 900_000, "tracks": {str(one.id): 5}},
                                        her: {"plays": 7, "listened_ms": 1_400_000, "tracks": {str(two.id): 7}}},
              "contributed": {me: {"tracks": 2, "added": 1}, her: {"tracks": 4, "added": 0}},
              "likes": {str(one.id): [me, her], str(two.id): [her, str(cleo.id)]},
              "forgotten": [{"track": str(two.id), "members": [her, str(cleo.id)], "plays": 9, "last_on": "2026-03-01"}],
              "tracks": {}, "discovered": [], "brought": {}, "shown": 2},
    ))  # fmt: skip
    about = told.note([ana, ben])
    cards = [{"label": "Night owl", "value": "yes", "detail": None, "member": me},
             {"label": "Night owl", "value": "no", "detail": None, "member": her},
             {"label": "Together", "value": "12 h", "detail": None, "member": None}]  # fmt: skip
    ledger.put(db, blend.id, module_cards.KIND, data={"as_of": "2026-05-02T00:00:00Z", "answers": [
        {"module_id": "blender", "key": "cards", "warning": None, "about": about, "cards": cards}]})  # fmt: skip
    db.commit()

    mine = json.loads(trio["api"]["ben"].get(f"{API}/me/export").text)["blends"]["blends"][0]
    assert mine["influence"] == {
        "found": [{"kind": "first_play", "certainty": "confirmed", "day": day.isoformat(), "evidence": {"plays": 3},
                   "recording": {"recording_key": f"t:{one.id}", "title": "One", "artist": None, "album": None}}],
        "found_through_you": {"confirmed": 1, "inferred": 0},  # Ana liked Two, which came from him
    }  # fmt: skip
    [recap] = mine["recaps"]
    assert (recap["plays"], recap["listened_ms"], recap["contributed"]) == (
        5,
        900_000,
        {"tracks": 2, "added": 1},
    )
    assert [(t["title"], t["plays"]) for t in recap["tracks"]] == [("One", 5)]
    assert ([t["title"] for t in recap["liked"]], recap["forgotten"]) == (["One"], [])
    assert mine["module_statistics"] == [{"module_id": "blender", "key": "cards", "as_of": "2026-05-02T00:00:00Z",
                                          "cards": [{"label": "Night owl", "value": "yes", "detail": None}]}]  # fmt: skip
    text = json.dumps(mine)
    assert her not in text and str(cleo.id) not in text and "1400000" not in text and '"no"' not in text
    assert "12 h" not in text  # about everyone, not about him
    # once he doesn't share his numbers, the recaps show nothing of him, and neither does the export
    ok(_put(trio, "ben", statistics=False))
    mine = json.loads(trio["api"]["ben"].get(f"{API}/me/export").text)["blends"]["blends"][0]
    assert (mine["recaps"], mine["influence"]["found"]) == ([], [])


def test_the_export_keeps_hidden_titles_hidden(trio: dict[str, Any], db: Session) -> None:
    """Restrictions that came after the vote: the saved title isn't shown anymore, the vote still is."""
    blend, bad, good = trio["blend"], h.song(db, "Rude one", explicit=True), h.song(db, "Nice one")
    ben = h.member(db, blend, trio["ben"])
    for track in (bad, good):
        db.add(BlendFeedback(blend_id=blend.id, member_id=ben.id, aspect="reaction", value="love",
                             recording_key=f"t:{track.id}", track_id=track.id, title=track.title))  # fmt: skip
    trio["ben"].restrictions = {"hide_explicit": True}
    db.commit()
    body = json.loads(trio["api"]["ben"].get(f"{API}/me/export").text)["blends"]["blends"][0]
    assert {v["title"] for v in body["votes"]} == {None, "Nice one"} and "Rude" not in json.dumps(body)


# --- nothing outside their consent --------------------------------------------------------------------------------------


def test_an_invited_person_isnt_read(trio: dict[str, Any], db: Session) -> None:
    """Until they join nothing about them reaches the Blend, whatever is stored about them."""
    h.store_profile(db, trio["dan"])
    ok(trio["api"]["ana"].post(f"{trio['url']}/invitations", json={"user_id": str(trio["dan"].id)}), 201)
    got = taste.for_blend(db, trio["blend"], purpose="generation")
    assert trio["dan"].id not in {t.user_id for t in got.values()}
    assert taste.variants_in_use(db, [trio["dan"].id]) == {trio["dan"].id: set()}
    row = db.scalars(select(BlendInvitation)).one()
    assert "Dan" not in trio["api"]["ben"].get(trio["url"]).text and row.accepted_at is None
