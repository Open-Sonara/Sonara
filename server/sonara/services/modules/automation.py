"""Module triggers for Sonara Flow (Phase 29): a module starts workflows with its own events.

A module granted ``automation:triggers`` fires a trigger declared in its manifest (``automation.triggers``) with
``POST /api/v1/modules/self/automation/events`` and its service key (scope ``automation:events``)::

    {"trigger": "new_episode", "payload": {"title": "…"}, "user_id": null, "execution_id": null}

* It becomes an event of type ``module.<module id>.<trigger id>`` for ``trigger.module.<module id>.<trigger id>``
  nodes. Without ``user_id`` it's a system event (system workflows, and personal ones whose owner may see the
  library). With ``user_id`` it's about that person: only their own workflows (and system workflows) receive it,
  and only when they share their activity with modules (Settings → Privacy), else the request is refused.
* ``payload`` is a JSON object of at most 64 KB (``trigger.<key>`` in the workflow); ``user_id`` and ``event`` are
  set by Sonara and can't be in it.
* ``execution_id``: when the event results from one of the module's actions (``context.execution_id`` of that
  call), pass it on, so Sonara's loop protection counts the event as caused by that run.
* At most :data:`FIRE_RATE` events a minute per module (HTTP 429 beyond).

The answer (HTTP 202) says whether any enabled workflow listens: ``{"accepted": true, "event_id": "…" | null,
"listening": bool}``. Module actions (Sonara calling the module) are in ``services/flow/nodes/modules.py``.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound, SonaraError, ValidationFailed
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.models import FlowExecution, User

EVENTS_PATH = "/api/v1/modules/self/automation/events"
MAX_PAYLOAD = 64 * 1024
FIRE_RATE = (120, 60)  # events per window, window in seconds (per module)
RESERVED_KEYS = ("user_id", "event")


class PayloadTooLarge(SonaraError):
    status_code, code = 413, "payload_too_large"


def event_type(module_id: str, trigger_id: str) -> str:
    return f"module.{module_id}.{trigger_id}"


def fire(db: Session, caller: User, *, trigger: str, payload: dict[str, Any], user_id: uuid.UUID | None = None,
         execution_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Record a module trigger event for workflows (in the caller's transaction; matching runs after commit)."""
    from sonara.services import hooks
    from sonara.services.flow import expr, intake
    from sonara.services.flow.context import Origin, current_origin
    from sonara.services.modules.service import granted, module_for_service_user

    module = module_for_service_user(db, caller.id)
    if module is None or module.status != "enabled":
        raise Forbidden("Only enabled modules can start workflows.")
    if "automation:triggers" not in granted(db, module.id):
        raise Forbidden("The module hasn't been granted automation:triggers.",
                        details={"missing": ["automation:triggers"]})  # fmt: skip
    declared = {t.get("id") for t in ((module.manifest.get("automation") or {}).get("triggers") or [])}
    if trigger not in declared:
        raise ValidationFailed(
            {"trigger": [f"{trigger!r} isn't one of the triggers in the module's manifest"]}
        )
    RateLimiter(get_redis()).consume(Limit(f"module-automation:{module.id}", *FIRE_RATE))
    try:
        size = len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ValidationFailed({"payload": ["a JSON object"]}) from exc
    if size > MAX_PAYLOAD:
        raise PayloadTooLarge(f"A trigger's payload can be at most {MAX_PAYLOAD // 1024} KB.")
    reserved = [k for k in RESERVED_KEYS if k in payload]
    if reserved:
        raise ValidationFailed({"payload": [f"{', '.join(reserved)}: set by Sonara, not by the module"]})
    try:
        clean = expr.to_json(payload)
    except expr.ExprError as exc:
        raise ValidationFailed({"payload": [exc.message]}) from exc
    if user_id is not None:
        person = db.get(User, user_id)
        if person is None or person.kind != "person" or not person.is_active:
            raise NotFound("That person doesn't exist.")
        if not hooks.shares_activity(db, user_id):
            raise Forbidden("That person doesn't share their activity with modules, so modules can't start their "
                            "workflows.", details={"reason": "not_shared"})  # fmt: skip
    origin = None
    if execution_id is not None:
        execution = db.get(FlowExecution, execution_id)
        if execution is not None:
            origin = Origin(execution.id, execution.workflow_id, execution.correlation_id, execution.depth,
                            tuple(execution.ancestry or ()), execution.test)  # fmt: skip
    token = current_origin.set(origin) if origin is not None else None
    try:
        row = intake.record(db, event_type(module.id, trigger), clean, user_id)
    finally:
        if token is not None:
            current_origin.reset(token)
    return {"accepted": True, "event_id": row.event_id if row is not None else None, "listening": row is not None,
            "trigger": f"trigger.module.{module.id}.{trigger}"}  # fmt: skip
