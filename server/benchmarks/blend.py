"""Benchmark Sonara Blend (Phase 42) with Blends of 2, 5 and 10 people, one of them a very heavy listener.

Usage (from ``server/``, against an EMPTY database you don't need; it is migrated first)::

    SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench_blend \\
        uv run python -m benchmarks.blend --events 1000000 --tracks 100000

Seeds a library (by default 100,000 tracks by 8,000 artists, each artist at home in one genre, with audio features for
three quarters of the tracks and a song in two recordings now and then) and ten people with ``COPY``: the first with N
listening events over 12 years, the others with 60 to 50,000. Everyone has their own three favorite genres, so tastes differ.
Time Machine counts everyone's history first. Then measures, in this process and against the database only (no HTTP):
building profiles, reading them, comparing people, the analysis with its bridges, and what the pages read; then the
playlist: for Blends of 2, 5 and 10 people with 50 and 200 tracks, the first playlist and a refresh, each as the worker
runs the ``generate`` job (``jobs.run``: profiles checked, discoveries, the plan, storing it with what follows), and
the plan alone, each with nothing kept of artists like others; then a refresh with what the jobs before it kept. Reads:
two warm-up runs, then the median and slowest of 7. Redis isn't measured (what is kept there is kept in memory),
realtime events aren't sent. Prints a Markdown table.
"""

from __future__ import annotations

import argparse
import random
import sys
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import combinations
from typing import Any

from benchmarks.seed import copy_rows, phrase
from benchmarks.timemachine import timed
from sonara.core.ids import uuid7
from sonara.services.library.text import search_key, sort_name

YEARS = 12
PLAYS = (60, 300, 1_000, 2_000, 5_000, 10_000, 20_000, 20_000, 50_000)  # of everyone but the first
ARTISTS, GENRES = 8_000, 24


class Kept:
    """Redis, as far as it's needed here."""

    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self.values.get(key)

    def set(self, key: str, value: Any, *, nx: bool = False, **_: Any) -> bool:
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    def delete(self, *keys: str) -> None:
        for key in keys:
            self.values.pop(key, None)


def seed(events_n: int, tracks_n: int, rng: random.Random) -> list[uuid.UUID]:
    from sqlalchemy import select

    from sonara.db.migrations import upgrade_to_head
    from sonara.db.session import get_engine, session_scope
    from sonara.models import Genre, LibraryRoot, StorageLocation, StorageProvider, Track
    from sonara.services import accounts

    upgrade_to_head()
    with session_scope() as db:
        if db.scalar(select(Track.id).limit(1)) is not None:
            raise SystemExit("The database already has tracks; use an empty database.")
        people = []
        for n in range(len(PLAYS) + 1):
            user = accounts.create_user(db, username=f"blend{n}", password="blendbench-password-1",  # noqa: S106
                                        display_name=f"Person {n}", email=None, role_codes=["user"])  # fmt: skip
            assert user.preferences is not None
            user.preferences.timezone = "Europe/Berlin"
            people.append(user.id)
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
        root_id = root.id
        genres = list(
            db.scalars(select(Genre.id).order_by(Genre.parent_id.is_not(None), Genre.name).limit(GENRES))
        )
    now = datetime.now(UTC)
    artists = [(uuid7(), f"{phrase(rng, 1, 2)} {i}", rng.choice(genres)) for i in range(ARTISTS)]
    albums = [
        (uuid7(), phrase(rng, 1, 3), rng.choice(artists), rng.randint(1965, 2026))
        for _ in range(tracks_n // 10)
    ]
    by_genre: dict[uuid.UUID, list[uuid.UUID]] = {g: [] for g in genres}
    tracks, credits, files, features, tags = [], [], [], [], []
    for i in range(tracks_n):
        album_id, _, (artist_id, _, home), year = albums[i % len(albums)]
        track_id, file_id, title = uuid7(), uuid7(), phrase(rng, 1, 4)
        with_file = rng.random() < 0.75
        tracks.append([track_id, title, search_key(title), album_id, rng.randint(90_000, 420_000), year, True, now, now, now])  # fmt: skip
        credits.append([track_id, artist_id, "primary", 0])
        if rng.random() < 0.08:
            guest = rng.choice(artists)[0]
            if guest != artist_id:
                credits.append([track_id, guest, "featured", 1])
        tags += [
            [track_id, g, "embedded"] for g in {home, *([rng.choice(genres)] if rng.random() < 0.25 else [])}
        ]
        by_genre[home].append(track_id)
        if with_file:
            files.append([file_id, track_id, root_id, f"{i}.flac", 1000, now, "flac", "flac", now])
            features.append([file_id, 2, "ok", 1000, now, rng.gauss(120, 25), rng.random(), rng.random()])
    raw = get_engine().raw_connection()
    try:
        cur = raw.cursor()
        copy_rows(cur, "artists", ["id", "name", "sort_name", "name_normalized", "created_at", "updated_at"],
                  [[a, n, sort_name(n), search_key(n), now, now] for a, n, _ in artists])  # fmt: skip
        copy_rows(cur, "albums", ["id", "title", "title_normalized", "album_artist_id", "created_at", "updated_at"],
                  [[a, t, search_key(t), ar[0], now, now] for a, t, ar, _ in albums])  # fmt: skip
        copy_rows(cur, "tracks", ["id", "title", "title_normalized", "album_id", "duration_ms", "release_year", "available",
                                  "added_at", "created_at", "updated_at"], tracks)  # fmt: skip
        copy_rows(cur, "track_artists", ["track_id", "artist_id", "role", "position"], credits)
        copy_rows(cur, "track_genres", ["track_id", "genre_id", "source"], tags)
        copy_rows(cur, "audio_files", ["id", "track_id", "library_root_id", "relative_path", "size_bytes", "mtime", "codec",
                                       "container", "created_at"], files)  # fmt: skip
        copy_rows(cur, "audio_features", ["audio_file_id", "analyzer_version", "status", "file_size", "file_mtime", "bpm",
                                          "energy", "danceability"], features)  # fmt: skip
        cur.execute(
            "UPDATE tracks SET primary_audio_file_id = f.id FROM audio_files f WHERE f.track_id = tracks.id"
        )
        _songs(cur, rng, [t[0] for t in tracks], now)
        for n, (user_id, plays) in enumerate(zip(people, (events_n, *PLAYS), strict=True)):
            _listen(cur, rng, n, user_id, plays, [t for g in rng.sample(genres, 3) for t in by_genre[g]],
                    [t[0] for t in tracks], now)  # fmt: skip
        raw.commit()
        cur.execute("ANALYZE")
        raw.commit()
    finally:
        raw.close()
    return people


def _songs(cur: Any, rng: random.Random, tracks: list[uuid.UUID], now: datetime) -> None:
    """Every fiftieth track is a song with a second recording."""
    chosen = rng.sample(tracks, len(tracks) // 25)
    songs = [(uuid7(), chosen[i], chosen[i + 1]) for i in range(0, len(chosen) - 1, 2)]
    copy_rows(cur, "compositions", ["id", "title", "title_normalized", "created_at", "updated_at"],
              [[s, f"Song {n}", f"song {n}", now, now] for n, (s, _, _) in enumerate(songs)])  # fmt: skip
    copy_rows(cur, "recording_relationships", ["id", "track_id", "kind", "composition_id", "status", "origin", "confidence",
                                               "created_at", "updated_at"],
              [[uuid7(), t, "recording_of", s, "confirmed", "user", 1.0, now, now] for s, *two in songs for t in two])  # fmt: skip


def _listen(cur: Any, rng: random.Random, n: int, user_id: uuid.UUID, plays: int, likes: list[uuid.UUID],
            library: list[uuid.UUID], now: datetime) -> None:  # fmt: skip
    """Four of five plays go to their genres, most of those to a few hundred favorites."""
    favorites = rng.sample(likes, min(len(likes), max(20, min(1_500, plays // 10))))
    years = YEARS if plays >= 5_000 else 2
    batch: list[list[Any]] = []
    for k in range(plays):
        start = now - timedelta(minutes=rng.randint(60, years * 365 * 24 * 60))
        roll = rng.random()
        track_id = (
            rng.choice(favorites) if roll < 0.6 else rng.choice(likes) if roll < 0.8 else rng.choice(library)
        )
        played = rng.randint(5_000, 300_000)
        counted = played >= 30_000
        batch.append([uuid7(), user_id, track_id, f"b{n}-{k}", start, start + timedelta(milliseconds=played), played,
                      300_000, counted, counted and played > 270_000, not counted, now])  # fmt: skip
        if len(batch) == 100_000 or k == plays - 1:
            copy_rows(cur, "listening_events", ["id", "user_id", "track_id", "client_event_id", "started_at", "ended_at",
                                                "played_ms", "duration_ms", "counted", "completed", "skipped",
                                                "created_at"], batch)  # fmt: skip
            batch = []
    copy_rows(cur, "favorites", ["user_id", "entity_type", "entity_id", "created_at"],
              [[user_id, "track", t, now] for t in favorites[:200]])  # fmt: skip


def once(fn: Callable[[], Any]) -> tuple[float, Any]:
    start = time.perf_counter()
    found = fn()
    return time.perf_counter() - start, found


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--events", type=int, default=1_000_000)
    parser.add_argument("--tracks", type=int, default=100_000)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    rng = random.Random(args.seed)  # noqa: S311 - reproducible test data, not security

    from sonara.db.session import session_scope
    from sonara.services import events as realtime
    from sonara.worker import dispatch

    realtime.publish = lambda *_, **__: None  # type: ignore[assignment]  # (Redis isn't part of what's measured)
    dispatch.sender = lambda *_: None  # (no worker either: the jobs' work is called here)
    import fakeredis
    import redis

    from sonara.core.redis import get_redis
    from sonara.services.blend.taste import analysis, guest

    kept = Kept()
    analysis.get_redis = guest.get_redis = lambda: kept  # type: ignore[assignment,attr-defined,return-value]
    # everything else that uses Redis (notifications, Connect, the generation's progress) keeps it in memory too
    memory = fakeredis.FakeRedis(decode_responses=True)
    redis.Redis.from_url = lambda *_, **__: memory  # type: ignore[method-assign,assignment]
    get_redis.cache_clear()

    seeded, people = once(lambda: seed(args.events, args.tracks, rng))
    rows: list[tuple[str, str]] = [("Seeding (not part of Blend)", f"{seeded:.0f} s")]
    with session_scope() as db:
        rows += profiles(db, people)
        for size in (2, 5, 10):
            rows += blend(db, people[:size], kept)
        for size in (2, 5, 10):
            for length in (50, 200):
                rows += generation(db, people[:size], length)
    print(f"\n{args.tracks:,} tracks; one person with {args.events:,} listening events, nine with "
          f"{min(PLAYS):,} to {max(PLAYS):,}\n")  # fmt: skip
    print("| Measured | Time |")
    print("|---|---:|")
    for name, value in rows:
        print(f"| {name} | {value} |")
    return 0


def profiles(db: Any, people: list[uuid.UUID]) -> list[tuple[str, str]]:
    """Building everyone's profile, as the job does it, and checking whether one is out of date."""
    from sonara.models import BlendTasteProfile, User
    from sonara.services.blend import jobs
    from sonara.services.blend.taste import build, mine, profile
    from sonara.services.timemachine import aggregates

    rows = []
    spent, _ = once(lambda: [aggregates.rebuild_now(db, db.get(User, i)) for i in people])
    rows.append(("Time Machine counts everyone's history (not part of Blend)", f"{spent:.0f} s"))
    others = []
    for n, user_id in enumerate(people):
        user = db.get(User, user_id)
        with jobs.as_person(db, user):
            first, _ = once(lambda user=user: build.build(db, user, since=None, with_private=False))
            again, found = once(lambda user=user: build.build(db, user, since=None, with_private=False))
        db.add(BlendTasteProfile(user_id=user_id, data=found.to_json(), status="ready", confidence=found.confidence,
                                 plays=found.basis.plays or 0, cache_key=profile.cache_key(db, user, None, False),
                                 algorithm_version=profile.ALGORITHM, built_at=datetime.now(UTC)))  # fmt: skip
        db.commit()
        if n == 0:
            rows.append(
                (f"Profile of {found.basis.plays:,} counted plays", f"{first:.1f} s (again {again:.1f} s)")
            )
        else:
            others.append(first)
    rows.append((f"Profiles of the other nine ({min(PLAYS):,} to {max(PLAYS):,} plays)",
                 f"{min(others):.2f} to {max(others):.2f} s"))  # fmt: skip
    heavy = db.get(User, people[0])
    for name, fn in (
        ("Is a profile out of date? (hourly, per person; the heavy listener)", lambda: profile.cache_key(db, heavy, None, False)),
        ("Page: my taste (the heavy listener)", lambda: mine.out(db, heavy)),
    ):  # fmt: skip
        rows.append((name, "{:.0f} ms ({:.0f})".format(*timed(fn))))
    return rows


def blend(db: Any, ids: list[uuid.UUID], kept: Kept) -> list[tuple[str, str]]:
    """Comparing these people and what their Blend's pages read."""
    from sonara.models import BlendMember, User
    from sonara.services.blend import config, consent, service
    from sonara.services.blend.taste import analysis, compatibility, for_blend

    users = [db.get(User, i) for i in ids]
    choices = consent.Choices(sharing=config.Sharing())
    row = service.create(db, users[0], name=f"{len(ids)} people", type_="group", choices=choices, settings=None,
                         timezone="UTC")  # fmt: skip
    for n, user in enumerate(users[1:], start=1):
        member = BlendMember(blend_id=row.id, user_id=user.id, role="participant", color=n)
        db.add(member)
        db.flush()
        consent.record(db, row, member, choices)
    db.commit()
    name = f"{len(ids)} people: "

    def compare() -> Any:
        tastes = for_blend(db, row, purpose="compatibility")
        return tastes, {
            (x, y): compatibility.compare(tastes[x], tastes[y]) for x, y in combinations(sorted(tastes), 2)
        }

    spent, (tastes, pairs) = once(compare)
    compatibility._record(db, row, tastes, pairs)
    db.commit()
    kept.values.clear()
    early, _ = once(lambda: analysis.shared(db, row, users[0]))
    db.commit()
    prepared, _ = once(lambda: analysis.prepare(db, row))
    return [
        (f"{name}comparing ({len(pairs)} pairs, profiles read)", f"{spent * 1000:.0f} ms"),
        (f"{name}analysis and bridges (the job)", f"{prepared:.1f} s"),
        (f"{name}page: what you have in common, before the job", f"{early * 1000:.0f} ms"),
        (f"{name}page: compatibility", "{:.0f} ms ({:.0f})".format(*timed(lambda: compatibility.out(db, row, users[0])))),
        (f"{name}page: what you have in common", "{:.0f} ms ({:.0f})".format(*timed(lambda: analysis.shared(db, row, users[0])))),
    ]  # fmt: skip


def generation(db: Any, ids: list[uuid.UUID], length: int) -> list[tuple[str, str]]:
    """The first playlist of a Blend of these people and a refresh, as the worker makes them, and the plan alone. Each
    starts with nothing kept of artists like others (``bridging.similar_to_each``), as on another worker or after the
    library changed; one more refresh uses what the jobs before it kept."""
    from sonara.core.timeutil import utcnow
    from sonara.models import BlendJob, BlendMember, User
    from sonara.services.blend import config, consent, generate, generate_plan, jobs, service
    from sonara.services.blend.taste import bridging

    users = [db.get(User, i) for i in ids]
    choices = consent.Choices(sharing=config.Sharing())
    row = service.create(db, users[0], name=f"{len(ids)} people, {length} tracks", type_="group", choices=choices,
                         settings={"rules": {"length": {"unit": "tracks", "value": length}}}, timezone="UTC")  # fmt: skip
    for n, user in enumerate(users[1:], start=1):
        member = BlendMember(blend_id=row.id, user_id=user.id, role="participant", color=n)
        db.add(member)
        db.flush()
        consent.record(db, row, member, choices)
    db.commit()

    def made(*, kept: bool = False) -> tuple[float, int]:
        if not kept:
            bridging._KEPT.clear()
        row.last_generated_at = row.last_generated_at and utcnow() - timedelta(hours=1)  # (no cooldown here)
        job = jobs.request_refresh(db, row, "manual", actor=users[0])
        assert job is not None
        db.commit()
        spent, status = once(lambda: jobs.run(job.id, worker_id="bench"))
        db.expire_all()
        done = db.get(BlendJob, job.id)
        if status != "completed":
            raise SystemExit(f"The generation ended {status}: {done.error if done else None}")
        return spent, int((done.result or {}).get("tracks") or 0)

    def planned(n: int) -> float:
        bridging._KEPT.clear()
        return once(lambda: generate_plan.make(db, row, settings, entries, seed=n, now=utcnow()))[0]

    first, tracks = made()
    again, _ = made()
    kept, _ = made(kept=True)
    settings = config.load(row)
    entries = generate.current(db, row)
    plans = sorted(planned(n) for n in range(3))
    db.rollback()
    name = f"{len(ids)} people, {length} tracks: "
    return [
        (f"{name}first playlist (the job; {tracks} tracks)", f"{first:.1f} s"),
        (f"{name}refresh (the job)", f"{again:.1f} s"),
        (f"{name}refresh with the similar artists kept (the job)", f"{kept:.1f} s"),
        (f"{name}the plan alone (median of 3)", f"{plans[1]:.1f} s"),
    ]


if __name__ == "__main__":
    sys.exit(main())
