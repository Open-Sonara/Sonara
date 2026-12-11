"""Sonara Vault (Phase 40) recovery readiness — owner: the recovery builder (decisions §9, §11). Routes:
``GET /vault/overview``, ``GET /vault/health`` (alerts, objectives), verification (``POST
/vault/recovery-points/{id}/verify``, ``GET /vault/verifications``), restore tests (``GET/POST
/vault/restore-tests``), keys (``GET/POST /vault/keys``, recovery kit, passphrase, offline recipients, rotation),
``GET/PUT /vault/settings`` (the ``vault`` group), recovery mode (``GET /vault/recovery-mode``, ``POST
/vault/recovery-mode/approve``).

Skeleton: the router is registered (prefix ``/vault``, demo guests refused, API keys denied); its owner adds the
routes. Shared dependencies, job answers and cursors come from ``sonara.api.vault_common``.
"""

from __future__ import annotations

from sonara.api.vault_common import vault_router

router = vault_router()
