"""Cutover (builder MP; decisions §15, spec §54.34): a checklist per plan and "Final sync" / "Mark as cut over"
(records the time; never touches the source).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationPlan, User
from sonara.services.migrate.base import not_built


def checklist(db: Session, plan: MigrationPlan, by: User) -> list[dict[str, Any]]:
    """``[{key, label, state: ok|attention|unknown, detail}]``: media available, playlists resolved, history imported,
    accounts mapped, storage reachable, open reviews, changes since the first import."""
    not_built("The cutover checklist")


def mark_cut_over(db: Session, plan: MigrationPlan, by: User) -> MigrationPlan:
    not_built("The cutover checklist")


__all__ = ["checklist", "mark_cut_over"]
