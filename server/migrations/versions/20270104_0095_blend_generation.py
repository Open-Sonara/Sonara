"""blend generation (Phase 42, Sonara Blend, spec §57.7, §57.17): noticing changed tastes, trying out other rules

* ``blend_members.taste_mark``: how a participant's taste looked to the last playlist, as a fingerprint that names
  nothing (``services/blend/taste/marks.py``). Null for everyone until the next playlist.
* ``blend_jobs.kind`` allows ``preview``: a playlist under other rules, made only to look at.

The downgrade removes the previews' job rows and the column.

Revision ID: 0095
Revises: 0093
Create Date: 2027-01-04 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0095"
down_revision: str | Sequence[str] | None = "0093"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_KINDS = ("profile", "compatibility", "generate", "discover", "reconstruct", "recap", "influence", "artwork",
             "member_cleanup")  # fmt: skip
NEW_KINDS = (*OLD_KINDS, "preview")


def _kinds(kinds: Sequence[str]) -> None:
    op.drop_constraint(op.f("ck_blend_jobs_kind"), "blend_jobs", type_="check")
    values = ", ".join(f"'{k}'" for k in kinds)
    op.create_check_constraint(op.f("ck_blend_jobs_kind"), "blend_jobs", f"kind IN ({values})")


def upgrade() -> None:
    op.add_column("blend_members", sa.Column("taste_mark", sa.String(length=64), nullable=True))
    _kinds(NEW_KINDS)


def downgrade() -> None:
    op.execute("DELETE FROM blend_jobs WHERE kind = 'preview'")
    _kinds(OLD_KINDS)
    op.drop_column("blend_members", "taste_mark")
