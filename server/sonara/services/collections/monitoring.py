"""B2 (monitoring): monitoring modes and their inheritance (§51.11, §51.23, §51.24). Following an artist *is*
monitoring with a mode: ``followed_artists`` carries ``monitoring`` (``disabled`` keeps today's follow), the profile,
release types, existing/future/alternatives/videos flags and the acquisition mode; monitored releases are collections
of kind ``release_group`` with a preferred edition. Effective settings resolve the artist or release itself → its
profile → the person's library defaults (``/me/collection-preferences``) → the server (``collections.
monitoring_defaults``) and report where each value came from. ``followed_artists.overrides`` keeps what the person set
for the artist; the other columns hold the effective values (so the batched passes can read them in SQL).

A mode presets the toggles (``PRESETS``); a toggle set against the preset at the same level or above makes the mode
``custom``. Acquisition never exceeds what the person may do (without ``acquisition.request`` ask/auto become
``wishlist``; auto becomes ``wishlist`` while the server's automatic acquisition is off; ``manual`` stays at
``suggest``). Monitoring is off unless ``collections.monitoring_enabled``; ``max_monitored_artists_per_user`` /
``max_monitored_releases_per_user`` apply. Unmonitoring never deletes music: the artist's collection is archived.

Phase 37 (Sonara Watch): following and monitoring are independent on the same row (``followed``; decisions 1).
:func:`monitor_artist` keeps the route's behaviour (it follows too, unless ``follow=False``); Watch's
``services/watch/monitors.py`` monitors without following. A monitored artist is known by catalog identity
(:func:`ensure_follow_refs`): an artist outside the library (MusicBrainz or a provider id) is refreshed like a
library one, and :func:`link_library_artist` attaches it when it enters the library. A row goes away only when it's
neither followed nor monitored (:func:`release_row`).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import and_, func, literal, or_, select, tuple_, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, Conflict, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    Collection,
    CollectionProfile,
    ExternalCatalogReference,
    FollowedArtist,
    Playlist,
    ReleaseEdition,
    ReleaseGroup,
    User,
    UserPreferences,
)
from sonara.models.collections import MONITORING_MODES
from sonara.services.collections import events, history
from sonara.services.collections.base import require_enabled, settings
from sonara.services.collections.definitions import RELEASE_WORDS
from sonara.services.settings import CollectionSettings

MODES = tuple(m for m in MONITORING_MODES if m != "disabled")
FLAGS = ("existing", "future", "alternatives", "videos")
KEYS = ("mode", "release_types", *FLAGS, "acquisition_mode", "notify")
PRESETS: dict[str, dict[str, Any]] = {
    "manual": {"existing": True, "future": True, "alternatives": False, "videos": False},
    "selected": {"existing": False, "future": False, "alternatives": False, "videos": False},
    "studio": {
        "existing": True,
        "future": True,
        "alternatives": False,
        "videos": False,
        "release_types": ["album"],
    },
    "existing": {"existing": True, "future": False, "alternatives": False, "videos": False},
    "future": {"existing": False, "future": True, "alternatives": False, "videos": False},
    "full": {"existing": True, "future": True, "alternatives": False, "videos": False},
    "completionist": {"existing": True, "future": True, "alternatives": True, "videos": False},
    "custom": {},
}
MODE_LABELS = {"disabled": "Not monitored", "manual": "Manual", "selected": "Selected releases",
               "studio": "Studio albums", "existing": "Existing discography", "future": "Future releases",
               "full": "Full discography", "completionist": "Completionist", "custom": "Custom"}  # fmt: skip
MODE_DESCRIPTIONS = {
    "manual": "Lists what's missing; the catalog is checked only when you ask and nothing is requested by itself.",
    "selected": "Only the releases you monitor one by one.",
    "studio": "Studio albums: album releases without live, compilation or other secondary types.",
    "existing": "Releases dated on or before the day monitoring began.",
    "future": "Releases dated after the day monitoring began.",
    "full": "Existing and future releases.",
    "completionist": "Everything in Full, plus bonus tracks of every edition and alternative recordings.",
    "custom": "Your own choice of existing and future releases, alternative recordings and music videos.",
}
ARTIST_MODES = tuple(m for m in MODES if m != "selected")
RELEASE_MODES = ("manual", "selected", "full", "completionist", "custom")
OTHER_MODES = ("manual", "full", "completionist", "custom")
RELEASE_KINDS = ("release_group", "release")
SOURCES = ("artist", "release", "profile", "library", "server", "mode")
MAX_DECLINED = 500
EXPLICIT_PRIORITY = 10  # services/watch/schedule.EXPLICIT: what someone monitors explicitly
# pauses a monitoring started or changed automatically (enrollment, a workflow, a migration…) keeps: the person's own
# and a migration's ("imported", until the person activates it: MX4). Only the person monitoring explicitly
# (``origin`` user) lifts them; a ``cap`` pause is lifted as before (the room is checked again).
KEPT_PAUSES = ("person", "imported")

Mode = Literal["manual", "selected", "studio", "existing", "future", "full", "completionist", "custom"]
ReleaseWord = Literal["album", "single", "ep", "broadcast", "other", "live", "compilation", "soundtrack", "remix",
                      "dj_mix", "mixtape", "demo", "spokenword", "interview", "audiobook", "audio_drama",
                      "field_recording"]  # fmt: skip
Acquisition = Literal["disabled", "suggest", "ask", "wishlist", "auto"]
assert set(ReleaseWord.__args__) == set(RELEASE_WORDS)  # type: ignore[attr-defined]


@dataclass(slots=True)
class Setting:
    value: Any
    source: str
    limited: str | None = None

    def out(self) -> dict[str, Any]:
        data: dict[str, Any] = {"value": self.value, "source": self.source}
        if self.limited:
            data["limited"] = self.limited
        return data


# --- inheritance -------------------------------------------------------------------------------------------------


def server_level(cfg: CollectionSettings) -> dict[str, Any]:
    """The server's defaults as a level: the toggles count only for ``custom`` (other modes preset them)."""
    values = cfg.monitoring_defaults.model_dump()
    if values["mode"] != "custom":
        for flag in FLAGS:
            values.pop(flag, None)
        if values["mode"] == "studio":
            values.pop("release_types", None)
    return values


def profile_level(profile: CollectionProfile | None) -> dict[str, Any]:
    if profile is None:
        return {}
    data = profile.settings or {}
    return {k: data[k] for k in (*KEYS, "refresh_interval_hours") if data.get(k) is not None}


def _prefs_row(db: Session, user_id: uuid.UUID) -> UserPreferences | None:
    return db.get(UserPreferences, user_id)


def prefs(db: Session, user_id: uuid.UUID) -> dict[str, Any]:
    """The person's Collections preferences (``user_preferences.preferences["collections"]``)."""
    row = _prefs_row(db, user_id)
    data = (row.preferences or {}).get("collections") if row is not None else None
    return dict(data) if isinstance(data, dict) else {}


def save_prefs(db: Session, user_id: uuid.UUID, values: dict[str, Any]) -> None:
    row = _prefs_row(db, user_id)
    if row is None:
        row = UserPreferences(user_id=user_id)
        db.add(row)
        db.flush()
    row.preferences = {**(row.preferences or {}), "collections": values}
    db.flush()


def _usable_profile(db: Session, user_id: uuid.UUID | None, raw: Any) -> CollectionProfile | None:
    try:
        profile = db.get(CollectionProfile, uuid.UUID(str(raw))) if raw else None
    except ValueError:
        return None
    if profile is None or profile.needs_review:
        return None
    if profile.scope != "system" and profile.owner_id != user_id:
        return None
    return profile


def default_profile_level(db: Session, user_id: uuid.UUID | None) -> dict[str, Any]:
    """Sonara Watch (Phase 37): the person's default monitoring profile (``preferences.watch.default_profile_id``),
    between a follow's or collection's own profile and the library defaults (decisions, 53.28)."""
    if user_id is None:
        return {}
    row = _prefs_row(db, user_id)
    watch = (row.preferences or {}).get("watch") if row is not None else None
    return profile_level(
        _usable_profile(db, user_id, watch.get("default_profile_id") if isinstance(watch, dict) else None)
    )


def library_level(db: Session, user_id: uuid.UUID | None) -> dict[str, Any]:
    """The person's library defaults: their default profile, then the values they set (which win)."""
    if user_id is None:
        return {}
    data = prefs(db, user_id)
    values = profile_level(_usable_profile(db, user_id, data.get("default_profile_id")))
    raw = data.get("defaults")
    defaults: dict[str, Any] = raw if isinstance(raw, dict) else {}
    values.update({k: v for k, v in defaults.items() if k in KEYS and v is not None})
    return values


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return sorted(map(str, a)) == sorted(map(str, b))
    return bool(a == b)


def resolve(levels: list[tuple[str, dict[str, Any]]], cfg: CollectionSettings) -> dict[str, Setting]:
    """Effective settings from ``levels`` (most specific first), each with its source."""
    out: dict[str, Setting] = {}
    for key in (*KEYS, "refresh_interval_hours"):
        for source, values in levels:
            if values.get(key) is not None:
                out[key] = Setting(values[key], source)
                break
    defaults = cfg.monitoring_defaults
    out.setdefault("mode", Setting(defaults.mode, "server"))
    rank = {source: i for i, (source, _) in enumerate(levels)}
    mode = out["mode"]
    for key, value in PRESETS.get(mode.value, {}).items():
        current = out.get(key)
        if current is None or rank.get(current.source, 99) > rank.get(mode.source, 99):
            out[key] = Setting(value, "mode")
        elif not _same(current.value, value) and out["mode"].value != "custom":
            out["mode"] = Setting("custom", current.source)
    for key in (*FLAGS, "release_types", "acquisition_mode", "notify"):
        out.setdefault(key, Setting(getattr(defaults, key), "server"))
    interval = out.get("refresh_interval_hours")
    if interval is None:
        out["refresh_interval_hours"] = Setting(cfg.refresh_interval_hours, "server")
    elif int(interval.value) < cfg.refresh_interval_hours:  # never more often than the server allows
        out["refresh_interval_hours"] = Setting(
            cfg.refresh_interval_hours, interval.source, "server_interval"
        )
    return out


def limit_acquisition(user: User | None, cfg: CollectionSettings, eff: dict[str, Setting]) -> None:
    """Lower the acquisition mode to what the person may do (users never bypass acquisition restrictions)."""
    acq = eff["acquisition_mode"]
    if eff["mode"].value == "manual" and acq.value in ("ask", "wishlist", "auto"):
        acq = Setting("suggest", acq.source, "manual_mode")
    if acq.value in ("ask", "auto") and user is not None and not user.has_permission("acquisition.request"):
        acq = Setting("wishlist", acq.source, "acquisition_permission")
    elif acq.value == "auto" and not cfg.auto_acquire_enabled:
        acq = Setting("ask", acq.source, "auto_acquire_disabled")  # as acquire.effective_mode lowers it
    eff["acquisition_mode"] = acq


def effective_for_follow(db: Session, user: User, follow: FollowedArtist | None, *,
                         overrides: dict[str, Any] | None = None, profile_id: uuid.UUID | bool | None = False,
                         cfg: CollectionSettings | None = None) -> dict[str, Setting]:  # fmt: skip
    """A person's effective monitoring of an artist. ``overrides`` / ``profile_id`` preview changes (``False``:
    the follow's own profile)."""
    cfg = cfg or settings(db)
    own = dict(overrides if overrides is not None else (follow.overrides if follow is not None else {}) or {})
    pid = (follow.profile_id if follow is not None else None) if profile_id is False else profile_id
    profile = _usable_profile(db, user.id, pid) if pid else None
    levels = [("artist", {k: v for k, v in own.items() if k in KEYS}), ("profile", profile_level(profile)),
              ("default_profile", default_profile_level(db, user.id)), ("library", library_level(db, user.id)),
              ("server", server_level(cfg))]  # fmt: skip
    eff = resolve(levels, cfg)
    limit_acquisition(user, cfg, eff)
    return eff


def effective_for_collection(db: Session, collection: Collection, *,
                             cfg: CollectionSettings | None = None) -> dict[str, Setting]:  # fmt: skip
    """A collection's effective monitoring: an artist collection monitored through a follow takes the follow's;
    others the collection itself (``release``) → its profile → the owner's library defaults → the server."""
    cfg = cfg or settings(db)
    owner = db.get(User, collection.owner_id) if collection.owner_id else None
    if collection.kind == "artist" and owner is not None:
        follow = db.scalar(select(FollowedArtist).where(FollowedArtist.collection_id == collection.id,
                                                        FollowedArtist.user_id == owner.id).limit(1))  # fmt: skip
        if follow is not None and follow.monitoring != "disabled":
            return effective_for_follow(db, owner, follow, cfg=cfg)
    own: dict[str, Any] = {"acquisition_mode": collection.acquisition_mode}
    if collection.monitoring != "disabled":
        own["mode"] = collection.monitoring
    profile = db.get(CollectionProfile, collection.profile_id) if collection.profile_id else None
    owner_id = owner.id if owner else None
    levels = [("release", own), ("profile", profile_level(profile)),
              ("default_profile", default_profile_level(db, owner_id)), ("library", library_level(db, owner_id)),
              ("server", server_level(cfg))]  # fmt: skip
    eff = resolve(levels, cfg)
    limit_acquisition(owner, cfg, eff)
    return eff


def settings_out(eff: dict[str, Setting], keys: tuple[str, ...] | None = None) -> dict[str, Any]:
    wanted = keys or (*KEYS, "refresh_interval_hours")
    return {k: eff[k].out() for k in wanted if k in eff}


# --- checks ------------------------------------------------------------------------------------------------------


def _require_monitoring(cfg: CollectionSettings) -> None:
    if not cfg.monitoring_enabled:
        raise Conflict("Monitoring is turned off on this server. An administrator can turn it on in Collections → "
                       "Settings.", details={"reason": "monitoring_disabled"})  # fmt: skip


def modes_for(kind: str) -> tuple[str, ...]:
    if kind == "artist":
        return ARTIST_MODES
    if kind in RELEASE_KINDS:
        return RELEASE_MODES
    return OTHER_MODES


def monitored_artist_ids(db: Session, user_id: uuid.UUID) -> set[uuid.UUID]:
    """Artists the person monitors: through a follow or an artist collection of theirs."""
    follows = select(FollowedArtist.artist_id.label("artist_id")).where(
        FollowedArtist.user_id == user_id, FollowedArtist.monitoring != "disabled",
        FollowedArtist.artist_id.isnot(None))  # fmt: skip
    owned = select(Collection.artist_id.label("artist_id")).where(
        Collection.owner_id == user_id, Collection.kind == "artist", Collection.monitoring != "disabled",
        Collection.state != "archived", Collection.artist_id.isnot(None))  # fmt: skip
    return {row for row in db.scalars(union_all(follows, owned)) if row is not None}


def monitored_release_count(db: Session, user_id: uuid.UUID, *, exclude: uuid.UUID | None = None) -> int:
    stmt = select(func.count()).select_from(Collection).where(
        Collection.owner_id == user_id, Collection.kind.in_(RELEASE_KINDS), Collection.monitoring != "disabled",
        Collection.state != "archived")  # fmt: skip
    if exclude is not None:
        stmt = stmt.where(Collection.id != exclude)
    return int(db.scalar(stmt) or 0)


def monitored_count(db: Session, user_id: uuid.UUID, *, artist_id: uuid.UUID | None = None,
                    follow_id: uuid.UUID | None = None) -> int:  # fmt: skip
    """Artists the person monitors (library artists once each, plus monitored follows outside the library), leaving
    out ``artist_id`` / ``follow_id`` (the one being monitored now)."""
    ids = monitored_artist_ids(db, user_id) - ({artist_id} if artist_id else set())
    stmt = select(func.count()).select_from(FollowedArtist).where(
        FollowedArtist.user_id == user_id, FollowedArtist.monitoring != "disabled", FollowedArtist.artist_id.is_(None))  # fmt: skip
    if follow_id is not None:
        stmt = stmt.where(FollowedArtist.id != follow_id)
    return len(ids) + int(db.scalar(stmt) or 0)


def _check_artist_room(db: Session, user_id: uuid.UUID, cfg: CollectionSettings, artist_id: uuid.UUID | None, *,
                       follow_id: uuid.UUID | None = None) -> None:  # fmt: skip
    if (
        monitored_count(db, user_id, artist_id=artist_id, follow_id=follow_id)
        >= cfg.max_monitored_artists_per_user
    ):
        raise Conflict(f"You can monitor at most {cfg.max_monitored_artists_per_user} artists.",
                       details={"limit": "max_monitored_artists_per_user",
                                "maximum": cfg.max_monitored_artists_per_user})  # fmt: skip


def check_collection_mode(db: Session, user: User, collection: Collection, mode: str) -> None:
    """Called by the core before a collection's ``monitoring`` changes to ``mode`` (not ``disabled``): refuse when
    monitoring is off on the server, the mode doesn't fit the kind, or a limit is reached."""
    cfg = settings(db)
    _require_monitoring(cfg)
    allowed = modes_for(collection.kind)
    if mode not in allowed:
        raise ValidationFailed({"monitoring": [f"a {collection.kind.replace('_', ' ')} collection can use "
                                               f"{', '.join(allowed)}"]})  # fmt: skip
    if collection.owner_id is None:  # system collections: managed by collection managers, no per-person limit
        return
    if collection.kind == "artist":
        _check_artist_room(db, collection.owner_id, cfg, collection.artist_id)
    elif (collection.kind in RELEASE_KINDS and monitored_release_count(db, collection.owner_id, exclude=collection.id)
          >= cfg.max_monitored_releases_per_user):  # fmt: skip
        raise Conflict(f"You can monitor at most {cfg.max_monitored_releases_per_user} releases.",
                       details={"limit": "max_monitored_releases_per_user",
                                "maximum": cfg.max_monitored_releases_per_user})  # fmt: skip


# --- input -------------------------------------------------------------------------------------------------------


class _Overrides(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Mode | None = None
    release_types: list[ReleaseWord] | None = Field(default=None, min_length=1, max_length=len(RELEASE_WORDS))
    existing: bool | None = None
    future: bool | None = None
    alternatives: bool | None = None
    videos: bool | None = None
    acquisition_mode: Acquisition | None = None
    notify: bool | None = None

    @field_validator("release_types")
    @classmethod
    def _types(cls, value: list[str] | None) -> list[str] | None:
        return sorted(set(value)) if value is not None else None


def _fields_error(exc: ValidationError, prefix: str = "") -> ValidationFailed:
    fields: dict[str, list[str]] = {}
    for err in exc.errors():
        name = ".".join([*([prefix] if prefix else []), *(str(p) for p in err["loc"])])
        fields.setdefault(name or prefix or "body", []).append(str(err["msg"]).removeprefix("Value error, "))
    return ValidationFailed(fields)


def clean_overrides(values: dict[str, Any]) -> dict[str, Any]:
    """Checked monitoring values (``None`` kept: it means "inherit")."""
    try:
        parsed = _Overrides.model_validate(values)
    except ValidationError as exc:
        raise _fields_error(exc) from exc
    return {k: getattr(parsed, k) for k in values if k in KEYS}


def usable_profile(db: Session, user: User, profile_id: uuid.UUID) -> CollectionProfile:
    """A profile the person may apply now (own or system, reviewed)."""
    from sonara.services.collections import profiles

    profile = profiles.get_visible(db, user, profile_id)
    if profile.needs_review:
        raise Conflict("Review this profile before you use it.", details={"reason": "profile_needs_review"})
    return profile


# --- references --------------------------------------------------------------------------------------------------


def _discography_provider(provider_id: str | None) -> bool:
    if not provider_id:
        return False
    from sonara.providers.catalog import registry
    from sonara.providers.catalog.base import Capability

    provider = registry.get(provider_id)
    return provider is not None and provider.supports(Capability.ARTIST_DISCOGRAPHY)


def ensure_artist_refs(db: Session, artist: Artist, follow: FollowedArtist | None = None, *,
                       due: bool = True) -> list[ExternalCatalogReference]:  # fmt: skip
    """The artist's catalog identities (its MusicBrainz id; a service id its follow has, when that service lists
    discographies), created when missing; ``due`` schedules a refresh now when it was never fetched."""
    wanted: list[tuple[str, str]] = []
    if artist.musicbrainz_id is not None:
        wanted.append(("musicbrainz", str(artist.musicbrainz_id)))
    if follow is not None and follow.external_id and _discography_provider(follow.provider):
        wanted.append((str(follow.provider), follow.external_id[:200]))
    now = utcnow()
    interval = timedelta(hours=settings(db).refresh_interval_hours)
    refs: list[ExternalCatalogReference] = []
    for provider, external_id in wanted:
        db.execute(insert(ExternalCatalogReference).values(
            provider=provider, kind="artist", external_id=external_id, artist_id=artist.id, name=artist.name[:500],
            state="pending", next_refresh_at=now if due else None, priority=EXPLICIT_PRIORITY).on_conflict_do_nothing())  # fmt: skip
        ref = db.get(ExternalCatalogReference, (provider, "artist", external_id))
        if ref is None:
            continue
        if ref.artist_id is None:
            ref.artist_id = artist.id
        if due and ref.next_refresh_at is None:
            ref.next_refresh_at = now if ref.fetched_at is None else max(now, ref.fetched_at + interval)
        refs.append(ref)
    db.flush()
    return refs


def artist_refs(db: Session, artist: Artist) -> list[ExternalCatalogReference]:
    clause = ExternalCatalogReference.artist_id == artist.id
    if artist.musicbrainz_id is not None:
        clause = or_(clause, (ExternalCatalogReference.provider == "musicbrainz")
                     & (ExternalCatalogReference.external_id == str(artist.musicbrainz_id)))  # fmt: skip
    return list(db.scalars(select(ExternalCatalogReference).where(ExternalCatalogReference.kind == "artist", clause)
                           .order_by(ExternalCatalogReference.provider)))  # fmt: skip


def _follow_wanted(follow: FollowedArtist) -> list[tuple[str, str]]:
    wanted: list[tuple[str, str]] = []
    if follow.musicbrainz_artist_id is not None:
        wanted.append(("musicbrainz", str(follow.musicbrainz_artist_id)))
    if follow.provider and follow.external_id and _discography_provider(follow.provider):
        wanted.append((str(follow.provider), follow.external_id[:200]))
    return wanted


def ensure_follow_refs(
    db: Session, follow: FollowedArtist, *, due: bool = True
) -> list[ExternalCatalogReference]:
    """A follow's catalog identities as references (its MusicBrainz artist; a service id when that service lists
    discographies), created when missing, with its library artist when it has one. ``due``: never fetched → now."""
    artist = db.get(Artist, follow.artist_id) if follow.artist_id else None
    if artist is not None:
        refs = ensure_artist_refs(db, artist, follow, due=due)
        known = {(r.provider, r.external_id) for r in refs}
    else:
        refs, known = [], set()
    now = utcnow()
    for provider, external_id in _follow_wanted(follow):
        if (provider, external_id) in known:
            continue
        db.execute(insert(ExternalCatalogReference).values(
            provider=provider, kind="artist", external_id=external_id, artist_id=follow.artist_id,
            name=follow.name[:500], state="pending", next_refresh_at=now if due else None,
            priority=EXPLICIT_PRIORITY).on_conflict_do_nothing())  # fmt: skip
        ref = db.get(ExternalCatalogReference, (provider, "artist", external_id))
        if ref is None:
            continue
        if ref.artist_id is None and follow.artist_id is not None:
            ref.artist_id = follow.artist_id
        if due and ref.next_refresh_at is None:
            ref.next_refresh_at = now
        refs.append(ref)
    db.flush()
    return refs


def follow_refs(
    db: Session, follow: FollowedArtist, *, create: bool = False
) -> list[ExternalCatalogReference]:
    """The artist references a follow is refreshed through (its library artist's, its MusicBrainz artist's, its
    service id's); ``create`` makes missing ones (not due)."""
    if create:
        ensure_follow_refs(db, follow, due=False)
    clauses: list[Any] = [and_(ExternalCatalogReference.provider == p, ExternalCatalogReference.external_id == e)
                          for p, e in _follow_wanted(follow)]  # fmt: skip
    if follow.artist_id is not None:
        clauses.append(ExternalCatalogReference.artist_id == follow.artist_id)
    if not clauses:
        return []
    return list(db.scalars(select(ExternalCatalogReference).where(ExternalCatalogReference.kind == "artist",
                                                                  or_(*clauses))
                           .order_by(ExternalCatalogReference.provider)))  # fmt: skip


def link_library_artist(db: Session, artist: Artist) -> int:
    """An artist entered the library (or got its MusicBrainz id): follows that knew it only by MusicBrainz id get
    the library artist, and monitored ones get their artist collection as if they had monitored it there (WC6).
    Returns the follows linked."""
    if artist.musicbrainz_id is None:
        return 0
    linked = 0
    cfg = settings(db)
    for follow in db.scalars(select(FollowedArtist).where(FollowedArtist.musicbrainz_artist_id == artist.musicbrainz_id,
                                                          FollowedArtist.artist_id.is_(None))):  # fmt: skip
        follow.artist_id = artist.id
        linked += 1
        if follow.monitoring == "disabled" or not (cfg.enabled and cfg.monitoring_enabled):
            continue
        user = db.get(User, follow.user_id)
        if user is None or not user.is_active:
            continue
        try:
            with db.begin_nested():
                _sync_collection(db, user, follow, artist, effective_for_follow(db, user, follow, cfg=cfg),
                                 origin="user", paused=held(follow))  # fmt: skip
        except (
            Conflict,
            ValidationFailed,
            NotFound,
        ):  # a limit or a profile that needs review: the follow stays
            continue
    db.flush()
    return linked


def release_row(db: Session, follow: FollowedArtist) -> bool:
    """Delete the row when it's neither followed nor monitored (decisions 1); True when it went."""
    if follow.followed or follow.monitoring != "disabled":
        return False
    from sonara.services.vault import recycle

    recycle.bin_delete(
        db, "followed_artist", follow, actor_id=follow.user_id
    )  # Phase 40: restorable from the bin
    db.delete(follow)
    db.flush()
    return True


def ensure_group_refs(db: Session, group_id: uuid.UUID) -> list[ExternalCatalogReference]:
    """A monitored release group's references, due now when never fetched (one is created from its MusicBrainz
    id when it has none)."""
    group = db.get(ReleaseGroup, group_id)
    if group is None:
        return []
    if group.musicbrainz_release_group_id is not None:
        db.execute(insert(ExternalCatalogReference).values(
            provider="musicbrainz", kind="release_group", external_id=str(group.musicbrainz_release_group_id),
            release_group_id=group.id, name=group.title[:500], state="pending").on_conflict_do_nothing())  # fmt: skip
    refs = list(db.scalars(select(ExternalCatalogReference).where(
        ExternalCatalogReference.kind == "release_group", ExternalCatalogReference.release_group_id == group.id)))  # fmt: skip
    now = utcnow()
    for ref in refs:
        if ref.next_refresh_at is None or (ref.fetched_at is None and ref.next_refresh_at > now):
            ref.next_refresh_at = now
    db.flush()
    return refs


def _catalog_out(db: Session, artist: Artist, cfg: CollectionSettings) -> dict[str, Any]:
    refs = artist_refs(db, artist)
    groups = or_(ReleaseGroup.artist_id == artist.id, *( [ReleaseGroup.musicbrainz_artist_id == artist.musicbrainz_id]
                                                        if artist.musicbrainz_id else []))  # fmt: skip
    count = db.scalar(select(func.count()).select_from(ReleaseGroup).where(groups)) or 0
    upcoming_count = db.scalar(select(func.count()).select_from(ReleaseGroup).where(
        groups, ReleaseGroup.first_release_date > date.today().isoformat())) or 0  # fmt: skip
    fetched = [r.fetched_at for r in refs if r.fetched_at is not None]
    return {
        "identities": [{"provider": r.provider, "external_id": r.external_id, "state": r.state,
                        "fetched_at": r.fetched_at.isoformat() if r.fetched_at else None,
                        "next_refresh_at": r.next_refresh_at.isoformat() if r.next_refresh_at else None,
                        "last_error": r.last_error, "failures": r.failures} for r in refs],
        "refreshed_at": max(fetched).isoformat() if fetched else None,
        "release_groups": int(count), "upcoming": int(upcoming_count),
        "can_refresh": bool(cfg.enabled and (refs or artist.musicbrainz_id is not None)),
    }  # fmt: skip


# --- artist monitoring -------------------------------------------------------------------------------------------


def _artist(db: Session, artist_id: uuid.UUID) -> Artist:
    artist = db.get(Artist, artist_id)
    if artist is None:
        raise NotFound("Artist not found.")
    return artist


def find_follow(db: Session, user_id: uuid.UUID, artist: Artist) -> FollowedArtist | None:
    from sonara.services.library.text import fold

    same = [FollowedArtist.artist_id == artist.id]
    if artist.musicbrainz_id is not None:
        same.append(FollowedArtist.musicbrainz_artist_id == artist.musicbrainz_id)
    else:  # names identify only artists without a MusicBrainz id (WC29)
        same.append(FollowedArtist.artist_id.is_(None) & FollowedArtist.musicbrainz_artist_id.is_(None)
                    & (FollowedArtist.name_key == fold(artist.name)[:300]))  # fmt: skip
    return db.scalar(select(FollowedArtist).where(FollowedArtist.user_id == user_id, or_(*same))
                     .order_by(FollowedArtist.artist_id.is_(None)).limit(1))  # fmt: skip


def _store(follow: FollowedArtist, eff: dict[str, Setting]) -> None:
    follow.monitoring = str(eff["mode"].value)
    follow.release_types = [str(v) for v in eff["release_types"].value]
    follow.monitor_existing = bool(eff["existing"].value)
    follow.monitor_future = bool(eff["future"].value)
    follow.monitor_alternatives = bool(eff["alternatives"].value)
    follow.monitor_videos = bool(eff["videos"].value)
    follow.acquisition_mode = str(eff["acquisition_mode"].value)
    follow.notify = bool(eff["notify"].value)


def _profile_brief(db: Session, profile_id: uuid.UUID | None) -> dict[str, Any] | None:
    profile = db.get(CollectionProfile, profile_id) if profile_id else None
    if profile is None:
        return None
    return {"id": str(profile.id), "name": profile.name, "official_key": profile.official_key,
            "needs_review": profile.needs_review}  # fmt: skip


def artist_monitoring(db: Session, user: User, artist_id: uuid.UUID) -> dict[str, Any]:
    """``GET /artists/{id}/monitoring``: the user's follow and monitoring of a library artist, the effective settings
    and the source of each (``server``, ``library``, ``profile``, ``artist``, ``mode``)."""
    cfg = settings(db)
    artist = _artist(db, artist_id)
    follow = find_follow(db, user.id, artist)
    monitored = follow is not None and follow.monitoring != "disabled"
    eff = effective_for_follow(db, user, follow, cfg=cfg)
    collection = (
        db.get(Collection, follow.collection_id) if follow is not None and follow.collection_id else None
    )
    return {
        "artist_id": str(artist.id), "name": artist.name,
        "followed": follow is not None and follow.followed,
        "followed_artist_id": str(follow.id) if follow is not None else None,
        "monitored": monitored, "paused": bool(monitored and follow is not None and follow.monitoring_paused_at),
        "paused_reason": follow.monitoring_paused_reason if monitored and follow is not None else None,
        "monitoring_started_at": follow.monitoring_started_at.isoformat()
        if follow is not None and follow.monitoring_started_at and monitored else None,
        "collection_id": str(collection.id) if collection is not None else None,
        "profile": _profile_brief(db, follow.profile_id if follow is not None else None),
        "settings": settings_out(eff),
        "overrides": {k: v for k, v in ((follow.overrides or {}) if follow is not None else {}).items() if k in KEYS},
        "catalog": _catalog_out(db, artist, cfg),
        "server": {"monitoring_enabled": cfg.monitoring_enabled,
                   "max_monitored_artists_per_user": cfg.max_monitored_artists_per_user,
                   "monitored_artists": len(monitored_artist_ids(db, user.id))},
    }  # fmt: skip


def held(follow: FollowedArtist) -> bool:
    """Whether a follow's monitoring is paused by the person or waits for a migration's review (its artist
    collection stays paused too); a ``cap`` pause is the refresh pass's business."""
    return follow.monitoring_paused_at is not None and follow.monitoring_paused_reason in KEPT_PAUSES


def _sync_collection(db: Session, user: User, follow: FollowedArtist, artist: Artist, eff: dict[str, Setting], *,
                     origin: str, paused: bool = False) -> Collection | None:  # fmt: skip
    """The artist collection that holds this monitoring's requirements, created, restored or updated to match (none
    for ``selected``: releases are monitored one by one). ``paused``: the monitoring is paused, so is its collection
    (a new one is created paused)."""
    from sonara.services.collections import service

    mode = str(eff["mode"].value)
    collection = db.get(Collection, follow.collection_id) if follow.collection_id else None
    if collection is not None and (collection.owner_id != user.id or collection.kind != "artist"):
        collection = None
    if mode == "selected":
        if collection is not None and collection.state != "archived":
            collection.monitoring = "disabled"
            service.archive(db, user, collection)
        return collection
    if collection is None:
        collection = db.scalar(select(Collection).where(
            Collection.owner_id == user.id, Collection.kind == "artist", Collection.artist_id == artist.id,
        ).order_by(Collection.state == "archived", Collection.created_at).limit(1))  # fmt: skip
    types = [str(t) for t in eff["release_types"].value] or ["album"]
    acquisition = str(eff["acquisition_mode"].value)
    if collection is None:
        collection = service.create(db, user, kind="artist", name=artist.name,
                                    definition={"artist_id": str(artist.id), "release_types": types},
                                    profile_id=follow.profile_id, monitoring=mode, acquisition_mode=acquisition,
                                    origin=origin, state="paused" if paused else "active")  # fmt: skip
    else:
        if collection.state == "archived":
            service.restore(db, user, collection)
        definition = {**(collection.definition or {}), "artist_id": str(artist.id), "release_types": types}
        service.update(db, user, collection, "owner", {"definition": definition, "monitoring": mode,
                                                        "acquisition_mode": acquisition,
                                                        "profile_id": follow.profile_id})  # fmt: skip
        if paused and collection.state == "active":
            service.pause(db, user, collection)
    follow.collection_id = collection.id
    return collection


def _decline(db: Session, user_id: uuid.UUID, artist_id: uuid.UUID | None, *, add: bool) -> None:
    """Artists the person stopped monitoring (or unfollowed): automatic enrollment never picks them again."""
    if artist_id is None:
        return
    data = prefs(db, user_id)
    declined = [a for a in data.get("declined") or [] if a != str(artist_id)]
    if add:
        declined = [str(artist_id), *declined][:MAX_DECLINED]
    if declined != (data.get("declined") or []):
        data["declined"] = declined
        save_prefs(db, user_id, data)


def decline(db: Session, user_id: uuid.UUID, artist_id: uuid.UUID | None) -> None:
    """Remember that the person doesn't want this artist monitored automatically (they unfollowed it)."""
    _decline(db, user_id, artist_id, add=True)


def declined(db: Session, user_id: uuid.UUID) -> set[str]:
    return {str(a) for a in prefs(db, user_id).get("declined") or []}


def monitor_artist(db: Session, user: User, artist_id: uuid.UUID, settings: dict[str, Any], *,
                   origin: str = "user", actor_id: uuid.UUID | bool | None = False,
                   follow: bool = True, paused: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``POST /artists/{id}/monitor``: follow (if needed) and monitor with ``settings`` (``mode``, ``profile_id``,
    ``release_types``, ``existing``, ``future``, ``alternatives``, ``videos``, ``acquisition_mode``). Emits
    ``artist.monitoring_enabled``. ``origin`` ``enrollment`` / ``flow`` marks automatic monitoring (``actor_id``
    None: Sonara did it). ``follow`` False (Watch, enrollment) monitors without following: a new row has
    ``followed`` false, an existing follow stays as it is. ``paused`` (a pause reason, ``imported`` for Sonara
    Migration) creates or keeps the monitoring paused with that reason: nothing is refreshed until it's resumed."""
    from sonara.services.external_discovery import following

    cfg = require_enabled(db)
    _require_monitoring(cfg)
    artist = _artist(db, artist_id)
    values = dict(settings)
    profile_given = "profile_id" in values
    raw_profile = values.pop("profile_id", None)
    given = {k: v for k, v in clean_overrides(values).items() if v is not None}
    profile = usable_profile(db, user, raw_profile) if raw_profile else None
    row = find_follow(db, user.id, artist)
    if row is None:
        row = (
            following.follow(db, user, artist_id=artist.id)
            if follow
            else following.monitor_row(db, user, artist_id=artist.id)
        )
    elif follow and not row.followed:
        row = following.follow(db, user, artist_id=artist.id)
    return _monitor_row(db, user, row, artist, given, profile, profile_given=profile_given, origin=origin,
                        actor_id=actor_id, cfg=cfg, paused=paused)  # fmt: skip


def _monitor_row(db: Session, user: User, follow: FollowedArtist, artist: Artist | None, given: dict[str, Any],
                 profile: CollectionProfile | None, *, profile_given: bool, origin: str,
                 actor_id: uuid.UUID | bool | None, cfg: CollectionSettings,
                 paused: str | None = None) -> dict[str, Any]:  # fmt: skip
    if artist is not None and follow.artist_id is None:
        follow.artist_id = artist.id
    if artist is not None and follow.musicbrainz_artist_id is None and artist.musicbrainz_id is not None:
        clash = db.scalar(select(FollowedArtist.id).where(FollowedArtist.user_id == user.id,
                                                          FollowedArtist.musicbrainz_artist_id == artist.musicbrainz_id))  # fmt: skip
        if clash is None:
            follow.musicbrainz_artist_id = (
                artist.musicbrainz_id
            )  # the identity outlives the library row (WC6)
    was = follow.monitoring != "disabled"
    previous_profile = follow.profile_id
    merged = {**{k: v for k, v in (follow.overrides or {}).items() if k in KEYS}, **given}
    if profile_given:
        follow.profile_id = profile.id if profile is not None else None
    eff = effective_for_follow(db, user, follow, overrides=merged, profile_id=follow.profile_id, cfg=cfg)
    if not was:
        _check_artist_room(db, user.id, cfg, follow.artist_id, follow_id=follow.id)
    follow.overrides = merged
    _store(follow, eff)
    if not was:
        follow.monitoring_started_at = utcnow()
    if paused is not None:  # asked paused (a migration's import): never "create, then pause" (MX4)
        if follow.monitoring_paused_at is None:
            follow.monitoring_paused_at = utcnow()
        follow.monitoring_paused_reason = paused
    elif origin == "user" or follow.monitoring_paused_reason not in KEPT_PAUSES:
        follow.monitoring_paused_at, follow.monitoring_paused_reason = None, None
    is_paused = follow.monitoring_paused_at is not None
    db.flush()
    collection = (
        _sync_collection(db, user, follow, artist, eff, origin=origin, paused=is_paused)
        if artist is not None
        else None
    )
    ensure_follow_refs(db, follow, due=not is_paused)
    _decline(db, user.id, follow.artist_id, add=False)
    actor: uuid.UUID | None = user.id if actor_id is False or actor_id is True else actor_id
    name = artist.name if artist is not None else follow.name
    ident = str(follow.artist_id) if follow.artist_id else None
    if not was:
        history.record(db, collection, "artist_monitored", actor_id=actor, user_id=user.id,
                       details={"artist_id": ident, "artist": name, "mode": follow.monitoring, "origin": origin,
                                **({"musicbrainz_artist_id": str(follow.musicbrainz_artist_id)}
                                   if follow.musicbrainz_artist_id else {})})  # fmt: skip
        events.emit(db, "artist.monitoring_enabled", collection, {
            "artist_id": ident, "name": name, "mode": follow.monitoring, "followed_artist_id": str(follow.id),
            "profile_id": str(follow.profile_id) if follow.profile_id else None}, user_id=user.id)  # fmt: skip
        _smart_changed(db, user.id)
    elif previous_profile != follow.profile_id:
        history.record(db, collection, "profile_changed", actor_id=actor, user_id=user.id,
                       details={"artist_id": ident, "profile_id": str(follow.profile_id) if follow.profile_id
                                else None})  # fmt: skip
    events.publish_to(db, [user.id], "collection.monitoring_changed",
                      {"artist_id": ident, "monitored": True, "mode": follow.monitoring})  # fmt: skip
    db.flush()
    if artist is None:
        return {"followed_artist_id": str(follow.id), "monitored": True, "mode": follow.monitoring}
    return artist_monitoring(db, user, artist.id)


def monitor_follow(db: Session, user: User, follow: FollowedArtist, settings: dict[str, Any], *,
                   origin: str = "user", actor_id: uuid.UUID | bool | None = False,
                   paused: str | None = None) -> dict[str, Any]:  # fmt: skip
    """Monitor (or change the monitoring of) one of the person's rows, library artist or not (Watch's routes and
    enrollment by catalog identity). Same checks and events as :func:`monitor_artist`."""
    cfg = require_enabled(db)
    _require_monitoring(cfg)
    if follow.user_id != user.id:
        raise NotFound("You don't follow or monitor this artist.")
    values = dict(settings)
    profile_given = "profile_id" in values
    raw_profile = values.pop("profile_id", None)
    given = {k: v for k, v in clean_overrides(values).items() if v is not None}
    profile = usable_profile(db, user, raw_profile) if raw_profile else None
    artist = db.get(Artist, follow.artist_id) if follow.artist_id else None
    return _monitor_row(db, user, follow, artist, given, profile, profile_given=profile_given, origin=origin,
                        actor_id=actor_id, cfg=cfg, paused=paused)  # fmt: skip


def update_artist(db: Session, user: User, artist_id: uuid.UUID, settings: dict[str, Any]) -> dict[str, Any]:
    """``PATCH /artists/{id}/monitoring``: change some monitoring settings (``null`` = inherit again)."""
    require_enabled(db)
    artist = _artist(db, artist_id)
    follow = find_follow(db, user.id, artist)
    if follow is None or follow.monitoring == "disabled":
        raise Conflict("Monitor this artist first.", details={"reason": "not_monitored"})
    if settings.get("mode") == "disabled":
        unmonitor_artist(db, user, artist_id)
        return artist_monitoring(db, user, artist_id)
    update_follow(db, user, follow, settings)
    return artist_monitoring(db, user, artist.id)


def update_follow(db: Session, user: User, follow: FollowedArtist, settings: dict[str, Any]) -> None:
    """Change some monitoring settings of a monitored row, library artist or not (``null`` = inherit again; ``mode``
    ``disabled`` stops monitoring, the follow stays). A pause stays as it is."""
    cfg = require_enabled(db)
    if follow.user_id != user.id:
        raise NotFound("You don't follow or monitor this artist.")
    if follow.monitoring == "disabled":
        raise Conflict("Monitor this artist first.", details={"reason": "not_monitored"})
    values = dict(settings)
    if values.get("mode") == "disabled":
        stop(db, user, follow, actor_id=user.id)
        return
    _require_monitoring(cfg)
    profile_given = "profile_id" in values
    raw_profile = values.pop("profile_id", None)
    changes = clean_overrides(values)
    merged = {k: v for k, v in (follow.overrides or {}).items() if k in KEYS}
    for key, value in changes.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = value
    previous_profile = follow.profile_id
    if profile_given:
        follow.profile_id = usable_profile(db, user, raw_profile).id if raw_profile else None
    eff = effective_for_follow(db, user, follow, overrides=merged, profile_id=follow.profile_id, cfg=cfg)
    follow.overrides = merged
    _store(follow, eff)
    db.flush()
    artist = db.get(Artist, follow.artist_id) if follow.artist_id else None
    collection = (
        _sync_collection(db, user, follow, artist, eff, origin="user", paused=held(follow))
        if artist is not None
        else None
    )
    ident = str(follow.artist_id) if follow.artist_id else None
    if previous_profile != follow.profile_id:
        history.record(db, collection, "profile_changed", actor_id=user.id, user_id=user.id,
                       details={"artist_id": ident, "profile_id": str(follow.profile_id) if follow.profile_id
                                else None})  # fmt: skip
    events.publish_to(db, [user.id], "collection.monitoring_changed",
                      {"artist_id": ident, "monitored": True, "mode": follow.monitoring})  # fmt: skip
    db.flush()


def stop(db: Session, user: User, follow: FollowedArtist, *, actor_id: uuid.UUID | None,
         reason: str = "unmonitored") -> None:  # fmt: skip
    """Monitoring back to ``disabled``: the artist collection is archived (requirements and music stay), the follow
    stays, ``artist.monitoring_disabled`` is emitted and enrollment won't pick the artist again."""
    from sonara.services.collections import service

    if follow.monitoring == "disabled":
        return
    previous = follow.monitoring
    follow.monitoring, follow.monitoring_started_at, follow.monitoring_paused_at = "disabled", None, None
    follow.monitoring_paused_reason = None
    collection = db.get(Collection, follow.collection_id) if follow.collection_id else None
    if collection is not None and collection.owner_id == user.id and collection.state != "archived":
        collection.monitoring = "disabled"
        service.archive(db, user, collection)
    artist = db.get(Artist, follow.artist_id) if follow.artist_id else None
    history.record(db, collection, "artist_unmonitored", actor_id=actor_id, user_id=user.id,
                   details={"artist_id": str(follow.artist_id) if follow.artist_id else None, "artist": follow.name,
                            "previous_mode": previous, "reason": reason})  # fmt: skip
    events.emit(db, "artist.monitoring_disabled", collection, {
        "artist_id": str(follow.artist_id) if follow.artist_id else None, "name": artist.name if artist else follow.name,
        "followed_artist_id": str(follow.id), "previous_mode": previous}, user_id=user.id)  # fmt: skip
    events.publish_to(db, [user.id], "collection.monitoring_changed",
                      {"artist_id": str(follow.artist_id) if follow.artist_id else None, "monitored": False,
                       "mode": "disabled"})  # fmt: skip
    _decline(db, user.id, follow.artist_id, add=True)
    _smart_changed(db, user.id)
    db.flush()


def _smart_changed(db: Session, user_id: uuid.UUID) -> None:
    """The person's smart playlists may filter on "Artist you monitor" (Phase 37, Watch): refresh them."""
    from sonara.services.discovery import smart

    smart.mark_dirty(db, owner_id=user_id)


def unmonitor_artist(db: Session, user: User, artist_id: uuid.UUID) -> None:
    """``DELETE /artists/{id}/monitor``: monitoring back to ``disabled`` (the follow stays; a row that was only
    monitored goes). Emits ``artist.monitoring_disabled``; nothing acquired is removed."""
    artist = _artist(db, artist_id)
    follow = find_follow(db, user.id, artist)
    if follow is None or follow.monitoring == "disabled":
        return
    stop(db, user, follow, actor_id=user.id)
    release_row(db, follow)


def _refs_by_artist(
    db: Session, artist_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[ExternalCatalogReference]]:
    out: dict[uuid.UUID, list[ExternalCatalogReference]] = {}
    if not artist_ids:
        return out
    for ref in db.scalars(select(ExternalCatalogReference).where(ExternalCatalogReference.kind == "artist",
                                                                 ExternalCatalogReference.artist_id.in_(artist_ids))):  # fmt: skip
        if ref.artist_id is not None:
            out.setdefault(ref.artist_id, []).append(ref)
    return out


def catalog_state(refs: list[ExternalCatalogReference]) -> str:
    if not refs:
        return "none"
    if any(r.state == "ok" or r.fetched_at is not None for r in refs):
        return "ok"
    if any(r.state in ("error", "not_found") for r in refs):
        return "error"
    return "pending"


def monitored_artists(db: Session, user: User, *, limit: int = 50,
                      cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /me/monitored-artists``: the user's monitored artists with their effective mode and last refresh."""
    from sonara.schemas.library import artwork_url
    from sonara.services.collections.service import completion

    stmt = select(FollowedArtist).where(
        FollowedArtist.user_id == user.id, FollowedArtist.monitoring != "disabled"
    )
    if cursor:
        key, ident = decode_cursor(cursor, 2)
        try:
            stmt = stmt.where(tuple_(FollowedArtist.name_key, FollowedArtist.id) > tuple_(literal(str(key)),
                                                                                       literal(uuid.UUID(str(ident)))))  # fmt: skip
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = list(db.scalars(stmt.order_by(FollowedArtist.name_key, FollowedArtist.id).limit(limit + 1)))
    nxt = encode_cursor([rows[limit - 1].name_key, str(rows[limit - 1].id)]) if len(rows) > limit else None
    rows = rows[:limit]
    refs = _refs_by_artist(db, [r.artist_id for r in rows if r.artist_id])
    items = []
    for row in rows:
        artist = db.get(Artist, row.artist_id) if row.artist_id else None
        collection = db.get(Collection, row.collection_id) if row.collection_id else None
        mine = refs.get(row.artist_id, []) if row.artist_id else []
        fetched = [r.fetched_at for r in mine if r.fetched_at]
        due = [r.next_refresh_at for r in mine if r.next_refresh_at]
        items.append({
            "followed_artist_id": str(row.id), "artist_id": str(row.artist_id) if row.artist_id else None,
            "name": artist.name if artist else row.name,
            "artwork_url": artwork_url(artist.artwork_id) if artist and artist.artwork_id else row.artwork_url,
            "mode": row.monitoring, "acquisition_mode": row.acquisition_mode, "release_types": list(row.release_types),
            "existing": row.monitor_existing, "future": row.monitor_future, "alternatives": row.monitor_alternatives,
            "videos": row.monitor_videos, "notify": row.notify, "profile": _profile_brief(db, row.profile_id),
            "collection_id": str(collection.id) if collection else None,
            "completion": completion(collection) if collection else None,
            "eligible": collection.eligible_count if collection else 0,
            "satisfied": collection.satisfied_count if collection else 0,
            "monitoring_started_at": row.monitoring_started_at.isoformat() if row.monitoring_started_at else None,
            "paused": row.monitoring_paused_at is not None,
            "refreshed_at": max(fetched).isoformat() if fetched else None,
            "next_refresh_at": min(due).isoformat() if due else None,
            "catalog_state": catalog_state(mine),
        })  # fmt: skip
    return items, nxt


# --- release monitoring ------------------------------------------------------------------------------------------


def _album(db: Session, album_id: uuid.UUID) -> Album:
    album = db.get(Album, album_id)
    if album is None:
        raise NotFound("Album not found.")
    return album


def album_group(db: Session, album: Album) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """The owned album's release group and its own edition, from stored catalog rows (never a provider)."""
    from sonara.services.collections import catalog
    from sonara.services.collections.base import NotSupported

    edition: ReleaseEdition | None
    try:
        edition = catalog.link_album(db, album)
    except NotSupported:
        edition = db.scalar(select(ReleaseEdition).where(ReleaseEdition.album_id == album.id).limit(1))
    group_id = (
        edition.release_group_id
        if edition is not None and edition.release_group_id
        else album.release_group_id
    )
    if group_id is None and album.musicbrainz_release_group_id is not None:
        group_id = db.scalar(select(ReleaseGroup.id).where(
            ReleaseGroup.musicbrainz_release_group_id == album.musicbrainz_release_group_id).limit(1))  # fmt: skip
    edition_id = (
        edition.id
        if edition is not None and (group_id is None or edition.release_group_id == group_id)
        else None
    )
    return group_id, edition_id


def _release_collection(
    db: Session, user: User, album: Album, group_id: uuid.UUID | None
) -> Collection | None:
    clause: Any = (Collection.kind == "release") & (Collection.album_id == album.id)
    if group_id is not None:
        clause = or_(clause, (Collection.kind == "release_group") & (Collection.release_group_id == group_id))
    return db.scalar(select(Collection).where(Collection.owner_id == user.id, clause)
                     .order_by(Collection.state == "archived", Collection.kind != "release_group",
                               Collection.created_at).limit(1))  # fmt: skip


def monitor_release(db: Session, user: User, album_id: uuid.UUID, settings: dict[str, Any]) -> Collection:
    """``POST /albums/{id}/monitor``: a ``release_group`` collection for the album's release group, with the
    preferred edition (``settings``: ``preferred_edition_id``, ``mode``, ``acquisition_mode``, ``profile_id``); a
    ``release`` collection of the album when no release group is known yet."""
    from sonara.services.collections import service

    cfg = require_enabled(db)
    _require_monitoring(cfg)
    album = _album(db, album_id)
    mode = settings.get("mode")
    if mode is None:  # keep how an existing monitoring works; a new one monitors this release
        group_id, _ = album_group(db, album)
        current = _release_collection(db, user, album, group_id)
        mode = current.monitoring if current is not None and current.monitoring != "disabled" else "selected"
    if mode not in RELEASE_MODES:
        raise ValidationFailed({"mode": [f"one of {', '.join(RELEASE_MODES)}"]})
    profile_given = "profile_id" in settings
    profile = usable_profile(db, user, settings["profile_id"]) if settings.get("profile_id") else None
    group_id, edition_id = album_group(db, album)
    preferred = settings.get("preferred_edition_id") or edition_id
    if group_id is not None:
        definition: dict[str, Any] = {"release_group_id": str(group_id)}
        if preferred:
            definition["preferred_edition_id"] = str(preferred)
        kind = "release_group"
    else:
        if settings.get("preferred_edition_id"):
            raise ValidationFailed({"preferred_edition_id": ["no release group is known for this album yet"]})
        definition = {"album_id": str(album.id), **({"edition_id": str(edition_id)} if edition_id else {})}
        kind = "release"
    existing = _release_collection(db, user, album, group_id)
    if existing is not None and existing.kind != kind:
        existing = None
    fields: dict[str, Any] = {"monitoring": mode}
    if settings.get("acquisition_mode") is not None:
        fields["acquisition_mode"] = settings["acquisition_mode"]
    if profile_given:
        fields["profile_id"] = profile.id if profile is not None else None
    if existing is None:
        draft = Collection(kind=kind, owner_id=user.id, monitoring="disabled", acquisition_mode="disabled")
        eff = effective_for_collection(db, draft, cfg=cfg) if "acquisition_mode" not in fields else None
        acquisition = fields.get("acquisition_mode") or (
            str(eff["acquisition_mode"].value) if eff else "disabled"
        )
        collection = service.create(db, user, kind=kind, name=album.title, definition=definition,
                                    profile_id=fields.get("profile_id"), monitoring=mode,
                                    acquisition_mode=acquisition)  # fmt: skip
    else:
        collection = existing
        if collection.state == "archived":
            service.restore(db, user, collection)
        if collection.definition != {**collection.definition, **definition}:
            fields["definition"] = {**collection.definition, **definition}
        service.update(db, user, collection, "owner", fields)
    if collection.release_group_id is not None:
        ensure_group_refs(db, collection.release_group_id)
    events.publish_to(db, [user.id], "collection.monitoring_changed",
                      {"album_id": str(album.id), "collection_id": str(collection.id), "monitored": True,
                       "mode": collection.monitoring})  # fmt: skip
    db.flush()
    return collection


def unmonitor_release(db: Session, user: User, album_id: uuid.UUID) -> None:
    """``DELETE /albums/{id}/monitor``: stop monitoring the album's release group (the collection is archived)."""
    from sonara.services.collections import service

    album = _album(db, album_id)
    group_id, _ = album_group(db, album)
    collection = _release_collection(db, user, album, group_id)
    if collection is None or (collection.monitoring == "disabled" and collection.state == "archived"):
        raise NotFound("You don't monitor this album.")
    collection.monitoring = "disabled"
    if collection.state != "archived":
        service.archive(db, user, collection)
    events.publish_to(db, [user.id], "collection.monitoring_changed",
                      {"album_id": str(album.id), "collection_id": str(collection.id), "monitored": False,
                       "mode": "disabled"})  # fmt: skip
    db.flush()


def group_collection(db: Session, user: User, group_id: uuid.UUID) -> Collection | None:
    """The person's ``release_group`` collection for a release group (current before archived)."""
    return db.scalar(select(Collection).where(
        Collection.owner_id == user.id, Collection.kind == "release_group", Collection.release_group_id == group_id,
    ).order_by(Collection.state == "archived", Collection.created_at).limit(1))  # fmt: skip


def monitor_release_group(
    db: Session,
    user: User,
    group_id: uuid.UUID,
    settings: dict[str, Any],
    *,
    paused: bool = False,
    origin: str = "user",
) -> Collection:
    """Sonara Watch's ``POST /watch/releases/{id}/monitor``: monitor any release group, owned or not, as a
    ``release_group`` collection (``settings``: ``preferred_edition_id`` (one of its editions), ``mode``,
    ``acquisition_mode``, ``profile_id``). Within ``max_monitored_releases_per_user``. ``paused`` (Sonara Migration's
    imported release monitors) creates the collection paused, or pauses the existing one; ``origin`` marks who
    made a new one."""
    from sonara.services.collections import service
    from sonara.services.watch import releases

    cfg = require_enabled(db)
    _require_monitoring(cfg)
    group = releases.visible_group(db, user, group_id)  # 404 when the person's restrictions hide it
    existing = group_collection(db, user, group.id)
    mode = settings.get("mode") or (
        existing.monitoring if existing is not None and existing.monitoring != "disabled" else "selected"
    )
    if mode not in RELEASE_MODES:
        raise ValidationFailed({"mode": [f"one of {', '.join(RELEASE_MODES)}"]})
    preferred = settings.get("preferred_edition_id")
    if preferred is not None:
        edition = db.get(ReleaseEdition, preferred)
        if edition is None or edition.release_group_id != group.id:
            raise ValidationFailed({"preferred_edition_id": ["an edition of this release"]})
    profile = usable_profile(db, user, settings["profile_id"]) if settings.get("profile_id") else None
    definition: dict[str, Any] = {"release_group_id": str(group.id)}
    if preferred:
        definition["preferred_edition_id"] = str(preferred)
    fields: dict[str, Any] = {"monitoring": mode}
    if settings.get("acquisition_mode") is not None:
        fields["acquisition_mode"] = settings["acquisition_mode"]
    if "profile_id" in settings:
        fields["profile_id"] = profile.id if profile is not None else None
    if existing is None:
        draft = Collection(
            kind="release_group", owner_id=user.id, monitoring="disabled", acquisition_mode="disabled"
        )
        acquisition = fields.get("acquisition_mode") or str(
            effective_for_collection(db, draft, cfg=cfg)["acquisition_mode"].value)  # fmt: skip
        collection = service.create(db, user, kind="release_group", name=group.title, definition=definition,
                                    profile_id=fields.get("profile_id"), monitoring=mode,
                                    acquisition_mode=acquisition, origin=origin,
                                    state="paused" if paused else "active")  # fmt: skip
    else:
        collection = existing
        if collection.state == "archived":
            service.restore(db, user, collection)
        if collection.definition != {**collection.definition, **definition}:
            fields["definition"] = {**collection.definition, **definition}
        service.update(db, user, collection, "owner", fields)
        if paused and collection.state == "active":
            service.pause(db, user, collection)
    ensure_group_refs(db, group.id)
    events.publish_to(db, [user.id], "collection.monitoring_changed",
                      {"release_group_id": str(group.id), "collection_id": str(collection.id), "monitored": True,
                       "mode": collection.monitoring})  # fmt: skip
    db.flush()
    return collection


def monitored_group_collection(db: Session, user: User, group_id: uuid.UUID) -> Collection:
    """The person's current monitoring of a release group (NotFound when they don't monitor it)."""
    collection = group_collection(db, user, group_id)
    if collection is None or collection.monitoring == "disabled" or collection.state == "archived":
        raise NotFound("You don't monitor this release.")
    return collection


def unmonitor_release_group(db: Session, user: User, group_id: uuid.UUID) -> None:
    """Stop monitoring a release group (its collection is archived; nothing acquired is removed)."""
    from sonara.services.collections import service

    collection = monitored_group_collection(db, user, group_id)
    collection.monitoring = "disabled"
    service.archive(db, user, collection)
    events.publish_to(db, [user.id], "collection.monitoring_changed",
                      {"release_group_id": str(group_id), "collection_id": str(collection.id), "monitored": False,
                       "mode": "disabled"})  # fmt: skip
    db.flush()


def release_monitoring(db: Session, user: User, album_id: uuid.UUID) -> dict[str, Any]:
    """``GET /albums/{id}/monitoring``: whether the person monitors the album's release, and its settings."""
    cfg = settings(db)
    album = _album(db, album_id)
    group = db.scalar(
        select(ReleaseEdition.release_group_id).where(ReleaseEdition.album_id == album.id).limit(1)
    )
    group_id = group or album.release_group_id
    collection = _release_collection(db, user, album, group_id)
    monitored = (
        collection is not None and collection.monitoring != "disabled" and collection.state != "archived"
    )
    draft = collection if collection is not None else Collection(kind="release_group", owner_id=user.id,
                                                                 monitoring="disabled", acquisition_mode="disabled")  # fmt: skip
    eff = effective_for_collection(db, draft, cfg=cfg)
    if collection is None or not monitored:
        eff["mode"] = Setting("selected", "release")
    return {
        "album_id": str(album.id), "title": album.title, "monitored": monitored,
        "collection_id": str(collection.id) if collection is not None else None,
        "kind": collection.kind if collection is not None else None,
        "release_group_id": str(group_id) if group_id else None,
        "preferred_edition_id": str(collection.edition_id) if collection is not None and collection.edition_id else None,
        "mode": collection.monitoring if monitored and collection is not None else None,
        "acquisition_mode": collection.acquisition_mode if collection is not None else None,
        "profile_id": str(collection.profile_id) if collection is not None and collection.profile_id else None,
        "state": collection.state if collection is not None else None,
        "settings": settings_out(eff, ("mode", "acquisition_mode", "alternatives", "videos", "notify",
                                       "refresh_interval_hours")),
        "server": {"monitoring_enabled": cfg.monitoring_enabled,
                   "max_monitored_releases_per_user": cfg.max_monitored_releases_per_user,
                   "monitored_releases": monitored_release_count(db, user.id)},
    }  # fmt: skip


def monitored_releases(db: Session, user: User, *, limit: int = 50,
                       cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /me/monitored-releases``: the person's monitored releases (collections of kind ``release_group`` and
    ``release``), by name."""
    from sonara.services.collections.service import completion

    stmt = select(Collection).where(Collection.owner_id == user.id, Collection.kind.in_(RELEASE_KINDS),
                                    Collection.monitoring != "disabled", Collection.state != "archived")  # fmt: skip
    if cursor:
        key, ident = decode_cursor(cursor, 2)
        try:
            stmt = stmt.where(tuple_(func.lower(Collection.name), Collection.id) > tuple_(literal(str(key)),
                                                                                        literal(uuid.UUID(str(ident)))))  # fmt: skip
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = list(db.scalars(stmt.order_by(func.lower(Collection.name), Collection.id).limit(limit + 1)))
    nxt = (
        encode_cursor([rows[limit - 1].name.lower(), str(rows[limit - 1].id)]) if len(rows) > limit else None
    )
    items = []
    for c in rows[:limit]:
        group = db.get(ReleaseGroup, c.release_group_id) if c.release_group_id else None
        album_id = c.album_id
        if album_id is None and c.edition_id is not None:
            edition = db.get(ReleaseEdition, c.edition_id)
            album_id = edition.album_id if edition is not None else None
        if album_id is None and group is not None:
            album_id = db.scalar(select(ReleaseEdition.album_id).where(ReleaseEdition.release_group_id == group.id,
                                                                       ReleaseEdition.album_id.isnot(None)).limit(1))  # fmt: skip
        album = db.get(Album, album_id) if album_id else None
        artist_id = (group.artist_id if group is not None else None) or (
            album.album_artist_id if album else None
        )
        artist = db.get(Artist, artist_id) if artist_id else None
        items.append({
            "collection_id": str(c.id), "name": c.name, "kind": c.kind,
            "album_id": str(album_id) if album_id else None,
            "release_group_id": str(c.release_group_id) if c.release_group_id else None,
            "edition_id": str(c.edition_id) if c.edition_id else None,
            "artist_id": str(artist_id) if artist_id else None,
            "artist_name": artist.name if artist else (group.artist_name if group else None),
            "mode": c.monitoring, "acquisition_mode": c.acquisition_mode, "state": c.state,
            "profile_id": str(c.profile_id) if c.profile_id else None, "completion": completion(c),
            "eligible": c.eligible_count, "satisfied": c.satisfied_count,
            "release_date": group.first_release_date if group is not None else (
                album.release_date.isoformat() if album is not None and album.release_date else None),
            "refreshed_at": c.refreshed_at.isoformat() if c.refreshed_at else None,
        })  # fmt: skip
    return items, nxt


# --- upcoming releases -------------------------------------------------------------------------------------------


def _precision(value: str | None) -> str | None:
    if not value:
        return None
    return {4: "year", 7: "month"}.get(len(value), "day")


def monitored_identity(db: Session, user_id: uuid.UUID) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """Library artists and MusicBrainz artists the person monitors."""
    artist_ids = monitored_artist_ids(db, user_id)
    mbids = {m for m in db.scalars(select(FollowedArtist.musicbrainz_artist_id).where(
        FollowedArtist.user_id == user_id, FollowedArtist.monitoring != "disabled",
        FollowedArtist.musicbrainz_artist_id.isnot(None))) if m}  # fmt: skip
    if artist_ids:
        mbids |= {m for m in db.scalars(select(Artist.musicbrainz_id).where(Artist.id.in_(artist_ids),
                                                                          Artist.musicbrainz_id.isnot(None))) if m}  # fmt: skip
    return artist_ids, mbids


def upcoming(db: Session, user: User, *, limit: int = 50,
             cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /releases/upcoming``: announced releases of the user's monitored artists and releases (placeholders,
    never available recordings), soonest first. Since Phase 37 this is Sonara Watch's upcoming query
    (``watch.calendar.upcoming_page`` with ``monitored``; WX33) in this route's item shape: a date known only to a
    month or year counts while that period isn't over and the release isn't out, after the dated releases of its
    period; cancelled and withdrawn releases and those the person's content restrictions hide are left out."""
    from sonara.services.watch import calendar

    try:
        rows, nxt = calendar.upcoming_page(db, user, filters=calendar.CalendarFilters(monitored=True), limit=limit,
                                           cursor=cursor)  # fmt: skip
    except (ValueError, TypeError) as exc:
        raise BadRequest("Invalid cursor.") from exc
    names = {a.id: a.name for a in db.scalars(select(Artist).where(
        Artist.id.in_({r.group.artist_id for r in rows if r.group.artist_id})))} if rows else {}  # fmt: skip
    items = []
    for row in rows:
        group = row.group
        items.append({
            "release_group_id": str(group.id), "title": group.title,
            "artist_id": str(group.artist_id) if group.artist_id else None,
            "artist_name": names.get(group.artist_id) or group.artist_name,  # type: ignore[arg-type]
            "release_type": group.primary_type, "secondary_types": list(group.secondary_types or []),
            "release_date": group.first_release_date, "date_precision": _precision(group.first_release_date),
            "artwork_url": row.summary.artwork_url, "editions": row.editions, "provider": row.provider,
            "announced": True,
        })  # fmt: skip
    return items, nxt


# --- personal preferences ----------------------------------------------------------------------------------------


class _Defaults(_Overrides):
    pass


class _Enrollment(BaseModel):
    """Automatic enrollment rules (§51.23, extended by Sonara Watch §53.5): ``min_minutes`` (listening duration),
    ``top_artists`` (the person's statistics favourites: their N most played artists), ``followed`` (artists they
    follow), ``recommendations`` (artists they liked or asked more of in Discover). Flow enrolls through its
    "Monitor artist" action. Above ``watch.enrollment_confirm_over`` candidates a run proposes instead (Discovery
    Inbox)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    favorites: bool = False
    min_plays: int | None = Field(default=None, ge=1, le=100_000)
    playlist_ids: list[uuid.UUID] = Field(default_factory=list, max_length=20)
    min_albums: int | None = Field(default=None, ge=2, le=100)
    genres: list[str] = Field(default_factory=list, max_length=20)
    min_minutes: int | None = Field(default=None, ge=1, le=1_000_000)
    top_artists: int | None = Field(default=None, ge=1, le=500)
    followed: bool = False
    recommendations: bool = False
    mode: Mode | None = None
    profile_id: uuid.UUID | None = None

    @field_validator("genres")
    @classmethod
    def _genres(cls, value: list[str]) -> list[str]:
        cleaned = [g.strip()[:100] for g in value if isinstance(g, str) and g.strip()]
        return list(dict.fromkeys(cleaned))


class _PreferencesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    digest_frequency: Literal["instant", "daily", "weekly"] | None = None
    events: dict[str, bool] | None = None
    defaults: _Defaults | None = None
    default_profile_id: uuid.UUID | None = None
    enrollment: _Enrollment | None = None


ENROLLMENT_DEFAULTS: dict[str, Any] = _Enrollment().model_dump(mode="json")


def enrollment_rules(data: dict[str, Any]) -> dict[str, Any]:
    found = data.get("enrollment")
    raw: dict[str, Any] = found if isinstance(found, dict) else {}
    return {**ENROLLMENT_DEFAULTS, **{k: v for k, v in raw.items() if k in ENROLLMENT_DEFAULTS}}


def preferences(db: Session, user: User) -> dict[str, Any]:
    """``GET /me/collection-preferences``: the user's digest frequency, event choices (``digest.PERSON_EVENTS``),
    enrollment rules and default profile."""
    from sonara.services import notifications
    from sonara.services.collections import digest

    cfg = settings(db)
    data = prefs(db, user.id)
    chosen = notifications.chosen_frequency(db, user.id, "collections")
    disabled = set(data.get("events_off") or [])
    found_defaults = data.get("defaults")
    defaults: dict[str, Any] = found_defaults if isinstance(found_defaults, dict) else {}
    collections_count = db.scalar(
        select(func.count()).select_from(Collection).where(Collection.owner_id == user.id)
    )
    return {
        "digest_frequency": chosen,
        "effective_digest_frequency": notifications.frequency(db, user.id, "collections"),
        "events": [{"key": key, "label": label, "enabled": key not in disabled}
                   for key, label in digest.PERSON_EVENTS],
        "defaults": {k: v for k, v in defaults.items() if k in KEYS},
        "default_profile_id": data.get("default_profile_id"),
        "enrollment": enrollment_rules(data),
        "server": {
            "enabled": cfg.enabled, "monitoring_enabled": cfg.monitoring_enabled,
            "enrollment_enabled": cfg.enrollment_enabled, "auto_acquire_enabled": cfg.auto_acquire_enabled,
            "digest_frequency": cfg.digest_frequency, "refresh_interval_hours": cfg.refresh_interval_hours,
            "max_collections_per_user": cfg.max_collections_per_user,
            "max_monitored_artists_per_user": cfg.max_monitored_artists_per_user,
            "max_monitored_releases_per_user": cfg.max_monitored_releases_per_user,
            "max_auto_acquisitions_per_user_day": cfg.max_auto_acquisitions_per_user_day,
            "max_auto_acquisitions_per_user_week": cfg.max_auto_acquisitions_per_user_week,
            "max_storage_gb": cfg.max_storage_gb,
            "monitoring_defaults": cfg.monitoring_defaults.model_dump(),
        },
        "usage": {"collections": int(collections_count or 0),
                  "monitored_artists": len(monitored_artist_ids(db, user.id)),
                  "monitored_releases": monitored_release_count(db, user.id)},
    }  # fmt: skip


def set_preferences(db: Session, user: User, values: dict[str, Any]) -> dict[str, Any]:
    """``PUT /me/collection-preferences`` (only the parts given change)."""
    from sonara.services import notifications
    from sonara.services.collections import digest

    if not isinstance(values, dict):
        raise ValidationFailed({"body": ["an object"]})
    try:
        parsed = _PreferencesIn.model_validate(values)
    except ValidationError as exc:
        raise _fields_error(exc) from exc
    given = parsed.model_fields_set
    data = prefs(db, user.id)
    resolve_again = False
    if "digest_frequency" in given:
        notifications.set_frequency(db, user, "collections", parsed.digest_frequency)
    if "events" in given and parsed.events is not None:
        keys = {k for k, _ in digest.EVENTS}
        unknown = sorted(set(parsed.events) - keys)
        if unknown:
            raise ValidationFailed({"events": [f"unknown events: {', '.join(unknown)}"]})
        off = set(data.get("events_off") or [])
        for key, on in parsed.events.items():
            (off.discard if on else off.add)(key)
        data["events_off"] = sorted(off)
    if "defaults" in given:
        defaults = parsed.defaults.model_dump(exclude_none=True) if parsed.defaults is not None else {}
        data["defaults"] = defaults
        resolve_again = True
    if "default_profile_id" in given:
        if parsed.default_profile_id is not None:
            usable_profile(db, user, parsed.default_profile_id)
        data["default_profile_id"] = str(parsed.default_profile_id) if parsed.default_profile_id else None
        resolve_again = True
    if "enrollment" in given:
        rules = parsed.enrollment or _Enrollment()
        if rules.playlist_ids:
            mine = set(db.scalars(select(Playlist.id).where(Playlist.id.in_(rules.playlist_ids),
                                                            Playlist.owner_id == user.id)))  # fmt: skip
            if mine != set(rules.playlist_ids):
                raise ValidationFailed({"enrollment.playlist_ids": ["choose playlists of yours"]})
        if rules.profile_id is not None:
            usable_profile(db, user, rules.profile_id)
        data["enrollment"] = rules.model_dump(mode="json")
    save_prefs(db, user.id, data)
    if resolve_again:
        reresolve(db, user)
    return preferences(db, user)


def reresolve(db: Session, user: User, *, profile_id: uuid.UUID | None = None) -> int:
    """Re-resolve the person's monitored artists after an inherited level changed (their library defaults, or the
    profile ``profile_id``); keeps their collections in step. Returns how many changed."""
    stmt = select(FollowedArtist).where(
        FollowedArtist.user_id == user.id, FollowedArtist.monitoring != "disabled"
    )
    if profile_id is not None:
        stmt = stmt.where(FollowedArtist.profile_id == profile_id)
    changed = 0
    cfg = settings(db)
    for follow in db.scalars(stmt):
        artist = db.get(Artist, follow.artist_id) if follow.artist_id else None
        eff = effective_for_follow(db, user, follow, cfg=cfg)
        before = (follow.monitoring, list(follow.release_types), follow.monitor_existing, follow.monitor_future,
                  follow.monitor_alternatives, follow.monitor_videos, follow.acquisition_mode, follow.notify)  # fmt: skip
        _store(follow, eff)
        after = (follow.monitoring, list(follow.release_types), follow.monitor_existing, follow.monitor_future,
                 follow.monitor_alternatives, follow.monitor_videos, follow.acquisition_mode, follow.notify)  # fmt: skip
        if before != after and artist is not None and cfg.enabled and cfg.monitoring_enabled:
            _sync_collection(db, user, follow, artist, eff, origin="user")
            changed += 1
    db.flush()
    return changed
