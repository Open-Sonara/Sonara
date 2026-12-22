"""Sonara Visualizer (Phase 44, spec §59): presets, what a person marked, collections, rules, timelines, pictures, settings
per device, lights and opt-in usage numbers.

The server draws nothing: these rows hold documents the browser's engine reads. A document is validated against
``services/visualizer/catalog.json`` before it's stored (``services/visualizer/documents.py``), so what a row holds is
safe to hand out. Shader text is code: it's only in ``document``, ``base``, ``overrides`` and ``source_text``, never in
logs, events, search or notifications.

A preset is named by text, because the built-in ones aren't rows: ``builtin:<id>`` or ``preset:<uuid>``
(``services/visualizer/refs.py``). Marks, collections, rules and timelines hold such references without a foreign key;
one whose preset is gone is skipped when it's read, and the tick clears marks nothing answers to.

Live sessions and connected displays are in Redis, overlays are ``widget_tokens`` of the kind ``visualizer_overlay``, and a
person's own settings are ``user_preferences.preferences["visualizer"]``. Migration 0115 keeps frozen copies of the
vocabularies below; ``docs/DATABASE.md`` ("Visualizer") describes every table.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# --- vocabularies (migration 0115 keeps frozen copies) --------------------------------------------------------------

ORIGINS = ("own", "copy", "import", "template", "module")
SOURCE_FORMATS = ("milkdrop", "butterchurn", "shadertoy", "isf")
FLASHING = ("none", "mild", "strong")  # in this order: the accessibility floor compares them
MOTION = ("still", "low", "medium", "high")
VISIBILITIES = ("private", "server")
IMAGE_KINDS = ("texture", "preview")
LIGHT_KINDS = ("wled", "home_assistant", "hue", "openrgb")
LIGHT_ALLOWED = ("admins", "everyone", "chosen")
# unchecked: never asked since it was entered, changed or restored; paused: too many failures in a row
LIGHT_STATUSES = ("unchecked", "ok", "unreachable", "refused", "failing", "paused")

REF_LENGTH = 200


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _jsonb(default: str = "'{}'::jsonb") -> Any:
    return mapped_column(JSONB, nullable=False, server_default=text(default))


def _maybe_jsonb() -> Any:
    return mapped_column(JSONB(none_as_null=True))


def _flag(value: str) -> Any:
    return mapped_column(Boolean, nullable=False, server_default=text(value))


def _user(*, primary_key: bool = False) -> Any:
    """Whose it is: goes with their account."""
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, primary_key=primary_key)


def _version() -> Any:
    return mapped_column(Integer, nullable=False, server_default="1")


# --- presets ----------------------------------------------------------------------------------------------------------


class VisualizerPreset(UUIDPrimaryKey, Timestamps, Base):
    """A preset somebody keeps. ``document`` is what is drawn: the whole document, its pictures taken out and named
    ``asset:<uuid>`` (``visualizer_images``).

    An installed one (``origin`` template or module) also keeps ``ref`` and ``ref_version`` (which package it is and
    which release of it), ``base`` (the document as it was published) and ``overrides`` (the paths the person changed):
    an update replaces ``base`` and applies the changes again. One imported from another program keeps the file it came
    from (``source_format``, ``source_text``), and leaves the way it came.

    ``flashing`` and ``motion`` are what the document really does, at least as much as it says
    (``documents.floor``); ``requirements`` is worked out from it. ``visibility`` server: other people here can use it and
    copy it, never change it. ``version`` guards edits (409 when somebody saved in between)."""

    __tablename__ = "visualizer_presets"

    user_id: Mapped[uuid.UUID] = _user()
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, server_default="")
    author: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    license: Mapped[str] = mapped_column(String(60), nullable=False, server_default="")
    category: Mapped[str] = mapped_column(String(40), nullable=False)  # one of the catalog's, which can grow
    tags: Mapped[list[str]] = _jsonb("'[]'::jsonb")
    document: Mapped[dict[str, Any]] = _jsonb()
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="own")
    ref: Mapped[str | None] = mapped_column(String(REF_LENGTH))
    ref_version: Mapped[str | None] = mapped_column(String(32))
    base: Mapped[dict[str, Any] | None] = _maybe_jsonb()
    overrides: Mapped[dict[str, Any] | None] = _maybe_jsonb()
    source_format: Mapped[str | None] = mapped_column(String(16))
    source_text: Mapped[str | None] = mapped_column(Text)
    flashing: Mapped[str] = mapped_column(String(8), nullable=False, server_default="none")
    motion: Mapped[str] = mapped_column(String(8), nullable=False, server_default="low")
    requirements: Mapped[dict[str, Any]] = _jsonb()
    preview_image_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("visualizer_images.id", ondelete="SET NULL")
    )
    visibility: Mapped[str] = mapped_column(String(8), nullable=False, server_default="private")
    version: Mapped[int] = _version()

    __table_args__ = (
        CheckConstraint(_in("origin", ORIGINS), name="origin"),
        CheckConstraint(f"source_format IS NULL OR {_in('source_format', SOURCE_FORMATS)}", name="source_format"),
        CheckConstraint(_in("flashing", FLASHING), name="flashing"),
        CheckConstraint(_in("motion", MOTION), name="motion"),
        CheckConstraint(_in("visibility", VISIBILITIES), name="visibility"),
        Index("ix_visualizer_presets_user", "user_id", "updated_at"),
        Index("uq_visualizer_presets_ref", "user_id", "ref", unique=True, postgresql_where=text("ref IS NOT NULL")),
        Index("ix_visualizer_presets_shared", "updated_at", postgresql_where=text("visibility = 'server'")),
        Index("ix_visualizer_presets_preview", "preview_image_id"),
    )  # fmt: skip


class VisualizerMark(Base):
    """What a person noted about a preset, also a built-in or shared one: a favorite, not in rotations, their own values of
    its controls (``overrides``: control id → value), how often they started it and when last."""

    __tablename__ = "visualizer_marks"

    user_id: Mapped[uuid.UUID] = _user(primary_key=True)
    preset_ref: Mapped[str] = mapped_column(String(REF_LENGTH), primary_key=True)
    favorite: Mapped[bool] = _flag("false")
    skip_rotation: Mapped[bool] = _flag("false")
    overrides: Mapped[dict[str, Any] | None] = _maybe_jsonb()
    uses: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_used_at: Mapped[datetime | None]

    __table_args__ = (Index("ix_visualizer_marks_used", "user_id", "last_used_at"),)


class VisualizerCollection(UUIDPrimaryKey, Timestamps, Base):
    """Presets that take turns. ``config``: the presets with their weights, the order, when to change, the transition and
    the devices and themes it is for. At most one per person is what plays when nothing else was chosen
    (``is_rotation_default``: the person's setting ``rotation_collection`` in a form the database can keep to one). ``base``: an
    installed one as it was published, so an update keeps what the person changed (migration 0116)."""

    __tablename__ = "visualizer_collections"

    user_id: Mapped[uuid.UUID] = _user()
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(String(1000), nullable=False, server_default="")
    config: Mapped[dict[str, Any]] = _jsonb()
    base: Mapped[dict[str, Any] | None] = _maybe_jsonb()
    is_rotation_default: Mapped[bool] = _flag("false")
    visibility: Mapped[str] = mapped_column(String(8), nullable=False, server_default="private")
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="own")
    ref: Mapped[str | None] = mapped_column(String(REF_LENGTH))
    ref_version: Mapped[str | None] = mapped_column(String(32))
    version: Mapped[int] = _version()

    __table_args__ = (
        CheckConstraint(_in("origin", ORIGINS), name="origin"),
        CheckConstraint(_in("visibility", VISIBILITIES), name="visibility"),
        Index("ix_visualizer_collections_user", "user_id", "updated_at"),
        Index("uq_visualizer_collections_default", "user_id", unique=True,
              postgresql_where=text("is_rotation_default")),
        Index("uq_visualizer_collections_ref", "user_id", "ref", unique=True,
              postgresql_where=text("ref IS NOT NULL")),
        Index("ix_visualizer_collections_shared", "updated_at", postgresql_where=text("visibility = 'server'")),
    )  # fmt: skip


class VisualizerRule(UUIDPrimaryKey, Timestamps, Base):
    """When something plays, show something: ``conditions`` is a tree of all/any and ``{field, op, value}``, ``action`` what is
    chosen. The first rule by ``position`` that fits wins. Ids in both follow when two things become one
    (``services/visualizer/merges.py``)."""

    __tablename__ = "visualizer_rules"

    user_id: Mapped[uuid.UUID] = _user()
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    enabled: Mapped[bool] = _flag("true")
    conditions: Mapped[dict[str, Any]] = _jsonb()
    action: Mapped[dict[str, Any]] = _jsonb()

    __table_args__ = (Index("ix_visualizer_rules_user", "user_id", "position"),)


class VisualizerTimeline(UUIDPrimaryKey, Timestamps, Base):
    """A choreography for one recording. ``recording`` says which one it was made for (length, content hash, ISRC,
    MusicBrainz id), so it's never played to another version; ``needs_check``: the file behind the track changed and its
    length with it, somebody should look at the timing. The track may go: the timeline stays."""

    __tablename__ = "visualizer_timelines"

    user_id: Mapped[uuid.UUID] = _user()
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    recording: Mapped[dict[str, Any]] = _jsonb()
    document: Mapped[dict[str, Any]] = _jsonb()
    enabled: Mapped[bool] = _flag("true")
    visibility: Mapped[str] = mapped_column(String(8), nullable=False, server_default="private")
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="own")
    ref: Mapped[str | None] = mapped_column(String(REF_LENGTH))
    ref_version: Mapped[str | None] = mapped_column(String(32))
    needs_check: Mapped[bool] = _flag("false")
    version: Mapped[int] = _version()

    __table_args__ = (
        CheckConstraint(_in("origin", ORIGINS), name="origin"),
        CheckConstraint(_in("visibility", VISIBILITIES), name="visibility"),
        Index("ix_visualizer_timelines_user", "user_id", "updated_at"),
        Index("ix_visualizer_timelines_track", "track_id"),
        Index("uq_visualizer_timelines_ref", "user_id", "ref", unique=True, postgresql_where=text("ref IS NOT NULL")),
    )  # fmt: skip


class VisualizerImage(UUIDPrimaryKey, CreatedAt, Base):
    """A picture a preset uses (texture) or is shown by (preview): ``<data dir>/visualizer/images/<user id>/<id>.webp``,
    never an ``artwork`` row (those are everyone's and can be linked). ``attached_at``: when it was last known to be used;
    null: uploaded, and nothing uses it yet. What nothing uses goes after a day."""

    __tablename__ = "visualizer_images"

    user_id: Mapped[uuid.UUID] = _user()
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    attached_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", IMAGE_KINDS), name="kind"),
        Index("ix_visualizer_images_user", "user_id", "created_at"),
        Index("ix_visualizer_images_content", "user_id", "sha256"),
    )


# --- what a Blend shares ----------------------------------------------------------------------------------------------


class VisualizerBlendTheme(Base):
    """The look a Blend shares (migration 0120): what its members see while they play from it and none of their own rules
    fits. ``action`` is a rule's action with only ``preset``, ``collection``, ``palette`` and ``colors``, of what everybody
    here can see. ``set_by_member_id``: who chose it, as a member, so the Blend's own rules of naming say who that is."""

    __tablename__ = "visualizer_blend_themes"

    blend_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("blends.id", ondelete="CASCADE"), primary_key=True)
    action: Mapped[dict[str, Any]] = _jsonb()
    set_by_member_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("blend_members.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_visualizer_blend_themes_member", "set_by_member_id"),)


class VisualizerBlendThemeOff(Base):
    """Somebody who doesn't want the look a Blend shares. It stays while the Blend chooses another one, until they want it
    again."""

    __tablename__ = "visualizer_blend_theme_offs"

    blend_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("blends.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = _user(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_visualizer_blend_theme_offs_user", "user_id"),)


# --- settings and numbers ----------------------------------------------------------------------------------------------


class VisualizerDeviceSettings(Base):
    """How the visualizer runs on one of a person's devices (profile, backend, delay of the picture, ambient mode). A
    browser that lost its device id begins with the defaults."""

    __tablename__ = "visualizer_device_settings"

    user_id: Mapped[uuid.UUID] = _user(primary_key=True)
    device_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("devices.id", ondelete="CASCADE"), primary_key=True
    )
    settings: Mapped[dict[str, Any]] = _jsonb()
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_visualizer_device_settings_device", "device_id"),)


class VisualizerUsage(Base):
    """How often and how long a person used a preset on a day, only for those who switched that on. No track, no time of
    day."""

    __tablename__ = "visualizer_usage"

    user_id: Mapped[uuid.UUID] = _user(primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    preset_ref: Mapped[str] = mapped_column(String(REF_LENGTH), primary_key=True)
    starts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    seconds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


# --- lights --------------------------------------------------------------------------------------------------------------


class VisualizerLight(UUIDPrimaryKey, Timestamps, Base):
    """A lighting controller an administrator entered. The key or password is encrypted (``core/crypto``) and never sent
    out again. ``allowed`` says who may use it: administrators, everyone with ``visualizer.use``, or the people in
    ``allowed_users`` (their ids; an account that goes is taken out). After ``failures`` in a row it's paused; a restored
    server starts with all of them off. ``snapshot``: how its lamps looked before they followed the music, until they're
    back (``snapshot_at``: when it was last known to be needed)."""

    __tablename__ = "visualizer_lights"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    address: Mapped[str] = mapped_column(String(500), nullable=False)
    credentials_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    config: Mapped[dict[str, Any]] = _jsonb()
    allowed: Mapped[str] = mapped_column(String(8), nullable=False, server_default="admins")
    allowed_users: Mapped[list[str]] = _jsonb("'[]'::jsonb")
    enabled: Mapped[bool] = _flag("true")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="unchecked")
    failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(64))  # a code, never what the device answered
    checked_at: Mapped[datetime | None]
    snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    snapshot_at: Mapped[datetime | None]
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        CheckConstraint(_in("kind", LIGHT_KINDS), name="kind"),
        CheckConstraint(_in("allowed", LIGHT_ALLOWED), name="allowed"),
        CheckConstraint(_in("status", LIGHT_STATUSES), name="status"),
    )
