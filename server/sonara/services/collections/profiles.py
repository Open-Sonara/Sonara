"""B2 (monitoring): reusable collection profiles (§51.22). ``collection_profiles.settings`` is validated here and
never holds credentials, storage secrets or server-specific ids (storage location ids and the ids in exclusion lists
are stripped on export). Personal profiles belong to their owner; system profiles (``owner_id`` null,
``collections.manage``) are shared server-wide; the official examples (§53.29's nine — Casual Listener, Release Day
Collector, Flexible Audiophile, Discography Collector, Nightcore Enthusiast, Music Video Collector, Independent Music
Explorer, Minimal Storage Listener, Hybrid Cloud Listener — then Album Collector and Completionist) have an
``official_key`` and are read-only (copy one to edit it: ``services/watch/profiles.copy``). Since Sonara Watch
(Phase 37) a profile is also a monitoring profile: ``actions``, ``reminders``, ``video_policy`` … are resolved with
the rest by ``services/watch/profiles.py``. Imported and template profiles arrive with automatic acquisition off and
``needs_review`` (portable like
Flow's workflows) and can't exceed the server's limits; a profile that needs review can't be applied.
:func:`get_visible` is shared (the core uses it).

Who reads which setting: monitoring (``mode``, ``release_types``, the toggles, ``acquisition_mode``, ``notify``,
``refresh_interval_hours``) and exclusions (``exclusions``, ``preferred_language``, ``include_bonus_tracks``,
``preferred_edition`` when a release is monitored) are applied here and in ``monitoring``/``exclusions``/``refresh``;
``max_acquisitions_per_week``, ``max_storage_gb``, ``min_confidence``, ``versions``,
``max_versions_per_composition`` and ``include_missing_originals`` are for the acquisition and identity parts;
``quality`` for Sonara Quality (``services/quality/collections.py``: compliance and profile-aware acquisition);
``storage`` for Sonara Storage's replication of collections. The Watch keys (``actions``, ``reminders``,
``reminder_offsets``, ``video_policy``, ``video_kinds``, ``collaboration_roles``, ``regions``, ``refresh_priority``,
``playlist_behaviour``, and Watch's notification kinds in ``events``) are read through ``watch.profiles.resolve`` by
Watch's refresh, sources, media and notifications.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, ValidationInfo, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, SonaraError, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Collection, CollectionProfile, FollowedArtist, User
from sonara.services.collections.base import require_enabled, settings
from sonara.services.settings import CollectionSettings

FORMAT = "sonara-collection-profile"
FORMAT_VERSION = 1
MAX_BYTES = 64 * 1024
MAX_PROFILES = 100  # personal profiles per person
PREFERRED_EDITIONS = ("original", "standard", "deluxe", "remastered", "any")

Mode = Literal["manual", "selected", "studio", "existing", "future", "full", "completionist", "custom"]
Acquisition = Literal["disabled", "suggest", "ask", "wishlist", "auto"]
ReleaseWord = Literal["album", "single", "ep", "broadcast", "other", "live", "compilation", "soundtrack", "remix",
                      "dj_mix", "mixtape", "demo", "spokenword", "interview", "audiobook", "audio_drama",
                      "field_recording"]  # fmt: skip


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Quality(_Strict):
    """Which quality the collection wants (Phase 36, §52.29). ``profile_id``: a Sonara Quality profile of this server
    (checked against what the person may use; never exported); ``profile_key``: an official quality profile by key
    (portable: the official collection profiles name theirs). Without either, the legacy keys are judged on their own:
    ``lossless``, ``min_bitrate_kbps`` and ``prefer_verified`` (verified lossless is preferred, other lossless only
    acceptable). ``preserve_masterings`` is accepted from older files and dropped: Sonara never replaces one mastering
    with another automatically (decisions 4), whatever a profile says."""

    profile_id: uuid.UUID | None = None
    profile_key: str | None = None
    lossless: bool | None = None
    min_bitrate_kbps: int | None = Field(default=None, ge=32, le=9999)
    prefer_verified: bool | None = None
    preserve_masterings: bool | None = Field(default=None, exclude=True)

    @field_validator("profile_key")
    @classmethod
    def _official(cls, value: str | None) -> str | None:
        from sonara.services.quality.profiles import OFFICIAL_KEYS

        if value is not None and value not in OFFICIAL_KEYS:
            raise ValueError(f"one of {', '.join(OFFICIAL_KEYS)}")
        return value


class StoragePrefs(_Strict):
    keep_local_original: bool | None = None
    replicate: bool | None = None
    location_id: uuid.UUID | None = None  # this server's storage location: never exported
    prefer_efficient_formats: bool | None = None
    avoid_duplicates: bool | None = None
    cloud_variants: bool | None = None


class ProfileSettings(_Strict):
    mode: Mode | None = None
    release_types: list[ReleaseWord] | None = Field(default=None, min_length=1, max_length=17)
    excluded_release_types: list[ReleaseWord] = Field(default_factory=list, max_length=17)
    existing: bool | None = None
    future: bool | None = None
    alternatives: bool | None = None
    videos: bool | None = None
    versions: list[str] = Field(default_factory=list, max_length=16)
    include_missing_originals: bool | None = None
    max_versions_per_composition: int | None = Field(default=None, ge=1, le=50)
    include_bonus_tracks: bool | None = None
    include_deluxe_editions: bool | None = None
    preferred_edition: Literal["original", "standard", "deluxe", "remastered", "any"] | None = None
    preferred_language: str | None = Field(default=None, pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?$")
    quality: Quality | None = None
    acquisition_mode: Acquisition | None = None
    storage: StoragePrefs | None = None
    max_acquisitions_per_week: int | None = Field(default=None, ge=0, le=50_000)
    max_storage_gb: int | None = Field(default=None, ge=0, le=1_000_000)
    min_confidence: float | None = Field(default=None, ge=0.5, le=1.0)
    refresh_interval_hours: int | None = Field(default=None, ge=6, le=24 * 90)
    notify: bool | None = None
    events: dict[str, bool] = Field(default_factory=dict)
    exclusions: dict[str, Any] | None = None
    # Sonara Watch (Phase 37, §53.28): resolved with the rest by ``services/watch/profiles.py``
    actions: dict[str, Literal["auto", "ask", "wishlist", "notify", "ignore"]] = Field(default_factory=dict)
    reminders: bool | None = None
    reminder_offsets: list[int] | None = Field(default=None, min_length=1, max_length=5)
    video_policy: str | None = None
    video_kinds: list[str] = Field(default_factory=list, max_length=12)
    collaboration_roles: list[str] = Field(default_factory=list, max_length=20)
    regions: list[str] = Field(default_factory=list, max_length=30)
    refresh_priority: int | None = Field(default=None, ge=-100, le=100)
    playlist_behaviour: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("actions")
    @classmethod
    def _actions(cls, value: dict[str, str]) -> dict[str, str]:
        from sonara.services.watch.profiles import ACTION_TYPES

        unknown = sorted(set(value) - set(ACTION_TYPES))
        if unknown:
            raise ValueError(f"unknown discovery types: {', '.join(unknown[:5])}")
        return dict(sorted(value.items()))

    @field_validator("reminder_offsets")
    @classmethod
    def _offsets(cls, value: list[int] | None) -> list[int] | None:
        if value is not None and any(not 0 <= d <= 365 for d in value):
            raise ValueError("each reminder between 0 and 365 days before")
        return sorted(set(value), reverse=True) if value is not None else None

    @field_validator("video_policy")
    @classmethod
    def _video_policy(cls, value: str | None) -> str | None:
        from sonara.services.watch.videos import POLICIES

        if value is not None and value not in POLICIES:
            raise ValueError(f"one of {', '.join(POLICIES)}")
        return value

    @field_validator("video_kinds", "collaboration_roles", "playlist_behaviour")
    @classmethod
    def _vocabulary(cls, value: list[str], info: ValidationInfo) -> list[str]:
        from sonara.services.watch import collaborations, playlists, videos

        allowed = {"video_kinds": videos.KINDS, "collaboration_roles": collaborations.ROLES,
                   "playlist_behaviour": playlists.BEHAVIOURS}[info.field_name or ""]  # fmt: skip
        unknown = [v for v in value if v not in allowed]
        if unknown:
            raise ValueError(f"choose from {', '.join(allowed)}")
        return [v for v in allowed if v in value]

    @field_validator("regions")
    @classmethod
    def _regions(cls, value: list[str]) -> list[str]:
        from sonara.services.watch.preferences import REGION

        out = [str(v).strip().upper() for v in value]
        bad = [v for v in out if not REGION.fullmatch(v)]
        if bad:
            raise ValueError(f"two-letter country codes (ISO 3166-1), not {', '.join(bad[:3])}")
        return list(dict.fromkeys(out))

    @field_validator("release_types", "excluded_release_types")
    @classmethod
    def _types(cls, value: list[str] | None) -> list[str] | None:
        return sorted(set(value)) if value is not None else None

    @field_validator("versions")
    @classmethod
    def _versions(cls, value: list[str]) -> list[str]:
        if any(not isinstance(v, str) or not v or len(v) > 32 for v in value):
            raise ValueError("version type slugs")
        return sorted(set(value))

    @field_validator("events")
    @classmethod
    def _events(cls, value: dict[str, bool]) -> dict[str, bool]:
        from sonara.services.collections.digest import EVENTS
        from sonara.services.watch.preferences import NOTIFY_EVENTS

        unknown = sorted(set(value) - {k for k, _ in EVENTS} - set(NOTIFY_EVENTS))
        if unknown:
            raise ValueError(f"unknown events: {', '.join(unknown)}")
        return value

    @field_validator("exclusions")
    @classmethod
    def _exclusions(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        from sonara.services.collections import exclusions

        return exclusions.clean(value) or None


def _dump(parsed: ProfileSettings) -> dict[str, Any]:
    data = parsed.model_dump(mode="json", exclude_none=True)
    return {k: v for k, v in data.items() if v not in ([], {})}


def _fields_error(exc: ValidationError, prefix: str) -> ValidationFailed:
    fields: dict[str, list[str]] = {}
    for err in exc.errors():
        name = ".".join([prefix, *(str(p) for p in err["loc"])])
        fields.setdefault(name, []).append(str(err["msg"]).removeprefix("Value error, "))
    return ValidationFailed(fields)


# Other names Sonara Watch uses for existing settings (``services/watch/profiles.py`` WATCH_PROFILE_KEYS and the
# decisions' names): accepted on input and stored under the existing key, so a profile never holds both.
ALIASES = {"version_types": "versions", "version_confidence": "min_confidence",
           "max_versions": "max_versions_per_composition", "priority": "refresh_priority",
           "collaborations": "collaboration_roles"}  # fmt: skip


def _canonical(raw: dict[str, Any], prefix: str) -> dict[str, Any]:
    out = {k: v for k, v in raw.items() if k not in ALIASES}
    for alias, key in ALIASES.items():
        if alias not in raw:
            continue
        if key in raw and raw[key] != raw[alias]:
            raise ValidationFailed({f"{prefix}.{alias}": [f"the same setting as {key}; give one of them"]})
        out[key] = raw[alias]
    return out


def validate_settings(raw: Any, *, prefix: str = "settings") -> dict[str, Any]:
    """Checked profile settings (422 with ``settings.<key>`` errors). Watch's names for existing settings
    (:data:`ALIASES`) are stored under the existing key."""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValidationFailed({prefix: ["an object"]})
    if len(json.dumps(raw, default=str).encode("utf-8")) > MAX_BYTES:
        raise ValidationFailed({prefix: [f"at most {MAX_BYTES // 1024} KB"]})
    raw = _canonical(raw, prefix)
    try:
        return _dump(ProfileSettings.model_validate(raw))
    except ValidationError as exc:
        raise _fields_error(exc, prefix) from exc


# --- the server's limits -----------------------------------------------------------------------------------------


def server_limits(cfg: CollectionSettings) -> dict[str, Any]:
    return {"max_acquisitions_per_week": cfg.max_auto_acquisitions_per_user_week,
            "max_storage_gb": cfg.max_storage_gb or None, "min_confidence": cfg.min_match_confidence,
            "refresh_interval_hours": cfg.refresh_interval_hours,
            "max_versions_per_composition": cfg.max_versions_per_composition}  # fmt: skip


def _beyond(cfg: CollectionSettings, data: dict[str, Any]) -> list[tuple[str, Any, str]]:
    """Settings beyond the server's limits: (key, the allowed value, why)."""
    out: list[tuple[str, Any, str]] = []
    if (data.get("max_acquisitions_per_week") or 0) > cfg.max_auto_acquisitions_per_user_week:
        out.append(("max_acquisitions_per_week", cfg.max_auto_acquisitions_per_user_week,
                    f"at most {cfg.max_auto_acquisitions_per_user_week} (the server's weekly limit per person)"))  # fmt: skip
    if cfg.max_storage_gb and (data.get("max_storage_gb") or 0) > cfg.max_storage_gb:
        out.append(
            ("max_storage_gb", cfg.max_storage_gb, f"at most {cfg.max_storage_gb} GB (the server's limit)")
        )
    if data.get("min_confidence") is not None and data["min_confidence"] < cfg.min_match_confidence:
        out.append(("min_confidence", cfg.min_match_confidence,
                    f"at least {cfg.min_match_confidence} (the server's minimum match confidence)"))  # fmt: skip
    if (
        data.get("refresh_interval_hours") is not None
        and data["refresh_interval_hours"] < cfg.refresh_interval_hours
    ):
        out.append(("refresh_interval_hours", cfg.refresh_interval_hours,
                    f"at least {cfg.refresh_interval_hours} hours (the server's refresh interval)"))  # fmt: skip
    if (data.get("max_versions_per_composition") or 0) > cfg.max_versions_per_composition:
        out.append(("max_versions_per_composition", cfg.max_versions_per_composition,
                    f"at most {cfg.max_versions_per_composition} (the server's limit)"))  # fmt: skip
    return out


def _quality_profile_usable(db: Session, user: User, data: dict[str, Any], *, scope: str) -> None:
    """``quality.profile_id`` must name a Sonara Quality profile the profile's users may use: a system one, or (for
    a personal profile) one of the person's own. 422 otherwise."""
    from sonara.models import QualityProfile

    quality = data.get("quality")
    raw = quality.get("profile_id") if isinstance(quality, dict) else None
    if not raw:
        return
    found = db.get(QualityProfile, uuid.UUID(str(raw)))
    if found is None or (found.scope != "system" and (scope == "system" or found.owner_id != user.id)):
        raise ValidationFailed({"settings.quality.profile_id": ["a quality profile you can use"]})


def _within_limits(cfg: CollectionSettings, data: dict[str, Any]) -> None:
    problems = _beyond(cfg, data)
    if problems:
        raise ValidationFailed({f"settings.{key}": [why] for key, _, why in problems})


# --- reading -----------------------------------------------------------------------------------------------------


def get_visible(db: Session, user: User, profile_id: uuid.UUID) -> CollectionProfile:
    """A profile the user may apply: their own, or a system profile. 404 otherwise."""
    profile = db.get(CollectionProfile, profile_id)
    if profile is None or (profile.scope != "system" and profile.owner_id != user.id):
        raise NotFound("Profile not found.")
    return profile


def _editable(user: User, profile: CollectionProfile) -> bool:
    if profile.official_key is not None:
        return False
    if profile.scope == "system":
        return user.has_permission("collections.manage")
    return profile.owner_id == user.id


def _out(db: Session, user: User, profile: CollectionProfile) -> dict[str, Any]:
    artists = db.scalar(select(func.count()).select_from(FollowedArtist).where(
        FollowedArtist.user_id == user.id, FollowedArtist.profile_id == profile.id,
        FollowedArtist.monitoring != "disabled")) or 0  # fmt: skip
    collections = db.scalar(select(func.count()).select_from(Collection).where(
        Collection.owner_id == user.id, Collection.profile_id == profile.id)) or 0  # fmt: skip
    return {
        "id": str(profile.id), "name": profile.name, "description": profile.description, "scope": profile.scope,
        "origin": profile.origin, "official_key": profile.official_key, "official": profile.official_key is not None,
        "needs_review": profile.needs_review,
        "reviewed_at": profile.reviewed_at.isoformat() if profile.reviewed_at else None,
        "editable": _editable(user, profile), "settings": dict(profile.settings or {}),
        "used_by": {"artists": int(artists), "collections": int(collections)},
        "created_at": profile.created_at.isoformat() if profile.created_at else None,
        "updated_at": profile.updated_at.isoformat() if profile.updated_at else None,
    }  # fmt: skip


def list_profiles(db: Session, user: User) -> list[dict[str, Any]]:
    """``GET /collection-profiles``: system profiles (official first) and the user's own."""
    ensure_official(db)
    rows = db.scalars(select(CollectionProfile).where(
        (CollectionProfile.scope == "system") | (CollectionProfile.owner_id == user.id)
    ).order_by(CollectionProfile.official_key.is_(None), CollectionProfile.scope != "system",
               func.lower(CollectionProfile.name), CollectionProfile.id))  # fmt: skip
    order = {key: i for i, key in enumerate(OFFICIAL)}
    found = list(rows)
    found.sort(key=lambda p: (p.official_key is None, order.get(p.official_key or "", 99), p.scope != "system",
                              p.name.lower()))  # fmt: skip
    return [_out(db, user, p) for p in found]


def get(db: Session, user: User, profile_id: uuid.UUID) -> dict[str, Any]:
    """``GET /collection-profiles/{id}``."""
    return _out(db, user, get_visible(db, user, profile_id))


def options(db: Session, user: User) -> dict[str, Any]:
    """``GET /collection-profiles/options``: what the profile editor offers, and the server's limits."""
    from sonara.models import RecordingVersionType
    from sonara.services.collections import exclusions, monitoring
    from sonara.services.collections.definitions import RELEASE_WORDS
    from sonara.services.collections.digest import EVENTS
    from sonara.services.watch import profiles as watch_profiles

    versions = db.execute(select(RecordingVersionType.slug, RecordingVersionType.name)
                          .order_by(RecordingVersionType.position, RecordingVersionType.name))  # fmt: skip
    return {
        "watch": watch_profiles.options(db),
        "modes": [{"mode": m, "label": monitoring.MODE_LABELS[m], "description": monitoring.MODE_DESCRIPTIONS[m]}
                  for m in monitoring.MODES],
        "release_types": list(RELEASE_WORDS), "presets": exclusions.presets_out(),
        "fields": exclusions.field_catalogue(), "events": [{"key": k, "label": label} for k, label in EVENTS],
        "preferred_editions": list(PREFERRED_EDITIONS),
        "versions": [{"slug": slug, "name": name} for slug, name in versions],
        "limits": server_limits(settings(db)),
    }  # fmt: skip


# --- changing ----------------------------------------------------------------------------------------------------


def _owned(db: Session, user: User, profile_id: uuid.UUID) -> CollectionProfile:
    profile = get_visible(db, user, profile_id)
    if profile.official_key is not None:
        raise Forbidden("Official profiles can't be changed. Duplicate one to make it yours.",
                        details={"reason": "official_profile"})  # fmt: skip
    if profile.scope == "system" and not user.has_permission("collections.manage"):
        raise Forbidden("Only collection managers can change profiles for everyone.",
                        details={"missing": ["collections.manage"]})  # fmt: skip
    return profile


def _room(db: Session, user: User) -> None:
    count = db.scalar(
        select(func.count()).select_from(CollectionProfile).where(CollectionProfile.owner_id == user.id)
    )
    if (count or 0) >= MAX_PROFILES:
        raise Conflict(f"You can have at most {MAX_PROFILES} profiles.", details={"limit": "profiles"})


def create(db: Session, user: User, values: dict[str, Any]) -> CollectionProfile:
    """``POST /collection-profiles``: ``{name, description, scope (personal | system), settings}``."""
    cfg = require_enabled(db)
    scope = values.get("scope") or "personal"
    if scope == "system" and not user.has_permission("collections.manage"):
        raise Forbidden("Only collection managers can make profiles for everyone.",
                        details={"missing": ["collections.manage"]})  # fmt: skip
    name = str(values.get("name") or "").strip()[:100]
    if not name:
        raise ValidationFailed({"name": ["enter a name"]})
    data = validate_settings(values.get("settings"))
    _within_limits(cfg, data)
    _quality_profile_usable(db, user, data, scope=scope)
    if scope == "personal":
        _room(db, user)
    profile = CollectionProfile(owner_id=None if scope == "system" else user.id, created_by_id=user.id, scope=scope,
                                name=name, description=(str(values.get("description") or "").strip()[:2000] or None),
                                settings=data, origin="user")  # fmt: skip
    db.add(profile)
    db.flush()
    return profile


def _affected(db: Session, profile_id: uuid.UUID) -> list[User]:
    ids = set(db.scalars(select(FollowedArtist.user_id).where(FollowedArtist.profile_id == profile_id,
                                                              FollowedArtist.monitoring != "disabled")))  # fmt: skip
    return [u for u in (db.get(User, i) for i in ids) if u is not None]


def _rescan(db: Session, profile_id: uuid.UUID) -> None:
    """Collections using the profile check their requirements again (exclusions may have changed)."""
    from sonara.services.collections import requirements
    from sonara.services.collections.base import NotSupported

    for collection in db.scalars(select(Collection).where(Collection.profile_id == profile_id,
                                                          Collection.state == "active").limit(500)):  # fmt: skip
        try:
            requirements.scan(db, None, collection)
        except NotSupported:
            return


def update(db: Session, user: User, profile_id: uuid.UUID, values: dict[str, Any]) -> CollectionProfile:
    """``PATCH /collection-profiles/{id}`` (official profiles are read-only). ``reviewed: true`` clears
    ``needs_review``."""
    from sonara.services.collections import monitoring

    cfg = require_enabled(db)
    profile = _owned(db, user, profile_id)
    from sonara.services.vault import revisions_config

    revisions_config.capture_collection_profile(db, profile, user)
    if values.get("name") is not None:
        name = str(values["name"]).strip()[:100]
        if not name:
            raise ValidationFailed({"name": ["enter a name"]})
        profile.name = name
    if "description" in values:
        profile.description = str(values.get("description") or "").strip()[:2000] or None
    changed = False
    if values.get("settings") is not None:
        data = validate_settings(values["settings"])
        _within_limits(cfg, data)
        _quality_profile_usable(db, user, data, scope=profile.scope)
        changed = data != (profile.settings or {})
        profile.settings = data
    if values.get("reviewed"):
        profile.needs_review, profile.reviewed_at = False, utcnow()
        changed = True
    profile.updated_at = utcnow()
    db.flush()
    if changed and cfg.monitoring_enabled:
        for person in _affected(db, profile.id):
            monitoring.reresolve(db, person, profile_id=profile.id)
        _rescan(db, profile.id)
    return profile


def delete(db: Session, user: User, profile_id: uuid.UUID) -> None:
    """``DELETE /collection-profiles/{id}``: collections and follows using it keep their settings (profile unset)."""
    from sonara.services.collections import monitoring
    from sonara.services.vault import recycle

    profile = _owned(db, user, profile_id)
    people = _affected(db, profile.id)
    recycle.bin_delete(
        db, "collection_profile", profile, actor_id=user.id
    )  # Phase 40: restorable from the bin
    db.delete(profile)
    db.flush()
    cfg = settings(db)
    if cfg.enabled and cfg.monitoring_enabled:
        for person in people:
            monitoring.reresolve(db, person)


def _edition_for(db: Session, group_id: uuid.UUID | None, wanted: str | None) -> uuid.UUID | None:
    """An edition of the group of the kind a profile prefers (deluxe, remastered, original, standard)."""
    if group_id is None or wanted in (None, "any"):
        return None
    from sonara.models import ReleaseEdition

    for edition in db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == group_id)
                              .order_by(ReleaseEdition.release_date.nulls_last(), ReleaseEdition.id)):  # fmt: skip
        kinds = set(edition.edition_kinds or [])
        if wanted in kinds or (
            wanted == "standard" and not kinds - {"standard", "original", "digital", "physical"}
        ):
            return edition.id
    return None


def apply(db: Session, user: User, profile_id: uuid.UUID, targets: dict[str, Any]) -> dict[str, Any]:
    """``POST /collection-profiles/{id}/apply``: apply to artists, releases, collections or the library
    (``{artist_ids, album_ids, collection_ids, library}``)."""
    from sonara.models import Album, Artist
    from sonara.services.collections import access, monitoring, service

    require_enabled(db)
    profile = monitoring.usable_profile(db, user, profile_id)
    items: list[dict[str, Any]] = []

    def attempt(kind: str, ident: Any, work: Any) -> None:
        try:
            with db.begin_nested():
                work()
            items.append({"kind": kind, "id": str(ident), "ok": True, "message": None})
        except SonaraError as exc:
            items.append({"kind": kind, "id": str(ident), "ok": False, "message": exc.message})

    for artist_id in dict.fromkeys(targets.get("artist_ids") or []):

        def artist_work(artist_id: Any = artist_id) -> None:
            artist = db.get(Artist, artist_id)
            follow = monitoring.find_follow(db, user.id, artist) if artist is not None else None
            if follow is not None and follow.monitoring != "disabled":
                monitoring.update_artist(db, user, artist_id, {"profile_id": profile.id})
            else:
                monitoring.monitor_artist(db, user, artist_id, {"profile_id": profile.id})

        attempt("artist", artist_id, artist_work)
    for album_id in dict.fromkeys(targets.get("album_ids") or []):

        def album_work(album_id: Any = album_id) -> None:
            album = db.get(Album, album_id)
            if album is None:
                raise NotFound("Album not found.")
            group_id, _ = monitoring.album_group(db, album)
            current = monitoring._release_collection(db, user, album, group_id)
            mode = (
                current.monitoring if current is not None and current.monitoring != "disabled" else "selected"
            )
            values: dict[str, Any] = {"profile_id": profile.id, "mode": mode}
            preferred = _edition_for(db, group_id, (profile.settings or {}).get("preferred_edition"))
            if preferred is not None and (current is None or current.edition_id is None):
                values["preferred_edition_id"] = preferred
            monitoring.monitor_release(db, user, album_id, values)

        attempt("album", album_id, album_work)
    for collection_id in dict.fromkeys(targets.get("collection_ids") or []):

        def collection_work(collection_id: Any = collection_id) -> None:
            collection, level = access.get_collection(db, user, collection_id, "manage")
            service.update(db, user, collection, level, {"profile_id": profile.id})

        attempt("collection", collection_id, collection_work)
    library = bool(targets.get("library"))
    if library:
        data = monitoring.prefs(db, user.id)
        data["default_profile_id"] = str(profile.id)
        monitoring.save_prefs(db, user.id, data)
        if settings(db).monitoring_enabled:
            monitoring.reresolve(db, user)
    db.flush()
    return {"items": items, "library": library}


# --- portable profiles -------------------------------------------------------------------------------------------


def _portable_settings(data: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Settings without this server's ids (storage location, artists, releases, editions)."""
    clean = json.loads(json.dumps(data))
    stripped: list[dict[str, str]] = []
    storage = clean.get("storage")
    if isinstance(storage, dict) and storage.pop("location_id", None):
        stripped.append(
            {"field": "storage.location_id", "message": "The storage location belongs to one server."}
        )
    quality = clean.get("quality")
    if isinstance(quality, dict) and quality.pop("profile_id", None):
        stripped.append({"field": "quality.profile_id", "message": "The quality profile belongs to one server; an "
                         "official quality profile is kept by its key."})  # fmt: skip
        if not quality:
            clean.pop("quality")
    rules = clean.get("exclusions")
    if isinstance(rules, dict):
        for key in ("artist_ids", "release_group_ids", "edition_ids"):
            if rules.pop(key, None):
                stripped.append({"field": f"exclusions.{key}",
                                 "message": "Excluded artists and releases are ids of one server's library."})  # fmt: skip
        if not rules:
            clean.pop("exclusions")
    if isinstance(storage, dict) and not storage:
        clean.pop("storage")
    return clean, stripped


def export_portable(db: Session, user: User, profile_id: uuid.UUID) -> dict[str, Any]:
    """``GET /collection-profiles/{id}/export``: a portable profile (no ids, no secrets)."""
    from sonara import __version__

    profile = get_visible(db, user, profile_id)
    data, _ = _portable_settings(dict(profile.settings or {}))
    return {"format": FORMAT, "format_version": FORMAT_VERSION, "name": profile.name,
            "description": profile.description, "min_sonara": __version__, "settings": data}  # fmt: skip


def parse_portable(content: Any) -> dict[str, Any]:
    """Check a portable profile (template kind ``collection_profile``); 422 when this server can't read it. Returns
    ``{name, description, settings, ignored}`` (settings this server doesn't know are left out, listed in
    ``ignored``)."""
    from sonara import __version__
    from sonara.services.modules import manifest as mf

    if not isinstance(content, dict):
        raise ValidationFailed({"content": ["a profile file (a JSON object)"]})
    try:
        size = len(json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationFailed({"content": ["the file holds values that aren't JSON"]}) from exc
    if size > MAX_BYTES:
        raise ValidationFailed({"content": [f"a profile file can be at most {MAX_BYTES // 1024} KB"]})
    if content.get("format") != FORMAT:
        raise ValidationFailed(
            {"content.format": [f'this isn\'t a Sonara collection profile ("format": "{FORMAT}")']}
        )
    version = content.get("format_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise ValidationFailed({"content.format_version": ["a number"]})
    if version > FORMAT_VERSION:
        raise ValidationFailed({"content.format_version": [f"made with a newer Sonara (format version {version}); "
                                                           "update Sonara to import it"]})  # fmt: skip
    if version < FORMAT_VERSION:
        raise ValidationFailed({"content.format_version": ["not a format version Sonara knows"]})
    minimum = content.get("min_sonara")
    if (
        isinstance(minimum, str)
        and mf.SEMVER.fullmatch(minimum)
        and mf.parse_version(minimum) > mf.parse_version(__version__)
    ):
        raise ValidationFailed({"content.min_sonara": [f"it needs Sonara {minimum} or newer; this server runs "
                                                       f"{__version__}"]})  # fmt: skip
    name = content.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise ValidationFailed({"content.name": ["a name of 1 to 200 characters"]})
    description = content.get("description")
    if description is not None and (not isinstance(description, str) or len(description) > 2000):
        raise ValidationFailed({"content.description": ["text of at most 2000 characters"]})
    raw = content.get("settings") or {}
    if not isinstance(raw, dict):
        raise ValidationFailed({"content.settings": ["an object"]})
    known = set(ProfileSettings.model_fields) | set(ALIASES)
    ignored = sorted(k for k in raw if k not in known)
    data = validate_settings({k: v for k, v in raw.items() if k in known}, prefix="content.settings")
    return {"name": name.strip()[:100], "description": (description or "").strip()[:2000] or None, "settings": data,
            "ignored": ignored}  # fmt: skip


def import_portable(db: Session, user: User, content: Any, *, origin: str = "import",
                    name: str | None = None) -> tuple[CollectionProfile, dict[str, Any]]:  # fmt: skip
    """``POST /collection-profiles/import`` and templates: a new personal profile, automatic acquisition off,
    ``needs_review``; returns it and the review (what was turned off or stripped)."""
    cfg = require_enabled(db)
    parsed = parse_portable(content)
    data, stripped = _portable_settings(parsed["settings"])
    turned_off: list[dict[str, str]] = []
    if data.get("acquisition_mode") in ("ask", "wishlist", "auto"):
        turned_off.append({"field": "acquisition_mode", "message": f"Acquisition was “{data['acquisition_mode']}”; "
                           "it's “suggest” until you review the profile."})  # fmt: skip
        data["acquisition_mode"] = "suggest"
    if data.get("video_policy") in ("acquire", "replicate"):
        turned_off.append({"field": "video_policy", "message": f"Music videos were set to “{data['video_policy']}”; "
                           "they're “notify” until you review the profile."})  # fmt: skip
        data["video_policy"] = "notify"
    storage = data.get("storage")
    if isinstance(storage, dict) and storage.get("replicate"):
        storage["replicate"] = False
        turned_off.append(
            {"field": "storage.replicate", "message": "Replication is off until you review the profile."}
        )
    limited = []
    for key, allowed, why in _beyond(cfg, data):
        data[key] = allowed
        limited.append({"field": key, "message": f"Lowered to the server's limit: {why}."})
    _room(db, user)
    profile = CollectionProfile(owner_id=user.id, created_by_id=user.id, scope="personal",
                                name=((name or "").strip() or parsed["name"])[:100], description=parsed["description"],
                                settings=data, origin=origin if origin in ("import", "template", "registry") else "import",
                                needs_review=True)  # fmt: skip
    db.add(profile)
    db.flush()
    review = {"needs_review": True, "turned_off": turned_off, "stripped": stripped, "limited": limited,
              "ignored": [{"field": k, "message": "This server doesn't know this setting."} for k in parsed["ignored"]]}  # fmt: skip
    return profile, review


# --- official examples -------------------------------------------------------------------------------------------

# The spec's nine (§53.29) first, then the two Collections examples that have no Watch counterpart. Changing an
# official's settings changes them for everyone using it (ensure_official overwrites): note it in the CHANGELOG.
OFFICIAL: dict[str, tuple[str, str, dict[str, Any]]] = {
    "casual_listener": ("Casual Listener", "Get told about new releases from the artists you follow. Missing music is "
                        "only suggested; nothing is acquired automatically.",
                        {"mode": "future", "acquisition_mode": "suggest", "notify": True, "reminders": True}),
    "release_day_collector": ("Release Day Collector", "Monitor new albums, EPs and singles and request them on "
                              "release day from authorized sources: automatically where the server allows it and you "
                              "may request downloads, otherwise for approval or through your wishlist. Older releases "
                              "found later are only shown to you.",
                              {"mode": "future", "release_types": ["album", "ep", "single"], "acquisition_mode": "auto",
                               "actions": {"album": "auto", "ep": "auto", "single": "auto",
                                           "older_release": "notify"},
                               "notify": True, "reminders": True, "reminder_offsets": [1, 0]}),
    "audiophile": ("Flexible Audiophile", "Prefer verified lossless recordings and high-confidence matches. Quality "
                   "follows Sonara Quality's Flexible Audiophile profile: a lossy copy is accepted as a temporary "
                   "fallback and Sonara Quality looks for the upgrade (verified lossless counts as such only after "
                   "analysis); different masterings are always kept apart.",
                   {"mode": "full", "acquisition_mode": "suggest", "min_confidence": 0.95,
                    "quality": {"profile_key": "flexible_audiophile", "lossless": True, "prefer_verified": True}}),
    "discography_collector": ("Discography Collector", "Monitor new releases and newly discovered older albums, EPs "
                              "and singles, and keep your collections' requirements up to date. Acquisitions wait for "
                              "your approval.",
                              {"mode": "full", "release_types": ["album", "ep", "single"], "acquisition_mode": "ask",
                               "actions": {"older_release": "ask"}, "notify": True}),
    "nightcore_enthusiast": ("Nightcore Enthusiast", "Monitor nightcore versions and covers of the songs you choose, "
                             "and their missing originals, with strict limits on how many versions of a song are "
                             "collected.",
                             {"mode": "custom", "existing": True, "future": True, "alternatives": True,
                              "versions": ["cover", "nightcore"], "include_missing_originals": True,
                              "max_versions_per_composition": 2, "acquisition_mode": "suggest"}),
    "music_video_collector": ("Music Video Collector", "Monitor official music videos of the artists you follow and "
                              "acquire them from authorized sources under their own video policy, apart from the "
                              "audio (which is only suggested).",
                              {"mode": "custom", "existing": False, "future": True, "alternatives": False,
                               "videos": True, "acquisition_mode": "suggest", "video_policy": "acquire",
                               "video_kinds": ["official"], "notify": True}),
    "independent_explorer": ("Independent Music Explorer", "Monitor the independent artists, labels and authorized "
                             "feeds you choose, including the records they're featured on or remix. Discoveries are "
                             "shown to you; nothing is acquired automatically.",
                             {"mode": "future", "acquisition_mode": "suggest", "notify": True,
                              "collaboration_roles": ["featured", "remixer"]}),
    "minimal_storage": ("Minimal Storage Listener", "Get told about discoveries without automatic acquisition, keep "
                        "within 5 GB, prefer efficient audio formats, leave out extra editions, remasters and "
                        "regional duplicates, and never keep two copies of a recording. Quality follows Sonara "
                        "Quality's Storage Efficient profile.",
                        {"mode": "studio", "release_types": ["album"], "preferred_edition": "standard",
                         "include_deluxe_editions": False, "include_bonus_tracks": False, "acquisition_mode": "suggest",
                         "notify": True, "max_storage_gb": 5, "quality": {"profile_key": "storage_efficient"},
                         "storage": {"prefer_efficient_formats": True, "avoid_duplicates": True},
                         "exclusions": {"presets": ["live_albums", "regional_duplicates", "remasters"]}}),
    "cloud_streaming": ("Hybrid Cloud Listener", "Add eligible releases to your wishlist for acquisition, keep the "
                        "originals on local storage and let Sonara Storage's replication policies make cloud copies "
                        "and streaming variants. Quality follows Sonara Quality's Hybrid Cloud profile.",
                        {"mode": "full", "acquisition_mode": "wishlist", "quality": {"profile_key": "hybrid_cloud"},
                         "storage": {"keep_local_original": True, "replicate": True, "cloud_variants": True}}),
    "album_collector": ("Album Collector", "Monitor studio albums and complete them from authorized sources: "
                        "automatically where the server allows it and you may request downloads, otherwise through "
                        "your wishlist. Prefers standard editions and avoids duplicate copies.",
                        {"mode": "studio", "release_types": ["album"], "acquisition_mode": "auto",
                         "preferred_edition": "standard", "include_deluxe_editions": False,
                         "storage": {"avoid_duplicates": True}}),
    "completionist": ("Completionist", "Monitor full discographies with singles, EPs, deluxe editions and bonus "
                      "tracks, within strict acquisition and storage budgets. Acquisitions wait for approval.",
                      {"mode": "completionist", "release_types": ["album", "ep", "single"],
                       "include_bonus_tracks": True, "include_deluxe_editions": True, "acquisition_mode": "ask",
                       "max_acquisitions_per_week": 20, "max_storage_gb": 10}),
}  # fmt: skip


def ensure_official(db: Session) -> int:
    """Create or update the read-only official example profiles; returns how many changed."""
    from sqlalchemy.dialects.postgresql import insert

    current = {p.official_key: p for p in db.scalars(select(CollectionProfile).where(
        CollectionProfile.official_key.in_(list(OFFICIAL))))}  # fmt: skip
    changed = 0
    for key, (name, description, data) in OFFICIAL.items():
        clean = validate_settings(data)
        row = current.get(key)
        if row is None:
            db.execute(insert(CollectionProfile).values(
                id=uuid.uuid4(), owner_id=None, scope="system", name=name, description=description, settings=clean,
                official_key=key, origin="official", needs_review=False,
            ).on_conflict_do_nothing(index_elements=[CollectionProfile.official_key],
                                     index_where=CollectionProfile.official_key.isnot(None)))  # fmt: skip
            changed += 1
        elif (row.name, row.description, row.settings, row.scope) != (name, description, clean, "system"):
            row.name, row.description, row.settings, row.scope, row.owner_id = (
                name,
                description,
                clean,
                "system",
                None,
            )
            changed += 1
    if changed:
        db.flush()
    return changed
