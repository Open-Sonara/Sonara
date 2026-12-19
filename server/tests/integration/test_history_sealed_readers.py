"""Phase 43, IP: what else reads somebody's whole history. Statistics, recommendations, Discover, Blend, collections, the library's
use and the bin count plays that are only left in sums as they counted the single ones. Of a day with a private session
nothing is left for other people: which of its plays were private isn't known any more."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Favorite,
    ImportedPlayStatistic,
    ListeningEvent,
    ReleaseEdition,
    ReleaseGroup,
    Track,
    User,
)
from sonara.services import imported_history, privacy, private_sessions, statistics
from sonara.services.blend import discover, influence
from sonara.services.blend.taste import build as taste_build
from sonara.services.collections import enroll
from sonara.services.discovery import library_index, recommend
from sonara.services.discovery import profile as profiles
from sonara.services.external_discovery import engine as external
from sonara.services.insights.library import utilization
from sonara.services.insights.library.checks import Reader
from sonara.services.migrate import automation
from sonara.services.quality import insights as quality
from sonara.services.timemachine import sealing
from sonara.services.vault import recycle_purge
from sonara.services.versions import views
from sonara.services.watch import insights as watch
from tests import insights_helpers as h
from tests import insights_library_helpers as lib
from tests.blend_helpers import make_blend, member
from tests.insights_helpers import Listen

pytestmark = pytest.mark.integration
MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)


def _old(day: int, hour: int = 12) -> datetime:
    """That day of a month about 500 days ago."""
    month = (utcnow() - 500 * DAY).date().replace(day=1)
    return datetime.combine(month.replace(day=day), time(hour), tzinfo=UTC)


@pytest.fixture
def ana(db: Session) -> dict[str, Any]:
    """Ana, 500 days ago: Alpha and Gamma three times on the 5th, Alpha twice in a private session on the 12th and Beta that
    evening, an import knows Alpha once and Delta twice on the 20th. Three days ago: Alpha and Beta, Delta twice, and two
    that are new: Echo three times and Fox twice."""
    user = h.make_user(db, "ana")
    source = h.make_source(db, user)
    songs = {t: h.song(db, t, artist=f"{t} band", album=f"{t} album") for t in ("Alpha", "Beta", "Gamma", "Delta", "Echo", "Fox")}  # fmt: skip
    alpha, beta, gamma, delta, echo, fox = songs.values()
    lately = (utcnow() - 3 * DAY).replace(hour=9)
    h.listen(
        db, user,
        *(Listen(track, _old(5) + n * 10 * MINUTE + offset * HOUR) for offset, track in ((0, alpha), (2, gamma)) for n in range(3)),
        *(Listen(alpha, _old(12) + n * 10 * MINUTE) for n in range(2)), Listen(beta, _old(12, 20)),
        Listen(alpha, _old(20), source=source), *(Listen(delta, _old(20, 15) + n * HOUR, source=source) for n in range(2)),
        *(Listen(track, lately + n * 10 * MINUTE) for n, track in enumerate((alpha, beta, delta, delta, echo, echo, echo, fox, fox))),
    )  # fmt: skip
    h.private_session(db, user, _old(12) - MINUTE, _old(12) + HOUR)
    h.rebuild_now(db, user)
    privacy.rebuild_track_statistics(db, user.id)
    db.commit()
    return {"user": user, "source": source, "lately": lately, **songs}


def _summarize(db: Session, user: User) -> None:
    before = sealing.border(utcnow().date(), 400)
    while (month := sealing.first_open_month(db, user.id, before)) is not None:
        assert sealing.seal(db, user, month).status == "sealed"
        db.commit()
    db.expire_all()
    singles = db.scalar(
        select(func.count()).where(ListeningEvent.user_id == user.id, ListeningEvent.started_at < before)
    )
    assert singles == 0


def _titles(db: Session, found: dict[uuid.UUID, Any]) -> dict[str, Any]:
    names = dict(db.execute(select(Track.id, Track.title)).all())
    return {names[k]: v for k, v in found.items()}


def _answers(db: Session, ana: dict[str, Any], work: Any) -> dict[str, Any]:
    """What each reader says now."""
    user = ana["user"]
    reading = statistics.Reading(db, user, statistics.period(db, user, range_="all"))
    edge = reading.edge()
    assert edge is not None and reading.starts_at is not None
    index = library_index.load(db)
    profile = profiles.build(db, user, index)
    own = enroll._listening(db, user)
    usage = Reader(db, user, now=utcnow())
    return {
        "versions": _titles(db, views.composition_plays(db, user, work.id)),
        "begins": reading.starts_at.date(),
        "first play": (edge.track_id, edge.at, edge.day, edge.timed),
        "imported": {s["id"]: s["events"] for s in imported_history.overview(db, user)["sources"]},
        "an import": automation.has_imported_listening(db, user.id),
        "enroll": _titles(db, {t: (int(n), int(ms)) for t, n, ms in db.execute(
            select(own.c.track_id, own.c.play_count, own.c.total_listened_ms))}),
        "repeat rewind": set(recommend.repeat_rewind(db, index, profile, user).track_ids),
        "new artists": {s.name for s in external.taste(db, user).seeds if s.why == "recent"},
        "downloads": utilization._downloads(usage),
        "bin": recycle_purge._shared(db, [ana["Alpha"].id, ana["Gamma"].id])["plays"],
    }  # fmt: skip


def test_the_person_sees_the_same(db: Session, ana: dict[str, Any]) -> None:
    work = h.work(db, "The song", ana["Alpha"], ana["Beta"])
    lib.downloaded(db, ana["user"], ana["Gamma"], _old(1))
    before = _answers(db, ana, work)
    assert before["versions"] == {"Alpha": 7, "Beta": 2}
    assert before["begins"] == _old(5).date()
    assert before["first play"] == (ana["Alpha"].id, _old(5), _old(5).date(), True)
    assert before["imported"] == {str(ana["source"].id): 3} and before["an import"]
    assert before["enroll"] == {"Alpha": (6, 6 * 180_000), "Beta": (2, 2 * 180_000), "Gamma": (3, 3 * 180_000),
                                "Delta": (2, 2 * 180_000), "Echo": (3, 3 * 180_000), "Fox": (2, 2 * 180_000)}  # fmt: skip
    assert before["repeat rewind"] == {str(ana["Gamma"].id)}
    assert before["new artists"] == {"Fox band"}  # (Echo's is the one they play most)
    assert before["downloads"]["played"] == 1 and before["downloads"]["median_wait_s"] == (4 * DAY + 2 * HOUR).total_seconds()  # fmt: skip
    assert before["bin"] == 10
    _summarize(db, ana["user"])
    assert _answers(db, ana, work) == before


def test_only_summarized_plays(db: Session, ana: dict[str, Any]) -> None:
    """Nothing but sums is left of an import, and of what somebody played."""
    user = ana["user"]
    _summarize(db, user)
    db.execute(delete(ListeningEvent).where(ListeningEvent.user_id == user.id))
    db.execute(delete(ImportedPlayStatistic).where(ImportedPlayStatistic.user_id == user.id))
    h.rebuild_now(db, user)
    assert automation.has_imported_listening(db, user.id)
    start = statistics.Reading(db, user, statistics.period(db, user, range_="all")).starts_at
    assert start == _old(5, 0)  # only the day is known
    reason = quality._listening(db, user, _old(1), _old(28))[1]
    assert reason["reason"] == quality.SUMMARIZED and not reason["available"]


def test_private_sessions_of_summarized_months(db: Session, ana: dict[str, Any]) -> None:
    user, (alpha, beta) = ana["user"], (f"t:{ana[t].id}" for t in ("Alpha", "Beta"))
    day = _old(12).date()

    def private() -> dict[str, tuple[date, int, int]]:
        return {
            p.key: (p.day, p.events, p.plays) for p in private_sessions.plays(db, user.id, "UTC", None, None)
        }

    def taste(*, with_private: bool) -> dict[str, tuple[int, date | None, date | None]]:
        rd = taste_build.reading(db, user, with_private=with_private)
        rows = taste_build._read(db, user, rd, with_private=with_private).windows["earlier"]
        return {k: (r.plays, r.first_on, r.last_on) for k, r in rows.items() if k in (alpha, beta)}

    all_of_them = {alpha: (6, _old(5).date(), _old(20).date()), beta: (1, day, day)}
    assert private() == {alpha: (day, 2, 2)}
    assert taste(with_private=True) == all_of_them
    assert taste(with_private=False) == {
        alpha: (4, _old(5).date(), _old(20).date()),
        beta: (1, day, day),
    }

    _summarize(db, user)
    assert private() == {alpha: (day, 2, 2), beta: (day, 1, 1)}  # the whole day
    assert taste(with_private=True) == all_of_them
    assert taste(with_private=False) == {alpha: (4, _old(5).date(), _old(20).date())}


def test_a_blend_knows_who_played_it_before(db: Session, ana: dict[str, Any]) -> None:
    """A track somebody played years ago isn't new to them, and nobody introduced it to them."""
    user, ben = ana["user"], h.make_user(db, "ben")
    blend = make_blend(db, user, ben, sharing={"historical": True})
    me = member(db, blend, user)
    tracks = {t: ana[t] for t in ("Alpha", "Beta", "Gamma")}
    finder = discover._Finder.__new__(discover._Finder)
    finder.db, finder.blend, finder.now = db, blend, utcnow()
    facts: Any = [SimpleNamespace(track_id=t.id, external_id=None, key=name) for name, t in tracks.items()]

    def first() -> dict[str, date]:
        found, _ = influence._listens(db, me, user, {t.id for t in tracks.values()})
        return _titles(
            db, {k: v.first_at.astimezone(UTC).date() for k, v in found.items() if v.first_at is not None}
        )

    assert first() == {"Alpha": _old(5).date(), "Beta": _old(12).date(), "Gamma": _old(5).date()}
    assert finder._played(facts) == {"Alpha", "Beta", "Gamma"}
    _summarize(db, user)
    db.execute(
        delete(ListeningEvent).where(ListeningEvent.track_id == ana["Beta"].id)
    )  # only played on the private day
    db.commit()
    assert first() == {"Alpha": _old(5).date(), "Gamma": _old(5).date()}
    assert finder._played(facts) == {"Alpha", "Gamma"}


def test_the_whole_library(db: Session, ana: dict[str, Any]) -> None:
    """Played by anybody: somebody who had a private session is counted from single plays and from the days without one."""
    for name in ("ben", "cleo"):
        other = h.make_user(db, name)
        lib.played(db, other, {name: (ana["Echo"], 1, ana["lately"])})

    def played() -> tuple[int, dict[str, int]]:
        anybody = utilization._Anybody(db)
        plays = anybody.plays
        return len(anybody.people), _titles(
            db, dict(db.execute(select(plays.c.track_id, plays.c.plays)).all())
        )

    assert played() == (3, {"Alpha": 5, "Beta": 2, "Gamma": 3, "Delta": 4, "Echo": 5, "Fox": 2})
    _summarize(db, ana["user"])
    assert played() == (3, {"Alpha": 5, "Beta": 1, "Gamma": 3, "Delta": 4, "Echo": 5, "Fox": 2})
    db.execute(delete(ListeningEvent).where(ListeningEvent.user_id == ana["user"].id))
    imported_history.save(db, ana["user"], {"statistics": False})
    db.commit()
    assert played() == (3, {"Alpha": 3, "Gamma": 3, "Echo": 2})


def test_a_release_isnt_first_heard_now(db: Session, ana: dict[str, Any]) -> None:
    user = ana["user"]
    group = ReleaseGroup(title="Alpha album", title_key="alpha album", first_release_date=_old(1).date().isoformat(),
                         date_precision="day")  # fmt: skip
    db.add(group)
    db.flush()
    db.add(ReleaseEdition(title="Alpha album", release_group_id=group.id, album_id=ana["Alpha"].album_id))
    db.commit()

    def cards(low: datetime) -> list[dict[str, Any]]:
        return watch._playback_cards(db, user.id, low, utcnow(), UTC, {group.id: _old(1)}, {group.id: group})

    for _ in range(2):
        assert cards(utcnow() - 30 * DAY) == []  # a play of three days ago isn't the first
        (card,) = cards(_old(1))
        assert card["type"] == "watch_release_to_listen" and card["median_days"] == 4
        _summarize(db, user)


def test_nobody_pays_for_it(db: Session, ana: dict[str, Any]) -> None:
    """Without summarized plays nothing more is read than whether there are any."""
    assert sealing.recordings(db, ana["user"]) == []
    assert db.scalars(select(Favorite.entity_id)).all() == []
    assert sealing.private_plays(db, ana["user"].id, "UTC", None, None) == []
