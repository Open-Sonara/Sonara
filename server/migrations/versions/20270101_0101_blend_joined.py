"""blend guests' waiting ratings and module challenges (Phase 42, Sonara Blend, joining its areas)

* ``blend_guests.next_ratings``: what a guest without a name rated counts from the next tick on, like their votes, so nobody
  can tell from the moment who it was.
* ``blend_jobs.kind`` ``challenge``: making a challenge with questions from a module, which may take a while.
* ``blend_challenges.kind`` ``module``: a challenge with questions from a module only.

Revision ID: 0101
Revises: 0100
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0101"
down_revision: str | None = "0100"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# as migration 0095 left them
JOBS_BEFORE = ("profile", "compatibility", "generate", "discover", "reconstruct", "recap", "influence", "artwork",
               "member_cleanup", "preview")  # fmt: skip
JOBS = ("profile", "compatibility", "generate", "discover", "reconstruct", "recap", "influence", "challenge", "artwork",
        "member_cleanup", "preview")  # fmt: skip
CHALLENGES_BEFORE = ("who_added", "who_plays_most", "shared_favorite", "original_recording", "guess_song",
                     "predict_like", "like_together", "explore_genre")  # fmt: skip
CHALLENGES = ("who_added", "who_plays_most", "shared_favorite", "original_recording", "guess_song", "predict_like",
              "module", "like_together", "explore_genre")  # fmt: skip


def _kinds(table: str, kinds: Sequence[str]) -> None:
    name = op.f(f"ck_{table}_kind")
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, f"kind IN ({', '.join(repr(k) for k in kinds)})")


def upgrade() -> None:
    op.add_column("blend_guests", sa.Column("next_ratings", postgresql.JSONB(none_as_null=True), nullable=True))
    _kinds("blend_jobs", JOBS)
    _kinds("blend_challenges", CHALLENGES)


def downgrade() -> None:
    op.execute("DELETE FROM blend_challenges WHERE kind = 'module'")
    op.execute("DELETE FROM blend_jobs WHERE kind = 'challenge'")
    _kinds("blend_challenges", CHALLENGES_BEFORE)
    _kinds("blend_jobs", JOBS_BEFORE)
    # Older code has no tick for them: they count from now on.
    op.execute("UPDATE blend_guests SET taste = jsonb_set(taste, '{ratings}', next_ratings) WHERE next_ratings IS NOT NULL")
    op.drop_column("blend_guests", "next_ratings")
