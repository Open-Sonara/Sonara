"""A person's scrobbling accounts: connecting, switches, status, disconnecting.

ListenBrainz and compatible servers take a token the person copies from their settings there; it is checked before it is
saved. Last.fm has a web sign-in: the browser goes to Last.fm and comes back with a token that is exchanged for a
session key (``state`` in Redis ties the round trip to the person who started it). Tokens are encrypted like every other
credential and never returned by the API. Connecting the same account again replaces its token and keeps its switches and
what waits.
"""

from __future__ import annotations

import json
import secrets
import uuid
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, selectinload

from sonara.core.config import get_settings
from sonara.core.crypto import decrypt_secret, encrypt_secret
from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import ScrobbleAccount, ScrobbleItem, Track, User
from sonara.services import audit
from sonara.services.migrate.base import SourceUnreachable
from sonara.services.migrate.http import NetworkPolicy, validate_base_url
from sonara.services.scrobble import config, queue, registry
from sonara.services.scrobble.clients import base, lastfm, listenbrainz
from sonara.services.settings import ScrobblingSettings
from sonara.worker import dispatch

CALLBACK_PATH = "/api/v1/scrobbling/lastfm/callback"
_STATE = "scrobble:lastfm:"
_STATE_TTL_S = 3600  # as long as a token from Last.fm is valid
SWITCHES = ("paused", "now_playing", "include_private", "include_subsonic", "include_explicit", "sync_loved")
MAX_RETRY = 500


def secret_of(account: ScrobbleAccount) -> str:
    return decrypt_secret(account.credentials_encrypted)


def service_name(account: ScrobbleAccount) -> str:
    """What people read: the service, or the address of a compatible server."""
    if account.base_url:
        return urlsplit(account.base_url).hostname or account.base_url
    return registry.SERVICES[account.service].name


def of(db: Session, user: User) -> list[ScrobbleAccount]:
    return list(db.scalars(select(ScrobbleAccount).where(ScrobbleAccount.user_id == user.id)
                           .order_by(ScrobbleAccount.created_at, ScrobbleAccount.id)))  # fmt: skip


def get(db: Session, user: User, account_id: uuid.UUID, *, lock: bool = False) -> ScrobbleAccount:
    query = select(ScrobbleAccount).where(
        ScrobbleAccount.id == account_id, ScrobbleAccount.user_id == user.id
    )
    row = db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise NotFound("No such scrobbling account.")
    return row


# --- connecting ---------------------------------------------------------------------------------------------------


def _store(db: Session, user: User, *, service: str, base_url: str | None, external_user: str, secret: str,
           ip: str | None) -> tuple[ScrobbleAccount, bool]:  # fmt: skip
    """Save a checked sign-in; (account, whether it is new)."""
    # two requests at once mustn't go past the limit or into the unique index
    db.execute(select(User.id).where(User.id == user.id).with_for_update())
    mine = of(db, user)
    row = next((a for a in mine if a.service == service and a.base_url == base_url
                and a.external_user.lower() == external_user.lower()), None)  # fmt: skip
    created = row is None
    if row is None:
        if len(mine) >= registry.MAX_ACCOUNTS:
            raise Conflict(f"You can connect at most {registry.MAX_ACCOUNTS} scrobbling accounts.")
        row = ScrobbleAccount(user_id=user.id, service=service, base_url=base_url, external_user=external_user,
                              plays_from=utcnow())  # fmt: skip
        db.add(row)
    row.external_user = external_user
    row.credentials_encrypted = encrypt_secret(secret)
    row.status, row.checked_at = "connected", utcnow()
    row.last_error, row.last_error_at, row.failures, row.retry_at = None, None, 0, None
    db.flush()
    audit.record(db, "scrobbling.connect", actor=user, target_type="scrobble_account", target_id=row.id,
                 ip_address=ip, details={"service": service, "own_server": base_url is not None, "new": created})  # fmt: skip
    if not created:
        dispatch.enqueue_after_commit(db, "scrobble.send", queue="default", account_id=str(row.id))
    return row, created


def normal_address(address: str) -> str:
    """The root of a compatible server from what people copy: with or without ``/1`` or ``/1/submit-listens``."""
    text = address.strip().rstrip("/")
    for tail in ("/submit-listens", "/validate-token"):
        text = text.removesuffix(tail)
    return text.rstrip("/").removesuffix("/1").rstrip("/")


def connect_listenbrainz(db: Session, user: User, *, token: str, address: str | None,
                         ip: str | None) -> tuple[ScrobbleAccount, bool]:  # fmt: skip
    cfg = config.settings(db)
    token = token.strip()
    base_url: str | None = None
    if address and address.strip():
        if not (cfg.enabled and cfg.custom_servers):
            raise ValidationFailed({"address": ["an administrator turned off servers of your own"]})
        policy = NetworkPolicy(allow_private=cfg.allow_private_networks)
        try:
            base_url = validate_base_url(normal_address(address), policy, resolve=True)
        except SourceUnreachable as exc:
            raise ValidationFailed({"address": [_address_problem(exc, cfg)]}) from None
        if urlsplit(base_url).hostname in ("api.listenbrainz.org", "listenbrainz.org"):
            base_url = None
        elif len(base_url) > 500:
            raise ValidationFailed({"address": ["at most 500 characters"]})
    if base_url is None and not (cfg.enabled and cfg.listenbrainz):
        raise ValidationFailed({"token": ["an administrator turned off ListenBrainz"]})
    client = listenbrainz.ListenBrainzClient(
        token, base_url=base_url, allow_private=cfg.allow_private_networks
    )
    name = "ListenBrainz" if base_url is None else (urlsplit(base_url).hostname or "The server")
    try:
        external_user = client.check()
    except base.SignInRefused:
        raise ValidationFailed({"token": [f"{name} doesn't know this token"]}) from None
    except base.Rejected:
        raise ValidationFailed(
            {
                "address": [
                    "this address doesn't answer like ListenBrainz; check it in your server's documentation"
                ]
            }
        ) from None
    except base.ScrobbleError as exc:
        field = "address" if base_url else "token"
        code = "unreachable" if exc.code == "unclear" else exc.code
        message = registry.sentence(code, name) or ""
        raise ValidationFailed({field: [message.replace(" Sonara tries again by itself.", "")]}) from None
    return _store(db, user, service=registry.LISTENBRAINZ, base_url=base_url, external_user=external_user,
                  secret=token, ip=ip)  # fmt: skip


def _address_problem(exc: SourceUnreachable, cfg: ScrobblingSettings) -> str:
    message = str(exc)
    if "private network" in message:
        return "that address is on a private network; an administrator can allow those in the scrobbling settings"
    if "points at this server" in message:
        return "that address is this server itself"
    return message.rstrip(".")


# --- Last.fm's web sign-in ----------------------------------------------------------------------------------------


def _callback_root(origin: str | None, host: str | None) -> str:
    """Where the browser reaches this server: the address it's using now, else ``SONARA_PUBLIC_URL``."""
    public = (get_settings().public_url or "").rstrip("/")
    if origin:
        parts = urlsplit(origin)
        if parts.scheme in ("http", "https") and parts.netloc and not parts.path.strip("/") and (
            parts.netloc.lower() == (host or "").lower() or origin.rstrip("/").lower() == public.lower()
        ):  # fmt: skip
            return f"{parts.scheme}://{parts.netloc}"
    if public:
        return public
    raise ValidationFailed({"lastfm": ["Sonara doesn't know its own address: set SONARA_PUBLIC_URL"]})


def start_lastfm(db: Session, user: User, *, origin: str | None, host: str | None) -> str:
    """The address to send the browser to. ``origin``/``host``: the request's own headers."""
    cfg = config.settings(db)
    if not (cfg.enabled and cfg.lastfm):
        raise ValidationFailed({"lastfm": ["an administrator turned off Last.fm"]})
    keys = lastfm.LastfmClient.server_keys()
    if keys is None:
        raise ValidationFailed({"lastfm": ["an administrator must add Last.fm's API key and shared secret in Settings "
                                           "→ Integrations → API keys"]})  # fmt: skip
    root = _callback_root(origin, host)
    state = secrets.token_urlsafe(24)
    get_redis().set(_STATE + state, json.dumps({"user_id": str(user.id)}), ex=_STATE_TTL_S)
    # Last.fm adds ``token`` to the address it's given
    back = f"{root}{CALLBACK_PATH}?{urlencode({'state': state})}"
    return f"{lastfm.AUTHORIZE}?{urlencode({'api_key': keys[0], 'cb': back}, quote_via=quote)}"


def complete_lastfm(db: Session, user: User, *, token: str | None, state: str | None,
                    ip: str | None) -> tuple[ScrobbleAccount, bool]:  # fmt: skip
    if not state:
        raise BadRequest("This Last.fm sign-in wasn't started in Sonara. Start again.")
    raw = get_redis().getdel(_STATE + state)
    if not raw:
        raise BadRequest("This Last.fm sign-in has expired. Start again.")
    if json.loads(str(raw)).get("user_id") != str(user.id):
        raise Forbidden("This Last.fm sign-in was started by someone else.")
    if not token:
        raise BadRequest("Last.fm didn't send a token. Start again.")
    keys = lastfm.LastfmClient.server_keys()
    cfg = config.settings(db)
    if keys is None or not (cfg.enabled and cfg.lastfm):
        raise BadRequest("Last.fm isn't set up on this server anymore.")
    try:
        name, session_key = lastfm.LastfmClient(*keys).session(token)
    except (base.SignInRefused, base.Rejected):  # 4, 14, 15: not allowed, used or too old
        raise BadRequest("Last.fm didn't confirm the sign-in. Start again and allow access there.") from None
    except base.ServerKeyRefused:
        raise BadRequest("Last.fm refuses this server's API key or shared secret. An administrator has to check them "
                         "in Settings → Integrations → API keys.") from None  # fmt: skip
    except base.ScrobbleError:
        raise BadRequest("Last.fm can't be reached right now. Start again in a few minutes.") from None
    return _store(db, user, service=registry.LASTFM, base_url=None, external_user=name, secret=session_key,
                  ip=ip)  # fmt: skip


# --- afterwards ---------------------------------------------------------------------------------------------------


def change(db: Session, user: User, account_id: uuid.UUID, values: dict[str, bool]) -> ScrobbleAccount:
    row = get(db, user, account_id, lock=True)
    resumed = row.paused and values.get("paused") is False
    for name, value in values.items():
        if name in SWITCHES:
            setattr(row, name, bool(value))
    _drop_unwanted(db, row, values)
    db.flush()
    if resumed:
        dispatch.enqueue_after_commit(db, "scrobble.send", queue="default", account_id=str(row.id))
    return row


def _drop_unwanted(db: Session, row: ScrobbleAccount, values: dict[str, bool]) -> None:
    """Loved tracks that wait go when the person turns them off; everything else was decided when it was played."""
    if values.get("sync_loved") is False:
        db.execute(delete(ScrobbleItem).where(ScrobbleItem.account_id == row.id, ScrobbleItem.kind == "love"))


def disconnect(db: Session, user: User, account_id: uuid.UUID, *, ip: str | None) -> None:
    """Forget the account: its token, and everything in its queue. What was sent stays at the service."""
    row = get(db, user, account_id)
    audit.record(db, "scrobbling.disconnect", actor=user, target_type="scrobble_account", target_id=row.id,
                 ip_address=ip, details={"service": row.service, "own_server": row.base_url is not None})  # fmt: skip
    db.delete(row)
    db.flush()


def recheck(db: Session, user: User, account_id: uuid.UUID) -> ScrobbleAccount:
    """Try again now: forget why it waits, and send (which checks the sign-in first)."""
    row = get(db, user, account_id, lock=True)
    _usable(db, row)
    row.status, row.checked_at = "connected", None
    row.retry_at, row.failures = None, 0
    db.flush()
    dispatch.enqueue_after_commit(db, "scrobble.send", queue="default", account_id=str(row.id))
    return row


def _usable(db: Session, row: ScrobbleAccount) -> None:
    if not config.service_on(config.settings(db), row):
        raise Conflict(f"An administrator turned off {service_name(row)}.")
    if row.paused:
        raise Conflict("This account is paused.")


def retry(db: Session, user: User, account_id: uuid.UUID, item_ids: list[uuid.UUID] | None) -> dict[str, int]:
    """Send once more what wasn't sent: how many were put back (``retried``) and how many stay (``left``: too old for
    the service, or still without what it needs). What a service refused goes with the track's names as they are now:
    correcting them is the usual reason to try again."""
    row = get(db, user, account_id, lock=True)
    _usable(db, row)
    if row.status != "connected":
        raise Conflict("Connect this account again first.")
    service, now = registry.SERVICES[row.service], utcnow()
    failed = [ScrobbleItem.account_id == row.id, ScrobbleItem.status.in_(("refused", "expired"))]
    if item_ids is not None:
        failed.append(ScrobbleItem.id.in_(item_ids))
    items = list(db.scalars(select(ScrobbleItem).where(*failed).order_by(ScrobbleItem.started_at.desc())
                            .limit(MAX_RETRY).with_for_update()))  # fmt: skip
    tracks = {t.id: t for t in db.scalars(select(Track).where(
        Track.id.in_([i.track_id for i in items if i.track_id is not None])
    ).options(selectinload(Track.artist_links)))}  # fmt: skip
    retried = 0
    for item in items:
        expires = now + registry.KEEP_WAITING
        if service.oldest is not None and item.kind == "play":
            expires = min(expires, item.started_at + service.oldest)
        track = tracks.get(item.track_id) if item.track_id else None
        if item.status == "refused" and track is not None:
            kept = {k: item.payload[k] for k in ("loved",) if k in item.payload}
            item.payload = {**queue.names(track, row.service), **kept}
        if expires <= now or not item.payload.get("artist"):
            continue
        item.status, item.reason, item.attempts = "waiting", None, 0
        item.expires_at, item.finished_at, item.sending_at = expires, None, None
        retried += 1
    row.retry_at, row.failures = None, 0
    db.flush()
    if retried:
        dispatch.enqueue_after_commit(db, "scrobble.send", queue="default", account_id=str(row.id))
    return {"retried": retried, "left": len(items) - retried}


def settings_changed(db: Session, cfg: Any) -> None:
    """The administrator saved the ``scrobbling`` group: what waits for a service that is off now goes."""
    assert isinstance(cfg, ScrobblingSettings)
    off = [a.id for a in db.scalars(select(ScrobbleAccount)) if not config.service_on(cfg, a)]
    if off:
        db.execute(delete(ScrobbleItem).where(ScrobbleItem.account_id.in_(off),
                                              ScrobbleItem.status.in_(("waiting", "sending"))))  # fmt: skip


# --- status -------------------------------------------------------------------------------------------------------


def counts(db: Session, accounts: list[ScrobbleAccount]) -> dict[uuid.UUID, dict[str, int]]:
    """Per account: how many plays wait and how many weren't sent."""
    out: dict[uuid.UUID, dict[str, int]] = {a.id: {"waiting": 0, "not_sent": 0} for a in accounts}
    if not accounts:
        return out
    rows = db.execute(
        select(ScrobbleItem.account_id, ScrobbleItem.status, func.count())
        .where(ScrobbleItem.account_id.in_(list(out)), ScrobbleItem.status != "sent")
        .group_by(ScrobbleItem.account_id, ScrobbleItem.status)
    )
    for account_id, status, number in rows:
        out[account_id]["waiting" if status in ("waiting", "sending") else "not_sent"] += number
    return out


def state(account: ScrobbleAccount, cfg: ScrobblingSettings, now: datetime | None = None) -> str:
    """``off`` (by the administrator), ``disconnected``, ``paused``, ``retrying`` or ``ok``."""
    if not config.service_on(cfg, account):
        return "off"
    if account.status != "connected":
        return "disconnected"
    if account.paused:
        return "paused"
    waits = account.retry_at is not None and account.retry_at > (now or utcnow())
    return "retrying" if waits or account.failures else "ok"


def not_sent(db: Session, account: ScrobbleAccount, *, limit: int) -> list[ScrobbleItem]:
    """The latest plays and loved tracks that weren't sent."""
    return list(db.scalars(
        select(ScrobbleItem)
        .where(ScrobbleItem.account_id == account.id, ScrobbleItem.status.in_(("refused", "expired")))
        .order_by(ScrobbleItem.started_at.desc(), ScrobbleItem.id.desc()).limit(limit)
    ))  # fmt: skip


__all__ = ["CALLBACK_PATH", "SWITCHES", "change", "complete_lastfm", "connect_listenbrainz",
           "counts", "disconnect", "get", "not_sent", "of", "recheck", "retry", "secret_of", "service_name",
           "settings_changed", "start_lastfm", "state"]  # fmt: skip
