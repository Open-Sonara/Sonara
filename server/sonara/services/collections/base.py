"""Shared basics of Sonara Collections: its errors and its settings."""

from __future__ import annotations

from typing import NoReturn

from sqlalchemy.orm import Session

from sonara.core.errors import SonaraError
from sonara.services.settings import CollectionSettings, get_group


class NotSupported(SonaraError):
    """Something Sonara Collections can't do on this server yet (a part of Phase 35 that isn't built, or a module
    collection kind before modules can declare one). API code ``not_supported``."""

    status_code, code = 501, "not_supported"


class CollectionsDisabled(SonaraError):
    """An administrator turned Sonara Collections off (settings ``collections.enabled``)."""

    status_code, code = 409, "collections_disabled"


def not_built(feature: str) -> NoReturn:
    """Raise :class:`NotSupported` for a part of Collections that isn't built yet."""
    raise NotSupported(f"{feature} isn't built yet.", details={"feature": feature})


def settings(db: Session) -> CollectionSettings:
    return get_group(db, "collections", CollectionSettings)


def require_enabled(db: Session) -> CollectionSettings:
    """The settings, or :class:`CollectionsDisabled` when Collections is turned off."""
    cfg = settings(db)
    if not cfg.enabled:
        raise CollectionsDisabled(
            "Sonara Collections is turned off on this server.", details={"reason": "collections_disabled"}
        )
    return cfg


def anything_monitored(db: Session) -> bool:
    """Whether any collection or followed artist is monitored (one indexed lookup each). Scheduled passes return at
    once while this is false, so a server that never uses Collections does no extra work."""
    from sqlalchemy import exists, select

    from sonara.models import Collection, FollowedArtist

    monitored = select(
        exists().where(Collection.monitoring != "disabled", Collection.state == "active")
    ).scalar_subquery()
    following = select(exists().where(FollowedArtist.monitoring != "disabled")).scalar_subquery()
    return bool(db.scalar(select(monitored | following)))


def any_collections(db: Session) -> bool:
    """Whether the server has any collection (the cheap guard of the reconcile pass)."""
    from sqlalchemy import exists, select

    from sonara.models import Collection

    return bool(db.scalar(select(exists().where(Collection.id.isnot(None)))))
