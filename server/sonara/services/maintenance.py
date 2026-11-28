"""Maintenance mode, low-disk-space warnings and the optional update check."""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.timeutil import utcnow
from sonara.services.settings import MaintenanceSettings, get_group, put_group

logger = logging.getLogger(__name__)

RELEASES_URL = "https://api.github.com/repos/Open-Sonara/Sonara/releases/latest"
LOW_DISK_RATIO = 0.05  # warn below 5 % free
LOW_DISK_BYTES = 5 * 1024**3  # ... or below 5 GB free, whichever is larger
transport: httpx.BaseTransport | None = None  # tests

_cache_lock = threading.Lock()
_cache: tuple[float, MaintenanceSettings] | None = None
_TTL_S = 5.0


def settings(db: Session) -> MaintenanceSettings:
    """The maintenance group, cached for a few seconds per process (it's read on every request)."""
    global _cache
    now = time.monotonic()
    with _cache_lock:
        if _cache is not None and now - _cache[0] < _TTL_S:
            return _cache[1]
    value = get_group(db, "maintenance", MaintenanceSettings)
    with _cache_lock:
        _cache = (now, value)
    return value


def invalidate() -> None:
    global _cache
    with _cache_lock:
        _cache = None


# --- disk space ------------------------------------------------------------------------------------------------


def check_disk(db: Session) -> list[str]:
    """Warn people with ``system.view`` about storage locations running out of space."""
    from sonara.services import notifications
    from sonara.services.health import storage_usage

    low = []
    for usage in storage_usage():
        if usage.total_bytes is None or usage.free_bytes is None or usage.total_bytes <= 0:
            continue
        threshold = max(usage.total_bytes * LOW_DISK_RATIO, min(LOW_DISK_BYTES, usage.total_bytes * 0.2))
        if usage.free_bytes < threshold:
            low.append(usage.label)
            free = usage.free_bytes / 1024**3
            notifications.notify_permission(
                db, "system.view", "system", f"Low disk space: {usage.label}",
                f"{free:.1f} GB free of {usage.total_bytes / 1024**3:.0f} GB. Downloads pause when space runs out.",
                data={"location": usage.label}, group_key=f"low-disk:{usage.label}",
            )  # fmt: skip
    return low


# --- update check --------------------------------------------------------------------------------------------


def parse_version(value: str) -> tuple[tuple[int, ...], bool]:
    """``"v1.2.3-rc.1"`` → ((1, 2, 3), True): the numbers and whether it's a pre-release."""
    value = value.strip().lstrip("vV")
    core, _, pre = value.partition("-")
    numbers = tuple(int(n) for n in re.findall(r"\d+", core)[:3])
    return numbers + (0,) * (3 - len(numbers)), bool(pre)


def newer(candidate: str, current: str) -> bool:
    a, a_pre = parse_version(candidate)
    b, b_pre = parse_version(current)
    return a > b or (a == b and b_pre and not a_pre)


@dataclass(frozen=True, slots=True)
class UpdateStatus:
    current: str
    latest: str | None
    url: str | None
    available: bool
    checked_at: str | None
    error: str | None


def update_status(db: Session) -> UpdateStatus:
    from sonara.services.settings import UpdateState

    state = get_group(db, "update_state", UpdateState)
    available = bool(state.latest) and newer(str(state.latest), __version__)
    return UpdateStatus(__version__, state.latest, state.url, available, state.checked_at, state.error)


def check_updates(db: Session) -> UpdateStatus:
    """Ask GitHub for the latest release (only when ``check_for_updates`` is on). Sends no data about this server
    beyond the request itself."""
    from sonara.services import notifications
    from sonara.services.settings import UpdateState

    if not get_group(db, "maintenance", MaintenanceSettings).check_for_updates:
        return update_status(db)
    state: dict[str, Any] = {"checked_at": utcnow().isoformat()}
    try:
        with httpx.Client(timeout=10.0, transport=transport, follow_redirects=False,
                          headers={"Accept": "application/vnd.github+json", "User-Agent": f"Sonara/{__version__}"}) as http:  # fmt: skip
            response = http.get(RELEASES_URL)
        if response.status_code == 404:
            state.update(latest=None, url=None, error=None)  # no releases published yet
        elif response.status_code != 200:
            state.update(error=f"GitHub answered HTTP {response.status_code}")
        else:
            data = response.json()
            tag = str(data.get("tag_name") or "")[:40]
            url = str(data.get("html_url") or "")[:300]
            state.update(
                latest=tag or None, url=url if url.startswith("https://github.com/") else None, error=None
            )
    except (httpx.HTTPError, ValueError) as exc:
        state.update(error=f"{type(exc).__name__}")
    previous = get_group(db, "update_state", UpdateState)
    put_group(db, "update_state", {**previous.model_dump(), **state}, actor=None)
    status = update_status(db)
    if status.available and status.latest and status.latest != previous.latest:
        notifications.notify_permission(db, "system.manage", "system", f"Sonara {status.latest} is available",
                                        f"You're running {__version__}. See the release notes before updating.",
                                        data={"version": status.latest, "url": status.url},
                                        group_key=f"update:{status.latest}")  # fmt: skip
    return status
