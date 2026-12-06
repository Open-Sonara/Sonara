"""Sonara migration bundles (``sonara_bundle``; builder MP, decisions §14).

Contract: an uploaded ``*.sonara-migration.zip`` validated (``manifest.json`` format and version, archive caps,
sha256 per member) and read member by member (JSONL per category) into normalized records handed to the other
builders' writers; Flow workflows imported turned off; source ids become mappings, destination ids are never copied.

**Testing the source** validates the whole bundle (``bundles.read_manifest``: caps, format version, the file list,
every checksum) and records the origin installation as the source's installation id and the origin's Sonara version
as its version. **Capabilities** come from the manifest: a category the bundle doesn't hold is unsupported ("not in
this bundle"). **Records** are read a page of :data:`PAGE` lines at a time (the cursor is the member's line number),
each member's checksum verified again before it's read.

**Echo prevention** (MX49): every source id names the installation it started on, and rows imported from a bundle
keep their origin's id when exported again. A record that started on *this* server and whose row is still here is
skipped, whichever server the bundle comes from (A to B and back to A), so moving data back and forth never duplicates
it; the preview counts them. The manifest names the installations each member's records started on, so only members
that hold records from this server are checked.

**Accounts.** Personal bundles hold one person's data (imported into the account of whoever imports it); server
bundles list their accounts (``discover_users``) and hold each account's data apart, so an administrator maps source
accounts to Sonara accounts first (passwords never travel: mapped accounts keep their own, new ones get a claim
invitation).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

from sqlalchemy import select
from sqlalchemy.orm import Session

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
from sonara.services.migrate.base import UnreadableFile

PAGE = 500
_NOT_IN_BUNDLE = "Not in this bundle."
_MEDIA = ("Copying audio files out of a bundle isn't built yet: copy its media folder into a library folder and scan "
          "it; recordings then match by checksum, MusicBrainz id or ISRC.")  # fmt: skip
_LIBRARY = ("Recordings are matched to the ones Sonara has by their identifiers; the bundle's recording relationships "
            "aren't imported yet.")  # fmt: skip


def _bundle_path(ctx: AdapterContext) -> Path | None:
    for path, kind in zip(ctx.uploads, ctx.upload_kinds, strict=False):
        if kind == "zip":
            return path
    return None


class SonaraBundleAdapter(BaseAdapter):
    id: ClassVar[str] = "sonara_bundle"
    name: ClassVar[str] = "Sonara migration bundle"
    scopes: ClassVar[tuple[Scope, ...]] = ("personal", "server")
    auth_methods: ClassVar[tuple[str, ...]] = ("upload",)
    supported_versions: ClassVar[str | None] = "Bundles from Sonara 1.10.0 and later (format version 1)"
    categories: ClassVar[dict[str, Support]] = {
        "users": full(),
        "library": partial(_LIBRARY),
        "tags": full(),
        "playlists": full(),
        "smart_playlists": full(),
        "favorites": full(),
        "ratings": full(),
        "follows": full(),
        "history": full(),
        "play_counts": full(),
        "collections": full(),
        "monitoring": full(),
        "quality_profiles": full(),
        "lyrics": full(),
        "music_videos": full(),
        "automation": full(),
        "preferences": full(),
        "settings": full(),
        "media": unsupported(_MEDIA),
    }
    export_formats: ClassVar[tuple[str, ...]] = ("zip",)
    limitations: ClassVar[tuple[str, ...]] = (
        "Bundles aren't encrypted: keep the file safe.",
        "Audio files inside a bundle aren't copied into the library yet.",
        "Recording relationships travel in the bundle but aren't imported yet.",
    )
    requirements: ClassVar[tuple[str, ...]] = (
        "Upload the .sonara-migration.zip file a Sonara server exported.",
    )
    built: ClassVar[bool] = True

    # --- the bundle ---------------------------------------------------------------------------------------------

    def _manifest(self, ctx: AdapterContext, *, verify: bool = False) -> Any:
        from sonara.services.migrate import bundles

        path = _bundle_path(ctx)
        if path is None:
            raise UnreadableFile("Upload a Sonara migration bundle (.sonara-migration.zip).",
                                 details={"reason": "not_an_archive"})  # fmt: skip
        return bundles.read_manifest(path, verify=verify)

    def test(self, ctx: AdapterContext) -> ConnectionResult:
        if _bundle_path(ctx) is None:
            return ConnectionResult(
                ok=False, detail="Upload a Sonara migration bundle (.sonara-migration.zip)."
            )
        try:
            manifest = self._manifest(ctx, verify=True)
        except UnreadableFile as exc:
            return ConnectionResult(ok=False, detail=exc.message)
        people = manifest.users()
        detail = (f"A {manifest.scope} bundle from Sonara {manifest.sonara_version} exported "
                  f"{manifest.exported_at[:10]}: {sum(manifest.counts.values()):,} records"
                  + (f" of {len(people)} accounts." if people else "."))  # fmt: skip
        return ConnectionResult(ok=True, detail=detail, version=manifest.sonara_version,
                                installation_id=manifest.instance_id)  # fmt: skip

    def detect_version(self, ctx: AdapterContext) -> str | None:
        version: str = self._manifest(ctx).sonara_version
        return version

    def capabilities(self, ctx: AdapterContext) -> CapabilityReport:
        manifest = self._manifest(ctx)
        held = {str(info.get("category")) for info in manifest.member_info.values()}
        report = CapabilityReport(adapter=self.id, version=manifest.sonara_version)
        for category, declared in self.categories.items():
            if category == "users":
                level = declared if manifest.scope == "server" and "users" in held else unsupported(
                    "A personal bundle holds one person's data: it goes into your account.")  # fmt: skip
            elif category == "media":
                level = declared if manifest.media else unsupported(_NOT_IN_BUNDLE)
            elif category in held:
                level = Support(declared.level, declared.reason, declared.incremental)
            else:
                level = unsupported(_NOT_IN_BUNDLE)
            report.categories[category] = level
        if manifest.scope == "server":
            report.notes.append(
                "A server bundle: map its accounts to Sonara accounts before importing their data."
            )
        return report

    def discover_users(self, ctx: AdapterContext) -> list[Any]:
        from sonara.services.migrate import bundles

        manifest = self._manifest(ctx)
        if manifest.scope != "server" or bundles.USERS not in manifest.members:
            return []
        path = _bundle_path(ctx)
        assert path is not None
        users = []
        for _, raw in bundles.member_lines(path, bundles.USERS, manifest.members[bundles.USERS]):
            record = bundles.parse("users", raw)
            if not isinstance(record, Exception):
                users.append(record)
        return users

    def estimate(self, ctx: AdapterContext, category: str, options: dict[str, Any]) -> CategoryEstimate:
        manifest = self._manifest(ctx)
        names = [n for n, i in manifest.member_info.items() if i.get("category") == category]
        if not names:
            return CategoryEstimate(category=category, unavailable=_NOT_IN_BUNDLE)
        records = sum(int(manifest.member_info[n].get("records") or 0) for n in names)
        estimate = CategoryEstimate(category=category, records=records)
        if manifest.scope == "server" and category in _personal():
            estimate.details["accounts"] = len({manifest.member_info[n].get("user") for n in names})
        local = _local_instance(ctx)
        checked = [n for n in names if _may_echo(manifest, n, local)]
        echoes = self._count_echoes(ctx, manifest, category, checked, local) if checked else 0
        if echoes:
            estimate.duplicates = echoes
            estimate.warnings.append(f"{echoes:,} items started on this server and are still here: they're skipped, "
                                     "not imported twice.")  # fmt: skip
        if category == "library":
            relations = sum(int(i.get("records") or 0) for i in manifest.member_info.values()
                            if i.get("category") == "relationships")  # fmt: skip
            if relations:
                estimate.warnings.append(
                    f"{relations:,} recording relationships in the bundle aren't imported yet."
                )
        return estimate

    def _count_echoes(
        self, ctx: AdapterContext, manifest: Any, category: str, names: list[str], local: str
    ) -> int:
        from sonara.services.migrate import bundles

        path = _bundle_path(ctx)
        assert path is not None
        total = 0
        for name in names:
            user = str(manifest.member_info[name].get("user") or "")
            batch: list[Any] = []
            for _, raw in bundles.member_lines(path, name, manifest.members[name]):
                record = bundles.parse(category, raw)
                if not isinstance(record, Exception):
                    batch.append(record)
                if len(batch) >= PAGE:
                    total += len(batch) - len(_drop_echoes(ctx.db, local, manifest, category, batch, user))
                    batch = []
            if batch:
                total += len(batch) - len(_drop_echoes(ctx.db, local, manifest, category, batch, user))
        return total

    def iter_records(self, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None, *,
                     source_user_id: str = "") -> Iterator[Page]:  # fmt: skip
        from sonara.services.migrate import bundles

        manifest = self._manifest(ctx)
        path = _bundle_path(ctx)
        assert path is not None
        member = manifest.member_for(category, source_user_id)
        if member is None and manifest.scope == "personal":
            member = manifest.member_for(category, "")
        if member is None:
            return
        total = int(manifest.member_info[member].get("records") or 0)
        start = int((cursor or {}).get("line", 0))
        local = _local_instance(ctx)
        home = _may_echo(manifest, member, local)
        batch: list[Any] = []
        last = start
        for number, raw in bundles.member_lines(path, member, manifest.members[member], start=start):
            record = bundles.parse(category, raw)
            if hasattr(record, "source_user_id") and not isinstance(record, Exception):
                record.source_user_id = source_user_id
            batch.append(record)
            last = number + 1
            if len(batch) >= PAGE:
                records = (
                    _drop_echoes(ctx.db, local, manifest, category, batch, source_user_id) if home else batch
                )
                yield Page(records=records, cursor={"line": last}, total=total)
                batch = []
        records = _drop_echoes(ctx.db, local, manifest, category, batch, source_user_id) if home else batch
        yield Page(records=records, cursor=None, total=total)


def _personal() -> tuple[str, ...]:
    from sonara.services.migrate import bundles

    return bundles.PERSONAL_DATA


def _local_instance(ctx: AdapterContext) -> str:
    from sonara.services.migrate import instance

    return instance.instance_id(ctx.db)


def _may_echo(manifest: Any, member: str, local: str) -> bool:
    """Whether a member can hold records that started on this server: the bundle comes from here, or the manifest
    names this server among the member's origins."""
    if manifest.instance_id == local:
        return True
    origins = (manifest.member_info.get(member) or {}).get("origins")
    return isinstance(origins, list) and local in origins


# --- echo prevention --------------------------------------------------------------------------------------------


def _local_id(source_id: str, local: str) -> str | None:
    instance_id, sep, rest = source_id.partition(":")
    return rest if sep and instance_id == local else None


def _uuid(value: str | None) -> uuid.UUID | None:
    if not value:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _existing(db: Session, model: Any, column: Any, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not ids:
        return set()
    return set(db.scalars(select(column).where(column.in_(ids))))


def _drop_echoes(
    db: Session, local: str, manifest: Any, category: str, records: list[Any], source_user_id: str
) -> list[Any]:
    """The records without those that started on this server (``local``) and whose row is still here (MX49)."""
    from sonara.models import (
        Collection,
        FlowWorkflow,
        ImportedPlayStatistic,
        ListeningEvent,
        MusicVideo,
        Playlist,
        QualityProfile,
        SmartPlaylist,
        Tag,
        Track,
        TrackLyrics,
        UserRating,
    )
    from sonara.models.external_discovery import FollowedArtist
    from sonara.models.playlists import Favorite

    def key_of(record: Any) -> str:
        for name in ("source_event_id", "source_key", "source_id"):
            value = getattr(record, name, None)
            if value:
                return str(value)
        return ""

    candidates: dict[int, str] = {}
    for index, record in enumerate(records):
        if isinstance(record, Exception):
            continue
        rest = _local_id(key_of(record), local)
        if rest is not None:
            candidates[index] = rest
    if not candidates:
        return records
    # favorites and ratings are known by their account and recording; only a bundle from here names its account
    origin_user = _uuid(manifest.origin_user(source_user_id)) if manifest.instance_id == local else None
    simple = {"library": (Track, Track.id), "playlists": (Playlist, Playlist.id),
              "smart_playlists": (SmartPlaylist, SmartPlaylist.playlist_id), "follows": (FollowedArtist, FollowedArtist.id),
              "monitoring": (FollowedArtist, FollowedArtist.id), "collections": (Collection, Collection.id),
              "quality_profiles": (QualityProfile, QualityProfile.id), "tags": (Tag, Tag.id),
              "history": (ListeningEvent, ListeningEvent.id), "play_counts": (ImportedPlayStatistic, ImportedPlayStatistic.id),
              "music_videos": (MusicVideo, MusicVideo.id), "automation": (FlowWorkflow, FlowWorkflow.id),
              "lyrics": (TrackLyrics, TrackLyrics.track_id)}  # fmt: skip
    echoes: set[int] = set()
    if category in simple:
        model, column = simple[category]
        ids = {i: _uuid(rest) for i, rest in candidates.items()}
        present = _existing(db, model, column, [v for v in ids.values() if v is not None])
        echoes = {i for i, v in ids.items() if v is not None and v in present}
    elif category == "favorites" and origin_user is not None:
        for index, rest in candidates.items():
            kind, _, entity = rest.partition(":")
            entity_id = _uuid(entity)
            if entity_id is not None and db.get(Favorite, (origin_user, kind, entity_id)) is not None:
                echoes.add(index)
    elif category == "ratings" and origin_user is not None:
        for index, rest in candidates.items():
            track_id = _uuid(rest)
            if track_id is not None and db.get(UserRating, (origin_user, track_id)) is not None:
                echoes.add(index)
    if not echoes:
        return records
    return [r for i, r in enumerate(records) if i not in echoes]


ADAPTERS = (SonaraBundleAdapter(),)
