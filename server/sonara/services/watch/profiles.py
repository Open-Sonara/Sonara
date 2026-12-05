"""WP: monitoring profile resolution for Watch (§53.28; decisions "profiles"). Profiles stay ``collection_profiles``
(new keys in ``ProfileSettings``, owned by WP in ``collections/profiles.py``); the official ones stay read-only
(copy to edit, ``POST /collection-profiles/{id}/copy``).

Precedence, highest first: the target's (or follow's) ``overrides`` → the target's / follow's profile → the
collection's profile → the person's default (``preferences.watch.default_profile_id``) → the library defaults → the
server default; administrator limits apply last and are reported in ``Setting.limited``. The output is
``collections.monitoring.Setting(value, source, limited)``; ``source`` names the level (``target``, ``follow``,
``target_profile``, ``follow_profile``, ``collection``, ``collection_profile``, ``default_profile``, ``library``,
``server``, or ``mode`` for a value a monitoring mode presets).

* A target's own level is its ``overrides`` plus its columns: ``monitoring`` (as the mode, unless ``disabled``),
  ``acquisition_mode`` (always: a target's "disabled" is a choice) and ``priority`` (as ``refresh_priority`` when not
  0). A follow's is its ``overrides``; a collection's its own monitoring and acquisition mode. An artist collection
  monitored through a follow resolves as that follow, like ``collections.monitoring.effective_for_collection``.
* Profiles that need review, and profiles the person can't see, are skipped (``explain`` says which were).
* The library level is the person's Collections default profile and defaults plus their Watch preferences'
  ``reminders``, ``reminder_offsets`` and ``regions`` (only when they set them).
* ``actions`` merge per discovery type, most specific level first. The acquisition mode is their ceiling (an action
  never asks for more than the effective ``acquisition_mode`` allows: ``disabled``/``suggest`` → ``notify``), so the
  administrator's acquisition limits (``limit_acquisition``) reach them too. ``video_policy`` is separate (music
  videos have their own policy, §53.29) and lowered on its own: ``acquire``/``replicate`` need ``acquisition.request``
  and automatic acquisition turned on, otherwise ``wishlist``.
* Caps (weekly acquisitions, storage, versions per composition, minimum confidence, refresh interval) never exceed
  the server's (``limited: "server_limit"`` / ``"server_interval"``).
* Watch's names for existing settings come out under both names: ``version_types`` (= ``versions``),
  ``version_confidence`` (= ``min_confidence``), ``max_versions`` (= ``max_versions_per_composition``).

The per-type ``actions`` map (:data:`~sonara.services.watch.types.DISCOVERY_ACTIONS` per release or version type) is
resolved here; WE, WS and WM apply it with :func:`action_for`.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.models import Collection, CollectionProfile, FollowedArtist, MonitoringTarget, User
from sonara.services.collections import monitoring
from sonara.services.collections import profiles as collection_profiles
from sonara.services.collections.base import require_enabled
from sonara.services.collections.base import settings as collection_settings
from sonara.services.collections.monitoring import Setting
from sonara.services.watch.base import settings as watch_settings
from sonara.services.watch.types import DiscoveryAction

# Watch's profile keys (added to ProfileSettings by WP); resolve() accepts any ProfileSettings key
WATCH_PROFILE_KEYS = ("actions", "notify", "events", "reminders", "reminder_offsets", "video_policy",
                      "video_kinds", "collaboration_roles", "version_types", "version_confidence", "max_versions",
                      "regions", "refresh_priority", "playlist_behaviour")  # fmt: skip

# Discovery types a profile's ``actions`` map may name: ``default`` (anything not named), the release types
# (``collections.definitions.RELEASE_WORDS``), the version types (``watch.compositions.VERSION_TYPES``) and Watch's
# other discoveries. Music videos follow ``video_policy`` instead.
RELEASE_ACTION_TYPES = ("album", "single", "ep", "broadcast", "other", "live", "compilation", "soundtrack", "remix",
                        "dj_mix", "mixtape", "demo", "spokenword", "interview", "audiobook", "audio_drama",
                        "field_recording")  # fmt: skip
VERSION_ACTION_TYPES = (
    "cover",
    "nightcore",
    "daycore",
    "acoustic",
    "instrumental",
    "slowed",
    "sped_up",
    "alternate_mix",
    "remaster",
    "re_recording",
)  # fmt: skip  (live and remix are release types too)
OTHER_ACTION_TYPES = ("older_release", "announcement", "collaboration", "label_release", "search_match")
ACTION_TYPES = ("default", *RELEASE_ACTION_TYPES, *VERSION_ACTION_TYPES, *OTHER_ACTION_TYPES)
RANK: dict[str, int] = {"ignore": 0, "notify": 1, "wishlist": 2, "ask": 3, "auto": 4}
# The most an acquisition mode lets an action do
_CEILING: dict[str, DiscoveryAction] = {"disabled": "notify", "suggest": "notify", "wishlist": "wishlist",
                                        "ask": "ask", "auto": "auto"}  # fmt: skip
_VIDEO_ACTIONS: dict[str, DiscoveryAction] = {"notify": "notify", "external": "notify", "wishlist": "wishlist",
                                              "acquire": "auto", "replicate": "auto"}  # fmt: skip
OUTPUT_ALIASES = {"version_types": "versions", "version_confidence": "min_confidence",
                  "max_versions": "max_versions_per_composition"}  # fmt: skip
PROFILE_LEVELS = ("target_profile", "follow_profile", "collection_profile", "default_profile")
_COLLECTION_KEYS = (*monitoring.KEYS, "refresh_interval_hours")


# --- levels ------------------------------------------------------------------------------------------------------


def _clean(raw: Any) -> dict[str, Any]:
    """A level's values: the profile keys that validate (a stored value that no longer validates is skipped, not
    fatal), under their stored names."""
    if not isinstance(raw, dict) or not raw:
        return {}
    try:
        return collection_profiles.validate_settings(raw)
    except ValidationFailed:
        out: dict[str, Any] = {}
        for key, value in raw.items():
            try:
                out.update(collection_profiles.validate_settings({key: value}))
            except ValidationFailed:
                continue
        return out


class _Chain:
    """The levels in precedence order, and what ``explain`` says about each."""

    def __init__(self, db: Session, user: User) -> None:
        self.db, self.user = db, user
        self.levels: list[tuple[str, dict[str, Any]]] = []
        self.entries: list[dict[str, Any]] = []

    def own(self, level: str, values: dict[str, Any], *, name: str | None = None) -> None:
        self.levels.append((level, values))
        self.entries.append({"level": level, "profile_id": None, "name": name, "applied": bool(values)})

    def profile(self, level: str, profile_id: uuid.UUID | str | None) -> None:
        if not profile_id:
            return
        usable = monitoring._usable_profile(self.db, self.user.id, profile_id)
        if usable is not None:
            self.levels.append((level, _clean(usable.settings)))
            self.entries.append({"level": level, "profile_id": str(usable.id), "name": usable.name,
                                 "official_key": usable.official_key, "applied": True})  # fmt: skip
            return
        try:
            found = self.db.get(CollectionProfile, uuid.UUID(str(profile_id)))
        except ValueError:
            return
        if found is not None and (found.scope == "system" or found.owner_id == self.user.id):
            self.entries.append({"level": level, "profile_id": str(found.id), "name": found.name,
                                 "official_key": found.official_key, "applied": False, "skipped": "needs_review"})  # fmt: skip


def _target_values(target: MonitoringTarget) -> dict[str, Any]:
    values = _clean(target.overrides)
    if target.monitoring and target.monitoring != "disabled":
        values.setdefault("mode", target.monitoring)
    if target.acquisition_mode:
        values.setdefault("acquisition_mode", target.acquisition_mode)
    if target.priority:
        values.setdefault("refresh_priority", int(target.priority))
    return values


def _collection_values(collection: Collection) -> dict[str, Any]:
    values: dict[str, Any] = {"acquisition_mode": collection.acquisition_mode}
    if collection.monitoring != "disabled":
        values["mode"] = collection.monitoring
    return {k: v for k, v in values.items() if v is not None}


def _library_values(db: Session, user: User, chain: _Chain) -> dict[str, Any]:
    from sonara.models import UserPreferences
    from sonara.services.watch import preferences

    data = monitoring.prefs(db, user.id)
    profile = monitoring._usable_profile(db, user.id, data.get("default_profile_id"))
    values = _clean(profile.settings) if profile is not None else {}
    raw = data.get("defaults")
    values.update({k: v for k, v in (raw if isinstance(raw, dict) else {}).items()
                   if k in monitoring.KEYS and v is not None})  # fmt: skip
    row = db.get(UserPreferences, user.id)
    stored = (row.preferences or {}).get(preferences.KEY) if row is not None else None
    if isinstance(stored, dict):
        watch = preferences.get(db, user)
        if "reminders" in stored:
            values["reminders"] = watch.reminders
        if watch.reminder_offsets:
            values["reminder_offsets"] = list(watch.reminder_offsets)
        if watch.regions:
            values["regions"] = list(watch.regions)
    chain.levels.append(("library", values))
    chain.entries.append({"level": "library", "profile_id": str(profile.id) if profile else None,
                          "name": profile.name if profile else None, "applied": bool(values)})  # fmt: skip
    return values


def server_values(db: Session) -> dict[str, Any]:
    """The server's defaults for every key (the conservative ones for Watch: notify, never automatic; no
    collaboration roles, version types or video acquisition)."""
    cfg, watch = collection_settings(db), watch_settings(db)
    return {**monitoring.server_level(cfg), "excluded_release_types": [], "versions": [],
            "include_missing_originals": False, "max_versions_per_composition": cfg.max_versions_per_composition,
            "min_confidence": cfg.min_match_confidence,
            "max_acquisitions_per_week": cfg.max_auto_acquisitions_per_user_week,
            "max_storage_gb": cfg.max_storage_gb or None, "events": {}, "actions": {}, "reminders": True,
            "reminder_offsets": list(watch.reminder_offsets_days), "video_policy": "notify",
            "video_kinds": ["official"], "collaboration_roles": [], "regions": [], "refresh_priority": 0,
            "playlist_behaviour": ["notify"]}  # fmt: skip


def _chain(db: Session, user: User, *, follow: FollowedArtist | None, target: MonitoringTarget | None,
           collection: Collection | None) -> _Chain:  # fmt: skip
    chain = _Chain(db, user)
    if target is not None:
        chain.own("target", _target_values(target), name=target.name)
        chain.profile("target_profile", target.profile_id)
    if follow is None and collection is not None and collection.kind == "artist":
        follow = db.scalar(select(FollowedArtist).where(
            FollowedArtist.collection_id == collection.id, FollowedArtist.user_id == user.id,
            FollowedArtist.monitoring != "disabled").limit(1))  # fmt: skip
        collection = None if follow is not None else collection
    if follow is not None:
        chain.own("follow", _clean({k: v for k, v in (follow.overrides or {}).items() if v is not None}))
        chain.profile("follow_profile", follow.profile_id)
    if collection is not None:
        chain.own("collection", _clean(_collection_values(collection)), name=collection.name)
        chain.profile("collection_profile", collection.profile_id)
    watch = monitoring._prefs_row(db, user.id)
    raw = (watch.preferences or {}).get("watch") if watch is not None else None
    chain.profile("default_profile", raw.get("default_profile_id") if isinstance(raw, dict) else None)
    _library_values(db, user, chain)
    chain.levels.append(("server", server_values(db)))
    chain.entries.append({"level": "server", "profile_id": None, "name": None, "applied": True})
    return chain


# --- resolution --------------------------------------------------------------------------------------------------


def _first(levels: list[tuple[str, dict[str, Any]]], key: str) -> Setting:
    for source, values in levels:
        value = values.get(key)
        if value is not None and value != [] and value != {}:
            return Setting(value, source)
    for source, values in reversed(levels):
        if source == "server" and key in values:
            return Setting(values[key], "server")
    return Setting(None, "server")


def _actions(levels: list[tuple[str, dict[str, Any]]]) -> Setting:
    merged: dict[str, str] = {}
    source: str | None = None
    for level, values in levels:
        for kind, action in (values.get("actions") or {}).items():
            if kind not in merged:
                merged[kind] = action
                source = source or level
    return Setting(dict(sorted(merged.items())), source or "server")


def _resolve(db: Session, user: User, levels: list[tuple[str, dict[str, Any]]]) -> dict[str, Setting]:
    """Each key from the most specific level that sets it; administrator limits last: acquisition
    (``limit_acquisition``), the actions under the effective acquisition mode, music videos, the server's caps."""
    cfg = collection_settings(db)
    eff = monitoring.resolve(levels, cfg)
    monitoring.limit_acquisition(user, cfg, eff)
    for key in collection_profiles.ProfileSettings.model_fields:
        if key in _COLLECTION_KEYS:
            continue
        eff[key] = _actions(levels) if key == "actions" else _first(levels, key)
    # the acquisition mode is the actions' ceiling (so the administrator's acquisition limits reach them)
    acquisition = eff["acquisition_mode"]
    ceiling = _CEILING.get(str(acquisition.value), "notify")
    actions = eff["actions"]
    lowered = {k: (ceiling if RANK[v] > RANK[ceiling] else v) for k, v in dict(actions.value).items()}
    if lowered != actions.value:
        eff["actions"] = Setting(lowered, actions.source, acquisition.limited or "acquisition_mode")
    video = eff["video_policy"]
    if video.value in ("acquire", "replicate"):
        if not user.has_permission("acquisition.request"):
            eff["video_policy"] = Setting("wishlist", video.source, "acquisition_permission")
        elif not cfg.auto_acquire_enabled:
            eff["video_policy"] = Setting("wishlist", video.source, "auto_acquire_disabled")
    capped = {k: eff[k].value for k in ("max_acquisitions_per_week", "max_storage_gb", "min_confidence",
                                        "max_versions_per_composition") if eff[k].value is not None}  # fmt: skip
    for key, allowed, _ in collection_profiles._beyond(cfg, capped):
        if key in eff:
            eff[key] = Setting(allowed, eff[key].source, "server_limit")
    for alias, key in OUTPUT_ALIASES.items():
        eff[alias] = eff[key]
    return eff


def resolve(db: Session, user: User, *, follow: FollowedArtist | None = None, target: MonitoringTarget | None = None,
            collection: Collection | None = None, keys: list[str] | None = None) -> dict[str, Setting]:  # fmt: skip
    """The effective settings (all keys, or ``keys``) for one follow, target or collection of the person (none:
    the person's defaults)."""
    eff = _resolve(db, user, _chain(db, user, follow=follow, target=target, collection=collection).levels)
    if keys is None:
        return eff
    return {k: eff[k] for k in keys if k in eff}


def action_for(settings: dict[str, Setting], discovery_type: str) -> DiscoveryAction:
    """What to do with a discovery of ``discovery_type`` (``album``, ``single``, ``ep``, ``cover``, ``remix``,
    ``video`` …) under resolved settings: music videos follow ``video_policy``; otherwise the type's own action, then
    ``ignore`` for an excluded release type, ``notify`` for a release type the profile doesn't monitor or a version
    type it doesn't collect, then the ``default`` action, then what the acquisition mode allows (``suggest`` and
    ``disabled``: ``notify``). Whether a notification is actually sent is the notification settings' business
    (``notify``, ``events``)."""

    def value(key: str, default: Any) -> Any:
        found = settings.get(key)
        return found.value if found is not None and found.value is not None else default

    if discovery_type == "video":
        return _VIDEO_ACTIONS.get(str(value("video_policy", "notify")), "notify")
    actions: dict[str, DiscoveryAction] = value("actions", {})
    if discovery_type in actions:
        return actions[discovery_type]
    if discovery_type in RELEASE_ACTION_TYPES:
        if discovery_type in value("excluded_release_types", []):
            return "ignore"
        types = value("release_types", [])
        if types and discovery_type not in types:
            return "notify"
    elif discovery_type in VERSION_ACTION_TYPES and discovery_type not in value("versions", []):
        return "notify"
    if "default" in actions:
        return actions["default"]
    return _CEILING.get(str(value("acquisition_mode", "disabled")), "notify")


def release_word(primary_type: str | None, secondary_types: list[str] | None) -> str:
    """The discovery type of a release group for :func:`action_for` and Flow's ``release.type``: its first
    secondary type that is a release type (``live``, ``compilation``, ``remix`` …), else its primary type
    (``album``, ``single``, ``ep`` …), else ``other``."""
    for kind in secondary_types or []:
        if kind in RELEASE_ACTION_TYPES:
            return kind
    return primary_type if primary_type in RELEASE_ACTION_TYPES else "other"


# --- explaining, copying -----------------------------------------------------------------------------------------


def explain(db: Session, user: User, *, follow_id: uuid.UUID | None = None, target_id: uuid.UUID | None = None,
            collection_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET /collection-profiles/effective``: ``{settings: {key: Setting.out()}, profile_id, chain: [{level,
    profile_id, name}]}``. Only the person's own follows, targets and collections (404 otherwise: another person's
    settings and preferences are private). Without an id: the person's defaults."""
    given = [n for n, v in (("follow_id", follow_id), ("target_id", target_id), ("collection_id", collection_id))
             if v is not None]  # fmt: skip
    if len(given) > 1:
        raise ValidationFailed({given[1]: ["give one of follow_id, target_id or collection_id"]})
    follow = target = collection = None
    subject: dict[str, Any] | None = None
    if follow_id is not None:
        follow = db.get(FollowedArtist, follow_id)
        if follow is None or follow.user_id != user.id:
            raise NotFound("Followed artist not found.")
        subject = {
            "kind": "follow",
            "id": str(follow.id),
            "artist_id": str(follow.artist_id) if follow.artist_id else None,
        }
    elif target_id is not None:
        target = db.get(MonitoringTarget, target_id)
        if target is None or target.user_id != user.id:
            raise NotFound("Monitoring target not found.")
        subject = {"kind": "target", "id": str(target.id), "name": target.name}
    elif collection_id is not None:
        collection = db.get(Collection, collection_id)
        if collection is None or collection.owner_id != user.id:
            raise NotFound("Collection not found.")
        subject = {"kind": "collection", "id": str(collection.id), "name": collection.name}
    chain = _chain(db, user, follow=follow, target=target, collection=collection)
    eff = _resolve(db, user, chain.levels)
    in_use = next(
        (e["profile_id"] for e in chain.entries if e["level"] in PROFILE_LEVELS and e["applied"]), None
    )
    return {"subject": subject, "settings": {k: s.out() for k, s in eff.items()}, "profile_id": in_use,
            "chain": chain.entries, "limits": collection_profiles.server_limits(collection_settings(db))}  # fmt: skip


def copy(db: Session, user: User, profile_id: uuid.UUID, *, name: str | None = None) -> CollectionProfile:
    """``POST /collection-profiles/{id}/copy``: a personal copy of a profile the person can see (official ones
    included), lowered to the server's limits; a copy of a profile that needs review needs review too."""
    from sonara.models import QualityProfile

    cfg = require_enabled(db)
    source = collection_profiles.get_visible(db, user, profile_id)
    data = _clean(source.settings)
    for key, allowed, _ in collection_profiles._beyond(cfg, data):
        data[key] = allowed
    quality = data.get("quality")
    if isinstance(quality, dict) and quality.get("profile_id"):
        found = db.get(QualityProfile, uuid.UUID(str(quality["profile_id"])))
        if found is None or (found.scope != "system" and found.owner_id != user.id):
            quality.pop("profile_id")
            if not quality:
                data.pop("quality")
    storage = data.get("storage")
    if isinstance(storage, dict) and storage.get("location_id") and source.owner_id != user.id:
        storage.pop("location_id")  # another person's choice of location stays theirs
        if not storage:
            data.pop("storage")
    collection_profiles._room(db, user)
    title = (name or "").strip() or f"{source.name} (copy)"
    profile = CollectionProfile(owner_id=user.id, created_by_id=user.id, scope="personal", name=title[:100],
                                description=source.description, settings=data, origin="user",
                                needs_review=bool(source.needs_review))  # fmt: skip
    db.add(profile)
    db.flush()
    return profile


def options(db: Session) -> dict[str, Any]:
    """What the profile editor offers for Watch's keys (``GET /collection-profiles/options`` → ``watch``)."""
    from sonara.services.watch import collaborations, playlists, preferences, videos
    from sonara.services.watch.types import DISCOVERY_ACTIONS

    defaults = server_values(db)
    return {"action_types": list(ACTION_TYPES), "actions": list(DISCOVERY_ACTIONS),
            "video_policies": list(videos.POLICIES), "video_kinds": list(videos.KINDS),
            "collaboration_roles": list(collaborations.ROLES), "playlist_behaviours": list(playlists.BEHAVIOURS),
            "notify_events": list(preferences.NOTIFY_EVENTS),
            "defaults": {k: defaults[k] for k in ("actions", "reminders", "reminder_offsets", "video_policy",
                                                  "video_kinds", "collaboration_roles", "regions", "refresh_priority",
                                                  "playlist_behaviour")}}  # fmt: skip


__all__ = ["ACTION_TYPES", "OUTPUT_ALIASES", "WATCH_PROFILE_KEYS", "action_for", "copy", "explain", "options",
           "release_word", "resolve", "server_values"]  # fmt: skip
