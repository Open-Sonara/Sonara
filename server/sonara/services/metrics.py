"""Daily counters of what the server does, without persons, tracks or files."""

from __future__ import annotations

import logging

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow

logger = logging.getLogger("sonara.metrics")

_KEY = "sonara:metrics:{day}"
_TTL_S = 8 * 86400


def count(metric: str, *dims: object, n: int = 1, ms: int = 0) -> None:
    """Add ``n`` (and ``ms`` of time) to today's count of ``metric`` for up to three dimensions. Never raises."""
    try:
        key = _KEY.format(day=utcnow().date().isoformat())
        field = "|".join([metric, *(str(d) for d in dims[:3])])
        pipe = get_redis().pipeline()
        pipe.hincrby(key, f"{field}|count", n)
        if ms:
            pipe.hincrby(key, f"{field}|ms", ms)
        pipe.expire(key, _TTL_S)
        pipe.execute()
    except Exception:
        logger.debug("metric not counted", exc_info=True)
