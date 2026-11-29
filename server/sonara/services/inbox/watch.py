"""Continuous watching: inbox folders in the ``continuous`` mode react to filesystem events.

The watcher runs as a thread of the scheduler process (``sonara scheduler``), next to the durable schedules, so no
extra container is needed. It uses watchfiles (inotify on Linux, FSEvents on macOS, ReadDirectoryChangesW on
Windows). When files change in a watched folder it waits until they have been quiet for a few seconds and queues a
pass over that folder (``inbox.run``), then a second one ``stable_seconds`` later, when the files can pass the
completeness check (two observations with the same size and modification time).

Events don't reach Sonara on network filesystems (NFS, SMB/CIFS, sshfs, 9p…) or when the inbox settings choose
polling; those folders are only checked every minute by their schedule, and the inbox page says so. The minute
check also runs for watched folders, as a safety net. What the watcher does for each folder is published in Redis
(``inbox:watch``) for the status endpoint.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sonara.core.redis import get_redis

if TYPE_CHECKING:
    from sonara.services.inbox.service import Folder
    from sonara.services.settings import InboxSettings

logger = logging.getLogger("sonara.inbox.watch")

STATE_KEY = "inbox:watch"
STALE_S = 90  # a state older than this means the watcher isn't running
QUIET_S = 5.0  # wait this long after the last event before looking
REFRESH_S = 15.0  # how often the folder list is read again (and the state published)
RETRY_S = 300.0  # after watching failed, poll for this long before trying events again
NETWORK_FILESYSTEMS = frozenset({
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "ncpfs", "afs", "9p", "virtiofs", "fuse.sshfs", "fuse.rclone",
    "fuse.s3fs", "fuse.gcsfuse", "fuse.grpcfuse", "fakeowner", "davfs", "fuse.davfs2", "ceph", "glusterfs",
    "fuse.glusterfs", "lustre", "gpfs", "beegfs", "fuse.juicefs",
})  # fmt: skip

Sender = Callable[[str], None]
Watcher = Callable[..., Iterator[set[tuple[Any, str]]]]


def _unescape(value: str) -> str:
    return value.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")


def filesystem_type(path: Path, mounts: str | None = None) -> str | None:
    """The filesystem type of the mount that holds ``path`` (Linux; None elsewhere or when unknown)."""
    if mounts is None:
        if not sys.platform.startswith("linux"):
            return None
        try:
            mounts = Path("/proc/self/mounts").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    target = (os.path.realpath(path) if sys.platform.startswith("linux") else str(path)).replace("\\", "/")
    best, kind = "", None
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        point = _unescape(parts[1]).rstrip("/") or "/"
        inside = target == point or target.startswith(point + "/") or point == "/"
        if inside and len(point) >= len(best):
            best, kind = point, parts[2]
    return kind


def events_problem(cfg: InboxSettings, path: Path, mounts: str | None = None) -> str | None:
    """Why filesystem events can't be used for a folder (then it is checked every minute), or None."""
    if cfg.watch_method == "polling":
        return "The inbox settings choose checking every minute instead of filesystem events."
    if not path.is_dir():
        return "The folder doesn't exist yet."
    kind = filesystem_type(path, mounts)
    if kind is not None and kind in NETWORK_FILESYSTEMS:
        return f"Filesystem events don't reach Sonara on network filesystems (this folder is on {kind})."
    return None


def _publish(states: dict[str, dict[str, Any]]) -> None:
    if not states:
        return
    try:
        redis = get_redis()
        now = time.time()
        redis.hset(STATE_KEY, mapping={k: json.dumps({**v, "at": now}) for k, v in states.items()})
        redis.expire(STATE_KEY, STALE_S * 4)
    except Exception:
        logger.debug("could not publish the inbox watch state", exc_info=True)


def state_for(cfg: InboxSettings, folder: Folder) -> dict[str, Any]:
    """How a folder is watched, for the status page: off | events | polling | inactive, with an explanation."""
    if folder.mode != "continuous":
        return {"state": "off", "detail": None}
    if not folder.enabled:
        return {"state": "off", "detail": "Automatic processing is off for this folder."}
    try:
        raw = get_redis().hget(STATE_KEY, folder.key)
        state = json.loads(raw) if raw else None
    except Exception:
        state = None
    if not state or time.time() - float(state.get("at") or 0) > STALE_S:
        return {"state": "inactive", "detail": "Nothing is watching this folder: the scheduler process isn't "
                                               "running (it also runs every scheduled check)."}  # fmt: skip
    if state.get("method") == "events":
        return {"state": "events", "detail": "Sonara reacts to changes as they happen, and checks every minute "
                                             "as a safety net."}  # fmt: skip
    reason = state.get("reason") or "Filesystem events aren't available here."
    return {"state": "polling", "detail": f"{reason} The folder is checked every minute instead."}


class InboxWatcher:
    """Watches the ``continuous`` folders and queues passes over them when they change."""

    def __init__(self, stop: threading.Event, *, send: Sender | None = None, watch: Watcher | None = None,
                 clock: Callable[[], float] = time.monotonic, mounts: str | None = None) -> None:  # fmt: skip
        self.stop = stop
        self._send = send or _send_task
        self._watch = watch
        self._clock = clock
        self._mounts = mounts
        self._due: dict[str, float] = {}  # folder key -> when to queue a pass
        self._followup: dict[str, float] = {}  # folder key -> when to queue the confirming pass
        self._stable = 120.0
        self._failed_until = 0.0
        self._failed_reason: str | None = None

    # --- configuration ---------------------------------------------------------------------------------------

    def targets(self) -> dict[str, tuple[Path, str | None]]:
        """{folder key: (path, why events can't be used or None)} for every enabled ``continuous`` folder."""
        from sonara.db.session import session_scope
        from sonara.services.inbox import service

        with session_scope() as db:
            cfg = service.settings(db)
            every = service.folders(db, cfg)
        self._stable = float(cfg.stable_seconds)
        out: dict[str, tuple[Path, str | None]] = {}
        for folder in every:
            if folder.enabled and folder.mode == "continuous":
                problem = events_problem(cfg, folder.path, self._mounts)
                if problem is None and self._clock() < self._failed_until:
                    problem = self._failed_reason
                out[folder.key] = (folder.path, problem)
        return out

    @staticmethod
    def states(targets: dict[str, tuple[Path, str | None]]) -> dict[str, dict[str, Any]]:
        return {key: {"method": "polling" if problem else "events", "reason": problem}
                for key, (_path, problem) in targets.items()}  # fmt: skip

    # --- events ----------------------------------------------------------------------------------------------

    def note(self, changes: Iterable[tuple[Any, str]], watched: dict[str, Path]) -> None:
        """Remember which folders changed (hidden files, like Sonara's own temporary files, don't count)."""
        now = self._clock()
        roots = {key: os.path.realpath(path) for key, path in watched.items()}
        for _change, raw in changes:
            if Path(raw).name.startswith("."):
                continue
            real = os.path.realpath(raw)
            for key, root in roots.items():
                if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
                    self._due[key] = now + QUIET_S
                    self._followup.pop(key, None)

    def fire(self) -> list[str]:
        """Queue the passes that are due; returns the folder keys queued."""
        now = self._clock()
        sent: list[str] = []
        for key, at in list(self._due.items()):
            if now >= at:
                del self._due[key]
                self._followup[key] = now + self._stable + 2
                sent.append(key)
        for key, at in list(self._followup.items()):
            if now >= at and key not in self._due:
                del self._followup[key]
                if key not in sent:
                    sent.append(key)
        for key in sent:
            try:
                self._send(key)
            except Exception:
                logger.warning("could not queue an inbox pass", extra={"folder": key}, exc_info=True)
        return sent

    # --- the loop --------------------------------------------------------------------------------------------

    def run(self) -> None:
        logger.info("inbox watcher started")
        while not self.stop.is_set():
            try:
                targets = self.targets()
            except Exception:
                logger.exception("inbox watcher could not read the folders; will retry")
                self.stop.wait(REFRESH_S)
                continue
            _publish(self.states(targets))
            watched = {key: path for key, (path, problem) in targets.items() if problem is None}
            if not watched:
                self.fire()
                self.stop.wait(REFRESH_S)
                continue
            self._watch_until_changed(watched, targets)
        logger.info("inbox watcher stopped")

    def _watch_until_changed(
        self, watched: dict[str, Path], targets: dict[str, tuple[Path, str | None]]
    ) -> None:
        checked = self._clock()
        try:
            watch = self._watch
            if watch is None:
                from watchfiles import watch as watchfiles_watch

                watch = watchfiles_watch
            for changes in watch(*watched.values(), stop_event=self.stop, rust_timeout=int(QUIET_S * 1000),
                                 yield_on_timeout=True, raise_interrupt=False, force_polling=False):  # fmt: skip
                if changes:
                    self.note(changes, watched)
                self.fire()
                if self.stop.is_set():
                    return
                if self._clock() - checked >= REFRESH_S:
                    checked = self._clock()
                    try:
                        latest = self.targets()
                    except Exception:  # the database is briefly unreachable: keep watching what we have
                        logger.warning("inbox watcher could not read the folders", exc_info=True)
                        continue
                    _publish(self.states(latest))
                    if latest != targets:
                        return  # folders or settings changed: watch the new set
        except Exception as exc:  # e.g. the inotify watch limit; fall back to the minute check for a while
            logger.warning("inbox watching failed; checking every minute instead", exc_info=True)
            self._failed_until = self._clock() + RETRY_S
            self._failed_reason = f"Watching for changes failed ({str(exc)[:200] or type(exc).__name__})."
            self.stop.wait(1.0)


def _send_task(key: str) -> None:
    from sonara.worker.app import celery_app

    celery_app.send_task("inbox.run", kwargs={"entity_id": None if key == "main" else key})
