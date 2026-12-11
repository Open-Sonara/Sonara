"""Vault transfer and cost budgets (owner: policies builder, decisions §3 and §5): per policy and destination limits
on stored bytes, transfer per period and estimated cost, recorded in ``vault_usage_records``.

Stub until the policies builder implements it.
"""

from __future__ import annotations

import uuid
from typing import Literal

from sqlalchemy.orm import Session

__all__ = ["check_object", "record_transfer"]


def check_object(
    db: Session,
    *,
    policy_id: uuid.UUID | None,
    destination_id: uuid.UUID,
    size: int,
    direction: Literal["upload", "download"],
) -> str | None:
    """Whether moving one object of ``size`` bytes now stays within the budgets: ``None`` when it may, otherwise
    the reason (``quota_reached``, ``transfer_limit``, ``cost_limit``). Callers raise ``store.TransferBlocked`` (or
    ``QuotaReached``) with it so the job waits."""
    raise NotImplementedError("policies builder: check_object")


def record_transfer(
    db: Session,
    *,
    policy_id: uuid.UUID | None,
    destination_id: uuid.UUID,
    uploaded: int = 0,
    downloaded: int = 0,
    requests: int = 0,
) -> None:
    """Add bytes moved and requests made to the current period's ``vault_usage_records`` row (an upsert on
    ``uq_vault_usage_records_scope``)."""
    raise NotImplementedError("policies builder: record_transfer")
