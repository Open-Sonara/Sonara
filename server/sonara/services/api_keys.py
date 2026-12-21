"""Personal API keys: scoped bearer tokens for scripts, bots and integrations.

Keys look like ``snr_<random>``; only their SHA-256 is stored, so a key is shown once. A request made with a key
acts as its owner but only within the key's scopes, matched against the request's method and path (see
``SCOPE_RULES``). Anything not covered by a scope — account, security, administration, other keys — is refused.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import ApiKey, User
from sonara.models.developer import API_SCOPES
from sonara.services import connections

PREFIX = "snr_"
MAX_KEYS = 25
_SAFE = ("GET", "HEAD", "OPTIONS")
# The real-time event stream: any key with a channel's scope may open it; each channel then needs its own scope.
EVENT_STREAM = "events"
# Paths no API key ever reaches, whatever a later rule says (checked first). Phase 38: Sonara Migration handles
# credentials of other services, imports other people's data and approves destructive steps: signed-in sessions only
# (decisions MX11). The rules below don't cover /migration either; this keeps it so if one ever grows a prefix.
# Phase 39: Subsonic app passwords and keys are credentials too (signed-in sessions only).
# Phase 40: Sonara Vault (backups, recovery keys, restores, the recycle bin and revisions) answers signed-in sessions
# only: an API key never reaches it.
# Phase 41: Time Machine's personal images and in-instance shares are signed-in sessions only (the rest of
# /timemachine is read-only for keys with statistics:read, below).
DENIED: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (r"^/migration(/|$)", r"^/me/subsonic(/|$)", r"^/subsonic(/|$)", r"^/vault(/|$)",
                    # Phase 43: a person's accounts at ListenBrainz and Last.fm
                    r"^/scrobbling(/|$)",
                    r"^/timemachine/(images|shares|shared-with-me)(/|$)",
                    # Vault's playlist versions, recycle bin and recovery points (as /vault): signed-in sessions only
                    r"^/timemachine/(playlists|library/points)(/|$)",
                    # Phase 42: what a Blend knows about people, and who may do what in it. Keys read only what the rule
                    # below names, without anyone's name; this keeps the rest out of reach if that rule ever grows.
                    r"^/blends/(invitations|people|taste|preferences|extensions|administration)(/|$)",
                    # Phase 43: the server's numbers, and what leaves the server or is set up for people, are for
                    # signed-in sessions; keys read the person's own listening and ask questions about it.
                    r"^/insights/(storage|bandwidth|costs|acquisition|automation|server|exports|shares|"
                    r"shared-with-me|links|profile|embeds|preferences|extensions|jobs|recount|validation|retention|"
                    r"history/delete|data)(/|$)",
                    r"^/insights/reports/[^/]+/recipients(/|$)",
                    # Phase 44: of the Visualizer keys read what there is to draw (the rule below); settings, sessions,
                    # overlays, lights, pictures and what a person used are for signed-in sessions.
                    r"^/visualizer(/(?!(presets|collections|palette|analysis)(/|$))|$)",
                    r"^/blends/[^/]+/(members|invitations|guests|join|leave|consent|privacy|transfer|feedback|votes|"
                    r"suggestions|exclusions|compatibility|analysis|statistics|influence|history|recaps|discoveries|"
                    r"challenges|notifications|extensions|jobs)(/|$)")
)  # fmt: skip
# (path pattern, read scope, write scope); first match wins. Paths are under /api/v1.
SCOPE_RULES: tuple[tuple[re.Pattern[str], str, str | None], ...] = tuple(
    (re.compile(pattern), read, write)
    for pattern, read, write in (
        (r"^/flow/workflows/[^/]+/run$", "flow:run", "flow:run"),
        (r"^/modules/self/automation/events$", "automation:events", "automation:events"),  # modules' service keys
        (r"^/me/(now-playing|recently-played|playback)$", "playback:read", None),
        (r"^/(devices|playback)(/|$)", "playback:read", "playback:write"),
        (r"^/(ws|events)$", EVENT_STREAM, None),
        (r"^/library/scans?(/|$)", "library:scan", "library:scan"),
        (r"^/inbox/uploads$", "inbox:write", "inbox:write"),
        (r"^/tracks/[^/]+/analysis/modules?$", "library:read", "analysis:write"),
        (r"^/tracks/[^/]+/version-types/module$", "library:read", "versions:write"),  # modules' service keys
        (r"^/me/history$", "statistics:read", None),
        (r"^/(statistics|rewind)(/|$)", "statistics:read", None),
        # Phase 43: questions to Sonara Insights are POSTs that change nothing; everything else there is read-only for
        # keys. Administrative datasets are refused to keys by the query engine itself (query/context.py).
        (r"^/insights/(query|compare|items)$", "statistics:read", "statistics:read"),
        (r"^/insights(/|$)", "statistics:read", None),
        # Phase 44: Sonara Visualizer, read-only for keys: presets, collections, colors and stored analysis
        (r"^/visualizer/(presets|collections|palette|analysis)(/|$)", "visualizer:read", None),
        # Phase 41: Sonara Time Machine, read-only for keys (anything that changes it needs a signed-in session)
        (r"^/timemachine(/|$)", "statistics:read", None),
        (r"^/(playlists|playlist-folders|smart-playlists|people)(/|$)", "playlists:read", "playlists:write"),
        # Phase 42: Sonara Blend, read-only: the options, the list, one Blend, its playlist and its past playlists
        (r"^/blends(/options|/[0-9a-fA-F-]{36}(/tracks|/snapshots(/[0-9a-fA-F-]{36})?)?)?$", "playlists:read", None),
        (r"^/(acquisition|downloads)(/|$)", "downloads:read", "downloads:write"),
        # Phase 37: acquiring a wishlist item is a download request (before the wishlist's library rule)
        (r"^/me/wishlist/[^/]+/acquire$", "downloads:read", "downloads:write"),
        (r"^/(imports|subscriptions|integrations/resolve|integrations/import)(/|$)", "imports:write", "imports:write"),
        (r"^/(tracks|albums|artists|genres|moods|eras|languages|tags|search|artwork|library|lyrics|"
         r"recommendations|mixes|radio|metadata|recognition|me/favorites|me/ratings|version-types|versions|"
         r"compositions|relationships|collections|collection-profiles|collection-jobs|release-groups|"
         r"release-editions|recording-matches|releases/upcoming|me/monitored-artists|me/monitored-releases|"
         r"me/collection-preferences|quality|audio-files|"
         # Phase 37: Sonara Watch, and the personal discovery routes keys couldn't reach (WX15); the administrators'
         # acquisition rules (/discover/acquisition-rules) stay out of reach of keys
         r"watch|discover/external|me/wishlist|me/following|me/discovery-preferences)(/|$)",
         "library:read", "library:write"),
    )
)  # fmt: skip


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def is_key(token: str) -> bool:
    return token.startswith(PREFIX)


def create(
    db: Session,
    user: User,
    *,
    name: str,
    scopes: list[str],
    expires_in_days: int | None,
    allowed: tuple[str, ...] = API_SCOPES,
) -> tuple[ApiKey, str]:
    """A new key; ``allowed`` widens the scopes for modules' service keys (``MODULE_ONLY_SCOPES``)."""
    unknown = [s for s in scopes if s not in allowed]
    if unknown or not scopes:
        raise ValidationFailed({"scopes": [f"choose from {', '.join(API_SCOPES)}"]})
    active = db.scalars(select(ApiKey).where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))).all()
    if len(active) >= MAX_KEYS:
        raise ValidationFailed({"name": [f"you can have at most {MAX_KEYS} keys; revoke one first"]})
    token = PREFIX + secrets.token_urlsafe(32)
    key = ApiKey(user_id=user.id, name=name.strip()[:100] or "API key", prefix=token[:12], token_hash=_hash(token),
                 scopes=sorted(set(scopes)),
                 expires_at=utcnow() + timedelta(days=expires_in_days) if expires_in_days else None)  # fmt: skip
    db.add(key)
    db.flush()
    return key, token


def list_for(db: Session, user: User) -> list[ApiKey]:
    return list(
        db.scalars(select(ApiKey).where(ApiKey.user_id == user.id).order_by(ApiKey.created_at.desc()))
    )


def revoke(db: Session, user: User, key_id: uuid.UUID) -> ApiKey | None:
    """Revoke an active key; a key that is already revoked is deleted (returns None)."""
    key = db.get(ApiKey, key_id)
    if key is None or key.user_id != user.id:
        raise NotFound("API key not found.")
    if key.revoked_at is not None:
        db.delete(key)
        db.flush()
        return None
    key.revoked_at = utcnow()
    db.flush()
    connections.recheck(db, user.id)
    return key


def resolve(db: Session, token: str) -> ApiKey | None:
    key = db.scalar(select(ApiKey).where(ApiKey.token_hash == _hash(token)))
    now = utcnow()
    if key is None or key.revoked_at is not None or (key.expires_at is not None and key.expires_at <= now):
        return None
    user = db.get(User, key.user_id)
    if user is None or not user.is_active:
        return None
    if key.last_used_at is None or now - key.last_used_at > timedelta(minutes=5):
        db.execute(update(ApiKey).where(ApiKey.id == key.id).values(last_used_at=now))
    return key


def needed_scope(method: str, path: str) -> str | None:
    """The scope a request needs, or None when API keys can't make it at all."""
    relative = path.removeprefix("/api/v1")
    if any(pattern.search(relative) for pattern in DENIED):
        return None
    for pattern, read, write in SCOPE_RULES:
        if pattern.search(relative):
            return read if method.upper() in _SAFE else write
    return None


def _legacy(scope: str, method: str) -> set[str]:
    """Scopes that also reach endpoints that got their own scope later (keys made before keep working)."""
    if scope == "library:scan":  # library scans were under library:read / library:write before library:scan
        return {"library:read"} if method.upper() in _SAFE else {"library:write"}
    return set()


def check(key: ApiKey, method: str, path: str) -> None:
    scope = needed_scope(method, path)
    if scope is None:
        raise Forbidden("API keys can't be used for this. Sign in instead.", details={"api_key": True})
    if scope == EVENT_STREAM:
        from sonara.services.events import CHANNEL_SCOPES

        if not set(key.scopes) & set(CHANNEL_SCOPES.values()):
            raise Forbidden(
                "This API key can't read any event channel.", details={"missing_scope": "playback:read"}
            )
        return
    if scope not in key.scopes and not set(key.scopes) & _legacy(scope, method):
        raise Forbidden(f"This API key doesn't have the {scope} scope.", details={"missing_scope": scope})


def expired(key: ApiKey, now: datetime | None = None) -> bool:
    return key.expires_at is not None and key.expires_at <= (now or utcnow())
