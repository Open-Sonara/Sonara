"""B3 (acquisition): completion previews (§51.21). A preview is a ``preview`` job: estimated in the background,
then ``ready`` with ``result`` (expected artists, releases and recordings, compatible recordings already owned,
missing, excluded, unverified, duplicates avoided, estimated local and cloud storage, acquisition and replication
bandwidth, estimated monthly cost — every estimate labelled estimated with Sonara Storage's cost notice —, quotas,
unavailable candidates, policies), waiting for a person to confirm it. Changing the collection's rules invalidates it.
Above ``confirm_over_requirements`` / ``confirm_over_gb`` completion needs a confirmed preview. Owns job kind
``preview``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, CollectionJob, User
from sonara.services.collections.base import not_built


def create(db: Session, user: User, collection: Collection, options: dict[str, Any]) -> CollectionJob:
    """``POST /collections/{id}/preview``: a preview job (deduplicated per collection and rules)."""
    not_built("Completion previews")


def confirm(db: Session, user: User, job: CollectionJob) -> CollectionJob:
    """``POST /collection-jobs/{id}/confirm``: confirm a ``ready`` preview; starts the completion (``acquire``)."""
    not_built("Completion previews")
