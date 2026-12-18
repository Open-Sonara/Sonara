"""Once a minute: how many streams are playing and how many background tasks are waiting (Phase 43).

The scheduler process takes the samples itself. A Celery task would wait in the queues it measures, so nothing would
be recorded exactly when the workers are behind. See ``streams`` and ``queue_depth`` in
:mod:`sonara.services.metrics`.
"""

from __future__ import annotations

import logging
import time

from sonara.core.redis import get_redis
from sonara.services import metrics

logger = logging.getLogger("sonara.samples")

INTERVAL_S = 60.0


class Sampler:
    def __init__(self) -> None:
        self._next = 0.0

    def run_if_due(self) -> bool:
        """Take the samples when a minute has passed. Never raises."""
        now = time.monotonic()
        if now < self._next:
            return False
        self._next = now + INTERVAL_S
        take()
        return True


def take() -> None:
    """One sample of each. What can't be read isn't recorded (unknown, not 0)."""
    from sonara.services.storage import streams
    from sonara.worker.app import QUEUES

    playing = streams.sample()
    if playing is not None:
        metrics.count("streams", "all", ms=playing[0])
        metrics.count("streams", "remote", ms=playing[1])
    try:
        pipe = get_redis().pipeline()
        for queue in QUEUES:
            pipe.llen(queue)
        depths = pipe.execute()
    except Exception:
        logger.debug("queue depth not read", exc_info=True)
        return
    for queue, depth in zip(QUEUES, depths, strict=True):
        metrics.count("queue_depth", queue, ms=int(depth or 0))
