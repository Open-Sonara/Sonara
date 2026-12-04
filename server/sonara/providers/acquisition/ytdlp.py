"""yt-dlp acquisition provider (subprocess based).

yt-dlp runs in a separate process with a fixed argument list, ``--ignore-config`` (no config-file
injection), a minimal environment (no Sonara secrets), a working directory owned by the job, a hard
timeout that kills the whole process group, and size/live-stream filters. Sonara never passes
user-supplied options to it and never handles DRM-protected or access-restricted content: such media
is reported as unavailable.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from sonara.providers.acquisition import youtube
from sonara.providers.acquisition.base import (
    DOWNLOAD_RATE_BPS,
    AcquisitionError,
    CollectionInfo,
    MediaInfo,
    Progress,
    ProgressSink,
    SourceRef,
)

logger = logging.getLogger(__name__)

AUDIO_EXTENSIONS = {".opus", ".m4a", ".mp3", ".ogg", ".oga", ".flac", ".wav", ".webm", ".aac"}
_PROGRESS_PREFIX = "SONARA-PROGRESS "
_UNAVAILABLE = re.compile(
    r"(video unavailable|private video|this video (is|has been) (no longer available|removed)|"
    r"not available in your country|blocked it in your country|members[- ]only|join this channel|"
    r"sign in to confirm your age|age[- ]restricted|requires payment|premium|copyright|"
    r"this live event|is not available|has been terminated|account associated with this video)",
    re.IGNORECASE,
)
_BOT_CHECK = re.compile(r"sign in to confirm you.?re not a bot", re.IGNORECASE)
_TRANSIENT = re.compile(r"(timed out|temporar|connection|reset by peer|http error 5\d\d|429|too many requests|"
                        r"unable to download webpage|network|name resolution)", re.IGNORECASE)  # fmt: skip


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


def _complete(media: MediaInfo) -> bool:
    """Says who made it and how long it is (YouTube Music's search results don't)."""
    return media.duration_s is not None and bool(media.artist or media.uploader)


def _env(workdir: Path) -> dict[str, str]:
    """Minimal environment: no SONARA_* variables (secrets) reach the subprocess."""
    keep = {
        k: v
        for k, v in os.environ.items()
        if k in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT", "TZ", "TEMP", "TMP")
    }
    keep["HOME"] = str(workdir)
    keep["PYTHONIOENCODING"] = "utf-8"
    return keep


def _limits() -> None:  # pragma: no cover - runs in the child on POSIX only
    if sys.platform != "win32":
        import resource

        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024))


class YtDlpProvider:
    id = youtube.PROVIDER
    name = "YouTube (yt-dlp)"
    LOOKUPS = 2  # YouTube Music results looked up one by one in a search

    def __init__(self, *, describe_timeout_s: int = 60, download_timeout_s: int = 1800) -> None:
        self.describe_timeout_s = describe_timeout_s
        self.download_timeout_s = download_timeout_s

    # --- process helpers -------------------------------------------------------------------------------------
    def _base_args(self) -> list[str]:
        return [
            sys.executable, "-m", "yt_dlp",
            "--ignore-config", "--no-cache-dir", "--no-warnings", "--no-color",
            "--socket-timeout", "30", "--retries", "3", "--fragment-retries", "3",
        ]  # fmt: skip

    @staticmethod
    def _rate_args() -> list[str]:
        """``--limit-rate`` for an automatic download with a bandwidth cap (a number Sonara computed)."""
        rate = DOWNLOAD_RATE_BPS.get()
        return ["--limit-rate", str(max(1024, int(rate)))] if rate else []

    def _run_json(self, args: list[str], workdir: Path) -> dict[str, Any]:
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            proc = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                [*self._base_args(), *args],
                capture_output=True,
                timeout=self.describe_timeout_s,
                cwd=workdir,
                env=_env(workdir),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AcquisitionError("The source did not respond in time.", "transient") from exc
        if proc.returncode != 0:
            raise self._classify(proc.stderr.decode("utf-8", "replace"))
        try:
            data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
        except json.JSONDecodeError as exc:
            raise AcquisitionError("Unexpected response from yt-dlp.", "internal") from exc
        if not isinstance(data, dict):
            raise AcquisitionError("Unexpected response from yt-dlp.", "internal")
        return data

    @staticmethod
    def _classify(stderr: str) -> AcquisitionError:
        if _BOT_CHECK.search(stderr):
            # YouTube refuses the server's address (common for data centres). Sonara doesn't sign in to YouTube
            # or pass browser cookies, so yt-dlp's advice doesn't apply and retrying won't help.
            return AcquisitionError(
                "YouTube is refusing this server: it asks to sign in to prove it isn't a bot, which happens to "
                "many servers in data centres. Sonara doesn't sign in to YouTube, so YouTube doesn't work from "
                "this server; other sources still do.",
                "unavailable",
            )
        line = next((ln for ln in reversed(stderr.splitlines()) if ln.strip()), "unknown error")
        message = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?([A-Za-z0-9_-]{11}:\s*)?", "", line.strip())[:500]
        if _UNAVAILABLE.search(stderr):
            return AcquisitionError(f"Unavailable: {message}", "unavailable")
        if _TRANSIENT.search(stderr):
            return AcquisitionError(f"Temporary problem: {message}", "transient")
        return AcquisitionError(message or "yt-dlp failed", "internal")

    # --- provider API -----------------------------------------------------------------------------------------
    def parse(self, url: str) -> SourceRef:
        return youtube.parse_source(url)

    @staticmethod
    def _media(entry: dict[str, Any], fallback: SourceRef | None = None) -> MediaInfo | None:
        video_id = str(entry.get("id") or "")
        try:
            ref = youtube.video(video_id) if video_id else fallback
        except ValueError:
            return None
        if ref is None:
            return None
        duration = entry.get("duration")
        year = entry.get("release_year")
        return MediaInfo(
            ref=ref,
            title=str(entry.get("title") or video_id)[:500],
            uploader=(entry.get("uploader") or entry.get("channel")),
            channel_id=entry.get("channel_id"),
            duration_s=int(duration) if isinstance(duration, int | float) else None,
            is_live=bool(entry.get("is_live") or entry.get("live_status") in ("is_live", "is_upcoming")),
            availability=entry.get("availability"),
            artist=(entry.get("artist") or entry.get("creator")),
            track=entry.get("track"),
            album=entry.get("album"),
            release_year=int(year) if isinstance(year, int) else None,
            description=str(entry.get("description") or "")[:20_000] or None,
            chapters=[{"start_time": c.get("start_time"), "end_time": c.get("end_time"), "title": str(c.get("title") or "")[:300]}
                      for c in (entry.get("chapters") or [])[:500] if isinstance(c, dict)],
        )  # fmt: skip

    def describe(self, ref: SourceRef) -> MediaInfo:
        workdir = Path(os.environ.get("TMPDIR", "/tmp")) / "sonara-describe"  # noqa: S108 - scratch only
        data = self._run_json(
            ["--dump-single-json", "--no-playlist", "--skip-download", "--", ref.canonical_url], workdir
        )
        media = self._media(data, ref)
        if media is None:
            raise AcquisitionError("Could not read media information.", "internal")
        return media

    def enumerate(self, ref: SourceRef, *, limit: int) -> CollectionInfo:
        workdir = Path(os.environ.get("TMPDIR", "/tmp")) / "sonara-describe"  # noqa: S108 - scratch only
        data = self._run_json(
            ["--flat-playlist", "--dump-single-json", "--playlist-end", str(limit), "--", ref.canonical_url],
            workdir,
        )
        entries = [m for m in (self._media(e) for e in data.get("entries") or [] if isinstance(e, dict)) if m]
        return CollectionInfo(ref=ref, title=str(data.get("title") or ref.id)[:200], uploader=data.get("uploader"),
                              entries=entries)  # fmt: skip

    def _search_entries(self, source: str, limit: int, workdir: Path) -> list[MediaInfo]:
        try:
            data = self._run_json(
                ["--flat-playlist", "--dump-single-json", "--playlist-end", str(limit), "--", source], workdir
            )
        except AcquisitionError:
            return []
        found = (self._media(e) for e in data.get("entries") or [] if isinstance(e, dict))
        return [m for m in found if m is not None]

    def _describe_quietly(self, media: MediaInfo) -> MediaInfo | None:
        try:
            return self.describe(media.ref)
        except AcquisitionError:
            return None

    def search(self, query: str, *, limit: int) -> list[MediaInfo]:
        """Search YouTube Music songs (official "Artist - Topic" audio first) and regular YouTube.

        YouTube Music's results carry only a title: no artist, album or length, so they can't be compared with
        what was asked for. Each is completed from the regular results when the same video is there; otherwise
        the first ``LOOKUPS`` whose title is part of the query are looked up one by one, and the rest are left
        out. Regular YouTube results always follow (they name the channel and the length).

        The query is URL-encoded into a URL Sonara builds itself and passed after ``--``, so it can never be
        interpreted as an option.
        """
        text = " ".join(query.split())[:200]
        if not text:
            return []
        workdir = Path(os.environ.get("TMPDIR", "/tmp")) / "sonara-describe"  # noqa: S108 - scratch only
        sources = [
            f"https://music.youtube.com/search?q={quote_plus(text)}#songs",
            f"ytsearch{max(1, min(limit, 10))}:{text}",
        ]
        with ThreadPoolExecutor(max_workers=2) as pool:
            music, videos = pool.map(lambda source: self._search_entries(source, limit, workdir), sources)
            regular = {m.ref.id: m for m in videos}
            asked = _words(text)
            lookups = [
                m
                for m in music
                if not _complete(m)
                and m.ref.id not in regular
                and _words(m.title)
                and _words(m.title) <= asked
            ][: self.LOOKUPS]
            described = {
                m.ref.id: d for m, d in zip(lookups, pool.map(self._describe_quietly, lookups), strict=True)
            }
        results: list[MediaInfo] = []
        for media in music:
            full = media if _complete(media) else regular.get(media.ref.id) or described.get(media.ref.id)
            if full is not None and all(r.ref.id != full.ref.id for r in results):
                results.append(full)
        results += [m for m in videos if all(r.ref.id != m.ref.id for r in results)]
        return results[:limit]

    def acquire(self, ref: SourceRef, workdir: Path, progress: ProgressSink, *, max_bytes: int) -> Path:
        if ref.kind != "video":
            raise AcquisitionError("Only single items can be acquired.", "invalid")
        workdir.mkdir(parents=True, exist_ok=True)
        args = [
            *self._base_args(),
            "--no-playlist", "--no-mtime", "--restrict-filenames", "--no-part",
            "--match-filter", "!is_live & live_status!=is_upcoming",
            "--max-filesize", str(max_bytes), *self._rate_args(),
            "-f", "bestaudio/best",
            "--extract-audio", "--audio-format", "best",  # keep the original codec; never re-encode lossy→lossy
            "-o", "%(id)s.%(ext)s", "-P", str(workdir),
            "--newline",
            "--progress-template",
            f"download:{_PROGRESS_PREFIX}%(progress.downloaded_bytes)s %(progress.total_bytes)s "
            "%(progress.total_bytes_estimate)s %(progress.speed)s %(progress.eta)s",
            "--", ref.canonical_url,
        ]  # fmt: skip
        popen_kwargs: dict[str, Any] = {}
        if os.name == "posix":
            popen_kwargs.update(start_new_session=True, preexec_fn=_limits)
        proc = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
            args,
            cwd=workdir,
            env=_env(workdir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **popen_kwargs,
        )
        deadline = time.monotonic() + self.download_timeout_s
        stderr_tail: list[str] = []
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if time.monotonic() > deadline:
                    raise AcquisitionError("The download took too long.", "transient")
                if line.startswith(_PROGRESS_PREFIX) and not progress(_parse_progress(line)):
                    raise AcquisitionError("Cancelled.", "cancelled")
            proc.wait(timeout=max(1, deadline - time.monotonic()))
            if proc.stderr is not None:
                stderr_tail = proc.stderr.read().splitlines()[-40:]
        except (AcquisitionError, subprocess.TimeoutExpired) as exc:
            _kill(proc)
            if isinstance(exc, AcquisitionError):
                raise
            raise AcquisitionError("The download took too long.", "transient") from exc
        if proc.returncode != 0:
            raise self._classify("\n".join(stderr_tail))
        files = [p for p in workdir.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS]
        if not files:
            raise AcquisitionError("No audio file was produced (it may exceed the size limit).", "invalid")
        return max(files, key=lambda p: p.stat().st_size)

    def acquire_video(self, ref: SourceRef, workdir: Path, progress: ProgressSink, *, max_bytes: int) -> Path:
        """Download the video itself (MP4 when available, up to 1080p), for authorized sources only."""
        if ref.kind != "video":
            raise AcquisitionError("Only single videos can be acquired.", "invalid")
        workdir.mkdir(parents=True, exist_ok=True)
        args = [
            *self._base_args(),
            "--no-playlist", "--no-mtime", "--restrict-filenames", "--no-part",
            "--match-filter", "!is_live & live_status!=is_upcoming",
            "--max-filesize", str(max_bytes), *self._rate_args(),
            "-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/b[height<=1080][ext=mp4]/bv*[height<=1080]+ba/b",
            "--merge-output-format", "mp4",
            "-o", "%(id)s.%(ext)s", "-P", str(workdir),
            "--newline",
            "--progress-template",
            f"download:{_PROGRESS_PREFIX}%(progress.downloaded_bytes)s %(progress.total_bytes)s "
            "%(progress.total_bytes_estimate)s %(progress.speed)s %(progress.eta)s",
            "--", ref.canonical_url,
        ]  # fmt: skip
        popen_kwargs: dict[str, Any] = {}
        if os.name == "posix":
            popen_kwargs.update(start_new_session=True, preexec_fn=_limits)
        proc = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
            args, cwd=workdir, env=_env(workdir), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding="utf-8", errors="replace", **popen_kwargs,
        )  # fmt: skip
        deadline = time.monotonic() + self.download_timeout_s * 2
        stderr_tail: list[str] = []
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                if time.monotonic() > deadline:
                    raise AcquisitionError("The download took too long.", "transient")
                if line.startswith(_PROGRESS_PREFIX) and not progress(_parse_progress(line)):
                    raise AcquisitionError("Cancelled.", "cancelled")
            proc.wait(timeout=max(1, deadline - time.monotonic()))
            if proc.stderr is not None:
                stderr_tail = proc.stderr.read().splitlines()[-40:]
        except (AcquisitionError, subprocess.TimeoutExpired) as exc:
            _kill(proc)
            if isinstance(exc, AcquisitionError):
                raise
            raise AcquisitionError("The download took too long.", "transient") from exc
        if proc.returncode != 0:
            raise self._classify("\n".join(stderr_tail))
        files = [
            p for p in workdir.iterdir() if p.is_file() and p.suffix.lower() in {".mp4", ".webm", ".mkv"}
        ]
        if not files:
            raise AcquisitionError("No video file was produced (it may exceed the size limit).", "invalid")
        return max(files, key=lambda p: p.stat().st_size)

    def health(self) -> dict[str, object]:
        info: dict[str, object] = {"provider": self.id}
        try:
            import yt_dlp.version

            info["yt_dlp_version"] = yt_dlp.version.__version__
        except ImportError:
            info["yt_dlp_version"] = None
            info["status"] = "missing"
            return info
        deno = None
        with contextlib.suppress(ImportError):
            import deno as deno_pkg

            deno = getattr(deno_pkg, "__version__", "installed")
        info["js_runtime"] = deno
        info["status"] = "ok" if deno else "degraded"
        return info


def _parse_progress(line: str) -> Progress:
    def number(value: str) -> float | None:
        try:
            return float(value)
        except ValueError:
            return None

    parts = line[len(_PROGRESS_PREFIX) :].split()
    parts += ["NA"] * (5 - len(parts))
    downloaded, total, estimate, speed, eta = (number(p) for p in parts[:5])
    return Progress(
        downloaded_bytes=int(downloaded) if downloaded is not None else None,
        total_bytes=int(size) if (size := total or estimate) else None,
        speed_bps=speed,
        eta_s=int(eta) if eta is not None else None,
    )


def _kill(proc: subprocess.Popen[str]) -> None:
    with contextlib.suppress(ProcessLookupError, OSError):
        if sys.platform != "win32":
            os.killpg(proc.pid, signal.SIGKILL)  # whole group: yt-dlp and its ffmpeg children
        else:
            proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=10)
