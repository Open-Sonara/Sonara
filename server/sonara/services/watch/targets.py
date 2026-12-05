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
raise to mark the reference failed — the caller isolates failures per reference). Caps: ``usage.check_cap`` (WE).
Profiles: WP's ``profiles.resolve(db, user, target=…)``. History: ``target_*`` actions; real-time
``watch.monitoring_changed``. Nothing here deletes music.
"""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import CollectionJob, ExternalCatalogReference, MonitoringTarget, User
from sonara.services.watch.base import Page, not_built
from sonara.services.watch.types import ChangeEventView, InboxItem, ReferenceKey, RequestBudget, TargetView

Executor = Callable[[Session, ExternalCatalogReference, list[MonitoringTarget], RequestBudget], int]
Preparer = Callable[[Session, User, dict[str, Any], dict[str, Any]], "TargetDraft"]

# kind -> (module under sonara.services.watch, prepare function, check function); fixed here so no builder edits
# another's file. A kind whose module raises NotSupported is listed as unavailable.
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


def preparer(kind: str) -> Preparer:
    """The ``prepare`` function of a kind (ValueError for an unknown kind)."""
    module, prepare, _ = KIND_MODULES[kind]
    fn: Preparer = getattr(importlib.import_module(f"sonara.services.watch.{module}"), prepare)
    return fn


def executor(kind: str) -> Executor:
    """The ``check`` function of a kind (ValueError for an unknown kind)."""
    module, _, check = KIND_MODULES[kind]
    fn: Executor = getattr(importlib.import_module(f"sonara.services.watch.{module}"), check)
    return fn


def kinds(db: Session, user: User) -> list[KindInfo]:
    """Every target kind (and installed module target type) with availability, the person's count and cap."""
    not_built("Monitoring targets")


def create(db: Session, user: User, data: dict[str, Any]) -> TargetView:
    """Create a target from ``TargetIn`` (``kind``, ``subject``, ``filters``, ``name``, ``profile_id``,
    ``overrides``, ``monitoring``, ``acquisition_mode``, ``priority``; ``module_type`` for kind module). Needs
    ``collections.use``; within the caps; idempotent per (person, reference): an archived one is revived. Records
    ``target_created``."""
    not_built("Monitoring targets")


def list_targets(db: Session, user: User, *, kind: str | None = None, state: str | None = None,
                 q: str | None = None, limit: int = 50, cursor: str | None = None) -> Page[TargetView]:  # fmt: skip
    """The person's targets (archived only when asked by ``state``), newest first."""
    not_built("Monitoring targets")


def get(db: Session, user: User, target_id: uuid.UUID) -> TargetView:
    """One of the person's targets (NotFound for anyone else's)."""
    not_built("Monitoring targets")


def update(db: Session, user: User, target_id: uuid.UUID, changes: dict[str, Any]) -> TargetView:
    """Change ``name``, ``filters``, ``profile_id``, ``overrides``, ``monitoring``, ``acquisition_mode`` or
    ``priority`` (``TargetPatch``). Records ``target_updated``."""
    not_built("Monitoring targets")


def pause(db: Session, user: User, target_id: uuid.UUID) -> TargetView:
    """Pause (reason ``person``): no checks, no notifications; matches kept."""
    not_built("Monitoring targets")


def resume(db: Session, user: User, target_id: uuid.UUID) -> TargetView:
    """Resume a paused target (a ``cap`` pause only when there's room)."""
    not_built("Monitoring targets")


def archive(db: Session, user: User, target_id: uuid.UUID) -> None:
    """``DELETE /watch/targets/{id}``: archive (``state`` archived, ``archived_at`` now). Nothing acquired is
    removed; the shared reference stays while anyone else uses it."""
    not_built("Monitoring targets")


def refresh(db: Session, user: User, target_id: uuid.UUID) -> CollectionJob | dict[str, Any]:
    """Check this target soon: a ``watch_refresh`` job (key ``watch:target:<id>``) answered with 202, or
    ``{"checked_at": …}`` when its reference was just checked."""
    not_built("Monitoring targets")


def matches(db: Session, user: User, target_id: uuid.UUID, *, limit: int = 50,
            cursor: str | None = None) -> Page[ChangeEventView]:  # fmt: skip
    """What this target found (change events from its reference), newest first."""
    not_built("Monitoring targets")


def run_due(db: Session, budget: RequestBudget) -> dict[str, int]:
    """WE's pass calls this: claim due target references (``kind`` in :data:`REFERENCE_KINDS`, ``next_refresh_at``
    passed, used by an active target), most important first, and run each kind's executor within ``budget`` with a
    savepoint per reference (a failure marks that reference and goes on). Stops when the budget is empty (the rest
    stays due). Returns ``{"checked", "matched", "failed", "deferred"}``."""
    not_built("Monitoring targets")


def run_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """The ``watch_refresh`` job: check one target's reference now (``params.target_id``) within a fresh budget."""
    not_built("Monitoring targets")


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``targets``: what the person's targets found (kinds ``label_release``,
    ``alternative_version``, ``search_match``, ``announcement`` for feeds; item keys ``rg:<id>``, ``ext:<id>`` or
    ``change:<id>``)."""
    not_built("Monitoring target discoveries")


__all__ = ["KIND_MODULES", "REFERENCE_KINDS", "KindInfo", "TargetDraft", "archive", "create", "executor", "get",
           "inbox_items", "kinds", "list_targets", "matches", "pause", "preparer", "refresh", "resume", "run_due",
           "run_job", "update"]  # fmt: skip
