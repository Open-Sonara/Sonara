"""Sonara Vault (Phase 40) protected operations, protection rules and reports — owner: the automation builder
(decisions §10, §14). Routes: ``GET /vault/operations``, ``GET /vault/operations/{id}``, ``POST
/vault/operations/{id}/rollback``, override of a blocked operation (``vault.manage``), ``GET/PUT
/vault/protection`` (per operation kind), ``GET/POST /vault/reports`` and ``GET /vault/reports/{id}``.

Skeleton: the router is registered (prefix ``/vault``, demo guests refused, API keys denied); its owner adds the
routes. Shared dependencies, job answers and cursors come from ``sonara.api.vault_common``.
"""

from __future__ import annotations

from sonara.api.vault_common import vault_router

router = vault_router()
