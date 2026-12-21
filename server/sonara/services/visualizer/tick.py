"""The periodic work of the Visualizer (``visualizer.tick``, every hour): named steps, each in a transaction of its own, so
one that fails neither stops nor undoes the others. A builder adds one at import time::

    @tick.step("envelopes.prune")
    def _prune(db: Session, now: datetime) -> int: ...   # how many things it touched (logged)

Steps run in the order of ``order``. They clean up and queue tasks; long work is a task of its own. While the Visualizer is
off only steps marked ``always`` run: those that delete what nothing needs any more.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Text, cast, delete, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import VaultRecycleBin, VisualizerMark, VisualizerPreset
from sonara.services.visualizer import catalog, config, refs, registry

logger = logging.getLogger(__name__)

TASK, INTERVAL_S = "visualizer.tick", 3600
Step = Callable[[Session, datetime], int]

__all__ = ["INTERVAL_S", "TASK", "run", "step", "steps"]


@dataclass(frozen=True, slots=True)
class _Step:
    name: str
    fn: Step
    order: int
    always: bool


_steps: dict[str, _Step] = {}


def step(name: str, *, order: int = 100, always: bool = False) -> Callable[[Step], Step]:
    """Decorator: add a step (a name again replaces it). ``always``: also while the Visualizer is off."""
    if not name or len(name) > 64:
        raise ValueError("a step needs a name of at most 64 characters")

    def add(fn: Step) -> Step:
        _steps[name] = _Step(name, fn, order, always)
        return fn

    return add


def steps() -> list[str]:
    """The registered steps in the order they run."""
    return [s.name for s in sorted(_steps.values(), key=lambda s: (s.order, s.name))]


def run(*, now: datetime | None = None, only: str | None = None) -> dict[str, int]:
    """One tick (``only``: just that step). Returns what each did; -1 for a step that failed (logged, tried again with the
    next tick)."""
    from sonara.db.session import session_scope

    registry.load()
    with session_scope() as db:
        enabled = config.enabled(db)
    now = now or utcnow()
    done: dict[str, int] = {}
    for name in steps():
        item = _steps[name]
        if (only is not None and name != only) or not (enabled or item.always):
            continue
        try:
            with session_scope() as db:
                done[name] = int(item.fn(db, now) or 0)
        except Exception:
            logger.exception("a Visualizer tick step failed", extra={"step": name})
            done[name] = -1
    return done


@step("marks.prune", order=900, always=True)
def _marks(db: Session, now: datetime) -> int:
    """Marks on presets that are gone for good: deleted, and no longer in a recycle bin (they come back with their marks);
    or built in once."""
    del now
    prefix = f"{refs.PRESET}:"
    rows = select(func.concat(prefix, cast(VisualizerPreset.id, Text)))
    binned = select(func.concat(prefix, VaultRecycleBin.entity_id)).where(
        VaultRecycleBin.entity_type == "visualizer_preset", VaultRecycleBin.state == "trashed"
    )
    known = [refs.builtin(i) for i in catalog.builtin_documents()]
    ref = VisualizerMark.preset_ref
    gone = (
        delete(VisualizerMark).where(ref.not_in(rows), ref.not_in(binned), ref.not_in(known)).returning(ref)
    )
    return len(db.execute(gone.execution_options(synchronize_session=False)).all())
