"""Fill a dedicated database with a synthetic library for benchmarks.

Usage (from ``server/``, against an EMPTY database you don't need)::

    SONARA_DATABASE_URL=postgresql+psycopg://USER:PASS@HOST:PORT/sonara_bench \\
        uv run python -m benchmarks.seed --tracks 100000

Creates artists, albums, tracks with credits, audio-file rows (no real files), genres, an administrator
``bench`` / ``bench-password-1``, a heavy listening history, favorites, playlists (one with 10 000 entries)
and a smart playlist. Rows are written with ``COPY``, so 300 000 tracks take a couple of minutes.
"""

from __future__ import annotations

import argparse
import csv
import io
import random
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sonara.core.ids import uuid7
from sonara.services.library.text import search_key, sort_name

SYLLABLES = ("ka", "lo", "mi", "ra", "ven", "tor", "sa", "lin", "dor", "e", "vy", "nal", "qu", "is", "mon", "ta",
             "re", "bel", "zu", "an", "fy", "ol", "cer", "um", "pha", "di", "ro", "ix", "sel", "ma")  # fmt: skip
CODECS = (("flac", "flac", True, None, 44100, 16), ("mp3", "mp3", False, 320, 44100, None),
          ("aac", "m4a", False, 256, 44100, None), ("opus", "ogg", False, 160, 48000, None))  # fmt: skip


def word(rng: random.Random) -> str:
    return "".join(rng.choice(SYLLABLES) for _ in range(rng.randint(2, 3))).capitalize()


def phrase(rng: random.Random, low: int = 1, high: int = 3) -> str:
    return " ".join(word(rng) for _ in range(rng.randint(low, high)))


def copy_rows(cursor: Any, table: str, columns: list[str], rows: list[list[Any]]) -> None:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    buffer.seek(0)
    cols = ", ".join(columns)
    with cursor.copy(f"COPY {table} ({cols}) FROM STDIN WITH (FORMAT csv, NULL '')") as copy:
        while chunk := buffer.read(1 << 20):
            copy.write(chunk)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tracks", type=int, default=10_000)
    parser.add_argument("--events", type=int, default=None, help="listening events for the bench user")
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args()
    n = args.tracks
    events_n = args.events if args.events is not None else min(100_000, n)
    rng = random.Random(args.seed)  # noqa: S311 - reproducible test data, not security
    started = time.monotonic()

    from sqlalchemy import select

    from sonara.db.migrations import upgrade_to_head
    from sonara.db.session import get_engine, session_scope
    from sonara.models import Genre, LibraryRoot, StorageLocation, StorageProvider, Track
    from sonara.services import accounts
    from sonara.services.settings import SetupState, put_group

    upgrade_to_head()
    with session_scope() as db:
        if db.scalar(select(Track.id).limit(1)) is not None:
            print("The database already has tracks; use an empty database.", file=sys.stderr)
            return 1
        user = accounts.create_user(db, username="bench", password="bench-password-1", display_name="Bench",  # noqa: S106
                                    email=None, role_codes=["admin"])  # fmt: skip
        user_id = user.id
        put_group(db, "setup", SetupState(completed=True, completed_at=datetime.now(UTC).isoformat()))
        genre_ids = list(db.scalars(select(Genre.id)))
        provider = StorageProvider(name="Bench", kind="local", flavor="local")
        db.add(provider)
        db.flush()
        location = StorageLocation(provider_id=provider.id, name="Bench", purpose="library", enabled=True,
                                   health_status="healthy")  # fmt: skip
        db.add(location)
        db.flush()
        root = LibraryRoot(name="Bench", path="/music/bench", storage_location_id=location.id)
        db.add(root)
        db.flush()
        root_id = root.id
    now = datetime.now(UTC)

    artists_n = max(50, n // 8)
    albums_n = max(20, n // 10)
    artist_rows, artist_ids, used = [], [], set()
    for _ in range(artists_n):
        artist_id, name = uuid7(), phrase(rng, 1, 2)
        while search_key(name) in used:  # artist names are unique (unless they have MusicBrainz ids)
            name = f"{name} {word(rng)}"
        used.add(search_key(name))
        artist_ids.append(artist_id)
        artist_rows.append([artist_id, name, sort_name(name), search_key(name), now, now])
    album_rows, albums = [], []
    for _ in range(albums_n):
        album_id, title, artist = uuid7(), phrase(rng, 1, 3), rng.choice(artist_ids)
        year = rng.randint(1960, 2026)
        albums.append((album_id, title, artist, year))
        album_rows.append([album_id, title, search_key(title), artist, year, now, now])
    artist_names = {row[0]: row[1] for row in artist_rows}

    track_rows, file_rows, credit_rows, genre_rows, track_ids = [], [], [], [], []
    for i in range(n):
        album_id, album_title, album_artist, year = albums[i % albums_n]
        track_id, file_id, title = uuid7(), uuid7(), phrase(rng, 1, 4)
        track_ids.append(track_id)
        duration = rng.randint(90_000, 420_000)
        names = [artist_names[album_artist]]
        credit_rows.append([track_id, album_artist, "primary", 0])
        if rng.random() < 0.1:
            featured = rng.choice(artist_ids)
            if featured != album_artist:
                credit_rows.append([track_id, featured, "featured", 1])
                names.append(artist_names[featured])
        text = " ".join(
            filter(None, [search_key(title), search_key(" ".join(names)), search_key(album_title)])
        )
        added = now - timedelta(days=rng.randint(0, 1500))
        track_rows.append([track_id, title, search_key(title), album_id, 1, (i // albums_n) % 20 + 1, duration, year,
                           rng.random() < 0.05, file_id, True, text, added, now, now])  # fmt: skip
        codec, container, lossless, bitrate, rate, depth = rng.choice(CODECS)
        file_rows.append([file_id, track_id, root_id, f"{album_artist}/{album_id}/{i:06d}.{container}",
                          rng.randint(3_000_000, 60_000_000), now, codec, container, bitrate, rate, depth, 2, duration,
                          lossless, "present", now, now])  # fmt: skip
        if genre_ids:
            for genre in rng.sample(genre_ids, k=1 if rng.random() < 0.7 else 2):
                genre_rows.append([track_id, genre, "tags", 1.0, now])

    raw = get_engine().raw_connection()
    try:
        cursor = raw.cursor()
        copy_rows(cursor, "artists", ["id", "name", "sort_name", "name_normalized", "created_at", "updated_at"],
                  artist_rows)  # fmt: skip
        copy_rows(cursor, "albums", ["id", "title", "title_normalized", "album_artist_id", "release_year",
                                     "created_at", "updated_at"], album_rows)  # fmt: skip
        # Tracks and files point at each other: insert tracks without the file first.
        copy_rows(cursor, "tracks", ["id", "title", "title_normalized", "album_id", "disc_number", "track_number",
                                     "duration_ms", "release_year", "explicit", "primary_audio_file_id", "available",
                                     "search_text", "added_at", "created_at", "updated_at"],
                  [[*r[:9], None, *r[10:]] for r in track_rows])  # fmt: skip
        copy_rows(cursor, "audio_files", ["id", "track_id", "library_root_id", "relative_path", "size_bytes", "mtime",
                                          "codec", "container", "bitrate_kbps", "sample_rate_hz", "bit_depth",
                                          "channels", "duration_ms", "lossless", "status", "scanned_at",
                                          "created_at"], file_rows)  # fmt: skip
        cursor.execute(
            "UPDATE tracks t SET primary_audio_file_id = f.id FROM audio_files f WHERE f.track_id = t.id"
        )
        copy_rows(cursor, "track_artists", ["track_id", "artist_id", "role", "position"], credit_rows)
        if genre_rows:
            copy_rows(
                cursor,
                "track_genres",
                ["track_id", "genre_id", "source", "confidence", "created_at"],
                genre_rows,
            )

        # A heavy listener: events over two years, favorites, ratings, playlists.
        event_rows, stats = [], {}
        favourites = rng.sample(track_ids, k=min(len(track_ids) // 5, 5000))
        for k in range(events_n):
            track_id = rng.choice(favourites) if rng.random() < 0.6 else rng.choice(track_ids)
            start = now - timedelta(minutes=rng.randint(10, 2 * 365 * 24 * 60))
            played = rng.randint(5_000, 300_000)
            counted = played >= 30_000
            skipped = not counted
            event_rows.append([uuid7(), user_id, track_id, f"bench-{k}", start, start + timedelta(milliseconds=played),
                               played, 300_000, counted, counted and played > 270_000, skipped, start])  # fmt: skip
            s = stats.setdefault(track_id, [0, 0, 0, 0, None])
            s[0] += counted
            s[1] += played
            s[2] += skipped
            s[3] += counted and played > 270_000
            if counted and (s[4] is None or start > s[4]):
                s[4] = start
        copy_rows(cursor, "listening_events", ["id", "user_id", "track_id", "client_event_id", "started_at", "ended_at",
                                               "played_ms", "duration_ms", "counted", "completed", "skipped",
                                               "created_at"], event_rows)  # fmt: skip
        copy_rows(cursor, "user_track_statistics", ["user_id", "track_id", "play_count", "total_listened_ms",
                                                    "skip_count", "complete_count", "last_played_at"],
                  [[user_id, t, s[0], s[1], s[2], s[3], s[4]] for t, s in stats.items()])  # fmt: skip
        copy_rows(cursor, "favorites", ["user_id", "entity_type", "entity_id", "created_at"],
                  [[user_id, "track", t, now - timedelta(days=rng.randint(0, 700))] for t in favourites[:2000]])  # fmt: skip

        from sonara.core.ordering import keys_after

        big_id = uuid7()
        size = min(10_000, n)
        playlists = [[big_id, user_id, "Everything (bench)", "custom", "a0", size]]
        entries = [[uuid7(), big_id, t, key, user_id, now] for t, key in
                   zip(rng.sample(track_ids, k=size), keys_after(None, size), strict=True)]  # fmt: skip
        for p in range(50):
            pid = uuid7()
            members = rng.sample(track_ids, k=min(40, n))
            playlists.append([pid, user_id, f"Bench {p}", "custom", f"b{p:03d}", len(members)])
            entries.extend([uuid7(), pid, t, key, user_id, now] for t, key in
                           zip(members, keys_after(None, len(members)), strict=True))  # fmt: skip
        copy_rows(
            cursor, "playlists", ["id", "owner_id", "name", "kind", "position", "entry_count"], playlists
        )
        copy_rows(cursor, "playlist_entries", ["id", "playlist_id", "track_id", "position", "added_by_id", "added_at"],
                  entries)  # fmt: skip
        raw.commit()
        cursor.execute("ANALYZE")
        raw.commit()
    finally:
        raw.close()
    print(f"Seeded {n} tracks, {artists_n} artists, {albums_n} albums, {events_n} listening events "
          f"in {time.monotonic() - started:.0f} s.")  # fmt: skip
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
