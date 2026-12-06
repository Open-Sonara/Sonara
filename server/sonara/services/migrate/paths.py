"""Path mapping (builder MA; decisions §6, spec §54.10): translate the paths a source reports into files inside
Sonara's library roots, over ``migration_path_mappings`` (rows managed by ``sources.set_path_mappings``).

Contract: POSIX, Windows drive paths, UNC shares, ``file://`` URLs (percent-decoded),
S3 keys, paths relative to a playlist file's folder, Unicode NFC/NFD, case-insensitive sources; longest prefix first;
traversal-safe (no ``..``, no escape through links: ``core.paths``); an in-memory index per root for bulk lookups.
Never rewrites anything at the source. Used by MI (exact matches by path), ML (playlist files) and MS (server paths).

How a path is read (every style):

* ``file://`` URLs (iTunes and Music write them): percent-decoded as UTF-8; ``file://localhost/C:/…`` and
  ``file:///C:/…`` are Windows drive paths, ``file://server/share/…`` and ``file://localhost//server/share/…`` UNC
  shares, anything else a POSIX path.
* ``C:\\Music\\…`` (either separator) is a Windows drive path, ``\\\\server\\share\\…`` a UNC share (``//server/share``
  too for the ``windows`` and ``unc`` styles); drive letters and server names never depend on case.
* ``s3://bucket/key`` and, for the ``s3`` style, bare keys are object keys (a mapping without a bucket matches any).
* Anything else is POSIX (``/`` is the only separator, a backslash is part of a name) or, without a leading
  separator, relative: resolved against ``relative_to`` (the playlist file's folder, as the source writes it).
* ``.`` and empty parts are dropped and ``..`` is resolved without touching the disk; a path that climbs above its
  anchor is refused (never mapped), and so is any part Sonara's filesystem would read as a separator.

Matching: the mapping with the longest prefix (in parts) wins, then the earliest position. ``unicode_form`` other than
``none`` compares names canonically (NFC and NFD spellings of "Beyoncé" are one name) and writes names Sonara looks
for on disk in that form; ``case_insensitive`` compares names case-folded. The catalogued file is looked up in an
in-memory index of the root (one query per root, cached in the session while the root doesn't change): exact first,
then canonical, then case-folded; two different files answering one case-folded name are ambiguous (not mapped).
Nothing resolves symbolic links on the source's input: only a path already inside the root is checked on disk
(``core.paths.safe_join``): when :func:`validate` asks whether a file exists, and, for a case-insensitive or canonical
mapping of a folder library, to find how the folders spell a file that isn't catalogued yet (a case-sensitive
filesystem keeps "Artist B" apart from the source's "ARTIST B"; each folder's entries are read once per mapper).
"""

from __future__ import annotations

import os
import re
import unicodedata
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import PathNotAllowed
from sonara.core.paths import safe_join
from sonara.models import AudioFile, LibraryRoot, MigrationPathMapping, MigrationSource
from sonara.services.migrate.base import NotSupported, SourceUnreachable

PATH_MAX = 4096
MAX_EXAMPLES = 20
MAX_SUGGESTIONS = 50
INDEX_CACHE_KEY = "sonara.migrate.paths.index"
STATES = ("mapped", "missing", "unmapped", "refused", "ambiguous")

_DRIVE = re.compile(r"^([A-Za-z]):(?:[\\/]|$)")
_URL_DRIVE = re.compile(r"^/([A-Za-z])[:|](?:/|$)")
_UNSAFE_ON_WINDOWS = re.compile(r'[\\:*?"<>|]')


@dataclass(slots=True)
class MappedPath:
    """A source path inside a library root: ``relative_path`` (POSIX, inside the root) and ``absolute``.

    ``audio_file_id`` is the catalogued file at that path (None: nothing is catalogued there yet: not scanned, or not
    there at all). ``relative_path`` is the catalogue's own spelling when it found the file, else the path Sonara
    would look for. ``absolute`` is a folder library's path on this server (built without resolving links); for a
    library on a storage location it's the object key under the library."""

    library_root_id: uuid.UUID
    relative_path: str
    absolute: Path
    mapping_id: uuid.UUID | None = None
    audio_file_id: uuid.UUID | None = None


@dataclass(slots=True)
class PathValidation:
    """A sample of a source's paths checked against the mappings (§54.10 "validate mapped files").

    ``mapped``: the file is in the library or on disk where the mapping points; ``missing``: a mapping covers the path
    but there's no file there; ``unmapped``: no mapping covers it (``refused``: it would leave its library, and
    ``ambiguous``: two files answer it, are counted in ``unmapped`` too). ``examples`` show up to 20 paths that need
    attention first, then mapped ones: ``{path, state, library_root_id?, relative_path?}`` (``path`` as the source
    wrote it; Sonara's side as the library and the path inside it)."""

    sampled: int = 0
    mapped: int = 0
    unmapped: int = 0
    missing: int = 0
    refused: int = 0
    ambiguous: int = 0
    catalogued: int = 0
    libraries: int = 0
    examples: list[dict[str, Any]] = field(default_factory=list)
    note: str | None = None


# --- reading paths ----------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Parsed:
    """A path as an anchor (``""`` relative, ``"/"`` POSIX, ``"c:"`` a drive, ``"unc:<server>"`` a share's server,
    ``"s3:<bucket>"`` an object key, bucket optional) and its parts, with ``.``/``..`` resolved."""

    anchor: str
    parts: tuple[str, ...]


class Refused(ValueError):
    """The path would leave its anchor (``..`` above the top) or holds characters no path can hold."""


def _split(text: str, both: bool) -> list[str]:
    return re.split(r"[\\/]", text) if both else text.split("/")


def _resolve(anchor: str, raw: list[str], *, base: tuple[str, ...] = ()) -> Parsed:
    parts = list(base)
    for part in raw:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                if anchor:  # above the top of an absolute path or a playlist's anchor
                    raise Refused("the path climbs above its top folder")
                parts.append(
                    ".."
                )  # a relative path without a folder to resolve it against: kept, never mapped
                continue
            if parts[-1] == "..":
                parts.append("..")
            else:
                parts.pop()
            continue
        parts.append(part)
    return Parsed(anchor, tuple(parts))


def parse(path: str, style: str = "posix") -> Parsed:
    """Read ``path`` as a source writes it in ``style`` (``posix``, ``windows``, ``unc``, ``s3``); see the module
    docstring. Raises :class:`Refused` for paths that can't be mapped safely."""
    if not isinstance(path, str) or not path or len(path) > PATH_MAX or "\x00" in path:
        raise Refused("not a path")
    if path[:5].lower() == "file:":
        return _parse_file_url(path)
    if path[:5].lower() == "s3://":
        rest = path[5:]
        bucket, _, key = rest.partition("/")
        return _resolve(f"s3:{bucket.lower()}", key.split("/"))
    drive = _DRIVE.match(path)
    if drive:
        return _resolve(f"{drive.group(1).lower()}:", _split(path[2:], True))
    if path.startswith("\\\\") or (path.startswith("//") and style in ("windows", "unc")):
        pieces = list(_split(path[2:], True))
        server = pieces[0].lower() if pieces else ""
        if not server:
            raise Refused("a network path without a server")
        return _resolve(f"unc:{server}", pieces[1:])
    if style == "s3":
        return _resolve("s3:", path.lstrip("/").split("/"))
    both = style in ("windows", "unc")
    if path.startswith("/") or (both and path.startswith("\\")):
        return _resolve("/", _split(path, both))
    if not both and "\\" in path and "/" not in path:
        both = True  # a relative path written on Windows (playlists from Windows players: ..\Music\song.mp3)
    return _resolve("", _split(path, both))


def _parse_file_url(url: str) -> Parsed:
    try:
        parts = urlsplit(url)
        decoded = unquote(parts.path, encoding="utf-8", errors="strict")
    except (ValueError, UnicodeDecodeError) as exc:
        raise Refused("not a readable file URL") from exc
    if "\x00" in decoded:
        raise Refused("not a path")
    host = (parts.netloc or "").lower()
    if host not in ("", "localhost"):
        return _resolve(f"unc:{host}", decoded.split("/"))
    drive = _URL_DRIVE.match(decoded)
    if drive:
        return _resolve(f"{drive.group(1).lower()}:", decoded[3:].split("/"))
    if decoded.startswith("//"):
        pieces = decoded[2:].split("/")
        if not pieces or not pieces[0]:
            raise Refused("a network path without a server")
        return _resolve(f"unc:{pieces[0].lower()}", pieces[1:])
    if not decoded.startswith("/"):
        raise Refused("a file URL without an absolute path")
    return _resolve("/", decoded.split("/"))


def guess_style(path: str) -> str:
    """The style a source path is most likely written in (for suggestions)."""
    if path[:5].lower() == "s3://":
        return "s3"
    if path[:5].lower() == "file:":
        try:
            anchor = _parse_file_url(path).anchor
        except Refused:
            return "posix"
        return "unc" if anchor.startswith("unc:") else "windows" if len(anchor) == 2 else "posix"
    if path.startswith("\\\\"):
        return "unc"
    return "windows" if _DRIVE.match(path) else "posix"


# --- rules and the index ----------------------------------------------------------------------------------------


def _form(text: str, unicode_form: str) -> str:
    return unicodedata.normalize("NFC", text) if unicode_form != "none" else text


def _written(text: str, unicode_form: str) -> str:
    """A name in the form Sonara looks for on disk (``none``: as the source wrote it)."""
    if unicode_form == "nfc":
        return unicodedata.normalize("NFC", text)
    if unicode_form == "nfd":
        return unicodedata.normalize("NFD", text)
    return text


def _key(text: str, unicode_form: str, case_insensitive: bool) -> str:
    text = _form(text, unicode_form)
    return text.casefold() if case_insensitive else text


def _anchors_match(rule_anchor: str, anchor: str) -> bool:
    if rule_anchor.startswith("s3:") and anchor.startswith("s3:"):
        rule_bucket, bucket = rule_anchor[3:], anchor[3:]
        return not rule_bucket or not bucket or rule_bucket == bucket
    return rule_anchor == anchor


@dataclass(frozen=True, slots=True)
class Rule:
    """One mapping row, read once: its prefix as an anchor and comparison keys, its destination's parts."""

    mapping_id: uuid.UUID | None
    position: int
    style: str
    case_insensitive: bool
    unicode_form: str
    library_root_id: uuid.UUID
    dest_parts: tuple[str, ...]
    anchor: str
    prefix_keys: tuple[str, ...]

    @classmethod
    def of(cls, row: MigrationPathMapping) -> Rule | None:
        try:
            prefix = parse(row.source_prefix, row.style)
        except Refused:
            return None
        dest = tuple(p for p in (row.dest_prefix or "").replace("\\", "/").split("/") if p not in ("", "."))
        if ".." in dest:
            return None
        form = row.unicode_form or "none"
        return cls(mapping_id=row.id, position=row.position, style=row.style, case_insensitive=row.case_insensitive,
                   unicode_form=form, library_root_id=row.library_root_id, dest_parts=dest, anchor=prefix.anchor,
                   prefix_keys=tuple(_key(p, form, row.case_insensitive) for p in prefix.parts))  # fmt: skip

    def remainder(self, parsed: Parsed) -> tuple[str, ...] | None:
        """The parts of ``parsed`` below this rule's prefix (None when the prefix doesn't cover it)."""
        if not _anchors_match(self.anchor, parsed.anchor) or len(parsed.parts) < len(self.prefix_keys):
            return None
        for wanted, part in zip(self.prefix_keys, parsed.parts, strict=False):
            if _key(part, self.unicode_form, self.case_insensitive) != wanted:
                return None
        return parsed.parts[len(self.prefix_keys) :]


@dataclass(frozen=True, slots=True)
class RootInfo:
    id: uuid.UUID
    path: str
    remote: bool
    name: str = ""


class RootIndex:
    """The catalogued files of one root, by relative path: exact, canonical (NFC) and case-folded (built on first
    use). One root of 100,000 files takes a few hundred milliseconds and tens of megabytes."""

    __slots__ = ("_canonical", "_exact", "_folded", "_folded_canonical")

    def __init__(self, files: Iterable[tuple[uuid.UUID, str]]) -> None:
        self._exact: dict[str, uuid.UUID] = {rel: file_id for file_id, rel in files}
        self._canonical: dict[str, list[str]] | None = None
        self._folded: dict[str, list[str]] | None = None
        self._folded_canonical: dict[str, list[str]] | None = None

    def __len__(self) -> int:
        return len(self._exact)

    def _table(self, unicode_form: str, case_insensitive: bool) -> dict[str, list[str]]:
        if unicode_form != "none" and case_insensitive:
            if self._folded_canonical is None:
                self._folded_canonical = self._build("nfc", True)
            return self._folded_canonical
        if case_insensitive:
            if self._folded is None:
                self._folded = self._build("none", True)
            return self._folded
        if self._canonical is None:
            self._canonical = self._build("nfc", False)
        return self._canonical

    def _build(self, unicode_form: str, case_insensitive: bool) -> dict[str, list[str]]:
        table: dict[str, list[str]] = {}
        for rel in self._exact:
            table.setdefault(_key(rel, unicode_form, case_insensitive), []).append(rel)
        return table

    def lookup(self, relative: str, *, unicode_form: str = "none",
               case_insensitive: bool = False) -> tuple[str, uuid.UUID] | bool | None:  # fmt: skip
        """``(catalogued path, file id)``, None when nothing answers, False when several files do."""
        found = self._exact.get(relative)
        if found is not None:
            return relative, found
        if unicode_form == "none" and not case_insensitive:
            return None
        candidates = self._table(unicode_form, case_insensitive).get(
            _key(relative, unicode_form, case_insensitive)
        )
        if not candidates:
            return None
        if len(candidates) > 1:
            return False
        return candidates[0], self._exact[candidates[0]]


@dataclass(slots=True)
class Outcome:
    state: str  # mapped (into a root; file catalogued or not), unmapped, refused, ambiguous
    mapped: MappedPath | None = None


class Mapper:
    """Maps many paths with one set of rules; root indexes come from ``index_for`` (loaded once per root)."""

    def __init__(self, rules: list[Rule], roots: dict[uuid.UUID, RootInfo],
                 index_for: Callable[[uuid.UUID], RootIndex]) -> None:  # fmt: skip
        self.rules = sorted((r for r in rules if r.library_root_id in roots),
                            key=lambda r: (-len(r.prefix_keys), r.position))  # fmt: skip
        self.styles = tuple(dict.fromkeys(r.style for r in self.rules))
        self.roots = roots
        self._index_for = index_for
        self._indexes: dict[uuid.UUID, RootIndex] = {}
        # a folder's entries (exact names, and by the mapping's comparison), read once per folder and comparison
        self._listings: dict[
            tuple[uuid.UUID, str, str, bool], tuple[frozenset[str], dict[str, list[str]]] | None
        ] = {}

    def index(self, root_id: uuid.UUID) -> RootIndex:
        index = self._indexes.get(root_id)
        if index is None:
            index = self._indexes[root_id] = self._index_for(root_id)
        return index

    def resolve(self, path: str, *, relative_to: str | None = None) -> Outcome:
        if not self.rules:
            return Outcome("unmapped")
        parsed_by_style: dict[str, Parsed | None] = {}
        refused = False
        for rule in self.rules:
            if rule.style not in parsed_by_style:
                try:
                    parsed_by_style[rule.style] = self._parse(path, rule.style, relative_to)
                except Refused:
                    parsed_by_style[rule.style] = None
                    refused = True
            parsed = parsed_by_style[rule.style]
            if parsed is None:
                continue
            rest = rule.remainder(parsed)
            if rest is None:
                continue
            return self._place(rule, rest)
        return Outcome("refused" if refused else "unmapped")

    def resolve_folder(self, path: str) -> tuple[uuid.UUID, str | None] | None:
        """The library root and folder inside it (None: the root's top) a source folder maps to; None when no mapping
        covers it, or it would leave its root. Folders are never looked up in the catalogue."""
        for rule in self.rules:
            try:
                parsed = parse(path, rule.style)
            except Refused:
                continue
            rest = rule.remainder(parsed)
            if rest is None:
                continue
            root = self.roots[rule.library_root_id]
            names = [_written(p, rule.unicode_form) for p in (*rule.dest_parts, *rest)]
            if ".." in rest or any(not _safe_part(name, remote=root.remote) for name in names):
                return None
            return root.id, "/".join(names) or None
        return None

    def _on_disk(self, root: RootInfo, names: list[str], rule: Rule) -> str | bool | None:
        """How a folder library really spells a path that a case-insensitive or canonical mapping found nothing
        catalogued at: each name is looked up in its folder's entries, exactly and then as the mapping compares names.
        None when a part isn't there, False when two entries answer one name. Only folders inside the root are read
        (``safe_join`` refuses an escape through links), each once."""
        found: list[str] = []
        for name in names:
            listing = self._listing(root, "/".join(found), rule)
            if listing is None:
                return None
            exact, by_key = listing
            if name in exact:
                found.append(name)
                continue
            candidates = by_key.get(_key(name, rule.unicode_form, rule.case_insensitive))
            if not candidates:
                return None
            if len(candidates) > 1:
                return False
            found.append(candidates[0])
        return "/".join(found)

    def _listing(self, root: RootInfo, folder: str,
                 rule: Rule) -> tuple[frozenset[str], dict[str, list[str]]] | None:  # fmt: skip
        key = (root.id, folder, rule.unicode_form, rule.case_insensitive)
        if key in self._listings:
            return self._listings[key]
        listing: tuple[frozenset[str], dict[str, list[str]]] | None = None
        try:
            directory = safe_join(Path(root.path), folder) if folder else Path(os.path.realpath(root.path))
            with os.scandir(directory) as entries:
                names = [entry.name for entry in entries]
        except (PathNotAllowed, OSError):
            pass
        else:
            by_key: dict[str, list[str]] = {}
            for name in names:
                by_key.setdefault(_key(name, rule.unicode_form, rule.case_insensitive), []).append(name)
            listing = (frozenset(names), by_key)
        self._listings[key] = listing
        return listing

    @staticmethod
    def _parse(path: str, style: str, relative_to: str | None) -> Parsed:
        parsed = parse(path, style)
        if parsed.anchor or relative_to is None:
            return parsed
        folder = parse(relative_to, style)
        return _resolve(folder.anchor, list(parsed.parts), base=folder.parts)

    def _place(self, rule: Rule, rest: tuple[str, ...]) -> Outcome:
        if not rest or ".." in rest:
            return Outcome("refused")
        root = self.roots[rule.library_root_id]
        names = [_written(p, rule.unicode_form) for p in (*rule.dest_parts, *rest)]
        if any(not _safe_part(name, remote=root.remote) for name in names):
            return Outcome("refused")
        relative = "/".join(names)
        found = self.index(root.id).lookup(relative, unicode_form=rule.unicode_form,
                                           case_insensitive=rule.case_insensitive)  # fmt: skip
        if found is False:
            return Outcome("ambiguous")
        file_id = None
        if isinstance(found, tuple):
            relative, file_id = found
        elif not root.remote and (rule.case_insensitive or rule.unicode_form != "none"):
            # not catalogued yet: on a case-sensitive filesystem the folder may spell it differently
            real = self._on_disk(root, names, rule)
            if real is False:
                return Outcome("ambiguous")
            if isinstance(real, str) and real:
                relative = real
        absolute = Path(relative) if root.remote else Path(root.path, *relative.split("/"))
        return Outcome("mapped", MappedPath(library_root_id=root.id, relative_path=relative, absolute=absolute,
                                            mapping_id=rule.mapping_id, audio_file_id=file_id))  # fmt: skip


def _safe_part(name: str, *, remote: bool) -> bool:
    """A file or folder name that stays one name on Sonara's side (never a separator, never ``..``)."""
    if name in ("", ".", "..") or "/" in name or "\x00" in name or len(name) > 255 * 4:
        return False
    return remote or os.name != "nt" or not _UNSAFE_ON_WINDOWS.search(name)


# --- the database side ------------------------------------------------------------------------------------------


def _roots(db: Session, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, RootInfo]:
    from sonara.services.storage import media

    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    rows = db.scalars(select(LibraryRoot).where(LibraryRoot.id.in_(wanted)))
    return {r.id: RootInfo(r.id, r.path, media.is_remote_root(r), r.name) for r in rows}


def _version(db: Session, root_id: uuid.UUID) -> tuple[int, Any]:
    row = db.execute(select(func.count(), func.max(AudioFile.scanned_at)).where(
        AudioFile.library_root_id == root_id)).one()  # fmt: skip
    return int(row[0] or 0), row[1]


def root_index(db: Session, root_id: uuid.UUID) -> RootIndex:
    """The root's catalogue index, cached on the session while the root's file count and last scan stay the same
    (one small aggregate per call, one full read when something changed)."""
    cache: dict[uuid.UUID, tuple[tuple[int, Any], RootIndex]] = db.info.setdefault(INDEX_CACHE_KEY, {})
    version = _version(db, root_id)
    cached = cache.get(root_id)
    if cached is not None and cached[0] == version:
        return cached[1]
    rows = db.execute(select(AudioFile.id, AudioFile.relative_path)
                      .where(AudioFile.library_root_id == root_id, AudioFile.status != "retired")
                      .execution_options(yield_per=10_000))  # fmt: skip
    index = RootIndex((file_id, rel) for file_id, rel in rows)
    cache[root_id] = (version, index)
    return index


def mapper(db: Session, source: MigrationSource) -> Mapper:
    """A :class:`Mapper` over the source's mappings (one query for the rules, one per root used)."""
    rows = list(db.scalars(select(MigrationPathMapping).where(MigrationPathMapping.source_id == source.id)
                           .order_by(MigrationPathMapping.position, MigrationPathMapping.id)))  # fmt: skip
    rules = [r for r in (Rule.of(row) for row in rows) if r is not None]
    return Mapper(
        rules, _roots(db, (r.library_root_id for r in rules)), lambda root_id: root_index(db, root_id)
    )


def map(
    db: Session, source: MigrationSource, path: str, *, relative_to: str | None = None
) -> MappedPath | None:
    """The library file a source path names (None when no mapping covers it or it would leave its root)."""
    return mapper(db, source).resolve(path, relative_to=relative_to).mapped


def map_many(db: Session, source: MigrationSource, paths: Iterable[str], *,
             relative_to: str | None = None) -> dict[str, MappedPath | None]:  # fmt: skip
    """Bulk :func:`map` through an in-memory index (hundreds of thousands of paths, no query per path)."""
    mapped = mapper(db, source)
    return {path: mapped.resolve(path, relative_to=relative_to).mapped for path in dict.fromkeys(paths)}


def _exists(root: RootInfo, relative: str) -> bool | None:
    """Whether a mapped, uncatalogued file is on disk (folder libraries; None for a storage location, where only a
    scan tells). ``safe_join`` refuses an escape through links."""
    if root.remote:
        return None
    try:
        return safe_join(Path(root.path), relative).is_file()
    except (PathNotAllowed, OSError):
        return False


def sample_paths(db: Session, source: MigrationSource, limit: int) -> tuple[list[str], list[str]]:
    """Up to ``limit`` file paths the source reports (its media, catalog or storage records) and its libraries'
    folders, read through its adapter (read-only)."""
    from sonara.services.migrate import sources as sources_service
    from sonara.services.migrate.records import LibraryRecord, TrackRecord

    adapter = sources_service.adapter_of(db, source)
    ctx = sources_service.context(db, source, user_id=source.owner_id)
    files: list[str] = []
    folders: list[str] = []
    for category in ("media", "library", "storage"):
        if category not in adapter.categories:
            continue
        try:
            for page in adapter.iter_records(ctx, category, None):
                for record in page.records:
                    if isinstance(record, TrackRecord) and record.path:
                        files.append(record.path)
                    elif isinstance(record, LibraryRecord):
                        folders.extend(p for p in record.paths if p)
                if len(files) >= limit or page.cursor is None:
                    break
        except NotSupported:
            continue
        if files:
            break
    return files[:limit], list(dict.fromkeys(folders))


def validate(db: Session, source: MigrationSource, *, sample: int = 500) -> PathValidation:
    """Mapped, unmapped and missing counts on a sample of the source's paths, before import."""
    sample = max(1, min(int(sample), 5000))
    try:
        files, folders = sample_paths(db, source, sample)
    except SourceUnreachable as exc:
        return PathValidation(note=f"The source didn't answer: {exc.message}")
    result = PathValidation(libraries=len(folders))
    if not files:
        result.note = ("The source didn't report any file paths to check yet."
                       if not folders else "The source reported its library folders but no file paths.")  # fmt: skip
        return result
    mapped = mapper(db, source)
    if not mapped.rules:
        result.note = "No path mappings yet: add one for each folder the source reads."
    attention: list[dict[str, Any]] = []
    good: list[dict[str, Any]] = []
    for path in files:
        result.sampled += 1
        outcome = mapped.resolve(path)
        if outcome.state == "mapped" and outcome.mapped is not None:
            target = outcome.mapped
            example = {
                "path": path,
                "library_root_id": target.library_root_id,
                "relative_path": target.relative_path,
            }
            if target.audio_file_id is not None:
                result.mapped += 1
                result.catalogued += 1
                good.append({**example, "state": "mapped"})
                continue
            exists = _exists(mapped.roots[target.library_root_id], target.relative_path)
            if exists is False:
                result.missing += 1
                attention.append({**example, "state": "missing"})
            else:
                result.mapped += 1
                good.append({**example, "state": "mapped", "catalogued": False})
            continue
        result.unmapped += 1
        if outcome.state == "refused":
            result.refused += 1
        elif outcome.state == "ambiguous":
            result.ambiguous += 1
        attention.append({"path": path, "state": outcome.state})
    result.examples = (attention + good)[:MAX_EXAMPLES]
    return result


# --- suggestions ------------------------------------------------------------------------------------------------


def _local_roots(db: Session) -> list[RootInfo]:
    from sonara.services.storage import media

    rows = db.scalars(select(LibraryRoot).order_by(LibraryRoot.name))
    return [RootInfo(r.id, r.path, media.is_remote_root(r), r.name) for r in rows]


def _root_parts(root: RootInfo) -> tuple[str, ...]:
    return tuple(p for p in re.split(r"[\\/]", root.path) if p and not re.fullmatch(r"[A-Za-z]:", p))


def suggest(db: Session, source: MigrationSource, discovered: list[str]) -> list[dict[str, Any]]:
    """Mapping suggestions from discovered source roots (Plex ``Part.file``, Jellyfin ``Path``, Lidarr root folders,
    iTunes ``Music Folder``): ``[{source_prefix, style, library_root_id?, dest_prefix?}]``.

    Per folder: the library whose folder is the same path (Sonara sees the share where the source does), else the
    library whose folder ends with the same folder names, else a library with a folder of that name right inside it;
    otherwise the prefix and style alone (the administrator picks the library). ``reason`` says why. Already mapped
    prefixes are left out. Nothing is read beyond a library's top folder."""
    existing = mapper(db, source)
    roots = [r for r in _local_roots(db) if not r.remote]
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in discovered:
        if not isinstance(raw, str) or not raw.strip() or len(out) >= MAX_SUGGESTIONS:
            continue
        path = raw.strip()
        style = guess_style(path)
        try:
            parsed = parse(path, style)
        except Refused:
            continue
        if not parsed.anchor or not parsed.parts:
            continue
        prefix = _display(parsed, style)
        key = prefix.casefold()
        if key in seen or existing.resolve_folder(path) is not None:
            continue
        seen.add(key)
        item: dict[str, Any] = {"source_prefix": prefix, "style": style,
                                "case_insensitive": style in ("windows", "unc"), "unicode_form": "nfc"}  # fmt: skip
        best = _best_root(parsed, roots)
        if best is not None:
            root, dest, reason = best
            item.update({"library_root_id": root.id, "library_name": root.name, "dest_prefix": dest,
                         "reason": reason})  # fmt: skip
        else:
            item["reason"] = "No library folder looks like it: choose the library this folder is in."
        out.append(item)
    return out


def _display(parsed: Parsed, style: str) -> str:
    """A prefix as the mapping stores it (separators of its style, no trailing separator)."""
    if parsed.anchor.startswith("unc:"):
        return "\\\\" + "\\".join((parsed.anchor[4:], *parsed.parts))
    if len(parsed.anchor) == 2 and parsed.anchor.endswith(":"):
        return parsed.anchor.upper() + "\\" + "\\".join(parsed.parts)
    if parsed.anchor.startswith("s3:"):
        bucket = parsed.anchor[3:]
        key = "/".join(parsed.parts)
        return f"s3://{bucket}/{key}" if bucket else key
    return "/" + "/".join(parsed.parts)


def _best_root(parsed: Parsed, roots: list[RootInfo]) -> tuple[RootInfo, str, str] | None:
    folded = tuple(p.casefold() for p in parsed.parts)
    best: tuple[int, RootInfo, str, str] | None = None
    for root in roots:
        parts = _root_parts(root)
        if parsed.anchor == "/" and parts == parsed.parts:
            return root, "", "The library folder is the same path on this server."
        theirs = tuple(p.casefold() for p in parts)
        common = 0
        while common < min(len(folded), len(theirs)) and folded[-1 - common] == theirs[-1 - common]:
            common += 1
        if common and (best is None or common > best[0]):
            shared = "/".join(parts[-common:])
            best = (common, root, "", f"The library folder ends with the same folder names ({shared}).")
    if best is not None:
        return best[1], best[2], best[3]
    name = parsed.parts[-1]
    for root in roots:
        try:
            if safe_join(Path(root.path), name).is_dir():
                return root, name, f"The library “{root.name}” has a folder named “{name}”."
        except (PathNotAllowed, OSError):
            continue
    return None


__all__ = [
    "MappedPath",
    "Mapper",
    "Parsed",
    "PathValidation",
    "Refused",
    "RootIndex",
    "RootInfo",
    "Rule",
    "map",
    "map_many",
    "mapper",
    "parse",
    "root_index",
    "sample_paths",
    "suggest",
    "validate",
]
