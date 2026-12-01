"""``storage.enforcement`` (every minute, Phase 34): the allowance counters' Postgres mirror, abnormal usage
detection, and pruning. A server without allowances, protective actions or detection does one cached check."""

from __future__ import annotations

import logging

import redis

from sonara.core.redis import get_redis

logger = logging.getLogger("sonara.storage.enforcement")

PRUNE_KEY = "sonara:quota:pruned"


def run() -> dict[str, int]:
    from sonara.db.session import session_scope
    from sonara.services.storage import enforce, protection, quota

    out = {"flushed": 0, "assessed": 0, "flagged": 0, "acted": 0, "pruned": 0}
    with session_scope() as db:
        out["flushed"] = quota.flush(db)
    with session_scope() as db:
        if not enforce.active(db):
            return out
        result = protection.detect(db)
        out.update({k: result.get(k, 0) for k in ("assessed", "flagged", "acted")})
    try:
        due = bool(get_redis().set(PRUNE_KEY, "1", nx=True, ex=86400))
    except redis.RedisError:
        due = False
    if due:
        with session_scope() as db:
            out["pruned"] = quota.prune(db)
    return out
