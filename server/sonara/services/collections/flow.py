"""B4 (automation): the seam between Sonara Flow and Collections (§51.40-51.43). Flow's nodes live in
``services/flow/nodes/actions_collections.py`` (listed in ``BUILTIN_MODULES``); the ``collection`` entity and its
fields in ``flow/entities.py`` / ``flow/fields.py``. Nodes call the Collections services through the helpers here, as
the workflow's owner, with the step's origin (``jobs.flow_origin``): acquisition delegates to the acquisition engine
(``quota="acquisition"``), storage to Sonara Storage, long operations return job ids. Flow's recursion protection
applies to events from collection jobs and download jobs (both keep ``origin``). Flow's naive ``album.complete`` and
"Find missing album tracks" read Collections' completeness once it exists.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection
from sonara.services.collections.base import not_built


def entity_values(db: Session, collection: Collection) -> dict[str, Any]:
    """The ``collection`` entity's field values for Flow (``completion``, ``complete``, ``monitored``, ``missing``,
    ``profile``, ``kind``, ``state`` …)."""
    not_built("Flow collection fields")
