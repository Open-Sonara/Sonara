"""The library for the query engine (decisions §12): ``library`` (its tracks), ``usage`` (the same tracks with what the person
asking played of them), ``files`` and ``metadata``. ``growth.py`` has the fifth.

``library`` and ``usage`` are two datasets because one is the same for everybody who sees the library and the other is
nobody else's business: a shared dashboard may hold the first.

All of them count what is there now, so a period says nothing. A question about very many artists or albums is sorted and
cut by the database; everything else comes back whole and the engine does the rest.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from sqlalchemy import distinct, func, or_, select
from sqlalchemy.orm import Session

from sonara.models import AudioFile, LibraryRoot, RecordingVersionType, Track, User
from sonara.services import restrictions
from sonara.services.insights.library import checks, formats, plays, quality, snapshots, source
from sonara.services.insights.library import items as lists
from sonara.services.insights.library.checks import Check, Reader
from sonara.services.insights.library.formats import FORMATS
from sonara.services.insights.library.source import Tracks
from sonara.services.insights.query import filters, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Field,
    Item,
    Items,
    Label,
    Metric,
    Plan,
    Row,
    Table,
    Value,
    register,
)

__all__ = ["Files", "Library", "Metadata", "Usage"]

QUALITY = "quality.use"
Values = tuple[tuple[str, str], ...]
_INTEGER = 2**31 - 1  # what their columns hold


@refs.register("library_root", "Library folder")
def _folders(db: Session, user: User, ids: Sequence[uuid.UUID]) -> dict[str, Label]:
    allowed = restrictions.of(user).library_root_ids
    rows = db.execute(select(LibraryRoot.id, LibraryRoot.name).where(LibraryRoot.id.in_(ids)))
    return {str(i): Label(name) for i, name in rows if not allowed or i in allowed}


def _named(found: Sequence[Check]) -> Values:
    return tuple((c.key, c.label) for c in found)


# the lists about tracks that can't be played have none to count or to put into a playlist here
_LIBRARY_CHECKS = [c for c in checks.library_checks() if c.only_playable and c.permission is None]
_PERSONAL_CHECKS = [c for c in checks.CHECKS.values() if c.personal]
_QUALITY_CHECKS = [c for c in checks.CHECKS.values() if c.permission == QUALITY]
_CHOICE = ("eq", "ne", "in", "not_in")
# the headings a filter's fields stand under
MUSIC, FILE, SOUND_QUALITY, PLAYED = "The music", "The file", "Quality", "Your listening"


def _under(heading: str, *found: Dimension) -> tuple[Dimension, ...]:
    return tuple(replace(d, group=heading) for d in found)


def _format(key: str, name: str | None = None) -> Dimension:
    spec = FORMATS[key]
    return Dimension(name or key, spec.label, "bucket" if spec.steps else "choice", values=spec.values)


_FORMATS = tuple(_format(k) for k in FORMATS if k != "size")
_OF_TRACKS = (*_under(MUSIC,
    Dimension("artist", "Artist", "entity", entity="artist", overlaps=True, subject="music"),
    Dimension("album", "Album", "entity", entity="album", subject="music"),
    Dimension("genre", "Genre", "entity", entity="genre", overlaps=True, subject="music"),
    Dimension("decade", "Decade", "bucket", values=source.DECADES, description="Of the original release, when it's known."),
    Dimension("language", "Language", "choice", overlaps=True, basis="estimated"),
    Dimension("version", "Version", "choice", overlaps=True, description="Live, remix, cover and so on. Most tracks have none."),
    Dimension("length", "Length", "bucket", values=source.LENGTHS),
    Dimension("added_ago", "Added", "bucket", values=source.AGES),
    Dimension("lyrics", "Lyrics", "choice", values=(("synced", "Synced"), ("available", "Plain text"), ("none", "None found"))),
    Dimension("explicit", "Explicit", "choice", values=(("yes", "Explicit"), ("no", "Not explicit"))),
), *_under(FILE,
    Dimension("folder", "Library folder", "entity", entity="library_root", overlaps=True),
    *_FORMATS,
    _format("size", "file_size"),
), *_under(SOUND_QUALITY,
    Dimension("compliance", "Against the quality profile", "choice", values=tuple(quality.COMPLIANCE_NAMES.items()),
              permission=QUALITY),
    Dimension("tier", "Quality tier", "choice", values=tuple(quality.TIER_NAMES.items()), permission=QUALITY),
    Dimension("authenticity", "Where the sound came from", "choice", values=tuple(quality.VERDICT_NAMES.items()),
              basis="estimated", permission=QUALITY),
))  # fmt: skip
_FIELDS = (
    Field("title", "Title", "text", group=MUSIC),
    Field("year", "Release year", "number", minimum=0, maximum=3000, group=MUSIC),
    Field("duration", "Exact length", "number", unit="ms", minimum=0, maximum=_INTEGER, group=MUSIC),
    Field(
        "quality_check",
        "Quality check",
        "choice",
        values=_named(_QUALITY_CHECKS),
        permission=QUALITY,
        ops=_CHOICE,
        group=SOUND_QUALITY,
    ),
)
_TRACKS = Metric("tracks", "Tracks", definition="library_tracks")
_SIZE = Metric(
    "size", "Size", "bytes", description="Of the files that play. Second files of a track aren't in it."
)


class _OfTracks(Dataset):
    """What ``library`` and ``usage`` have in common: one row per track that can be played."""

    timeless = True
    has_items = True
    tiebreak = "tracks"
    dimensions = _OF_TRACKS

    def estimate(self, ctx: Context, plan: Plan) -> int:
        many = sum(1 for name in plan.dimensions if Tracks.overlaps(name))
        return source.library_size(ctx.db) * (1 + many + int("artists" in plan.metrics))

    def version(self, ctx: Context) -> str:
        return str(snapshots.generation())

    def _metric(self, key: str, tracks: Tracks) -> Any:
        if key == "tracks":
            return func.count(Track.id)
        if key == "duration_ms":
            return func.coalesce(func.sum(Track.duration_ms), 0)
        if key == "size":
            return func.coalesce(func.sum(tracks.file.size_bytes), 0)
        if key == "albums":
            return func.count(distinct(Track.album_id))
        raise KeyError(key)

    def run(self, ctx: Context, plan: Plan) -> Table:
        tracks = Tracks(Reader(ctx.db, ctx.user, now=ctx.now))
        pairs = {name: tracks.pairs(name) for name in plan.dimensions if Tracks.overlaps(name)}
        by = [pairs[name].c.id if name in pairs else tracks.column(name) for name in plan.dimensions]
        wanted = [m for m in plan.metrics if m != "artists"]
        values = {m: self._metric(m, tracks) for m in wanted}
        where = [
            tracks.where(plan.filters),
            *(self._only(tracks, pairs, name, ids) for name, ids in plan.only.items()),
        ]
        counted = tracks.select(*by, *values.values(), by=pairs.values()).where(*where).group_by(*by)
        cut = self._cut(plan, by, values)
        if cut:
            counted = (
                counted.add_columns(func.count().over()).order_by(*cut).limit(plan.limit).offset(plan.offset)
            )
        found = ctx.db.execute(counted).all()
        size = len(by)
        rows = {tuple(None if i is None else str(i) for i in row[:size]):
                {m: _number(row[size + n]) for n, m in enumerate(wanted)} for row in found}  # fmt: skip
        if "artists" in plan.metrics:
            self._count_artists(ctx, plan, rows)
        listed = [Row(ids, values) for ids, values in rows.items()]
        names = _labels(ctx.db, plan.dimensions, rows)
        if cut:
            total = (
                int(found[0][-1])
                if found
                else self._groups(ctx, tracks, pairs, by, where)
                if plan.offset
                else 0
            )
            return Table(listed, complete=False, total_rows=total, labels=names)
        return Table(listed, labels=names)

    def _only(self, tracks: Tracks, pairs: dict[str, Any], name: str, ids: tuple[str, ...]) -> Any:
        spec = self.dimension(name)
        assert spec is not None
        column = pairs[name].c.id if name in pairs else tracks.column(name)
        return column.in_([uuid.UUID(i) for i in ids] if spec.entity is not None else ids)

    def _cut(self, plan: Plan, by: list[Any], values: dict[str, Any]) -> list[Any]:
        """How the database sorts when only the first rows are asked for: one dimension with very many values, by numbers
        it has. Otherwise all rows come back."""
        if len(by) != 1 or plan.limit is None or "artists" in plan.metrics:
            return []
        spec = self.dimension(plan.dimensions[0])
        if spec is None or spec.entity not in ("artist", "album") or not plan.sort:
            return []
        if any(key not in values for key, _ in plan.sort):  # by name: the engine knows the names
            return []
        order = [by[0].is_(None)]
        for key, direction in plan.sort:
            order.append(
                values[key].desc().nulls_last() if direction == "desc" else values[key].asc().nulls_last()
            )
        return [*order, func.count(Track.id).desc(), by[0]]

    def _groups(
        self, ctx: Context, tracks: Tracks, pairs: dict[str, Any], by: list[Any], where: list[Any]
    ) -> int:
        """How many rows there are, asked when a page is behind the last one."""
        rows = tracks.select(*by, by=pairs.values()).where(*where).group_by(*by).subquery()
        return int(ctx.db.scalar(select(func.count()).select_from(rows)) or 0)

    def _count_artists(
        self, ctx: Context, plan: Plan, rows: dict[tuple[str | None, ...], dict[str, Value]]
    ) -> None:
        """Different artists per row, in a statement of its own: joined to the first they would multiply its tracks."""
        tracks = Tracks(Reader(ctx.db, ctx.user, now=ctx.now))
        pairs = {name: tracks.pairs(name) for name in plan.dimensions if Tracks.overlaps(name)}
        by = [pairs[name].c.id if name in pairs else tracks.column(name) for name in plan.dimensions]
        link = tracks.pairs("artist").alias("counted_artists")
        where = [
            tracks.where(plan.filters),
            *(self._only(tracks, pairs, name, ids) for name, ids in plan.only.items()),
        ]
        counted = (
            tracks.select(*by, func.count(distinct(link.c.id)), by=[*pairs.values(), link])
            .where(*where)
            .group_by(*by)
        )
        for *ids, n in ctx.db.execute(counted):
            rows.setdefault(tuple(None if i is None else str(i) for i in ids), {})["artists"] = int(n)

    def items(self, ctx: Context, plan: Plan) -> Items:
        """The order is the one of the check that is asked for, newest first without one."""
        asked = [leaf for leaf in filters.leaves(plan.filters)
                 if leaf["field"] in ("check", "quality_check") and leaf["op"] == "eq"]  # fmt: skip
        sort = checks.get(str(asked[0]["value"])).sort if len(asked) == 1 else "added"
        reader = Reader(ctx.db, ctx.user, now=ctx.now)
        found = lists.listing(reader, lambda tracks: tracks.where(plan.filters), sort=sort, limit=plan.limit or 50,
                              offset=plan.offset)  # fmt: skip
        return Items([self._item(f) for f in found.found], found.total)

    def _item(self, found: lists.Found) -> Item:
        values: dict[str, Value] = {"size": found.size_bytes}
        return Item(str(found.id), str(found.id), None, values=values)


def _number(value: Any) -> Value:
    return None if value is None else int(value)


def _labels(
    db: Session, dimensions: Sequence[str], rows: dict[tuple[str | None, ...], Any]
) -> dict[tuple[str, str], Label]:
    """Names only this dataset knows; the engine finds those of artists, albums, genres and folders."""
    found: dict[tuple[str, str], Label] = {}
    for at, name in enumerate(dimensions):
        ids = {row[at] for row in rows} - {None}
        if name in FORMATS or name == "file_size":
            key = "size" if name == "file_size" else name
            found.update({(name, str(i)): Label(formats.name(key, i)) for i in ids})
        elif name == "version":
            kinds = db.execute(select(RecordingVersionType.slug, RecordingVersionType.name)
                               .where(RecordingVersionType.slug.in_(ids)))  # fmt: skip
            found.update({(name, slug): Label(label) for slug, label in kinds})
        elif name == "language":
            found.update({(name, str(i)): Label("No words" if i == "zxx" else str(i)) for i in ids})
    return found


class Library(_OfTracks):
    key = "library"
    label = "Library"
    description = "The tracks of the library that can be played, as they are now."
    scope = "library"
    metrics = (
        _TRACKS,
        Metric("duration_ms", "Length", "ms", description="How long it takes to play them all once."),
        _SIZE,
        Metric(
            "albums",
            "Albums",
            additive=False,
            zero=True,
            description="Different albums with at least one track.",
        ),
        Metric(
            "artists",
            "Artists",
            additive=False,
            zero=True,
            description="Different artists, also those only featured.",
        ),
    )
    fields = (
        *_FIELDS,
        Field("check", "Check", "choice", values=_named(_LIBRARY_CHECKS), ops=_CHOICE, group=SOUND_QUALITY),
    )


class Usage(_OfTracks):
    key = "usage"
    label = "Your use of the library"
    description = "The library's tracks with how often you played them, over all the time that is known."
    scope = "personal"
    metrics = (
        _TRACKS,
        Metric("played", "Played", definition="library_played"),
        Metric("never_played", "Never played", description="Tracks you never played."),
        Metric(
            "played_share",
            "Share played",
            "percent",
            additive=False,
            description="Played tracks, of 100 tracks.",
        ),
        Metric(
            "all_plays", "Plays", description="All plays of these tracks that are known, also imported ones."
        ),
        Metric("duration_ms", "Length", "ms", description="How long it takes to play them all once."),
        _SIZE,
    )
    dimensions = (
        *_OF_TRACKS,
        Dimension("played_times", "How often you played it", "bucket", values=source.PLAYS, group=PLAYED),
    )
    fields = (
        *_FIELDS,
        Field(
            "check",
            "Check",
            "choice",
            values=_named([*_PERSONAL_CHECKS, *_LIBRARY_CHECKS]),
            ops=_CHOICE,
            group=SOUND_QUALITY,
        ),
        Field("play_count", "Your plays", "number", minimum=0, maximum=_INTEGER, group=PLAYED),
    )

    def version(self, ctx: Context) -> str:
        return f"{super().version(ctx)}:{plays.version(ctx.db, ctx.user)}"

    def _metric(self, key: str, tracks: Tracks) -> Any:
        heard = func.count(tracks.plays.track_id)
        if key == "played":
            return heard
        if key == "never_played":
            return func.count(Track.id) - heard
        if key == "played_share":
            return func.round(1000.0 * heard / func.nullif(func.count(Track.id), 0))
        if key == "all_plays":
            return func.coalesce(func.sum(tracks.plays.plays), 0)
        return super()._metric(key, tracks)

    def run(self, ctx: Context, plan: Plan) -> Table:
        table = super().run(ctx, plan)
        if "played_share" in plan.metrics:  # counted in tenths, so the database sorts whole numbers
            table.rows = [
                Row(r.ids, {**r.values, "played_share": _tenth(r.values["played_share"])}) for r in table.rows
            ]
        return table

    def _item(self, found: lists.Found) -> Item:
        item = super()._item(found)
        return Item(item.key, item.track_id, None, values={**item.values, "plays": found.plays})


def _tenth(value: Value) -> Value:
    return None if value is None else value / 10


# --- files -----------------------------------------------------------------------------------------------------------------


class Files(Dataset):
    """Files that are there, not tracks: a track can have several, a part of a compilation has none of its own."""

    key = "files"
    label = "Files"
    description = "The audio files of the library that are there now. A track can have several."
    permission = QUALITY
    scope = "library"
    timeless = True
    has_items = True
    tiebreak = "files"
    metrics = (
        Metric("files", "Files", description="Files that are there. Tracks with two files count twice."),
        Metric("size", "Size", "bytes", definition="library_size"),
        Metric("duration_ms", "Length", "ms", description="How long these files play together."),
        Metric("average_size", "Average size", "bytes", additive=False, description="Size per file."),
        Metric("average_bitrate", "Average bitrate", "kbps", additive=False,
               description="Of the files whose bitrate is known, each counted once."),
    )  # fmt: skip
    dimensions = (
        *_FORMATS,
        _format("size", "file_size"),
        Dimension("folder", "Library folder", "entity", entity="library_root"),
    )

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return source.library_size(ctx.db)

    def version(self, ctx: Context) -> str:
        return str(snapshots.generation())

    def run(self, ctx: Context, plan: Plan) -> Table:
        by = [_file_column(name) for name in plan.dimensions]
        file = AudioFile
        n, size = func.count(file.id), func.coalesce(func.sum(file.size_bytes), 0)
        values = {
            "files": n, "size": size, "duration_ms": func.coalesce(func.sum(file.duration_ms), 0),
            "average_size": size / func.nullif(n, 0), "average_bitrate": func.avg(file.bitrate_kbps),
        }  # fmt: skip
        wanted = [values[m] for m in plan.metrics]
        known = [func.count(file.bitrate_kbps), n] if "average_bitrate" in plan.metrics else []
        counted = self._files(ctx, plan, select(*by, *wanted, *known).select_from(file)).group_by(*by)
        found = ctx.db.execute(counted).all()
        rows = {tuple(None if i is None else str(i) for i in row[: len(by)]):
                {m: _number(row[len(by) + k]) for k, m in enumerate(plan.metrics)} for row in found}  # fmt: skip
        coverage = []
        if known:
            coverage = [
                Coverage(
                    "average_bitrate", sum(int(r[-2]) for r in found), sum(int(r[-1]) for r in found), "files"
                )
            ]
        return Table([Row(ids, v) for ids, v in rows.items()], labels=_labels(ctx.db, plan.dimensions, rows),
                     coverage=coverage)  # fmt: skip

    def _files(self, ctx: Context, plan: Plan, statement: Any) -> Any:
        from sonara.services.quality.analysis import seen_files

        only = [_file_column(name).in_([uuid.UUID(i) for i in ids] if name == "folder" else ids)
                for name, ids in plan.only.items()]  # fmt: skip
        return seen_files(ctx.db, statement).where(
            AudioFile.status == "present", _file_filter(plan.filters), *only
        )

    def items(self, ctx: Context, plan: Plan) -> Items:
        files = self._files(ctx, plan, select(AudioFile.track_id).select_from(AudioFile)).where(
            AudioFile.track_id.is_not(None)
        )
        reader = Reader(ctx.db, ctx.user, now=ctx.now)
        found = lists.listing(
            reader, lambda _: Track.id.in_(files), sort="size", limit=plan.limit or 50, offset=plan.offset
        )
        return Items(
            [Item(str(f.id), str(f.id), None, values={"size": f.size_bytes}) for f in found.found],
            found.total,
        )


def _file_column(name: str) -> Any:
    if name == "folder":
        return AudioFile.library_root_id
    return FORMATS["size" if name == "file_size" else name].sql(AudioFile)


def _file_filter(node: dict[str, Any] | None) -> Any:
    def one(leaf: dict[str, Any]) -> Any:
        name, value = str(leaf["field"]), leaf.get("value")
        if name == "folder" and value is not None:
            value = [uuid.UUID(v) for v in value] if isinstance(value, list) else uuid.UUID(str(value))
        return filters.column_sql(_file_column(name), str(leaf["op"]), value)

    return filters.compile_sql(node, one)


# --- metadata --------------------------------------------------------------------------------------------------------------------


class Metadata(Dataset):
    """What ``health.py`` counted, as the pages show it: the last stored result, or a restricted person's own."""

    key = "metadata"
    label = "Metadata"
    description = "How complete and consistent the library's metadata is, as it was counted last."
    scope = "library"
    timeless = True
    has_items = True
    metrics = (
        Metric("found", "Tracks found", additive=False, zero=True,
               description="Tracks a check finds. Without a check: tracks that lack at least one counted part."),
        Metric("settled", "Settled", additive=False, description="Tracks where this part is there, or was decided by somebody."),
        Metric("settled_share", "Share settled", "percent", additive=False, description="Settled tracks, of 100 tracks."),
        Metric("score", "Completeness", "score", additive=False, definition="completeness"),
    )  # fmt: skip
    dimensions = (
        Dimension("check", "Check", "choice", values=_named(_LIBRARY_CHECKS), ops=_CHOICE),
        Dimension("part", "Part of the score", "choice", values=tuple((c.key, c.part) for c in checks.PARTS), ops=_CHOICE),
    )  # fmt: skip

    def version(self, ctx: Context) -> str:
        return str(snapshots.generation())

    def check(self, ctx: Context, plan: Plan) -> None:
        from sonara.core.errors import ValidationFailed

        if "kind" in plan.dimensions:
            raise ValidationFailed(
                {"dimensions": ["a track can be in several checks of one kind; ask for the checks"]}
            )
        if len(plan.dimensions) > 1:
            raise ValidationFailed(
                {"dimensions": ["ask for the checks or for the parts of the score, not for both"]}
            )

    def run(self, ctx: Context, plan: Plan) -> Table:
        found = snapshots.read(ctx, "health", inside=True).data
        if found is None:
            return Table([], warnings=["not_counted"])
        parts = {p["key"]: p for p in found["parts"] if p["counted"]}
        through = str(found["at"])[:10]
        by_part = plan.dimensions == ("part",) or (
            not plan.dimensions and "part" in filters.used_fields(plan.filters)
        )
        every = list(parts) if by_part else [c.key for c in _LIBRARY_CHECKS if c.key in found["checks"]]
        keys = [k for k in every if filters.matches(plan.filters, lambda _, k=k: k)]  # type: ignore[misc]

        def values(key: str) -> dict[str, Value]:
            part = parts.get(key, {})
            share = round(100 * part["settled"] / part["of"], 1) if part.get("of") else None
            all_of: dict[str, Value] = {
                "found": found["checks"][key],
                "settled": part.get("settled"),
                "settled_share": share,
            }
            return {m: all_of.get(m) for m in plan.metrics}

        if plan.dimensions:
            return Table([Row((key,), values(key)) for key in keys], data_through=through)
        if len(keys) == 1:
            return Table([Row((), values(keys[0]))], data_through=through)
        # tracks can be in several lists, so several checks have no number together; all of them have
        whole: dict[str, Value] = {}
        if plan.filters is None:
            whole = {"found": found["tracks"] - found["complete"], "score": found["score"]}
        return Table([Row((), {m: whole.get(m) for m in plan.metrics})], data_through=through)

    def items(self, ctx: Context, plan: Plan) -> Items:
        reader = Reader(ctx.db, ctx.user, now=ctx.now)

        def one(leaf: dict[str, Any]) -> Any:
            keys = leaf["value"] if isinstance(leaf["value"], list) else [leaf["value"]]
            some = or_(*(checks.condition(reader, checks.get(str(k))) for k in keys))
            return ~some if leaf["op"] in ("ne", "not_in") else some

        where = filters.compile_sql(plan.filters, one)
        found = lists.listing(reader, where, limit=plan.limit or 50, offset=plan.offset)
        return Items([Item(str(f.id), str(f.id), None) for f in found.found], found.total)


register(Library())
register(Usage())
register(Files())
register(Metadata())
