"""Time many small range requests of one audio file: what a player that reads ahead in pieces sends (Phase 43).

Every stream request is counted for the administrators' statistics, so this is where counting could hurt: a song played
in 64 KiB pieces is over a hundred requests. The server runs in a process of its own (uvicorn, as in production,
without the gateway) and this script is the player. Usage (from ``server/``), each in its own terminal::

    SONARA_DATABASE_URL=... SONARA_REDIS_URL=... uv run python -m benchmarks.streams serve --port 8101
    uv run python -m benchmarks.streams load "counted=http://127.0.0.1:8101"

``serve`` prepares an EMPTY database you don't need (an account, a library folder in a temporary folder and one track of
random bytes); ``--no-counting`` turns ``insights.meter_local_streams`` off. To compare versions, start each on its own
database, Redis database and port, and give ``load`` all of them: it takes turns between them every few hundred
requests, so whatever else the machine is doing slows all of them alike. Each cell: the median time of a request (the
95th percentile), requests per second, and the server's processor time per request, which depends least on the rest of
the machine.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import random
import statistics
import sys
import tempfile
import threading
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

USER, PASSWORD = "bench", "bench-password-1"


def serve(args: argparse.Namespace) -> int:
    with tempfile.TemporaryDirectory(prefix="sonara-bench-streams-", ignore_cleanup_errors=True) as folder:
        return _serve(args, Path(folder).resolve())


def _serve(args: argparse.Namespace, folder: Path) -> int:
    music, data = folder / "music", folder / "data"
    music.mkdir()
    data.mkdir()
    os.environ["SONARA_LIBRARY_BASES"] = str(music)
    os.environ["SONARA_DATA_DIR"], os.environ["SONARA_DOWNLOADS_DIR"] = str(data), str(data / "downloads")

    import uvicorn
    from sqlalchemy import select

    import sonara
    from sonara.db.migrations import upgrade_to_head
    from sonara.db.session import session_scope
    from sonara.main import create_app
    from sonara.models import AudioFile, Track
    from sonara.services import accounts, library_roots
    from sonara.services.settings import InsightsSettings, SetupState, put_group

    upgrade_to_head()
    song = music / "song.mp3"
    song.write_bytes(random.Random(1).randbytes(args.megabytes * 1024 * 1024))  # noqa: S311 - content only
    with session_scope() as db:
        if db.scalar(select(Track.id).limit(1)) is not None:
            print("The database already has tracks; use an empty database.", file=sys.stderr)
            return 1
        user = accounts.create_user(db, username=USER, password=PASSWORD, display_name="Bench", email=None,
                                    role_codes=["admin"])  # fmt: skip
        put_group(db, "setup", SetupState(completed=True, completed_at=datetime.now(UTC).isoformat()))
        root = library_roots.create_root(db, actor=user, name="Bench", path=str(music), read_only=False, managed=False,
                                         enabled=True, excluded_patterns=[], create=False, ip_address=None)  # fmt: skip
        track = Track(title="Song", title_normalized="song", duration_ms=240_000)
        db.add(track)
        db.flush()
        stat = song.stat()
        audio = AudioFile(track_id=track.id, library_root_id=root.id, relative_path=song.name, size_bytes=stat.st_size,
                          mtime=datetime.fromtimestamp(int(stat.st_mtime), UTC), codec="mp3",
                          container="mp3", bitrate_kbps=320, sample_rate_hz=44100, duration_ms=240_000,
                          lossless=False, status="present")  # fmt: skip
        db.add(audio)
        db.flush()
        track.primary_audio_file_id = audio.id
        if args.no_counting:
            put_group(db, "insights", InsightsSettings(meter_local_streams=False))
    print(f"Sonara {sonara.__version__} from {Path(sonara.__file__).parent}", flush=True)
    uvicorn.run(WithCPU(create_app()), host="127.0.0.1", port=args.port, proxy_headers=False, access_log=False,
                log_level="warning")  # fmt: skip
    return 0


class WithCPU:
    """The application, plus ``GET /bench/cpu``: the seconds of processor time this server has used."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["path"] != "/bench/cpu":
            await self.app(scope, receive, send)
            return
        body = str(time.process_time()).encode()
        await send(
            {"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]}
        )
        await send({"type": "http.response.body", "body": body})


class Server:
    """One server under test: signed in, and the address of its only track."""

    def __init__(self, label: str, url: str) -> None:
        self.label, self.url, self.at = label, url, urlsplit(url)
        body = json.dumps({"username": USER, "password": PASSWORD, "issue_token": True}).encode()
        request = urllib.request.Request(f"{url}/api/v1/auth/login", data=body,  # noqa: S310 - a local server
                                         headers={"Content-Type": "application/json"})  # fmt: skip
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            self.headers = {"Authorization": f"Bearer {json.load(response)['token']}"}
        request = urllib.request.Request(f"{url}/api/v1/tracks?limit=1", headers=self.headers)  # noqa: S310
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            self.path = f"/api/v1/tracks/{json.load(response)['items'][0]['id']}/stream"
        connection = http.client.HTTPConnection(self.at.hostname or "", self.at.port, timeout=30)
        connection.request("HEAD", self.path, headers=self.headers)
        self.size = int(connection.getresponse().headers["content-length"])
        connection.close()

    def cpu(self) -> float:
        with urllib.request.urlopen(f"{self.url}/bench/cpu", timeout=30) as response:  # noqa: S310
            return float(response.read())

    def play(self, piece: int, requests: int, out: list[float], start: int) -> None:
        """One player: a connection that's kept, and the file piece by piece."""
        connection = http.client.HTTPConnection(self.at.hostname or "", self.at.port, timeout=60)
        position = start
        for _ in range(requests):
            if position + piece > self.size:
                position = 0
            headers = {**self.headers, "Range": f"bytes={position}-{position + piece - 1}"}
            began = time.perf_counter()
            connection.request("GET", self.path, headers=headers)
            response = connection.getresponse()
            received = len(response.read())
            out.append((time.perf_counter() - began) * 1000)
            if response.status != 206 or received != piece:
                raise RuntimeError(f"{self.label}: {response.status}, {received} bytes")
            position += piece
        connection.close()


def load(args: argparse.Namespace) -> int:
    servers = [Server(*s.split("=", 1)) for s in args.servers]
    cases = [
        ("1 player, 64 KiB pieces", 1, 65536, 200),
        ("1 player, 4 KiB pieces", 1, 4096, 200),
        ("8 players, 64 KiB pieces", 8, 65536, 50),
        ("1 player, 1 MiB pieces", 1, 1 << 20, 50),
    ]
    print(f"| Requests | {' | '.join(s.label for s in servers)} |")
    print("|---|" + "---:|" * len(servers))
    for name, players, piece, each in cases:
        times: dict[str, list[float]] = {s.label: [] for s in servers}
        spent, cpu = dict.fromkeys(times, 0.0), dict.fromkeys(times, 0.0)
        for round_ in range(-1, args.rounds):  # the first round warms up
            order = servers[round_ % len(servers) :] + servers[: round_ % len(servers)]
            for server in order:
                lists: list[list[float]] = [[] for _ in range(players)]
                threads = [
                    threading.Thread(target=server.play, args=(piece, each, lists[i], i * piece * 7))
                    for i in range(players)
                ]
                used, began = server.cpu(), time.perf_counter()
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                if sum(map(len, lists)) != players * each:
                    raise RuntimeError(f"{server.label}: a player stopped early")
                if round_ >= 0:
                    spent[server.label] += time.perf_counter() - began
                    cpu[server.label] += server.cpu() - used
                    times[server.label] += [ms for found in lists for ms in found]
        cells = []
        for server in servers:
            found = sorted(times[server.label])
            p95 = found[int(len(found) * 0.95)]
            rate, each_cpu = len(found) / spent[server.label], cpu[server.label] / len(found) * 1000
            cells.append(
                f"{statistics.median(found):.1f} ms ({p95:.1f}), {rate:.0f}/s, {each_cpu:.1f} ms CPU"
            )
        print(f"| {name} | {' | '.join(cells)} |", flush=True)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    serving = commands.add_parser("serve")
    serving.add_argument("--port", type=int, default=8101)
    serving.add_argument("--megabytes", type=int, default=10)
    serving.add_argument("--no-counting", action="store_true")
    loading = commands.add_parser("load")
    loading.add_argument("servers", nargs="+", metavar="LABEL=URL")
    loading.add_argument("--rounds", type=int, default=10)
    args = parser.parse_args()
    return serve(args) if args.command == "serve" else load(args)


if __name__ == "__main__":
    raise SystemExit(main())
