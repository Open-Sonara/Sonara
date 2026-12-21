"""Workspace customization (Phase 17): the "Your Library" sidebar, pins, shortcuts, layouts and panel state.

The library sidebar lists what belongs to someone: Liked Songs, their playlists and folders, playlists shared
with them or saved, the Blends they are in, saved albums, saved and followed artists (one entry when both), and the
genres, pages and module destinations they added. Recently played collections come from :func:`recent`.
Every entry has a stable key (see :class:`sonara.models.UserSidebarItem`). Custom order is stored per key and
relative to the entry's siblings (the top level, or one folder); entries that never moved keep a default order
after the ordered ones. Folder membership of the user's own playlists and folders is the playlist's or folder's
own column, so the older ``GET /playlists`` view agrees; a Blend's is on its sidebar row (it has many people, each with
folders of their own). Everything here is per user and survives restarts.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.ordering import key_between
from sonara.models import (
    Album,
    Artist,
    Favorite,
    FollowedArtist,
    Genre,
    ListeningEvent,
    Playlist,
    PlaylistFolder,
    PlaylistMember,
    Track,
    TrackArtist,
    User,
    UserPanelPreference,
    UserPinnedCollection,
    UserSidebarItem,
    UserTrackStatistics,
    UserWorkspaceLayout,
)
from sonara.services import events
from sonara.services.library import browse

MAX_PINS = 50
MAX_LAYOUTS = 20
MAX_DIVIDERS = 100
KEY = re.compile(
    r"^(?:liked|wishlist|(?:playlist|folder|album|artist|genre|divider|collection|blend):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
    r"[0-9a-f]{4}-"
    # a Visualizer preset is named by a reference, not by an id alone (Phase 44): "visualizer:builtin:aurora"
    r"[0-9a-f]{12}|visualizer:(?:builtin:[a-z0-9][a-z0-9_-]{0,39}|preset:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})|"
    r"page:[a-z0-9-]{1,40}|module:[a-z0-9._-]{1,64}:[a-z0-9._-]{1,40})$"
)
FILTERS = ("all", "playlists", "albums", "artists", "genres", "folders", "downloads", "smart")
SORTS = ("custom", "recent_played", "recent_added", "alphabetical", "creator", "most_played")


# --- destinations ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Destination:
    id: str
    title: str
    group: str  # library | management | settings | administration
    permission: str | None = None
    description: str = ""


DESTINATIONS: tuple[Destination, ...] = (
    # Library
    Destination("discover", "Discover", "library", "library.view", "Recommendations and new music."),
    Destination("albums", "Albums", "library", "library.view"),
    Destination("artists", "Artists", "library", "library.view"),
    Destination("tracks", "Browse library", "library", "library.view", "Every track, with bulk editing."),
    Destination("playlists", "Playlists", "library", "library.view"),
    Destination("history", "Listening history", "library", "library.stream"),
    # Phase 43: Sonara Insights took its place; while that is off for the server or the person it is the old page again
    # (destinations(user, db)). Its id stays, so it is still pinned for who pinned it.
    Destination(
        "statistics",
        "Insights",
        "library",
        "library.stream",
        "How you listen, and what is behind the numbers.",
    ),
    Destination("rewind", "Rewind", "library", "library.stream"),
    # Phase 41: hidden while Time Machine is off for the server or the person (destinations(user, db))
    Destination(
        "time-machine",
        "Time Machine",
        "library",
        "library.stream",
        "Your listening through the years: past periods, memories and soundtracks.",
    ),
    # Phase 42: hidden while Blend is off for the server (destinations(user, db))
    Destination(
        "blends",
        "Blends",
        "library",
        "library.stream",
        "Playlists made from the music several people like.",
    ),
    # Phase 44: hidden while the Visualizer is off for the server or the person (destinations(user, db))
    Destination(
        "visualizer",
        "Visualizer",
        "library",
        "library.stream",
        "Pictures that move with the music: presets, collections, rules and displays.",
    ),
    Destination("genres", "Genres", "library", "library.view"),
    Destination("smart-playlists", "Smart playlists", "library", "playlists.create"),
    # Music management center
    Destination(
        "imports", "Imports", "management", "imports.create", "Import playlists from services and files."
    ),
    Destination("downloads", "Download queue", "management", "acquisition.request"),
    Destination(
        "subscriptions", "Subscriptions", "management", "imports.create", "Followed external playlists."
    ),
    Destination(
        "compilations", "Compilation imports", "management", "imports.create", "Long recordings into tracks."
    ),
    Destination("inbox", "Watched folders", "management", "library.manage", "Sonara Inbox."),
    Destination("quarantine", "Quarantine", "management", "library.manage"),
    Destination("recognition", "Unidentified tracks", "management", "metadata.edit"),
    Destination("duplicates", "Duplicate review", "management", "library.manage"),
    Destination("metadata", "Metadata editor", "management", "metadata.edit"),
    Destination("review", "Classification review", "management", "metadata.edit"),
    Destination("video-review", "Music video review", "management", "metadata.edit"),
    Destination("version-review", "Version review", "management", "metadata.edit"),
    Destination(
        "quality", "Quality", "management", "quality.use", "Audio quality, analysis, upgrades and backups."
    ),
    Destination(
        "migration",
        "Migration center",
        "management",
        "migration.use",
        "Bring playlists, likes, history and more from other music apps and servers.",
    ),
    Destination(
        "versions", "Versions", "library", "library.view", "Browse covers, remixes, nightcore and more."
    ),
    Destination(
        "missing-originals",
        "Missing originals",
        "library",
        "library.view",
        "Versions whose original isn't in the library.",
    ),
    Destination(
        "collections",
        "Collections",
        "library",
        "collections.use",
        "Albums, discographies and recording sets you're completing.",
    ),
    Destination(
        "watch",
        "Watch",
        "library",
        "library.stream",
        "Followed artists, upcoming releases and new discoveries.",
    ),
    Destination(
        "vault",
        "Vault",
        "library",
        "vault.use",
        "Your recycle bin, revision history, restores and Vault jobs.",
    ),
    # Settings (always the user's own)
    Destination("settings-playback", "Playback", "settings"),
    Destination("settings-appearance", "Appearance", "settings"),
    Destination("settings-integrations", "Integrations", "settings"),
    Destination("settings-developer", "API keys", "settings"),
    Destination("settings-widgets", "Public widgets", "settings"),
    Destination("settings-privacy", "Privacy", "settings"),
    Destination("settings-devices", "Devices", "settings"),
    Destination("settings-notifications", "Notifications", "settings"),
    Destination("settings-workspace", "Sidebar and layout", "settings"),
    # Administration
    Destination("admin-users", "Users", "administration", "users.manage"),
    Destination("admin-storage", "Storage", "administration", "system.view"),
    Destination("admin-workers", "Worker health", "administration", "system.view"),
    Destination("admin-library", "Library configuration", "administration", "library.manage"),
    Destination("admin-scheduling", "Scheduling", "administration", "system.manage"),
    Destination("admin-logs", "Logs", "administration", "audit.view"),
    Destination(
        "admin-backups",
        "Backups",
        "administration",
        "vault.manage",
        "Sonara Vault: backups, recovery points and restores.",
    ),
    Destination("admin-security", "Security", "administration", "system.manage"),
    Destination("admin-modules", "Modules", "administration", "system.manage"),
    Destination("admin-themes", "Themes", "administration", "system.manage", "Install and manage themes."),
    Destination("settings-event-webhooks", "Event webhooks", "settings"),
    Destination(
        "templates",
        "Templates",
        "library",
        "library.view",
        "Layouts, smart playlists and more from the registry.",
    ),
)
_DESTINATIONS = {d.id: d for d in DESTINATIONS}


def destinations(user: User, db: Session | None = None) -> list[Destination]:
    """The pages ``user`` may open; with ``db``, Time Machine and the Visualizer are left out while they're off for the
    server or them, Blends while they're off for the server, and Insights is called Statistics while it's off for the
    server or them."""
    found = [d for d in DESTINATIONS if d.permission is None or user.has_permission(d.permission)]
    if db is not None and not _time_machine_on(db, user):
        found = [d for d in found if d.id != "time-machine"]
    if db is not None and not _blends_on(db):
        found = [d for d in found if d.id != "blends"]
    if db is not None and not _visualizer_on(db, user):
        found = [d for d in found if d.id != "visualizer"]
    if db is not None and not insights_on(db, user):
        statistics = Destination("statistics", "Statistics", "library", "library.stream")
        found = [statistics if d.id == "statistics" else d for d in found]
    return found


def _time_machine_on(db: Session, user: User) -> bool:
    from sonara.services.timemachine import config, preferences

    return config.enabled(db) and preferences.enabled_for(db, user)


def insights_on(db: Session, user: User) -> bool:
    """Whether Sonara Insights is on for the server and the person (else Statistics is in its place)."""
    from sonara.services.insights import config, preferences

    return config.enabled(db) and preferences.get(db, user).enabled


def _visualizer_on(db: Session, user: User) -> bool:
    from sonara.services.visualizer import preferences

    return preferences.available(db, user)


def _blends_on(db: Session) -> bool:
    from sonara.services.blend import config

    return config.enabled(db)


# --- layouts and panels ---------------------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LeftPanel(_Strict):
    # "library": the Your Library sidebar (filters, sorts, folders, pins); "simple": the main pages and a plain
    # list of playlists under them
    style: Literal["library", "simple"] = "library"
    mode: Literal["collapsed", "compact", "standard", "expanded"] = "standard"
    view: Literal["list", "detailed", "grid"] = "list"
    width: int = Field(default=300, ge=72, le=720)


RIGHT_VIEWS = ("now_playing", "queue", "lyrics", "video", "details", "artist", "related", "history", "module")


class RightPanel(_Strict):
    open: bool = False
    view: Literal[
        "now_playing", "queue", "lyrics", "video", "details", "artist", "related", "history", "module"
    ] = "now_playing"
    module_panel: str | None = Field(default=None, pattern=r"^[a-z0-9._-]{1,64}:[a-z0-9._-]{1,40}$")
    width: int = Field(default=340, ge=260, le=640)


class LayoutConfig(_Strict):
    left: LeftPanel = Field(default_factory=LeftPanel)
    right: RightPanel = Field(default_factory=RightPanel)
    player: Literal["bar", "fullscreen"] = "bar"
    density: Literal["comfortable", "compact"] = "comfortable"
    # a built-in Home, or a module's page ("module:<module id>:<sidebar item>") used as Home
    home: str = Field(
        default="default",
        pattern=r"^(default|discovery|library|management|module:[a-z0-9][a-z0-9.-]{0,63}:[a-z0-9][a-z0-9_.-]{0,39})$",
    )


@dataclass(frozen=True, slots=True)
class Preset:
    id: str
    name: str
    description: str
    config: LayoutConfig


PRESETS: tuple[Preset, ...] = (
    Preset(
        "classic",
        "Classic",
        "Library on the left, Now Playing on the right, player at the bottom.",
        LayoutConfig(right=RightPanel(open=True)),
    ),
    Preset(
        "compact",
        "Compact",
        "A narrow library and denser lists; the right panel stays closed.",
        LayoutConfig(
            left=LeftPanel(mode="compact", width=240), right=RightPanel(open=False), density="compact"
        ),
    ),
    Preset(
        "library_focus",
        "Library Focus",
        "A wide library with details (descriptions, track counts, creators, last played).",
        LayoutConfig(
            left=LeftPanel(mode="expanded", view="detailed", width=440), right=RightPanel(open=False)
        ),
    ),
    Preset(
        "fullscreen_player",
        "Full-Screen Player",
        "The player takes the whole window; the library collapses to icons.",
        LayoutConfig(
            left=LeftPanel(mode="collapsed", width=72), right=RightPanel(open=False), player="fullscreen"
        ),
    ),
    Preset(
        "discovery_focus",
        "Discovery Focus",
        "Home leads with discovery; related music on the right.",
        LayoutConfig(
            left=LeftPanel(mode="compact", width=240),
            right=RightPanel(open=True, view="related"),
            home="discovery",
        ),
    ),
    Preset(
        "simple_sidebar",
        "Simple Sidebar",
        "The main pages and your playlists in a plain list on the left; the right panel stays closed.",
        LayoutConfig(left=LeftPanel(style="simple", width=240), right=RightPanel(open=False)),
    ),
    Preset(
        "management",
        "Music Management",
        "Home leads with imports, downloads and review queues.",
        LayoutConfig(right=RightPanel(open=False), home="management"),
    ),
)
_PRESETS = {p.id: p for p in PRESETS}


class LibraryPanel(_Strict):
    filter: Literal["all", "playlists", "albums", "artists", "genres", "folders", "downloads", "smart"] = (
        "all"
    )
    sort: Literal["custom", "recent_played", "recent_added", "alphabetical", "creator", "most_played"] = (
        "custom"
    )
    expanded_folders: list[uuid.UUID] = Field(default_factory=list, max_length=200)
    recent_open: bool = True  # the "Recently played" section of the sidebar is open


MOBILE_TABS = ("home", "search", "discover", "library", "now_playing", "rewind", "statistics", "history",
               "management")  # fmt: skip


class MobileNavPanel(_Strict):
    tabs: list[str] = Field(default_factory=lambda: ["home", "search", "discover", "library"], min_length=2,
                            max_length=5)  # fmt: skip

    @field_validator("tabs")
    @classmethod
    def _tabs(cls, value: list[str]) -> list[str]:
        unknown = [t for t in value if t not in MOBILE_TABS]
        if unknown:
            raise ValueError(f"unknown tabs: {', '.join(unknown)}")
        if len(set(value)) != len(value):
            raise ValueError("tabs must not repeat")
        return value


class TopNavPanel(_Strict):
    show_device_indicator: bool = True


# Phase 35 (B5): the Collections dashboard's widgets, in the order shown; ``hidden`` ones aren't shown.
COLLECTION_WIDGETS = ("counters", "recently_completed", "recently_discovered", "active_jobs", "milestones")


class CollectionsDashboardPanel(_Strict):
    widgets: list[str] = Field(
        default_factory=lambda: list(COLLECTION_WIDGETS), max_length=len(COLLECTION_WIDGETS)
    )
    hidden: list[str] = Field(default_factory=list, max_length=len(COLLECTION_WIDGETS))

    @field_validator("widgets", "hidden")
    @classmethod
    def _known(cls, value: list[str]) -> list[str]:
        unknown = [w for w in value if w not in COLLECTION_WIDGETS]
        if unknown:
            raise ValueError(f"unknown widgets: {', '.join(unknown)}")
        if len(set(value)) != len(value):
            raise ValueError("widgets must not repeat")
        return value


# Phase 37 (§53.33): the Watch overview's widgets = its metrics (services/watch/types.METRICS), in the order shown;
# ``hidden`` ones aren't shown. A widget whose metric isn't available on the server is left out by the page.
WATCH_WIDGETS = ("monitored_artists", "upcoming_releases", "releases_this_week", "newly_discovered_recordings",
                 "pending_approvals", "acquisition_opportunities", "recently_completed_releases",
                 "temporary_quality_fallbacks", "active_monitoring_jobs", "provider_failures", "deferred_jobs",
                 "monitoring_request_usage")  # fmt: skip


class WatchDashboardPanel(_Strict):
    widgets: list[str] = Field(default_factory=lambda: list(WATCH_WIDGETS), max_length=len(WATCH_WIDGETS))
    hidden: list[str] = Field(default_factory=list, max_length=len(WATCH_WIDGETS))

    @field_validator("widgets", "hidden")
    @classmethod
    def _known(cls, value: list[str]) -> list[str]:
        unknown = [w for w in value if w not in WATCH_WIDGETS]
        if unknown:
            raise ValueError(f"unknown widgets: {', '.join(unknown)}")
        if len(set(value)) != len(value):
            raise ValueError("widgets must not repeat")
        return value


PANELS: dict[str, type[_Strict]] = {
    "library": LibraryPanel,
    "mobile_nav": MobileNavPanel,
    "top_nav": TopNavPanel,
    "collections_dashboard": CollectionsDashboardPanel,
    "watch_dashboard": WatchDashboardPanel,
}


def _validate(model: type[_Strict], data: dict[str, Any], prefix: str = "") -> _Strict:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors: dict[str, list[str]] = {}
        for err in exc.errors():
            loc = ".".join(str(p) for p in (prefix, *err["loc"]) if p != "")
            errors.setdefault(loc or "body", []).append(err["msg"])
        raise ValidationFailed(errors) from exc


def presets() -> list[Preset]:
    return list(PRESETS)


def layouts(db: Session, user: User) -> list[UserWorkspaceLayout]:
    return list(db.scalars(select(UserWorkspaceLayout).where(UserWorkspaceLayout.user_id == user.id)
                           .order_by(func.lower(UserWorkspaceLayout.name))))  # fmt: skip


def active_layout(db: Session, user: User) -> UserWorkspaceLayout | None:
    """The saved layout that was applied last (the live layout may have changed since)."""
    return db.scalar(select(UserWorkspaceLayout).where(UserWorkspaceLayout.user_id == user.id,
                                                       UserWorkspaceLayout.active.is_(True)))  # fmt: skip


def _complete(raw: dict[str, Any] | None) -> dict[str, Any]:
    """A config completed with defaults (older rows keep working when fields are added)."""
    try:
        return LayoutConfig.model_validate(raw or {}).model_dump()
    except ValidationError:
        return LayoutConfig().model_dump()


def layout_config(layout: UserWorkspaceLayout | None) -> dict[str, Any]:
    return _complete(layout.config if layout else None)


LIVE = "_live_layout"  # the layout in use, kept apart from saved layouts


def live_config(db: Session, user: User) -> dict[str, Any]:
    row = db.get(UserPanelPreference, (user.id, LIVE))
    return _complete(row.settings if row else None)


def _set_live(db: Session, user: User, config: dict[str, Any]) -> dict[str, Any]:
    value = _validate(LayoutConfig, config, "config").model_dump()
    row = db.get(UserPanelPreference, (user.id, LIVE))
    if row is None:
        db.add(UserPanelPreference(user_id=user.id, panel=LIVE, settings=value))
    else:
        row.settings = value
    db.flush()
    return value


def _own_layout(db: Session, user: User, layout_id: uuid.UUID) -> UserWorkspaceLayout:
    layout = db.get(UserWorkspaceLayout, layout_id)
    if layout is None or layout.user_id != user.id:
        raise NotFound("Layout not found.")
    return layout


def _name_free(db: Session, user: User, name: str, exclude: uuid.UUID | None = None) -> str:
    value = name.strip()
    if not value or len(value) > 60:
        raise ValidationFailed({"name": ["must be 1-60 characters"]})
    query = select(UserWorkspaceLayout.id).where(UserWorkspaceLayout.user_id == user.id,
                                                 func.lower(UserWorkspaceLayout.name) == value.lower())  # fmt: skip
    if exclude is not None:
        query = query.where(UserWorkspaceLayout.id != exclude)
    if db.scalar(query) is not None:
        raise ValidationFailed({"name": ["you already have a layout with this name"]})
    return value


def _mark_active(db: Session, user: User, layout: UserWorkspaceLayout | None) -> None:
    for other in layouts(db, user):
        if other.active and (layout is None or other.id != layout.id):
            other.active = False
    db.flush()
    if layout is not None:
        layout.active = True
        db.flush()


def create_layout(db: Session, user: User, *, name: str, preset: str | None, config: dict[str, Any] | None,
                  activate: bool) -> UserWorkspaceLayout:  # fmt: skip
    """Save a layout: the given config, a preset, or (by default) a snapshot of the live layout."""
    if (db.scalar(select(func.count()).where(UserWorkspaceLayout.user_id == user.id)) or 0) >= MAX_LAYOUTS:
        raise Conflict(f"You can keep at most {MAX_LAYOUTS} layouts.")
    if preset is not None and preset not in _PRESETS:
        raise ValidationFailed({"preset": [f"unknown preset; one of {', '.join(_PRESETS)}"]})
    if config is not None:
        value = _validate(LayoutConfig, config, "config").model_dump()
    elif preset is not None:
        value = _PRESETS[preset].config.model_dump()
    else:
        value = live_config(db, user)
    layout = UserWorkspaceLayout(
        user_id=user.id, name=_name_free(db, user, name), preset=preset, config=value
    )
    db.add(layout)
    db.flush()
    if activate:
        _mark_active(db, user, layout)
        _set_live(db, user, value)
    _changed(db, user, "layout")
    return layout


def update_layout(db: Session, user: User, layout_id: uuid.UUID, *, name: str | None,
                  config: dict[str, Any] | None) -> UserWorkspaceLayout:  # fmt: skip
    """Rename a saved layout or change its config (applied right away when it is the active one)."""
    layout = _own_layout(db, user, layout_id)
    if name is not None:
        layout.name = _name_free(db, user, name, exclude=layout.id)
    if config is not None:
        layout.config = _validate(LayoutConfig, _merge(layout_config(layout), config), "config").model_dump()
        if layout.active:
            _set_live(db, user, layout.config)
    db.flush()
    _changed(db, user, "layout")
    return layout


def _merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Deep-merge a partial config (so resizing one panel only sends that panel's width)."""
    out = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def update_active(db: Session, user: User, config: dict[str, Any]) -> dict[str, Any]:
    """Change the live layout with a partial config (merged). Saved layouts are not touched."""
    value = _set_live(db, user, _merge(live_config(db, user), config))
    _changed(db, user, "layout")
    return value


def apply_preset(db: Session, user: User, preset: str) -> dict[str, Any]:
    """Use a preset as the live layout."""
    if preset not in _PRESETS:
        raise NotFound("Unknown preset.")
    value = _set_live(db, user, _PRESETS[preset].config.model_dump())
    _mark_active(db, user, None)
    _changed(db, user, "layout")
    return value


def activate_layout(db: Session, user: User, layout_id: uuid.UUID) -> UserWorkspaceLayout:
    """Use a saved layout as the live layout."""
    layout = _own_layout(db, user, layout_id)
    _mark_active(db, user, layout)
    _set_live(db, user, layout_config(layout))
    _changed(db, user, "layout")
    return layout


def delete_layout(db: Session, user: User, layout_id: uuid.UUID) -> None:
    """Delete a saved layout (the live layout stays as it is)."""
    db.delete(_own_layout(db, user, layout_id))
    db.flush()
    _changed(db, user, "layout")


def panels(db: Session, user: User) -> dict[str, dict[str, Any]]:
    stored = {p.panel: p.settings for p in db.scalars(select(UserPanelPreference)
                                                       .where(UserPanelPreference.user_id == user.id))}  # fmt: skip
    out = {}
    for name, model in PANELS.items():
        try:
            out[name] = model.model_validate(stored.get(name, {})).model_dump(mode="json")
        except ValidationError:
            out[name] = model().model_dump(mode="json")
    return out


def set_panel(db: Session, user: User, panel: str, settings: dict[str, Any]) -> dict[str, Any]:
    model = PANELS.get(panel)
    if model is None:
        raise NotFound(f"Unknown panel; one of {', '.join(PANELS)}.")
    current = panels(db, user)[panel]
    value = _validate(model, {**current, **settings}).model_dump(mode="json")
    row = db.get(UserPanelPreference, (user.id, panel))
    if row is None:
        db.add(UserPanelPreference(user_id=user.id, panel=panel, settings=value))
    else:
        row.settings = value
    db.flush()
    _changed(db, user, "panels")
    return value


def _changed(db: Session, user: User, what: str) -> None:
    events.after_commit(db, [user.id], "workspace.updated", {"what": what})


# --- library sidebar ------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Item:
    key: str
    # liked | playlist | smart_playlist | blend | folder | album | artist | genre | collection | page | module |
    # visualizer | wishlist | divider
    kind: str
    title: str
    id: uuid.UUID | None = None
    subtitle: str | None = None
    description: str | None = None
    artwork_url: str | None = None
    cover_urls: list[str] = field(default_factory=list)
    folder_id: uuid.UUID | None = None
    position: str | None = None
    pinned: bool = False
    pin_position: str | None = None
    creator: str | None = None
    is_owner: bool = False
    track_count: int | None = None
    duration_ms: int | None = None
    added_at: datetime | None = None
    last_played_at: datetime | None = None
    play_count: int = 0
    hidden: bool = False
    actions: list[str] = field(default_factory=list)
    destination: Destination | None = None
    year: int | None = None  # albums: release year
    followed: bool = False  # artists: followed for new releases
    saved: bool = False  # albums, artists and playlists: saved to the library (a favorite)
    _default: int = 0  # default order among siblings


def _key_id(key: str) -> uuid.UUID:
    return uuid.UUID(key.split(":", 1)[1])


def check_key(key: str) -> str:
    if not KEY.fullmatch(key):
        raise ValidationFailed({"key": ["not a library item key"]})
    return key


# Where plays come from that the library shows as an entry (``ListeningEvent.context_type``).
_PLAYED_FROM = ("playlist", "blend", "album", "artist", "liked")


def _play_stats(db: Session, user: User) -> dict[str, tuple[datetime | None, int]]:
    """Last played and play count per playing context (playlist, Blend, album, artist, liked) from listening events."""
    rows = db.execute(
        select(ListeningEvent.context_type, ListeningEvent.context_id, func.max(ListeningEvent.started_at),
               func.count().filter(ListeningEvent.counted.is_(True)))
        .where(ListeningEvent.user_id == user.id, ListeningEvent.context_type.in_(_PLAYED_FROM))
        .group_by(ListeningEvent.context_type, ListeningEvent.context_id)
    )  # fmt: skip
    out: dict[str, tuple[datetime | None, int]] = {}
    for ctype, cid, last, count in rows:
        key = "liked" if ctype == "liked" else f"{ctype}:{cid}"
        out[key] = (last, int(count or 0))
    return out


def _album_stats(
    db: Session, user: User, ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[datetime | None, int]]:
    if not ids:
        return {}
    rows = db.execute(
        select(Track.album_id, func.max(UserTrackStatistics.last_played_at), func.sum(UserTrackStatistics.play_count))
        .join(Track, Track.id == UserTrackStatistics.track_id)
        .where(UserTrackStatistics.user_id == user.id, Track.album_id.in_(ids))
        .group_by(Track.album_id)
    )  # fmt: skip
    return {aid: (last, int(count or 0)) for aid, last, count in rows if aid is not None}


def _album_sizes(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[int, int | None]]:
    """(tracks in the library, their total length in ms) per album."""
    if not ids:
        return {}
    rows = db.execute(
        select(Track.album_id, func.count(Track.id), func.sum(Track.duration_ms))
        .where(Track.album_id.in_(ids))
        .group_by(Track.album_id)
    )
    return {aid: (int(count), int(total) if total is not None else None) for aid, count, total in rows if aid}


def _artist_stats(
    db: Session, user: User, ids: list[uuid.UUID]
) -> dict[uuid.UUID, tuple[datetime | None, int]]:
    if not ids:
        return {}
    rows = db.execute(
        select(TrackArtist.artist_id, func.max(UserTrackStatistics.last_played_at),
               func.sum(UserTrackStatistics.play_count))
        .join(UserTrackStatistics, UserTrackStatistics.track_id == TrackArtist.track_id)
        .where(UserTrackStatistics.user_id == user.id, TrackArtist.artist_id.in_(ids), TrackArtist.role == "primary")
        .group_by(TrackArtist.artist_id)
    )  # fmt: skip
    return {aid: (last, int(count or 0)) for aid, last, count in rows}


def _blend_items(db: Session, user: User, rows: dict[str, UserSidebarItem]) -> list[Item]:
    """The Blends the user is in (Phase 42), like playlists. Archived and ended ones are only on the Blends page."""
    if not _blends_on(db):
        return []
    from sonara.schemas.library import artwork_url
    from sonara.services.blend import service

    blends = service.list_for(db, user, limit=500)
    counts = service.participant_counts(db, [b.id for b in blends])
    covers = service.cover_artwork_ids(db, blends)
    items = []
    for n, blend in enumerate(blends):
        people = counts[blend.id]["participants"]
        row = rows.get(f"blend:{blend.id}")
        # nothing to play before the first playlist
        play = ["play", "shuffle"] if blend.current_snapshot_id is not None else []
        items.append(Item(key=f"blend:{blend.id}", kind="blend", id=blend.id, title=blend.name,
                          subtitle=f"Blend · {people} participant{'' if people == 1 else 's'}",
                          description=blend.description or None, artwork_url=artwork_url(blend.artwork_id),
                          cover_urls=[u for u in map(artwork_url, covers.get(blend.id, [])) if u],
                          folder_id=row.folder_id if row is not None else None, added_at=blend.created_at,
                          actions=[*play, "pin", "move", "remove", "open"], _default=4000 + n))  # fmt: skip
    return items


def _visualizer_items(db: Session, user: User, rows: dict[str, UserSidebarItem]) -> list[Item]:
    """The Visualizer presets somebody added (Phase 44). One that is gone or no longer shared is kept but not shown."""
    if not rows or not _visualizer_on(db, user):
        return []
    from sonara.services.visualizer import presets

    found = presets.brief(db, user, [key.partition(":")[2] for key in rows])
    return [
        Item(key=f"visualizer:{b.ref}", kind="visualizer", id=b.id, title=b.name, subtitle="Visualizer preset",
             description=b.description or None, artwork_url=b.preview_url, added_at=rows[f"visualizer:{b.ref}"].created_at,
             actions=["pin", "remove", "open"], _default=8800 + n)
        for n, b in enumerate(sorted(found.values(), key=lambda b: b.name.casefold()))
    ]  # fmt: skip


def _collect(db: Session, user: User) -> list[Item]:
    """Every entry of the user's library (hidden ones included, marked)."""
    from sonara.api.v1._playlists import playlist_outs
    from sonara.schemas.library import artwork_url
    from sonara.services import playback
    from sonara.services import playlists as playlist_svc

    rows = {
        r.item_key: r for r in db.scalars(select(UserSidebarItem).where(UserSidebarItem.user_id == user.id))
    }
    pins = {p.item_key: p for p in db.scalars(select(UserPinnedCollection)
                                              .where(UserPinnedCollection.user_id == user.id))}  # fmt: skip
    favorites = {(f.entity_type, f.entity_id): f.created_at for f in db.scalars(
        select(Favorite).where(Favorite.user_id == user.id, Favorite.entity_type.in_(("album", "artist", "playlist")))
    )}  # fmt: skip
    plays = _play_stats(db, user)
    creator = user.has_permission("playlists.create")
    editor = user.has_permission("metadata.edit")
    items: list[Item] = []

    liked = Item(key="liked", kind="liked", title="Liked Songs", track_count=playback.liked_count(db, user),
                 actions=["play", "shuffle", "pin", "remove", "open"])  # fmt: skip
    items.append(liked)

    folders = playlist_svc.list_folders(db, user)
    for n, folder in enumerate(folders):
        items.append(Item(key=f"folder:{folder.id}", kind="folder", id=folder.id, title=folder.name,
                          folder_id=folder.parent_id, is_owner=True, added_at=folder.created_at, creator=user.display_name,
                          actions=["pin", "rename", "move", "delete", "open"], _default=n))  # fmt: skip

    member_of = select(PlaylistMember.playlist_id).where(PlaylistMember.user_id == user.id)
    saved = [eid for (etype, eid) in favorites if etype == "playlist"]
    candidates = list(db.scalars(
        select(Playlist).where(or_(Playlist.owner_id == user.id,
                                   Playlist.id.in_(member_of) & (Playlist.visibility != "private"),
                                   Playlist.id.in_(saved)))
        .order_by((Playlist.owner_id != user.id), Playlist.position, func.lower(Playlist.name))
    ))  # fmt: skip
    for n, out in enumerate(playlist_outs(db, user, candidates)):
        own = out.is_owner
        actions = ["play", "shuffle", "pin", "open"]
        if own:
            actions += ["rename", "edit", "move", "share", "delete"]
            if out.kind == "blend":  # Phase 42: one a Blend keeps is for its owner alone
                actions.remove("share")
        else:
            actions += ["remove"]
        if creator:
            actions.append("duplicate")
        added = None if own else favorites.get(("playlist", out.id))
        saved_playlist = ("playlist", out.id) in favorites
        items.append(Item(key=f"playlist:{out.id}", kind="smart_playlist" if out.kind == "smart" else "playlist",
                          id=out.id, title=out.name, description=out.description or None,
                          subtitle=f"Playlist · {out.owner.display_name}", artwork_url=out.artwork_url,
                          cover_urls=out.cover_urls, folder_id=out.folder_id if own else None,
                          creator=out.owner.display_name, is_owner=own, track_count=out.entry_count,
                          duration_ms=out.duration_ms, added_at=added or out.created_at, actions=actions,
                          saved=saved_playlist, _default=1000 + n))  # fmt: skip

    items += _blend_items(db, user, rows)

    album_ids = [eid for (etype, eid) in favorites if etype == "album"]
    album_stats = _album_stats(db, user, album_ids)
    album_sizes = _album_sizes(db, album_ids)
    albums = list(db.scalars(select(Album).where(Album.id.in_(album_ids)))) if album_ids else []
    albums.sort(key=lambda a: favorites[("album", a.id)], reverse=True)
    for n, album in enumerate(albums):
        last, count = album_stats.get(album.id, (None, 0))
        tracks, length = album_sizes.get(album.id, (album.total_tracks, None))
        items.append(Item(key=f"album:{album.id}", kind="album", id=album.id, title=album.title,
                          subtitle=f"Album · {album.album_artist.name}", creator=album.album_artist.name,
                          artwork_url=artwork_url(album.artwork_id), track_count=tracks, duration_ms=length,
                          year=album.release_year or album.original_year, saved=True,
                          added_at=favorites[("album", album.id)], last_played_at=last, play_count=count,
                          actions=["play", "shuffle", "pin", "remove", "open"] + (["edit"] if editor else []),
                          _default=5000 + n))  # fmt: skip

    # Artists saved to the library and artists followed for new releases (the artist page's Follow): one entry each,
    # marked as followed when they are.
    followed = {f.artist_id: f.created_at for f in db.scalars(
        select(FollowedArtist).where(FollowedArtist.user_id == user.id, FollowedArtist.artist_id.is_not(None),
                                     FollowedArtist.followed.is_(True)))
        if f.artist_id is not None}  # fmt: skip
    saved_artists = {eid: when for (etype, eid), when in favorites.items() if etype == "artist"}
    artist_ids = list(dict.fromkeys([*saved_artists, *followed]))
    artist_stats = _artist_stats(db, user, artist_ids)
    artists = list(db.scalars(select(Artist).where(Artist.id.in_(artist_ids)))) if artist_ids else []

    def artist_added(a: Artist) -> datetime:
        return min(d for d in (saved_artists.get(a.id), followed.get(a.id)) if d is not None)

    artists.sort(key=lambda a: (a.id not in saved_artists, -artist_added(a).timestamp()))
    artist_art = browse.artist_artwork_ids(db, [a.id for a in artists])
    for n, artist in enumerate(artists):
        last, count = artist_stats.get(artist.id, (None, 0))
        follows = artist.id in followed
        items.append(Item(key=f"artist:{artist.id}", kind="artist", id=artist.id, title=artist.name,
                          subtitle="Artist · Following" if follows else "Artist", creator=artist.name,
                          artwork_url=artwork_url(artist_art.get(artist.id)), added_at=artist_added(artist), last_played_at=last,
                          play_count=count, followed=follows, saved=artist.id in saved_artists,
                          actions=["play", "shuffle", "pin", "remove", "open"] + (["edit"] if editor else []),
                          _default=6000 + n))  # fmt: skip

    genre_ids = [_key_id(k) for k, r in rows.items() if k.startswith("genre:") and r.added]
    genres = list(db.scalars(select(Genre).where(Genre.id.in_(genre_ids)))) if genre_ids else []
    for n, genre in enumerate(sorted(genres, key=lambda g: g.name.casefold())):
        items.append(Item(key=f"genre:{genre.id}", kind="genre", id=genre.id, title=genre.name, subtitle="Genre",
                          added_at=rows[f"genre:{genre.id}"].created_at,
                          actions=["play", "shuffle", "pin", "remove", "open"], _default=7000 + n))  # fmt: skip

    allowed = {d.id: d for d in destinations(user, db)}
    for n, key in enumerate(sorted(k for k, r in rows.items() if k.startswith("page:") and r.added)):
        dest = allowed.get(key[5:])
        if dest is None:
            continue  # no longer allowed (or no longer exists): kept but not shown
        items.append(Item(key=key, kind="page", title=dest.title, subtitle=dest.group.capitalize(),
                          description=dest.description or None, destination=dest, added_at=rows[key].created_at,
                          actions=["pin", "remove", "open"], _default=8000 + n))  # fmt: skip

    # Phase 35 (B5): collections added to the library (pinned from a collection's page) that the user can still see
    collection_keys = {_key_id(k): r for k, r in rows.items() if k.startswith("collection:") and r.added}
    if collection_keys:
        from sonara.models import Collection
        from sonara.services.collections import access as collection_access

        visible_collections = db.scalars(
            select(Collection).where(
                Collection.id.in_(list(collection_keys)), collection_access.visible(user)
            )
        )
        for n, collection in enumerate(sorted(visible_collections, key=lambda c: c.name.casefold())):
            items.append(Item(key=f"collection:{collection.id}", kind="collection", id=collection.id, title=collection.name,
                              subtitle="Collection", description=collection.description, artwork_url=collection.artwork_url,
                              added_at=collection_keys[collection.id].created_at, actions=["pin", "remove", "open"],
                              _default=8500 + n))  # fmt: skip

    items += _visualizer_items(
        db, user, {k: r for k, r in rows.items() if k.startswith("visualizer:") and r.added}
    )

    from sonara.models import WishlistItem

    open_items = db.scalar(select(func.count()).where(WishlistItem.user_id == user.id,
                                                      WishlistItem.status.notin_(("added", "dismissed")))) or 0  # fmt: skip
    if open_items or ("wishlist" in rows and rows["wishlist"].added):
        items.append(Item(key="wishlist", kind="wishlist", title="Discovery wishlist", subtitle="Wishlist",
                          track_count=open_items, actions=["pin", "remove", "open"], _default=999))  # fmt: skip

    from sonara.services.modules import extensions

    for n, key in enumerate(sorted(k for k, r in rows.items() if k.startswith("module:") and r.added)):
        found = extensions.destination(db, user, key)
        if found is None:
            continue  # the module is off or gone, or the destination is not allowed: kept but not shown
        module, entry = found
        items.append(Item(key=key, kind="module", title=entry["title"], subtitle=module.name,
                          description=entry.get("description"), added_at=rows[key].created_at,
                          actions=["pin", "remove", "open"], _default=9000 + n))  # fmt: skip

    # Dividers: lines between entries at the top level, in custom order (a row each, nothing else to them).
    for n, key in enumerate(sorted(k for k, r in rows.items() if k.startswith("divider:") and r.added)):
        items.append(Item(key=key, kind="divider", title="Divider", added_at=rows[key].created_at, actions=["remove"],
                          _default=9500 + n))  # fmt: skip

    for item in items:
        row = rows.get(item.key)
        if row is not None:
            item.position = row.position
            item.hidden = row.hidden
        pin = pins.get(item.key)
        if pin is not None:
            item.pinned, item.pin_position = True, pin.position
            item.actions = ["unpin" if a == "pin" else a for a in item.actions]
        if item.key in plays:
            last, count = plays[item.key]
            item.last_played_at = max((d for d in (item.last_played_at, last) if d is not None), default=None)
            item.play_count = max(item.play_count, count)
    return items


def _matches(item: Item, flt: str) -> bool:
    if flt in ("all", "downloads"):
        # "Downloads" (available offline) is known to each device; the client filters this list.
        return flt == "all" or item.kind in (
            "liked",
            "playlist",
            "smart_playlist",
            "blend",
            "album",
            "folder",
        )
    if flt == "playlists":
        return item.kind in ("liked", "playlist", "smart_playlist", "blend", "folder")
    if flt == "folders":
        return item.kind == "folder" or (
            item.kind in ("playlist", "smart_playlist", "blend") and item.folder_id is not None
        )
    return (
        item.kind
        == {"albums": "album", "artists": "artist", "genres": "genre", "smart": "smart_playlist"}[flt]
    )


def _custom_order(items: list[Item]) -> list[Item]:
    positioned = sorted((i for i in items if i.position is not None), key=lambda i: i.position or "")
    rest = sorted((i for i in items if i.position is None), key=lambda i: i._default)
    return positioned + rest


def _sorted(items: list[Item], sort: str) -> list[Item]:
    if sort == "custom":
        return _custom_order(items)
    if sort == "recent_played":
        return sorted(items, key=lambda i: (i.last_played_at is None, -(i.last_played_at.timestamp())
                                            if i.last_played_at else 0, i.title.casefold()))  # fmt: skip
    if sort == "recent_added":
        return sorted(items, key=lambda i: (i.added_at is None, -(i.added_at.timestamp()) if i.added_at else 0,
                                            i.title.casefold()))  # fmt: skip
    if sort == "creator":
        return sorted(items, key=lambda i: ((i.creator or "￿").casefold(), i.title.casefold()))
    if sort == "most_played":
        return sorted(items, key=lambda i: (-i.play_count, i.title.casefold()))
    return sorted(items, key=lambda i: i.title.casefold())


def library(db: Session, user: User, *, flt: str = "all", sort: str = "custom", query: str | None = None,
            include_hidden: bool = False) -> list[Item]:  # fmt: skip
    """The library sidebar: pinned entries first (in pin order), then the rest in the chosen order.

    Entries inside folders keep their ``folder_id``; they are ordered among their siblings, so a client builds
    the tree by walking the list. With a search or a filter other than "all"/"playlists"/"folders", entries
    are listed flat (folder contents are included with their ``folder_id``).
    """
    if flt not in FILTERS:
        raise ValidationFailed({"filter": [f"one of {', '.join(FILTERS)}"]})
    if sort not in SORTS:
        raise ValidationFailed({"sort": [f"one of {', '.join(SORTS)}"]})
    # Dividers only mean something in your own order, with everything shown.
    dividers = flt == "all" and sort == "custom" and not query
    items = [i for i in _collect(db, user)
             if (include_hidden or not i.hidden) and _matches(i, flt) and (dividers or i.kind != "divider")]  # fmt: skip
    if query:
        needle = query.casefold().strip()
        items = [i for i in items if needle in i.title.casefold() or needle in (i.creator or "").casefold()]
    pinned = sorted((i for i in items if i.pinned), key=lambda i: i.pin_position or "")
    return pinned + _sorted([i for i in items if not i.pinned], sort)


def _find(items: list[Item], key: str) -> Item:
    for item in items:
        if item.key == key:
            return item
    raise NotFound("This item is not in your library.")


def _resolve(db: Session, user: User, key: str) -> Item:
    return _find(_collect(db, user), key)


def _row(db: Session, user: User, key: str) -> UserSidebarItem:
    row = db.get(UserSidebarItem, (user.id, key))
    if row is None:
        row = UserSidebarItem(user_id=user.id, item_key=key)
        db.add(row)
        db.flush()
    return row


def _folder_descendants(folders: list[PlaylistFolder], root: uuid.UUID) -> set[uuid.UUID]:
    children: dict[uuid.UUID | None, list[uuid.UUID]] = {}
    for f in folders:
        children.setdefault(f.parent_id, []).append(f.id)
    out, stack = set(), [root]
    while stack:
        current = stack.pop()
        for child in children.get(current, []):
            if child not in out:
                out.add(child)
                stack.append(child)
    return out


def _move_into(db: Session, user: User, item: Item, folder_id: uuid.UUID | None) -> None:
    from sonara.services import playlists as playlist_svc

    nests = item.kind == "blend" or (item.kind in ("playlist", "smart_playlist", "folder") and item.is_owner)
    if not nests:
        raise ValidationFailed(
            {"folder_id": ["only your own playlists and folders, and your Blends, can go into folders"]}
        )
    folders = playlist_svc.list_folders(db, user)
    by_id = {f.id: f for f in folders}
    if folder_id is not None and folder_id not in by_id:
        raise NotFound("Folder not found.")
    if item.kind == "folder":
        assert item.id is not None
        moved = by_id[item.id]
        if folder_id is not None and (
            folder_id == moved.id or folder_id in _folder_descendants(folders, moved.id)
        ):
            raise ValidationFailed({"folder_id": ["a folder cannot go inside itself"]})
        subtree = _folder_descendants(folders, moved.id)
        base = (by_id[folder_id].depth + 1) if folder_id is not None else 0
        deepest = max((by_id[f].depth - moved.depth for f in subtree), default=0)
        if base + deepest >= playlist_svc.MAX_FOLDER_DEPTH:
            raise ValidationFailed({"folder_id": [f"folders can be nested at most {playlist_svc.MAX_FOLDER_DEPTH} "
                                                  "levels deep"]})  # fmt: skip
        shift = base - moved.depth
        from sonara.services.vault import revisions_playlists

        revisions_playlists.capture_folder(db, moved, user, "Before it moved")
        moved.parent_id = folder_id
        for f in [moved, *(by_id[s] for s in subtree)]:
            f.depth += shift
    elif item.kind == "blend":
        _row(db, user, item.key).folder_id = folder_id
    else:
        playlist = db.get(Playlist, item.id)
        assert playlist is not None
        playlist_svc._revision(db, playlist, user, "Before it moved")
        playlist.folder_id = folder_id
    item.folder_id = folder_id
    db.flush()


def move(db: Session, user: User, key: str, *, before: str | None = None, after: str | None = None,
         folder_id: uuid.UUID | None = None, change_folder: bool = False, pinned: bool | None = None) -> None:  # fmt: skip
    """Put an entry before or after a sibling (no neighbour: at the end), optionally into another folder.

    Every entry can be reordered in custom order; only your own playlists and folders, and Blends, go into folders. Pinned
    entries move within the pinned group. ``pinned`` moves an entry into the pinned group (pinning it next to
    ``before``/``after``, which are then pinned entries) or out of it (unpinning it next to unpinned siblings),
    as dragging into or out of the pinned area does. Neighbours that never had a custom position get one first, in
    the order they are shown now.
    """
    # Collected once: building the library is the slow part of a move.
    items = _collect(db, user)
    item = _find(items, check_key(key))
    if pinned is True and not item.pinned:
        if item.kind == "divider":
            raise ValidationFailed({"pinned": ["dividers can't be pinned"]})
        _pin_row(db, user, key)
        item.pinned = True
    elif pinned is False and item.pinned:
        db.execute(delete(UserPinnedCollection).where(UserPinnedCollection.user_id == user.id,
                                                      UserPinnedCollection.item_key == key))  # fmt: skip
        db.flush()
        item.pinned, item.pin_position = False, None
    if item.pinned:
        _move_pin(db, user, key, before=before, after=after)
        _changed(db, user, "library")
        return
    if change_folder and folder_id != item.folder_id:
        _move_into(db, user, item, folder_id)
    siblings = _custom_order(
        [i for i in items if not i.pinned and i.folder_id == item.folder_id and i.key != key]
    )
    keys = [s.key for s in siblings]
    for ref in (before, after):
        if ref is not None and ref not in keys:
            raise ValidationFailed({"before" if ref == before else "after": ["not a sibling of this item"]})
    # Give every sibling a position, keeping the current order.
    previous: str | None = None
    for sibling in siblings:
        if sibling.position is None or (previous is not None and sibling.position <= previous):
            sibling.position = key_between(previous, None)
            _row(db, user, sibling.key).position = sibling.position
        previous = sibling.position
    if after is not None:
        index = keys.index(after) + 1
    elif before is not None:
        index = keys.index(before)
    else:
        index = len(keys)
    low = siblings[index - 1].position if index > 0 else None
    high = siblings[index].position if index < len(siblings) else None
    _row(db, user, key).position = key_between(low, high)
    db.flush()
    _changed(db, user, "library")


def _pins(db: Session, user: User) -> list[UserPinnedCollection]:
    return list(db.scalars(select(UserPinnedCollection).where(UserPinnedCollection.user_id == user.id)
                           .order_by(UserPinnedCollection.position)))  # fmt: skip


def _move_pin(db: Session, user: User, key: str, *, before: str | None, after: str | None) -> None:
    pins = [p for p in _pins(db, user) if p.item_key != key]
    keys = [p.item_key for p in pins]
    for ref in (before, after):
        if ref is not None and ref not in keys:
            raise ValidationFailed({"before" if ref == before else "after": ["not a pinned item"]})
    index = (
        keys.index(after) + 1
        if after is not None
        else keys.index(before)
        if before is not None
        else len(keys)
    )
    low = pins[index - 1].position if index > 0 else None
    high = pins[index].position if index < len(pins) else None
    row = db.get(UserPinnedCollection, (user.id, key))
    assert row is not None
    row.position = key_between(low, high)
    db.flush()


def _pin_row(db: Session, user: User, key: str) -> None:
    pins = _pins(db, user)
    if len(pins) >= MAX_PINS:
        raise Conflict(f"You can pin at most {MAX_PINS} items.")
    db.add(UserPinnedCollection(user_id=user.id, item_key=key,
                                position=key_between(None, pins[0].position if pins else None)))  # fmt: skip
    db.flush()


def pin(db: Session, user: User, key: str) -> None:
    """Pin an entry to the top of the library (newest pin first)."""
    item = _resolve(db, user, check_key(key))
    if item.pinned:
        return
    if item.kind == "divider":
        raise ValidationFailed({"key": ["dividers can't be pinned"]})
    _pin_row(db, user, key)
    _changed(db, user, "library")


def unpin(db: Session, user: User, key: str) -> None:
    db.execute(delete(UserPinnedCollection).where(UserPinnedCollection.user_id == user.id,
                                                  UserPinnedCollection.item_key == check_key(key)))  # fmt: skip
    _changed(db, user, "library")


def add(db: Session, user: User, key: str) -> None:
    """Add an entry to the library: a genre, page or saved album/artist/playlist, or show a hidden entry again."""
    from sonara.services import playback

    check_key(key)
    kind = key.split(":", 1)[0]
    if kind in ("album", "artist", "playlist"):
        if kind == "playlist":
            playlist = db.get(Playlist, _key_id(key))
            if playlist is not None and playlist.owner_id == user.id:
                _unhide(db, user, key)
                return
        playback.set_favorite(db, user, kind, _key_id(key), True)
        _unhide(db, user, key)
    elif kind == "genre":
        if db.get(Genre, _key_id(key)) is None:
            raise NotFound("Genre not found.")
        row = _row(db, user, key)
        row.added, row.hidden = True, False
    elif kind == "page":
        dest = {d.id: d for d in destinations(user, db)}.get(key[5:])
        if dest is None:
            raise NotFound("Unknown page.")
        row = _row(db, user, key)
        row.added, row.hidden = True, False
    elif kind in ("liked", "folder"):
        _unhide(db, user, key)
    elif kind == "blend":  # Phase 42: shows it again; joining is something else
        _resolve(db, user, key)
        _unhide(db, user, key)
    elif kind == "wishlist":
        row = _row(db, user, key)
        row.added, row.hidden = True, False
    elif kind == "collection":  # Phase 35 (B5)
        from sonara.models import Collection
        from sonara.services.collections import access as collection_access

        collection = db.get(Collection, _key_id(key))
        if collection is None or collection_access.access(db, user, collection) is None:
            raise NotFound("Collection not found.")
        row = _row(db, user, key)
        row.added, row.hidden = True, False
    elif kind == "visualizer":  # Phase 44
        from sonara.services.visualizer import presets

        ref = key.partition(":")[2]
        if not _visualizer_on(db, user) or ref not in presets.brief(db, user, [ref]):
            raise NotFound("Preset not found.")
        row = _row(db, user, key)
        row.added, row.hidden = True, False
    elif kind == "module":
        from sonara.services.modules import extensions

        if extensions.destination(db, user, key) is None:
            raise NotFound("This module destination is not available.")
        row = _row(db, user, key)
        row.added, row.hidden = True, False
    else:
        raise NotFound("This kind of item cannot be added.")
    db.flush()
    _changed(db, user, "library")


def add_divider(db: Session, user: User, *, before: str | None = None, after: str | None = None) -> Item:
    """A divider line at the top level of your library: next to ``before``/``after`` (top-level, unpinned entries),
    or above the first unpinned entry. Remove it like any entry."""
    items = _collect(db, user)
    if sum(1 for i in items if i.kind == "divider") >= MAX_DIVIDERS:
        raise Conflict(f"You can have at most {MAX_DIVIDERS} dividers.")
    top = _custom_order([i for i in items if not i.pinned and i.folder_id is None])
    for ref in (before, after):
        if ref is not None and ref not in {i.key for i in top}:
            raise ValidationFailed(
                {"before" if ref == before else "after": ["not an unpinned entry at the top level"]}
            )
    if before is None and after is None and top:
        before = top[0].key
    key = f"divider:{uuid.uuid4()}"
    row = _row(db, user, key)
    row.added = True
    db.flush()
    move(db, user, key, before=before, after=after)
    return _resolve(db, user, key)


def is_hidden(db: Session, user: User, key: str) -> bool:
    """Whether someone took an entry out of their library that would be in it otherwise (its page offers it again)."""
    row = db.get(UserSidebarItem, (user.id, key))
    return row is not None and row.hidden


def _unhide(db: Session, user: User, key: str) -> None:
    row = db.get(UserSidebarItem, (user.id, key))
    if row is not None:
        row.hidden = False


def remove(db: Session, user: User, key: str) -> None:
    """Take an entry out of the library sidebar. Never deletes music or playlists.

    Shortcuts are removed; saved albums, artists and playlists are unsaved (artists are unfollowed too);
    playlists shared with you, Blends, Liked Songs and the wishlist are hidden (add them back any time from "Add library
    shortcut", a Blend from its page: you stay in it). Your own playlists and folders are deleted or moved instead.
    """
    from sonara.services import playback

    item = _resolve(db, user, check_key(key))
    if item.kind in ("folder",) or (item.kind in ("playlist", "smart_playlist") and item.is_owner):
        raise Conflict("Your own playlists and folders stay in your library; move or delete them instead.")
    kind = key.split(":", 1)[0]
    if kind in ("album", "artist") or (kind == "playlist" and ("playlist", item.id) in _saved(db, user)):
        assert item.id is not None
        playback.set_favorite(db, user, kind, item.id, False)
        if kind == "artist":
            from sonara.services.external_discovery import following

            # unfollowed; monitoring continues (Phase 37: stop it on the artist's page or in Watch)
            for row in list(db.scalars(select(FollowedArtist).where(
                    FollowedArtist.user_id == user.id, FollowedArtist.artist_id == item.id,
                    FollowedArtist.followed.is_(True)))):  # fmt: skip
                following.stop_following(db, user, row)
        db.execute(
            delete(UserSidebarItem).where(UserSidebarItem.user_id == user.id, UserSidebarItem.item_key == key)
        )
    elif kind in ("genre", "page", "module", "divider", "collection"):
        db.execute(
            delete(UserSidebarItem).where(UserSidebarItem.user_id == user.id, UserSidebarItem.item_key == key)
        )
    else:
        _row(db, user, key).hidden = True
    db.execute(delete(UserPinnedCollection).where(UserPinnedCollection.user_id == user.id,
                                                  UserPinnedCollection.item_key == key))  # fmt: skip
    db.flush()
    _changed(db, user, "library")


def forget(db: Session, key: str, user_ids: Iterable[uuid.UUID] | None = None) -> int:
    """Take an entry that no longer exists for these people (None: for everybody) out of their sidebars and pins:
    item keys have no foreign key, so whoever deletes the thing calls this (a Blend that was deleted or left). Their
    open pages reload the library. Returns whose library changed (how many people)."""
    check_key(key)
    touched: set[uuid.UUID] = set()
    ids = None if user_ids is None else list(user_ids)
    if ids is not None and not ids:
        return 0
    for model in (UserSidebarItem, UserPinnedCollection):
        where = [model.item_key == key]
        if ids is not None:
            where.append(model.user_id.in_(ids))
        touched.update(db.scalars(delete(model).where(*where).returning(model.user_id)))
    if touched:
        events.after_commit(db, sorted(touched), "workspace.updated", {"what": "library"})
    return len(touched)


def like_tracks(
    db: Session, user: User, *, track_ids: list[uuid.UUID] | None = None, album_id: uuid.UUID | None = None
) -> int:
    """Add tracks (or an album's tracks) to Liked Songs, as dropping them on Liked Songs does. Returns how many
    weren't liked yet."""
    from sonara.services import playback

    if album_id is not None:
        if db.get(Album, album_id) is None:
            raise NotFound("Album not found.")
        ids = list(db.scalars(select(Track.id).where(Track.album_id == album_id)
                              .order_by(Track.disc_number.nulls_first(), Track.track_number.nulls_last())))  # fmt: skip
    else:
        ids = list(dict.fromkeys(track_ids or []))
    if not ids:
        raise ValidationFailed({"track_ids": ["send tracks or an album"]})
    known = set(db.scalars(select(Track.id).where(Track.id.in_(ids))))
    if album_id is None and len(known) != len(ids):
        raise NotFound("Track not found.")
    liked = set(db.scalars(select(Favorite.entity_id).where(Favorite.user_id == user.id, Favorite.entity_type == "track",
                                                           Favorite.entity_id.in_(ids))))  # fmt: skip
    added = [i for i in ids if i in known and i not in liked]
    for track_id in added:
        playback.set_favorite(db, user, "track", track_id, True)
    db.flush()
    return len(added)


def _saved(db: Session, user: User) -> set[tuple[str, uuid.UUID]]:
    return {(f.entity_type, f.entity_id) for f in db.scalars(select(Favorite).where(Favorite.user_id == user.id,
                                                                                   Favorite.entity_type == "playlist"))}  # fmt: skip


def recent(db: Session, user: User, limit: int = 12) -> list[Item]:
    """Recently played collections (playlists, Blends, albums, artists, Liked Songs), newest first."""
    rows = db.execute(
        select(ListeningEvent.context_type, ListeningEvent.context_id, func.max(ListeningEvent.started_at).label("last"))
        .where(ListeningEvent.user_id == user.id, ListeningEvent.context_type.in_(_PLAYED_FROM))
        .group_by(ListeningEvent.context_type, ListeningEvent.context_id)
        .order_by(func.max(ListeningEvent.started_at).desc())
        .limit(limit * 2)
    ).all()  # fmt: skip
    from sonara.api.v1._playlists import playlist_outs
    from sonara.schemas.library import artwork_url
    from sonara.services import playlists as playlist_svc

    out: list[Item] = []
    blends = {i.id: i for i in _blend_items(db, user, {})} if any(r[0] == "blend" for r in rows) else {}
    for ctype, cid, last in rows:
        item: Item | None = None
        if ctype == "liked":
            item = Item(key="liked", kind="liked", title="Liked Songs")
        elif ctype == "playlist" and cid is not None:
            playlist = db.get(Playlist, cid)
            if playlist is not None and playlist_svc.can_view(db, playlist, user):
                # As in Your Library: its own picture, or the mosaic of its albums' covers.
                shown = playlist_outs(db, user, [playlist])[0]
                item = Item(key=f"playlist:{cid}", kind="smart_playlist" if playlist.kind == "smart" else "playlist",
                            id=cid, title=playlist.name, creator=playlist.owner.display_name,
                            artwork_url=shown.artwork_url, cover_urls=shown.cover_urls)  # fmt: skip
        elif ctype == "blend" and cid is not None:
            item = blends.get(cid)
        elif ctype == "album" and cid is not None:
            album = db.get(Album, cid)
            if album is not None:
                item = Item(key=f"album:{cid}", kind="album", id=cid, title=album.title,
                            creator=album.album_artist.name, artwork_url=artwork_url(album.artwork_id))  # fmt: skip
        elif ctype == "artist" and cid is not None:
            artist = db.get(Artist, cid)
            if artist is not None:
                item = Item(key=f"artist:{cid}", kind="artist", id=cid, title=artist.name, creator=artist.name,
                            artwork_url=artwork_url(browse.artist_artwork_ids(db, [cid]).get(cid)))  # fmt: skip
        if item is not None:
            item.last_played_at = last
            item.actions = ["play", "shuffle", "open"]
            out.append(item)
        if len(out) >= limit:
            break
    return out
