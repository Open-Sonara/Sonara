"""Shares inside the server (``services/insights/shares.py``): what is stored, who opens it and what they see of it. The
history is the one counted by hand in ``insights_sharing_helpers``."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, InsightsDashboard, InsightsShare, Role, User
from sonara.services import api_keys, now_playing
from sonara.services.insights import dashboards, frozen, outside, shares, tick
from sonara.services.insights.card_content import CardAsk
from sonara.services.insights.query import context
from sonara.services.insights.shares import Wanted
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.insights_helpers import Fact
from tests.insights_sharing_helpers import NOW, World, at, hide, world

pytestmark = pytest.mark.integration

URL = "/api/v1/insights"
QUARTER = {"from": "2026-01-01", "to": "2026-03-31"}
D = date(2026, 3, 10)


def board(db: Session, user: User, *widgets: dict[str, Any], **config: Any) -> uuid.UUID:
    full = [{"id": f"w{n}", "type": "table", **w} for n, w in enumerate(widgets)]
    period = {"from": "2026-01-01", "to": "2026-03-18"}
    made = {"sections": [{"title": "One", "widgets": full}], "period": period, **config}
    row = dashboards.create(context(db, user, now=NOW), name="Spring", config=made)
    db.commit()
    return row.id


def plays(*by: str, dataset: str = "history_days", metrics: tuple[str, ...] = ("plays",), **more: Any) -> dict[str, Any]:  # fmt: skip
    return {"query": {"dataset": dataset, "metrics": list(metrics), "dimensions": list(by), **more}}


def card(kind: str = "top_tracks", **more: Any) -> Wanted:
    return Wanted("card", card=CardAsk.model_validate({"kind": kind, "period": QUARTER, "limit": 10, **more}))


def share(db: Session, user: User, wanted: Wanted, *readers: User, now: datetime = NOW, **more: Any) -> InsightsShare:  # fmt: skip
    row = shares.create(db, user, wanted, user_ids=[r.id for r in readers], now=now, **more)
    db.commit()
    return row


def sees(db: Session, reader: User, row: InsightsShare, now: datetime = NOW) -> dict[str, Any] | None:
    """What it shows to them; the list says the same as opening it."""
    listed = row.id in [r.id for r, _ in shares.shared_with_me(db, reader, now=now)[0]]
    if not listed:
        with pytest.raises(NotFound, match=shares.NOT_FOUND):
            shares.opened(db, reader, row.id, now=now)
        return None
    return dict(shares.opened(db, reader, row.id, now=now)["content"])


def numbers(page: dict[str, Any]) -> dict[str, Any]:
    """``{widget: plays in all}``."""
    return {w["id"]: w["result"]["totals"]["plays"]["value"] for w in page["widgets"] if w.get("result")}


@pytest.fixture
def ben(db: Session) -> User:
    return h.make_user(db, "ben")


@pytest.fixture
def eve(db: Session) -> User:
    return h.make_user(db, "eve")


@pytest.fixture
def everything_counts(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """``test_facts`` as if it counted through the door, with an artist in it."""
    monkeypatch.setattr(outside, "DATASETS", frozenset({*outside.DATASETS, "test_facts"}))
    with h.facts() as ds:
        yield ds


# --- what it is ----------------------------------------------------------------------------------------------------


def test_a_dashboard_for_somebody(db: Session, ben: User, eve: User) -> None:
    """66 plays: the 61 everybody may know of, 4 explicit ones and an imported one. Not the hidden ones."""
    w = world(db)
    row = share(
        db, w.ana, Wanted("dashboard", dashboard_id=board(
            db, w.ana, {"type": "stat", "title": "All", **plays()}, {"type": "bar", **plays("month")},
            {"type": "text", "options": {"text": "Hello"}})), ben,
    )  # fmt: skip
    found = sees(db, ben, row)
    assert found is not None
    page = found["page"]
    # explicit tracks are the reader's own matter inside the server
    assert numbers(page) == {"w0": 66, "w1": 66}
    assert [r["values"]["plays"]["value"] for r in page["widgets"][1]["result"]["rows"]] == [28, 27, 11]
    assert page["widgets"][2]["text"] == "Hello" and page["sections"] == [{"title": "One", "widgets": ["w0", "w1", "w2"]}]  # fmt: skip
    assert (page["first"], page["last"]) == ("2026-01-01", "2026-03-18")
    assert sees(db, eve, row) is None and sees(db, w.ana, row) is None  # her own isn't "shared with me"


def test_it_stays_as_it_was(db: Session, ben: User) -> None:
    w = world(db)
    it = board(db, w.ana, {"type": "stat", **plays()})
    row = share(db, w.ana, Wanted("dashboard", dashboard_id=it), ben)
    before = sees(db, ben, row)
    h.listen(db, w.ana, *(h.Listen(w.lib["Beta 1"], at(3, 18, 9, n)) for n in range(5)))
    dashboards.delete(context(db, w.ana), it)
    db.commit()
    assert sees(db, ben, row) == before and before is not None
    assert "computed_at" in json.dumps(before) and before["page"]["widgets"][0]["result"]["computed_at"]


def test_hidden_plays_are_in_no_number(db: Session, ben: User) -> None:
    """The twin has nothing to hide: their shares say the same."""
    w = world(db)
    h.listen(db, w.twin, *[h.Listen(w.lib["Delta 3"], at(2, 5, 23))] * 4)
    h.listen(db, w.twin, h.Listen(w.lib["Alpha 1"], at(1, 2), source=h.make_source(db, w.twin)))
    h.forget_rollups(db, w.twin)
    h.rebuild_now(db, w.twin, now=NOW)
    shown = []
    for user in (w.ana, w.twin):
        it = board(
            db,
            user,
            {"type": "stat", **plays()},
            {"type": "line", **plays("day")},
            {"type": "bar", **plays("weekday")},
        )
        found = sees(db, ben, share(db, user, Wanted("dashboard", dashboard_id=it), ben))
        assert found is not None
        shown.append(json.dumps(found, sort_keys=True))
    assert shown[0] == shown[1]


def test_what_is_left_out(db: Session) -> None:
    """Numbers that rest on more than plays can't be counted without what is hidden, so they stay out."""
    w = world(db)
    with h.facts(Fact(D)):
        it = board(
            db, w.ana, {"type": "stat", **plays()}, {"type": "stat", "title": "Mine", **plays(dataset="test_facts")},
            {"type": "module", "options": {"module": {"module_id": "weather", "key": "rain"}}},
        )  # fmt: skip
        made = shares.preview(db, w.ana, Wanted("dashboard", dashboard_id=it), now=NOW)
        assert {x["widget"]: x["code"] for x in made["left_out"]} == {"w1": "personal", "w2": "module"}
        assert numbers(made["content"]["page"]) == {"w0": 66} and made["problems"] == []
        only = board(db, w.ana, {"type": "stat", **plays(dataset="test_facts")})
        with pytest.raises(Conflict) as nothing:
            share(db, w.ana, Wanted("dashboard", dashboard_id=only), w.twin)
        assert nothing.value.details == {"reason": "empty"}


def test_warnings_as_others_read_them(db: Session, ben: User) -> None:
    w = world(db)
    early = {"period": {"from": "2025-12-01", "to": "2026-01-31"}}
    it = board(db, w.ana, {"type": "bar", **plays("month"), **early})
    found = sees(db, ben, share(db, w.ana, Wanted("dashboard", dashboard_id=it), ben))
    assert found is not None
    (widget,) = found["page"]["widgets"]
    said = {x["code"]: x["message"] for x in widget["result"]["warnings"]}
    assert said["before_history"] == "The period starts before the first known play."


def test_preview_is_what_is_stored(db: Session, ben: User) -> None:
    w = world(db)
    wanted = Wanted("dashboard", dashboard_id=board(db, w.ana, {"type": "stat", **plays()}))
    seen = shares.preview(db, w.ana, wanted, now=NOW)
    assert "The artists you hide." in seen["hidden"] and "Explicit tracks." not in seen["hidden"]
    row = share(db, w.ana, wanted, ben, digest=seen["digest"])
    found = sees(db, ben, row)
    assert found is not None
    assert found == seen["content"]
    profile = now_playing.profile(db, w.ana.id)
    profile.hidden_artist_ids = [*profile.hidden_artist_ids, w.lib["Beta 1"].artist_links[0].artist_id]
    db.commit()
    with pytest.raises(Conflict) as changed:
        share(db, w.ana, wanted, ben, digest=seen["digest"])
    assert changed.value.details is not None and changed.value.details["reason"] == "changed"


def test_a_card(db: Session, ben: User) -> None:
    w = world(db)
    wanted = card()
    row = share(db, w.ana, wanted, ben)
    found = sees(db, ben, row)
    assert found is not None
    assert [e["title"] for e in found["card"]["content"]["entries"]] == ["Alpha 1", "Beta 1", "Gamma 1", "Alpha 2"]  # fmt: skip
    assert found["card"]["name"] is None
    assert shares.card_picture(db, ben, row.id, "svg", now=NOW).data == shares.card_picture(db, ben, row.id, "svg", now=NOW).data  # fmt: skip
    with pytest.raises(NotFound):
        shares.card_picture(db, w.twin, row.id, "svg", now=NOW)
    for wrong in (Wanted("card"), card("top_tracks", hide=False),
                  Wanted("card", card=CardAsk.model_validate({"kind": "blend", "subject_id": str(uuid.uuid4())}))):  # fmt: skip
        with pytest.raises(ValidationFailed):
            shares.preview(db, w.ana, wrong, now=NOW)


def test_a_setup(db: Session, ben: User) -> None:
    """The dashboard itself, to use with one's own listening: no numbers of the owner."""
    w = world(db)
    it = board(db, w.ana, {"type": "stat", "title": "All", **plays()})
    row = share(db, w.ana, Wanted("setup", dashboard_id=it), ben)
    found = sees(db, ben, row)
    assert found is not None and found["setup"]["name"] == "Spring" and found["setup"]["kind"] == "dashboard"
    said = json.dumps(found)
    assert "66" not in said and str(w.ana.id) not in said and str(it) not in said
    looked, review = shares.use_setup(db, ben, row.id, look=True)
    assert looked is None and review["widgets"] == 1 and review["problems"] == []
    made, _ = shares.use_setup(db, ben, row.id, name="Mine now")
    db.commit()
    theirs = db.get(InsightsDashboard, made.id)
    assert theirs is not None and theirs.user_id == ben.id and theirs.name == "Mine now"
    with pytest.raises(NotFound):
        shares.use_setup(db, w.twin, row.id)
    h.listen(db, w.ana, h.Listen(w.lib["Beta 1"], at(3, 18, 9)))
    hide(db, w)
    assert sees(db, ben, row) is not None  # it has no numbers, so nothing in it is out of date


def test_a_setup_that_names_what_is_hidden(db: Session, everything_counts: Any) -> None:
    w = world(db)
    hidden = str(w.secret["own"].artist_links[0].artist_id)
    tree = {"field": "artist", "op": "eq", "value": hidden}
    it = board(db, w.ana, {"type": "stat", **plays(dataset="test_facts", filters=tree)})
    made = shares.preview(db, w.ana, Wanted("setup", dashboard_id=it), now=NOW)
    assert made["problems"] == [shares.NAMES_HIDDEN]
    with pytest.raises(Conflict):
        share(db, w.ana, Wanted("setup", dashboard_id=it), w.twin)


@pytest.mark.parametrize("what", ["own", "featured", "album", "record"])
def test_a_setup_names_no_music_that_is_hidden(db: Session, ben: User, what: str) -> None:
    """A filter for one song names its artists, too; also when they are hidden after it was shared."""
    w = world(db, hiding=False)
    album = w.secret["album"].album_id
    field, ident = ("album", album) if what == "record" else ("track", w.secret[what].id)
    tree = {"field": field, "op": "eq", "value": str(ident)}
    it = board(db, w.ana, {"type": "stat", **plays(dataset="listening", filters=tree)})
    fine = board(db, w.ana, {"type": "stat", **plays(dataset="listening", filters={**tree, "field": "track", "value": str(w.lib["Alpha 1"].id)})})  # fmt: skip
    asked, other = Wanted("setup", dashboard_id=it), Wanted("setup", dashboard_id=fine)
    rows = [share(db, w.ana, x, ben) for x in (asked, other)]
    assert all(sees(db, ben, row) is not None for row in rows)
    hide(db, w)
    assert sees(db, ben, rows[0]) is None and shares.state_of(db, w.ana, rows[0], now=NOW) == "outdated"
    assert sees(db, ben, rows[1]) is not None
    assert shares.preview(db, w.ana, asked, now=NOW)["problems"] == [shares.NAMES_HIDDEN]
    assert shares.preview(db, w.ana, other, now=NOW)["problems"] == []


def test_a_setup_for_a_restricted_account(db: Session, ben: User) -> None:
    """What its reader may not see has no name there either."""
    w = world(db)
    tree = {"field": "track", "op": "in", "value": [str(w.lib[t].id) for t in ("Alpha 1", "Beta 1")]}
    it = board(db, w.ana, {"type": "stat", **plays(dataset="listening", filters=tree)})
    row = share(db, w.ana, Wanted("setup", dashboard_id=it), ben)
    ben.restrictions = {"hide_explicit": True, "library_root_ids": []}
    track = w.lib["Beta 1"]
    track.explicit = True
    db.commit()
    said = json.dumps(sees(db, ben, row))
    assert "Alpha 1" in said and "Beta" not in said
    _, review = shares.use_setup(db, ben, row.id, look=True)
    assert "Beta" not in json.dumps(review) and [u["reason"] for u in review["unmatched"]] == ["private"]


# --- who sees it ---------------------------------------------------------------------------------------------------


def test_another_persons_share(db: Session, ben: User, eve: User) -> None:
    """An id is of no use to anybody it isn't for, also not to an administrator."""
    w = world(db)
    admin = h.make_user(db, "root", role="admin")
    row = share(db, w.ana, card(), ben)
    for who in (eve, admin, w.twin):
        assert sees(db, who, row) is None
        for call in (shares.get, shares.revoke):
            with pytest.raises(NotFound):
                call(db, who, row.id)
        assert shares.listing(db, who) == []
    with pytest.raises(NotFound):
        shares.get(db, ben, row.id)  # getting it isn't having it
    it = board(db, w.ana, {"type": "stat", **plays()})
    for kind in ("dashboard", "setup"):
        with pytest.raises(NotFound):
            shares.preview(db, ben, Wanted(kind, dashboard_id=it))  # type: ignore[arg-type]


def test_role_and_expiry(db: Session, ben: User, eve: User) -> None:
    w = world(db)
    manager = h.make_user(db, "mia", role="library_manager")
    row = shares.create(
        db, w.ana, card(), role="library_manager", expires_at=NOW + timedelta(days=2), now=NOW
    )
    db.commit()
    assert sees(db, manager, row) is not None and sees(db, ben, row) is None
    ben.roles = list(db.scalars(select(Role).where(Role.code == "library_manager")))
    manager.roles = list(db.scalars(select(Role).where(Role.code == "user")))
    db.commit()
    assert sees(db, ben, row) is not None and sees(db, manager, row) is None
    assert sees(db, ben, row, NOW + timedelta(days=2)) is None
    assert shares.state_of(db, w.ana, row, now=NOW + timedelta(days=2)) == "expired"
    tick.run(now=NOW + timedelta(days=3), only="shares.ended")
    db.expire_all()
    assert row.data == {}

    named = share(db, w.ana, card(), eve)
    shares.revoke(db, w.ana, named.id)
    db.commit()
    assert sees(db, eve, named) is None and named.data == {}
    for wrong in ({}, {"role": "nope"}, {"role": "user", "user_ids": [eve.id]}, {"user_ids": [w.ana.id]},
                  {"user_ids": [uuid.uuid4()]}, {"role": "user", "expires_at": NOW}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            shares.create(db, w.ana, card(), now=NOW, **wrong)


def test_somebody_who_may_not_listen(db: Session, ben: User) -> None:
    w = world(db)
    row = share(db, w.ana, card(), ben)
    ben.is_active = False
    db.commit()
    assert sees(db, ben, row) is None
    with pytest.raises(ValidationFailed):
        share(db, w.ana, card(), ben)


def test_the_owner_turns_it_off(db: Session, ben: User) -> None:
    w = world(db)
    row = share(db, w.ana, card(), ben)
    h.set_preferences(db, w.ana, enabled=False)
    assert sees(db, ben, row) is None and shares.state_of(db, w.ana, row, now=NOW) == "off"
    h.set_preferences(db, w.ana, enabled=True)
    assert sees(db, ben, row) is not None
    db.delete(w.ana)
    db.commit()
    assert db.scalar(select(InsightsShare.id)) is None


def test_administrative_numbers(db: Session, ben: User) -> None:
    """Only for who may see them all, when it is shared and whenever it is opened."""
    admin, other = (h.make_user(db, n, role="admin") for n in ("root", "second"))
    with h.facts(Fact(D, n=4), admin=True):
        it = board(db, admin, {"type": "stat", **plays(dataset="test_admin")})
        made = shares.preview(db, admin, Wanted("dashboard", dashboard_id=it), now=NOW)
        assert made["permissions"] == ["storage.manage"]
        for how in ({"user_ids": [ben.id, other.id]}, {"role": "user"}):
            with pytest.raises(Forbidden) as refused:
                shares.create(db, admin, Wanted("dashboard", dashboard_id=it), now=NOW, **how)  # type: ignore[arg-type]
            details = refused.value.details or {}
            assert details["reason"] == "permissions" and details["missing"] == ["storage.manage"]
            assert details["people"] == ([str(ben.id)] if "user_ids" in how else [])
        row = share(db, admin, Wanted("dashboard", dashboard_id=it), other)
        found = sees(db, other, row)
        assert found is not None and numbers(found["page"]) == {"w0": 4}
        other.roles = list(db.scalars(select(Role).where(Role.code == "user")))
        db.commit()
        assert sees(db, other, row) is None


def test_restricted_reader(db: Session, ben: User, everything_counts: Any) -> None:
    """What an account may not see has no name for it, in a card and in a report; the number stays."""
    w = world(db)
    row = now_playing.profile(db, w.ana.id)
    row.hide_explicit = False  # Ana shows explicit tracks; that one reader doesn't want to see any
    db.commit()
    ben.restrictions = {"hide_explicit": True}
    db.commit()
    shared = share(db, w.ana, card(), ben, w.twin)
    theirs, twins = sees(db, ben, shared), sees(db, w.twin, shared)
    assert theirs is not None and twins is not None
    assert [(e["title"], e["value"]) for e in twins["card"]["content"]["entries"]][3] == ("Delta 3", "4 plays")  # fmt: skip
    hidden = theirs["card"]["content"]["entries"][3]
    assert (hidden["title"], hidden["detail"], hidden["picture"]) == (frozen.HIDDEN, "", None)
    assert hidden["value"] == "4 plays" and "Delta 3" not in json.dumps(theirs)
    drawn = [shares.card_picture(db, who, shared.id, "svg", now=NOW).data for who in (ben, w.twin)]
    assert drawn[0] != drawn[1] and b"Delta 3" not in drawn[0]

    only_explicit = h.song(db, "Rude", artist="Loud", explicit=True).artist_links[0].artist_id
    alpha = w.lib["Alpha 1"].artist_links[0].artist_id
    everything_counts.facts = [Fact(D, artist=str(only_explicit), n=3), Fact(D, artist=str(alpha), n=2)]
    it = board(db, w.ana, {"type": "bar", **plays("artist", dataset="test_facts")})
    report = share(db, w.ana, Wanted("dashboard", dashboard_id=it), ben, w.twin)

    def names(who: User) -> list[str]:
        found = sees(db, who, report)
        assert found is not None
        return [r["keys"]["artist"]["label"] for r in found["page"]["widgets"][0]["result"]["rows"]]

    assert names(w.twin) == ["Loud", "Alpha"] and names(ben) == [frozen.HIDDEN, "Alpha"]


def test_no_filters(db: Session, ben: User, everything_counts: Any) -> None:
    """Filters and links into the numbers are about the owner's listening and may name what is theirs."""
    w = world(db)
    everything_counts.facts = [Fact(D, "red"), Fact(D, "blue")]
    tree = {"field": "color", "op": "eq", "value": "red"}
    it = board(db, w.ana, {"type": "bar", **plays("color", dataset="test_facts", filters=tree)})
    row = share(db, w.ana, Wanted("dashboard", dashboard_id=it), ben)
    found = sees(db, ben, row)
    assert found is not None
    (widget,) = found["page"]["widgets"]
    assert "filters" not in widget["query"] and "filters" not in widget["result"]["query"]
    assert [r["drill"] for r in widget["result"]["rows"]] == [None]
    assert str(w.ana.id) not in json.dumps(found)


# --- changes of mind -------------------------------------------------------------------------------------------------


def test_frozen_follows_privacy(db: Session, ben: User) -> None:
    w = world(db, hiding=False)
    rows = [share(db, w.ana, card("top_artists"), ben),
            share(db, w.ana, Wanted("dashboard", dashboard_id=board(db, w.ana, {"type": "stat", **plays()})), ben)]  # fmt: skip
    first = sees(db, ben, rows[0])
    assert first is not None and "Secret" in json.dumps(first)
    hide(db, w)
    for row in rows:
        assert sees(db, ben, row) is None
        assert shares.state_of(db, w.ana, row, now=NOW) == "outdated"
    again = sees(db, ben, share(db, w.ana, card("top_artists"), ben))
    assert again is not None and "Secret" not in json.dumps(again)


def test_history_deleted(db: Session, ben: User) -> None:
    w = world(db)
    january = Wanted("card", card=CardAsk.model_validate({"kind": "top_tracks", "period": {"from": "2026-01-01", "to": "2026-01-31"}}))  # fmt: skip
    kept, lost = share(db, w.ana, january, ben), share(db, w.ana, card(), ben)
    setup = share(db, w.ana, Wanted("setup", dashboard_id=board(db, w.ana, {"type": "stat", **plays()})), ben)
    outside.history_deleted(db, w.ana.id, since=at(3, 1))
    db.commit()
    db.expire_all()
    assert sees(db, ben, kept) is not None and sees(db, ben, setup) is not None
    assert sees(db, ben, lost) is None and lost.data == {} and lost.revoked_at is not None


def test_merged_music_keeps_its_name(db: Session, ben: User) -> None:
    """A restricted reader still may not see a track that became part of another one."""
    from sonara.services.insights import merges

    w = world(db)
    row = now_playing.profile(db, w.ana.id)
    row.hide_explicit = False
    ben.restrictions = {"hide_explicit": True}
    db.commit()
    shared = share(db, w.ana, card(), ben)
    target = h.song(db, "Delta 3 again", artist="Delta", explicit=True)
    merges.merged(db, "track", w.lib["Delta 3"].id, target.id)
    db.commit()
    db.refresh(shared)
    assert str(target.id) in json.dumps(shared.data["built"]["names"])
    found = sees(db, ben, shared)
    assert found is not None and "Delta 3" not in json.dumps(found)


# --- one's own ---------------------------------------------------------------------------------------------------------


def test_the_list_and_the_limit(db: Session, ben: User, monkeypatch: pytest.MonkeyPatch) -> None:
    w = world(db)
    rows = [share(db, w.ana, card(title_of), ben) for title_of in ("top_tracks", "top_artists", "genres")]
    assert [r.id for r in shares.listing(db, w.ana)] == [r.id for r in reversed(rows)]
    page = shares.listing(db, w.ana, limit=2)
    rest = shares.listing(db, w.ana, before=(page[-1].created_at, page[-1].id))
    assert [r.id for r in (*page, *rest)] == [r.id for r in reversed(rows)]
    found, more = shares.shared_with_me(db, ben, limit=2, now=NOW)
    assert len(found) == 2 and more is not None
    last, end = shares.shared_with_me(db, ben, limit=2, before=more, now=NOW)
    assert [r.id for r, _ in last] == [rows[0].id] and end is None
    monkeypatch.setattr(shares, "MAX_ACTIVE", 3)
    with pytest.raises(Conflict) as full:
        share(db, w.ana, card(), ben)
    assert full.value.details == {"reason": "limit"}
    shares.revoke(db, w.ana, rows[0].id)
    share(db, w.ana, card(), ben)


def test_audit(db: Session, ben: User) -> None:
    w = world(db)
    row = share(db, w.ana, Wanted("card", card=card().card, title="For Ben's birthday"), ben)
    shares.revoke(db, w.ana, row.id)
    db.commit()
    entries = db.scalars(
        select(AuditLog).where(AuditLog.target_type == "insights_share").order_by(AuditLog.created_at)
    ).all()
    assert [e.action for e in entries] == ["insights.share.create", "insights.share.revoke"]
    assert entries[0].details == {"kind": "card", "people": 1, "role": None, "administrative": False}
    assert "birthday" not in json.dumps([e.details for e in entries])


def test_nobody_without_a_history(db: Session, ben: User) -> None:
    for wanted in (
        card(),
        Wanted("dashboard", dashboard_id=board(db, ben, {"type": "text", "options": {"text": "x"}})),
    ):
        made = shares.preview(db, ben, wanted, now=NOW)
        assert len(made["problems"]) == 1


# --- in the API ------------------------------------------------------------------------------------------------------------


def _key(api: ApiClient) -> dict[str, str]:
    made = api.post("/api/v1/me/api-keys", json={"name": "k", "scopes": ["statistics:read"]}).json()
    return {"Authorization": f"Bearer {made['token']}"}


def test_shared_opened_and_taken_back(db: Session, client: TestClient, app: Any, ben: User) -> None:
    complete_setup(client)
    w = world(db)
    ana, reader = login(TestClient(app), "ana", h.PASSWORD), login(TestClient(app), "ben", h.PASSWORD)
    it = board(db, w.ana, {"type": "bar", "title": "Months", **plays("month")})
    asked = {"kind": "dashboard", "dashboard_id": str(it)}
    seen = ana.post(f"{URL}/shares/preview", json=asked)
    assert seen.status_code == 200, seen.text
    assert seen.json()["problems"] == [] and len(seen.json()["content"]["page"]["widgets"]) == 1
    body = {**asked, "user_ids": [str(ben.id)], "digest": seen.json()["digest"]}
    made = ana.post(f"{URL}/shares", json=body)
    assert made.status_code == 201, made.text
    assert [p["username"] for p in made.json()["people"]] == ["ben"] and made.json()["state"] == "active"
    share_id = made.json()["id"]
    listed = ana.get(f"{URL}/shares").json()
    assert listed["items"] == [made.json()] and "user" in [r["code"] for r in listed["roles"]]

    (got,) = reader.get(f"{URL}/shared-with-me").json()["items"]
    assert got["id"] == share_id and got["owner"]["username"] == "ana" and got["title"] == "Spring"
    opened = reader.get(f"{URL}/shared-with-me/{share_id}")
    assert opened.status_code == 200, opened.text
    rows = opened.json()["content"]["page"]["widgets"][0]["result"]["rows"]
    assert [r["values"]["plays"]["value"] for r in rows] == [28, 27, 11]
    assert ana.get(f"{URL}/shared-with-me/{share_id}").status_code == 404
    assert reader.delete(f"{URL}/shares/{share_id}").status_code == 404

    assert ana.delete(f"{URL}/shares/{share_id}").json()["state"] == "revoked"
    assert reader.get(f"{URL}/shared-with-me/{share_id}").status_code == 404
    assert ana.delete(f"{URL}/shares/{share_id}").json() is None
    assert ana.get(f"{URL}/shares").json()["items"] == []


def test_a_card_and_a_setup_in_the_api(db: Session, client: TestClient, app: Any, ben: User) -> None:
    complete_setup(client)
    w = world(db)
    ana, reader = login(TestClient(app), "ana", h.PASSWORD), login(TestClient(app), "ben", h.PASSWORD)
    picture = {"kind": "card", "card": {"kind": "top_tracks", "period": QUARTER}, "user_ids": [str(ben.id)]}
    one = ana.post(f"{URL}/shares", json=picture).json()["id"]
    assert (
        reader.get(f"{URL}/shared-with-me/{one}").json()["content"]["card"]["content"]["kind"] == "top_tracks"
    )
    for image, kind in (("png", "image/png"), ("svg", "image/svg+xml")):
        drawn = reader.get(f"{URL}/shared-with-me/{one}/card.{image}")
        assert drawn.status_code == 200 and drawn.headers["content-type"].startswith(kind)
        assert "no-store" in drawn.headers["cache-control"]
        assert drawn.headers["content-security-policy"].startswith("default-src 'none'")
    it = board(db, w.ana, {"type": "stat", **plays()})
    setup = {"kind": "setup", "dashboard_id": str(it), "user_ids": [str(ben.id)]}
    two = ana.post(f"{URL}/shares", json=setup).json()["id"]
    looked = reader.post(f"{URL}/shared-with-me/{two}/use", json={"preview": True}).json()
    assert looked["id"] is None and looked["kind"] == "dashboard" and looked["widgets"] == 1
    used = reader.post(f"{URL}/shared-with-me/{two}/use", json={"name": "Mine"})
    assert used.status_code == 200, used.text
    assert reader.get(f"{URL}/dashboards/{used.json()['id']}").json()["name"] == "Mine"
    assert reader.post(f"{URL}/shared-with-me/{one}/use", json={}).status_code == 422


def test_keys_are_refused(db: Session, client: TestClient, app: Any) -> None:
    """Who shares what with whom, and cards, are for signed-in people."""
    admin = complete_setup(client)
    key = _key(admin)
    bare = TestClient(app)
    for path in ("shares", "shared-with-me", "links", "profile", "embeds", "cards", "cards/options", "cards/designs",
                 f"cards/{uuid.uuid4()}", f"cards/{uuid.uuid4()}.png"):  # fmt: skip
        assert bare.get(f"{URL}/{path}", headers=key).status_code == 403, path
    assert api_keys.needed_scope("GET", f"{URL}/shared-with-me/{uuid.uuid4()}") is None
    assert bare.get(f"{URL}/achievements", headers=key).status_code == 200
    assert bare.post(f"{URL}/achievements/seen", json={}, headers=key).status_code == 403


def test_demo(client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.core.config import get_settings

    complete_setup(client)
    monkeypatch.setattr(get_settings(), "demo_mode", True)
    guest = ApiClient(TestClient(app))
    assert guest.post("/api/v1/auth/demo", json={}).status_code in (200, 201)
    ask = {"kind": "top_tracks"}
    for method, path, body in (
        ("post", "shares", {"kind": "card", "card": ask, "role": "user"}), ("post", "links", {"kind": "card", "card": ask}),
        ("put", "profile", {"visibility": "private", "config": {}}), ("post", "embeds", {"options": {"card": ask}}),
        ("post", "cards", {"card": ask}), ("post", "cards/designs", {"name": "x", "design": {}}),
    ):  # fmt: skip
        answer = getattr(guest, method)(f"{URL}/{path}", json=body)
        assert answer.status_code == 403, (path, answer.text)
    assert guest.post(f"{URL}/cards/preview", json={"card": ask}).status_code == 200


def test_permissions(db: Session, client: TestClient, app: Any) -> None:
    """Without ``insights.use`` one looks at one's own and makes nothing."""
    complete_setup(client)
    kid = h.make_user(db, "kid", role="restricted")
    h.days(db, kid, {utcnow().date() - timedelta(days=3): 30})
    api = login(TestClient(app), "kid", h.PASSWORD)
    ask = {"kind": "listening_time", "period": {"preset": "last_30"}}
    assert api.post(f"{URL}/cards/preview", json={"card": ask}).json()["content"]["number"]["value"] == "1 h 30 min"  # fmt: skip
    assert api.get(f"{URL}/shares").status_code == 200 and api.get(f"{URL}/shared-with-me").status_code == 200
    for path, body in (("cards", {"card": ask}), ("shares/preview", {"kind": "card", "card": ask}),
                       ("links/preview", {"kind": "card", "card": ask}), ("links/picture", {"kind": "card", "card": ask}),
                       ("embeds/preview", {"card": ask}),
                       ("profile/preview", {})):  # fmt: skip
        answer = api.post(f"{URL}/{path}", json=body)
        assert answer.status_code == 403 and answer.json()["error"]["details"]["missing"] == ["insights.use"], path  # fmt: skip


def test_size(db: Session, ben: User) -> None:
    """A list of many shares asks for each thing once, not once per share."""
    from sqlalchemy import event

    w = world(db)
    for _ in range(12):
        share(db, w.ana, card(), ben)
    asked: list[str] = []
    engine = db.get_bind()

    def count(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        asked.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        db.expire_all()
        assert len(shares.shared_with_me(db, ben, now=NOW)[0]) == 12
        few = len(asked)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert few <= 30, few


def test_the_world_is_what_it_says(db: Session) -> None:
    """66 with explicit and imported plays: 61, 4 and 1."""
    w: World = world(db)
    ctx = outside.OutsideContext(db, w.ana, include_imported=True, explicit=False, now=NOW)
    from sonara.services.timemachine import history

    assert sum(d.plays for d in history.days(db, ctx.history, date(2025, 12, 1), date(2026, 3, 18))) == 66
