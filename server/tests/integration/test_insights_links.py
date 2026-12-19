"""Links that work without an account (``services/insights/links.py``, ``/public/insights/link``): every point of the threat
model, with a history counted by hand (``insights_sharing_helpers``)."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    AuditLog,
    InsightsAchievement,
    InsightsLink,
    Role,
    TimeMachineChapter,
    TimeMachineEra,
    User,
)
from sonara.services import now_playing
from sonara.services.insights import (
    achievements,
    card_content,
    dashboards,
    links,
    outside,
    profile,
    registry,
    shared_pages,
    tick,
)
from sonara.services.insights.card_content import CardAsk
from sonara.services.insights.links import Wanted
from sonara.services.insights.query import context, datasets, engine
from sonara.services.insights.query.schema import InsightsQuery
from tests import insights_helpers as h
from tests.helpers import complete_setup, login
from tests.insights_sharing_helpers import NOW, allow, at, hide, world

pytestmark = pytest.mark.integration

URL = "/api/v1/public/insights"
MINE = "/api/v1/insights"
QUARTER = {"from": "2026-01-01", "to": "2026-03-31"}
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def top(kind: str = "top_tracks", **more: Any) -> CardAsk:
    return CardAsk.model_validate({"kind": kind, "period": QUARTER, **more})


def a_card(kind: str = "top_tracks", mode: Any = "snapshot", **more: Any) -> Wanted:
    return Wanted("card", mode=mode, card=top(kind), **more)


def make(
    db: Session, user: User, wanted: Wanted | None = None, now: datetime = NOW, **more: Any
) -> tuple[InsightsLink, str]:
    row, token = links.create(db, user, wanted or a_card(), now=now, **more)
    db.commit()
    return row, token


def a_board(db: Session, user: User, *widgets: dict[str, Any]) -> uuid.UUID:
    """A dashboard of these widgets over January 1 to March 18."""
    full = [{"id": f"w{n}", "type": "table", **w} for n, w in enumerate(widgets)]
    config = {
        "sections": [{"title": "", "widgets": full}],
        "period": {"from": "2026-01-01", "to": "2026-03-18"},
    }
    row = dashboards.create(context(db, user, now=NOW), name="Spring", config=config)
    db.commit()
    return row.id


def plays(*by: str, **more: Any) -> dict[str, Any]:
    return {"query": {"dataset": "history_days", "metrics": ["plays"], "dimensions": list(by), **more}}


def gone(db: Session, token: str | None, now: datetime = NOW) -> bool:
    """Whether it opens nothing, in the same words for every reason."""
    said = None
    try:
        links.opened(db, token, now=now)
    except NotFound as exc:
        said = (exc.message, exc.details or None)
    assert said in (None, (links.GONE, None))
    return said is not None


def get(client: TestClient, path: str, token: str | None = None) -> Any:
    return client.get(f"{URL}{path}", headers={links.HEADER: token} if token is not None else {})


# --- what it shows ----------------------------------------------------------------------------------------------------


def test_a_card_as_it_was(db: Session) -> None:
    """61 plays by the end of yesterday; what is played later doesn't change it."""
    w = world(db)
    allow(db)
    asked = a_card()
    before = links.preview(db, w.ana, asked, now=NOW)
    assert before["problems"] == [] and "The artists you hide." in before["hidden"]
    _, token = make(db, w.ana, digest=before["digest"])
    page = links.opened(db, token, now=NOW)
    assert page == before["page"]
    shown = [(e["title"], e["value"]) for e in page["card"]["content"]["entries"]]
    assert shown == [("Alpha 1", "30 plays"), ("Beta 1", "20 plays"), ("Gamma 1", "10 plays"), ("Alpha 2", "1 play")]  # fmt: skip
    assert page["name"] is None and page["through"] == "2026-03-17"

    h.listen(db, w.ana, *(h.Listen(w.lib["Gamma 1"], at(3, 18, 13, n)) for n in range(30)))
    h.rebuild_now(db, w.ana, now=at(3, 20))
    assert links.opened(db, token, now=at(3, 20)) == page


def test_a_live_one_is_counted_up_to_the_delay(db: Session) -> None:
    w = world(db)
    allow(db)
    _, token = make(db, w.ana, a_card("listening_time", "live", delay_days=2))
    page = links.opened(db, token, now=NOW)
    assert page["through"] == "2026-03-16"  # yesterday's play isn't there yet
    assert page["card"]["content"]["facts"][0]["value"] == "60"
    later = links.opened(db, token, now=NOW + timedelta(days=1))
    assert later["through"] == "2026-03-17" and later["card"]["content"]["facts"][0]["value"] == "61"


def test_a_report_in_charts(db: Session) -> None:
    w = world(db)
    allow(db)
    board = a_board(
        db, w.ana, {"type": "text", "title": "Hello", "options": {"text": "My spring"}},
        {"type": "stat", **plays()}, {"type": "bar", **plays("month")},
    )  # fmt: skip
    _, token = make(db, w.ana, Wanted("report", dashboard_id=board, show_name=True))
    page = links.opened(db, token, now=NOW)
    assert page["name"] == w.ana.display_name and page["report"]["title"] == "Spring"
    text, stat, bars = page["report"]["sections"][0]["blocks"]
    assert text["text"] == "My spring" and text["chart"] is None
    assert stat["chart"]["series"][0]["values"] == [61]
    assert bars["chart"]["series"][0]["values"] == [27, 23, 11]  # 27; 3 and 20; 10 and 1
    picture = links.chart_picture(db, token, 1, "svg", now=NOW)
    assert b"<svg" in picture.data[:200] and picture.media_type == "image/svg+xml"
    for number in (0, 3, -1):  # a text, and nothing
        with pytest.raises(NotFound):
            links.chart_picture(db, token, number, "svg", now=NOW)


def test_charts_of_different_times_say_which(db: Session) -> None:
    """One report can have charts about different days. Its own time is then all of them together, so each says its own."""
    w = world(db)
    allow(db)
    january = {"period": {"from": "2026-01-01", "to": "2026-01-31"}}
    both = a_board(db, w.ana, {"type": "stat", **plays()}, {"type": "stat", **plays(), **january})
    report = links.preview(db, w.ana, Wanted("report", dashboard_id=both), now=NOW)["page"]["report"]
    assert report["period"] == "1 January to 17 March 2026"
    times = [b["chart"]["subtitle"] for b in report["sections"][0]["blocks"]]
    assert times == ["1 January to 17 March 2026", "January 2026"]
    one = a_board(db, w.ana, {"type": "bar", **plays("month")}, {"type": "stat", **plays()})
    report = links.preview(db, w.ana, Wanted("report", dashboard_id=one), now=NOW)["page"]["report"]
    assert [b["chart"]["subtitle"] for b in report["sections"][0]["blocks"]] == ["", ""]


def test_visitors_are_not_spoken_to_as_the_owner(db: Session) -> None:
    """What an answer warns about is written for whose numbers they are: "your first known play" would be the visitor's. And
    a warning about what is hidden or gone isn't passed on at all."""
    w = world(db)
    allow(db)
    board = a_board(
        db, w.ana, {"type": "bar", **plays("month"), "period": {"from": "2025-12-01", "to": "2026-01-31"}}
    )
    made = links.preview(db, w.ana, Wanted("report", dashboard_id=board), now=NOW)
    (chart,) = [b["chart"] for b in made["page"]["report"]["sections"][0]["blocks"]]
    assert "The period starts before the first known play." in chart["notes"]
    spoken = re.compile(r"\byou(r|rs)?\b", re.IGNORECASE)
    assert not spoken.search(json.dumps(made["page"], default=str))
    for text in (
        *shared_pages.WARNINGS.values(),
        *(profile.LABELS[k][0] for k in profile.STATISTICS),
        profile.NOT_YET,
    ):
        assert not spoken.search(text), text
    said = shared_pages._said(
        {"warnings": [registry.warning(c) for c in registry.WARNINGS]}, shared_pages.WARNINGS
    )
    assert {x["code"] for x in said["warnings"]}.isdisjoint(
        {"hidden", "entity_gone", "module_failed", "stale"}
    )


def test_the_profile_behind_one(db: Session) -> None:
    w = world(db)
    allow(db)
    with pytest.raises(Conflict) as refused:
        make(db, w.ana, Wanted("profile", mode="live"))
    assert refused.value.details == {"reason": "empty"}
    settings = profile.read_config({"period": QUARTER, "statistics": {"top_artists": {"on": True}}})
    profile.update(db, w.ana, visibility="unlisted", config=settings)
    _, token = make(db, w.ana, Wanted("profile", mode="live"))
    (only,) = links.opened(db, token, now=NOW)["profile"]["statistics"]
    assert [e["title"] for e in only["content"]["entries"]] == ["Alpha", "Beta", "Gamma"]
    profile.update(db, w.ana, visibility="private", config=settings)
    db.commit()
    assert gone(db, token)


def test_what_cannot_be_linked(db: Session) -> None:
    w = world(db)
    allow(db)
    blend = CardAsk.model_validate({"kind": "blend", "subject_id": str(uuid.uuid4())})
    era = CardAsk.model_validate({"kind": "top_tracks", "period": {"spec": "year:2026"}})
    for wanted in (
        Wanted("card"), Wanted("report"), Wanted("card", card=blend), Wanted("profile"), a_card(delay_days=400),
        Wanted("card", card=top(hide=False)), Wanted("report", mode="live", dashboard_id=uuid.uuid4()), Wanted("card", card=era),
    ):  # fmt: skip
        with pytest.raises(ValidationFailed):
            links.create(db, w.ana, wanted, now=NOW)
    with pytest.raises(Conflict) as empty:
        links.create(db, h.make_user(db, "new"), a_card(), now=NOW)
    assert empty.value.details == {"reason": "empty"}


# --- guessing and finding ---------------------------------------------------------------------------------------------


def test_wrong_tokens(db: Session, client: TestClient) -> None:
    w = world(db)
    allow(db)
    _, token = make(db, w.ana, now=utcnow())
    wrong = [None, "", "x", token[:-1], token + "a", token.swapcase(), "a" * 5000, "%00", "../" + token]
    for one in [*wrong, "é" * 10, "\x00"]:
        assert gone(db, one), one
    answers = [get(client, f"/link{path}", t) for t in wrong for path in ("", "/card.png", "/charts/0.svg")]
    assert {a.status_code for a in answers} == {404}
    assert {a.json()["error"]["message"] for a in answers} == {links.GONE}
    assert get(client, "/link", token).status_code == 200


def test_rate_limit(client: TestClient) -> None:
    """Counted before anything is looked up, together with the pictures and the embeds."""
    codes = {get(client, "/link", f"guess-{n}").status_code for n in range(119)}
    assert codes == {404}
    assert client.get(f"{URL}/embeds/ins_x.svg").status_code == 404
    assert get(client, "/link", "one more").status_code == 429
    assert client.get(f"{URL}/embeds/ins_x.svg").status_code == 429


def test_only_the_hash_is_stored(db: Session) -> None:
    w = world(db)
    allow(db)
    row, token = make(db, w.ana)
    assert len(token) >= 43  # 256 bits
    assert row.token_hash == hashlib.sha256(token.encode()).digest()
    stored = {c.name: getattr(row, c.name) for c in InsightsLink.__table__.columns}
    assert token not in json.dumps(stored, default=str)
    assert token not in json.dumps(links.out(db, w.ana, row), default=str)
    assert make(db, w.ana)[1] != token


def test_the_token_is_only_taken_from_the_header(db: Session, client: TestClient) -> None:
    w = world(db)
    allow(db)
    _, token = make(db, w.ana, now=utcnow())
    for path in (f"/link?token={token}", f"/link?X-Insights-Link={token}", f"/link/{token}"):
        assert client.get(f"{URL}{path}").status_code == 404
    client.cookies.set(links.HEADER, token)
    assert get(client, "/link").status_code == 404


def test_headers(db: Session, client: TestClient) -> None:
    w = world(db)
    allow(db)
    now = utcnow()
    _, card = make(db, w.ana, now=now)
    board = a_board(db, w.ana, {"type": "bar", **plays("month")})
    _, report = make(db, w.ana, Wanted("report", dashboard_id=board), now=now)
    for path, token, kind in (
        ("/link", card, "application/json"), ("/link/card.png", card, "image/png"), ("/link/card.svg", card, "image/svg+xml"),
        ("/link/charts/0.svg?dark=true", report, "image/svg+xml"), ("/link/charts/0.png", report, "image/png"),
    ):  # fmt: skip
        response = get(client, path, token)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].split(";")[0] == kind
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["x-robots-tag"] == "noindex, nofollow"
        assert response.headers["x-content-type-options"] == "nosniff"
        if kind.startswith("image"):
            assert response.headers["content-security-policy"].startswith("default-src 'none'")
    assert get(client, "/link/card.png", report).status_code == 404
    missing = get(client, "/link", "x")
    assert missing.headers["cache-control"] == "no-store"


def test_no_ids_and_no_places(db: Session, client: TestClient) -> None:
    """Nothing in any answer is an id, an address or the name somebody signs in with."""
    w = world(db)
    allow(db)
    board = a_board(db, w.ana, {"type": "bar", **plays("month")}, {"type": "stat", **plays()})
    everything = {"period": QUARTER, "show_name": True, "statistics": {k: {"on": True} for k in profile.STATISTICS}}  # fmt: skip
    profile.update(db, w.ana, visibility="public", config=profile.read_config(everything))
    report = Wanted("report", dashboard_id=board)
    for wanted in (a_card("favorite_track"), a_card("heatmap"), report, Wanted("profile", mode="live")):
        response = get(client, "/link", make(db, w.ana, wanted, now=utcnow())[1])
        body = response.text
        assert response.status_code == 200 and UUID.search(body) is None and '"ana"' not in body
        assert not re.search(r"https?:|/api/|artworks?[/_]|track_id|device", body), body[:500]


# --- after it was taken back ------------------------------------------------------------------------------------------


def test_revoked_at_once(db: Session, client: TestClient) -> None:
    w = world(db)
    allow(db)
    for mode in ("snapshot", "live"):
        row, token = make(db, w.ana, a_card(mode=mode), now=utcnow())
        for path in ("/link", "/link/card.svg"):
            assert get(client, path, token).status_code == 200
        links.revoke(db, w.ana, row.id)
        db.commit()
        db.refresh(row)
        assert row.snapshot is None and links.state_of(db, w.ana, row) == "revoked"
        for path in ("/link", "/link/card.svg"):  # the picture is still in the cache, and can't be reached
            assert get(client, path, token).status_code == 404
    assert links.revoke(db, w.ana, row.id) is None  # a second time takes it off the list
    db.commit()
    assert len(links.listing(db, w.ana)) == 1


def test_expired(db: Session) -> None:
    w = world(db)
    allow(db)
    row, token = make(db, w.ana, expires_at=NOW + timedelta(days=2))
    assert not gone(db, token, NOW + timedelta(days=2, seconds=-1))
    assert gone(db, token, NOW + timedelta(days=2))
    assert links.state_of(db, w.ana, row, now=NOW + timedelta(days=2)) == "expired"
    with pytest.raises(Conflict):
        links.update_link(db, w.ana, row.id, label="Again")  # by the real clock it ended long ago
    db.commit()
    tick.run(now=NOW + timedelta(days=3), only="links.ended")
    db.expire_all()
    assert row.snapshot is None


def test_turned_off_everywhere(db: Session) -> None:
    """Every switch, one after the other: each alone closes the link, and it opens again with the switch."""
    w = world(db)
    allow(db)
    row, token = make(db, w.ana)

    def sharing(on: bool) -> None:
        h.set_settings(db, public_sharing=on)

    def server(on: bool) -> None:
        h.set_settings(db, enabled=on)

    def person(on: bool) -> None:
        h.set_preferences(db, w.ana, enabled=on)

    def history(on: bool) -> None:
        w.ana.history_enabled = on

    def active(on: bool) -> None:
        w.ana.is_active = on

    assert not gone(db, token)
    for switch in (sharing, server, person, history, active):
        switch(False)
        db.commit()
        assert gone(db, token), switch.__name__
        assert links.state_of(db, w.ana, row, now=NOW) == "off"
        with pytest.raises(Forbidden):
            links.create(db, w.ana, a_card(), now=NOW)
        switch(True)
        db.commit()
        assert not gone(db, token), switch.__name__
    w.ana.roles = list(db.scalars(select(Role).where(Role.code == "restricted")))  # without insights.use
    db.commit()
    assert gone(db, token)


def test_deleted_with_the_person(db: Session) -> None:
    w = world(db)
    allow(db)
    _, token = make(db, w.ana)
    db.delete(w.ana)
    db.commit()
    assert gone(db, token) and db.scalar(select(InsightsLink.id)) is None


def test_expiry_limits(db: Session) -> None:
    w = world(db)
    allow(db)
    now = utcnow()
    row, token = make(db, w.ana, now=now)
    assert row.expires_at == now + timedelta(days=30)
    for until in (now, now - timedelta(days=1), now + timedelta(days=366)):
        with pytest.raises(ValidationFailed):
            links.create(db, w.ana, a_card(), expires_at=until, now=now)
    links.update_link(db, w.ana, row.id, expires_at=now + timedelta(days=300), label=" Mine ")
    db.commit()
    assert row.label == "Mine" and not gone(db, token, now + timedelta(days=299))
    h.set_settings(db, link_max_days=7)  # also for the links there are
    assert not gone(db, token, now + timedelta(days=6)) and gone(db, token, now + timedelta(days=8))
    assert make(db, w.ana, now=now)[0].expires_at == now + timedelta(days=7)
    with pytest.raises(ValidationFailed):
        links.update_link(db, w.ana, row.id, expires_at=now + timedelta(days=8))


def test_revoke_all(db: Session) -> None:
    w = world(db)
    allow(db)
    tokens = [make(db, u)[1] for u in (w.ana, w.ana, w.twin)]
    assert links.revoke_all(db, w.ana.id) == 2
    db.commit()
    assert [gone(db, t) for t in tokens] == [True, True, False]
    assert links.revoke_all(db) == 1
    db.commit()
    assert gone(db, tokens[2])


# --- another person's --------------------------------------------------------------------------------------------------


def test_another_persons_link(db: Session) -> None:
    w = world(db)
    allow(db)
    row, _ = make(db, w.ana)
    board = a_board(db, w.ana, {"type": "stat", **plays()})
    for call in (
        lambda: links.get(db, w.twin, row.id),
        lambda: links.revoke(db, w.twin, row.id),
        lambda: links.update_link(db, w.twin, row.id, label="x"),
        lambda: links.create(db, w.twin, Wanted("report", dashboard_id=board), now=NOW),
    ):
        with pytest.raises(NotFound):
            call()
    assert links.listing(db, w.twin) == []


# --- what numbers give away -------------------------------------------------------------------------------------------


def test_hidden_is_like_never_played(db: Session) -> None:
    """Every card and a report of Ana and of her twin are the same to the byte."""
    w = world(db)
    allow(db)
    shown: dict[str, list[str]] = {}
    for user in (w.ana, w.twin):
        board = a_board(
            db, user, {"type": "stat", **plays()}, {"type": "bar", **plays("month")}, {"type": "line", **plays("day")},
            {"type": "bar", **plays("weekday")},
        )  # fmt: skip
        kinds = [k for k in card_content.KINDS if k not in ("blend", "achievement")]
        for wanted in (*(a_card(k) for k in kinds), Wanted("report", dashboard_id=board)):
            made = links.preview(db, user, wanted, now=NOW)
            # both began to listen in January, so everything was new then: that card has nothing to say
            assert made["problems"] == [] or (wanted.card is not None and wanted.card.kind == "discovery"), made["problems"]  # fmt: skip
            shown.setdefault(user.username, []).append(json.dumps(made["page"], sort_keys=True))
    assert shown["ana"] == shown["twin"] and "Secret" not in "".join(shown["ana"])


def test_report_groupings(db: Session) -> None:
    """What would be a diary, or say how and where somebody listens, isn't in it, and the preview says why."""
    w = world(db)
    allow(db)
    board = a_board(
        db, w.ana, {"type": "line", **plays("day")}, {"type": "table", **plays("origin")},
        {"type": "table", **plays("day", "weekday")},
        {"type": "bar", "period": {"from": "2026-03-01", "to": "2026-03-14"}, **plays("weekday")},
        {"type": "bar", "period": {"from": "2026-03-01", "to": "2026-03-17"}, **plays("month")},
    )  # fmt: skip
    made = links.preview(db, w.ana, Wanted("report", dashboard_id=board), now=NOW)
    left = {x["widget"]: x["code"] for x in made["left_out"]}
    assert left == {"w1": "grouping", "w2": "diary", "w3": "too_short", "w4": "not_enough"}
    assert len(made["page"]["report"]["sections"][0]["blocks"]) == 1
    assert all(x["message"] == shared_pages.LEFT_OUT[x["code"]] for x in made["left_out"])


def test_filters_are_no_way_around_the_rules(db: Session) -> None:
    """A filter narrows a question as much as a grouping does: to one evening, to one song. The plays that count are those
    it leaves."""
    w = world(db)
    allow(db)

    def only(by: tuple[str, ...], field: str, value: str, **more: Any) -> dict[str, Any]:
        tree = {"field": field, "op": "eq", "value": value}
        query = {"dataset": "listening", "metrics": ["plays"], "dimensions": list(by), "filters": tree}
        return {"type": "table", "query": query, **more}

    alpha = str(w.lib["Alpha 1"].id)
    (artist,) = (a.artist_id for a in w.lib["Alpha 1"].artist_links)
    week = {"period": {"from": "2026-01-10", "to": "2026-01-31"}}
    asked = [
        only(("track",), "day", "2026-01-10"), only(("day",), "track", alpha), only(("hour",), "artist", str(artist)),
        only((), "month", "2026-03"), only((), "weekday", "1", **week),
        only(("month",), "track", alpha),
    ]  # fmt: skip
    made = links.preview(db, w.ana, Wanted("report", dashboard_id=a_board(db, w.ana, *asked)), now=NOW)
    left = {x["widget"]: x["code"] for x in made["left_out"]}
    assert left == {"w0": "diary", "w1": "diary", "w2": "diary", "w3": "not_enough", "w4": "too_short"}
    (kept,) = made["page"]["report"]["sections"][0]["blocks"]
    assert kept["chart"]["series"][0]["values"] == [27, 3, 0]


def test_periods_with_a_name_are_days_for_others(db: Session) -> None:
    """Eras are named after what somebody listened to, chapters by the person themselves."""
    w = world(db)
    allow(db)
    era = TimeMachineEra(
        user_id=w.ana.id, start_day=date(2026, 1, 1), end_day=date(2026, 1, 31), title="Secret era"
    )
    chapter = TimeMachineChapter(user_id=w.ana.id, title="Divorce", start_day=date(2026, 2, 1), end_day=date(2026, 2, 28))  # fmt: skip
    db.add_all([era, chapter])
    db.commit()
    for period, compare in ((chapter, era), (era, chapter)):
        specs = [{"spec": f"{'era' if x is era else 'chapter'}:{x.id}"} for x in (period, compare)]
        board = a_board(db, w.ana, {"type": "bar", **plays("month"), "period": specs[0], "compare": specs[1]})
        made = links.preview(db, w.ana, Wanted("report", dashboard_id=board), now=NOW)["page"]
        (block,) = made["report"]["sections"][0]["blocks"]
        assert block["chart"]["compared"] == ("January 2026" if compare is era else "February 2026")
        shown = json.dumps(made, default=str)
        assert "Secret" not in shown and "Divorce" not in shown


def test_what_is_personal_is_no_grouping() -> None:
    """A dimension or a number a dataset gets later isn't shown until somebody decides that it may be."""
    personal = {"device", "device_group", "client", "playlist", "collection", "import_source", "origin", "context_type", "source_kind",
                "network", "quality"}  # fmt: skip
    assert not personal & shared_pages.GROUPINGS
    assert not {"rating", "wall_ms"} & shared_pages.NUMBERS


def test_datasets_count_through_the_door(db: Session) -> None:
    """Every number of every dataset that may be asked for others, by everything it can be grouped by: Ana's is her
    twin's."""
    w = world(db)
    asked = 0
    for key in sorted(outside.DATASETS):
        ds = datasets.get(key)
        if ds is None:
            continue  # not on this server yet
        numbers = [m.key for m in ds.metrics if m.key in shared_pages.NUMBERS]
        groups = [d.key for d in ds.dimensions if d.key in shared_pages.GROUPINGS]
        for by in ((), *((g,) for g in groups)):
            for metric in numbers:
                query = {"dataset": key, "metrics": [metric], "dimensions": list(by), "limit": 100,
                         "period": {"from": "2026-01-01", "to": "2026-03-18"}}  # fmt: skip
                theirs, twins = (_numbers(db, user, query) for user in (w.ana, w.twin))
                assert theirs == twins, (key, by, metric)
                asked += theirs is not None
    assert asked >= 30


def _numbers(db: Session, user: User, query: dict[str, Any]) -> Any:
    try:
        found = engine.answer(outside.OutsideContext(db, user, now=NOW), InsightsQuery.model_validate(query))
    except ValidationFailed:
        return None  # a pair the dataset refuses
    plain = json.loads(json.dumps(found, default=str))
    return plain["rows"], plain["totals"], plain.get("coverage")


# --- changes of mind --------------------------------------------------------------------------------------------------


def test_frozen_follows_privacy(db: Session) -> None:
    """Made while nothing was hidden: from the moment something is, it shows nothing, and its owner is told."""
    w = world(db, hiding=False)
    allow(db)
    kept, frozen = make(db, w.ana, a_card("top_artists"))
    _, live = make(db, w.ana, a_card("top_artists", "live"))
    _, twins = make(db, w.twin, a_card("top_artists"))
    names = [e["title"] for e in links.opened(db, frozen, now=NOW)["card"]["content"]["entries"]]
    assert "Secret" in names
    hide(db, w)
    assert gone(db, frozen) and links.state_of(db, w.ana, kept, now=NOW) == "outdated"
    assert not gone(db, twins)  # nothing new is hidden there
    entries = links.opened(db, live, now=NOW)["card"]["content"]["entries"]
    assert [e["title"] for e in entries] == ["Alpha", "Beta", "Gamma"]
    row = now_playing.profile(db, w.ana.id)
    row.hidden_artist_ids, row.hidden_playlist_ids = [], []
    db.commit()
    assert not gone(db, frozen)  # nothing is hidden any more


@pytest.mark.parametrize("into", ["the other one", "the hidden one"])
def test_an_artist_that_becomes_a_hidden_one_closes_what_names_it(db: Session, into: str) -> None:
    """The library had the hidden artist twice, and the link names the other one."""
    from sonara.services.insights import merges

    w = world(db)
    allow(db)
    _, named = make(db, w.ana)
    assert "Alpha" in json.dumps(links.opened(db, named, now=NOW))
    hidden, other = (t.artist_links[0].artist_id for t in (w.secret["own"], w.lib["Alpha 1"]))
    source, target = (hidden, other) if into == "the other one" else (other, hidden)
    _, twins = make(db, w.twin)
    merges.merged(db, "artist", source, target)
    db.commit()
    assert now_playing.profile(db, w.ana.id).hidden_artist_ids == [target]
    assert gone(db, named) and not gone(db, twins)


def test_history_deleted(db: Session) -> None:
    """Links that counted deleted days are taken back; one about another time stays."""
    w = world(db)
    allow(db)
    january = {"kind": "top_tracks", "period": {"from": "2026-01-01", "to": "2026-01-31"}}
    _, kept = make(db, w.ana, Wanted("card", card=CardAsk.model_validate(january)))
    row, lost = make(db, w.ana)
    _, twins = make(db, w.twin)
    outside.history_deleted(db, w.ana.id, since=at(3, 1))
    db.commit()
    db.refresh(row)
    assert row.snapshot is None and row.revoked_at is not None
    assert not gone(db, kept) and gone(db, lost) and not gone(db, twins)
    outside.history_deleted(db, w.ana.id)
    db.commit()
    assert gone(db, kept) and not gone(db, twins)


def test_cards_that_count_from_the_beginning_go_with_earlier_days(db: Session) -> None:
    """The 100th play rests on the 99 before it, and what was new in March on what was played before."""
    w = world(db)
    allow(db)
    h.listen(
        db, w.ana, *(h.Listen(w.lib["Gamma 2"], at(3, 12, 8) + timedelta(minutes=4 * n)) for n in range(39))
    )
    achievements.check(db, w.ana, now=NOW)
    db.commit()
    plays = db.scalars(select(InsightsAchievement).where(InsightsAchievement.user_id == w.ana.id,
                                                         InsightsAchievement.key == "plays_100")).one()  # fmt: skip
    march = {"from": "2026-03-01", "to": "2026-03-31"}
    asked = {
        "kept": {"kind": "top_tracks", "period": march}, "new": {"kind": "discovery", "period": march},
        "hundred": {"kind": "achievement", "subject_id": str(plays.id)},
    }  # fmt: skip
    tokens = {
        name: make(db, w.ana, Wanted("card", card=CardAsk.model_validate(ask)))[1]
        for name, ask in asked.items()
    }
    said = links.opened(db, tokens["hundred"], now=NOW)
    assert "100 plays" in json.dumps(said)
    outside.history_deleted(db, w.ana.id, since=at(1, 2), until=at(1, 20))
    db.commit()
    assert {name: gone(db, token) for name, token in tokens.items()} == {
        "kept": False,
        "new": True,
        "hundred": True,
    }


def test_deleting_history_in_the_settings(db: Session, client: TestClient, app: Any) -> None:
    complete_setup(client)
    w = world(db)
    allow(db)
    _, token = make(db, w.ana, now=utcnow())
    api = login(TestClient(app), "ana", h.PASSWORD)
    assert get(client, "/link", token).status_code == 200
    done = api.delete("/api/v1/me/history")
    assert done.status_code < 300, done.text
    assert get(client, "/link", token).status_code == 404


# --- cost, and what is written down ----------------------------------------------------------------------------------


def test_counted_once(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """A live link is counted once a day, however many open it."""
    w = world(db)
    allow(db)
    _, token = make(db, w.ana, a_card("top_tracks", "live"))
    counted: list[int] = []
    build = card_content.build

    def counting(*args: Any, **how: Any) -> Any:
        counted.append(1)
        return build(*args, **how)

    monkeypatch.setattr(card_content, "build", counting)
    for hour in (13, 15, 23):
        links.opened(db, token, now=at(3, 18, hour))
        links.card_picture(db, token, "svg", now=at(3, 18, hour))
    assert counted == []  # it was already counted when the link was made
    links.opened(db, token, now=at(3, 19, 1))
    links.opened(db, token, now=at(3, 19, 2))
    assert len(counted) == 1


def test_uses(db: Session) -> None:
    w = world(db)
    allow(db)
    row, token = make(db, w.ana)
    assert links.out(db, w.ana, row)["uses"] == 0 and row.last_used_on is None
    for hour in (13, 14):
        links.opened(db, token, now=at(3, 18, hour))
    links.card_picture(db, token, "svg", now=NOW)  # the picture belongs to the visit
    db.commit()
    db.refresh(row)
    assert (row.uses, row.last_used_on) == (2, date(2026, 3, 18))


def test_audit(db: Session) -> None:
    w = world(db)
    allow(db)
    row, token = make(db, w.ana, label="For Ben")
    links.revoke(db, w.ana, row.id)
    db.commit()
    entries = db.scalars(
        select(AuditLog).where(AuditLog.target_type == "insights_link").order_by(AuditLog.created_at)
    ).all()
    assert [e.action for e in entries] == ["insights.link.create", "insights.link.revoke"]
    said = json.dumps([e.details for e in entries])
    assert not any(secret in said for secret in (token, "For Ben", "Alpha", "Spring"))


def test_only_so_many(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    w = world(db)
    allow(db)
    monkeypatch.setattr(links, "MAX_LINKS", 2)
    monkeypatch.setattr(links, "MAX_KEPT", 3)
    now = utcnow()
    first, _ = make(db, w.ana, now=now)
    make(db, w.ana, now=now)
    with pytest.raises(Conflict) as full:
        links.create(db, w.ana, a_card(), now=now)
    assert full.value.details == {"reason": "limit"}
    first_id = first.id
    links.revoke(db, w.ana, first_id)  # one that ended makes room ...
    for _ in range(2):
        newest, _ = make(db, w.ana, now=now)
        links.revoke(db, w.ana, newest.id)
    db.commit()
    assert len(links.listing(db, w.ana)) == 3  # ... and the oldest of those go from the list
    assert db.scalar(select(InsightsLink.id).where(InsightsLink.id == first_id)) is None


# --- in the API ------------------------------------------------------------------------------------------------------


def test_made_looked_at_and_taken_back(db: Session, client: TestClient, app: Any) -> None:
    complete_setup(client)
    world(db)
    api = login(TestClient(app), "ana", h.PASSWORD)
    body = {"kind": "card", "card": {"kind": "top_tracks", "period": QUARTER}, "design": "daylight"}
    refused = api.post(f"{MINE}/links", json=body)
    assert refused.status_code == 403 and refused.json()["error"]["details"] == {"reason": "public_sharing"}
    off = api.get(f"{MINE}/links").json()
    assert not off["available"] and "administrator" in off["reason"]
    allow(db)
    seen = api.post(f"{MINE}/links/preview", json=body).json()
    assert seen["problems"] == [] and seen["page"]["card"]["content"]["entries"][0]["title"] == "Alpha 1"
    drawn = api.client.post(f"{MINE}/links/picture?image=svg", json=body, headers=api._headers())
    assert drawn.headers["content-type"].startswith("image/svg+xml") and "Alpha 1" in drawn.text
    no_card = api.post(f"{MINE}/links/picture", json={"kind": "profile", "mode": "live"})
    assert no_card.status_code == 422 and "kind" in no_card.json()["error"]["details"]["fields"]
    changed = api.post(f"{MINE}/links", json={**body, "digest": "0" * 32})
    assert changed.status_code == 409 and changed.json()["error"]["details"]["reason"] == "changed"
    made = api.post(f"{MINE}/links", json={**body, "digest": seen["digest"], "label": "Friends"})
    assert made.status_code == 201, made.text
    token = made.json()["token"]
    assert made.json()["url"] == f"/shared#{token}" and made.headers["cache-control"] == "no-store"
    assert get(client, "/link", token).json() == seen["page"]
    assert get(client, "/link/card.svg", token).text == drawn.text  # what was shown before is what they get
    link = made.json()["link"]["id"]
    later = api.patch(f"{MINE}/links/{link}", json={"label": "Everybody"}).json()
    assert later["label"] == "Everybody" and later["uses"] == 1 and later["state"] == "active"
    assert later["card"] == "top_tracks" and later["last_used_on"] is not None
    (listed,) = api.get(f"{MINE}/links").json()["items"]
    assert listed == later and token not in json.dumps(listed)
    assert api.delete(f"{MINE}/links/{link}").json()["state"] == "revoked"
    assert get(client, "/link", token).status_code == 404
    assert api.delete(f"{MINE}/links/{link}").json() is None
    assert api.get(f"{MINE}/links").json()["items"] == []
