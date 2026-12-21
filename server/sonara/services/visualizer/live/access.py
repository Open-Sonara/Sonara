"""Who may connect to ``/ws/visualizer``, and what they may hear of a track. Asked when a socket opens, when the track
changes, when something about its rights changes and once a minute (:func:`review`); never for a frame.

======== ============================================== ==================================================================
role     who                                            besides the Visualizer being on for the server and the person
======== ============================================== ==================================================================
source   signed in, a device of their own               ``library.stream``
display  signed in                                      ``visualizer.use``, ``displays`` (server), ``privacy.displays``
overlay  the token of an overlay                        ``overlays.why_off``
reader   an API key, or a module's key with a person    ``visualizer:read``, ``external_streams`` (server)
======== ============================================== ==================================================================

What somebody plays privately stays out of everything that isn't their own screen: overlays and programs get a state that says
nothing and no frames until the private session is over (:func:`look`). They stay connected, so a page in somebody's streaming
software comes back by itself.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import Album, ApiKey, Artist, Device, PublicProfile, Track, User
from sonara.services import (
    api_keys,
    auth,
    connect,
    demo,
    maintenance,
    now_playing,
    private_sessions,
    restrictions,
)
from sonara.services.library.catalog import role_ids
from sonara.services.visualizer import capabilities, config, overlays, preferences, registry
from sonara.services.visualizer.live import messages as m
from sonara.services.visualizer.live.hub import View

__all__ = [
    "Denied",
    "Identity",
    "Rights",
    "device_of",
    "identify",
    "is_private",
    "look",
    "review",
    "track_of",
]

UNSURE = timedelta(seconds=2)
TITLES = (
    "playback:read"  # a key needs it too for the title of what plays: ``visualizer:read`` is about the sound
)


@dataclass(frozen=True, slots=True)
class Denied:
    code: int
    reason: str


@dataclass(slots=True)
class Identity:
    """Who opened a socket: enough to ask again later whether they still may."""

    role: str
    user_id: uuid.UUID  # whose music
    token: str = field(repr=False)
    via_cookie: bool = False
    credential: str | None = None  # the id of a key or of an overlay
    account_id: uuid.UUID | None = None  # a module's own account
    device_id: uuid.UUID | None = None  # a player's
    name: str | None = None


@dataclass(slots=True)
class Rights:
    streams: frozenset[str] = frozenset()  # it may have
    max_hz: float = m.MAX_HZ
    view: View | None = None
    again: datetime | None = None  # when something ends by itself
    titles: bool = True
    overlay: overlays.Overlay | None = None


# --- who ------------------------------------------------------------------------------------------------------------------


def identify(hello: m.Hello, *, token: str | None, via_cookie: bool, ip: str | None) -> Identity | Denied:
    """``token``: from the ``Authorization`` header or the cookie (None when the page came from somewhere else)."""
    with get_sessionmaker()() as db:
        found = _identify(db, hello, token, via_cookie, ip)
        db.commit()  # when a key, a session or an overlay was used last
        return found


def _identify(
    db: Session, hello: m.Hello, token: str | None, via_cookie: bool, ip: str | None
) -> Identity | Denied:
    if hello.role == m.OVERLAY:
        overlay = overlays.find(db, hello.token)
        if overlay is None:
            return Denied(m.UNAUTHENTICATED, "unauthenticated")
        return Identity(m.OVERLAY, overlay.owner.id, hello.token or "", credential=str(overlay.row.id),
                        name=overlay.row.name)  # fmt: skip
    if hello.role == m.READER:
        given = hello.key or (token if token and not via_cookie else None)
        key = api_keys.resolve(db, given) if given and api_keys.is_key(given) else None
        if key is None or given is None:
            return Denied(m.UNAUTHENTICATED, "unauthenticated")
        return _reader(db, hello, key, given)
    session = auth.resolve_session(db, token, ip_address=ip) if token and not api_keys.is_key(token) else None
    if session is None or token is None:
        return Denied(m.UNAUTHENTICATED, "unauthenticated")
    found = Identity(hello.role, session.user_id, token, via_cookie=via_cookie, name=hello.name)
    if hello.role == m.SOURCE:
        assert hello.device_id is not None  # ``messages.hello`` asked for it
        device = db.get(Device, hello.device_id)
        if device is None or device.user_id != session.user_id:
            return Denied(m.UNKNOWN_DEVICE, "unknown_device")
        found.device_id = device.id
    return found


def _reader(db: Session, hello: m.Hello, key: ApiKey, token: str) -> Identity | Denied:
    if registry.SCOPE not in key.scopes:
        return Denied(m.FORBIDDEN, "scope")
    found = Identity(m.READER, key.user_id, token, credential=str(key.id), name=hello.name or key.name)
    if _module(db, key.user_id):  # it has no music of its own: it says whose
        if hello.user_id is None:
            return Denied(m.FORBIDDEN, "user_id")
        found.user_id, found.account_id = hello.user_id, key.user_id
    elif hello.user_id not in (None, key.user_id):
        return Denied(m.FORBIDDEN, "user_id")
    return found


def _module(db: Session, account_id: uuid.UUID) -> bool:
    from sonara.services.modules import service

    return service.module_for_service_user(db, account_id) is not None


# --- whether they still may -----------------------------------------------------------------------------------------------


def _credential(db: Session, who: Identity) -> Denied | ApiKey | overlays.Overlay | None:
    """The key or the overlay it came with, None for a session that still holds."""
    if who.role == m.OVERLAY:
        return overlays.find(db, who.token) or Denied(m.UNAUTHENTICATED, "revoked")
    if who.role == m.READER:
        return api_keys.resolve(db, who.token) or Denied(m.UNAUTHENTICATED, "revoked")
    session = auth.resolve_session(db, who.token)
    if session is None or session.user_id != who.user_id:
        return Denied(m.UNAUTHENTICATED, "signed_out")
    return None


def _module_may(db: Session, who: Identity) -> bool:
    from sonara.services import hooks
    from sonara.services.modules import service

    module = service.module_for_service_user(db, who.account_id) if who.account_id is not None else None
    return module is not None and module.status == "enabled" and hooks.shares_activity(db, who.user_id)


def review(who: Identity, track_id: uuid.UUID | None, *, looking: bool = True) -> Rights | Denied:
    """Whether this socket may stay, and what it may have of the track. ``looking`` False: a player's own page."""
    with get_sessionmaker()() as db:
        rights = _review(db, who, track_id, looking)
        db.commit()
        return rights


def _review(db: Session, who: Identity, track_id: uuid.UUID | None, looking: bool) -> Rights | Denied:
    credential = _credential(db, who)
    if isinstance(credential, Denied):
        return credential
    user = db.get(User, who.user_id)
    if user is None or not user.is_active:
        return Denied(m.UNAUTHENTICATED, "signed_out")
    server, own = config.settings(db), preferences.get(db, user)
    may = user.permission_codes
    if registry.READ not in may:
        return Denied(m.FORBIDDEN, "permission")
    if not (server.enabled and own.enabled):
        return Denied(m.OFF, "off")
    if maintenance.settings(db).maintenance_mode and registry.MANAGE not in may:
        return Denied(m.OFF, "maintenance")
    rights = Rights(max_hz=float(server.max_hz))
    if who.role == m.DISPLAY:
        if registry.USE not in may:
            return Denied(m.FORBIDDEN, "permission")
        if not (server.displays and own.privacy.displays):
            return Denied(m.OFF, "off")
        rights.streams = m.STREAMS
    elif isinstance(credential, overlays.Overlay):
        off = overlays.why_off(db, user)
        if off is not None:
            return Denied(
                m.FORBIDDEN if off == "permission" else m.OFF, off if off == "permission" else "off"
            )
        rights.overlay = credential
        rights.max_hz = min(rights.max_hz, float(credential.options.fps))
        follows = credential.options.preset is None
        rights.streams = m.OVERLAY_STREAMS | ({"preset"} if follows else set())
    elif isinstance(credential, ApiKey):
        if registry.SCOPE not in credential.scopes:
            return Denied(m.FORBIDDEN, "scope")
        if who.account_id is not None and not _module_may(db, who):
            return Denied(m.FORBIDDEN, "not_shared")
        if demo.is_guest(user):
            return Denied(m.FORBIDDEN, "demo")
        if not server.external_streams or _recovering(db):
            return Denied(m.OFF, "off")
        rights.titles = TITLES in credential.scopes
        rights.streams = m.STREAMS if own.privacy.waveform_to_apps else m.STREAMS - {"waveform"}
    if looking:
        rights.view = look(db, user, who.role, track_id, overlay=rights.overlay, titles=rights.titles)
        rights.again = _private_until(db, user.id)
        if rights.view.unsure:
            rights.again = utcnow() + UNSURE
    return rights


def _recovering(db: Session) -> bool:
    from sonara.services.vault import recovery_mode

    return recovery_mode.is_active(db)


# --- what may be shown ----------------------------------------------------------------------------------------------------


def _private_until(db: Session, user_id: uuid.UUID) -> datetime | None:
    until = db.scalar(select(PublicProfile.private_until).where(PublicProfile.user_id == user_id))
    return until if until is not None and until > utcnow() else None


def is_private(db: Session, user_id: uuid.UUID) -> bool:
    """Whether a private session of this person runs."""
    return _private_until(db, user_id) is not None or private_sessions.covers(db, user_id, utcnow())


def look(db: Session, user: User, role: str, track_id: uuid.UUID | None, *, overlay: overlays.Overlay | None = None,
         titles: bool = True) -> View:  # fmt: skip
    """What a screen, an overlay or a program may show of what this person plays now. Puts the person's restrictions on the
    session."""
    ident = str(track_id) if track_id is not None else None
    hidden = View(track_id=ident, allowed=False)
    if role != m.DISPLAY and is_private(db, user.id):
        return hidden
    restrictions.apply(db, user)
    track = track_of(db, track_id) if track_id is not None else None
    if overlay is None:
        if track is None and track_id is not None and role != m.DISPLAY:
            return hidden  # one this account may not see any more
        return View(track_id=ident, track=_facts(track, titles))
    if track_id is not None:
        secret = True if track is None else _hidden_from_overlays(db, user, track, overlay.options)
        if secret is not False:
            hidden.unsure = secret is None
            return hidden
    return View(track_id=ident, track=_ticked(track, overlay), fields=_fields_for(overlay))


def track_of(db: Session, track_id: uuid.UUID) -> Track | None:
    return db.scalar(select(Track).where(Track.id == track_id).options(selectinload(Track.artist_links)))


def _hidden_from_overlays(db: Session, user: User, track: Track, options: overlays.Options) -> bool | None:
    """None: their player hasn't said yet where the track comes from."""
    if options.hide_explicit and track.explicit:
        return True
    profile = db.get(PublicProfile, user.id)
    if profile is None:
        return False
    if now_playing.by_hidden_artist(db, track, profile):
        return True
    return now_playing.from_hidden_playlist(connect.get_state(user.id), track.id, profile)


def _names(db: Session, track: Track) -> tuple[list[str], Album | None]:
    ids = role_ids(track, "primary")
    names = (
        dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).tuples().all())
        if ids
        else {}
    )
    album = db.scalar(select(Album).where(Album.id == track.album_id)) if track.album_id else None
    return [names[i] for i in ids if i in names], album


def _facts(track: Track | None, titles: bool) -> dict[str, Any] | None:
    if track is None:
        return None
    if not titles:
        return {"id": str(track.id)}
    session = Session.object_session(track)
    assert session is not None
    artists, album = _names(session, track)
    return {"id": str(track.id), "title": track.title, "artists": artists, "album": album.title if album else None,
            "artwork_id": str(album.artwork_id) if album and album.artwork_id else None,
            "explicit": bool(track.explicit)}  # fmt: skip


def _ticked(track: Track | None, overlay: overlays.Overlay) -> dict[str, Any] | None:
    """Only what the owner ticked. ``key`` says that it's another track without saying which."""
    if track is None:
        return None
    session, show = Session.object_session(track), overlay.options.show
    assert session is not None
    artists, album = _names(session, track)
    out: dict[str, Any] = {"key": overlays.track_key(overlay.row.id, track.id)}
    if show.title:
        out["title"] = track.title
    if show.artist:
        out["artists"] = artists
    if show.album:
        out["album"] = album.title if album else None
    if show.artwork:
        out["artwork"] = bool(album and album.artwork_id)
    return out


def _fields_for(overlay: overlays.Overlay) -> Any:
    times = overlay.options.show.progress or overlay.options.show.lyrics

    def fields(state: dict[str, Any]) -> dict[str, Any]:
        return {**state, "track_id": None, **({} if times else {"duration": 0})}

    return fields


def device_of(db: Session, user_id: uuid.UUID, device_id: uuid.UUID | None) -> Device | None:
    device = db.get(Device, device_id) if device_id is not None else None
    return device if device is not None and device.user_id == user_id else None


# --- what the server offers -----------------------------------------------------------------------------------------------


@capabilities.provides("displays")
def _displays(db: Session, user: User) -> bool:
    return config.settings(db).displays and user.has_permission(registry.USE)


@capabilities.provides("external_streams")
def _external(db: Session, user: User) -> bool:
    return config.settings(db).external_streams and not demo.is_guest(user)
