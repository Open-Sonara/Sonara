"""WS: monitoring targets (§53.2; decisions 9): one person's intent to watch something other than an artist or a
release — a label, a composition (alternative versions), an artist's credits in chosen roles, a video channel, an
announcement feed, a discovery search, or a community module's target type. Each target is one
``monitoring_targets`` row (owner, stable id, profile, overrides, state) pointing at a shared
``external_catalog_references`` row: many people watching the same thing share one reference and one fetch, and each
gets their own matches (change events joined through ``provider``/``source_kind``/``source_id``).

References per kind (``ref_provider``, ``ref_kind``, ``ref_external_id``):

========== ============================================================ ==================================
kind       reference                                                    executor (owner)
========== ============================================================ ==================================
label      (``musicbrainz``, ``label``, label MBID)                     ``labels.check`` (WS)
composition(``musicbrainz``, ``work``, work MBID) or                    ``compositions.check`` (WS)
           (``local``, ``work``, composition id) without a work
credit_role(``musicbrainz``, ``credits``, artist MBID)                  ``collaborations.check`` (WS)
channel    (``youtube``, ``channel``, channel id)                       ``videos.check_channel`` (WM)
feed       (``feed``, ``feed``, SHA-256 of the normalized URL; the URL   ``feeds.check`` (WS)
           in the reference's ``url``)
search     (``musicbrainz`` or ``deezer``, ``search``, SHA-256 of the   ``searches.check`` (WS)
           canonical filters)
module     (the module's provider key, ``module``,                      ``module_targets.check`` (WS)
           ``<target type>:<SHA-256 of the canonical fields>``)
========== ============================================================ ==================================

Each kind's module exposes ``prepare(db, user, subject, filters) -> TargetDraft`` (validate and normalize the
kind-specific ``subject`` and ``filters`` of ``TargetIn``) and the executor ``check(db, ref, targets, budget) -> int``
(fetch once within the budget, store what was found through the shared writers, return the number of new matches;
raise to mark the reference failed — the caller isolates failures per reference; raise :class:`Deferred` when the
budget ran out, which keeps what was stored and leaves the reference due). A kind's module may also expose
``clean_filters(filters) -> dict`` so a target's filters can change without a new reference; searches and module
targets, whose filters *are* the reference, move to the new reference instead. Caps: ``usage.check_cap`` (WE).
Profiles: WP's ``profiles.resolve(db, user, target=…)`` and ``profiles.action_for``. Each owner of a reference gets their own matches through :func:`deliver` (their filters, their content
restrictions, ``watch.discovery_matched``, one notification per target and check). History: ``target_*`` actions;
real-time ``watch.monitoring_changed``. Nothing here deletes music.
"""

from __future__ import annotations

import importlib
import random
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Float, Select, and_, exists, func, or_, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.text import plain_text
from sonara.models import (
    Artist,
    CatalogChangeEvent,
    CollectionJob,
    ExternalCatalogReference,
    ExternalRecording,
    MonitoringTarget,
    User,
)
from sonara.models.collections import ACQUISITION_MODES, MONITORING_MODES
from sonara.providers.catalog.base import NotFoundError
from sonara.services.watch import base, clock, events, history, usage
from sonara.services.watch.base import Page
from sonara.services.watch.types import (
    ChangeEventView,
    InboxItem,
    InboxReason,
    ReferenceKey,
    RequestBudget,
    TargetView,
)

Executor = Callable[[Session, ExternalCatalogReference, list[MonitoringTarget], RequestBudget], int]
Preparer = Callable[[Session, User, dict[str, Any], dict[str, Any]], "TargetDraft"]

# kind -> (module under sonara.services.watch, prepare function, check function)
KIND_MODULES: dict[str, tuple[str, str, str]] = {
    "label": ("labels", "prepare", "check"),
    "composition": ("compositions", "prepare", "check"),
    "credit_role": ("collaborations", "prepare", "check"),
    "channel": ("videos", "prepare_channel", "check_channel"),
    "feed": ("feeds", "prepare", "check"),
    "search": ("searches", "prepare", "check"),
    "module": ("module_targets", "prepare", "check"),
}
# reference kinds a target kind uses (WE's artist/release pass never claims these)
REFERENCE_KINDS = {"label": "label", "composition": "work", "credit_role": "credits", "channel": "channel",
                   "feed": "feed", "search": "search", "module": "module"}  # fmt: skip
TARGET_KIND_OF = {ref_kind: kind for kind, ref_kind in REFERENCE_KINDS.items()}

KIND_TEXT = {
    "label": ("Label", "New releases on a record label (MusicBrainz)."),
    "composition": ("Composition", "New covers, remixes, nightcore and other versions of a song."),
    "credit_role": (
        "Credits",
        "An artist's work for others in the roles you choose (featured, producer, remixer…).",
    ),
    "channel": ("Video channel", "New uploads of a video channel (latest uploads only)."),
    "feed": ("Announcement feed", "Posts of an RSS or Atom feed, kept as unconfirmed announcements."),
    "search": (
        "Discovery search",
        "A saved catalog search (genre, label, type, dates, country) run once a day.",
    ),
    "module": ("Module target", "A kind of target an installed module adds."),
}
# minutes between checks of a reference (feeds, searches and module types: their settings; channels: WM's own)
INTERVALS = {"label": 24 * 60, "composition": 7 * 24 * 60, "credit_role": 7 * 24 * 60, "channel": 6 * 60}
EXPLICIT_PRIORITY = (
    50  # a reference people watch on purpose comes before speculative ones (enrollment, Radar)
)
RUN_LIMIT = 100  # references one pass looks at
RECENT_CHECK = timedelta(minutes=10)  # a manual refresh right after a check answers with the check
ACQUIRING_KINDS = ("composition", "channel")  # kinds whose matches can be wishlisted or acquired
_PAGES = {"composition": "/watch/compositions", "search": "/watch/searches"}
_URLISH = re.compile(r"\b(?:https?|ftp)://\S+", re.IGNORECASE)
# what external text (feed items, module items) must not carry into change events, events and notifications
_LINKISH = re.compile(r"(?:\b[a-z][a-z0-9+.\-]*://|\bwww\.)\S*", re.IGNORECASE)
MAX_OVERRIDES = 50


class Deferred(Exception):
    """An executor ran out of request budget: what it stored stays, the reference stays due, the pass moves on."""

    def __init__(self, matched: int = 0) -> None:
        super().__init__("The request budget ran out.")
        self.matched = matched


@dataclass(slots=True)
class TargetDraft:
    """A validated target before it's stored (what a kind's ``prepare`` returns)."""

    kind: str
    name: str  # plain text, at most 300 characters
    reference: ReferenceKey
    filters: dict[str, Any] = field(default_factory=dict)
    artist_id: uuid.UUID | None = None
    composition_id: uuid.UUID | None = None
    module_type: str | None = None
    reference_name: str | None = None  # the shared reference's display name
    reference_url: str | None = None  # feeds and channels only (validated through core/outbound)
    min_interval_minutes: int | None = None
    reference_details: dict[str, Any] = field(
        default_factory=dict
    )  # kept on the shared reference (no person)


@dataclass(slots=True)
class KindInfo:
    """A target kind as the create form shows it (``GET /watch/target-kinds``)."""

    kind: str
    module_type: str | None
    label: str
    description: str
    available: bool
    reason: str | None  # why it's unavailable (not built, provider not configured, turned off, …)
    count: int
    maximum: int
    fields: dict[str, Any] = field(default_factory=dict)  # module target types: their declared fields


@dataclass(slots=True)
class Match:
    """Something new a reference's check found, before it's handed to each owner (:func:`deliver`): the change event
    it was recorded as, its Discovery Inbox kind and key, what it is about, and ``facets`` the owners' filters test
    (version type, confidence, role, primary type, text)."""

    event_id: uuid.UUID
    item_key: str
    inbox_kind: str
    title: str
    release_group_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    music_video_id: uuid.UUID | None = None
    artist_id: uuid.UUID | None = None
    confidence: float | None = None
    explicit: bool | None = None
    facets: dict[str, Any] = field(default_factory=dict)


def preparer(kind: str) -> Preparer:
    """The ``prepare`` function of a kind (ValueError for an unknown kind)."""
    if kind not in KIND_MODULES:
        raise ValueError(f"unknown target kind {kind!r}")
    module, prepare, _ = KIND_MODULES[kind]
    fn: Preparer = getattr(importlib.import_module(f"sonara.services.watch.{module}"), prepare)
    return fn


def executor(kind: str) -> Executor:
    """The ``check`` function of a kind (ValueError for an unknown kind)."""
    if kind not in KIND_MODULES:
        raise ValueError(f"unknown target kind {kind!r}")
    module, _, check = KIND_MODULES[kind]
    fn: Executor = getattr(importlib.import_module(f"sonara.services.watch.{module}"), check)
    return fn


def _kind_module(kind: str) -> Any:
    return importlib.import_module(f"sonara.services.watch.{KIND_MODULES[kind][0]}")


# --- helpers ----------------------------------------------------------------------------------------------------------


def _need(user: User) -> None:
    if not user.has_permission("collections.use"):
        raise Forbidden(
            "You do not have permission to monitor music.", details={"missing": ["collections.use"]}
        )


def _own(db: Session, user: User, target_id: uuid.UUID, *, lock: bool = False) -> MonitoringTarget:
    stmt = select(MonitoringTarget).where(
        MonitoringTarget.id == target_id, MonitoringTarget.user_id == user.id
    )
    row = db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise NotFound("Monitoring target not found.")
    return row


def reference_of(db: Session, row: MonitoringTarget) -> ExternalCatalogReference | None:
    return db.get(ExternalCatalogReference, (row.ref_provider, row.ref_kind, row.ref_external_id))


def without_links(value: object, max_len: int) -> str:
    """External text as plain text with anything shaped like an address removed (``https://…``, ``www.…``): feed and
    module items reach change events, Discovery Inbox items, hook payloads and notifications, which never carry
    links. Empty when nothing else is left."""
    return plain_text(_LINKISH.sub(" ", plain_text(value, max(max_len * 4, 2000))), max_len)


def safe_error(message: object) -> str:
    """An error as people see it: plain text without addresses, at most 300 characters."""
    return plain_text(_URLISH.sub("(address)", str(message or "")), 300) or "The check failed."


def _source_clause(keys: Iterable[tuple[str, str, str]]) -> Any:
    keys = list(dict.fromkeys(keys))
    if not keys:
        return CatalogChangeEvent.id.is_(None)
    return tuple_(
        CatalogChangeEvent.provider, CatalogChangeEvent.source_kind, CatalogChangeEvent.source_id
    ).in_(keys)


def _key(row: MonitoringTarget) -> tuple[str, str, str]:
    return row.ref_provider, row.ref_kind, row.ref_external_id


def visible_artists(db: Session, user: User, artist_ids: Iterable[uuid.UUID | None]) -> set[uuid.UUID]:
    """Which of these library artists the person may see (content restrictions; WX22)."""
    from sonara.services import restrictions

    ids = {a for a in artist_ids if a is not None}
    if not ids or not restrictions.of(user).active:
        return ids
    with restrictions.scoped(db, user):
        return set(db.scalars(select(Artist.id).where(Artist.id.in_(ids))))


def _explicit(db: Session, recording_ids: Iterable[uuid.UUID | None]) -> set[uuid.UUID]:
    ids = {r for r in recording_ids if r is not None}
    if not ids:
        return set()
    return set(db.scalars(select(ExternalRecording.id).where(ExternalRecording.id.in_(ids),
                                                             ExternalRecording.explicit.is_(True))))  # fmt: skip


def allowed_events(db: Session, user: User, rows: list[CatalogChangeEvent]) -> list[CatalogChangeEvent]:
    """``rows`` without what the person's content restrictions hide: restricted library artists (by id, or by the
    MusicBrainz id of a hidden library artist), release groups they may not see (``releases.visible_clause``:
    all-explicit ones under ``hide_explicit`` too), explicit recordings when explicit music is hidden. Change events
    have no loader criteria, so this is applied explicitly."""
    from sonara.services import restrictions
    from sonara.services.watch import releases

    r = restrictions.of(user)
    if not r.active or not rows:
        return rows
    seen = visible_artists(db, user, [e.artist_id for e in rows])
    hidden_mbids = releases.hidden_mbids(
        db, user, [e.musicbrainz_artist_id for e in rows if e.artist_id is None]
    )
    groups = releases.visible_ids(db, user, [e.release_group_id for e in rows])
    explicit = _explicit(db, [e.external_recording_id for e in rows]) if r.hide_explicit else set()
    return [e for e in rows if (e.artist_id is None or e.artist_id in seen)
            and (e.artist_id is not None or e.musicbrainz_artist_id not in hidden_mbids)
            and (e.release_group_id is None or e.release_group_id in groups)
            and (e.external_recording_id is None or e.external_recording_id not in explicit)]  # fmt: skip


def _allowed_matches(db: Session, user: User, matches: list[Match]) -> list[Match]:
    """What one check found, without what the person's restrictions hide (as :func:`allowed_events`)."""
    from sonara.services import restrictions
    from sonara.services.watch import releases

    r = restrictions.of(user)
    if not r.active or not matches:
        return matches
    seen = visible_artists(db, user, [m.artist_id for m in matches])
    groups = releases.visible_ids(db, user, [m.release_group_id for m in matches])
    events_by_id = {e.id: e for e in db.scalars(select(CatalogChangeEvent).where(
        CatalogChangeEvent.id.in_([m.event_id for m in matches])))}  # fmt: skip
    hidden_mbids = releases.hidden_mbids(db, user, [e.musicbrainz_artist_id for e in events_by_id.values()
                                                    if e.artist_id is None])  # fmt: skip
    explicit = _explicit(db, [m.external_recording_id for m in matches]) if r.hide_explicit else set()

    def mbid_ok(m: Match) -> bool:
        event = events_by_id.get(m.event_id)
        return event is None or event.artist_id is not None or event.musicbrainz_artist_id not in hidden_mbids

    return [m for m in matches if (m.artist_id is None or m.artist_id in seen)
            and not (r.hide_explicit and m.explicit)
            and (m.release_group_id is None or m.release_group_id in groups) and mbid_ok(m)
            and (m.external_recording_id is None or m.external_recording_id not in explicit)]  # fmt: skip


def _url_of(row: MonitoringTarget, ref: ExternalCatalogReference | None) -> str | None:
    return ref.url if ref is not None and row.kind in ("feed", "channel") else None


def _view(db: Session, row: MonitoringTarget, ref: ExternalCatalogReference | None = None, *,
          count: int | None = None) -> TargetView:  # fmt: skip
    ref = ref if ref is not None else reference_of(db, row)
    view = TargetView.from_row(row, ref)
    if view.last_error:
        view.last_error = safe_error(view.last_error)
    view.matches = count
    view.url = _url_of(row, ref)
    return view


def _match_stmt(row: MonitoringTarget) -> Select[CatalogChangeEvent]:
    """A target's matches in SQL: its reference's change events and its own filters."""
    stmt = select(CatalogChangeEvent).where(CatalogChangeEvent.provider == row.ref_provider,
                                            CatalogChangeEvent.source_kind == row.ref_kind,
                                            CatalogChangeEvent.source_id == row.ref_external_id)  # fmt: skip
    return stmt.where(_filter_clause(row))


def _filter_clause(row: MonitoringTarget) -> Any:
    """The target's own filters on its reference's change events (``details`` carries the facets). Events recorded
    as history and never offered (``details.offered`` false: a feed's back catalog, an artist's older credits, a
    version already in the library) aren't matches."""
    filters = row.filters or {}
    details = CatalogChangeEvent.details
    parts: list[Any] = [details["offered"].astext.is_distinct_from("false")]
    if row.kind == "composition":
        if filters.get("types"):
            parts.append(details["version_type"].astext.in_(list(filters["types"])))
        if filters.get("min_confidence") is not None:
            confidence = func.coalesce(details["match_confidence"].astext.cast(Float()), 0)
            parts.append(confidence >= float(filters["min_confidence"]))
    elif row.kind == "label":
        if filters.get("primary_types"):
            parts.append(details["primary_type"].astext.in_(list(filters["primary_types"])))
        if filters.get("date_from"):
            parts.append(details["date"].astext >= str(filters["date_from"]))
    elif row.kind == "credit_role" and filters.get("roles"):
        parts.append(details["role"].astext.in_(list(filters["roles"])))
    elif row.kind == "feed" and filters.get("keywords"):
        words = [str(w) for w in filters["keywords"]]
        parts.append(or_(*[or_(CatalogChangeEvent.title.ilike(f"%{_like(w)}%", escape="\\"),
                               details["summary"].astext.ilike(f"%{_like(w)}%", escape="\\")) for w in words]))  # fmt: skip
    return and_(*parts)


def _like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def accepts(row: MonitoringTarget, match: Match) -> bool:
    """The same filters as :func:`_filter_clause`, for a match not yet read back."""
    filters = row.filters or {}
    facets = match.facets
    if row.kind == "composition":
        if filters.get("types") and facets.get("version_type") not in filters["types"]:
            return False
        if filters.get("min_confidence") is not None and float(facets.get("confidence") or 0) < float(
            filters["min_confidence"]
        ):
            return False
    elif row.kind == "label":
        if filters.get("primary_types") and facets.get("primary_type") not in filters["primary_types"]:
            return False
        if filters.get("date_from") and not (facets.get("date") or "") >= str(filters["date_from"]):
            return False
    elif row.kind == "credit_role" and filters.get("roles"):
        return facets.get("role") in filters["roles"]
    elif row.kind == "feed" and filters.get("keywords"):
        text = f"{match.title} {facets.get('summary') or ''}".casefold()
        return any(str(w).casefold() in text for w in filters["keywords"])
    return True


def _count(db: Session, row: MonitoringTarget) -> int:
    return int(db.scalar(select(func.count()).select_from(_match_stmt(row).subquery())) or 0)


def _sync_priority(db: Session, ref: ExternalCatalogReference) -> None:
    """The reference's priority: explicit targets first, the most important active target's priority on top."""
    top = db.scalar(select(func.max(MonitoringTarget.priority)).where(
        MonitoringTarget.ref_provider == ref.provider, MonitoringTarget.ref_kind == ref.kind,
        MonitoringTarget.ref_external_id == ref.external_id, MonitoringTarget.state == "active"))  # fmt: skip
    ref.priority = EXPLICIT_PRIORITY + int(top or 0) if top is not None else 0


def _reference(db: Session, draft: TargetDraft, *, due: bool = True) -> ExternalCatalogReference:
    """The target's shared reference, created when missing; ``due`` (an active target) schedules a first check now
    when it was never checked. A paused target's new reference waits unscheduled until the target is resumed."""
    key = draft.reference
    ref = db.get(ExternalCatalogReference, (key.provider, key.kind, key.external_id))
    if ref is None:
        ref = ExternalCatalogReference(provider=key.provider, kind=key.kind, external_id=key.external_id,
                                       state="pending", next_refresh_at=clock.now() if due else None,
                                       details={})  # fmt: skip
        db.add(ref)
    if draft.reference_name and not ref.name:
        ref.name = plain_text(draft.reference_name, 500)
    if draft.reference_url and not ref.url:
        ref.url = draft.reference_url
    if draft.artist_id is not None and ref.artist_id is None:
        ref.artist_id = draft.artist_id
    details = dict(ref.details or {})
    for name, value in draft.reference_details.items():
        details.setdefault(name, value)
    if draft.min_interval_minutes is not None:
        details["min_interval_minutes"] = int(draft.min_interval_minutes)
    ref.details = details
    if due and (
        ref.next_refresh_at is None or (ref.checked_at is None and ref.next_refresh_at > clock.now())
    ):
        ref.next_refresh_at = clock.now()
    db.flush()
    return ref


def _overrides(value: Any) -> dict[str, Any]:
    import json

    if not isinstance(value, dict):
        raise ValidationFailed({"overrides": ["an object"]})
    if len(value) > MAX_OVERRIDES or len(json.dumps(value, default=str)) > 8000:
        raise ValidationFailed({"overrides": [f"at most {MAX_OVERRIDES} settings"]})
    return dict(value)


def _modes(user: User, kind: str, monitoring: str | None, acquisition: str | None) -> None:
    if monitoring is not None and monitoring not in MONITORING_MODES:
        raise ValidationFailed({"monitoring": ["not a monitoring mode"]})
    if acquisition is None:
        return
    if acquisition not in ACQUISITION_MODES:
        raise ValidationFailed({"acquisition_mode": ["not an acquisition mode"]})
    if acquisition not in ("disabled", "suggest") and kind not in ACQUIRING_KINDS:
        raise ValidationFailed({"acquisition_mode": ["this kind of target finds releases and news, not recordings "
                                                     "to acquire: use disabled or suggest"]})  # fmt: skip
    if acquisition == "auto" and not user.has_permission("acquisition.request"):
        raise Forbidden("You do not have permission to request downloads.",
                        details={"missing": ["acquisition.request"]})  # fmt: skip


def _profile(db: Session, user: User, profile_id: Any) -> uuid.UUID | None:
    if profile_id is None:
        return None
    from sonara.services.collections import monitoring

    return monitoring.usable_profile(db, user, uuid.UUID(str(profile_id))).id


def _changed(db: Session, row: MonitoringTarget) -> None:
    events.publish(db, [row.user_id], "watch.monitoring_changed", {"target_id": row.id, "state": row.state})
    if row.kind == "composition":  # smart playlists may filter on "Composition you monitor"
        from sonara.services.discovery import smart

        smart.mark_dirty(db, owner_id=row.user_id)


# --- kinds --------------------------------------------------------------------------------------------------------


def _musicbrainz_off(db: Session) -> str | None:
    from sonara.providers.catalog import registry
    from sonara.services.providers import disabled

    if "musicbrainz" in disabled(db):
        return "An administrator turned MusicBrainz off."
    provider = registry.get("musicbrainz")
    if provider is None or not provider.available():
        return "MusicBrainz isn't available on this server."
    return None


def kinds(db: Session, user: User) -> list[KindInfo]:
    """Every target kind (and installed module target type) with availability, the person's count and cap."""
    from sonara.services.watch import module_targets

    _need(user)
    cfg = base.settings(db)
    mb_off = _musicbrainz_off(db)
    out: list[KindInfo] = []
    for kind in ("composition", "label", "credit_role", "search", "feed", "channel"):
        reason: str | None = None
        if kind in ("label", "credit_role") and mb_off:
            reason = mb_off
        elif kind == "composition" and not _version_sources(db):
            reason = "No music service that can search recordings is set up."
        elif kind == "channel" and not cfg.channel_feeds_enabled:
            reason = "An administrator turned video channels off."
        label, description = KIND_TEXT[kind]
        out.append(KindInfo(kind, None, label, description, reason is None, reason,
                            usage.count(db, user.id, kind), int(getattr(cfg, usage.CAP_SETTINGS[kind]))))  # fmt: skip
    module_count = usage.count(db, user.id, "module")
    module_max = int(cfg.max_module_targets_per_user)
    for spec in module_targets.types(db):
        out.append(KindInfo("module", spec["module_type"], spec["label"], spec["description"] or spec["module_name"],
                            True, None, module_count, module_max, dict(spec["fields"])))  # fmt: skip
    return out


def _version_sources(db: Session) -> bool:
    from sonara.providers.catalog.base import Capability
    from sonara.services.external_discovery import sources

    try:
        return any(
            s.provider is not None and s.provider.supports(Capability.TRACK_SEARCH)
            for s in sources.available(db)
        )
    except Exception:
        return False


# --- CRUD ---------------------------------------------------------------------------------------------------------


def create(db: Session, user: User, data: dict[str, Any], *, origin: str = "user",
           paused: str | None = None) -> TargetView:  # fmt: skip
    """Create a target from ``TargetIn`` (``kind``, ``subject``, ``filters``, ``name``, ``profile_id``,
    ``overrides``, ``monitoring``, ``acquisition_mode``, ``priority``; ``module_type`` for kind module). Needs
    ``collections.use``; within the caps; idempotent per (person, reference): an archived one is revived (keeping
    its first origin). ``origin``: who made it (``user``, ``flow`` for a workflow's action, ``migration``; never from
    the request body). ``paused`` (a pause reason: ``imported`` for Sonara Migration) creates it paused, never
    "active, then paused" (MX4): no check is scheduled for it, and an existing target keeps its state. Records
    ``target_created``."""
    _need(user)
    kind = str(data.get("kind") or "")
    if kind not in KIND_MODULES:
        raise ValidationFailed({"kind": ["not a kind of target"]})
    subject = dict(data.get("subject") or {})
    if kind == "module":
        subject["module_type"] = data.get("module_type")
    monitoring = data.get("monitoring") or "future"
    acquisition = data.get("acquisition_mode") or "disabled"
    _modes(user, kind, monitoring, acquisition)
    overrides = _overrides(data.get("overrides") or {})
    profile_id = _profile(db, user, data.get("profile_id"))
    draft = preparer(kind)(db, user, subject, dict(data.get("filters") or {}))
    key = draft.reference
    row = db.scalar(select(MonitoringTarget).where(
        MonitoringTarget.user_id == user.id, MonitoringTarget.kind == kind, MonitoringTarget.ref_provider == key.provider,
        MonitoringTarget.ref_kind == key.kind, MonitoringTarget.ref_external_id == key.external_id,
    ).with_for_update())  # fmt: skip
    if row is not None and row.state != "archived":
        return _view(db, row, count=_count(db, row))
    usage.check_cap(db, user, kind)
    name = (
        plain_text(data.get("name") or draft.name, 300) or plain_text(draft.name, 300) or KIND_TEXT[kind][0]
    )
    if row is None:
        row = MonitoringTarget(user_id=user.id, kind=kind, ref_provider=key.provider, ref_kind=key.kind,
                               ref_external_id=key.external_id)  # fmt: skip
        db.add(row)
    row.name, row.filters, row.module_type = name, dict(draft.filters), draft.module_type
    row.artist_id, row.composition_id = draft.artist_id, draft.composition_id
    row.profile_id, row.overrides, row.monitoring, row.acquisition_mode = (
        profile_id,
        overrides,
        monitoring,
        acquisition,
    )
    row.priority = int(data.get("priority") or 0)
    if paused is not None:
        row.state, row.paused_reason, row.paused_at, row.archived_at = "paused", paused, clock.now(), None
    else:
        row.state, row.paused_reason, row.paused_at, row.archived_at = "active", None, None, None
    row.origin = row.origin or origin
    db.flush()
    ref = _reference(db, draft, due=paused is None)
    _sync_priority(db, ref)
    history.record(db, "target_created", user_id=user.id, actor_id=user.id,
                   details={"target_id": str(row.id), "kind": kind, "target_kind": kind, "name": name,
                            "origin": row.origin})  # fmt: skip
    _changed(db, row)
    return _view(db, row, ref, count=_count(db, row))


def list_targets(db: Session, user: User, *, kind: str | None = None, state: str | None = None,
                 q: str | None = None, limit: int = 50, cursor: str | None = None) -> Page[TargetView]:  # fmt: skip
    """The person's targets (archived only when asked by ``state``), newest first."""
    _need(user)
    stmt = select(MonitoringTarget).where(MonitoringTarget.user_id == user.id)
    if kind:
        stmt = stmt.where(MonitoringTarget.kind == kind)
    stmt = stmt.where(MonitoringTarget.state == state if state else MonitoringTarget.state != "archived")
    if q and q.strip():
        stmt = stmt.where(MonitoringTarget.name.ilike(f"%{_like(q.strip())}%", escape="\\"))
    if cursor:
        at, last = decode_cursor(cursor, 2)
        try:
            when, last_id = datetime.fromisoformat(str(at)), uuid.UUID(str(last))
        except ValueError as exc:
            raise ValidationFailed({"cursor": ["invalid cursor"]}) from exc
        stmt = stmt.where(tuple_(MonitoringTarget.created_at, MonitoringTarget.id) < tuple_(when, last_id))
    limit = max(1, min(int(limit), 200))
    rows = list(
        db.scalars(
            stmt.order_by(MonitoringTarget.created_at.desc(), MonitoringTarget.id.desc()).limit(limit + 1)
        )
    )
    more = len(rows) > limit
    rows = rows[:limit]
    keys = {_key(r) for r in rows}
    refs = {(r.provider, r.kind, r.external_id): r for r in db.scalars(select(ExternalCatalogReference).where(
        tuple_(ExternalCatalogReference.provider, ExternalCatalogReference.kind,
               ExternalCatalogReference.external_id).in_(list(keys))))} if keys else {}  # fmt: skip
    from sonara.services import restrictions

    counted = not restrictions.of(user).active
    items = [_view(db, r, refs.get(_key(r)), count=_count(db, r) if counted else None) for r in rows]
    nxt = encode_cursor([rows[-1].created_at.isoformat(), str(rows[-1].id)]) if more and rows else None
    return Page(items, nxt)


def get(db: Session, user: User, target_id: uuid.UUID) -> TargetView:
    """One of the person's targets (NotFound for anyone else's)."""
    _need(user)
    row = _own(db, user, target_id)
    from sonara.services import restrictions

    return _view(db, row, count=None if restrictions.of(user).active else _count(db, row))


def update(db: Session, user: User, target_id: uuid.UUID, changes: dict[str, Any]) -> TargetView:
    """Change ``name``, ``filters``, ``profile_id``, ``overrides``, ``monitoring``, ``acquisition_mode`` or
    ``priority`` (``TargetPatch``). Records ``target_updated``."""
    _need(user)
    row = _own(db, user, target_id, lock=True)
    if row.state == "archived":
        raise Conflict("This target is archived. Create it again to monitor it.")
    _modes(user, row.kind, changes.get("monitoring"), changes.get("acquisition_mode"))
    changed: list[str] = []
    old_ref = reference_of(db, row)
    if "name" in changes and changes["name"] is not None:
        name = plain_text(changes["name"], 300)
        if not name:
            raise ValidationFailed({"name": ["enter a name"]})
        row.name = name
        changed.append("name")
    if "filters" in changes and changes["filters"] is not None:
        _new_filters(db, user, row, dict(changes["filters"]))
        changed.append("filters")
    if "profile_id" in changes:
        row.profile_id = _profile(db, user, changes["profile_id"])
        changed.append("profile_id")
    if "overrides" in changes and changes["overrides"] is not None:
        row.overrides = _overrides(changes["overrides"])
        changed.append("overrides")
    for name in ("monitoring", "acquisition_mode"):
        if changes.get(name) is not None:
            setattr(row, name, changes[name])
            changed.append(name)
    if changes.get("priority") is not None:
        row.priority = int(changes["priority"])
        changed.append("priority")
    db.flush()
    ref = reference_of(db, row)
    for each in {id(r): r for r in (old_ref, ref) if r is not None}.values():
        _sync_priority(db, each)
    if changed:
        history.record(db, "target_updated", user_id=user.id, actor_id=user.id,
                       details={"target_id": str(row.id), "kind": row.kind, "name": row.name, "fields": changed})  # fmt: skip
        _changed(db, row)
    return _view(db, row, ref, count=_count(db, row))


def _new_filters(db: Session, user: User, row: MonitoringTarget, filters: dict[str, Any]) -> None:
    module = _kind_module(row.kind)
    clean = getattr(module, "clean_filters", None)
    if clean is not None:
        row.filters = clean(filters)
        return
    if row.kind not in ("search", "module"):
        raise ValidationFailed(
            {"filters": ["this kind of target can't change its filters: create a new one"]}
        )
    subject = {"module_type": row.module_type} if row.kind == "module" else {}
    draft = preparer(row.kind)(db, user, subject, filters)
    key = draft.reference
    if (key.provider, key.kind, key.external_id) != _key(row):
        clash = db.scalar(select(MonitoringTarget.id).where(
            MonitoringTarget.user_id == user.id, MonitoringTarget.kind == row.kind, MonitoringTarget.id != row.id,
            MonitoringTarget.ref_provider == key.provider, MonitoringTarget.ref_kind == key.kind,
            MonitoringTarget.ref_external_id == key.external_id))  # fmt: skip
        if clash is not None:
            raise Conflict("You already have a target with these filters.", details={"target_id": str(clash)})
        row.ref_provider, row.ref_kind, row.ref_external_id = key.provider, key.kind, key.external_id
        _reference(db, draft)
    row.filters = dict(draft.filters)


def pause(db: Session, user: User, target_id: uuid.UUID) -> TargetView:
    """Pause (reason ``person``): no checks, no notifications; matches kept."""
    _need(user)
    row = _own(db, user, target_id, lock=True)
    if row.state == "archived":
        raise Conflict("This target is archived.")
    if row.state == "active":
        _pause(db, row, "person", actor_id=user.id)
    return _view(db, row, count=_count(db, row))


def _pause(db: Session, row: MonitoringTarget, reason: str, *, actor_id: uuid.UUID | None) -> None:
    row.state, row.paused_reason, row.paused_at = "paused", reason, clock.now()
    db.flush()
    ref = reference_of(db, row)
    if ref is not None:
        _sync_priority(db, ref)
    history.record(db, "target_paused", user_id=row.user_id, actor_id=actor_id,
                   details={"target_id": str(row.id), "kind": row.kind, "name": row.name, "reason": reason})  # fmt: skip
    events.emit_user(db, "watch.monitoring_paused", row.user_id,
                     {"target_id": row.id, "name": row.name, "reason": reason})  # fmt: skip
    _changed(db, row)


def resume(db: Session, user: User, target_id: uuid.UUID) -> TargetView:
    """Resume a paused target (a ``cap`` pause only when there's room)."""
    _need(user)
    row = _own(db, user, target_id, lock=True)
    if row.state == "archived":
        raise Conflict("This target is archived. Create it again to monitor it.")
    if row.state == "paused":
        cfg = base.settings(db)
        for counted, setting in (
            (row.kind, usage.CAP_SETTINGS[row.kind]),
            ("targets", "max_targets_per_user"),
        ):
            maximum = int(getattr(cfg, setting))
            if usage.count(db, user.id, counted) > maximum:
                raise Conflict(f"You can {usage.CAP_LABELS[counted].format(n=maximum)}. Archive another one first.",
                               details={"limit": setting, "maximum": maximum})  # fmt: skip
        row.state, row.paused_reason, row.paused_at = "active", None, None
        ref = reference_of(db, row)
        if ref is not None:
            _sync_priority(db, ref)
            if ref.next_refresh_at is None or ref.next_refresh_at < clock.now():
                ref.next_refresh_at = clock.now()
        history.record(db, "target_resumed", user_id=user.id, actor_id=user.id,
                       details={"target_id": str(row.id), "kind": row.kind, "name": row.name})  # fmt: skip
        events.emit_user(db, "watch.monitoring_resumed", user.id, {"target_id": row.id, "name": row.name})
        _changed(db, row)
    return _view(db, row, count=_count(db, row))


def archive(db: Session, user: User, target_id: uuid.UUID) -> None:
    """``DELETE /watch/targets/{id}``: archive (``state`` archived, ``archived_at`` now). Nothing acquired is
    removed; the shared reference stays while anyone else uses it."""
    _need(user)
    row = _own(db, user, target_id, lock=True)
    if row.state == "archived":
        return
    row.state, row.archived_at, row.paused_reason, row.paused_at = "archived", clock.now(), None, None
    db.flush()
    ref = reference_of(db, row)
    if ref is not None:
        _sync_priority(db, ref)
    history.record(db, "target_archived", user_id=user.id, actor_id=user.id,
                   details={"target_id": str(row.id), "kind": row.kind, "name": row.name})  # fmt: skip
    _changed(db, row)


def refresh(db: Session, user: User, target_id: uuid.UUID) -> CollectionJob | dict[str, Any]:
    """Check this target soon: a ``watch_refresh`` job (key ``watch:target:<id>``) answered with 202, or
    ``{"checked_at": …}`` when its reference was just checked."""
    from sonara.services.collections import jobs

    _need(user)
    row = _own(db, user, target_id)
    if row.state != "active":
        raise Conflict("Resume this target before you check it.")
    ref = reference_of(db, row)
    recent = RECENT_CHECK
    if row.kind == "search":  # a search runs at most once per interval, however it's asked for
        recent = timedelta(hours=int(base.settings(db).search_min_interval_hours))
    if ref is not None and ref.checked_at is not None and ref.checked_at >= clock.now() - recent:
        return {"checked_at": ref.checked_at}
    job, _ = jobs.create(db, "watch_refresh", collection=None, user=user, params={"target_id": str(row.id)},
                         job_key=f"watch:target:{row.id}")  # fmt: skip
    return job


def matches(db: Session, user: User, target_id: uuid.UUID, *, limit: int = 50,
            cursor: str | None = None) -> Page[ChangeEventView]:  # fmt: skip
    """What this target found (change events from its reference), newest first."""
    _need(user)
    row = _own(db, user, target_id)
    stmt = _match_stmt(row)
    if cursor:
        at, last = decode_cursor(cursor, 2)
        try:
            when, last_id = datetime.fromisoformat(str(at)), uuid.UUID(str(last))
        except ValueError as exc:
            raise ValidationFailed({"cursor": ["invalid cursor"]}) from exc
        stmt = stmt.where(
            tuple_(CatalogChangeEvent.observed_at, CatalogChangeEvent.id) < tuple_(when, last_id)
        )
    limit = max(1, min(int(limit), 200))
    rows = list(db.scalars(stmt.order_by(CatalogChangeEvent.observed_at.desc(), CatalogChangeEvent.id.desc())
                           .limit(limit + 1)))  # fmt: skip
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = encode_cursor([rows[-1].observed_at.isoformat(), str(rows[-1].id)]) if more and rows else None
    return Page([ChangeEventView.from_row(e) for e in allowed_events(db, user, rows)], nxt)


# --- delivering matches -------------------------------------------------------------------------------------------


def _action(db: Session, user: User, row: MonitoringTarget, discovery_type: str) -> str:
    """What the target's profile chain says to do with a discovery (WP's ``profiles.action_for``)."""
    from sonara.services.watch import profiles

    return str(profiles.action_for(profiles.resolve(db, user, target=row), discovery_type))


def _notify(db: Session, user: User, row: MonitoringTarget, mine: list[Match], kind: str) -> None:
    from sonara.services.watch import notify

    first = mine[0]
    title = plain_text(
        f"{row.name}: {first.title}" if len(mine) == 1 else f"{row.name}: {len(mine)} new", 200
    )
    body = plain_text("; ".join(m.title for m in mine[:3]), 500) if len(mine) > 1 else None
    data: dict[str, Any] = {"target_id": str(row.id), "target_kind": row.kind, "count": len(mine)}
    if first.release_group_id is not None:
        data["release_group_id"] = str(first.release_group_id)
    link = f"/watch/releases/{first.release_group_id}" if first.release_group_id else _PAGES.get(row.kind,
                                                                                                    "/watch/targets")  # fmt: skip
    notify.send(db, user, kind, subject_key=first.item_key, title=title, body=body, variant=f"target:{row.id}",
                link=link, data=data)  # fmt: skip


def deliver(db: Session, targets: list[MonitoringTarget], found: list[Match], *, discovery_type: str = "release",
            notify_kind: str = "discovery", accept: Callable[[MonitoringTarget, Match], bool] | None = None,
            limit_of: Callable[[MonitoringTarget], int] | None = None) -> dict[uuid.UUID, list[Match]]:  # fmt: skip
    """Hand what one check found to each target that watches the reference: the target's filters (:func:`accepts`,
    or ``accept``), its owner's content restrictions, at most ``watch.max_discoveries_per_refresh`` each (and
    ``limit_of(target)``; ``found`` comes best first). Every match
    raises ``watch.discovery_matched`` for its owner; each target with matches gets ``last_matched_at``, a
    ``target_matched`` history row, one notification (unless its profile says ignore) and ``watch.discoveries_changed``.
    Returns the matches per target id."""
    if not found or not targets:
        return {}
    cap = int(base.settings(db).max_discoveries_per_refresh)
    people = {u.id: u for u in db.scalars(select(User).where(User.id.in_({t.user_id for t in targets})))}
    out: dict[uuid.UUID, list[Match]] = {}
    for row in targets:
        user = people.get(row.user_id)
        if (
            user is None
            or not user.is_active
            or not user.has_permission("collections.use")
            or row.state != "active"
        ):
            continue
        test = accept or accepts
        mine = _allowed_matches(db, user, [m for m in found if test(row, m)])
        mine = mine[: min(cap, limit_of(row)) if limit_of is not None else cap]
        if not mine:
            continue
        for m in mine:
            events.emit_user(db, "watch.discovery_matched", user.id, {
                "target_id": row.id, "target_kind": row.kind, "item_key": m.item_key,
                "release_group_id": m.release_group_id, "external_recording_id": m.external_recording_id,
                "music_video_id": m.music_video_id, "title": m.title, "confidence": m.confidence})  # fmt: skip
        row.last_matched_at = clock.now()
        history.record(db, "target_matched", user_id=user.id,
                       details={"target_id": str(row.id), "target_kind": row.kind, "kind": row.kind,
                                "name": row.name, "count": len(mine)})  # fmt: skip
        if _action(db, user, row, discovery_type) != "ignore":
            _notify(db, user, row, mine, notify_kind)
        events.publish(db, [user.id], "watch.discoveries_changed",
                       {"count": len(mine), "kinds": sorted({m.inbox_kind for m in mine})})  # fmt: skip
        out[row.id] = mine
    return out


def owners(db: Session, ref: ExternalCatalogReference) -> list[MonitoringTarget]:
    """The active targets that watch ``ref`` (any person), most important first."""
    return list(db.scalars(select(MonitoringTarget).where(
        MonitoringTarget.ref_provider == ref.provider, MonitoringTarget.ref_kind == ref.kind,
        MonitoringTarget.ref_external_id == ref.external_id, MonitoringTarget.state == "active",
    ).order_by(MonitoringTarget.priority.desc(), MonitoringTarget.created_at)))  # fmt: skip


# --- the pass -----------------------------------------------------------------------------------------------------


def _interval(db: Session, ref: ExternalCatalogReference, kind: str) -> int:
    cfg = base.settings(db)
    if kind == "feed":
        return int(cfg.feed_interval_minutes)
    if kind == "search":
        return int(cfg.search_min_interval_hours) * 60
    if kind == "module":
        return max(60, int((ref.details or {}).get("min_interval_minutes") or 360))
    return INTERVALS.get(kind, 24 * 60)


def next_check(db: Session, ref: ExternalCatalogReference, kind: str, now: datetime) -> datetime:
    """After a check: the kind's interval (never shorter: a search runs at most once a day) plus up to
    ``watch.jitter_pct`` so references checked together spread out."""
    minutes = _interval(db, ref, kind)
    jitter = int(base.settings(db).jitter_pct)
    return now + timedelta(minutes=minutes * (1 + random.uniform(0, jitter / 100)))  # noqa: S311 - not security


def _backoff(db: Session, ref: ExternalCatalogReference, now: datetime) -> datetime:
    cfg = base.settings(db)
    minutes = min(
        cfg.backoff_max_hours * 60, cfg.backoff_min_minutes * 2 ** min(max(ref.failures - 1, 0), 12)
    )
    return now + timedelta(minutes=minutes)


def budget_provider(ref: ExternalCatalogReference) -> str | None:
    """The provider a reference's check spends first (None: several, the executor asks for each)."""
    if ref.kind == "feed":
        return "feeds"
    if ref.kind == "work":
        return None
    return ref.provider


def check_reference(db: Session, ref: ExternalCatalogReference, budget: RequestBudget) -> dict[str, int]:
    """Check one reference for every active target that watches it, in a savepoint: success schedules the next
    check, :class:`Deferred` keeps what was stored and leaves it due, a failure is recorded on the reference (backoff,
    plain-text error without addresses) and rolled back. Returns ``{checked, matched, failed, deferred}``."""
    out = {"checked": 0, "matched": 0, "failed": 0, "deferred": 0}
    kind = TARGET_KIND_OF.get(ref.kind)
    if kind is None:
        return out
    rows = owners(db, ref)
    if not rows:
        return out
    provider = budget_provider(ref)
    if provider is not None and (budget.blocked(provider) or budget.left(provider) <= 0):
        out["deferred"] += 1
        return out
    now = clock.now()
    before = ref.next_refresh_at
    savepoint = db.begin_nested()
    try:
        found = executor(kind)(db, ref, rows, budget)
    except Deferred as stop:
        savepoint.commit()
        ref.last_attempt_at = now
        out["deferred"] += 1
        out["matched"] += stop.matched
        return out
    except NotFoundError as exc:
        savepoint.rollback()
        ref.state, ref.last_error, ref.last_attempt_at = "not_found", safe_error(exc), now
        ref.failures = min((ref.failures or 0) + 1, 32000)
        ref.next_refresh_at = now + timedelta(days=7)
        out["failed"] += 1
        return out
    except Exception as exc:
        savepoint.rollback()
        ref.failures = min((ref.failures or 0) + 1, 32000)
        ref.last_error, ref.last_attempt_at = safe_error(exc), now
        ref.state = "error" if ref.fetched_at is None else ref.state
        ref.next_refresh_at = _backoff(db, ref, now)
        out["failed"] += 1
        return out
    savepoint.commit()
    ref.state, ref.failures, ref.last_error = "ok", 0, None
    ref.checked_at = ref.last_attempt_at = now
    ref.fetched_at = now
    if ref.next_refresh_at is None or ref.next_refresh_at == before or ref.next_refresh_at <= now:
        ref.next_refresh_at = next_check(db, ref, kind, now)
    out["checked"] += 1
    out["matched"] += int(found or 0)
    return out


def enforce_caps(db: Session) -> int:
    """Pause (reason ``cap``) the newest active targets of anyone over a cap an administrator lowered; never deletes.
    Returns how many were paused."""
    cfg = base.settings(db)
    counts: dict[uuid.UUID, dict[str, int]] = {}
    for user_id, kind, n in db.execute(select(MonitoringTarget.user_id, MonitoringTarget.kind, func.count())
                                       .where(MonitoringTarget.state != "archived")
                                       .group_by(MonitoringTarget.user_id, MonitoringTarget.kind)):  # fmt: skip
        counts.setdefault(user_id, {})[kind] = int(n)
    paused = 0
    for user_id, per_kind in counts.items():
        limits = [(kind, int(getattr(cfg, usage.CAP_SETTINGS[kind]))) for kind, n in per_kind.items()
                  if kind in usage.CAP_SETTINGS and n > int(getattr(cfg, usage.CAP_SETTINGS[kind]))]  # fmt: skip
        if sum(per_kind.values()) > int(cfg.max_targets_per_user):
            limits.append(("", int(cfg.max_targets_per_user)))
        for kind, maximum in limits:
            stmt = select(MonitoringTarget).where(
                MonitoringTarget.user_id == user_id, MonitoringTarget.state != "archived"
            )
            if kind:
                stmt = stmt.where(MonitoringTarget.kind == kind)
            rows = list(db.scalars(stmt.order_by(MonitoringTarget.created_at, MonitoringTarget.id)))
            for row in rows[maximum:]:
                if row.state == "active":
                    _pause(db, row, "cap", actor_id=None)
                    paused += 1
    return paused


def run_due(db: Session, budget: RequestBudget) -> dict[str, int]:
    """WE's pass calls this: claim due target references (``kind`` in :data:`REFERENCE_KINDS`, ``next_refresh_at``
    passed, used by an active target), most important first, and run each kind's executor within ``budget`` with a
    savepoint per reference (a failure marks that reference and goes on). Stops when the budget is empty (the rest
    stays due). Returns ``{"checked", "matched", "failed", "deferred"}``."""
    result = {"checked": 0, "matched": 0, "failed": 0, "deferred": 0, "paused": enforce_caps(db)}
    now = clock.now()
    used = exists().where(MonitoringTarget.ref_provider == ExternalCatalogReference.provider,
                          MonitoringTarget.ref_kind == ExternalCatalogReference.kind,
                          MonitoringTarget.ref_external_id == ExternalCatalogReference.external_id,
                          MonitoringTarget.state == "active")  # fmt: skip
    due = list(db.scalars(select(ExternalCatalogReference).where(
        ExternalCatalogReference.kind.in_(sorted(set(REFERENCE_KINDS.values()))),
        or_(ExternalCatalogReference.next_refresh_at.is_(None), ExternalCatalogReference.next_refresh_at <= now), used,
    ).order_by(ExternalCatalogReference.priority.desc(), ExternalCatalogReference.next_refresh_at.asc().nulls_first())
        .limit(RUN_LIMIT).with_for_update(skip_locked=True)))  # fmt: skip
    for index, ref in enumerate(due):
        if budget.empty:
            result["deferred"] += len(due) - index
            break
        for name, n in check_reference(db, ref, budget).items():
            result[name] += n
    return result


def request_budget(db: Session) -> RequestBudget:
    """A manual check's request budget: the monitoring pass's (``schedule.budget``: the global catalog budget,
    per-provider daily caps and 429 blocks)."""
    from sonara.services.watch import schedule

    return schedule.budget(db)


def run_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """The ``watch_refresh`` job: check one target's reference now (``params.target_id``) within a fresh budget."""
    try:
        target_id = uuid.UUID(str((job.params or {}).get("target_id")))
    except ValueError:
        return {"skipped": "no_target"}
    row = db.get(MonitoringTarget, target_id)
    if row is None or row.state != "active":
        return {"skipped": "not_active"}
    ref = reference_of(db, row)
    if ref is None:
        return {"skipped": "no_reference"}
    result = check_reference(db, ref, request_budget(db))
    if job.created_by_id is not None:
        events.publish(db, [job.created_by_id], "watch.progress",
                       {"job_id": job.id, "kind": job.kind, "state": "completed", "progress": 1.0})  # fmt: skip
    return {**result, "target_id": str(row.id)}


# --- the Discovery Inbox ------------------------------------------------------------------------------------------

INBOX_KINDS = ("label", "composition", "search", "feed", "module")
_REASONS = {
    "label": ("monitors_label", "On {name}, a label you monitor."),
    "composition": ("monitors_composition", "A version of {name}, a composition you monitor."),
    "search": ("search_match", "Matches your discovery search {name}."),
    "feed": ("monitors_feed", "Posted on {name}, a feed you watch. Unconfirmed."),
    "module": ("module_target", "Found by {name}."),
}


def inbox_kind(row: MonitoringTarget, event: CatalogChangeEvent) -> tuple[str, str]:
    """(Discovery Inbox kind, stable item key) of one of a target's change events."""
    from sonara.services.watch.types import item_key

    if row.kind == "label" and event.release_group_id is not None:
        return "label_release", item_key("rg", event.release_group_id)
    if row.kind == "composition" and event.external_recording_id is not None:
        return "alternative_version", item_key("ext", event.external_recording_id)
    if row.kind in ("search", "module"):
        if event.release_group_id is not None:
            return "search_match", item_key("rg", event.release_group_id)
        if event.external_recording_id is not None:
            return "search_match", item_key("ext", event.external_recording_id)
    return "announcement", item_key("change", event.id)


def _actions(user: User, kind: str, event: CatalogChangeEvent) -> list[str]:
    acts: list[str] = []
    if event.external_recording_id is not None:
        acts.append("wishlist")
        if user.has_permission("acquisition.request"):
            acts.append("acquire")
    if event.release_group_id is not None:
        acts += ["monitor_release", "remind"]
    if kind == "alternative_version":
        acts.append("monitor_composition")
    return [*acts, "dismiss", "snooze", "ignore", "done"]


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``targets``: what the person's targets found (kinds ``label_release``,
    ``alternative_version``, ``search_match``, ``announcement`` for feeds; item keys ``rg:<id>``, ``ext:<id>`` or
    ``change:<id>``)."""
    if not user.has_permission("collections.use"):
        return []
    rows = list(db.scalars(select(MonitoringTarget).where(MonitoringTarget.user_id == user.id,
                                                          MonitoringTarget.state != "archived",
                                                          MonitoringTarget.kind.in_(INBOX_KINDS))))  # fmt: skip
    if not rows or limit <= 0:
        return []
    by_key: dict[tuple[str, str, str], list[MonitoringTarget]] = {}
    for row in rows:
        by_key.setdefault(_key(row), []).append(row)
    oldest = min(r.created_at for r in rows) - timedelta(minutes=1)
    stmt = select(CatalogChangeEvent).where(_source_clause(by_key), CatalogChangeEvent.observed_at >= oldest)
    if since is not None:
        stmt = stmt.where(CatalogChangeEvent.observed_at >= since)
    found = list(db.scalars(stmt.order_by(CatalogChangeEvent.observed_at.desc()).limit(limit * 3)))
    out: dict[str, InboxItem] = {}
    for event in allowed_events(db, user, found):
        key = (event.provider or "", event.source_kind or "", event.source_id or "")
        for row in by_key.get(key, []):
            if event.observed_at < row.created_at - timedelta(minutes=1) or not _event_accepted(row, event):
                continue
            kind, ikey = inbox_kind(row, event)
            if ikey in out:
                break
            code, text = _REASONS.get(row.kind, ("monitoring_target", "Found by {name}."))
            details = event.details or {}
            subtitle = plain_text(details.get("subtitle") or details.get("artist") or row.name, 300) or None
            out[ikey] = InboxItem(
                item_key=ikey, kind=kind, title=event.title or row.name, subtitle=subtitle, source="targets",
                observed_at=event.observed_at, reasons=[InboxReason(code, text.format(name=row.name))],
                actions=_actions(user, kind, event), playable=bool(details.get("owned_track_id")),
                release_group_id=event.release_group_id, artist_id=event.artist_id,
                musicbrainz_artist_id=event.musicbrainz_artist_id, external_recording_id=event.external_recording_id,
                music_video_id=event.music_video_id, target_id=row.id, change_event_id=event.id,
                details={"target_kind": row.kind, "confidence": event.confidence,
                         **{k: details[k] for k in ("version_type", "match_confidence", "primary_type") if k in details}},
            )  # fmt: skip
            break
        if len(out) >= limit:
            break
    return list(out.values())


def _event_accepted(row: MonitoringTarget, event: CatalogChangeEvent) -> bool:
    details = event.details or {}
    if details.get("offered") is False:
        return False  # recorded as history, never offered
    match = Match(event.id, "", "", event.title or "", facets={
        "version_type": details.get("version_type"), "confidence": details.get("match_confidence"),
        "primary_type": details.get("primary_type"), "date": details.get("date"), "role": details.get("role"),
        "summary": details.get("summary")})  # fmt: skip
    return accepts(row, match)


__all__ = ["KIND_MODULES", "REFERENCE_KINDS", "Deferred", "KindInfo", "Match", "TargetDraft", "archive", "create",
           "deliver", "executor", "get", "inbox_items", "kinds", "list_targets", "matches", "owners", "pause",
           "preparer", "refresh", "resume", "run_due", "run_job", "update"]  # fmt: skip
