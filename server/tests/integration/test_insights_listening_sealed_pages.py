"""Phase 43, IP: the pages about listening when older plays are only left as sums (``services/timemachine/sealing.py``): a
random history says before and after that the same, but for what is gone with the single plays, which is null or said."""

from __future__ import annotations

import random
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.models import User
from sonara.services.insights import compare as comparisons
from sonara.services.insights import query as engine
from sonara.services.insights.listening import (
    albums,
    artists,
    asking,
    heatmaps,
    overview,
    plays,
    rankings,
    session_pages,
    tracks,
)
from sonara.services.insights.listening.asking import SESSIONS, Asked
from sonara.services.insights.listening.sittings import PER_SESSION, Sessions
from sonara.services.insights.query import CompareRequest, InsightsQuery, ItemsRequest, Period
from sonara.services.insights.scope import as_person
from sonara.services.timemachine import sealing
from tests import insights_helpers as h
from tests.insights_helpers import Listen
from tests.integration.test_insights_listening_sealed import sum_up
from tests.listening_questions import Music, about
from tests.listening_worlds import NOW, World, world
from tests.timemachine_helpers import rebuild_now

pytestmark = pytest.mark.integration
EDGE = date(2025, 11, 1)
LIFETIME = Period(preset="lifetime")
YEAR = Period.model_validate({"from": "2025-01-01", "to": "2025-12-31"})
OLD = Period.model_validate({"from": "2025-04-10", "to": "2025-09-20"})
NEW = Period.model_validate({"from": "2025-12-01", "to": "2026-03-31"})


@pytest.fixture(autouse=True)
def nothing_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asking.cache, "get", lambda key: None)


def listener(db: Session, seed: int) -> tuple[World, Music]:
    w = world(db, seed, events=320)
    music = about(db, w)
    rebuild_now(db, w.user, now=NOW)
    return w, music


def differences(was: Any, now: Any, at: str = "") -> Iterator[tuple[str, Any, Any]]:
    """Where two answers differ: ``(path, before, after)``."""
    if isinstance(was, dict) and isinstance(now, dict):
        for key in {**was, **now}:
            if key not in ("computed_at", "cached"):
                yield from differences(
                    was.get(key, "absent"), now.get(key, "absent"), f"{at}.{key}" if at else key
                )
    elif isinstance(was, list) and isinstance(now, list) and len(was) == len(now):
        for n, (a, b) in enumerate(zip(was, now, strict=True)):
            yield from differences(a, b, f"{at}[{n}]")
    elif was != now:
        yield at, was, now


def both_ways(
    db: Session, w: World, ask: Callable[[engine.Context], dict[str, Any]], edge: date = EDGE
) -> Any:
    """What a page says before and after the months before ``edge`` are summarized."""

    def asked() -> dict[str, Any]:
        with as_person(db, w.user):
            return ask(engine.context(db, w.user, now=NOW))

    was = asked()
    sum_up(db, w, edge)
    return list(differences(was, asked()))


def of_something(w: World, music: Music) -> dict[str, Callable[[engine.Context], dict[str, Any]]]:
    track = random.Random(w.user.username).choice(w.tracks)
    artist = uuid.UUID(music.said["artist"][track.id][0])
    other = next(uuid.UUID(a) for (a, *_) in music.said["artist"].values() if a != str(artist))
    out: dict[str, Callable[[engine.Context], dict[str, Any]]] = {}
    for name, period in (("ever", LIFETIME), ("year", YEAR), ("old", OLD), ("new", NEW)):
        asked = Asked(period, "previous", optional=True)
        out |= {
            f"overview {name}": lambda c, a=asked: overview.overview(c, a),
            f"artist {name}": lambda c, a=asked: artists.artist(c, a, artist),
            f"artists {name}": lambda c, a=asked: artists.compare(c, a, [artist, other]),
            f"album {name}": lambda c, a=asked: albums.album(c, a, track.album_id),
            f"track {name}": lambda c, a=asked: tracks.track(c, a, str(track.id)),
        }  # fmt: skip
    return out


def of_everything(w: World) -> dict[str, Callable[[engine.Context], dict[str, Any]]]:
    out: dict[str, Callable[[engine.Context], dict[str, Any]]] = {}
    for name, period in (("ever", LIFETIME), ("year", YEAR), ("old", OLD), ("new", NEW)):
        asked = Asked(period, "previous", optional=True)
        for kind in rankings.KINDS:
            out[f"ranking {kind} {name}"] = lambda c, a=asked, k=kind: rankings.ranking(c, a, k)
        for order in rankings.ORDERS:
            out[f"ranking by {order} {name}"] = lambda c, a=asked, o=order: rankings.ranking(
                c, a, "tracks", order=o
            )
        for kind in heatmaps.KINDS:
            out[f"heatmap {kind} {name}"] = lambda c, a=asked, k=kind: heatmaps.heatmap(
                c, a, k, metric="skip_rate"
            )
        for order in session_pages.ORDERS:
            out[f"sessions {order} {name}"] = lambda c, a=replace(asked, dataset=SESSIONS), o=order: (
                session_pages.session_list(c, a, order=o, limit=500)
            )
        for by in (*PER_SESSION, "length"):
            out[f"dataset sessions {by} {name}"] = lambda c, p=period, by=by: engine.answer(
                c,
                InsightsQuery(
                    dataset="sessions",
                    metrics=[m.key for m in Sessions.metrics][3:],
                    dimensions=[by],
                    period=p,
                    compare="previous" if p is not LIFETIME else None,
                ),
            )
        out[f"compare {name}"] = lambda c, p=period: comparisons.page(c, CompareRequest(period=NEW, to=p))
        out[f"history {name}"] = lambda c, a=asked: plays.history_page(c, a, limit=500)
    out["unfinished"] = lambda c: albums.unfinished(c)
    out["favorites"] = lambda c: tracks.unplayed_favorites(c, days=30)
    return out


# What a session's plays were isn't known any more
OF_A_SESSION = {
    "summarized": True,
    "artists": [],
    "genres": [],
    "different_artists": None,
    "different_genres": None,
}


@pytest.mark.parametrize("seed", [60, 61, 62])
def test_one_artist_album_or_track(db: Session, seed: int) -> None:
    w, music = listener(db, seed)
    pages = of_something(w, music)
    found = both_ways(db, w, lambda c: {name: ask(c) for name, ask in pages.items()})
    assert found == []


@pytest.mark.parametrize("seed", [63, 64, 65])
def test_everything_else(db: Session, seed: int) -> None:
    w, _ = listener(db, seed)
    pages = of_everything(w)
    found = both_ways(db, w, lambda c: {name: ask(c) for name, ask in pages.items()})
    other = []
    for at, was, now in found:
        page, _, rest = at.partition(".")
        if page.startswith("sessions ") and rest.rpartition(".")[2] in OF_A_SESSION:
            assert now == OF_A_SESSION[rest.rpartition(".")[2]]
        elif page.startswith("history ") and rest in ("items", "tracks", "kept_since"):
            if rest == "kept_since":
                assert was is None and now == EDGE.isoformat()
            if rest == "items":
                assert now == [play for play in was if play["day"] >= EDGE.isoformat()]
        elif page.startswith(("ranking playlists", "ranking collections")) and rest.endswith("warnings"):
            more = {w["code"] for w in now} - {w["code"] for w in was}
            assert more and more <= {"summarized", "comparison_summarized"}
        else:
            other.append((at, was, now))
    for row in other[:100]:
        print("(" + str(row)[:300])
    assert other == []


# --- by hand: January 2026 is summarized, February isn't ----------------------------------------------------------------

WEB, DESKTOP = {"client": "web"}, {"client": "desktop"}
BY_WEB = {"field": "client", "op": "eq", "value": "c:web"}
JANUARY, FEBRUARY = (date(2026, 1, 1), date(2026, 1, 31)), (date(2026, 2, 1), date(2026, 2, 28))
BOTH = (JANUARY[0], FEBRUARY[1])
SINCE = date(2026, 2, 1)


@dataclass
class Told:
    user: User
    music: h.Library
    ids: list[uuid.UUID]
    alpha: str
    beta: str


@pytest.fixture
def ana(db: Session) -> Told:
    """Alpha 1 three times in the browser on 5 January at 20:00, Beta 1 on the desktop on the 6th at 9:00. Alpha 1 twice in the
    browser on 10 February at 20:00, Beta 1 in the browser on the 11th at 9:00. Three minutes each."""
    user, music = h.make_user(db, "ana"), h.small_library(db)
    ids = h.listen(
        db, user, *(Listen(music["Alpha 1"], datetime(2026, 1, 5, 20, 4 * n), more=WEB) for n in range(3)),
        Listen(music["Beta 1"], datetime(2026, 1, 6, 9), more=DESKTOP),
        *(Listen(music["Alpha 1"], datetime(2026, 2, 10, 20, 4 * n), more=WEB) for n in range(2)),
        Listen(music["Beta 1"], datetime(2026, 2, 11, 9), more=WEB),
    )  # fmt: skip
    h.rebuild_now(
        db, user, now=h.NOW + timedelta(days=60)
    )  # (a month is counted for good once the next is over)
    while (month := sealing.first_open_month(db, user.id, SINCE)) is not None:
        assert sealing.seal(db, user, month).status == "sealed"
        db.commit()
    return Told(user, music, ids, str(music.artists["Alpha"]), str(music.artists["Beta"]))


def codes(answer: Mapping[str, Any]) -> set[str]:
    return {w["code"] for w in answer["warnings"]} & {"summarized", "comparison_summarized"}


def test_what_the_sums_know_together(db: Session, ana: Told) -> None:
    def ask(metrics: list[str], dimensions: list[str], **more: Any) -> dict[str, Any]:
        return h.ask(db, ana.user, metrics, dimensions, dataset="listening", period=BOTH, **more)

    hours = ask(["plays"], ["hour"])
    assert {k: v for k, v in h.rows(hours, "plays").items() if v} == {"20": 5, "9": 2} and not codes(hours)
    apps = ask(["plays", "listened_ms"], ["client", "month"])
    assert h.rows(apps, "plays") == {("c:web", "2026-01"): 3, ("c:web", "2026-02"): 3, ("c:desktop", "2026-01"): 1,
                                     ("c:desktop", "2026-02"): 0}  # fmt: skip
    artists_ = ask(["plays", "unique_tracks"], ["artist", "month"])
    assert h.rows(artists_, "plays") == {(ana.alpha, "2026-01"): 3, (ana.alpha, "2026-02"): 2, (ana.beta, "2026-01"): 1,
                                         (ana.beta, "2026-02"): 1}  # fmt: skip
    assert not codes(apps) and not codes(artists_) and artists_["basis"] == "measured"


def test_a_detail_of_a_recording_is_not_known(db: Session, ana: Told) -> None:
    """Grouped by it, the old plays are in "not known"; nothing is missing from the sum."""
    found = h.ask(db, ana.user, ["plays"], ["artist", "client"], dataset="listening", period=BOTH)
    assert h.rows(found, "plays") == {(ana.alpha, None): 3, (ana.alpha, "c:web"): 2, (ana.beta, "c:web"): 1,
                                      (ana.beta, None): 1}  # fmt: skip
    assert (
        h.totals(found) == {"plays": 7} and codes(found) == {"summarized"} and found["basis"] == "incomplete"
    )
    by_hour = h.ask(db, ana.user, ["plays"], ["artist", "month", "weekday"], dataset="listening", period=BOTH)
    assert not codes(by_hour)  # (a weekday is known from the day)
    by_hour = h.ask(
        db, ana.user, ["plays"], ["artist", "month", "hour"], dataset="listening", period=BOTH, limit=1
    )
    cells = h.rows(by_hour, "plays")
    assert cells[(ana.alpha, "2026-01", None)] == 3 and cells[(ana.alpha, "2026-01", "20")] is None
    assert cells[(ana.alpha, "2026-02", "20")] == 2 and cells[(ana.alpha, "2026-02", "9")] == 0


def test_a_filter_on_it_counts_the_newer_plays_only(db: Session, ana: Told) -> None:
    where = {"all": [BY_WEB, {"field": "artist", "op": "eq", "value": ana.alpha}]}
    asked = {"dataset": "listening", "filters": where}
    metrics = ["plays", "average_per_day", "unique_tracks", "active_days"]
    found = h.ask(db, ana.user, metrics, ["month"], period=BOTH, **asked)
    assert h.rows(found, "plays") == {"2026-01": None, "2026-02": 2}
    assert h.totals(found) == {
        "plays": 2,
        "average_per_day": round(360_000 / 28),
        "unique_tracks": 1,
        "active_days": 1,
    }
    assert codes(found) == {"summarized"} and found["basis"] == "incomplete"
    found = h.ask(db, ana.user, metrics, ["month"], period=JANUARY, **asked)
    assert h.rows(found, "plays") == {"2026-01": None} and h.totals(found) == dict.fromkeys(metrics)
    assert "too_little_data" not in {w["code"] for w in found["warnings"]}  # (how much there was isn't known)
    found = h.ask(db, ana.user, metrics, ["month"], period=FEBRUARY, **asked)
    assert h.totals(found)["plays"] == 2 and not codes(found)


def test_different_tracks_by_app(db: Session, ana: Told) -> None:
    """The plays with an app are known, and how many different tracks they were isn't."""
    found = h.ask(db, ana.user, ["plays", "unique_tracks", "replay_rate"], ["month"], dataset="listening", period=BOTH,
                  filters=BY_WEB)  # fmt: skip
    assert h.rows(found, "plays") == {"2026-01": 3, "2026-02": 3}
    assert h.rows(found, "unique_tracks") == {"2026-01": None, "2026-02": 2}
    assert h.totals(found) == {"plays": 6, "unique_tracks": None, "replay_rate": None}
    assert codes(found) == {"summarized"}


def test_beside_a_summarized_month(db: Session, ana: Told) -> None:
    def ask(dimensions: list[str], **more: Any) -> dict[str, Any]:
        compare = {"from": JANUARY[0].isoformat(), "to": JANUARY[1].isoformat()}
        return h.ask(
            db, ana.user, ["plays"], dimensions, dataset="listening", period=FEBRUARY, compare=compare, **more
        )

    found = ask(["artist"])
    assert h.rows(found, "plays", "previous") == {ana.alpha: 3, ana.beta: 1} and not codes(found)
    found = ask(["artist"], filters=BY_WEB)
    assert h.rows(found, "plays") == {ana.alpha: 2, ana.beta: 1}
    assert h.rows(found, "plays", "previous") == {ana.alpha: None, ana.beta: None}
    assert not any(row["values"]["plays"]["new"] for row in found["rows"])
    assert h.totals(found, "previous") == {"plays": 3} and codes(found) == {"comparison_summarized"}
    found = ask(["artist", "client"])
    assert h.rows(found, "plays", "previous") == {(ana.alpha, "c:web"): None, (ana.beta, "c:web"): None}
    assert h.totals(found, "previous") == {"plays": 4} and codes(found) == {"comparison_summarized"}


def test_the_recordings_behind_it_and_the_history(db: Session, ana: Told) -> None:
    period = {"from": BOTH[0].isoformat(), "to": BOTH[1].isoformat()}
    behind = h.tracks_behind(db, ana.user, ItemsRequest.model_validate(
        {"dataset": "listening", "filters": BY_WEB, "period": period}))  # fmt: skip
    assert [(i["title"], i["values"]["plays"]) for i in behind["items"]] == [("Alpha 1", 2), ("Beta 1", 1)]
    assert behind["summarized"]
    behind = h.tracks_behind(
        db, ana.user, ItemsRequest.model_validate({"dataset": "listening", "period": period})
    )
    assert [i["values"]["plays"] for i in behind["items"]] == [5, 2] and not behind["summarized"]

    def history(span: tuple[date, date], filters: Any = None) -> dict[str, Any]:
        asked = Asked(Period(from_=span[0], to=span[1]), filters=filters)
        return plays.history_page(engine.context(db, ana.user, now=h.NOW), asked)

    page = history(BOTH)
    assert len(page["items"]) == 3 and page["totals"]["plays"] == 7 and page["kept_since"] == "2026-02-01"
    page = history(BOTH, BY_WEB)  # the hours know the apps
    assert len(page["items"]) == 3 and page["totals"]["plays"] == 6 and not codes(page)
    page = history(BOTH, {"field": "outcome", "op": "eq", "value": "completed"})
    assert (
        page["totals"]["plays"] == 3 and codes(page) == {"summarized"} and page["kept_since"] == "2026-02-01"
    )
    page = history(JANUARY, {"field": "outcome", "op": "eq", "value": "completed"})
    assert page["items"] == [] and page["totals"] is None and codes(page) == {"summarized"}
    assert history(FEBRUARY)["kept_since"] is None


def test_a_session_of_which_only_the_sums_are_left(db: Session, ana: Told) -> None:
    c = engine.context(db, ana.user, now=h.NOW)
    page = session_pages.session_list(c, Asked(Period(from_=BOTH[0], to=BOTH[1]), dataset=SESSIONS))
    assert [(s["plays"], s["summarized"]) for s in page["items"]] == [
        (1, False),
        (2, False),
        (1, True),
        (3, True),
    ]
    assert page["totals"]["sessions"] == 4 and page["missing_days"] == 0
    with pytest.raises(NotFound) as gone:
        session_pages.session(c, ana.ids[0])
    assert gone.value.details == {"reason": "summarized"}
    assert len(session_pages.session(c, ana.ids[4])["plays"]) == 2
