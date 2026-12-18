"""Sonara Insights (Phase 43, builder IG): what modules add (``services/insights/extensions.py``). Workflows and
notifications have no routes of their own. Who may call and what answers look like: ``api/insights_common.py``.

API keys reach none of these (``services/api_keys.py``): they are about what a person lets modules know."""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import Depends, Query, status

from sonara.api.deps import DB, Limiter
from sonara.api.insights_common import (
    InsightsUser,
    accepted,
    holder,
    insights_router,
    limit_reports,
    obj,
    refuse_demo,
)
from sonara.core.errors import Forbidden, NotFound, ValidationFailed
from sonara.models import User
from sonara.schemas.insights import InsightsJobAccepted
from sonara.schemas.insights_automation import (
    InsightsExtensionChoiceIn,
    InsightsExtensionContent,
    InsightsExtensionDays,
    InsightsExtensionList,
    InsightsExtensionOut,
    InsightsReportedCharges,
)
from sonara.services.insights import extensions

router = insights_router()
MAX_DAYS = 3660


def _one(db: DB, user: User, module_id: str, key: str) -> dict[str, Any]:
    for found in extensions.listing(db, user):
        if (found["module_id"], found["key"]) == (module_id, key):
            return obj(found)
    raise NotFound("There is no such extension.")


def _days(first: date | None, last: date | None) -> tuple[date, date]:
    if first is None or last is None:
        raise ValidationFailed({"from": ["give the first and the last day"]})
    if last < first:
        raise ValidationFailed({"to": ["a period ends on or after the day it starts"]})
    if (last - first).days > MAX_DAYS:
        raise ValidationFailed({"from": [f"at most {MAX_DAYS:,} days"]})
    return first, last


@router.get("/extensions", response_model=InsightsExtensionList)
def list_extensions(db: DB, user: InsightsUser) -> dict[str, Any]:
    """What installed modules add to Insights, with your own choices."""
    return obj({"items": extensions.listing(db, user)})


@router.get("/extensions/charges", response_model=InsightsReportedCharges)
def reported_charges(db: DB, user: Annotated[User, Depends(holder("storage.manage"))]) -> dict[str, Any]:
    """What modules say storage providers charged, newest first."""
    return obj({"items": extensions.billing(db)})


@router.put("/extensions/{module_id}/{key}", response_model=InsightsExtensionOut)
def allow_extension(
    module_id: str, key: str, body: InsightsExtensionChoiceIn, db: DB, user: InsightsUser
) -> dict[str, Any]:
    """Turn a personal extension on for yourself, or change what it may have."""
    refuse_demo(user)
    extensions.allow(db, user, module_id, key, inputs=body.inputs, settings=body.settings)
    return _one(db, user, module_id, key)


@router.delete("/extensions/{module_id}/{key}", status_code=status.HTTP_204_NO_CONTENT)
def withdraw_extension(module_id: str, key: str, db: DB, user: InsightsUser) -> None:
    """Turn it off again and delete what the module said about you."""
    extensions.withdraw(db, user, module_id, key)


@router.get("/extensions/{module_id}/{key}/content", response_model=InsightsExtensionContent)
def extension_content(
    module_id: str,
    key: str,
    db: DB,
    user: InsightsUser,
    from_: Annotated[date, Query(alias="from")],
    to: Annotated[date, Query()],
) -> dict[str, Any]:
    """What a module's widget or report says for some days. An answer that is due is asked for in the background."""
    first, last = _days(from_, to)
    return obj(extensions.content(db, user, module_id, key, first, last))


@router.post(
    "/extensions/{module_id}/{key}/refresh",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=InsightsJobAccepted,
)
def refresh_extension(
    module_id: str,
    key: str,
    db: DB,
    user: InsightsUser,
    limiter: Limiter,
    body: InsightsExtensionDays | None = None,
) -> InsightsJobAccepted:
    """Have the module asked again now."""
    refuse_demo(user)
    extension = extensions.find(db, module_id, key)
    if extension is None or not user.has_permission(extension.reader):
        raise NotFound("There is no such extension.")
    if not user.has_permission(extension.keeper):
        missing = {"missing": [extension.keeper]}
        raise Forbidden("You don't have permission to have this asked again.", details=missing)
    if extension.kind == "export":
        raise ValidationFailed({"key": ["a file format is asked when you make a file"]})
    if extension.problem is not None:
        raise ValidationFailed({"key": [f"{extension.module_name} is turned off or lacks a permission"]})
    if extension.personal and extensions.choice(db, user.id, extension) is None:
        raise ValidationFailed({"key": ["turn it on first"]})
    first = last = None
    if extension.kind in ("widget", "report"):
        first, last = _days(body.from_ if body else None, body.to if body else None)
    limit_reports(limiter, user)
    return accepted(extensions.refresh(db, extension, user=user, first=first, last=last, origin="user"))
