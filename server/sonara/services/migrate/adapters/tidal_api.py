"""TIDAL, connected (``tidal_api``; builder MS, decisions §13, research §10).

**Access.** The person's existing TIDAL connection (``services/tidal_account``: OAuth with PKCE, tokens encrypted and
refreshed there; only TIDAL's fixed API host). Favorites need the ``collection.read`` scope, asked for only when the
person starts a TIDAL migration (``POST /migration/connections/tidal/authorize``); a connection made for playlist
import keeps working and favorites and follows say "reconnect" (``needs_permission``) until then.

**Read-only.** ``GET`` on :data:`READ_PATHS` only: the collection's items (``/userCollectionTracks|Albums|Artists/me
/relationships/items``), own playlists (``/playlists?filter[owners.id]=me``) and their items, and the multi-get
lookups (``/tracks``, ``/albums``, ``/artists`` with ``filter[id]``) for names; never a write scope or endpoint.

**Data.** Favorite tracks and albums with ``meta.addedAt`` (favorites), favorite artists (follows), own playlists in
order (``meta.itemId`` keeps intentional duplicates apart; a track TIDAL no longer serves keeps its slot as an
unmatched entry). Cursor paging (``page[cursor]``) is kept in the job's checkpoint, so a run resumes on the page it
stopped at. No listening history, play counts, ratings or folders (not available to third-party apps). Every run reads
everything again (removals need a full pass).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any, ClassVar

from sonara.core.errors import ValidationFailed
from sonara.models import ProviderAccount, User
from sonara.providers.catalog import tidal as provider
from sonara.providers.catalog.base import AuthRequired, NotFoundError, ProviderError, Unavailable
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CapabilityReport,
    CategoryEstimate,
    ConnectionResult,
    Page,
    Scope,
    Support,
    full,
    partial,
    unsupported,
)
from sonara.services.migrate.adapters.server_common import (
    allow,
    area,
    as_dict,
    declared,
    failure,
    isrc,
    names,
    parse_time,
)
from sonara.services.migrate.base import SourceUnreachable

READ_PATHS = ("/users/me", "/userCollectionTracks/me/relationships/items", "/userCollectionAlbums/me/relationships/items",
              "/userCollectionArtists/me/relationships/items", "/playlists", "/playlists/{id}/relationships/items",
              "/tracks", "/albums", "/artists")  # fmt: skip
COLLECTION_SCOPE = "collection.read"
NEEDS = {"favorites": COLLECTION_SCOPE, "follows": COLLECTION_SCOPE, "playlists": "playlists.read"}
RECONNECT = "Reconnect TIDAL from the Migration center to let Sonara read your {what} (TIDAL asks you once)."
WHAT = {"favorites": "favorite tracks and albums", "follows": "favorite artists", "playlists": "playlists"}
BATCH = 20  # TIDAL's multi-get takes at most 20 ids


def _account(ctx: AdapterContext) -> ProviderAccount | None:
    from sonara.services import tidal_account as service

    row: ProviderAccount | None = None
    if ctx.source.provider_account_id is not None:
        row = ctx.db.get(ProviderAccount, ctx.source.provider_account_id)
    if row is None:
        row = service.account(ctx.db, ctx.source.owner_id)
    if row is None or row.provider != service.PROVIDER or row.user_id != ctx.source.owner_id:
        return None
    return row


def missing_scopes(row: ProviderAccount | None, categories: tuple[str, ...] = tuple(NEEDS)) -> list[str]:
    granted = set(row.scopes or []) if row is not None else set()
    return [c for c in categories if NEEDS[c] not in granted]


def _client(ctx: AdapterContext) -> provider.Tidal:
    from sonara.services import tidal_account as service

    row = _account(ctx)
    owner = ctx.db.get(User, ctx.source.owner_id)
    if row is None or owner is None:
        raise SourceUnreachable("Connect your TIDAL account first (Settings, Integrations, or the Migration center).",
                                details={"reason": "no_credential"})  # fmt: skip
    try:
        return service.client_for(ctx.db, owner)
    except ValidationFailed as exc:
        raise SourceUnreachable(exc.message, details={"reason": "unauthorized"}) from None


def call(
    client: provider.Tidal, name: str, path: str, params: dict[str, Any] | None = None
) -> provider.Document:
    """One read-only ``GET`` (``name``: its :data:`READ_PATHS` entry)."""
    allow(name, READ_PATHS)
    try:
        return client.get(path, params)
    except AuthRequired:
        raise SourceUnreachable("TIDAL rejected the connection: reconnect TIDAL.",
                                details={"reason": "unauthorized"}) from None  # fmt: skip
    except NotFoundError:
        raise
    except Unavailable:
        raise SourceUnreachable("TIDAL is busy or unreachable; Sonara tries again later.",
                                details={"reason": "unavailable"}) from None  # fmt: skip
    except ProviderError as exc:
        if "HTTP 401" in str(exc) or "HTTP 403" in str(exc):
            raise SourceUnreachable("TIDAL refused the request: reconnect TIDAL from the Migration center.",
                                    details={"reason": "unauthorized"}) from None  # fmt: skip
        raise SourceUnreachable(
            "TIDAL couldn't answer the request.", details={"reason": "malformed"}
        ) from None


def _items(doc: provider.Document, kind: str) -> list[dict[str, Any]]:
    data = doc.data if isinstance(doc.data, list) else []
    return [i for i in data if isinstance(i, dict) and i.get("type") == kind and i.get("id") is not None]


def _meta(item: dict[str, Any]) -> dict[str, Any]:
    return as_dict(item.get("meta"))


def _track_record(found: Any) -> rec.TrackRecord:
    return rec.TrackRecord(source_id=rec.source_key(found.id), title=rec.text(found.title), artists=names(found.artists),
                           album=rec.text(found.album), duration_ms=found.duration_ms, isrc=isrc(found.isrc),
                           year=found.release_year, provider_ids={"tidal": str(found.id)},
                           explicit=found.explicit if isinstance(found.explicit, bool) else None)  # fmt: skip


def _missing_track(track_id: str) -> rec.TrackRecord:
    """A slot for a track TIDAL no longer serves (kept unmatched; never guessed)."""
    return rec.TrackRecord(source_id=rec.source_key(track_id), provider_ids={"tidal": track_id},
                           extra={"unavailable": True})  # fmt: skip


class TidalApiAdapter(BaseAdapter):
    id: ClassVar[str] = "tidal_api"
    name: ClassVar[str] = "TIDAL (connected)"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal",)
    auth_methods: ClassVar[tuple[str, ...]] = ("oauth",)
    supported_versions: ClassVar[str | None] = "TIDAL API v2"
    categories: ClassVar[dict[str, Support]] = {
        "playlists": partial("Your own playlists in order; playlist folders aren't available to other apps."),
        "favorites": full(),
        "follows": full(),
        "history": unsupported("TIDAL's API has no listening history."),
        "play_counts": unsupported("TIDAL's API has no play counts."),
        "ratings": unsupported("TIDAL has no ratings."),
    }
    limitations: ClassVar[tuple[str, ...]] = (
        "No listening history, play counts, ratings or folders (TIDAL doesn't offer them to other apps).",
        "Every run reads everything again.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "Your TIDAL connection, allowed to read your collection (Sonara asks when you start).",
        "An administrator's TIDAL app credentials (Settings, Integrations, API keys).",
    )

    # --- connection ------------------------------------------------------------------------------------------

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        client = _client(ctx)
        doc = call(client, "/users/me", "/users/me")
        user = doc.data if isinstance(doc.data, dict) else {}
        attrs = as_dict(user.get("attributes"))
        name = rec.text(attrs.get("username") or attrs.get("firstName") or user.get("id"), 200)
        detail = f"Connected to TIDAL as {name}." if name else "Connected to TIDAL."
        missing = missing_scopes(_account(ctx))
        if missing:
            detail += " " + RECONNECT.format(what=", ".join(WHAT[c] for c in missing))
        return ConnectionResult(ok=True, version="TIDAL API v2", detail=detail,
                                installation_id=f"tidal:{user.get('id')}" if user.get("id") else None,
                                account_ref=rec.text(user.get("id"), 255))  # fmt: skip

    def detect_version(self, ctx: AdapterContext) -> str | None:
        return "TIDAL API v2"

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        report = declared(self.id, "TIDAL API v2", self.categories)
        row = _account(ctx)
        if row is None or row.status != "connected":
            why = Support("needs_permission", "Connect your TIDAL account first." if row is None
                          else "Your TIDAL connection needs to be renewed: reconnect TIDAL.")  # fmt: skip
            for category in NEEDS:
                report.narrow(category, why)
        else:
            for category in missing_scopes(row):
                report.narrow(category, Support("needs_permission", RECONNECT.format(what=WHAT[category])))
        report.areas = {
            "libraries": area("unsupported", "TIDAL is a streaming service: there is no library of files."),
            "users": area("unsupported", "Your own account only."),
            "media_files": area("unsupported", "Sonara never downloads TIDAL audio (metadata only)."),
            "playlists": report.get("playlists"),
            "favorites": report.get("favorites"),
            "history": report.get("history"),
            "ratings": report.get("ratings"),
            "collections": area("unsupported", "TIDAL's collection folders aren't available to other apps."),
            "monitoring": area("unsupported", "Favorite artists come with follows."),
            "incremental": area("unsupported", "Every run reads everything again (removals need a full pass)."),
            "export_limits": area("full"),
            "required_permissions": area("full") if row is not None and not missing_scopes(row)
            else area("needs_permission", RECONNECT.format(what="collection")),
        }  # fmt: skip
        return report

    # --- records ---------------------------------------------------------------------------------------------

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category not in NEEDS:
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        if missing_scopes(_account(ctx), (category,)):
            yield Page(records=[failure(RECONNECT.format(what=WHAT[category]))])
            return
        client = _client(ctx)
        user = source_user_id
        if category == "favorites":
            state = dict(cursor or {})
            if state.get("phase", "tracks") == "tracks":
                yield from self._collection(client, "tracks", state.get("cursor"),
                                            lambda items: self._favorite_tracks(client, items, user),
                                            phase="tracks", then={"phase": "albums"})  # fmt: skip
                state = {}
            yield from self._collection(client, "albums", state.get("cursor"),
                                        lambda items: self._favorite_albums(client, items, user), phase="albums",
                                        then=None)  # fmt: skip
        elif category == "follows":
            yield from self._collection(client, "artists", (cursor or {}).get("cursor"),
                                        lambda items: self._follows(client, items, user), phase=None,
                                        then=None)  # fmt: skip
        else:
            yield from self._playlist_pages(client, user, cursor)

    def _collection(self, client: provider.Tidal, kind: str, start: str | None,
                    convert: Callable[[list[dict[str, Any]]], list[Any]], *, phase: str | None,
                    then: dict[str, Any] | None) -> Iterator[Page]:  # fmt: skip
        """Follow a collection's cursor pages; each page's cursor is the next page's ``page[cursor]``."""
        name = f"/userCollection{kind.capitalize()}/me/relationships/items"
        page_cursor = start
        while True:
            params: dict[str, Any] = {"page[cursor]": page_cursor} if page_cursor else {}
            doc = call(client, name, name, params)
            items = _items(doc, kind)
            following_cursor = provider.next_cursor(doc.links)
            if following_cursor and items:
                following: dict[str, Any] | None = {
                    **({"phase": phase} if phase else {}),
                    "cursor": following_cursor,
                }
            else:
                following = then
            yield Page(records=convert(items), cursor=following)
            if not (following_cursor and items):
                return
            page_cursor = following_cursor

    @staticmethod
    def _favorite_tracks(client: provider.Tidal, items: list[dict[str, Any]], user: str) -> list[Any]:
        ids = [str(i["id"]) for i in items]
        found = {t.id: t for t in _lookup(lambda chunk: client.tracks(chunk), ids)}
        out: list[Any] = []
        for item in items:
            track_id = str(item["id"])
            record = _track_record(found[track_id]) if track_id in found else _missing_track(track_id)
            out.append(rec.FavoriteRecord(source_id=rec.source_key(f"track:{track_id}"), kind="track",
                                          source_user_id=user, track=record,
                                          created_at=parse_time(_meta(item).get("addedAt"))))  # fmt: skip
        return out

    @staticmethod
    def _favorite_albums(client: provider.Tidal, items: list[dict[str, Any]], user: str) -> list[Any]:
        ids = [str(i["id"]) for i in items]
        albums: dict[str, tuple[str | None, str | None]] = {}
        for start in range(0, len(ids), BATCH):
            doc = call(
                client, "/albums", "/albums", {"filter[id]": ids[start : start + BATCH], "include": "artists"}
            )
            for album in _items(doc, "albums"):
                artists = names(
                    as_dict(a.get("attributes")).get("name") for a in doc.related(album, "artists")
                )
                albums[str(album["id"])] = (rec.text(as_dict(album.get("attributes")).get("title")),
                                            artists[0] if artists else None)  # fmt: skip
        return [rec.FavoriteRecord(source_id=rec.source_key(f"album:{i['id']}"), kind="album", source_user_id=user,
                                   name=albums.get(str(i["id"]), (None, None))[0],
                                   artist=albums.get(str(i["id"]), (None, None))[1],
                                   created_at=parse_time(_meta(i).get("addedAt")))
                for i in items if str(i["id"]) in albums]  # fmt: skip

    @staticmethod
    def _follows(client: provider.Tidal, items: list[dict[str, Any]], user: str) -> list[Any]:
        ids = [str(i["id"]) for i in items]
        artists: dict[str, str] = {}
        for start in range(0, len(ids), BATCH):
            doc = call(client, "/artists", "/artists", {"filter[id]": ids[start : start + BATCH]})
            for artist in _items(doc, "artists"):
                name = rec.text(as_dict(artist.get("attributes")).get("name"), rec.NAME_MAX)
                if name:
                    artists[str(artist["id"])] = name
        return [rec.FollowRecord(source_id=rec.source_key(i["id"]), name=artists[str(i["id"])], source_user_id=user,
                                 provider_ids={"tidal": str(i["id"])},
                                 followed_at=parse_time(_meta(i).get("addedAt")))
                for i in items if str(i["id"]) in artists]  # fmt: skip

    def _playlists(self, client: provider.Tidal) -> list[dict[str, Any]]:
        listed: list[dict[str, Any]] = []
        page_cursor: str | None = None
        while len(listed) < 10_000:
            params: dict[str, Any] = {"filter[owners.id]": "me"}
            if page_cursor:
                params["page[cursor]"] = page_cursor
            doc = call(client, "/playlists", "/playlists", params)
            listed += _items(doc, "playlists")
            page_cursor = provider.next_cursor(doc.links)
            if not page_cursor:
                break
        unique = {str(p["id"]): p for p in reversed(listed)}
        return sorted(unique.values(), key=lambda p: str(p["id"]))

    def _playlist_items(self, client: provider.Tidal, playlist_id: str) -> list[rec.PlaylistItem]:
        entries: list[dict[str, Any]] = []
        page_cursor: str | None = None
        name = "/playlists/{id}/relationships/items"
        while len(entries) < 20_000:
            doc = call(client, name, f"/playlists/{playlist_id}/relationships/items",
                       {"page[cursor]": page_cursor} if page_cursor else None)  # fmt: skip
            entries += _items(doc, "tracks")  # videos are skipped
            page_cursor = provider.next_cursor(doc.links)
            if not page_cursor:
                break
        found = {
            t.id: t for t in _lookup(lambda chunk: client.tracks(chunk), [str(e["id"]) for e in entries])
        }
        items: list[rec.PlaylistItem] = []
        for entry in entries:
            track_id = str(entry["id"])
            record = _track_record(found[track_id]) if track_id in found else _missing_track(track_id)
            meta = _meta(entry)
            if meta.get("itemId"):
                record.extra["playlist_item_id"] = str(meta["itemId"])[:100]
            items.append(
                rec.PlaylistItem(track=record, position=len(items), added_at=parse_time(meta.get("addedAt")))
            )
        return items

    def _playlist_pages(
        self, client: provider.Tidal, user: str, cursor: dict[str, Any] | None
    ) -> Iterator[Page]:
        listed = self._playlists(client)
        index = int((cursor or {}).get("index", 0))
        while index < len(listed):
            playlist = listed[index]
            attrs = as_dict(playlist.get("attributes"))
            access = str(attrs.get("accessType") or "").upper()
            try:
                items = self._playlist_items(client, str(playlist["id"]))
            except NotFoundError:
                yield Page(records=[failure("A TIDAL playlist disappeared while it was read.")],
                           cursor={"index": index + 1} if index + 1 < len(listed) else None, total=len(listed))  # fmt: skip
                index += 1
                continue
            record = rec.PlaylistRecord(source_id=rec.source_key(playlist["id"]),
                                        name=rec.text(attrs.get("name"), rec.NAME_MAX) or "TIDAL playlist",
                                        source_user_id=user,
                                        description=rec.text(attrs.get("description"), rec.DESCRIPTION_MAX),
                                        items=items,
                                        visibility="public" if access == "PUBLIC" else "private" if access else "unknown",
                                        created_at=parse_time(attrs.get("createdAt")),
                                        updated_at=parse_time(attrs.get("lastModifiedAt")),
                                        extra={"url": f"https://tidal.com/browse/playlist/{playlist['id']}"})  # fmt: skip
            following = {"index": index + 1} if index + 1 < len(listed) else None
            yield Page(records=[record], cursor=following, total=len(listed))
            index += 1

    # --- previews --------------------------------------------------------------------------------------------

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category not in NEEDS:
            return CategoryEstimate(category=category)
        if missing_scopes(_account(ctx), (category,)):
            return CategoryEstimate(category=category, unavailable=RECONNECT.format(what=WHAT[category]))
        if category == "playlists":
            return CategoryEstimate(category=category, records=len(self._playlists(_client(ctx))))
        return CategoryEstimate(category=category)  # TIDAL's totals are approximate: counted while importing


def _lookup(fetch: Callable[[list[str]], list[Any]], ids: list[str]) -> list[Any]:
    """Tracks by id through the provider's batched lookup, errors mapped like :func:`call`'s."""
    if not ids:
        return []
    allow("/tracks", READ_PATHS)
    try:
        return fetch(ids)
    except AuthRequired:
        raise SourceUnreachable("TIDAL rejected the connection: reconnect TIDAL.",
                                details={"reason": "unauthorized"}) from None  # fmt: skip
    except Unavailable:
        raise SourceUnreachable("TIDAL is busy or unreachable; Sonara tries again later.",
                                details={"reason": "unavailable"}) from None  # fmt: skip
    except NotFoundError:
        return []
    except ProviderError:
        raise SourceUnreachable(
            "TIDAL couldn't answer the request.", details={"reason": "malformed"}
        ) from None


ADAPTERS = (TidalApiAdapter(),)
