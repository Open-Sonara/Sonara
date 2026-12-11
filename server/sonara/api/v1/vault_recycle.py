"""Sonara Vault (Phase 40) recycle bin and deletion records — owner: the recycle builder (decisions §12). Routes:
``GET /vault/recycle-bin`` (one's own; everyone's with ``vault.manage``), ``GET /vault/recycle-bin/{id}``,
``POST /vault/recycle-bin/{id}/restore`` and bulk ``POST /vault/recycle-bin/restore``, ``POST
/vault/recycle-bin/{id}/purge`` and bulk purge, ``GET /vault/deletion-records`` (``vault.manage``).

Skeleton: the router is registered (prefix ``/vault``, demo guests refused, API keys denied); its owner adds the
routes. Shared dependencies, job answers and cursors come from ``sonara.api.vault_common``.
"""

from __future__ import annotations

from sonara.api.vault_common import vault_router

router = vault_router()
