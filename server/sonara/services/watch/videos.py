"""WM: music video monitoring (§53.20). Channel targets (kind ``channel``) for selected artist channels read the
public YouTube channel Atom feed through ``core/outbound`` ("latest uploads only, about 15"; existing yt-dlp channel
subscriptions stay); monitored artists' videos come from the existing matching (MusicBrainz url-rels, modules, a
bounded yt-dlp search — never bulk per-artist searching, WC26). Classification (:data:`KINDS`) and filters
(:data:`EXCLUDED`: duration, ``#shorts``, keywords; configurable). Verified videos are linked to recordings
(``track_video_links``). Policies (:data:`POLICIES`) per target or profile; never auto-acquire every upload; local
acquisition within ``video_room`` and the video storage cap. Change events of type ``video`` +
``watch.music_video_discovered``. Videos have no reliable release dates: they appear by discovery date, labelled.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from sonara.models import ExternalCatalogReference, MonitoringTarget, User
from sonara.services.watch.base import Page, not_built
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import InboxItem, RequestBudget

KINDS = ("official", "lyric", "acoustic", "live", "visualizer", "alternate")
EXCLUDED = ("interview", "promo", "teaser", "reaction", "short")
POLICIES = ("notify", "external", "wishlist", "acquire", "replicate")
VideoAction = Literal["link", "unlink", "wishlist", "acquire", "dismiss"]


@dataclass(slots=True)
class VideoView:
    """A discovered music video for the person (by discovery date)."""

    id: uuid.UUID  # music_videos.id
    title: str
    channel: str | None
    kind: str | None  # KINDS, None when unclassified
    duration: float | None
    discovered_at: datetime
    artist_id: uuid.UUID | None
    track_ids: list[uuid.UUID] = field(default_factory=list)  # linked recordings
    policy: str | None = None  # the policy that applied
    state: str | None = None  # notified, wishlisted, acquiring, acquired, dismissed
    source: str | None = None  # youtube, module …


def prepare_channel(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"channel_url"}`` or ``{"channel_id"}`` (validated); ``filters``: ``{"kinds", "exclude",
    "policy", "min_duration", "max_duration"}``."""
    not_built("Music video channels")


def check_channel(db: Session, ref: ExternalCatalogReference, targets: list[MonitoringTarget],
                  budget: RequestBudget) -> int:  # fmt: skip
    """Read the channel's feed (conditionally) once; classify, filter and record new videos; apply each owner's
    policy. Returns new matches."""
    not_built("Music video channels")


def discover_for_artists(db: Session, budget: RequestBudget, *, limit: int = 20) -> int:
    """Videos for monitored artists through the existing matching, bounded per run. Returns new videos."""
    not_built("Music video discovery")


def classify(
    title: str, *, duration: float | None, description: str | None = None
) -> tuple[str | None, str | None]:
    """``(kind, excluded)``: a kind from :data:`KINDS` (None when unclear) and an exclusion from :data:`EXCLUDED`
    (None when included)."""
    not_built("Music video classification")


def list_videos(db: Session, user: User, *, kind: str | None = None, state: str | None = None,
                artist_id: uuid.UUID | None = None, limit: int = 50,
                cursor: str | None = None) -> Page[VideoView]:  # fmt: skip
    """``GET /watch/videos``: the person's discovered videos, newest discovery first."""
    not_built("Music video monitoring")


def act(db: Session, user: User, video_id: uuid.UUID, action: VideoAction,
        params: dict[str, Any] | None = None) -> VideoView:  # fmt: skip
    """``POST /watch/videos/{id}/action``: link to a recording, wishlist, acquire (``acquisition.manage`` or
    ``downloads.create`` per the existing video rules) or dismiss."""
    not_built("Music video monitoring")


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``videos`` (kind ``music_video``, key ``video:<id>``)."""
    not_built("Music videos in the Discovery Inbox")


__all__ = ["EXCLUDED", "KINDS", "POLICIES", "VideoView", "act", "check_channel", "classify", "discover_for_artists",
           "inbox_items", "list_videos", "prepare_channel"]  # fmt: skip
