"""B1 (identity): catalog knowledge stored in the database (§51.4, §51.7, §51.8). Release groups, editions and their
tracklists come from catalog providers (``providers/catalog``: capabilities ``artist_discography``,
``release_groups``, ``release_tracklists``, ``upcoming_releases``) and link to owned albums; pages read only stored
rows, never call a provider while serving a request. Provider failures never delete or downgrade what was verified
(an edition keeps ``catalog_state`` and its tracklist; the reference records the error).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Album, ReleaseEdition, ReleaseGroup, User
from sonara.providers.catalog.base import ExternalCollection
from sonara.services.collections.base import not_built


def discography(db: Session, user: User, artist_id: uuid.UUID, *, release_type: str | None = None,
                ownership: str | None = None, completion: str | None = None, year: int | None = None,
                monitored: bool | None = None, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET /artists/{id}/discography``: the artist's releases from stored catalog rows next to owned albums, grouped
    in the categories of §51.7 (``studio``, ``single``, ``ep``, ``live``, ``compilation``, ``soundtrack``,
    ``collaboration``, ``appearance``, ``re_recording``, ``other``). Filters: ``release_type`` (a category),
    ``ownership`` (``owned``, ``partial``, ``missing``), ``completion`` (``complete``, ``incomplete``), ``year``,
    ``monitored``. Returns ``{artist, items: [release], next_cursor, refreshed_at, provisional}``; a release is
    ``{release_group_id, edition_id, album_id, title, artwork_url, release_date, category, edition, expected,
    owned, missing, completion, monitored, external (not in the library), availability, quality}``."""
    not_built("Artist discographies")


def release_group(db: Session, user: User, group_id: uuid.UUID) -> dict[str, Any]:
    """``GET /release-groups/{id}``: the group, its editions (with ownership counts) and the preferred edition of the
    user's monitoring, if any."""
    not_built("Release groups")


def edition(db: Session, user: User, edition_id: uuid.UUID) -> dict[str, Any]:
    """``GET /release-editions/{id}``: an edition with its tracklist; each position has its match state and the owned
    track that satisfies it (if any)."""
    not_built("Release editions")


def album_editions(db: Session, user: User, album_id: uuid.UUID) -> dict[str, Any]:
    """``GET /albums/{id}/editions``: the editions of the owned album's release group, which one the album is, and
    the comparison of §51.8 (shared, exclusive, bonus, other masterings, extra discs, ordering, owned, missing)."""
    not_built("Album editions")


def compare_editions(db: Session, user: User, edition_ids: list[uuid.UUID]) -> dict[str, Any]:
    """``GET /release-editions/compare?ids=``: the comparison of 2-6 editions of one group."""
    not_built("Edition comparison")


def link_album(db: Session, album: Album) -> ReleaseEdition | None:
    """The edition an owned album is (``release_editions.album_id``), created from its MusicBrainz release id or its
    stored tracklist when there is none yet (``catalog_state`` ``provisional`` from ``total_tracks``); None when
    nothing is known. Never calls a provider."""
    not_built("Linking albums to editions")


def store_release_group(db: Session, provider: str, found: ExternalCollection, *,
                        artist_id: uuid.UUID | None = None) -> ReleaseGroup:  # fmt: skip
    """Upsert a release group (and its listed editions, without tracklists) from a provider answer; records the
    provider reference. Used by catalog refreshes (B2)."""
    not_built("Storing release groups")


def store_release(db: Session, provider: str, found: ExternalCollection, *,
                  release_group: ReleaseGroup | None = None) -> ReleaseEdition:  # fmt: skip
    """Upsert an edition and its tracklist from a provider answer (positions keyed by disc and position; each
    position gets its ``identity_key``). A partial answer never removes verified positions."""
    not_built("Storing releases")


def fetch_release(db: Session, edition: ReleaseEdition, *, budget: Any) -> bool:
    """Fetch an edition's tracklist from the best provider within ``budget`` (catalog requests, see
    ``limits.CatalogBudget``); returns whether it was fetched. Failures are recorded on the reference."""
    not_built("Fetching tracklists")
