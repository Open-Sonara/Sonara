"""When an account is deleted: rows go by their foreign keys (what the person made, marked, set up), here go the files and
their name on what others own."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from sqlalchemy import Text, cast, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.paths import safe_join
from sonara.models import VisualizerLight
from sonara.worker import dispatch

__all__ = ["images_dir", "on_user_deleted"]


def images_dir() -> Path:
    """``<data dir>/visualizer/images``: a folder per person, a WebP file per row of ``visualizer_images``."""
    return get_settings().data_dir / "visualizer" / "images"


def on_user_deleted(db: Session, user_id: uuid.UUID) -> None:
    """The person's pictures go once the deletion is committed, and they are taken off the lights that were open to them."""
    folder = safe_join(images_dir(), str(user_id))
    dispatch.after_commit(db, lambda: shutil.rmtree(folder, ignore_errors=True))
    name = str(user_id)
    for light in db.scalars(
        select(VisualizerLight).where(cast(VisualizerLight.allowed_users, Text).contains(name))
    ):
        light.allowed_users = [u for u in light.allowed_users if u != name]
