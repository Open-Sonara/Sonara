"""Sonara Vault (Phase 40) policies and destinations — owner: the policies builder (decisions §3, §5). Routes:
``GET/POST /vault/policies``, ``PATCH/DELETE /vault/policies/{id}``, protection profiles and templates, policy
assignments, ``GET/POST /vault/destinations``, ``PATCH/DELETE /vault/destinations/{id}``,
``POST /vault/destinations/{id}/test``, encryption on a destination, ``POST /vault/retention/preview`` and
``/execute``, usage and budgets (``GET /vault/usage``).

Skeleton: the router is registered (prefix ``/vault``, demo guests refused, API keys denied); its owner adds the
routes. Shared dependencies, job answers and cursors come from ``sonara.api.vault_common``.
"""

from __future__ import annotations

from sonara.api.vault_common import vault_router

router = vault_router()
