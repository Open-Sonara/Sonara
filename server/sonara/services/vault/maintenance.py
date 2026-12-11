"""The daily Vault maintenance pass (Celery task ``vault.maintenance``, system schedule once a day): retention,
recycle bin expiry, revision trimming, verification and restore-test scheduling, health checks… each builder
registers its step::

    maintenance.register("recycle_bin.expire", expire_entries, order=30)

A step is ``fn(db) -> dict | None``; it runs in its own transaction, so one failing step (logged, reported in the
result) never stops the others. Steps run in ``order`` (then name). Modules of the ``sonara.services.vault`` package are
imported before the pass, so registering at import time is enough.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

logger = logging.getLogger("sonara.vault.maintenance")

Step = Callable[[Session], dict[str, Any] | None]

__all__ = ["register", "run_all", "steps"]


@dataclass(frozen=True)
class _Registered:
    name: str
    fn: Step
    order: int


_steps: dict[str, _Registered] = {}


def register(name: str, fn: Step, *, order: int = 100) -> None:
    """Add (or replace) a maintenance step."""
    if not name or len(name) > 64:
        raise ValueError("a maintenance step needs a short name")
    _steps[name] = _Registered(name, fn, order)


def steps() -> list[str]:
    """The registered step names in the order they run."""
    from sonara.services.vault import jobs

    jobs.load_modules()
    return [s.name for s in sorted(_steps.values(), key=lambda s: (s.order, s.name))]


def run_all() -> dict[str, Any]:
    """Run every step, each in its own transaction. Returns ``{step: result | {"error": …}}``."""
    from sonara.db.session import session_scope
    from sonara.services.vault import jobs

    jobs.load_modules()
    results: dict[str, Any] = {}
    for step in sorted(_steps.values(), key=lambda s: (s.order, s.name)):
        try:
            with session_scope() as db:
                results[step.name] = step.fn(db) or {}
        except Exception as exc:
            logger.exception("vault maintenance step %s failed", step.name)
            results[step.name] = {"error": f"{type(exc).__name__}: {exc}"[:500]}
    return results
