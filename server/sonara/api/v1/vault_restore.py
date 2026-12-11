"""Sonara Vault (Phase 40) restores and the point explorer — owner: the restore builder (decisions §10, §11).
Routes: ``POST /vault/restores/preview``, ``POST /vault/restores`` (202 with the job), ``GET /vault/restores`` and
``GET /vault/restores/{id}``, ``POST /vault/restores/{id}/cancel``, ``GET /vault/recovery-points/{id}/contents``
(the explorer: catalog and files, permission-filtered), ``POST /vault/recovery-points/compare``.

Skeleton: the router is registered (prefix ``/vault``, demo guests refused, API keys denied); its owner adds the
routes. Shared dependencies, job answers and cursors come from ``sonara.api.vault_common``.
"""

from __future__ import annotations

from sonara.api.vault_common import vault_router

router = vault_router()
