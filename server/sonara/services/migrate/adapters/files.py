"""Playlist files (decisions §13, ``files``): uploaded playlist exports, for a person (``personal``) or an
administrator (``server``).

Built by the foundation for M3U/M3U8 (reusing ``imports/parsers.parse_m3u``) so the engine runs end to end; ML adds
PLS, XSPF, JSPF, CSV/TSV with header aliases (Exportify, TuneMyMusic, Soundiiz, MediaMonkey report presets) and Sonara
JSON here, and turns ``playlists`` into ``full`` when they are in.

Every upload is one playlist; pages are one upload each (cursor ``{"upload": <index>}``). Entries become
:class:`~sonara.services.migrate.records.PlaylistItem` with the path or URL the file gives (never opened here: the
identity service maps paths through the source's path mappings).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any, ClassVar

from sonara.core.errors import ValidationFailed
from sonara.services.imports.parsers import MAX_BYTES, parse_m3u
from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters.base import (
    AdapterContext,
    BaseAdapter,
    CategoryEstimate,
    ConnectionResult,
    Page,
    Scope,
    Support,
    partial,
)
from sonara.services.migrate.adapters.module import InvalidRecord

READABLE = ("m3u",)


class FilesAdapter(BaseAdapter):
    id: ClassVar[str] = "files"
    name: ClassVar[str] = "Playlist files"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal", "server")
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = "M3U and M3U8 playlists"
    categories: ClassVar[dict[str, Support]] = {
        "playlists": partial("Only M3U and M3U8 files are read so far; other playlist formats aren't."),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("m3u", "m3u8")
    limitations: ClassVar[tuple[str, ...]] = (
        "A playlist file names tracks by path, URL or title: tracks Sonara can't identify wait for review.",
        "At most 10,000 entries per file.",
    )
    requirements: ClassVar[tuple[str, ...]] = ("One uploaded file per playlist.",)

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        if not ctx.uploads:
            return ConnectionResult(ok=False, detail="Upload at least one playlist file.")
        unreadable = [k for k in ctx.upload_kinds if k not in READABLE]
        if unreadable:
            return ConnectionResult(
                ok=False, detail=f"These files can't be read yet: {', '.join(unreadable)}."
            )
        return ConnectionResult(ok=True, detail=f"{len(ctx.uploads)} playlist file(s).")

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        if category != "playlists":
            return CategoryEstimate(category=category, unavailable="Playlist files only hold playlists.")
        readable = sum(1 for k in ctx.upload_kinds if k in READABLE)
        return CategoryEstimate(category=category, records=readable,
                                unsupported=len(ctx.upload_kinds) - readable or None)  # fmt: skip

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        if category != "playlists":
            yield from super().iter_records(ctx, category, cursor, source_user_id=source_user_id)
            return
        start = int((cursor or {}).get("upload", 0))
        for index in range(start, len(ctx.uploads)):
            following = {"upload": index + 1} if index + 1 < len(ctx.uploads) else None
            kind = ctx.upload_kinds[index] if index < len(ctx.upload_kinds) else "unknown"
            yield Page(records=[self._playlist(ctx, index, kind)], cursor=following, total=len(ctx.uploads))

    def _playlist(self, ctx: AdapterContext, index: int, kind: str) -> Any:
        path = ctx.uploads[index]
        key = (
            f"upload:{ctx.source.upload_ids[index]}"
            if index < len(ctx.source.upload_ids)
            else f"upload:{index}"
        )
        if kind not in READABLE:
            return InvalidRecord(f"{kind} files can't be read yet")
        with path.open("rb") as f:
            content = f.read(MAX_BYTES + 1)
        if len(content) > MAX_BYTES:
            return InvalidRecord(f"playlist files are limited to {MAX_BYTES // (1024 * 1024)} MB")
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("latin-1")
        try:
            parsed = parse_m3u(text, name=f"Playlist {index + 1}")
        except ValidationFailed as exc:
            return InvalidRecord("; ".join(m for ms in (exc.details or {}).get("fields", {}).values() for m in ms)
                                 or exc.message)  # fmt: skip
        items = []
        for position, entry in enumerate(parsed.entries):
            provider_ids = {"spotify": entry.source_id} if entry.source_id else {}
            track = rec.TrackRecord(source_id=entry.location or entry.source_url or f"{key}#{position}",
                                    title=rec.text(entry.title), artists=[a for a in entry.artists if a][:20],
                                    album=rec.text(entry.album), duration_ms=entry.duration_ms, isrc=entry.isrc,
                                    provider_ids=provider_ids, path=entry.location)  # fmt: skip
            items.append(rec.PlaylistItem(track=track, position=position))
        return rec.PlaylistRecord(source_id=key, name=rec.text(parsed.name, rec.NAME_MAX) or f"Playlist {index + 1}",
                                  items=items, visibility="private")  # fmt: skip


ADAPTERS = (FilesAdapter(),)
