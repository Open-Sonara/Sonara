"""Phase 43, IP: what other people see of old plays that are only left as sums (``services/timemachine/sealing.py``). The
hidden ones can't be told apart from the others any more, so more is left out than was hidden, and never less."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import ListeningEvent, User
from sonara.services import statistics
from sonara.services.insights import card_content, links, outside, scope, shared_pages
from sonara.services.insights.links import Wanted
from sonara.services.insights.query import datasets
from sonara.services.timemachine import sealing
from tests.insights_helpers import Listen, listen, private_session, rebuild_now
from tests.insights_sharing_helpers import NOW, World, allow, at, world
from tests.integration.test_insights_links import _numbers, a_board, a_card
from tests.integration.test_insights_links import plays as counted
from tests.integration.test_insights_outside import TZ, seen

pytestmark = pytest.mark.integration
# Days with something that can't be told apart: a private session, or a play started from a playlist (one that Ana hides)
UNSURE = (date(2026, 1, 12), date(2026, 2, 10), date(2026, 2, 12))


def _sum_up(db: Session, user: User) -> None:
    """January and February 2026 are only left as sums; March isn't."""
    rebuild_now(db, user, now=NOW + timedelta(days=60))  # (a month is counted for good once the next is over)
    while (month := sealing.first_open_month(db, user.id, date(2026, 3, 1))) is not None:
        found = sealing.seal(db, user, month)
        assert found.status == "sealed", found
        db.commit()
    left = db.scalars(select(ListeningEvent.started_at).where(ListeningEvent.user_id == user.id))
    assert min(left) >= at(3, 1, 0)


def test_no_hidden_play_is_in_a_number(db: Session) -> None:
    w = world(db)
    before = seen(db, w.twin)
    for day in UNSURE:  # what is left out of Ana's months is the twin's whole day
        start = datetime.combine(day, time.min, TZ)
        private_session(db, w.twin, start, start + timedelta(hours=23, minutes=59))
    for user in (w.ana, w.twin):
        _sum_up(db, user)
    theirs, twins = seen(db, w.ana), seen(db, w.twin)
    assert theirs == twins
    assert theirs["totals"]["plays"] == 61 - 3 and theirs["tracks"][0] == ("Alpha 1", 29, 29 * 180_000)
    for day, counts in theirs["days"].items():
        assert counts["plays"] == before["days"][day]["plays"], day
    assert not {d.isoformat() for d in UNSURE} & set(theirs["days"])


@pytest.mark.parametrize(("first", "last"), [
    (date(2026, 1, 1), date(2026, 1, 31)), (date(2026, 2, 9), date(2026, 2, 13)), (date(2026, 2, 20), date(2026, 3, 5)),
])  # fmt: skip
def test_in_every_part_of_the_time(db: Session, first: date, last: date) -> None:
    w = world(db)
    for day in UNSURE:
        start = datetime.combine(day, time.min, TZ)
        private_session(db, w.twin, start, start + timedelta(hours=23, minutes=59))
    for user in (w.ana, w.twin):
        _sum_up(db, user)
    assert seen(db, w.ana, first, last) == seen(db, w.twin, first, last)


def test_no_day_stands_out(db: Session) -> None:
    """Of summarized plays others learn the day only: a day whose hours were missing would be one with something hidden."""
    w = world(db)
    _sum_up(db, w.ana)
    with scope.as_person(db, w.ana):
        sc = outside.scope_for(db, w.ana, now=NOW, ensure=False)
        period = statistics.days_period("custom", date(2026, 1, 1), date(2026, 2, 28), TZ)
        hours = statistics.Reading(db, w.ana, period, sc=sc).hours
    assert {hour for hour, counted in hours.items() if counted.plays} <= {-1}


def test_the_persons_own_numbers_hold_all_of_it(db: Session) -> None:
    w = world(db)
    with scope.as_person(db, w.ana):
        period = statistics.days_period("custom", date(2026, 1, 1), date(2026, 3, 18), TZ)
        counted = statistics.Reading(db, w.ana, period, sc=scope.listening_scope(db, w.ana, now=NOW)).totals()
    db.commit()
    _sum_up(db, w.ana)
    with scope.as_person(db, w.ana):
        again = statistics.Reading(db, w.ana, period, sc=scope.listening_scope(db, w.ana, now=NOW)).totals()
    assert again == counted


def test_a_month_with_nothing_but_a_hidden_playlist(db: Session) -> None:
    w = world(db, plays=False, rebuild=False)
    from_list = {"context_type": "playlist", "context_id": w.playlist.id}
    listen(db, w.ana, Listen(w.lib["Alpha 1"], at(1, 5)), Listen(w.lib["Beta 2"], at(1, 8), more=from_list),
           Listen(w.lib["Gamma 1"], at(3, 5)))  # fmt: skip
    _sum_up(db, w.ana)
    assert [t[0] for t in seen(db, w.ana)["tracks"]] == ["Alpha 1", "Gamma 1"]


def _both_summed(db: Session) -> World:
    """Ana's and the twin's January and February are sums, and of both the same days are left out."""
    w = world(db)
    for day in UNSURE:
        start = datetime.combine(day, time.min, TZ)
        private_session(db, w.twin, start, start + timedelta(hours=23, minutes=59))
    for user in (w.ana, w.twin):
        _sum_up(db, user)
    return w


def test_every_number_of_every_dataset(db: Session) -> None:
    """As ``test_insights_links.py`` asks them, with summarized months, over all of it and in the middle of one: nothing
    of a private session comes back into a number, a group or a coverage."""
    w = _both_summed(db)
    asked = 0
    for key in sorted(outside.DATASETS):
        ds = datasets.get(key)
        assert ds is not None
        numbers = [m.key for m in ds.metrics if m.key in shared_pages.NUMBERS]
        groups = [d.key for d in ds.dimensions if d.key in shared_pages.GROUPINGS]
        for by in ((), *((g,) for g in groups)):
            for metric in numbers:
                for first in ("2026-01-01", "2026-02-10"):
                    query = {"dataset": key, "metrics": [metric], "dimensions": list(by), "limit": 100,
                             "period": {"from": first, "to": "2026-03-18"}}  # fmt: skip
                    theirs, twins = (_numbers(db, user, query) for user in (w.ana, w.twin))
                    assert theirs == twins, (key, by, metric, first)
                    asked += theirs is not None
    assert asked >= 60


def test_every_card_and_a_report(db: Session) -> None:
    w = _both_summed(db)
    allow(db)
    shown: dict[str, list[str]] = {}
    for user in (w.ana, w.twin):
        board = a_board(
            db, user, {"type": "stat", **counted()}, {"type": "bar", **counted("month")}, {"type": "line", **counted("day")},
            {"type": "bar", **counted("weekday")},
        )  # fmt: skip
        kinds = [k for k in card_content.KINDS if k not in ("blend", "achievement")]
        for wanted in (*(a_card(k) for k in kinds), Wanted("report", dashboard_id=board)):
            page = links.preview(db, user, wanted, now=NOW)["page"]
            shown.setdefault(user.username, []).append(json.dumps(page, sort_keys=True))
    assert shown["ana"] == shown["twin"] and "Secret" not in "".join(shown["ana"])
