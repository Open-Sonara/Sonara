"""Which of the playlists listed from a person's music-service account they already brought into Sonara.

Settings → Integrations lists a person's Spotify and TIDAL playlists to import or monitor; each one already in Sonara
is marked so the list can hide it:

* ``monitored``: the person subscribes to it (the subscription counts even if its playlist was deleted since, as
  subscribing again is refused while it exists).
* ``imported``: one of the person's imports of it still has its Sonara playlist.
* ``importing``: an import of it hasn't made its playlist yet (queued, matching, or ready for review).

An import whose playlist was deleted, or that failed or was cancelled before making one, doesn't count, and neither do
other people's imports and subscriptions. Imports are matched by the provider's playlist id, read from the link the
import was made from with the same parsers that accepted that link, so its shape (``?si=…``, ``/intl-de/``,
``listen.tidal.com``) doesn't matter. One query per listing, whatever the number of playlists.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import and_, literal, or_, select, union_all
from sqlalchemy.orm import Session

from sonara.models import ImportBatch, Playlist, SourceSubscription, User
from sonara.providers import spotify
from sonara.providers.catalog import registry
from sonara.services.providers import SOURCE_TYPES

Status = Literal["monitored", "imported", "importing"]
# Imports that may still make their playlist (failed and cancelled ones stopped; "applied" ones made it).
_PENDING = ("queued", "matching", "ready")
_RANK: dict[Status, int] = {"monitored": 0, "imported": 1, "importing": 2}


@dataclass(frozen=True, slots=True)
class InSonara:
    status: Status
    # The Sonara playlist's name; without a playlist (an import not finished, a subscription whose playlist was
    # deleted), the import's or the subscription's name.
    name: str
    playlist_id: uuid.UUID | None
    import_id: uuid.UUID | None = None
    subscription_id: uuid.UUID | None = None


def _key(provider: str, remote_id: str) -> str:
    # TIDAL playlist ids are UUIDs, which a pasted link may spell in either case; Spotify's base-62 ids are not.
    return remote_id.lower() if provider == "tidal" else remote_id


def remote_playlist_id(provider: str, link: str | None) -> str | None:
    """The provider's playlist id in a link an import was made from; None when it isn't a playlist link."""
    if not link:
        return None
    source = registry.get(provider)
    ref = source.parse_url(link) if source is not None else None
    if ref is not None:
        return ref.id if ref.kind == "playlist" else None
    if provider == "spotify":
        try:
            return spotify.parse_playlist_id(link)  # also spotify:playlist:… and any /intl-…/ prefix
        except ValueError:
            return None
    return None


def find(db: Session, user: User, provider: str, remote_ids: Iterable[str]) -> dict[str, InSonara]:
    """For each listed playlist id of ``provider`` that this person already brought into Sonara, how and as what.

    Keyed by the ids as given; ids that aren't in Sonara are left out.
    """
    wanted = {_key(provider, i): i for i in remote_ids if i}
    if not wanted:
        return {}
    imports = (
        select(literal("import").label("kind"), ImportBatch.source_ref.label("ref"), ImportBatch.id.label("id"),
               ImportBatch.name.label("name"), Playlist.id.label("playlist_id"),
               Playlist.name.label("playlist_name"), ImportBatch.created_at.label("created_at"))
        .select_from(ImportBatch)
        .outerjoin(Playlist, and_(Playlist.id == ImportBatch.playlist_id, Playlist.owner_id == user.id))
        .where(ImportBatch.owner_id == user.id, ImportBatch.source_type == SOURCE_TYPES[provider],
               ImportBatch.source_ref.is_not(None),
               or_(Playlist.id.is_not(None), ImportBatch.state.in_(_PENDING)))
    )  # fmt: skip
    subscriptions = (
        select(literal("subscription").label("kind"), SourceSubscription.source_id.label("ref"),
               SourceSubscription.id.label("id"), SourceSubscription.name.label("name"),
               Playlist.id.label("playlist_id"), Playlist.name.label("playlist_name"),
               SourceSubscription.created_at.label("created_at"))
        .select_from(SourceSubscription)
        .outerjoin(Playlist, and_(Playlist.id == SourceSubscription.playlist_id, Playlist.owner_id == user.id))
        .where(SourceSubscription.owner_id == user.id, SourceSubscription.provider == provider,
               SourceSubscription.source_kind == "playlist")
    )  # fmt: skip
    rows: list[Any] = list(db.execute(union_all(imports, subscriptions)).all())
    found: dict[str, InSonara] = {}
    # Newest first, so of two imports of the same playlist the latest one is linked.
    for row in sorted(rows, key=lambda r: r.created_at, reverse=True):
        is_subscription = row.kind == "subscription"
        remote_id = row.ref if is_subscription else remote_playlist_id(provider, row.ref)
        listed = wanted.get(_key(provider, remote_id)) if remote_id else None
        if listed is None:
            continue
        status: Status = "monitored" if is_subscription else ("imported" if row.playlist_id else "importing")
        current = found.get(listed)
        if current is not None and _RANK[current.status] <= _RANK[status]:
            continue
        found[listed] = InSonara(
            status=status,
            name=row.playlist_name or row.name,
            playlist_id=row.playlist_id,
            import_id=None if is_subscription else row.id,
            subscription_id=row.id if is_subscription else None,
        )
    return found
