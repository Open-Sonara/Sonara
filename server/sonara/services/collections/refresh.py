"""B2 (monitoring): catalog refreshes and future releases (§51.24, §51.47). One batched pass (``collections.catalog_refresh``,
every ten minutes) claims due ``external_catalog_references`` (``next_refresh_at``, ``FOR UPDATE SKIP LOCKED``) of
monitored artists and releases, refreshes each identity once however many people follow it, within the catalog
request budget (settings ``catalog_requests_per_run`` / ``catalog_requests_per_day``; MusicBrainz's one request per
second is shared server-wide and interactive lookups come first). New releases: verify, check eligibility, apply
exclusions, create requirements, notify (category ``collections``, grouped), apply acquisition behaviour. Announced
releases stay placeholders. A failed or partial refresh never removes what was verified. Sonara Watch will extend
these rows and this schedule. Owns job kind ``refresh`` (one artist's or collection's catalog, now).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import CollectionJob, User
from sonara.services.collections.base import not_built


def refresh_artist(db: Session, user: User, artist_id: uuid.UUID) -> CollectionJob | dict[str, Any]:
    """``POST /artists/{id}/refresh-discography``: refresh this artist's catalog soon (its references become due
    now, or a ``refresh`` job), within the budget. Answers 202."""
    not_built("Discography refreshes")


def run_due(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.catalog_refresh``). Returns counts; a no-op when nothing is monitored."""
    not_built("Catalog refreshes")
