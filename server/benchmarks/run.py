"""Time API requests against a database filled by ``benchmarks.seed``.

Usage (from ``server/``)::

    SONARA_DATABASE_URL=... SONARA_REDIS_URL=... uv run python -m benchmarks.run --label "100k tracks"

Each request runs twice to warm up, then ``--repeat`` times; the median and the slowest are reported in
milliseconds. Requests go through the real application (routing, auth, serialization) in-process, so network
and the gateway aren't included.
"""

from __future__ import annotations

import argparse
import json
import statistics
import time
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient


def measure(fn: Callable[[], Any], repeat: int) -> tuple[float, float]:
    for _ in range(2):
        fn()
    samples = []
    for _ in range(repeat):
        start = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - start) * 1000)
    return statistics.median(samples), max(samples)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=7)
    parser.add_argument("--label", default="")
    parser.add_argument("--json", help="also write results to this file")
    args = parser.parse_args()

    from sonara.main import create_app

    with TestClient(create_app(), base_url="http://bench") as client:
        r = client.post("/api/v1/auth/login", json={"username": "bench", "password": "bench-password-1",
                                                    "issue_token": True})  # fmt: skip
        r.raise_for_status()
        headers = {"Authorization": f"Bearer {r.json()['token']}"}

        def get(path: str, **params: Any) -> Callable[[], Any]:
            def call() -> Any:
                response = client.get(path, params=params, headers=headers)
                if response.status_code != 200:
                    raise RuntimeError(f"{path}: {response.status_code} {response.text[:200]}")
                return response

            return call

        def post(path: str, body: dict[str, Any]) -> Callable[[], Any]:
            def call() -> Any:
                response = client.post(path, json=body, headers=headers)
                if response.status_code not in (200, 201):
                    raise RuntimeError(f"{path}: {response.status_code} {response.text[:200]}")
                return response

            return call

        first = client.get("/api/v1/tracks", params={"limit": 1}, headers=headers).json()["items"][0]
        album_id, artist_id = first["album"]["id"], first["artists"][0]["id"]
        sidebar = client.get("/api/v1/playlists", headers=headers).json()["playlists"]
        big = next(p for p in sidebar if p["name"] == "Everything (bench)")
        word = first["title"].split()[0]
        typo = word[:-1] + ("x" if word[-1] != "x" else "y")
        genres = client.get("/api/v1/genres", headers=headers).json()["items"]
        genre_id = max(genres, key=lambda g: g.get("track_count", 0))["id"]
        # Page 20 of the track list, through cursors.
        cursor = None
        for _ in range(20):
            page = client.get("/api/v1/tracks", params={"limit": 50, **({"cursor": cursor} if cursor else {})},
                              headers=headers).json()  # fmt: skip
            cursor = page["next_cursor"]

        cases: list[tuple[str, Callable[[], Any]]] = [
            ("Tracks, first page (50)", get("/api/v1/tracks", limit=50)),
            ("Tracks, page 20 by cursor", get("/api/v1/tracks", limit=50, cursor=cursor)),
            ("Albums, first page (50)", get("/api/v1/albums", limit=50)),
            ("Artists, first page (50)", get("/api/v1/artists", limit=50)),
            ("Album page", get(f"/api/v1/albums/{album_id}")),
            ("Artist page", get(f"/api/v1/artists/{artist_id}")),
            ("Search, a word", get("/api/v1/search", q=word)),
            ("Search, with a typo", get("/api/v1/search", q=typo)),
            ("Search suggestions", get("/api/v1/search/suggest", q=word[:3])),
            ("Phrase search (\"unplayed … from the 2010s\")", get("/api/v1/search/extras", q=f"unplayed {word} from the 2010s")),
            ("Genres", get("/api/v1/genres")),
            ("Sidebar playlists", get("/api/v1/playlists")),
            ("Playlist entries, first 200 of 10k", get(f"/api/v1/playlists/{big['id']}/entries", limit=200)),
            ("Playlist entries, first 200 of 10k by title", get(f"/api/v1/playlists/{big['id']}/entries", sort="title",
                                                               limit=200)),
            ("Playlist entries, first 200 of 10k by artist", get(f"/api/v1/playlists/{big['id']}/entries", sort="artist",
                                                                limit=200)),
            ("Liked Songs, first page", get("/api/v1/me/favorites/tracks", limit=50)),
            ("Smart playlist preview (genre rule)", post("/api/v1/smart-playlists/preview", {
                "rules": {"match": "all", "rules": [{"field": "genre", "op": "eq", "value": genre_id},
                                                    {"field": "play_count", "op": "gt", "value": 0}]},
                "sort": "play_count", "sort_direction": "desc", "limit_tracks": 100})),
            ("Track radio", get(f"/api/v1/radio/track/{first['id']}")),
            ("Home recommendations (cached)", get("/api/v1/recommendations/home")),
            ("Statistics overview, all time", get("/api/v1/statistics/overview", range="all")),
            ("Top artists, last year", get("/api/v1/statistics/artists", range="365d")),
            ("Daily history, last year", get("/api/v1/statistics/history", bucket="day", range="365d")),
            ("Wrapped, this year", get("/api/v1/statistics/wrapped", year=time.gmtime().tm_year)),
            ("Admin overview", get("/api/v1/admin/overview")),
        ]  # fmt: skip
        start = time.perf_counter()
        client.get(
            "/api/v1/recommendations/home", params={"refresh": True}, headers=headers
        ).raise_for_status()
        cold_home = (time.perf_counter() - start) * 1000

        results = []
        for name, fn in cases:
            median, worst = measure(fn, args.repeat)
            results.append({"name": name, "median_ms": round(median, 1), "max_ms": round(worst, 1)})
        results.append({"name": "Home recommendations (rebuild)", "median_ms": round(cold_home, 1),
                        "max_ms": round(cold_home, 1)})  # fmt: skip

    title = f"### {args.label}" if args.label else ""
    print(title)
    print("| Request | Median (ms) | Slowest (ms) |\n|---|---:|---:|")
    for r in results:
        print(f"| {r['name']} | {r['median_ms']} | {r['max_ms']} |")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump({"label": args.label, "results": results}, handle, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
