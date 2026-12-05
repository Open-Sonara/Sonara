"""watch media (Phase 37, Sonara Watch: music videos and external playlists)

* New table ``watch_video_discoveries``: one row per person and music video that reached them through a channel they
  watch or an artist they monitor, with the policy that applied (notify, external playback, saved for later, local
  acquisition, acquisition with storage replication) and where it stands. Videos stay in ``music_videos`` and their
  recordings in ``track_video_links``.
* ``source_subscriptions.acquisition_origin``: ``subscription`` for every existing row (they keep today's behaviour),
  ``watch`` once the acquisition behaviour is chosen in Watch (its automatic acquisitions count against the shared
  acquisition limiter).
* ``subscription_entries.discovery_entry_id``: the entry's slot in the subscription's separate discovery playlist;
  ``subscription_entries.synced_at``: when the entry was added to the owner's own playlist a subscription syncs into
  (it isn't added there again, so a song the person took out stays out).

Nothing existing changes meaning and nothing is deleted. The downgrade drops the new table and columns only.

Revision ID: 0073
Revises: 0072
Create Date: 2026-12-21 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0073"
down_revision: str | None = "0072"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies (sonara/models/watch_media.py at this revision).
KINDS = ("official", "lyric", "acoustic", "live", "visualizer", "alternate")
POLICIES = ("notify", "external", "wishlist", "acquire", "replicate")
STATES = ("new", "notified", "external", "wishlisted", "acquiring", "acquired", "deferred", "dismissed")
SOURCES = ("channel", "artist")
ORIGINS = ("subscription", "watch")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _check(table: str, name: str, condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition, name=op.f(f"ck_{table}_{name}"))


def _fk(name: str, target: str, ondelete: str, *, nullable: bool = True) -> sa.Column:  # type: ignore[type-arg]
    # Postgres names the constraint <table>_<column>_fkey, as in the other migrations
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable)


def _now(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    t = "watch_video_discoveries"
    op.create_table(
        t,
        sa.Column("id", sa.Uuid(), nullable=False),
        _fk("user_id", "users.id", "CASCADE", nullable=False),
        _fk("music_video_id", "music_videos.id", "CASCADE", nullable=False),
        _fk("target_id", "monitoring_targets.id", "SET NULL"),
        _fk("artist_id", "artists.id", "SET NULL"),
        _fk("track_id", "tracks.id", "SET NULL"),
        sa.Column("kind", sa.String(16)),
        sa.Column("policy", sa.String(16), server_default="notify", nullable=False),
        sa.Column("state", sa.String(16), server_default="new", nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("message", sa.Text()),
        _fk("download_job_id", "download_jobs.id", "SET NULL"),
        _now("discovered_at"),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        _now("created_at"),
        _now("updated_at"),
        _check(t, "kind", f"kind IS NULL OR {_in('kind', KINDS)}"),
        _check(t, "policy", _in("policy", POLICIES)),
        _check(t, "state", _in("state", STATES)),
        _check(t, "source", _in("source", SOURCES)),
        sa.PrimaryKeyConstraint("id", name=f"pk_{t}"),
    )
    op.create_index("uq_watch_video_discoveries_video", t, ["user_id", "music_video_id"], unique=True)
    op.create_index("ix_watch_video_discoveries_user", t, ["user_id", "discovered_at"])
    op.create_index("ix_watch_video_discoveries_music_video", t, ["music_video_id"])
    op.create_index("ix_watch_video_discoveries_target", t, ["target_id"])
    op.create_index("ix_watch_video_discoveries_artist", t, ["artist_id"])
    op.create_index("ix_watch_video_discoveries_track", t, ["track_id"])
    op.create_index("ix_watch_video_discoveries_job", t, ["download_job_id"])

    t = "source_subscriptions"
    op.add_column(t, sa.Column("acquisition_origin", sa.String(16), server_default="subscription", nullable=False))
    op.create_check_constraint(op.f(f"ck_{t}_acquisition_origin"), t, _in("acquisition_origin", ORIGINS))
    op.add_column("subscription_entries", _fk("discovery_entry_id", "playlist_entries.id", "SET NULL"))
    op.add_column("subscription_entries", sa.Column("synced_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("subscription_entries", "synced_at")
    op.drop_column("subscription_entries", "discovery_entry_id")
    t = "source_subscriptions"
    op.drop_constraint(op.f(f"ck_{t}_acquisition_origin"), t, type_="check")
    op.drop_column(t, "acquisition_origin")
    op.drop_table("watch_video_discoveries")
