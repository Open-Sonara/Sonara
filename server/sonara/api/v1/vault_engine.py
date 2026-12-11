"""Sonara Vault (Phase 40) backups and recovery points — owner: the engine builder (decisions §7). Routes:
``GET /vault/backups`` (jobs of kind backup, paged), ``POST /vault/backups/preview``, ``POST /vault/backups`` (run a
policy now or a one-off point: 202 with the job), ``GET /vault/backups/{id}``, ``POST /vault/backups/{id}/pin`` and
``/unpin``, ``GET /vault/recovery-points`` (paged, filters), ``GET /vault/recovery-points/{id}`` and
``GET /vault/recovery-points/{id}/manifest`` (no object names or key material).

Skeleton: the router is registered (prefix ``/vault``, demo guests refused, API keys denied); its owner adds the
routes. Shared dependencies, job answers and cursors come from ``sonara.api.vault_common``.
"""

from __future__ import annotations

from sonara.api.vault_common import vault_router

router = vault_router()
