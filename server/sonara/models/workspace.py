"""Workspace customization (Phase 17): the "Your Library" sidebar order, pins, shortcuts and layouts."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey
from sonara.models.playlists import OrderKey


class UserSidebarItem(Base):
    """One entry of someone's library sidebar that has a custom position, was added as a shortcut, or hidden.

    ``item_key`` names the entry: ``liked``, ``wishlist``, ``playlist:<id>``, ``folder:<id>``, ``album:<id>``,
    ``artist:<id>``, ``genre:<id>``, ``blend:<id>``, ``page:<destination>`` or
    ``module:<module>:<destination>``. Playlists, Blends, saved albums and followed artists are in the library
    anyway; genres, pages and module destinations only when added (``added``).
    """

    __tablename__ = "user_sidebar_items"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    item_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    position: Mapped[str | None] = mapped_column(OrderKey)
    added: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    hidden: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # Phase 42: the folder a Blend was put in (playlists and folders keep their own column). Deleting the folder
    # brings it back to the top level.
    folder_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playlist_folders.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_user_sidebar_items_folder", "folder_id", postgresql_where=text("folder_id IS NOT NULL")),
    )


class UserPinnedCollection(Base):
    """An item pinned to the top of someone's library sidebar, in pin order."""

    __tablename__ = "user_pinned_collections"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    item_key: Mapped[str] = mapped_column(String(120), primary_key=True)
    position: Mapped[str] = mapped_column(OrderKey, nullable=False)
    pinned_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class UserWorkspaceLayout(UUIDPrimaryKey, Timestamps, Base):
    """A named workspace layout (sidebar sizes and modes, right panel, player mode); one of them is active."""

    __tablename__ = "user_workspace_layouts"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    preset: Mapped[str | None] = mapped_column(String(32))  # the preset it started from
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        Index("uq_user_workspace_layouts_name", "user_id", func.lower(name), unique=True),
        Index("uq_user_workspace_layouts_active", "user_id", unique=True, postgresql_where=text("active")),
    )


class UserPanelPreference(Base):
    """Remembered state of one panel (library sidebar filter and sort, right panel view, …)."""

    __tablename__ = "user_panel_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    panel: Mapped[str] = mapped_column(String(32), primary_key=True)
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )
