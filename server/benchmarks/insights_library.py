"""Benchmark the library's pages of Sonara Insights (Phase 43): the daily job that counts, and what the pages take.

Usage (from ``server/``, against a database filled by ``benchmarks.seed``)::

    SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench SONARA_REDIS_URL=redis://… \\
        uv run python -m benchmarks.insights_library

The first run describes the seeded library as a used one is (:data:`DESCRIBE`): ISRCs and MusicBrainz ids on many tracks, some
shared, covers on most albums, lyrics, fingerprints and analyses, a deep analysis for a third, what Sonara Quality says
about each track, what the tags and MusicBrainz say, relationships to confirm, duplicates, downloads somebody asked for,
and two more people who listen. Then it measures: the job section by section (once each), and requests through the real
application in this process: two to warm up, then the median and slowest of ``--repeat``. ``--counted`` empties Redis
before each request, so every answer is counted: use a Redis nothing else needs. Without a Redis, ``--fake-redis`` keeps what would
be in it in memory (``fakeredis`` from the development dependencies).
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from typing import Any

from benchmarks.run import measure

PASSWORD = "bench-password-1"  # noqa: S105 - of a database nobody keeps
DESCRIBE = (
    "SELECT setseed(0.43)",
    """UPDATE tracks t SET isrc = CASE WHEN h.n % 10 < 6 THEN 'US' || lpad((h.n % 40000000)::text, 10, '0') END,
         musicbrainz_recording_id = CASE WHEN h.n % 10 < 5 THEN md5('mb' || h.n % 40000000)::uuid END,
         lyrics_status = (ARRAY['none', 'none', 'available', 'synced', 'synced'])[1 + h.n % 5],
         track_number = CASE WHEN h.n % 200 = 0 THEN 1 ELSE t.track_number END
       FROM (SELECT id, abs(hashtext(id::text)) AS n FROM tracks) h WHERE h.id = t.id""",
    """INSERT INTO artwork (id, sha256, mime_type, width, height, storage_path, size_bytes, source)
       SELECT md5('art' || id)::uuid, decode(md5('a' || id) || md5('b' || id), 'hex'), 'image/jpeg', 600, 600,
              'bench/' || id, 50000, 'embedded' FROM albums WHERE abs(hashtext(id::text)) % 10 < 8""",
    "UPDATE albums a SET artwork_id = w.id FROM artwork w WHERE w.id = md5('art' || a.id)::uuid",
    """INSERT INTO audio_fingerprints (audio_file_id, status, duration_s, fingerprint, file_size, file_mtime)
       SELECT id, 'ok', 200, '\\x00', size_bytes, mtime FROM audio_files WHERE abs(hashtext(id::text)) % 10 < 8""",
    """INSERT INTO audio_features (audio_file_id, analyzer_version, status, file_size, file_mtime, bpm, energy)
       SELECT id, :analyzer, 'ok', size_bytes, mtime, 120, 0.5 FROM audio_files
       WHERE abs(hashtext(id::text)) % 100 < 75""",
    """INSERT INTO audio_analysis_results (audio_file_id, algorithm_version, content_version, status, authenticity)
       SELECT id, :quality, media_version, 'ok', (ARRAY['no_indicators', 'no_indicators', 'no_indicators',
              'possible_lossy_origin', 'likely_lossy_origin', 'not_assessable'])[1 + abs(hashtext(id::text)) / 7 % 6]
       FROM audio_files WHERE abs(hashtext(id::text)) % 3 = 0""",
    """INSERT INTO recording_quality_status (track_id, tier_kind, compliance, upgrade_available)
       SELECT id, (ARRAY['preferred', 'acceptable', 'temporary', NULL])[1 + abs(hashtext(id::text)) % 4],
              (ARRAY['preferred', 'acceptable', 'below_minimum', 'no_profile'])[1 + abs(hashtext(id::text)) % 4],
              abs(hashtext(id::text)) % 50 = 0 FROM tracks""",
    """INSERT INTO track_sources (track_id, source, values)
       SELECT t.id, s.source, jsonb_build_object('isrc', CASE WHEN s.source = 'musicbrainz' AND
              abs(hashtext(t.id::text)) % 100 = 1 THEN 'GBOTHER00001' ELSE t.isrc END, 'title', t.title)
       FROM tracks t CROSS JOIN (VALUES ('embedded'), ('musicbrainz')) s (source)
       WHERE s.source = 'embedded' OR abs(hashtext(t.id::text)) % 2 = 1""",
    """INSERT INTO track_enrichment (track_id, provider, status)
       SELECT id, 'musicbrainz', CASE WHEN abs(hashtext(id::text)) % 40 = 0 THEN 'review' ELSE 'matched' END FROM tracks
       WHERE abs(hashtext(id::text)) % 2 = 0""",
    """INSERT INTO compositions (id, title, title_normalized)
       SELECT md5('song' || i)::uuid, 'Song ' || i, 'song ' || i FROM generate_series(1, 20000) i""",
    """INSERT INTO recording_relationships (id, track_id, kind, composition_id, status, confidence)
       SELECT md5('rel' || id)::uuid, id, 'recording_of', md5('song' || 1 + abs(hashtext(id::text)) % 20000)::uuid,
              CASE WHEN abs(hashtext(id::text)) % 10 = 0 THEN 'suggested' ELSE 'confirmed' END, 0.9
       FROM tracks WHERE abs(hashtext(id::text)) % 5 = 0""",
    """INSERT INTO duplicate_groups (id, kind, tier, status, confidence, signature)
       SELECT md5('dup' || i)::uuid, (ARRAY['exact', 'identical', 'possible'])[1 + i % 3], 1 + i % 3, 'open', 0.9, i::text
       FROM generate_series(1, 6000) i""",
    """INSERT INTO duplicate_members (group_id, track_id)
       SELECT md5('dup' || 1 + n / 2)::uuid, id FROM (SELECT id, row_number() OVER (ORDER BY md5(id::text)) - 1 AS n
       FROM tracks) t WHERE n < 12000""",
    """INSERT INTO download_jobs (id, requested_by_id, state, result_track_id, finished_at, created_at, job_key, provider,
                                  source_kind, source_id, source_url)
       SELECT md5('job' || t.id)::uuid, u.id, 'completed', t.id, t.added_at, t.added_at, md5(t.id::text), 'direct', 'track',
              md5(t.id::text), 'https://example.org/a'
       FROM (SELECT id, added_at FROM tracks ORDER BY md5(id::text) LIMIT 20000) t, users u WHERE u.username = 'bench'""",
    """INSERT INTO user_track_statistics (user_id, track_id, play_count, total_listened_ms, last_played_at)
       SELECT u.id, t.id, 1 + abs(hashtext(t.id::text || u.username)) % 30, 200000, now() - interval '20 days'
       FROM users u JOIN tracks t ON abs(hashtext(u.username || t.id::text)) % 12 = 0 WHERE u.username LIKE 'other%'""",
    "ANALYZE",
)  # fmt: skip


def describe() -> None:
    from sqlalchemy import text

    from sonara.db.session import session_scope
    from sonara.services import accounts
    from sonara.services.analysis.features import ANALYZER_VERSION
    from sonara.services.quality.analysis import ALGORITHM_VERSION

    versions = {"analyzer": ANALYZER_VERSION, "quality": ALGORITHM_VERSION}
    with session_scope() as db:
        for name, roles in (("other1", ["user"]), ("other2", ["user"]), ("kid", ["restricted"])):
            user = accounts.create_user(
                db, username=name, password=PASSWORD, display_name=name, email=None, role_codes=roles
            )
            if name == "kid":
                user.restrictions = {"hide_explicit": True}
        for statement in DESCRIBE:
            db.execute(text(statement), {k: v for k, v in versions.items() if f":{k}" in statement})


def job() -> list[tuple[str, str]]:
    """What the daily job does, section by section, then all of it as the worker runs it."""
    from sonara.db.session import session_scope
    from sonara.models import InsightsJob
    from sonara.services.insights import jobs
    from sonara.services.insights.library import snapshots
    from sonara.services.insights.library.checks import Reader

    rows = []
    for name, count in snapshots.SECTIONS.items():
        with session_scope() as db:
            t0 = time.perf_counter()
            count(Reader(db), None)
            rows.append((f"Counting `{name}`", f"{time.perf_counter() - t0:.1f} s"))
    with session_scope() as db:
        job_id = snapshots.start(db)[0].id
    t0 = time.perf_counter()
    jobs.run(job_id, worker_id="bench")
    took = time.perf_counter() - t0
    with session_scope() as db:
        done = db.get(InsightsJob, job_id)
        assert done is not None
        assert done.status == "completed", done.error
    rows.append(("The daily job, everything", f"{took:.1f} s"))
    return rows


def requests(repeat: int, counted: bool) -> list[tuple[str, str]]:
    from fastapi.testclient import TestClient

    from sonara.core.redis import get_redis
    from sonara.main import create_app
    from sonara.services.insights.library import checks

    rows = []
    with TestClient(create_app(), base_url="http://bench") as client:

        def token(name: str) -> dict[str, str]:
            answer = client.post("/api/v1/auth/login",
                                 json={"username": name, "password": PASSWORD, "issue_token": True})  # fmt: skip
            answer.raise_for_status()
            return {"Authorization": f"Bearer {answer.json()['token']}"}

        def ask(who: dict[str, str], path: str, body: dict[str, Any] | None = None) -> Callable[[], Any]:
            def call() -> Any:
                if counted:
                    get_redis().flushdb()
                url = f"/api/v1/insights{path}"
                r = client.post(url, json=body, headers=who) if body else client.get(url, headers=who)
                if r.status_code != 200:
                    raise RuntimeError(f"{path}: {r.status_code} {r.text[:300]}")
                return r.json()

            return call

        bench, kid = token("bench"), token("kid")
        asked: list[tuple[str, Callable[[], Any]]] = [
            ("Library", ask(bench, "/library")), ("Metadata health", ask(bench, "/library/health")),
            ("Audio quality", ask(bench, "/quality")), ("What you use", ask(bench, "/library/utilization")),
            ("What anybody uses", ask(bench, "/library/utilization/server")),
            ("Artists that may be one", ask(bench, "/library/duplicates?kind=artists")),
            ("Albums that may be one", ask(bench, "/library/duplicates?kind=albums")),
            ("Library, with restrictions", ask(kid, "/library")),
            ("Metadata health, with restrictions", ask(kid, "/library/health")),
        ]  # fmt: skip
        for dataset, metrics, dimension in (
            ("library", ["tracks"], "genre"), ("library", ["tracks"], "artist"), ("library", ["tracks"], "decade"),
            ("usage", ["all_plays"], "genre"), ("usage", ["tracks"], "played_times"), ("files", ["files", "size"], "codec"),
            ("metadata", ["found"], "check"), ("growth", ["added"], "month"),
        ):  # fmt: skip
            body = {"dataset": dataset, "metrics": metrics, "dimensions": [dimension], "limit": 25}
            if dataset == "growth":
                body["period"] = {"preset": "lifetime"}
            asked.append((f"Question: {dataset} by {dimension}", ask(bench, "/query", body)))
        asked += [(f"List: {check.label}", ask(bench, f"/library/items?check={key}"))
                  for key, check in checks.CHECKS.items()]  # fmt: skip
        for name, call in asked:
            try:
                median, slowest = measure(call, repeat)
                rows.append((name, f"{median:,.0f} ({slowest:,.0f})"))
            except RuntimeError as problem:
                rows.append((name, str(problem)))
            print(f"{rows[-1][0]}: {rows[-1][1]}", file=sys.stderr, flush=True)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=7)
    parser.add_argument("--counted", action="store_true", help="forget the caches before each request")
    parser.add_argument("--fake-redis", action="store_true", help="keep in memory what would be in Redis")
    parser.add_argument("--part", choices=("job", "requests"), action="append")
    args = parser.parse_args()
    parts = args.part or ["job", "requests"]
    if args.fake_redis:
        import fakeredis
        import redis

        server = fakeredis.FakeServer()
        redis.Redis.from_url = classmethod(  # type: ignore[method-assign,assignment]
            lambda cls, url, **kw: fakeredis.FakeRedis(server=server, decode_responses=True)
        )

    from sqlalchemy import func, select

    from sonara.db.session import session_scope
    from sonara.models import Track, User
    from sonara.services import settings
    from sonara.services.settings import InsightsSettings
    from sonara.worker import dispatch

    dispatch.sender = lambda name, kwargs, queue: None  # no worker: the job runs in this process
    with session_scope() as db:
        known = db.scalar(select(User.id).where(User.username == "other1"))
        tracks = db.scalar(select(func.count(Track.id))) or 0
        values = settings.get_group(db, "insights", InsightsSettings).model_dump()
        settings.put_group(
            db, "insights", InsightsSettings.model_validate({**values, "query_rate_per_minute": 600})
        )
    if not tracks:
        print("Run benchmarks.seed first.", file=sys.stderr)
        return 1
    if known is None:
        t0 = time.perf_counter()
        describe()
        print(f"Described in {time.perf_counter() - t0:.0f} s.", file=sys.stderr)
    rows = job() if "job" in parts else []
    rows += requests(args.repeat, args.counted) if "requests" in parts else []
    print(f"\n{tracks:,} tracks\n\n| Measured | Time (ms, where nothing else is said) |\n|---|---:|")
    for name, value in rows:
        print(f"| {name} | {value} |")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
