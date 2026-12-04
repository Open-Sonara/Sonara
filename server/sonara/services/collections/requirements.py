"""B1 (identity): collection requirements (§51.5, §51.13). Requirements are built from a collection's definition
(``definitions``) and the catalog, keyed by ``keys.requirement_key`` (stable per collection, so rebuilds update
rows in place), and satisfied through ``recording_matches`` and identifier joins. Excluded and ignored requirements
stay as rows (exclusions, B2). Owns job kind ``scan`` (``@jobs.handler("scan")`` in this module).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, CollectionJob, CollectionRequirement, User
from sonara.services.collections.base import not_built


def on_definition_changed(db: Session, collection: Collection, *, created: bool) -> None:
    """Called by the core after a collection is created or its definition changed (inside that transaction).
    Schedules a rebuild of its requirements (a ``scan`` job), cheaply. A documented no-op until B1 builds it."""
    return


def page(db: Session, user: User, collection: Collection, *, state: str | None = None,
         satisfaction: str | None = None, q: str | None = None, edition_id: uuid.UUID | None = None,
         limit: int = 50, cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]:  # fmt: skip
    """``GET /collections/{id}/requirements``: requirements in ``sort_key`` order with their match, satisfaction,
    availability (``playable``) and missing recording. Filters ``state`` (eligible, excluded, ignored),
    ``satisfaction`` (owned, owned_quality_fail, unverified, missing), ``q``, ``edition_id``. Cursor pagination."""
    not_built("Collection requirements")


def add(db: Session, user: User, collection: Collection, items: list[dict[str, Any]], *,
        source: str = "user") -> list[CollectionRequirement]:  # fmt: skip
    """``POST /collections/{id}/requirements``: add requirements by hand, from an import or a workflow. An item names
    ``track_id``, ``external_recording_id``, ``musicbrainz_recording_id``, ``isrc``, ``edition_track_id`` or
    ``composition_id`` (+ ``versions``), with optional ``version_constraint`` / ``quality_constraint``. Existing keys
    are left as they are; ``max_requirements_per_collection`` applies."""
    not_built("Adding requirements")


def remove(db: Session, user: User, collection: Collection, requirement_id: uuid.UUID) -> None:
    """``DELETE /collections/{id}/requirements/{rid}``: remove a requirement added by hand (catalog requirements are
    excluded instead, so a rebuild doesn't bring them back). Never touches media."""
    not_built("Removing requirements")


def scan(db: Session, user: User | None, collection: Collection) -> CollectionJob:
    """``POST /collections/{id}/scan``: a ``scan`` job that rebuilds the requirements from stored catalog data and
    re-checks satisfaction (deduplicated per collection: ``job_key`` ``scan:<collection id>``)."""
    not_built("Collection scans")


def rebuild(db: Session, collection: Collection) -> dict[str, int]:
    """Bring a collection's requirements in line with its definition and the stored catalog; returns counts
    (``added``, ``updated``, ``kept``). A catalog that failed or was cut short never removes requirements."""
    not_built("Rebuilding requirements")
