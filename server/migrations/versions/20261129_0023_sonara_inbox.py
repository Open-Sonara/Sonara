"""the Sonara Inbox: processing runs and the per-file journal

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-29 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0023'
down_revision: str | None = '0022'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('inbox_runs',
    sa.Column('trigger', sa.String(length=16), nullable=False),
    sa.Column('dry_run', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('status', sa.String(length=16), server_default='queued', nullable=False),
    sa.Column('counts', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('usage', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('created_by_id', sa.UUID(), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('queued', 'running', 'completed', 'failed', 'rolled_back')", name=op.f('ck_inbox_runs_status')),
    sa.ForeignKeyConstraint(['created_by_id'], ['users.id'], name=op.f('fk_inbox_runs_created_by_id_users'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_inbox_runs'))
    )
    op.create_index('ix_inbox_runs_created', 'inbox_runs', ['created_at'], unique=False)
    op.create_table('inbox_items',
    sa.Column('run_id', sa.UUID(), nullable=False),
    sa.Column('source_path', sa.Text(), nullable=False),
    sa.Column('batch', sa.Text(), server_default='', nullable=False),
    sa.Column('size_bytes', sa.BigInteger(), nullable=False),
    sa.Column('mtime', sa.DateTime(timezone=True), nullable=False),
    sa.Column('sha256', sa.LargeBinary(length=32), nullable=True),
    sa.Column('status', sa.String(length=16), server_default='planned', nullable=False),
    sa.Column('reason', sa.String(length=32), nullable=True),
    sa.Column('operation', sa.String(length=16), nullable=True),
    sa.Column('destination_root_id', sa.UUID(), nullable=True),
    sa.Column('destination_path', sa.Text(), nullable=True),
    sa.Column('quarantine_path', sa.Text(), nullable=True),
    sa.Column('details', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('score', sa.Float(), nullable=True),
    sa.Column('duplicate_of_track_id', sa.UUID(), nullable=True),
    sa.Column('track_id', sa.UUID(), nullable=True),
    sa.Column('audio_file_id', sa.UUID(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("status IN ('planned', 'importing', 'imported', 'quarantined', 'skipped', 'failed', 'restored', 'deleted', 'rolled_back')", name=op.f('ck_inbox_items_status')),
    sa.ForeignKeyConstraint(['audio_file_id'], ['audio_files.id'], name=op.f('fk_inbox_items_audio_file_id_audio_files'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['destination_root_id'], ['library_roots.id'], name=op.f('fk_inbox_items_destination_root_id_library_roots'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['duplicate_of_track_id'], ['tracks.id'], name=op.f('fk_inbox_items_duplicate_of_track_id_tracks'), ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['run_id'], ['inbox_runs.id'], name=op.f('fk_inbox_items_run_id_inbox_runs'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['track_id'], ['tracks.id'], name=op.f('fk_inbox_items_track_id_tracks'), ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_inbox_items'))
    )
    op.create_index('ix_inbox_items_run', 'inbox_items', ['run_id'], unique=False)
    op.create_index('ix_inbox_items_source', 'inbox_items', ['source_path'], unique=False)
    op.create_index('ix_inbox_items_status', 'inbox_items', ['status'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_inbox_items_status', table_name='inbox_items')
    op.drop_index('ix_inbox_items_source', table_name='inbox_items')
    op.drop_index('ix_inbox_items_run', table_name='inbox_items')
    op.drop_table('inbox_items')
    op.drop_index('ix_inbox_runs_created', table_name='inbox_runs')
    op.drop_table('inbox_runs')
