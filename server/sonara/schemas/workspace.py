"""Workspace I/O: library sidebar entries, destinations, layouts and panel preferences."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.services.workspace import Destination, Item, Preset


class DestinationOut(Schema):
    id: str
    key: str
    title: str
    group: str
    description: str
    added: bool = False

    @classmethod
    def from_destination(cls, d: Destination, added: bool = False) -> DestinationOut:
        return cls(
            id=d.id, key=f"page:{d.id}", title=d.title, group=d.group, description=d.description, added=added
        )


class LibraryItemOut(Schema):
    key: str
    kind: str
    id: uuid.UUID | None
    title: str
    subtitle: str | None
    description: str | None
    artwork_url: str | None
    cover_urls: list[str]
    folder_id: uuid.UUID | None
    position: str | None
    pinned: bool
    creator: str | None
    is_owner: bool
    track_count: int | None
    duration_ms: int | None
    added_at: UTCDateTime | None
    last_played_at: UTCDateTime | None
    play_count: int
    hidden: bool
    actions: list[str]
    destination: DestinationOut | None
    year: int | None = Field(default=None, description="Albums: the release year.")
    followed: bool = Field(default=False, description="Artists: followed for new releases.")
    saved: bool = Field(default=False, description="Albums, artists and playlists: saved to the library.")

    @classmethod
    def from_item(cls, i: Item) -> LibraryItemOut:
        return cls(
            key=i.key, kind=i.kind, id=i.id, title=i.title, subtitle=i.subtitle, description=i.description,
            artwork_url=i.artwork_url, cover_urls=i.cover_urls, folder_id=i.folder_id, position=i.position,
            pinned=i.pinned, creator=i.creator, is_owner=i.is_owner, track_count=i.track_count,
            duration_ms=i.duration_ms, added_at=i.added_at, last_played_at=i.last_played_at,
            play_count=i.play_count, hidden=i.hidden, actions=i.actions,
            destination=DestinationOut.from_destination(i.destination, True) if i.destination else None,
            year=i.year, followed=i.followed, saved=i.saved,
        )  # fmt: skip


class LibraryOut(Schema):
    filter: str
    sort: str
    items: list[LibraryItemOut]


class MoveIn(Schema):
    key: str = Field(max_length=120)
    before: str | None = Field(default=None, max_length=120, description="Put it before this sibling.")
    after: str | None = Field(default=None, max_length=120, description="Put it after this sibling.")
    folder_id: uuid.UUID | None = Field(
        default=None, description="Move into this folder (null: the top level). Only when sent."
    )
    pinned: bool | None = Field(
        default=None,
        description="true: pin it (into the pinned group, next to before/after); false: unpin it (next to "
        "unpinned siblings). Dragging into or out of the pinned area.",
    )


class DividerIn(Schema):
    before: str | None = Field(
        default=None, max_length=120, description="Put it before this top-level entry."
    )
    after: str | None = Field(default=None, max_length=120, description="Put it after this top-level entry.")


class LikeIn(Schema):
    track_ids: list[uuid.UUID] | None = Field(default=None, max_length=1000)
    album_id: uuid.UUID | None = None


class LikedOut(Schema):
    added: int


class PresetOut(Schema):
    id: str
    name: str
    description: str
    config: dict[str, Any]

    @classmethod
    def from_preset(cls, p: Preset) -> PresetOut:
        return cls(id=p.id, name=p.name, description=p.description, config=p.config.model_dump())


class LayoutOut(Schema):
    id: uuid.UUID
    name: str
    preset: str | None
    active: bool
    config: dict[str, Any]
    updated_at: UTCDateTime


class WorkspaceOut(Schema):
    layout: dict[str, Any] = Field(description="The active layout's config (defaults when there is none).")
    active_layout_id: uuid.UUID | None
    layouts: list[LayoutOut]
    presets: list[PresetOut]
    panels: dict[str, dict[str, Any]]
    insights: bool = Field(
        description="Whether the page behind `statistics` is Insights (off for the server or the person: Statistics)."
    )


class LayoutCreateIn(Schema):
    name: str = Field(min_length=1, max_length=60)
    preset: str | None = None
    config: dict[str, Any] | None = None
    activate: bool = True


class LayoutUpdateIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    config: dict[str, Any] | None = Field(
        default=None, description="Partial config, merged into the stored one."
    )
