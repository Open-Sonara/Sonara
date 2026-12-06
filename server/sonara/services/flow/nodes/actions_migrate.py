"""Sonara Migration actions for Sonara Flow (builder MC; decisions §16, spec §54.46): generate a preview, start an
**already approved** migration, pause, resume, retry failures, request review, generate a report, request a sync,
reconcile collection requirements, request quality analysis (bounded), suggest monitoring (suggestions, not
monitors), request replication (still needs Storage approval) and notify. Each delegates to the owning service as the
workflow's owner with their permissions. **Flow can never approve a migration** (MX57) or bypass backups, limits or
permissions. No node is registered here until MC builds them; the triggers (``migration.*``) are in ``triggers.py``.
"""

from __future__ import annotations

GROUP = "Migration"
