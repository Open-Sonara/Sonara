"""Benchmark Sonara Time Machine (Phase 41) with one heavy listener.

Usage (from ``server/``, against an EMPTY database you don't need; it is migrated first)::

    SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_tm \\
        uv run python -m benchmarks.timemachine --events 1000000

Seeds a library of 5,000 tracks and one person (``tmbench``, time zone Europe/Berlin) with N listening events over 12
years written with ``COPY``: 88 % native plays, 10 % imported from one source (a quarter of them known only to the day,
half without a duration), 2 % unmatched imported plays known only by title and artist. Then measures, in this process
and against the database only (no HTTP): the full rollup rebuild, a rebuild after one month changed, and the main reads
(two warm-up runs, then the median and slowest of 7): a year's timeline, a year's and a month's period statistics, the
reads On This Day needs (each earlier year's plays within three days of today's date), the coverage summary and the
available periods. Realtime events aren't sent (Redis isn't measured). Prints a Markdown table.
"""

from __future__ import annotations

import argparse
import random
import statistics
import sys
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from benchmarks.seed import copy_rows, phrase
from sonara.core.ids import uuid7
from sonara.services.library.text import search_key, sort_name

TZ = "Europe/Berlin"
YEARS = 12


def seed(events_n: int, rng: random.Random) -> Any:
    from sqlalchemy import select

    from sonara.db.migrations import upgrade_to_head
    from sonara.db.session import get_engine, session_scope
    from sonara.models import MigrationSource, Track
    from sonara.services import accounts

    upgrade_to_head()
    with session_scope() as db:
        if db.scalar(select(Track.id).limit(1)) is not None:
            raise SystemExit("The database already has tracks; use an empty database.")
        user = accounts.create_user(db, username="tmbench", password="tmbench-password-1", display_name="TM Bench",  # noqa: S106
                                    email=None, role_codes=["user"])  # fmt: skip
        assert user.preferences is not None
        user.preferences.timezone = TZ
        source = MigrationSource(adapter="lastfm", name="Last.fm", owner_id=user.id)
        db.add(source)
        db.flush()
        user_id, source_id = user.id, source.id
    now = datetime.now(UTC)
    artists = [(uuid7(), f"{phrase(rng, 1, 2)} {i}") for i in range(600)]
    albums = [(uuid7(), phrase(rng, 1, 3), rng.choice(artists)[0]) for _ in range(1_000)]
    tracks: list[tuple[uuid.UUID, str, uuid.UUID, int]] = []
    credits: list[list[Any]] = []
    for i in range(5_000):
        album_id, _, album_artist = albums[i % len(albums)]
        new_id = uuid7()
        tracks.append((new_id, phrase(rng, 1, 4), album_id, rng.randint(90_000, 420_000)))
        credits.append([new_id, album_artist, "primary", 0])
    raw = get_engine().raw_connection()
    try:
        cur = raw.cursor()
        copy_rows(cur, "artists", ["id", "name", "sort_name", "name_normalized", "created_at", "updated_at"],
                  [[a, n, sort_name(n), search_key(n), now, now] for a, n in artists])  # fmt: skip
        copy_rows(cur, "albums", ["id", "title", "title_normalized", "album_artist_id", "created_at", "updated_at"],
                  [[a, t, search_key(t), ar, now, now] for a, t, ar in albums])  # fmt: skip
        copy_rows(cur, "tracks", ["id", "title", "title_normalized", "album_id", "duration_ms", "available",
                                  "added_at", "created_at", "updated_at"],
                  [[t, title, search_key(title), al, d, True, now, now, now] for t, title, al, d in tracks])  # fmt: skip
        copy_rows(cur, "track_artists", ["track_id", "artist_id", "role", "position"], credits)
        favourites = [t[0] for t in rng.sample(tracks, k=800)]
        unmatched = [(phrase(rng, 1, 3), phrase(rng, 1, 2)) for _ in range(400)]
        span_min = YEARS * 365 * 24 * 60
        batch: list[list[Any]] = []
        for k in range(events_n):
            start = now - timedelta(minutes=rng.randint(60, span_min))
            roll = rng.random()
            origin = source_ref = precision = duration_source = title = artist = None
            track_id: Any = rng.choice(favourites) if rng.random() < 0.6 else rng.choice(tracks)[0]
            played = rng.randint(5_000, 300_000)
            if roll < 0.12:
                origin, source_ref, duration_source = "migration", source_id, "source"
                precision = "second"
                if rng.random() < 0.25:
                    precision = "day"
                    start = datetime(start.year, start.month, start.day, tzinfo=UTC)
                if rng.random() < 0.5:
                    duration_source, played = "unknown", 0
                if roll < 0.02:
                    track_id = None
                    title, artist = rng.choice(unmatched)
            counted = played >= 30_000 or duration_source == "unknown"
            ended = start + timedelta(milliseconds=played) if played and precision != "day" else None
            batch.append([uuid7(), user_id, track_id, f"tm-{k}", start, ended, played, 300_000 if track_id else None,
                          counted, counted and played > 270_000, not counted, origin, source_ref, precision,
                          duration_source, title, artist, now])  # fmt: skip
            if len(batch) == 100_000 or k == events_n - 1:
                copy_rows(cur, "listening_events", ["id", "user_id", "track_id", "client_event_id", "started_at",
                                                    "ended_at", "played_ms", "duration_ms", "counted", "completed",
                                                    "skipped", "origin", "migration_source_id", "time_precision",
                                                    "duration_source", "title_snapshot", "artist_snapshot",
                                                    "created_at"], batch)  # fmt: skip
                batch = []
        raw.commit()
        cur.execute("ANALYZE listening_events")
        raw.commit()
    finally:
        raw.close()
    return user_id


def timed(fn: Callable[[], Any], runs: int = 7, warmup: int = 2) -> tuple[float, float]:
    for _ in range(warmup):
        fn()
    samples = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000)
    return statistics.median(samples), max(samples)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=1_000_000)
    parser.add_argument("--seed", type=int, default=41)
    args = parser.parse_args()
    rng = random.Random(args.seed)  # noqa: S311 - reproducible test data, not security

    from sonara.db.session import session_scope
    from sonara.models import User
    from sonara.services import events as realtime
    from sonara.services.timemachine import aggregates, coverage, history, periods, stats

    def no_realtime(*args: Any, **kwargs: Any) -> None:
        return None

    realtime.publish = (
        no_realtime  # Redis isn't part of what's measured (a missing host costs seconds per event)
    )

    t0 = time.perf_counter()
    user_id = seed(args.events, rng)
    seeded = time.perf_counter() - t0
    rows: list[tuple[str, str]] = [("Seeding (COPY, not Time Machine)", f"{seeded:.1f} s")]
    with session_scope() as db:
        user = db.get(User, user_id)
        assert user is not None
        t0 = time.perf_counter()
        result = aggregates.rebuild_now(db, user)
        rows.append((f"Full rebuild ({result['months']} months)", f"{time.perf_counter() - t0:.1f} s"))
        sc = history.scope(db, user, ensure=False)
        year = sc.today.year - 3
        month = date(year, 6, 1)
        aggregates.invalidate_at(db, user_id, [datetime(year, 6, 15, 12, tzinfo=UTC)], queue_job=False)
        db.commit()
        t0 = time.perf_counter()
        result = aggregates.rebuild_now(db, user)
        rows.append(
            (f"Rebuild after one change ({result['months']} months)", f"{time.perf_counter() - t0:.2f} s")
        )
        sc = history.scope(db, user, ensure=False)

        def on_this_day() -> None:
            for back in range(1, YEARS):
                try:
                    day = sc.today.replace(year=sc.today.year - back)
                except ValueError:  # 29 February
                    day = sc.today.replace(year=sc.today.year - back, day=28)
                history.recordings(db, sc, day - timedelta(days=3), day + timedelta(days=3))

        year_period = periods.parse(f"year:{year}", today=sc.today)
        month_period = periods.parse(f"month:{month:%Y-%m}", today=sc.today)
        reads: list[tuple[str, Callable[[], Any]]] = [
            (f"Timeline, year {year}", lambda: stats.timeline(db, user, sc, "year", date(year, 1, 1), date(year, 12, 31))),
            (f"Timeline, {month:%B %Y} by day", lambda: stats.timeline(db, user, sc, "month", month, history.month_end(month))),
            (f"Period statistics, year {year}", lambda: stats.period_statistics(db, user, sc, year_period)),
            (f"Period statistics, {month:%B %Y}", lambda: stats.period_statistics(db, user, sc, month_period)),
            ("On This Day reads (±3 days in each earlier year)", on_this_day),
            ("Period statistics, the current month (raw events)", lambda: stats.period_statistics(
                db, user, sc, periods.parse(f"month:{sc.today:%Y-%m}", today=sc.today))),
            ("Coverage summary", lambda: coverage.summary(db, sc)),
            ("Available periods", lambda: periods.available(db, sc)),
        ]  # fmt: skip
        for name, fn in reads:
            median, slowest = timed(fn)
            rows.append((name, f"{median:.0f} ms ({slowest:.0f})"))
            db.rollback()
    print(f"\n{args.events:,} events over {YEARS} years, time zone {TZ}\n")
    print("| Measured | Time |")
    print("|---|---:|")
    for name, value in rows:
        print(f"| {name} | {value} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
