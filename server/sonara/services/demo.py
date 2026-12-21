"""Demo mode (``SONARA_DEMO_MODE``): a public demo server visitors can try without an account.

Visitors press "Try the demo" and get a temporary guest account (``users.kind = 'demo'``) with its own session.
Guests can browse and play the whole library and use everything that belongs to them: playlists, smart
playlists, favorites, ratings, history, statistics, layouts, themes, queues, devices and imports. After
``SONARA_DEMO_GUEST_HOURS`` the guest and everything it created are deleted (the scheduler checks every ten
minutes); a burst of visitors is bounded by ``SONARA_DEMO_MAX_GUESTS`` and a per-address limit.

Guests can't change what other people see, bring content in, take audio files out, make the server contact
addresses they type, make anything public, or spend the operator's paid services. Each refusal is one of the
``RESTRICTED`` features (error code ``demo_restricted``), so the web app can label the controls instead of
hiding them. Guests are never listed to other people, and other people are never listed to guests.

The operator's own accounts (the first administrator and anyone invited) are ordinary accounts and are not
restricted. Public registration is closed while demo mode is on; invitations still work.
"""

from __future__ import annotations

import contextlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, exists, func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import NotFound, ServiceUnavailable, SonaraError
from sonara.core.security import hash_password, new_token
from sonara.core.timeutil import utcnow
from sonara.models import Permission, Role, User, UserPreferences
from sonara.models.accounts import UserRole

GUEST_KIND = "demo"
ROLE_CODE = "demo"
# What a guest may do through permissions. Everything else that needs no permission but would let a visitor
# affect other people or the operator is refused per feature (RESTRICTED) for guests.
GUEST_PERMISSIONS = ("library.view", "library.stream", "playlists.create", "imports.create", "visualizer.use")
RESTRICTED: dict[str, str] = {
    "uploads": "Uploading files (playlist covers, visualizer presets and their pictures)",
    "file_downloads": "Offline downloads (streaming works) and file locations in playlist exports",
    "acquisition": "Finding and requesting music from download sources",
    "outbound": "Subscriptions, feeds, YouTube imports and webhooks (addresses Sonara would contact for you)",
    "public_sharing": "Sharing playlists and visualizer presets with other people, public profiles, widgets and overlays",
    "account": "Passwords, email, two-step sign-in, linked accounts (Spotify, TIDAL, ListenBrainz, Last.fm, "
    "single sign-on) and API keys",
    "paid_services": "Paid recognition services (recognition modules still work)",
    "shared_changes": "Changes other people would see (fetching lyrics, original recordings, compilation tracks)",
    "automations": "Automations (Sonara Flow): creating, changing and running workflows",
    "migration": "Migrations from other music apps (Sonara Migration): connecting sources, uploading exports and "
    "importing or exporting data",
    "vault": "Sonara Vault: backups, recovery points, the recycle bin, revision history and restores",
    "insights": "Sonara Insights: saving filters, dashboards and reports, exporting, sharing and connecting scrobbling",
    "lights": "Lights that follow the visualizer",
}


class DemoRestricted(SonaraError):
    status_code = 403
    code = "demo_restricted"


@dataclass(frozen=True, slots=True)
class Guest:
    user: User
    expires_at: datetime


def enabled() -> bool:
    return get_settings().demo_mode


def is_guest(user: User | None) -> bool:
    return user is not None and user.kind == GUEST_KIND


def refuse(user: User | None, feature: str) -> None:
    """Raise ``demo_restricted`` when a guest tries a restricted feature (no-op for everyone else)."""
    if is_guest(user):
        raise DemoRestricted(
            f"Not available in the demo: {RESTRICTED[feature]}.", details={"feature": feature}
        )


def guest_hours() -> int:
    return get_settings().demo_guest_hours


def expires_at(user: User) -> datetime:
    return user.created_at + timedelta(hours=guest_hours())


def public_info() -> dict[str, Any]:
    """What the sign-in page needs (``GET /auth/demo``)."""
    settings = get_settings()
    return {"enabled": settings.demo_mode, "guest_hours": settings.demo_guest_hours if settings.demo_mode else None,
            "restricted": RESTRICTED if settings.demo_mode else {}}  # fmt: skip


def info_for(user: User) -> dict[str, Any] | None:
    """Demo details for ``GET /auth/me`` (None when demo mode is off)."""
    if not enabled():
        return None
    guest = is_guest(user)
    state = playlist_state()
    playlist = ({"id": state["playlist_id"], "name": state.get("name")}
                if state.get("state") == "ready" and state.get("playlist_id") else None)  # fmt: skip
    out = {"guest": guest, "expires_at": expires_at(user) if guest else None, "guest_hours": guest_hours(),
           "restricted": RESTRICTED if guest else {}, "playlist": playlist}  # fmt: skip
    if not guest and user.has_permission("system.manage"):
        out["playlist_status"] = state  # the operator sees why the demo playlist isn't ready
    return out


# --- the demo playlist (SONARA_DEMO_PLAYLIST) ---------------------------------------------------------------------

_PLAYLIST_KEY = "demo:playlist"
DEMO_NAME = "Demo playlist"


def playlist_state() -> dict[str, Any]:
    import json

    from sonara.core.redis import get_redis

    try:
        raw = get_redis().get(_PLAYLIST_KEY)
    except Exception:  # the cache is only a convenience
        return {"state": "unknown"}
    return dict(json.loads(raw)) if raw else {"state": "unknown"}


def _remember(state: dict[str, Any]) -> dict[str, Any]:
    import json

    from sonara.core.redis import get_redis

    with contextlib.suppress(Exception):  # the cache is only a convenience
        get_redis().set(_PLAYLIST_KEY, json.dumps(state), ex=24 * 3600)
    return state


def _operator(db: Session) -> User | None:
    """The first active administrator: the person who set the demo up."""
    return db.scalar(select(User).join(UserRole, UserRole.user_id == User.id).join(Role, Role.id == UserRole.role_id)
                     .where(Role.code == "admin", User.kind == "person", User.is_active.is_(True))
                     .order_by(User.created_at).limit(1))  # fmt: skip


def ensure_playlist(db: Session) -> dict[str, Any]:
    """Subscribe the operator to ``SONARA_DEMO_PLAYLIST`` once, with downloads allowed from that playlist, and keep the
    playlist visible to every guest. Runs with the guest cleanup (every ten minutes); does nothing once it's set up
    except naming the playlist after its source and keeping it visible."""
    from sonara.core.errors import SonaraError
    from sonara.models import Playlist, SourceSubscription, SourceSyncRun
    from sonara.services import subscriptions

    settings = get_settings()
    url = (settings.demo_playlist or "").strip()
    if not settings.demo_mode or not url:
        return _remember({"state": "off"})
    operator = _operator(db)
    if operator is None:
        return _remember(
            {"state": "waiting", "message": "Create the first administrator in the setup wizard."}
        )
    try:
        ref = subscriptions.parse_link(db, operator, url)
    except SonaraError as exc:
        return _remember({"state": "error", "message": f"SONARA_DEMO_PLAYLIST: {exc.message}"})
    if ref.provider == "spotify":
        return _remember({"state": "error", "message": "SONARA_DEMO_PLAYLIST: use a playlist Sonara can download "
                          "from (YouTube, Jamendo, the Internet Archive, SoundCloud or a feed), not Spotify."})  # fmt: skip
    from sonara.services import acquisition

    cfg = acquisition.settings(db)
    if not cfg.enabled:
        return _remember({"state": "error", "message": "Acquisition is turned off (Settings → Acquisition)."})
    try:
        acquisition.destination_root(db, cfg)
    except SonaraError:
        return _remember({"state": "error", "message": "Downloads need a writable, managed library folder "
                          "(Administration → Library folders)."})  # fmt: skip
    sub = db.scalar(select(SourceSubscription).where(
        SourceSubscription.owner_id == operator.id, SourceSubscription.provider == ref.provider,
        SourceSubscription.source_kind == ref.kind, SourceSubscription.source_id == ref.id))  # fmt: skip
    if sub is None:
        try:
            with db.begin_nested():
                sub = subscriptions.create(
                    db, operator, url=url, name=DEMO_NAME, mode="sync", acquisition_mode="automatic",
                    schedule="daily", cron=None, removal_policy="keep", min_duration_s=None, max_duration_s=None,
                    max_entries=settings.demo_playlist_max_tracks, authorize_source=True,
                )  # fmt: skip
        except SonaraError as exc:
            return _remember(
                {"state": "error", "message": f"The demo playlist couldn't be set up: {exc.message}"}
            )
    playlist = db.get(Playlist, sub.playlist_id) if sub.playlist_id else None
    if playlist is None:
        return _remember({"state": "error", "message": "The demo playlist's subscription has no playlist."})
    if playlist.visibility != "authenticated":
        playlist.visibility = "authenticated"  # every guest sees it
    if playlist.name == DEMO_NAME:  # name it after its source once the first sync knows the title
        title = next((str((r.report or {}).get("source_title") or "") for r in db.scalars(
            select(SourceSyncRun).where(SourceSyncRun.subscription_id == sub.id).order_by(SourceSyncRun.started_at.desc())
            .limit(5)) if (r.report or {}).get("source_title")), "")  # fmt: skip
        if title:
            playlist.name = sub.name = title[:200]
    db.flush()
    return _remember({"state": "ready", "playlist_id": str(playlist.id), "name": playlist.name,
                      "subscription_id": str(sub.id), "counts": subscriptions.status_counts(db, sub)})  # fmt: skip


def _role(db: Session) -> Role:
    role = db.scalar(select(Role).where(Role.code == ROLE_CODE))
    if role is None:
        role = Role(code=ROLE_CODE, name="Demo visitor", is_system=True,
                    description="Temporary guests of the demo (SONARA_DEMO_MODE); removed after a few hours")  # fmt: skip
        db.add(role)
        db.flush()
    wanted = set(GUEST_PERMISSIONS)
    if {p.code for p in role.permissions} != wanted:
        role.permissions = list(db.scalars(select(Permission).where(Permission.code.in_(wanted))))
        db.flush()
    return role


def guest_count(db: Session) -> int:
    return int(db.scalar(select(func.count()).select_from(User).where(User.kind == GUEST_KIND)) or 0)


def create_guest(db: Session) -> Guest:
    """A new guest account (the caller signs it in). Expired guests are removed first."""
    settings = get_settings()
    if not settings.demo_mode:
        raise NotFound("This server isn't a demo.")
    purge(db)
    if guest_count(db) >= settings.demo_max_guests:
        raise ServiceUnavailable("The demo is full right now. Try again in a few minutes.")
    for _ in range(5):
        username = f"guest-{secrets.token_hex(4)}"
        if db.scalar(select(User.id).where(func.lower(User.username) == username)) is None:
            break
    user = User(username=username, display_name="Demo guest", password_hash=hash_password(new_token()),
                password_set=False, kind=GUEST_KIND, roles=[_role(db)],
                preferences=UserPreferences())  # fmt: skip
    db.add(user)
    db.flush()
    db.refresh(user)  # created_at from the database
    return Guest(user, expires_at(user))


def remove(db: Session, user: User) -> None:
    """Delete one guest now (it signed out) and what it made."""
    from sonara.models import RewindChallenge

    if not is_guest(user):
        return
    db.execute(delete(RewindChallenge).where(RewindChallenge.created_by_id == user.id))
    _leave_blends(db, [user])
    _forget_traffic(db, [user])
    db.delete(user)
    db.flush()


def _forget_traffic(db: Session, guests: list[User]) -> None:
    """The server's traffic totals stay, without the person; their files from Insights go (Phase 43)."""
    from sonara.services.insights import privacy as insights_privacy
    from sonara.services.storage import metering

    if guests:
        metering.forget(db, [g.id for g in guests])
    for guest in guests:
        insights_privacy.account_deleted(db, guest.id, plays=False)


def _leave_blends(db: Session, guests: list[User]) -> None:
    """Demo guests can't join a Blend (``blend_common.refuse_demo``). Should one be in a Blend all the same, it leaves
    properly: a Blend never loses its owner or keeps someone's votes because an account was purged (Phase 42)."""
    from sonara.models import BlendMember
    from sonara.services.blend import members

    inside = set(
        db.scalars(
            select(BlendMember.user_id).where(
                BlendMember.user_id.in_([g.id for g in guests]), BlendMember.status == "active"
            )
        )
    )
    for guest in guests:
        if guest.id in inside:
            members.on_user_deleted(db, guest)


def purge(db: Session, *, everyone: bool = False) -> int:
    """Delete expired guests and everything they created; every guest when demo mode is off."""
    query = select(User).where(User.kind == GUEST_KIND)
    if enabled() and not everyone:
        query = query.where(User.created_at < utcnow() - timedelta(hours=guest_hours()))
    from sonara.models import RewindChallenge

    guests = list(db.scalars(query.limit(500)).all())
    if guests:
        # what a guest made that would otherwise outlive it (created_by is set to null on delete)
        db.execute(delete(RewindChallenge).where(RewindChallenge.created_by_id.in_([g.id for g in guests])))
        _leave_blends(db, guests)
        _forget_traffic(db, guests)
    removed = 0
    for user in guests:
        db.delete(user)
        removed += 1
    db.flush()
    if not enabled() or everyone:
        db.execute(delete(Role).where(Role.code == ROLE_CODE, ~exists().where(UserRole.role_id == Role.id)))
    return removed
