"""People and library scans for Subsonic apps (Phase 39, B1): ``getUser``, ``getUsers``, ``getScanStatus``,
``startScan``.

Subsonic "roles" are read from Sonara's permissions (nothing here changes them: accounts are managed on Sonara's
website). Scans are Sonara's own (``scanner.request_scan``), audited like the website's scan button.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select

from sonara.models import LibraryRoot, LibraryScan, Track, User
from sonara.services import audit, demo, restrictions
from sonara.services.library import scanner
from sonara.services.subsonic.context import Ctx

Payload = dict[str, Any]
ADMIN_PERMISSIONS = ("users.manage", "system.manage")


def find_person(ctx: Ctx, username: str) -> User | None:
    """A person by username (any case); None for unknown names, modules and demo guests."""
    return ctx.db.scalar(
        select(User).where(func.lower(User.username) == username.strip().lower(), User.kind == "person")
    )


def people(ctx: Ctx) -> list[User]:
    """Every person (not modules or demo guests), by username."""
    return list(ctx.db.scalars(select(User).where(User.kind == "person").order_by(func.lower(User.username),
                                                                                  User.id)))  # fmt: skip


def user_payloads(ctx: Ctx, users: Sequence[User]) -> list[Payload]:
    """Subsonic ``user`` objects. Roles Sonara has no feature for (comments, podcasts, jukebox, shares, video
    conversion) are false; ``maxBitRate`` 0 (no limit set here); ``folder`` lists the music folders each may see."""
    from sonara.services.settings import AudioSettings, get_group

    offline = get_group(ctx.db, "audio", AudioSettings).offline_downloads
    roots = list(ctx.db.scalars(
        select(LibraryRoot).where(LibraryRoot.enabled.is_(True)).order_by(LibraryRoot.folder_number)
    ))  # fmt: skip
    out = []
    for user in users:
        granted = user.permission_codes
        allowed = set(restrictions.of(user).library_root_ids)
        stream = "library.stream" in granted
        out.append({
            "username": user.username,
            "email": user.email,
            "scrobblingEnabled": bool(user.history_enabled),
            "maxBitRate": 0,
            "adminRole": any(p in granted for p in ADMIN_PERMISSIONS),
            "settingsRole": True,
            "downloadRole": stream and offline and not demo.is_guest(user),
            "uploadRole": "inbox.upload" in granted,
            "playlistRole": "playlists.create" in granted,
            "coverArtRole": "metadata.edit" in granted,
            "commentRole": False,
            "podcastRole": False,
            "streamRole": stream,
            "jukeboxRole": False,
            "shareRole": False,
            "videoConversionRole": False,
            "folder": [r.folder_number for r in roots if not allowed or r.id in allowed],
        })  # fmt: skip
    return out


# --- scans --------------------------------------------------------------------------------------------------------


def scan_status(ctx: Ctx) -> Payload:
    """``scanning``: a scan is queued or running. ``count``: the files the running scans have looked at so far (only
    scans of folders the person may see count), else the number of songs the person can see."""
    active = list(ctx.db.scalars(select(LibraryScan).where(LibraryScan.state.in_(scanner.ACTIVE_STATES))))
    if active:
        allowed = set(restrictions.of(ctx.user).library_root_ids)
        seen = sum(s.files_seen for s in active if not allowed or s.library_root_id in allowed)
        return {"scanning": True, "count": int(seen)}
    count = ctx.db.scalar(select(func.count(Track.id)).where(Track.available.is_(True)))
    return {"scanning": False, "count": int(count or 0)}


def start_scan(ctx: Ctx) -> Payload:
    """An incremental scan of every enabled library folder (a scan already queued or running is reused; while a scan
    of every folder is active, nothing new starts). Audited as ``library.scan`` with ``via: subsonic``."""
    db = ctx.db
    if scanner.active_scan(db, None) is None:
        roots = db.scalars(
            select(LibraryRoot).where(LibraryRoot.enabled.is_(True)).order_by(LibraryRoot.folder_number)
        )
        for root in list(roots):
            scan, created = scanner.request_scan(db, root_id=root.id, kind="incremental", trigger="manual",
                                                 requested_by=ctx.user)  # fmt: skip
            if created:
                audit.record(db, "library.scan", actor=ctx.user, target_type="library_scan", target_id=scan.id,
                             ip_address=ctx.ip, details={"kind": "incremental", "root_id": str(root.id),
                                                         "via": "subsonic"})  # fmt: skip
        db.flush()
    return scan_status(ctx)
