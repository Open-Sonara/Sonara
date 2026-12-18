"""One count everywhere (Phase 43): for random histories the statistics page, Rewind, Time Machine and the reader give the
same totals, plays, tracks, artists, most active day and streaks as a plain Python count of the definitions, in months
and years, over clock changes and while a period is running. Then Rewind's own rules: what it compares with, night
listening, the days of plays known only to the day, and what happens to stored reports.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import Artist, RewindReport, User
from sonara.services import privacy, statistics
from sonara.services.rewind import collections, quiz, report
from sonara.services.timemachine import history, jobs, periods
from sonara.services.timemachine import rewind as saved
from sonara.services.timemachine import stats as timemachine
from tests.listening_worlds import NOW, PERIODS, Counted, World, run_of, world
from tests.timemachine_helpers import (
    Play,
    forget_rollups,
    make_source,
    make_track,
    make_user,
    rebuild_now,
    seed_events,
)

pytestmark = pytest.mark.integration

NEW_YORK = "America/New_York"
KEYS = (
    "2025",
    "2026",
    "2025-Q4",
    "2025-03",
    "2026-06",
    "2025-W44",
    "2026-W25",
    "all",
    "2025-03-20..2025-11-05",
)


def at(module: ModuleType, monkeypatch: pytest.MonkeyPatch, now: datetime) -> None:
    monkeypatch.setattr(module, "utcnow", lambda: now)


@pytest.fixture
def mid_june(monkeypatch: pytest.MonkeyPatch) -> datetime:
    """Today is :data:`NOW` wherever listening is counted."""
    for module in (statistics, history, report, saved):
        at(module, monkeypatch, NOW)
    return NOW


def listening(events: list[Counted], first: date, last: date, w: World) -> dict[str, Any]:
    """What everybody should say of these days, counted one play at a time."""
    inside = [e for e in events if first <= e.day <= last]
    per_day: dict[date, list[int]] = defaultdict(lambda: [0, 0])
    artists: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    tracks: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    credits = {t.id: [f"Artist {n % 5}", *(["Guest"] if n % 6 == 0 else [])] for n, t in enumerate(w.tracks)}
    for e in inside:
        add = (int(e.is_play), e.play.played_ms or 0)
        in_library = e.play.track is not None
        names = credits[e.play.track.id] if in_library else []  # type: ignore[union-attr]
        for slot in (per_day[e.day], *(artists[a] for a in names), *([tracks[e.key]] if in_library else [])):
            slot[0] += add[0]
            slot[1] += add[1]
    played = {e.key for e in inside if e.is_play}
    days = {d for d, (plays, _) in per_day.items() if plays}
    run, run_start = run_of(days)
    top = min(per_day.items(), key=lambda i: (-i[1][1], -i[1][0], i[0]), default=None)
    ranked = sorted(
        (a for a, (plays, _) in artists.items() if plays), key=lambda a: (-artists[a][0], -artists[a][1], a)
    )
    return {
        "plays": sum(e.is_play for e in inside), "listened": sum(e.play.played_ms or 0 for e in inside),
        "tracks": len(played), "unmatched": sum(1 for k in played if not k.startswith("t:")), "active_days": len(days),
        "completed": sum(e.completed for e in inside), "skips": sum(e.skipped for e in inside),
        "artists": len(ranked), "top_artist": (ranked[0], *artists[ranked[0]]) if ranked else None,
        "top_track_plays": max((plays for plays, _ in tracks.values()), default=0),
        "busiest": (top[0], *top[1]) if top else None, "streak": (run, run_start),
        "known_hours": Counter(e.hour for e in inside if e.is_play and not e.day_only),
    }  # fmt: skip


def name_of(db: Session, artist_id: Any) -> str:
    found = db.get(Artist, artist_id)
    assert found is not None
    return found.name


def from_statistics(db: Session, user: User, p: statistics.Period) -> dict[str, Any]:
    over = statistics.overview(db, user, p)
    top, tracks = statistics.top_artists(db, user, p, limit=1), statistics.top_tracks(db, user, p, limit=1)
    day = statistics.busiest_day(db, user, p)
    run = over["longest_streak"]
    hours = {int(h["key"]): h["plays"] for h in statistics.history(db, user, p, "hour") if h["plays"]}
    return {
        "plays": over["plays"], "listened": over["listening_ms"], "tracks": over["tracks"],
        "unmatched": over["unmatched_tracks"], "active_days": over["active_days"], "completed": over["completed"],
        "skips": over["skips"], "artists": over["artists"],
        "top_artist": (top[0]["artist"].name, top[0]["plays"], top[0]["listening_ms"]) if top else None,
        "top_track_plays": tracks[0].plays if tracks else 0,
        "busiest": (date.fromisoformat(day["key"]), day["plays"], day["listening_ms"]) if day else None,
        "streak": (run["days"], date.fromisoformat(run["start"]) if run["start"] else None), "known_hours": hours,
    }  # fmt: skip


def from_time_machine(db: Session, user: User, first: date, last: date) -> dict[str, Any]:
    sc = history.scope(db, user, ensure=False)
    said = timemachine.period_statistics(
        db, user, sc, periods.Period("x", "range", first, last, "Those days", "range")
    )
    t, top, day = said["totals"], said["top"]["artists"], said["busiest_day"]
    run = history.streaks(db, sc, first, last)
    return {"plays": t["plays"], "listened": t["listened_ms"], "tracks": t["recordings"], "active_days": t["active_days"],
            "artists": t["artists"], "top_artist": (top[0]["name"], top[0]["plays"], top[0]["listened_ms"]) if top else None,
            "busiest": (date.fromisoformat(day["day"]), day["plays"], day["listened_ms"]) if day else None,
            "streak": (run.longest, run.longest_start)}  # fmt: skip


def from_rewind(db: Session, user: User, kind: str, p: statistics.Period) -> dict[str, Any]:
    data = report.build(db, user, kind, p)
    t = data["totals"]
    out = {"plays": t["plays"], "listened": t["listening_ms"], "tracks": t["tracks"], "unmatched": t["unmatched_tracks"],
           "active_days": t["active_days"], "completed": t["completed"], "skips": t["skips"],
           "artists": t["artists"]}  # fmt: skip
    if not data["available"]:
        return out
    cards = {c["type"]: c for c in data["cards"]}
    if (top := cards.get("top_artist")) is not None:
        out["top_artist"] = (top["artist"]["name"], top["plays"])
    if (day := cards.get("busiest_day")) is not None:
        out["busiest"] = (date.fromisoformat(day["date"]), day["plays"])
    if (run := cards.get("longest_streak")) is not None:
        out["streak"] = (run["days"], date.fromisoformat(run["start"]))
    night = sum(n for hour, n in listening_hours(db, user, p).items() if hour in report.NIGHT_HOURS)
    known = sum(listening_hours(db, user, p).values())
    assert data["metrics"]["timed_plays"] == known
    assert data["metrics"]["night_share"] == pytest.approx(night / known if known else 0, abs=1e-4)
    return out


def listening_hours(db: Session, user: User, p: statistics.Period) -> dict[int, int]:
    return {h: c.plays for h, c in statistics.Reading(db, user, p).hours.items()}


def agree(said: dict[str, Any], want: dict[str, Any], who: str) -> None:
    for name, value in said.items():
        expected = want[name]
        if who.startswith("Rewind") and isinstance(value, tuple) and name in ("top_artist", "busiest"):
            expected = expected[: len(value)]  # its cards give minutes, not milliseconds
        assert value == expected, f"{who}: {name}"


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.usefixtures("mid_june")
def test_statistics_rewind_time_machine_and_the_reader_agree(db: Session, seed: int) -> None:
    w = world(db, seed)
    for how in ("raw events", "rollups"):
        if how == "raw events":
            forget_rollups(db, w.user)
        else:
            rebuild_now(db, w.user, now=NOW)
        for key in KEYS:
            kind, p = report.parse(db, w.user, key, report.user_zone(db, w.user), now=NOW)
            want = listening(w.events, p.first_day, p.last_day, w)
            where = f"{key} ({how})"
            agree(from_statistics(db, w.user, p), want, f"Statistics, {where}")
            agree(from_time_machine(db, w.user, p.first_day, p.last_day), want, f"Time Machine, {where}")
            agree(from_rewind(db, w.user, kind, p), want, f"Rewind, {where}")
        ever = statistics.period(db, w.user, range_="all", now=NOW)
        whole = statistics.Reading(db, w.user, ever)
        assert len(whole.rows) > 10  # with everything read, the same first tracks as when only they are
        for order in ("plays", "time", "skips"):
            assert statistics.top_tracks(db, w.user, ever, order=order, limit=3) == whole.top_tracks(order, 3)


@pytest.mark.parametrize("seed", range(4))
def test_months_days_and_first_days_of_recordings(db: Session, seed: int) -> None:
    w = world(db, seed)
    for how in ("raw events", "rollups"):
        if how == "raw events":
            forget_rollups(db, w.user)
        else:
            rebuild_now(db, w.user, now=NOW)
        sc = history.statistics_scope(db, w.user, ensure=False, now=NOW)
        first_days: dict[str, date] = {}
        for e in w.events:
            if e.is_play:
                first_days[e.key] = min(first_days.get(e.key, e.day), e.day)
        assert history.first_days(db, sc, sorted(first_days)) == first_days, how
        for span in PERIODS:
            inside = [e for e in w.events if span[0] <= e.day <= span[1]]
            monthly: dict[tuple[str, date], list[Any]] = defaultdict(lambda: [0, 0, set()])
            daily: Counter[tuple[str, date]] = Counter()
            for e in inside:
                row = monthly[(e.key, e.day.replace(day=1))]
                row[1] += e.play.played_ms or 0
                if e.is_play:
                    row[0] += 1
                    row[2].add(e.day)
                    daily[(e.key, e.day)] += 1
            got = {(r.key, r.month): [r.plays, r.listened_ms, set(history.days_in([{r.month: r.days}]))]
                   for r in history.recording_months(db, sc, *span)}  # fmt: skip
            assert got == dict(monthly), (how, span)
            # the most plays in one day, each recording's first such day, library recordings only
            best: dict[str, tuple[int, date]] = {}
            for (key, day), n in daily.items():
                if (
                    n >= 2
                    and key.startswith("t:")
                    and (key not in best or (-n, day) < (-best[key][0], best[key][1]))
                ):
                    best[key] = (n, day)
            want = sorted(
                ((n, day, key) for key, (n, day) in best.items()), key=lambda r: (-r[0], r[1], r[2])
            )[:5]
            assert [(d.plays, d.day, d.key) for d in history.most_in_a_day(db, sc, *span, limit=5)] == want, (
                how,
                span,
            )
            night = history.recordings(db, sc, *span, only=history.Only(hours=report.NIGHT_HOURS))
            late = Counter(e.key for e in inside if e.is_play and e.hour in report.NIGHT_HOURS)
            assert {r.key: r.plays for r in night} == dict(late), (how, span)


# --- what Rewind compares and counts --------------------------------------------------------------------------------


def eastern(day: date, hour: int = 12, minute: int = 0) -> datetime:
    from zoneinfo import ZoneInfo

    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=ZoneInfo(NEW_YORK)).astimezone(UTC)


def each(track: Any, first: date, days: int, *, hour: int = 12, **options: Any) -> list[Play]:
    return [Play(eastern(first + timedelta(days=n), hour), track, **options) for n in range(days)]


def card(data: dict[str, Any], kind: str) -> dict[str, Any] | None:
    return next((c for c in data["cards"] if c["type"] == kind), None)


def test_the_period_before_is_one_of_the_calendar(db: Session) -> None:
    user = make_user(db, "ana", tz="Europe/Berlin")
    zone = report.user_zone(db, user)

    def before(key: str) -> tuple[date, date]:
        kind, p = report.parse(db, user, key, zone, now=NOW)
        previous = report.previous(kind, p)
        assert previous is not None
        return previous.first_day, previous.last_day

    # the clocks change on 30 March and 26 October: those weeks have 167 and 169 hours, and 7 days
    assert before("2025-W13") == (date(2025, 3, 17), date(2025, 3, 23))
    assert before("2025-W14") == (date(2025, 3, 24), date(2025, 3, 30))
    assert before("2025-W43") == (date(2025, 10, 13), date(2025, 10, 19))
    assert before("2025-W44") == (date(2025, 10, 20), date(2025, 10, 26))
    assert before("2025-03-28..2025-04-06") == (date(2025, 3, 18), date(2025, 3, 27))
    assert before("2025-Q1") == (date(2024, 10, 1), date(2024, 12, 31))
    assert before("2024-03") == (date(2024, 2, 1), date(2024, 2, 29))


@pytest.mark.usefixtures("mid_june")
def test_a_running_period_is_compared_with_the_same_part_of_the_one_before(db: Session) -> None:
    user = make_user(db, "ana", tz=NEW_YORK)
    song = make_track(db, "Song", artist="Ana")
    seed_events(db, user, [
        *each(song, date(2025, 1, 1), 20, played_ms=60_000),  # 20 minutes by 15 June…
        *each(song, date(2025, 8, 1), 100, played_ms=60_000),  # …and 100 more later that year
        *each(song, date(2026, 2, 1), 30, played_ms=60_000),
    ])  # fmt: skip
    running = report.get(db, user, "2026")
    assert running["compared_with"] == {
        "first_day": "2025-01-01",
        "last_day": "2025-06-15",
        "same_part": True,
    }
    time = card(running, "listening_time")
    assert time is not None and (time["minutes"], time["previous_minutes"]) == (30, 20)
    assert (
        statistics.wrapped(db, user, statistics.period(db, user, year=2026, now=NOW))["previous_listening_ms"]
        == 1_200_000
    )
    # June so far against the first fifteen days of May; a period that is over, against all of the one before
    kind, june = report.parse(db, user, "2026-06", report.user_zone(db, user), now=NOW)
    may = report.previous(kind, june)
    assert may is not None
    part = statistics.same_part(june, may, date(2026, 6, 15))
    assert (part.first_day, part.last_day) == (date(2026, 5, 1), date(2026, 5, 15))
    kind, year = report.parse(db, user, "2025", report.user_zone(db, user), now=NOW)
    earlier = report.previous(kind, year)
    assert earlier is not None and statistics.same_part(year, earlier, date(2026, 6, 15)) == earlier
    # 29 February has no day of its own the year before
    leap = statistics.days_period("2028", date(2028, 1, 1), date(2028, 12, 31), report.user_zone(db, user))
    normal = statistics.days_period(
        "previous", date(2027, 1, 1), date(2027, 12, 31), report.user_zone(db, user)
    )
    assert statistics.same_part(leap, normal, date(2028, 2, 29)).last_day == date(2027, 2, 28)


def test_plays_known_only_to_the_day_have_no_night_and_stay_on_their_day(db: Session) -> None:
    user = make_user(db, "ana", tz=NEW_YORK)
    song, other = make_track(db, "Song", artist="Ana"), make_track(db, "Other", artist="Ben")
    source = make_source(db, user, "Spotify")
    imported = [Play(date(2020, 1, 1) + timedelta(days=n), song, source=source) for n in range(30)]
    seed_events(
        db,
        user,
        [*imported, *each(other, date(2020, 2, 1), 10, hour=13), *each(other, date(2020, 2, 11), 2, hour=23)],
    )
    data = report.get(db, user, "2020")
    assert (data["metrics"]["timed_plays"], data["metrics"]["night_share"]) == (12, round(2 / 12, 4))
    hour = card(data, "top_hour")
    assert hour is not None and hour["hour"] == 13
    first = card(data, "first_track")
    assert first is not None and (first["date"], first["timed"], first["track"]["title"]) == (
        "2020-01-01",
        False,
        "Song",
    )
    last = card(data, "last_track")
    assert last is not None and (last["date"], last["timed"]) == ("2020-02-12", True)
    # New Year's Day is in January, though its midnight in UTC is still December in New York
    known = report.periods(db, user)
    assert [(y["year"], [m["month"] for m in y["months"]]) for y in known["years"]] == [(2020, [2, 1])]
    assert known["weeks"][-1]["key"] == "2020-W01"
    late = collections.snapshot(
        db, user, "year", report.parse(db, user, "2020", report.user_zone(db, user))[1]
    )
    assert late["late_night"] == [str(other.id)]
    # its discoveries were first played in 2020, and nothing is known from before
    assert set(late["discoveries"]) == {str(song.id), str(other.id)}


def test_forgotten_favorites_were_not_played_lately(db: Session) -> None:
    user = make_user(db, "ana", tz=NEW_YORK)
    gone, back, spring = (make_track(db, name, artist="Ana") for name in ("Gone", "Back", "Spring"))
    seed_events(db, user, [*each(gone, date(2023, 5, 1), 30), *each(back, date(2023, 7, 1), 30),
                           *each(spring, date(2023, 9, 1), 30), *each(back, date(2024, 11, 5), 3),
                           *each(spring, date(2024, 3, 1), 3)])  # fmt: skip
    zone = report.user_zone(db, user)
    year = report.parse(db, user, "2024", zone)[1]
    # 2024's last three months are what counts: "Spring" was played in March, then not again
    raw = collections._forgotten(statistics.Reading(db, user, year))
    assert raw == [gone.id, spring.id]
    month = report.parse(db, user, "2024-11", zone)[1]  # a short period: all of it
    assert collections._forgotten(statistics.Reading(db, user, month)) == [
        spring.id,
        gone.id,
    ]  # (33 plays and 30)


def test_quiz_answers_use_the_days_that_are_known(db: Session) -> None:
    user = make_user(db, "ana", tz=NEW_YORK)
    tracks = [make_track(db, f"Song {n}", artist=f"Artist {n}") for n in range(5)]
    source = make_source(db, user, "Spotify")
    seed_events(
        db, user, [Play(date(2019, 3, 1) + timedelta(days=n), t, source=source) for n, t in enumerate(tracks)]
    )
    _, p = report.parse(db, user, "2019", report.user_zone(db, user))
    question = quiz.generate(db, user, p, "normal", 1, ("timeline",), seed=3, clips=False)[0]
    assert question["type"] == "timeline"
    right = question["choices"][question["answer"]]["label"]
    number = int(right.split(" —")[0].split(" ")[-1])
    assert f"on {date(2019, 3, 1) + timedelta(days=number)};" in question["explanation"]


# --- whose days, and what becomes of stored reports -----------------------------------------------------------------


def test_the_saved_time_zone_wins_over_the_apps(db: Session) -> None:
    saved_zone, none = make_user(db, "ana", tz="Asia/Kolkata"), make_user(db, "ben")
    assert statistics.zone_for(db, saved_zone, NEW_YORK).key == "Asia/Kolkata"
    assert statistics.zone_for(db, saved_zone).key == "Asia/Kolkata"
    assert statistics.zone_for(db, none, NEW_YORK).key == NEW_YORK
    assert statistics.zone_for(db, none).key == "UTC"
    with pytest.raises(ValidationFailed):
        statistics.zone_for(db, saved_zone, "Mars/Olympus")


def test_reports_counted_before_are_kept_and_say_so(db: Session) -> None:
    user = make_user(db, "ana", tz=NEW_YORK)
    song = make_track(db, "Song", artist="Ana")
    seed_events(db, user, each(song, date(2024, 5, 1), 12))
    assert report.get(db, user, "2024")["counted_before"] is None
    stored = db.scalar(select(RewindReport).where(RewindReport.user_id == user.id))
    assert stored is not None and stored.scope_key == ""
    stored.data = {**stored.data, "version": 2, "totals": {**stored.data["totals"], "plays": 999}}
    db.commit()
    kept = report.get(db, user, "2024")
    assert (kept["counted_before"], kept["totals"]["plays"], kept["stored"]) == ("1.15", 999, True)
    assert [i["counted_before"] for i in report.archive(db, user)] == ["1.15"]
    fresh = report.get(db, user, "2024", regenerate=True)
    assert (fresh["counted_before"], fresh["totals"]["plays"]) == (None, 12)


def test_deleting_history_takes_the_reports_it_was_counted_in(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    ana, ben = make_user(db, "ana", tz=NEW_YORK), make_user(db, "ben", tz=NEW_YORK)
    song = make_track(db, "Song", artist="Ana")
    plays = [
        *each(song, date(2022, 5, 1), 20),
        *each(song, date(2023, 5, 1), 20),
        *each(song, date(2024, 5, 1), 20),
    ]
    for user in (ana, ben):
        seed_events(db, user, plays)
        for key in ("2022", "2023", "2024", "2024-05", "2024-Q1"):
            report.get(db, user, key)
    both_years = periods.Period(
        "2022-01-01..2023-12-31", "range", date(2022, 1, 1), date(2023, 12, 31), "Two years", "range"
    )
    then = periods.Period("2024", "year", date(2024, 1, 1), date(2024, 12, 31), "2024", "year")
    kept = saved.save(db, ana, both_years, "The good years").id
    gone = saved.save(db, ana, then, "2024").id
    db.commit()

    def keys_of(user: User) -> set[str]:
        db.expire_all()
        rows = db.scalars(
            select(RewindReport).where(RewindReport.user_id == user.id, RewindReport.kind != "custom")
        )
        return {r.period_key for r in rows}

    assert keys_of(ana) == keys_of(ben) == {"2022", "2023", "2024", "2024-05"}
    since = eastern(date(2023, 5, 11))
    assert privacy.delete_history(db, ana, since=since) == 30
    db.commit()
    assert keys_of(ana) == {"2022"} and keys_of(ben) == {"2022", "2023", "2024", "2024-05"}
    assert db.get(RewindReport, gone) is None
    # what is left is counted when it's opened again
    assert report.get(db, ana, "2023")["totals"]["plays"] == 10
    waiting = next(i for i in saved.list_saved(db, ana)["items"] if i["id"] == str(kept))
    assert (waiting["recounting"], waiting["plays"], waiting["title"]) == (True, None, "Rewind: Two years")
    queued: list[Any] = []
    monkeypatch.setattr(
        saved.jobs, "create_or_get", lambda _db, kind, **o: queued.append((kind, o)) or (None, True)
    )
    opened = saved.get(db, ana, kept)  # two years are counted in a job
    assert opened["recounting"] and not opened["available"] and opened["counted_before"] is None
    assert [(k, o["params"]["save"]) for k, o in queued] == [("rewind", {"rebuild": str(kept)})]
    monkeypatch.undo()
    job, _ = jobs.create_or_get(
        db, "rewind", user_id=ana.id, job_key="again", params=queued[0][1]["params"], enqueue=False
    )
    db.commit()
    jobs.run(job.id)
    db.expire_all()
    done = saved.get(db, ana, kept)
    assert (done["recounting"], done["totals"]["plays"], done["label"]) == (False, 30, "The good years")
    assert done["historical"]["title"] == "Rewind: Two years"

    assert privacy.delete_history(db, ana, since=None) == 30
    db.commit()
    assert keys_of(ana) == set() and db.get(RewindReport, kept) is None and len(keys_of(ben)) == 4


def test_a_deletion_applied_again_after_a_restore_takes_the_old_reports(db: Session) -> None:
    """Vault brings back a backup from before a deletion and deletes again: what was made since stays."""
    from sonara.services.vault import deletions

    ana = make_user(db, "ana", tz=NEW_YORK)
    song = make_track(db, "Song", artist="Ana")
    seed_events(db, ana, [*each(song, date(2023, 5, 1), 20), *each(song, date(2024, 5, 1), 20)])
    for key in ("2023", "2024"):
        report.get(db, ana, key)
    deleted_at = report.utcnow() - timedelta(days=2)
    old = db.scalar(select(RewindReport).where(RewindReport.period_key == "2023"))
    assert old is not None
    old.generated_at = deleted_at - timedelta(days=1)
    db.commit()
    deletions._apply_history(db, {"user_id": str(ana.id)}, deleted_at, replaced=True)
    db.commit()
    db.expire_all()
    assert list(db.scalars(select(RewindReport.period_key).where(RewindReport.user_id == ana.id))) == ["2024"]
