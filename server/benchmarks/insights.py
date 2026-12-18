"""Benchmark what Statistics, Rewind and Insights read (Phase 43): one heavy listener's counts and the reader.

Usage (from ``server/``, against an EMPTY database you don't need; it is migrated first)::

    SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_insights \\
        uv run python -m benchmarks.insights --events 1000000

The library and the person are those of ``benchmarks.timemachine`` (5,000 tracks, 12 years, Europe/Berlin, imported and
unmatched plays among them). With ``--described`` the native plays also say what plays from 1.15 on say: one of three
devices, what they were started from, quality, network, time at the clock and the parts heard, so ``listening_hours``
has realistic rows. A database that already has the benchmark's person is used as it is.

Measured in this process and against the database only (two warm-up runs, then the median and slowest of 5):

* counting: the full rebuild and the rebuild after one changed month;
* ``--part reader``: a year, the lifetime's overview numbers, streaks, hours by weekday, by device, a year's sessions;
* ``--part pages``: what the statistics page and Rewind ask for. It uses nothing newer than 1.14, so it also runs in a
  checkout of an older version, for comparing (copy this folder there).
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

from benchmarks.timemachine import seed, timed

# One device an hour, with what it plays from: rather like people listen than a new device for every song
DESCRIBE = """UPDATE listening_events e SET device_id = d.ids[1 + h.n % 3], client = 'web',
  context_type = (ARRAY['playlist', 'album', 'artist', NULL])[1 + h.n / 3 % 4],
  source_kind = (ARRAY['playlist', 'album', 'radio', 'autoplay', 'search'])[1 + h.n / 7 % 5],
  delivered = jsonb_build_object('lossless', h.n % 3 = 0, 'transcoded', h.n % 3 = 2,
    'network', CASE WHEN h.n % 3 = 2 THEN 'remote' ELSE 'local' END),
  wall_ms = e.played_ms + 1000, covered_ms = least(e.played_ms, e.duration_ms)
FROM (SELECT array_agg(id ORDER BY id) AS ids FROM devices WHERE user_id = :user_id) d,
  (SELECT id, abs(hashtext(to_char(started_at, 'YYYYMMDDHH24'))) % 9973 AS n FROM listening_events
   WHERE user_id = :user_id AND origin IS NULL) h
WHERE e.id = h.id"""


def describe(user_id: Any) -> None:
    from sqlalchemy import text

    from sonara.db.session import get_engine, session_scope
    from sonara.models import Device

    with session_scope() as db:
        db.add_all([Device(user_id=user_id, name=name, device_type=kind)
                    for name, kind in (("Desk", "desktop"), ("Phone", "mobile"), ("Kitchen", "speaker"))])  # fmt: skip
        db.flush()
        db.execute(text(DESCRIBE), {"user_id": user_id})
    with get_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as raw:
        raw.execute(text("VACUUM ANALYZE listening_events"))


def counting(db: Any, user: Any) -> list[tuple[str, str]]:
    from sonara.services.timemachine import aggregates, history

    rows = []
    aggregates.invalidate(
        db, user.id, everything=True, queue_job=False
    )  # also when an earlier run counted it
    db.commit()
    t0 = time.perf_counter()
    result = aggregates.rebuild_now(db, user)
    db.commit()
    rows.append((f"Counting everything ({result['months']} months)", f"{time.perf_counter() - t0:.1f} s"))
    year = history.scope(db, user, ensure=False).today.year - 3
    aggregates.invalidate_at(db, user.id, [datetime(year, 6, 15, 12, tzinfo=UTC)], queue_job=False)
    db.commit()
    t0 = time.perf_counter()
    aggregates.rebuild_now(db, user)
    db.commit()
    rows.append(("Counting one changed month again", f"{time.perf_counter() - t0:.2f} s"))
    return rows


def reader_reads(db: Any, user: Any) -> list[tuple[str, Callable[[], Any]]]:
    from sonara.services.timemachine import history, sessions

    sc = history.statistics_scope(db, user, ensure=False)
    bounds = history.first_last(db, sc)
    assert bounds is not None
    first, last = bounds
    year = sc.today.year - 3
    y = (date(year, 1, 1), date(year, 12, 31))

    def overview(start: date, end: date) -> None:
        """The numbers on top of a page: totals, different recordings, active days, the most active day, streaks."""
        days = history.days(db, sc, start, end)
        history.totals(db, sc, start, end, read=days)
        history.busiest(_by_day(days))
        history.streaks_of((d.day for d in days if d.plays), sc.today)

    def _by_day(rows: Any) -> Any:
        out: dict[date, Any] = {}
        for d in rows:
            out.setdefault(d.day, history.Counts()).add(d.counts())
        return out

    return [
        (f"Overview numbers of a year ({year})", lambda: overview(*y)),
        ("Overview numbers of a lifetime", lambda: overview(first, last)),
        ("Streaks of a lifetime", lambda: history.streaks(db, sc)),
        ("Hours by weekday, a year", lambda: history.hours(db, sc, *y)),
        ("Hours by weekday, a lifetime", lambda: history.hours(db, sc, first, last)),
        ("By device, a lifetime", lambda: history.hours(db, sc, first, last, by=("client_key",))),
        ("Top 50 artists of a year", lambda: history.artists(db, sc, *y)),
        ("Top 50 artists of a lifetime", lambda: history.artists(db, sc, first, last)),
        ("Sessions of a year (stored)", lambda: sessions.rows(db, sc, *y)),
        ("Sessions of a year (another gap, from plays)", lambda: sessions.rows(db, sc, *y, gap_min=45)),
    ]  # fmt: skip


def page_reads(db: Any, user: Any) -> list[tuple[str, Callable[[], Any]]]:
    from sonara.services import statistics as stats
    from sonara.services.rewind import report

    def period(**options: Any) -> Any:
        return stats.period(db, user, tz="Europe/Berlin", **options)

    year = datetime.now(UTC).year
    _, rewind = report.parse(db, user, str(year - 1), stats.zone("Europe/Berlin"))
    return [
        ("Statistics overview, all time", lambda: stats.overview(db, user, period(range_="all"))),
        ("Statistics overview, 30 days", lambda: stats.overview(db, user, period(range_="30d"))),
        ("Top tracks, all time", lambda: stats.top_tracks(db, user, period(range_="all"))),
        ("Top artists, last year", lambda: stats.top_artists(db, user, period(range_="365d"))),
        ("Daily history, last year", lambda: stats.history(db, user, period(range_="365d"), "day")),
        ("Wrapped, this year", lambda: stats.wrapped(db, user, period(year=year))),
        ("Rewind of last year, built", lambda: report.build(db, user, "year", rewind)),
    ]  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=1_000_000)
    parser.add_argument("--seed", type=int, default=41)
    parser.add_argument("--described", action="store_true", help="native plays say what 1.15's do")
    parser.add_argument("--part", choices=("counting", "reader", "pages"), action="append")
    args = parser.parse_args()
    parts = args.part or ["counting", "reader", "pages"]

    from sqlalchemy import func, select

    from sonara.db.migrations import upgrade_to_head
    from sonara.db.session import session_scope
    from sonara.models import ListeningEvent, User
    from sonara.services import events as realtime

    def no_realtime(*args: Any, **kwargs: Any) -> None:
        return None

    realtime.publish = no_realtime  # Redis isn't part of what's measured
    upgrade_to_head()
    rows: list[tuple[str, str]] = []
    with session_scope() as db:
        user_id = db.scalar(select(User.id).where(User.username == "tmbench"))
    if user_id is None:
        t0 = time.perf_counter()
        user_id = seed(args.events, random.Random(args.seed))  # noqa: S311 - reproducible test data, not security
        if args.described:
            describe(user_id)
        rows.append(("Seeding (not part of Sonara)", f"{time.perf_counter() - t0:.1f} s"))
    with session_scope() as db:
        user = db.get(User, user_id)
        assert user is not None
        n = db.scalar(select(func.count()).select_from(ListeningEvent)) or 0
        if "counting" in parts:
            rows += counting(db, user)
        for part, reads in (("reader", reader_reads), ("pages", page_reads)):
            for name, fn in reads(db, user) if part in parts else []:
                median, slowest = timed(fn, runs=5)
                rows.append((name, f"{median:.0f} ms ({slowest:.0f})"))
                db.rollback()
    print(f"\n{n:,} events over 12 years\n")
    print("| Measured | Time |")
    print("|---|---:|")
    for name, value in rows:
        print(f"| {name} | {value} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
