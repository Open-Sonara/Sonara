"""Sonara Blend's notifications (decisions §13, spec §57.32): who is told what in which words, once, what each person
chose, quiet hours and digests, and what happens to a text when somebody leaves or takes their name back."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendLedgerEntry, BlendSuggestion, Notification, User
from sonara.services import notifications, webhooks
from sonara.services.blend import access, notify, registry, service, signals, suggestions, tick
from sonara.services.flow.entities import Entities
from tests import blend_automation_helpers as a
from tests import blend_helpers as h
from tests import blend_voting_helpers as v
from tests.helpers import complete_setup, login

pytestmark = pytest.mark.integration

BLENDS = "/api/v1/blends"


@pytest.fixture
def group(db: Session) -> dict[str, Any]:
    """Ana (owner), Ben, Cleo (anonymous), Dora (her account hides explicit music) and Eve (a viewer)."""
    people: dict[str, User] = {n: h.make_user(db, n) for n in ("ana", "ben", "cleo", "eve")}
    people["dora"] = h.make_user(db, "dora", hide_explicit=True)
    blend = h.make_blend(db, people["ana"], people["ben"], name="Road trip")
    h.join(db, blend, people["cleo"], anonymous=True)
    h.join(db, blend, people["dora"])
    h.join(db, blend, people["eve"], role="viewer")
    h.set_settings(db)
    db.execute(Notification.__table__.delete())
    db.commit()
    return {"blend": blend, **people}


def _send(db: Session, blend: Blend, name: str, **data: Any) -> None:
    signals.send(db, blend, name, **data)
    db.commit()


# --- the texts -------------------------------------------------------------------------------------------------------


def test_a_suggestion_in_each_persons_words(db: Session, group: dict[str, Any]) -> None:
    blend, ben = group["blend"], group["ben"]
    track = h.song(db, "One", artist="Ida")
    row = a.suggestion(db, blend, h.member(db, blend, ben), track)
    _send(db, blend, "suggested", suggestion_id=row.id, recording_key=row.recording_key, track_id=track.id,
          member_id=row.member_id, actor_id=ben.id)  # fmt: skip
    (seen,) = a.told(db, group["ana"])
    assert (seen.title, seen.body) == ("New suggestion in “Road trip”", "Ben suggests: “One” by Ida.")
    assert seen.data == {"event": "suggestion", "blend_id": str(blend.id), "suggestion_id": str(row.id),
                         "member_id": str(row.member_id)}  # fmt: skip
    assert "kind" not in seen.data and "One" not in seen.title
    assert not a.told(db, ben)  # they did it
    assert a.told(db, group["cleo"]) and a.told(db, group["eve"])  # anonymous people and viewers are told too


@pytest.mark.parametrize("how", ["anonymous", "attribution", "hide_name"])
def test_nobody_is_named_who_does_not_want_it(db: Session, group: dict[str, Any], how: str) -> None:
    blend = group["blend"]
    if how == "attribution":
        h.share(db, blend, group["ben"], attribution=False)
    who = group["cleo"] if how == "anonymous" else group["ben"]
    row = a.suggestion(db, blend, h.member(db, blend, who), h.song(db, "One"), hide_name=how == "hide_name")
    _send(db, blend, "suggested", suggestion_id=row.id, recording_key=row.recording_key, member_id=row.member_id,
          actor_id=who.id)  # fmt: skip
    for reader in ("ana", "dora", "eve"):
        text = a.words(db, group[reader])
        assert "A participant suggests: “One”" in text
        assert who.display_name not in text and str(row.member_id) not in text and str(who.id) not in text


# What happens through one person (or to them), by the kind of notification it leads to. ``hide``: they leave their name off
# this one thing, where that can be chosen.
Happens = Callable[[Session, Blend, User, bool], None]


def _suggested(db: Session, blend: Blend, who: User, hide: bool) -> None:
    v.suggest(db, blend, who, h.song(db, "One"), hide_name=hide)


def _decided(how: str) -> Happens:
    def happen(db: Session, blend: Blend, who: User, hide: bool) -> None:
        if how in ("by vote", "against", "in time"):
            # nobody decides in time: the host (a suggester who votes has said yes, and that is turned down at the end)
            rule = "host" if how == "in time" else "majority"
            blend.voting = {**blend.voting, "rule": rule, "open_days": 1}
        row = v.suggest(db, blend, who, h.song(db, "One"), hide_name=hide)
        others = [m for m in access.members(db, blend.id, need="vote") if m.user_id != who.id]
        owner = next(m for m in others if m.role == "owner")
        if how == "by hand":
            suggestions.approve(db, blend, row, owner)
        elif how == "turned down":
            suggestions.reject(db, blend, row, owner)
        else:
            for member in others if how != "in time" else ():
                if row.status == "pending":
                    v.say(db, blend, member, row.recording_key, "approve" if how == "by vote" else "reject")
            v.run_tick(db, now=utcnow() + timedelta(days=2) if how == "in time" else None)
        db.commit()
        assert row.status == {"by hand": "approved", "by vote": "approved", "in time": "expired"}.get(
            how, "rejected"
        )

    return happen


def _signal(name: str, **data: Any) -> Happens:
    def happen(db: Session, blend: Blend, who: User, hide: bool) -> None:
        member = h.member(db, blend, who)
        given = {k: member.id if value == "member" else value for k, value in data.items()}
        _send(db, blend, name, actor_id=who.id, **given)

    return happen


def _invites(db: Session, blend: Blend, who: User, hide: bool) -> None:
    fay = h.make_user(db, "fay")
    row = a.invitation(db, blend, fay, h.member(db, blend, who))
    _send(db, blend, "invited", invitation_id=row.id, user_id=fay.id, actor_id=who.id)


def _workflow_says(db: Session, blend: Blend, who: User, hide: bool) -> None:
    notify.send(
        db, blend, "message", subject="x", data={"text": "Hi", "sender_id": h.member(db, blend, who).id}
    )
    db.commit()


def _plays(name: str) -> Happens:
    def happen(db: Session, blend: Blend, who: User, hide: bool) -> None:
        row = a.discovery(db, blend, h.song(db, "One")) if name == "discovery_created" else None
        key = f"t:{h.song(db, 'Two').id}"
        data: dict[str, Any] = {"discovery_ids": (row.id,)} if row else {
            "recording_key": key, "track_id": uuid.UUID(key[2:]), **({"participants": 4} if name == "shared_favorite" else {})
        }  # fmt: skip
        _send(db, blend, name, actor_id=who.id, **data)

    return happen


def _ends(db: Session, blend: Blend, who: User, hide: bool) -> None:
    blend.created_at, blend.expires_at = utcnow() - timedelta(days=90), utcnow() + timedelta(days=2)
    db.commit()
    tick.run(only="notify.expiring")


HAPPENS: dict[str, list[Happens]] = {
    "suggestion": [_suggested],
    "vote_result": [_decided(how) for how in ("by hand", "turned down", "by vote", "against", "in time")],
    "message": [_workflow_says],
    "invitation": [_invites],
    "member_joined": [_signal("member_joined", member_id="member", participants=5)],
    "refreshed": [_signal("generated", job_id=None, snapshot_id=uuid.uuid4(), tracks=3, new_tracks=1)],
    "discoveries": [_plays("discovery_created")],
    "shared_favorite": [_plays("shared_favorite")],
    "available": [_plays("track_available")],
    "compatibility": [_signal("compatibility_reached", threshold=50, score=51)],
    "recap": [_signal("recap_ready", recap_id=uuid.uuid4(), kind="year", period_key="2026")],
    "problem": [_signal("generation_failed", job_id=None, code="no_tracks")],
    "ownership": [_signal("owner_changed", member_id="member", previous_member_id="member"),
                  _signal("role_changed", member_id="member", before="participant", after="curator")],
    "expiring": [_ends, _signal("milestone", kind="age", value=1, day=date(2026, 5, 1))],
}  # fmt: skip


@pytest.mark.parametrize("how", ["anonymous", "attribution", "hide_name"])
@pytest.mark.parametrize("kind", list(registry.NOTIFICATION_KINDS))
def test_a_hidden_name_is_in_nothing_that_is_sent(
    db: Session, group: dict[str, Any], monkeypatch: pytest.MonkeyPatch, kind: str, how: str
) -> None:
    """Not in anybody's notification, not in a hook event, not in what a workflow reads of it, and not in what open
    websites are sent: neither the name nor an id that leads to it."""
    if how == "hide_name" and kind not in ("suggestion", "vote_result"):
        return  # nothing to leave a name off
    if how == "attribution" and kind == "member_joined":
        return  # they're in the list of participants by name; only what they do there isn't named
    blend, who = group["blend"], group["ben"]
    if how != "hide_name":
        h.share(db, blend, who, **({"anonymous": True} if how == "anonymous" else {"attribution": False}))
    everyone = [group[n] for n in ("ana", "cleo", "dora", "eve")]
    for person in everyone:
        h.set_preferences(db, person, notify=dict.fromkeys(registry.NOTIFICATION_KINDS, True))
    member = h.member(db, blend, who)
    secret = (who.display_name, who.username, str(who.id), str(member.id))
    for number, happen in enumerate(HAPPENS[kind]):
        with h.recorded_events(monkeypatch) as events:
            happen(db, blend, who, how == "hide_name")
        others = [*everyone, *db.scalars(select(User).where(User.username == "fay"))]
        for person in others:
            text = a.words(db, person)
            assert not [word for word in secret if word.casefold() in text.casefold()], (kind, number, text)
            for name, payload, to in events.hooks:
                assert not [w for w in secret if w.casefold() in json.dumps(payload).casefold()], (
                    name,
                    payload,
                )
                if to != person.id:
                    continue
                values = Entities(db, person)
                read = [values.get("blend", blend.id), values.named_by("blend_track", payload),
                        values.get("blend_track", payload.get("suggestion_id"))]  # fmt: skip
                known = json.dumps(read, default=str).casefold()
                assert not [w for w in secret if w.casefold() in known], (name, known)
        for _, name, payload in events.realtime:
            if (
                name != "blend.member.joined"
            ):  # whose place is new; the list says whose it is, or that nobody may know
                assert not [w for w in secret if w.casefold() in str(payload).casefold()], (name, payload)
        db.execute(BlendSuggestion.__table__.delete())
        db.commit()
    if kind != "ownership":  # that one goes to nobody but the new owner, here the person themselves
        assert any(a.told(db, person, kind) for person in others) or kind == "vote_result", kind


def test_every_kind_is_looked_at_for_names() -> None:
    assert set(HAPPENS) == set(registry.NOTIFICATION_KINDS)


def test_people_who_may_not_see_a_track_are_not_told(db: Session, group: dict[str, Any]) -> None:
    blend, ben = group["blend"], group["ben"]
    track = h.song(db, "Rude", artist="Ida", explicit=True)
    row = a.suggestion(db, blend, h.member(db, blend, ben), track)
    key = {"recording_key": f"t:{track.id}", "track_id": track.id}
    _send(db, blend, "suggested", suggestion_id=row.id, member_id=row.member_id, **key)
    _send(db, blend, "shared_favorite", participants=3, **key)
    _send(db, blend, "track_available", **key)
    _send(db, blend, "approved", suggestion_id=row.id, member_id=row.member_id, by_vote=True, **key)
    assert len(a.told(db, group["ana"])) == 4
    assert not a.told(db, group["dora"])


def test_outside_recordings_are_named_from_what_the_blend_keeps(db: Session, group: dict[str, Any]) -> None:
    blend = group["blend"]
    clean, rude = h.make_external(db, "Soft", artists=["Ida"]), h.make_external(db, "Rude", artists=["Ida"])
    rude.explicit = True
    rows = [a.discovery(db, blend, clean), a.discovery(db, blend, rude)]
    _send(db, blend, "discovery_created", discovery_ids=tuple(r.id for r in rows))
    (seen,) = a.told(db, group["ana"], "discoveries")
    assert seen.body == "Sonara found 2 recordings that may suit all of you." and seen.data["count"] == 2
    (hers,) = a.told(db, group["dora"], "discoveries")
    assert hers.body.startswith("Sonara found 1 recording ")  # not how many she can't see
    _send(db, blend, "shared_favorite", recording_key=rows[0].recording_key, participants=3)
    assert "“Soft” by Ida" in a.words(db, group["ben"], "shared_favorite")


def test_what_a_vote_decided(db: Session, group: dict[str, Any]) -> None:
    blend, ben = group["blend"], group["ben"]
    mine = h.member(db, blend, ben)
    one, two, three = (
        a.suggestion(db, blend, mine, h.song(db, t, artist="Ida")) for t in ("One", "Two", "Three")
    )

    def decide(name: str, row: Any, **more: Any) -> None:
        _send(
            db, blend, name, suggestion_id=row.id, recording_key=row.recording_key, member_id=mine.id, **more
        )

    decide("approved", one, actor_id=group["ana"].id)
    (seen,) = a.told(db, ben)
    assert (
        seen.title == "Your suggestion was approved in “Road trip”"
        and seen.body == "“One” by Ida was approved."
    )
    assert not a.told(db, group["cleo"])  # Ana decided alone: that's between her and Ben
    decide("rejected", two, by_vote=True)
    (result,) = a.told(db, group["cleo"])
    assert (result.title, result.body) == (
        "Voting result in “Road trip”",
        "“Two” by Ida was declined by vote.",
    )
    decide("rejected", three, expired=True)
    assert "“Three” by Ida wasn't decided on in time." in a.words(db, ben)
    assert len(a.told(db, group["cleo"])) == 1


def test_invitations(db: Session, group: dict[str, Any]) -> None:
    blend, ana = group["blend"], group["ana"]
    fay, gus = h.make_user(db, "fay"), h.make_user(db, "gus")
    h.set_preferences(db, gus, allow_invites=False)
    for person in (fay, gus):
        row = a.invitation(db, blend, person, h.member(db, blend, ana))
        _send(db, blend, "invited", invitation_id=row.id, user_id=person.id, actor_id=ana.id)
    (seen,) = a.told(db, fay)
    assert seen.title == "Invitation to the Blend “Road trip”" and seen.body.startswith(
        "Ana invites you to blend"
    )
    assert seen.group_key == f"blend:invite:{blend.id}" and not a.told(db, gus)
    row = a.invitation(db, blend, h.make_user(db, "hal"), h.member(db, blend, ana), role="viewer")
    _send(db, blend, "invited", invitation_id=row.id, user_id=row.invited_user_id)
    assert "invites you to listen along" in a.told(db, row.invited_user_id)[0].body
    _send(db, blend, "invitation_closed", invitation_id=uuid.uuid4(), user_id=fay.id, status="revoked")
    assert not a.told(db, fay)  # taken back: nothing is left of it


def test_people_joining(db: Session, group: dict[str, Any]) -> None:
    blend, ana = group["blend"], group["ana"]
    h.set_preferences(db, ana, notify={"member_joined": True})
    for name, anonymous in (("fay", False), ("gus", True)):
        member = h.join(db, blend, h.make_user(db, name), anonymous=anonymous)
        _send(db, blend, "member_joined", member_id=member.id, participants=6, actor_id=member.user_id)
        _send(db, blend, "member_joined", member_id=member.id, participants=6)  # said twice, told once
        (seen,) = a.told(db, ana)
        assert seen.title == ("Someone" if anonymous else "Fay") + " joined “Road trip”"
        assert ("member_id" in seen.data) is not anonymous and ("Gus" not in a.words(db, ana))
        db.delete(seen)
        db.commit()
    assert not a.told(db, group["ben"])  # off unless asked for


def test_ownership_and_problems(db: Session, group: dict[str, Any]) -> None:
    blend, ben, ana = group["blend"], group["ben"], group["ana"]
    h.member(db, blend, group["cleo"]).role = "administrator"
    _send(db, blend, "generation_failed", job_id=uuid.uuid4(), code="no_tracks", first=True)
    _send(db, blend, "generation_failed", job_id=uuid.uuid4(), code="no_tracks", first=False)
    for person in (ana, group["cleo"]):
        (seen,) = a.told(db, person)
        assert "No track fits" in seen.body and seen.count == 1
    assert not a.told(db, ben)
    notify.choose(db, h.member(db, blend, ben), muted=True)
    _send(db, blend, "owner_changed", member_id=h.member(db, blend, ben).id, reason="transfer")
    assert a.told(db, ben)[0].title == "“Road trip” is yours now"  # also in a muted Blend


def test_the_other_kinds(db: Session, group: dict[str, Any]) -> None:
    blend, ana = group["blend"], group["ana"]
    h.set_preferences(db, ana, notify={"refreshed": True})
    _send(db, blend, "generated", job_id=None, snapshot_id=uuid.uuid4(), tracks=25, new_tracks=8)
    _send(db, blend, "compatibility_reached", threshold=50, score=53.2)
    _send(db, blend, "recap_ready", recap_id=uuid.uuid4(), kind="month", period_key="2026-11")
    _send(db, blend, "recap_ready", recap_id=uuid.uuid4(), kind="year", period_key="2026")
    text = a.words(db, ana)
    assert "25 tracks, 8 of them new." in text and "reached 50 out of 100" in text
    assert "It's about 2026." in text and {n.count for n in a.told(db, ana, "recap")} == {
        2
    }  # unread ones merge
    assert not a.told(db, group["ben"], "refreshed")


def test_every_kind_has_words_and_a_place() -> None:
    assert set(notify._writers) == set(registry.NOTIFICATION_KINDS)
    assert {k for k, _, _ in notify.LINES} == notify.DIGEST_KINDS
    for kind in registry.NOTIFICATION_KINDS:
        assert notify.summarizes({"event": kind}) is (kind in notify.DIGEST_KINDS)
    assert not notify.DIGEST_KINDS & {"invitation", "ownership", "problem", "expiring", "message"}
    with pytest.raises(ValueError, match="unknown"):
        notify.send(None, None, "gossip")  # type: ignore[arg-type]


# --- when somebody leaves or takes their name back ---------------------------------------------------------------------


def _bens_suggestion(db: Session, group: dict[str, Any]) -> None:
    blend, ben = group["blend"], group["ben"]
    row = a.suggestion(db, blend, h.member(db, blend, ben), h.song(db, "One"))
    _send(
        db, blend, "suggested", suggestion_id=row.id, recording_key=row.recording_key, member_id=row.member_id
    )
    assert "Ben suggests" in a.words(db, group["ana"])


@pytest.mark.parametrize("change", [{"attribution": False}, {"anonymous": True}])
def test_taking_a_name_back_changes_what_was_said(
    db: Session, group: dict[str, Any], change: dict[str, bool]
) -> None:
    _bens_suggestion(db, group)
    blend, ben = group["blend"], group["ben"]
    member = h.share(db, blend, ben, **change)
    _send(db, blend, "consent_changed", member_id=member.id, actor_id=ben.id, lowered=("attribution",))
    text = a.words(db, group["ana"])
    assert "A participant suggests: “One”" in text and "Ben" not in text and str(member.id) not in text


def test_leaving_takes_everything_along(db: Session, group: dict[str, Any]) -> None:
    _bens_suggestion(db, group)
    blend, ben, ana = group["blend"], group["ben"], group["ana"]
    notify.send(
        db, blend, "message", subject="x", data={"text": "Hi", "sender_id": h.member(db, blend, ben).id}
    )
    db.commit()
    assert "from Ben's workflow" in a.words(db, ana)
    notify.send(db, blend, "compatibility", to=[ben.id], subject="1", data={"threshold": 50})
    assert a.told(db, ben)
    row = h.leave(db, blend, ben)
    _send(db, blend, "member_left", member_id=row.id, user_id=ben.id, participants=4)
    assert not a.told(db, ben)
    assert "Ben" not in a.words(db, ana)
    notify.send(db, blend, "compatibility", to=[ben.id], subject="2", data={"threshold": 75})
    assert not a.told(db, ben)  # nor does anything new reach them
    service.delete(db, blend, actor=ana)
    assert not a.told(db, ana)


# --- once, and what people chose ------------------------------------------------------------------------------------------


def test_once_per_subject_and_period(db: Session, group: dict[str, Any]) -> None:
    blend = group["blend"]
    say = {"text": "Hi", "sender_id": h.member(db, blend, group["ana"]).id}
    assert notify.send(db, blend, "message", subject="a", data=say) == 5
    assert notify.send(db, blend, "message", subject="a", data=say) == 0
    assert notify.send(db, blend, "message", subject="a", period="2026-12-17", data=say) == 5
    assert notify.send(db, blend, "message", subject="b", actor_id=group["ana"].id, data=say) == 4
    assert a.told(db, group["ana"])[0].title == "“Road trip”: from your workflow"
    assert a.told(db, group["ben"])[0].title == "“Road trip”: from Ana's workflow"
    h.deactivate(db, group["ben"])
    assert notify.send(db, blend, "message", subject="c", data=say) == 4


def test_choices_per_blend(client: TestClient, app: Any, db: Session, group: dict[str, Any]) -> None:
    complete_setup(client)
    blend, ben = group["blend"], group["ben"]
    api, ana = login(TestClient(app), "ben", h.PASSWORD), login(TestClient(app), "ana", h.PASSWORD)
    url = f"{BLENDS}/{blend.id}/notifications"
    body = api.get(url).json()
    assert body["muted"] is False and set(body["kinds"].values()) == {None}
    assert body["defaults"]["suggestion"] is True and body["defaults"]["refreshed"] is False
    assert not {"invitation", "ownership", "problem"} & set(body["kinds"])  # Ben doesn't run it
    assert "problem" in ana.get(url).json()["kinds"]
    body = api.put(url, json={"kinds": {"suggestion": False, "refreshed": True}}).json()
    assert body["kinds"]["suggestion"] is False and body["kinds"]["refreshed"] is True
    db.expire_all()
    assert not notify.wanted(db, ben.id, {"event": "suggestion", "blend_id": blend.id})
    assert notify.wanted(db, ben.id, {"event": "refreshed", "blend_id": blend.id})
    assert api.put(url, json={"kinds": {"suggestion": None}}).json()["kinds"]["suggestion"] is None
    assert api.put(url, json={"muted": True}).json() == {**api.get(url).json(), "muted": True}
    db.expire_all()
    assert notify.send(db, blend, "compatibility", to=[ben.id], subject="1", data={"threshold": 50}) == 0
    for bad in (
        {"kinds": {"gossip": True}},
        {"kinds": {"problem": False}},
        {"kinds": {"recap": "yes"}},
        {"mute": True},
    ):
        assert api.put(url, json=bad).status_code == 422, bad
    dan = h.make_user(db, "dan")
    assert login(TestClient(app), dan.username, h.PASSWORD).get(url).status_code == 404
    blend = db.get(Blend, blend.id)
    service.archive(db, blend, actor=db.get(User, group["ana"].id))
    db.commit()
    assert api.put(url, json={"muted": False}).status_code == 200


def test_muting_the_category_and_blend_being_off(db: Session, group: dict[str, Any]) -> None:
    blend, ben = group["blend"], group["ben"]
    notifications.set_muted(db, ben, ["blend"])
    assert notify.send(db, blend, "compatibility", to=[ben.id], subject="1", data={"threshold": 50}) == 0
    h.set_settings(db, enabled=False)
    assert notify.send(db, blend, "compatibility", subject="2", data={"threshold": 75}) == 0


# --- quiet hours and digests -------------------------------------------------------------------------------------------


def test_quiet_hours_hold_what_leaves_sonara(
    db: Session, group: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    blend, ana = group["blend"], group["ana"]
    sent: list[uuid.UUID] = []
    monkeypatch.setattr(webhooks, "queue", lambda db, user_id, row: sent.append(user_id))
    h.set_preferences(db, ana, quiet_hours={"enabled": True, "start": "00:00", "end": "23:59"})
    monkeypatch.setattr("sonara.services.timemachine.notify.quiet_at", lambda quiet, at: quiet.enabled)
    notify.send(db, blend, "compatibility", to=[ana.id, group["ben"].id], subject="1", data={"threshold": 50})
    (seen,) = a.told(db, ana)
    assert seen.data["outbound"] == "deferred" and sent == [group["ben"].id]  # in Sonara it is there at once
    assert tick.run(only="notify.quiet") == {"notify.quiet": 0} and len(sent) == 1
    h.set_preferences(db, ana, quiet_hours={"enabled": False, "start": "22:00", "end": "07:00"})
    assert tick.run(only="notify.quiet") == {"notify.quiet": 1} and sent[-1] == ana.id
    assert "outbound" not in a.told(db, ana)[0].data


def test_the_digest(db: Session, group: dict[str, Any]) -> None:
    blend, ana, ben, dora = group["blend"], group["ana"], group["ben"], group["dora"]
    h.set_settings(db, digest_frequency="daily")
    notifications.set_frequency(db, ben, "blend", "instant")
    track = h.song(db, "Rude", explicit=True)
    for title in ("One", "Two"):
        row = a.suggestion(db, blend, h.member(db, blend, group["cleo"]), h.song(db, title))
        _send(
            db,
            blend,
            "suggested",
            suggestion_id=row.id,
            recording_key=row.recording_key,
            member_id=row.member_id,
        )
    _send(db, blend, "shared_favorite", recording_key=f"t:{track.id}", track_id=track.id, participants=3)
    _send(db, blend, "generation_failed", job_id=uuid.uuid4(), code="no_tracks")
    assert [n.data["event"] for n in a.told(db, ana)] == ["problem"]  # told at once, the rest waits
    assert len(a.told(db, ben)) == 2 and not a.told(db, dora)
    assert tick.run(only="notify.digests") == {"notify.digests": 0}
    later = utcnow() + timedelta(days=1)
    assert tick.run(now=later, only="notify.digests")["notify.digests"] == 4  # everyone but Ben
    digest = a.told(db, ana, "digest")[0]
    assert digest.title == "“Road trip” today" and digest.body == "2 suggestions · 1 new shared favorite"
    assert a.told(db, dora, "digest")[0].body == "2 suggestions"  # not what she may not see
    assert digest.data == {"event": "digest", "blend_id": str(blend.id), "frequency": "daily", "count": 3}
    assert tick.run(now=later, only="notify.digests") == {"notify.digests": 0}
    assert not db.scalar(select(BlendLedgerEntry.id).where(BlendLedgerEntry.data.has_key("held")))


def test_the_digest_forgets_who_left_and_what_was_turned_off(db: Session, group: dict[str, Any]) -> None:
    blend, ana, ben, eve = group["blend"], group["ana"], group["ben"], group["eve"]
    h.set_settings(db, digest_frequency="weekly")
    _send(db, blend, "compatibility_reached", threshold=50, score=51)
    h.leave(db, blend, ben)
    notify.choose(db, h.member(db, blend, eve), muted=True)
    h.set_settings(db, digest_frequency="off")  # no digests anymore: told with the next run
    assert tick.run(only="notify.digests")["notify.digests"] == 3
    assert a.told(db, ana)[0].title == "“Road trip”" and not a.told(db, ben) and not a.told(db, eve)


def test_choosing_a_digest(client: TestClient, app: Any, db: Session, group: dict[str, Any]) -> None:
    complete_setup(client)
    api = login(TestClient(app), "ana", h.PASSWORD)
    url = f"{BLENDS}/digest"
    assert api.get(url).json() == {"frequency": "instant", "chosen": None, "server_default": "instant",
                                   "available": False, "muted": False}  # fmt: skip
    h.set_settings(db, digest_frequency="daily")
    assert api.get(url).json()["frequency"] == "daily"
    assert api.put(url, json={"frequency": "weekly"}).json()["frequency"] == "weekly"
    assert api.put(url, json={"frequency": None}).json() | {"chosen": None} == api.get(url).json()
    assert api.put(url, json={"frequency": "hourly"}).status_code == 422


def test_a_blend_that_ends_soon(db: Session, group: dict[str, Any]) -> None:
    blend, ana, ben = group["blend"], group["ana"], group["ben"]
    blend.expires_at = utcnow() + timedelta(days=10)
    short = h.make_blend(db, ana, name="Party", type_="temporary", expires_at=utcnow() + timedelta(hours=20))
    db.commit()
    now = utcnow()
    assert tick.run(now=now, only="notify.expiring") == {"notify.expiring": 0}
    assert tick.run(now=now + timedelta(hours=16), only="notify.expiring") == {"notify.expiring": 1}
    assert a.told(db, ana)[0].title == "“Party” ends soon" and short.status == "active"
    soon = now + timedelta(days=7, hours=12)
    assert tick.run(now=soon, only="notify.expiring") == {"notify.expiring": 1}
    assert tick.run(now=soon, only="notify.expiring") == {"notify.expiring": 0}
    assert "Its owner can choose another date" in a.told(db, ben)[0].body
    assert "You can choose another date" in a.words(db, ana)
