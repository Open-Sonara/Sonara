"""Sonara Vault (Phase 40) revisions — owner: the revisions builder (decisions §13). Routes:
``GET /vault/revisions`` (by entity; one's own entities, everyone's with ``vault.manage``),
``GET /vault/revisions/{id}``, ``GET /vault/revisions/{id}/compare``, ``POST /vault/revisions/{id}/restore``
(as a new revision; 202 with a job when it needs one), metadata change history views.

Skeleton: the router is registered (prefix ``/vault``, demo guests refused, API keys denied); its owner adds the
routes. Shared dependencies, job answers and cursors come from ``sonara.api.vault_common``.
"""

from __future__ import annotations

from sonara.api.vault_common import vault_router

router = vault_router()
