"""Benchmark Sonara Time Machine listening eras, taste comparisons and nostalgia recommendations (Phase 41, BE) with
the heavy listener of ``benchmarks.timemachine``.

Usage (from ``server/``, against an EMPTY database you don't need; it is migrated first)::

    SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_tm_eras \\
        uv run python -m benchmarks.timemachine_eras --events 1000000

Seeds the same library and history as ``benchmarks.timemachine`` (5,000 tracks, one person, N events over 12 years),
builds the rollups, then measures in this process against the database only (no HTTP; realtime isn't sent): an era
analysis in quarters and in years (read and segmented, median and slowest of 3), a stored analysis (the ``eras`` job's
work), comparisons of two and of six years on all 13 dimensions (uncached: the cache table is emptied before each run)
and a cached one, and recommendations for one year in each mode. Prints a Markdown table.
"""

from __future__ import annotations

import argparse
import random
import statistics
import time
from collections.abc import Callable
from typing import Any

from benchmarks.timemachine import seed


def timed(fn: Callable[[], Any], runs: int = 3) -> tuple[float, float]:
    samples = []
    for _ in range(runs):
        t0 = time.perf_counter()
        fn()
        samples.append(time.perf_counter() - t0)
    return statistics.median(samples), max(samples)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=1_000_000)
    parser.add_argument("--seed", type=int, default=41)
    args = parser.parse_args()
    rng = random.Random(args.seed)  # noqa: S311 - reproducible test data, not security

    from sqlalchemy import delete

    from sonara.db.session import session_scope
    from sonara.models import TimeMachineComparison, User
    from sonara.services import events as realtime
    from sonara.services.timemachine import (
        aggregates,
        compare,
        era_analysis,
        eras,
        history,
        periods,
        recommend,
    )

    def no_realtime(*args: Any, **kwargs: Any) -> None:
        return None

    realtime.publish = no_realtime  # Redis isn't part of what's measured

    t0 = time.perf_counter()
    user_id = seed(args.events, rng)
    rows: list[tuple[str, str]] = [("Seeding (COPY, not Time Machine)", f"{time.perf_counter() - t0:.1f} s")]
    with session_scope() as db:
        user = db.get(User, user_id)
        assert user is not None
        t0 = time.perf_counter()
        aggregates.rebuild_now(db, user)
        rows.append(("Full rebuild", f"{time.perf_counter() - t0:.1f} s"))
        sc = history.scope(db, user, ensure=False)
        for window in ("quarter", "year"):
            params = era_analysis.Params(window=window)
            median, slowest = timed(lambda params=params: era_analysis.analyze(db, user, sc, params))
            rows.append(
                (f"Era analysis in {window}s (read and segmented)", f"{median:.1f} s ({slowest:.1f})")
            )
        t0 = time.perf_counter()
        result = eras.run_analysis(db, user)
        db.commit()
        rows.append((f"Era analysis stored ({result['windows_total']} windows, {result['eras']} eras)",
                     f"{time.perf_counter() - t0:.1f} s"))  # fmt: skip
        year = sc.today.year
        two = [
            periods.parse(f"year:{year - 5}", today=sc.today),
            periods.parse(f"year:{year - 2}", today=sc.today),
        ]
        six = [periods.parse(f"year:{year - n}", today=sc.today) for n in range(6, 0, -1)]

        def uncached(chosen: list[Any]) -> Callable[[], Any]:
            def run() -> None:
                db.execute(delete(TimeMachineComparison))
                compare.compare(db, user, chosen)

            return run

        for label, chosen in (("two years", two), ("six years", six)):
            median, slowest = timed(uncached(chosen))
            rows.append(
                (
                    f"Compare {label}, all dimensions (uncached)",
                    f"{median * 1000:.0f} ms ({slowest * 1000:.0f})",
                )
            )
        compare.compare(db, user, two)
        median, slowest = timed(lambda: compare.compare(db, user, two), runs=7)
        rows.append(("Compare two years (cached)", f"{median * 1000:.0f} ms ({slowest * 1000:.0f})"))
        period = periods.parse(f"year:{year - 3}", today=sc.today)
        for mode in recommend.MODES:
            median, slowest = timed(
                lambda mode=mode: recommend.recommendations(db, user, period, mode, limit=50)
            )
            rows.append(
                (f"Recommendations for a year, {mode}", f"{median * 1000:.0f} ms ({slowest * 1000:.0f})")
            )
        db.rollback()
    print(f"\n{args.events:,} events over 12 years\n")
    print("| Measured | Time |")
    print("|---|---:|")
    for name, value in rows:
        print(f"| {name} | {value} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
