"""Benchmark what Statistics, Rewind and Insights read (Phase 43): one heavy listener's counts and the reader.

Usage (from ``server/``, against an EMPTY database you don't need; it is migrated first)::

    SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_insights \\
        uv run python -m benchmarks.insights --events 1000000

The library and the person are those of ``benchmarks.timemachine`` (5,000 tracks, 12 years, Europe/Berlin, imported and
unmatched plays among them). With ``--described`` the native plays also say what plays from 1.15 on say: one of three
devices, what they were started from, quality, network, time at the clock and the parts heard, so ``listening_hours``
has realistic rows. A database that already has the benchmark's person is used as it is. ``--summarized`` first adds up the
plays of every month older than 400 days for good, as with the shortest limit for single plays there is.

Measured in this process and against the database only (two warm-up runs, then the median and slowest of 5):

* counting: the full rebuild and the rebuild after one changed month;
* ``--part reader``: a year, the lifetime's overview numbers, streaks, hours by weekday, by device, a year's sessions;
* ``--part pages``: what the statistics page and Rewind ask for. It uses nothing newer than 1.14, so it also runs in a
  checkout of an older version, for comparing (copy this folder there);
* ``--part listening``: the pages of Insights about listening, each counted anew (nothing is kept between two runs);
* ``--part export`` (only when asked for): the job that writes the whole history to a file, once per format. It needs half
  a gigabyte in ``SONARA_DATA_DIR`` for 1,000,000 plays and removes the file again.

Counting and exporting tell Redis after every month how far they are, and wait two seconds each time when there is none.
``--fake-redis`` has one in memory (``fakeredis`` from the development dependencies).
"""

from __future__ import annotations

import argparse
import random
import sys
import time
import uuid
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


def genres() -> None:
    """Every track in one genre: the library of ``benchmarks.timemachine`` has none."""
    from sqlalchemy import text

    from sonara.db.session import session_scope

    with session_scope() as db:
        db.execute(
            text("""INSERT INTO track_genres (track_id, genre_id, source)
SELECT t.id, g.ids[1 + abs(hashtext(t.id::text)) % cardinality(g.ids)], 'embedded' FROM tracks t,
  (SELECT array_agg(id ORDER BY name) AS ids FROM genres WHERE parent_id IS NULL) g""")
        )


def summarize(user_id: Any) -> str:
    from sonara.core.timeutil import utcnow
    from sonara.db.session import session_scope
    from sonara.models import User
    from sonara.services.timemachine import sealing

    t0, months = time.perf_counter(), 0
    while True:
        with session_scope() as db:
            user = db.get_one(User, user_id)
            month = sealing.first_open_month(db, user_id, sealing.border(utcnow().date(), 400))
            if month is None:
                break
            if (said := sealing.seal(db, user, month)).status != "sealed":
                raise SystemExit(f"{month}: {said}")
            months += 1
    return f"{time.perf_counter() - t0:.1f} s ({months} months)"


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


def _nothing(*args: Any, **kwargs: Any) -> None:
    return None


def listening_reads(db: Any, user: Any) -> list[tuple[str, Callable[[], Any]]]:
    from sqlalchemy import select, text

    from sonara.core import cache
    from sonara.models import TrackArtist, TrackGenre
    from sonara.services.insights import compare, jobs, query
    from sonara.services.insights.listening import (
        albums,
        artists,
        heatmaps,
        overview,
        plays,
        rankings,
        session_pages,
        tracks,
    )
    from sonara.services.insights.listening.asking import SESSIONS, Asked
    from sonara.services.insights.query import CompareRequest, Period

    jobs.load_modules()
    # Redis isn't part of what's measured, and every page is counted
    cache.get, cache.generation = lambda cache_key: None, lambda name: 0
    cache.put = lambda cache_key, value, ttl_s: False
    most_played = db.scalar(text("""SELECT track_id FROM timemachine_months WHERE user_id = :u AND track_id IS NOT NULL
GROUP BY 1 ORDER BY sum(plays) DESC LIMIT 1"""), {"u": user.id})  # fmt: skip
    artist, album = db.execute(text("""SELECT a.artist_id, t.album_id FROM tracks t JOIN track_artists a ON a.track_id = t.id
WHERE t.id = :t LIMIT 1"""), {"t": most_played}).one()  # fmt: skip
    many = list(db.scalars(select(TrackArtist.artist_id).where(TrackArtist.artist_id != artist).distinct()
                           .order_by(TrackArtist.artist_id).limit(4)))  # fmt: skip
    of_genre = {"field": "genre", "op": "eq", "value": str(db.scalar(select(TrackGenre.genre_id).limit(1)))}

    def asked(preset: str, *, earlier: bool = True, **more: Any) -> Asked:
        return Asked(Period(preset=preset), "previous" if earlier else None, optional=True, **more)

    def page(fn: Callable[..., Any], *args: Any, **more: Any) -> Callable[[], Any]:
        return lambda: fn(query.context(db, user), *args, **more)

    def sections(**more: Any) -> Callable[[], Any]:
        keys = [
            "listening",
            "artists",
            "tracks",
            "albums",
            "genres",
            "versions",
            "sound",
            "sessions",
            "library",
        ]
        return page(compare.page, CompareRequest(period=Period(preset="last_year"), sections=keys, **more))

    evenings: list[dict[str, Any]] = []
    for preset in ("lifetime", "last_30"):  # summarized sessions are listed and can't be opened
        evenings = evenings or [s for s in session_pages.session_list(
            query.context(db, user), asked(preset, earlier=False, dataset=SESSIONS), order="longest", limit=4
        )["items"] if not s["summarized"]]  # fmt: skip
    found = [uuid.UUID(s["id"]) for s in evenings]
    ranked = [(f"Ranking, {kind}, last year", page(rankings.ranking, asked("last_year"), kind))
              for kind in ("tracks", "artists", "albums", "genres", "playlists", "producers", "versions")]  # fmt: skip
    return [
        *((f"Overview, {name}", page(overview.overview, asked(preset))) for name, preset in (
            ("30 days", "last_30"), ("last year", "last_year"), ("this year", "year"), ("all time", "lifetime"))),
        ("Overview, last year, one genre", page(overview.overview, asked("last_year", filters=of_genre))),
        *ranked,
        ("Ranking, artists, all time", page(rankings.ranking, asked("lifetime"), "artists")),
        ("Ranking, artists by consistency, all time",
         page(rankings.ranking, asked("lifetime"), "artists", order="consistency")),
        ("Hours and weekdays, last year", page(heatmaps.heatmap, asked("last_year", earlier=False), "hour_weekday")),
        ("Hours and weekdays, last year, one genre",
         page(heatmaps.heatmap, asked("last_year", earlier=False, filters=of_genre), "hour_weekday")),
        ("Hours and weekdays, all time, one genre",
         page(heatmaps.heatmap, asked("lifetime", earlier=False, filters=of_genre), "hour_weekday")),
        ("History, all time, first 50", page(plays.history_page, asked("lifetime", earlier=False))),
        ("History, all time, one genre", page(plays.history_page, asked("lifetime", earlier=False, filters=of_genre))),
        ("Sessions, all time, the longest",
         page(session_pages.session_list, asked("lifetime", earlier=False, dataset=SESSIONS), order="longest")),
        ("One session", page(session_pages.session, found[0])),
        ("Four sessions compared", page(session_pages.compare, found)),
        ("One artist, all time", page(artists.artist, asked("lifetime", earlier=False), artist)),
        ("Five artists compared, all time",
         page(artists.compare, asked("lifetime", earlier=False), [artist, *many])),
        ("One album, all time", page(albums.album, asked("lifetime", earlier=False), album)),
        ("Albums never heard in full", page(albums.unfinished)),
        ("One track, all time", page(tracks.track, asked("lifetime", earlier=False), str(most_played))),
        ("Favorites without a play for long", page(tracks.unplayed_favorites)),
        ("Last year beside the year before, nine sections", sections()),
        ("Last year beside three years, nine sections",
         sections(more=[Period(spec=f"year:{datetime.now(UTC).year - n}") for n in (3, 4)])),
    ]  # fmt: skip


def exporting() -> list[tuple[str, str]]:
    """A whole history as a file, as the worker makes it."""
    from sqlalchemy import select

    from sonara.db.session import session_scope
    from sonara.models import InsightsJob, User
    from sonara.services.insights import exports, jobs
    from sonara.services.insights import query as engine

    rows = []
    jobs.load_modules()
    for fmt, label in (("jsonl", "JSON Lines"), ("csv", "CSV"), ("json", "JSON")):
        with session_scope() as db:
            user = db.scalar(select(User).where(User.username == "tmbench"))
            assert user is not None
            export = exports.create(engine.context(db, user), exports.Ask(kind="history", format=fmt)).id
            db.flush()
            job = db.scalar(select(InsightsJob.id).where(InsightsJob.job_key == f"export:{export}"))
            assert job is not None
        t0 = time.perf_counter()
        while jobs.run(job) in ("queued", "waiting"):  # it made way for another job and goes on
            pass
        took = time.perf_counter() - t0
        with session_scope() as db:
            row = db.get_one(exports.InsightsExport, export)
            rows.append(
                (f"The whole history, {label}", f"{took:.1f} s, {(row.size_bytes or 0) / 1e6:.0f} MB")
            )
            (exports.folder(export) / str(row.filename)).unlink()
            db.delete(row)
            db.delete(db.get_one(InsightsJob, job))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=1_000_000)
    parser.add_argument("--seed", type=int, default=41)
    parser.add_argument("--described", action="store_true", help="native plays say what 1.15's do")
    parser.add_argument(
        "--summarized", action="store_true", help="plays of old months are only there as sums"
    )
    parser.add_argument(
        "--part", choices=("counting", "reader", "pages", "listening", "export"), action="append"
    )
    parser.add_argument("--fake-redis", action="store_true", help="a Redis in memory")
    args = parser.parse_args()
    if args.fake_redis:
        import fakeredis
        import redis

        server = fakeredis.FakeServer()
        redis.Redis.from_url = classmethod(  # type: ignore[method-assign]
            lambda cls, url, **kw: fakeredis.FakeRedis(server=server, decode_responses=True)
        )
    parts = args.part or ["counting", "reader", "pages", "listening"]

    from sqlalchemy import func, select

    from sonara.db.migrations import upgrade_to_head
    from sonara.db.session import session_scope
    from sonara.models import ListeningEvent, User
    from sonara.services import events as realtime
    from sonara.worker import dispatch

    try:
        from sonara.core.garbage import settle  # what the server does when it has started
    except ImportError:  # a checkout from before 1.15
        settle = _nothing
    realtime.publish = dispatch.sender = _nothing  # Redis isn't part of what's measured
    upgrade_to_head()
    rows: list[tuple[str, str]] = []
    with session_scope() as db:
        user_id = db.scalar(select(User.id).where(User.username == "tmbench"))
    if user_id is None:
        t0 = time.perf_counter()
        user_id = seed(args.events, random.Random(args.seed))  # noqa: S311 - reproducible test data, not security
        if args.described:
            describe(user_id)
        genres()
        rows.append(("Seeding (not part of Sonara)", f"{time.perf_counter() - t0:.1f} s"))
    if args.summarized:
        from sonara.services.timemachine import aggregates

        with session_scope() as db:
            aggregates.rebuild_now(db, db.get_one(User, user_id))
        rows.append(("Summarizing every month older than 400 days", summarize(user_id)))
    with session_scope() as db:
        user = db.get(User, user_id)
        assert user is not None
        n = db.scalar(select(func.count()).select_from(ListeningEvent)) or 0
        if "counting" in parts:
            rows += counting(db, user)
        for part, reads in (("reader", reader_reads), ("pages", page_reads), ("listening", listening_reads)):
            asked = reads(db, user) if part in parts else []
            settle()
            for name, fn in asked:
                median, slowest = timed(fn, runs=5)
                rows.append((name, f"{median:.0f} ms ({slowest:.0f})"))
                db.rollback()
    if "export" in parts:
        settle()
        rows += exporting()
    print(f"\n{n:,} events over 12 years\n")
    print("| Measured | Time |")
    print("|---|---:|")
    for name, value in rows:
        print(f"| {name} | {value} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
