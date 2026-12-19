"""Benchmark Insights' pages about taste, discovery and recommendations (Phase 43, IB) with the heavy listener of
``benchmarks.timemachine``.

Usage (from ``server/``, against an EMPTY database you don't need; it is migrated first)::

    SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_taste \\
        uv run python -m benchmarks.insights_taste --events 1000000

The same library and history (5,000 tracks, 12 years, Europe/Berlin), and what the pages look at besides: genres, years,
version types and the analysis of the files, and six months of remembered recommendations (``--offers`` recordings a month
from each of eight algorithms, half of them shown) with a fifth of the native plays of that time started from one of those
lists. A database that already has the benchmark's person is used as it is.

Measured in this process and against the database only, without the pages' cache: one warm-up run, then the median and
slowest of 3. Prints a Markdown table.
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from benchmarks.timemachine import seed, timed

DESCRIBE = (
    "UPDATE albums SET release_year = 1960 + abs(hashtext(id::text)) % 66",
    "UPDATE tracks SET release_year = a.release_year, versions_checked_at = now() FROM albums a WHERE a.id = tracks.album_id",
    """INSERT INTO track_genres (track_id, genre_id, source)
SELECT t.id, g.ids[1 + abs(hashtext(t.id::text)) % array_length(g.ids, 1)], 'embedded'
FROM tracks t, (SELECT array_agg(id ORDER BY id) AS ids FROM genres) g""",
    """INSERT INTO recording_version_assignments (track_id, version_slug, status)
SELECT id, (ARRAY['cover', 'live', 'remix', 'nightcore'])[1 + abs(hashtext(id::text)) % 4], 'confirmed'
FROM tracks WHERE abs(hashtext(id::text)) % 3 = 0""",
    """INSERT INTO audio_files (id, track_id, library_root_id, relative_path, size_bytes, mtime, codec, container, created_at)
SELECT gen_random_uuid(), id, :root, id::text || '.mp3', 1, now(), 'mp3', 'mp3', now() FROM tracks""",
    "UPDATE tracks SET primary_audio_file_id = f.id FROM audio_files f WHERE f.track_id = tracks.id",
    """INSERT INTO audio_features (audio_file_id, analyzer_version, status, file_size, file_mtime, bpm, energy, danceability,
  loudness_lufs, camelot)
SELECT id, 1, 'ok', 1, now(), 70 + abs(hashtext(id::text)) % 110, abs(hashtext('e' || id::text)) % 100 / 100.0,
  abs(hashtext('d' || id::text)) % 100 / 100.0, -20 + abs(hashtext('l' || id::text)) % 16,
  (1 + abs(hashtext('k' || id::text)) % 12)::text || (ARRAY['A', 'B'])[1 + abs(hashtext('m' || id::text)) % 2]
FROM audio_files""",
)  # fmt: skip
OFFERS = """INSERT INTO recommendation_offers (user_id, month, surface, algorithm, recording_key, sets, times, first_at,
  last_at, shown_at)
SELECT :user_id, m.month::date, 'mix', a.name, 't:' || t.id, ARRAY[a.list]::varchar[], 5, m.month + interval '1 day',
  m.month + interval '20 days', CASE WHEN t.n % 2 = 0 THEN m.month + interval '1 day' END
FROM generate_series(date_trunc('month', now() AT TIME ZONE 'UTC') - interval '5 months',
                     date_trunc('month', now() AT TIME ZONE 'UTC'), interval '1 month') AS m(month),
  unnest(ARRAY['daily_mix', 'discover_mix', 'daypart', 'on_repeat', 'repeat_rewind', 'new_in_library', 'mood_mix',
               'track_radio'], ARRAY['daily-1', 'discover', 'daypart-night', 'on-repeat', 'repeat-rewind', 'new',
                                     'mood-happy', 'track']) AS a(name, list),
  LATERAL (SELECT id, row_number() OVER (ORDER BY hashtext(id::text || a.name || m.month)) AS n FROM tracks
           ORDER BY n LIMIT :number) t"""
STARTED = """UPDATE listening_events SET source_kind = 'mix',
  source_ref = (ARRAY['daily-1', 'discover', 'on-repeat', 'mood-happy'])[1 + abs(hashtext(id::text)) % 4]
WHERE user_id = :user_id AND origin IS NULL AND started_at > now() - interval '6 months' AND abs(hashtext(id::text)) % 5 = 0"""


def describe(user_id: Any, offers: int) -> None:
    from sqlalchemy import text

    from sonara.db.session import get_engine, session_scope
    from sonara.models import LibraryRoot, StorageLocation, StorageProvider

    with session_scope() as db:
        provider = StorageProvider(name="Bench", kind="local", flavor="local")
        db.add(provider)
        db.flush()
        location = StorageLocation(provider_id=provider.id, name="Bench", purpose="library", enabled=True,
                                   health_status="healthy")  # fmt: skip
        db.add(location)
        db.flush()
        root = LibraryRoot(name="Bench", path="/bench", read_only=True, storage_location_id=location.id)
        db.add(root)
        db.flush()
        for statement in DESCRIBE:
            db.execute(text(statement), {"root": root.id} if ":root" in statement else {})
        db.execute(text(OFFERS), {"user_id": user_id, "number": offers})
        db.execute(text(STARTED), {"user_id": user_id})
    with get_engine().connect().execution_options(isolation_level="AUTOCOMMIT") as raw:
        raw.execute(text("VACUUM ANALYZE"))


def pages(db: Any, user: Any) -> list[tuple[str, Callable[[], Any]]]:
    from sonara.services.insights import query as engine
    from sonara.services.insights.discovery import learning
    from sonara.services.insights.discovery import pages as discovery
    from sonara.services.insights.query.schema import Period
    from sonara.services.insights.taste import diversity, evolution, profile, sound, time_machine, versions

    year, life = Period(preset="last_365"), Period(preset="lifetime")
    quarter = Period(preset="last_90")

    def of(build: Callable[..., Any], *args: Any, **options: Any) -> Callable[[], Any]:
        return lambda: build(engine.context(db, user), *args, **options)

    return [
        ("Taste profile, a year", of(profile.taste_page, year)),
        ("Taste profile, a lifetime", of(profile.taste_page, life)),
        ("How taste changes, 90 days against the 90 before", of(evolution.evolution_page, quarter, None)),
        ("How taste changes, a lifetime", of(evolution.evolution_page, life, None)),
        ("Diversity, a year against the one before", of(diversity.diversity_page, year, "previous", "plays")),
        ("Diversity, a lifetime", of(diversity.diversity_page, life, None, "plays")),
        ("Sound, a lifetime, with a combination", of(sound.sound_page, life, None, weight="plays",
                                                    only=sound.Combination(bpm_min=100, energy_level="high"))),
        ("Versions, a lifetime", of(versions.versions_page, life, None, "time")),
        ("Soundtracks of a year", of(time_machine.experiences, year)),
        ("Discovery, a year against the one before", of(discovery.discovery_page, year, "previous")),
        ("Discovery, a lifetime", of(discovery.discovery_page, life, None)),
        ("Recommendations, 90 days against the 90 before", of(discovery.recommendations_page, quarter, "previous")),
        ("What was never chosen from (when mixes are made)", lambda: learning.ignored(db, user)),
    ]  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=1_000_000)
    parser.add_argument("--offers", type=int, default=600)
    parser.add_argument("--seed", type=int, default=41)
    args = parser.parse_args()

    from sqlalchemy import func, select

    from sonara.core import cache, garbage
    from sonara.db.migrations import upgrade_to_head
    from sonara.db.session import session_scope
    from sonara.models import ListeningEvent, RecommendationOffer, User
    from sonara.services import events as realtime
    from sonara.services.insights import jobs, preferences
    from sonara.services.timemachine import aggregates

    def nothing(*args: Any, **kwargs: Any) -> None:
        return None

    realtime.publish = nothing  # Redis isn't part of what's measured
    # every page is worked out, and nothing waits for a Redis that isn't there
    cache.get = cache.put = nothing
    cache.generation = lambda name: 0
    upgrade_to_head()
    jobs.load_modules()
    rows: list[tuple[str, str]] = []
    with session_scope() as db:
        user_id = db.scalar(select(User.id).where(User.username == "tmbench"))
    if user_id is None:
        t0 = time.perf_counter()
        user_id = seed(args.events, random.Random(args.seed))  # noqa: S311 - reproducible test data, not security
        describe(user_id, args.offers)
        with session_scope() as db:
            person = db.get_one(User, user_id)
            aggregates.rebuild_now(db, person)
            preferences.update(db, person, {"learn_from_outcomes": True, "diversity_score": True})
        rows.append(("Seeding and counting", f"{time.perf_counter() - t0:.1f} s"))
    with session_scope() as db:
        user = db.get_one(User, user_id)
        events = db.scalar(select(func.count()).select_from(ListeningEvent)) or 0
        offers = db.scalar(select(func.count()).select_from(RecommendationOffer)) or 0
        asked = pages(db, user)
        garbage.settle()  # as the server does when it has started
        for name, fn in asked:
            median, slowest = timed(fn, runs=3, warmup=1)
            rows.append((name, f"{median:.0f} ms ({slowest:.0f})"))
            db.rollback()
    print(
        f"\n{events:,} events over 12 years, {offers:,} remembered recommendations, {datetime.now(UTC):%Y-%m-%d}\n"
    )
    print("| Measured | Time |")
    print("|---|---:|")
    for name, value in rows:
        print(f"| {name} | {value} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
