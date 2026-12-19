"""Phase 43, IP: what Sonara recommended to somebody, and deleting, keeping, summarizing and downloading it. It's remembered
by IB (``services/insights/discovery/offers.py``); here is what becomes of it with the history it belongs to."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import ListeningEvent, RecommendationOffer, RecommendationOfferDay, User, UserPreferences
from sonara.services import privacy as personal
from sonara.services import restrictions
from sonara.services.insights import privacy, retention
from sonara.services.insights.discovery import offers
from sonara.services.insights.discovery.offers import Offer
from sonara.services.insights.selection import Selection
from sonara.services.settings import InsightsRetention
from sonara.services.timemachine import history, sealing
from tests import insights_helpers as h
from tests.insights_helpers import Listen

pytestmark = pytest.mark.integration
DAY = timedelta(days=1)


@pytest.fixture
def two(db: Session) -> dict[str, Any]:
    """Ana and Ben each got Alpha and its artist recommended ten days ago, and Beta two days ago; there is a sum for a day
    forty days ago. They played both songs on these days."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    alpha, beta = h.song(db, "Alpha", artist="One"), h.song(db, "Beta", artist="Two")
    one, now = alpha.artist_links[0].artist_id, utcnow().replace(microsecond=0)
    for user in (ana, ben):
        h.listen(db, user, Listen(alpha, now - 10 * DAY, more={"client": "web"}), Listen(beta, now - 2 * DAY))
        offers.record(db, user, "mix", [Offer(f"t:{alpha.id}", "daily_mix", "daily-1"), Offer(f"a:{one}", "daily_mix", "daily-1")],
                      now=now - 10 * DAY - timedelta(hours=1))  # fmt: skip
        offers.record(db, user, "mix", [Offer(f"t:{beta.id}", "daily_mix", "daily-1")], now=now - 2 * DAY - timedelta(hours=1))  # fmt: skip
        db.execute(insert(RecommendationOfferDay).values(
            user_id=user.id, day=(now - 40 * DAY).date(), surface="mix", algorithm="daily_mix", algorithm_version=1,
            providers=[], offered=7, shown=7, selected=2))  # fmt: skip
    db.commit()
    names = {f"t:{alpha.id}": "Alpha", f"t:{beta.id}": "Beta", f"a:{one}": "One"}
    return {"ana": ana, "ben": ben, "alpha": alpha, "beta": beta, "one": one, "now": now, "names": names}


def _left(db: Session, two: dict[str, Any], user: User) -> tuple[set[str], int]:
    db.expire_all()
    keys = db.scalars(select(RecommendationOffer.recording_key).where(RecommendationOffer.user_id == user.id))
    days = (
        select(func.count())
        .select_from(RecommendationOfferDay)
        .where(RecommendationOfferDay.user_id == user.id)
    )
    return {two["names"][k] for k in keys}, int(db.scalar(days) or 0)


ALL = {"Alpha", "Beta", "One"}


@pytest.mark.parametrize(("chosen", "stays"), [
    ("everything", (set(), 0)),
    ("last days", ({"Alpha", "One"}, 1)),
    ("long ago", ({"Alpha", "Beta", "One"}, 0)),
    ("one song", ({"Beta", "One"}, 1)),  # the sums name no music, so they can't be about the song
    ("one artist", ({"Beta"}, 1)),
    ("one app", (ALL, 1)),  # nobody was recommended anything *on* an app
])  # fmt: skip
def test_they_go_with_the_history(
    db: Session, two: dict[str, Any], chosen: str, stays: tuple[set[str], int]
) -> None:
    ana, now = two["ana"], two["now"]
    selection = {
        "everything": Selection(), "last days": Selection(since=now - 3 * DAY), "long ago": Selection(until=now - 30 * DAY),
        "one song": Selection(tracks=(two["alpha"].id,)), "one artist": Selection(artists=(two["one"],)),
        "one app": Selection(clients=("web",)),
    }[chosen]  # fmt: skip
    shown = {a["code"]: a["count"] for a in privacy.preview(db, ana, selection).also}
    db.commit()
    assert _left(db, two, ana) == (ALL, 1)
    done = {a["code"]: a["count"] for a in privacy.delete(db, ana, selection).also}
    db.commit()
    assert shown["recommendations"] == done["recommendations"] == len(ALL - stays[0])
    assert _left(db, two, ana) == stays and _left(db, two, two["ben"]) == (ALL, 1)


def test_applied_again_it_spares_what_came_later(db: Session, two: dict[str, Any]) -> None:
    before = two["now"] - 5 * DAY
    assert offers.history_deleted(db, two["ana"].id, before=before, dry_run=True) == 2
    offers.history_deleted(db, two["ana"].id, before=before)
    db.commit()
    assert _left(db, two, two["ana"]) == ({"Beta"}, 0) and _left(db, two, two["ben"]) == (ALL, 1)


def test_they_go_with_all_my_analytics(db: Session, two: dict[str, Any]) -> None:
    ana = two["ana"]
    h.set_preferences(db, ana, taste_since="2026-01-01", record_outcomes=False)
    counts = {a["code"]: a["count"] for a in privacy.delete_analytics(db, ana).also}
    db.commit()
    assert counts["recommendations"] == 3 and _left(db, two, ana) == (set(), 0)
    assert _left(db, two, two["ben"]) == (ALL, 1)
    kept = db.get_one(UserPreferences, ana.id).preferences["insights"]
    # what they decided about their taste and about what may be recorded stays
    assert (kept["taste_since"], kept["record_outcomes"]) == ("2026-01-01", False)
    assert "default_period" not in kept
    assert offers.record(db, ana, "mix", [Offer("t:1", "daily_mix", "daily-1")]) == 0


def test_the_download_names_them(db: Session, two: dict[str, Any]) -> None:
    ana = two["ana"]
    rude = h.song(db, "Rude", artist="One", explicit=True)
    offers.record(db, ana, "mix", [Offer(f"t:{rude.id}", "daily_mix", "daily-1")], now=two["now"] - DAY)
    db.commit()

    def told() -> dict[str, Any]:
        return json.loads("".join(personal.export(db, ana.id)))  # type: ignore[no-any-return]

    found = told()
    assert {(r.get("title"), r.get("artists")) for r in found["recommendations"]} == {
        ("Alpha", "One"), ("Beta", "Two"), (None, "One"), ("Rude", "One")}  # fmt: skip
    assert [(d["offered"], d["selected"]) for d in found["recommendation_days"]] == [(7, 2)]
    ana = db.get_one(User, ana.id)  # the export let go of what it read
    ana.restrictions = {"hide_explicit": True}
    db.commit()
    restrictions.apply(db, ana)
    limited = told()
    assert len(limited["recommendations"]) == 3 and "Rude" not in json.dumps(limited)


OLD = history.month_start(utcnow().date() - timedelta(days=800))


@pytest.fixture
def old(db: Session) -> dict[str, Any]:
    """In a month long ago: three songs recommended, one played from the list, one skipped there, one left alone; and a song
    that was heard for the first time from a playlist, with an import that knew another."""
    ana = h.make_user(db, "ana")
    songs = [h.song(db, f"Old {n}", artist="One") for n in range(5)]
    at = datetime(OLD.year, OLD.month, 5, 9, tzinfo=UTC)
    offers.record(db, ana, "mix", [Offer(f"t:{t.id}", "daily_mix", "daily-1") for t in songs[:3]], now=at)
    offers.shown(db, ana, [("mix", "daily-1")], now=at)
    of_mix = {"source_kind": "mix", "source_ref": "daily-1"}
    h.listen(
        db, ana, Listen(songs[0], at + timedelta(minutes=5), more=of_mix), Listen(songs[1], at + timedelta(minutes=9), 2_000, more=of_mix),
        Listen(songs[3], at + timedelta(hours=1), more={"source_kind": "playlist"}),
        Listen(songs[4], at + timedelta(hours=2), source=h.make_source(db, ana)), Listen(songs[0], at + 3 * DAY),
        Listen(songs[0], datetime.combine(utcnow().date() - 5 * DAY, at.timetz())),
    )  # fmt: skip
    h.rebuild_now(db, ana)
    return {"ana": ana, "period": (OLD, history.month_end(OLD))}


def _limits(db: Session, **days: int | None) -> None:
    h.set_settings(db, retention={**InsightsRetention().model_dump(), **days})


def test_what_became_of_them_is_summed_up_before_the_plays_are(
    db: Session, old: dict[str, Any], dispatched: Any
) -> None:
    ana = old["ana"]
    metrics = ["offered", "shown", "selected", "played", "skipped", "not_chosen"]

    def asked() -> dict[str, Any]:
        return h.totals(h.ask(db, ana, metrics, dataset="recommendations", period=old["period"], now=None))

    before = asked()
    assert before == {"offered": 3, "shown": 3, "selected": 2, "played": 1, "skipped": 1, "not_chosen": 1}
    _limits(db, raw_plays=500)
    retention.start(db)
    db.commit()
    assert h.run_jobs_inline(dispatched)[0] == "completed"
    db.expire_all()
    assert db.scalar(select(func.count(ListeningEvent.id))) == 1  # the one of last week
    assert db.scalar(select(func.count()).select_from(RecommendationOffer)) == 0
    assert asked() == before


def test_first_listens_of_a_summarized_month(db: Session, old: dict[str, Any]) -> None:
    ana = old["ana"]

    def asked(by: str, metric: str = "new_tracks") -> dict[Any, Any]:
        found = h.ask(db, ana, [metric], [by], dataset="discovery", period=old["period"], now=None)
        return {k: v for k, v in h.rows(found, metric).items() if v}

    def said() -> list[dict[Any, Any]]:
        return [asked(by) for by in ("day", "artist", "origin", "weekday")]

    before = said()
    assert asked("source") and before[2] == {"sonara": 2, "imported": 1}
    assert sealing.seal(db, ana, OLD).status == "sealed"
    db.commit()
    assert said() == before
    assert set(asked("source")) == {None}  # what it was started from isn't known any more
