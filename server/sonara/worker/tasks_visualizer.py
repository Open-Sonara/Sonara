"""The Visualizer's Celery tasks (Phase 44). Thin, like ``worker/tasks.py``: ids only, the database is the source of truth.
They run on the ``analysis`` queue, behind playback and everything a person waits for.

- ``visualizer.tick``: the system schedule (every hour): the steps the Visualizer's modules register
  (``services/visualizer/tick.py``).
- ``visualizer.envelopes``: works off the songs whose stored analysis somebody asked for, then keeps the folder within its
  limit (``services/visualizer/envelope.py``).
"""

from __future__ import annotations

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app


@celery_app.task(name="visualizer.tick", queue="analysis")
def visualizer_tick(entity_id: str | None = None) -> dict[str, int]:
    """Run the Visualizer's steps (each in its own transaction)."""
    from sonara.services.visualizer import tick

    try:
        done = tick.run()
    except Exception as exc:
        with session_scope() as db:
            scheduling.record_result(db, "visualizer.tick", None, error=f"{type(exc).__name__}: {exc}")
        raise
    failed = [name for name, count in done.items() if count < 0]
    with session_scope() as db:
        scheduling.record_result(
            db, "visualizer.tick", None, error=f"These steps failed: {', '.join(failed)}" if failed else None
        )
    return done


@celery_app.task(name="visualizer.envelopes", queue="analysis")
def visualizer_envelopes() -> dict[str, int]:
    """Prepare the stored analyses that are waiting."""
    from sonara.services.visualizer import envelope

    return envelope.run()
