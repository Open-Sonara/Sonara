"""Shared pieces of Sonara Watch's routers (``api/v1/watch*.py``; Phase 37): permission dependencies, the response
encoder for the service dataclasses and the 202 answer for refreshes. Foundation-owned; builders import, never edit.

Permissions (no new Sonara permissions): personal views and preferences need ``library.stream`` (:data:`Listener`);
monitoring (follows' monitoring, targets, monitored releases, refreshes) needs ``collections.use`` (:data:`Member`);
external playlists need ``imports.create`` (:data:`Importer`, like subscriptions); server-wide monitoring settings
and provider usage need ``acquisition.manage`` (:data:`Manager`). Services check again.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, Query
from fastapi.encoders import jsonable_encoder

from sonara.api.deps import require
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from sonara.models import CollectionJob, User

Listener = Annotated[User, Depends(require("library.stream"))]
Member = Annotated[User, Depends(require("collections.use"))]
Importer = Annotated[User, Depends(require("imports.create"))]
Manager = Annotated[User, Depends(require("acquisition.manage"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Cursor = Annotated[str | None, Query(max_length=500)]
DEFAULT = DEFAULT_LIMIT


def out(value: Any) -> Any:
    """A service result (dataclasses, ``Page``, lists of them) as JSON-ready data."""
    return jsonable_encoder(value)


def accepted(found: CollectionJob | dict[str, Any]) -> dict[str, Any]:
    """A refresh's answer (HTTP 202): ``{"job": JobOut}`` for a queued job, or the service's dict as is (``{"refreshed_at":
    …}`` when it was just refreshed)."""
    if isinstance(found, dict):
        return found
    from sonara.api.v1.collections import job_out

    return {"job": job_out(found).model_dump(mode="json")}


__all__ = ["DEFAULT", "Cursor", "Importer", "Limit", "Listener", "Manager", "Member", "accepted", "out"]
