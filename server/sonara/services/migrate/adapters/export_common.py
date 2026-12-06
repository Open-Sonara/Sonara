"""Shared pieces of the export-file adapters (builder MH; decisions §13): Spotify, Apple Music and Google Takeout.

* :func:`parts` lists every readable part of a source's uploads (archive members, or the upload itself) without
  reading them, for connection tests, capability reports and file detection.
* :func:`tally` counts what a category would read (records, skipped items per reason, unreadable items), streamed
  through ``history_common.walk_files``; :func:`tally_estimate` turns that into a preview line.
* :func:`iter_json_prefixes` streams the items of several arrays of one JSON document in a single pass (Spotify's
  ``YourLibrary.json`` keeps saved tracks, albums and artists side by side).
* :func:`expanded` opens archives nested one level inside an uploaded ZIP (Apple's privacy export wraps its files in
  an inner ZIP): each inner archive is copied, capped at its declared size, into a private temporary folder under
  ``cleanup.temp_dir()`` and read through ``archives.open_archive`` with the same limits; the folder is removed when
  the block ends.
"""

from __future__ import annotations

import dataclasses
import shutil
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, Any

import ijson  # type: ignore[import-untyped]
from ijson.common import ObjectBuilder  # type: ignore[import-untyped]

from sonara.services.migrate import archives, cleanup
from sonara.services.migrate.adapters.base import AdapterContext, CategoryEstimate
from sonara.services.migrate.adapters.history_common import (
    ARCHIVE_KINDS,
    SKIP_REASONS,
    ParseFn,
    SelectFn,
    SkippedItem,
    upload_names,
    walk_files,
)
from sonara.services.migrate.base import UnreadableFile

MAX_NESTED = 20  # inner archives read per upload
COPY_CHUNK = 1 << 20


def parts(ctx: AdapterContext) -> list[str]:
    """The names of every part of the uploads: archive members (safe relative paths) and, for a bare file, the
    upload's original file name. Nothing is read beyond archive directories."""
    names = upload_names(ctx)
    found: list[str] = []
    for index, path in enumerate(ctx.uploads):
        kind = ctx.upload_kinds[index] if index < len(ctx.upload_kinds) else "unknown"
        if kind in ARCHIVE_KINDS:
            with archives.open_archive(path, "zip" if kind == "zip" else "tar") as archive:
                found.extend(m.name for m in archive.members())
        else:
            found.append(names[index] if index < len(names) and names[index] else path.name)
    return found


def basename(name: str) -> str:
    return PurePosixPath(name.replace("\\", "/")).name


@dataclass(slots=True)
class Tally:
    """What a category's parts hold: records, skipped items per reason, unreadable items (first messages kept)."""

    records: int = 0
    skipped: dict[str, int] = field(default_factory=dict)
    failed: int = 0
    failures: list[str] = field(default_factory=list)

    def add(self, item: Any) -> None:
        if isinstance(item, SkippedItem):
            self.skipped[item.reason] = self.skipped.get(item.reason, 0) + 1
        elif isinstance(item, BaseException):
            self.failed += 1
            if len(self.failures) < 5:
                self.failures.append(str(item) or type(item).__name__)
        else:
            self.records += 1

    def warnings(self) -> list[str]:
        lines = [f"{SKIP_REASONS.get(reason, reason)} ({count:,} in this export)"
                 for reason, count in sorted(self.skipped.items())]  # fmt: skip
        if self.failed:
            lines.append(f"{self.failed:,} entries can't be read.")
        return lines


def tally(ctx: AdapterContext, select: SelectFn, parse: ParseFn) -> Tally:
    """Count every item ``parse`` yields for the parts ``select`` wants (streamed, a page at a time)."""
    result = Tally()
    for page in walk_files(ctx, None, select, parse):
        for item in page.records:
            result.add(item)
    return result


def tally_estimate(category: str, counts: Tally, files: list[str], **details: Any) -> CategoryEstimate:
    """A preview line from a :class:`Tally`: records counted, skipped items per reason and the files read."""
    return CategoryEstimate(category=category, records=counts.records, warnings=counts.warnings(),
                            details={"files": files, "skipped": dict(counts.skipped), "failed": counts.failed,
                                     "failures": list(counts.failures), **details})  # fmt: skip


def iter_json_prefixes(stream: IO[bytes], prefixes: Iterable[str]) -> Iterator[tuple[str, Any]]:
    """``(prefix, item)`` for every value under one of ``prefixes`` (``tracks.item``, ``albums.item``) in one pass
    over a JSON document (``ijson`` events; only one item is held at a time)."""
    wanted = set(prefixes)
    try:
        events = ijson.parse(stream, use_float=True)
        for prefix, event, value in events:
            if prefix not in wanted:
                continue
            if event not in ("start_map", "start_array"):
                yield prefix, value
                continue
            builder = ObjectBuilder()
            depth = 1
            builder.event(event, value)
            for _, inner_event, inner_value in events:
                if inner_event in ("start_map", "start_array"):
                    depth += 1
                elif inner_event in ("end_map", "end_array"):
                    depth -= 1
                builder.event(inner_event, inner_value)
                if depth == 0:
                    break
            yield prefix, builder.value
    except ijson.JSONError as exc:
        raise UnreadableFile(
            f"The file isn't valid JSON ({str(exc)[:120]}).", details={"reason": "malformed"}
        ) from None


@contextmanager
def expanded(ctx: AdapterContext, wanted: SelectFn | None = None) -> Iterator[AdapterContext]:
    """``ctx`` with the archives nested one level inside its archive uploads added as extra uploads (after the
    originals, in a stable order: upload, then member name). ``wanted`` (an inner archive's member name -> bool)
    limits which nested archives are opened; by default every ``.zip`` member. Without nested archives ``ctx``
    itself is given back and nothing is copied."""
    nested: list[tuple[int, str]] = []
    for index, path in enumerate(ctx.uploads):
        kind = ctx.upload_kinds[index] if index < len(ctx.upload_kinds) else "unknown"
        if kind not in ARCHIVE_KINDS:
            continue
        with archives.open_archive(path, "zip" if kind == "zip" else "tar") as archive:
            inner = sorted(m.name for m in archive.members()
                           if m.name.lower().endswith(".zip") and (wanted is None or wanted(m.name)))  # fmt: skip
        nested.extend((index, name) for name in inner[:MAX_NESTED])
    if not nested:
        yield ctx
        return
    base = cleanup.temp_dir()
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="export-", dir=base))
    try:
        extra: list[Path] = []
        with ExitStack() as stack:
            opened: dict[int, archives.Archive] = {}
            for number, (index, name) in enumerate(nested):
                if index not in opened:
                    kind = ctx.upload_kinds[index] if index < len(ctx.upload_kinds) else "unknown"
                    opened[index] = stack.enter_context(
                        archives.open_archive(ctx.uploads[index], "zip" if kind == "zip" else "tar")
                    )
                target = folder / f"{number:03d}.zip"
                with opened[index].open(name) as source, target.open("wb") as out:
                    shutil.copyfileobj(
                        source, out, COPY_CHUNK
                    )  # the member reader stops at its declared size
                extra.append(target)
        kinds = [
            ctx.upload_kinds[i] if i < len(ctx.upload_kinds) else "unknown" for i in range(len(ctx.uploads))
        ]
        yield dataclasses.replace(
            ctx, uploads=[*ctx.uploads, *extra], upload_kinds=[*kinds, *(["zip"] * len(extra))]
        )
    finally:
        shutil.rmtree(folder, ignore_errors=True)


__all__ = ["Tally", "basename", "expanded", "iter_json_prefixes", "parts", "tally", "tally_estimate"]
