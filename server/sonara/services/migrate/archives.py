"""One safe reader for ZIP and tar archives (decisions §3): Spotify, Apple, Google Takeout and ListenBrainz exports
and Sonara migration bundles.

Every member is checked before anything is read: no absolute paths, drive letters or ``..``; no symbolic or hard
links, devices or FIFOs; at most 200,000 members, each at most 4 GB; at most 16 GB uncompressed in total and at most
200 times the archive's own size (zip bombs). Members are read in place as streams (a reader never returns more than
the member's declared size); nothing is extracted into the library and nothing is executed. Encrypted ZIP members
are refused.

    with archives.open_archive(path) as archive:
        for member in archive.find("Streaming_History_Audio_*.json"):
            with archive.open(member) as stream:
                for item in parsing.iter_json_array(stream): ...
"""

from __future__ import annotations

import fnmatch
import io
import stat
import tarfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import IO, Literal

from sonara.services.migrate.base import UnreadableFile

GB = 1024**3


@dataclass(frozen=True, slots=True)
class Limits:
    max_members: int = 200_000
    max_member_bytes: int = 4 * GB
    max_total_bytes: int = 16 * GB
    max_ratio: int = 200


DEFAULT_LIMITS = Limits()


@dataclass(frozen=True, slots=True)
class Member:
    """A regular file inside an archive (directories are skipped). ``name`` is a safe relative POSIX path."""

    name: str
    size: int
    compressed_size: int | None = None

    @property
    def basename(self) -> str:
        return PurePosixPath(self.name).name


def _refuse(reason: str, message: str, name: str | None = None) -> UnreadableFile:
    details: dict[str, str] = {"reason": reason}
    if name is not None:
        details["member"] = name[:200]
    return UnreadableFile(message, details=details)


def safe_name(raw: str) -> str:
    """A member name as a safe relative POSIX path, or raise (absolute, drive letter, ``..``, empty)."""
    name = raw.replace("\\", "/")
    if "\x00" in name:
        raise _refuse("unsafe_path", "The archive contains a file with an invalid name.", raw)
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise _refuse("unsafe_path", "The archive contains a file with an absolute path.", raw)
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise _refuse("unsafe_path", "The archive contains a file that points outside of it.", raw)
    if not parts:
        raise _refuse("unsafe_path", "The archive contains a file without a name.", raw)
    return "/".join(parts)


class _Capped(io.RawIOBase):
    """A member stream that refuses to give more than ``limit`` bytes (a lying header can't inflate past it)."""

    def __init__(self, inner: IO[bytes], limit: int, name: str) -> None:
        self._inner, self._left, self._name = inner, limit, name

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: memoryview) -> int:  # type: ignore[override]
        data = self._inner.read(min(len(buffer), self._left + 1))
        if len(data) > self._left:
            raise _refuse("member_too_large", "A file in the archive is larger than it says.", self._name)
        self._left -= len(data)
        buffer[: len(data)] = data
        return len(data)

    def close(self) -> None:
        try:
            self._inner.close()
        finally:
            super().close()


class Archive:
    """An opened, validated archive. Use :func:`open_archive`."""

    def __init__(self, kind: Literal["zip", "tar"], members: list[Member], handle: zipfile.ZipFile | tarfile.TarFile,
                 limits: Limits) -> None:  # fmt: skip
        self.kind, self._members, self._handle, self._limits = kind, members, handle, limits
        self._by_name = {m.name: m for m in members}
        self._tar_names: dict[str, tarfile.TarInfo] = {}
        if isinstance(handle, tarfile.TarFile):
            for info in handle.getmembers():
                if info.isreg():
                    self._tar_names[safe_name(info.name)] = info

    def members(self) -> list[Member]:
        return list(self._members)

    def find(self, pattern: str) -> list[Member]:
        """Members whose name or base name matches a shell pattern (case-insensitive), in archive order."""
        lowered = pattern.lower()
        return [m for m in self._members
                if fnmatch.fnmatch(m.name.lower(), lowered) or fnmatch.fnmatch(m.basename.lower(), lowered)]  # fmt: skip

    def get(self, name: str) -> Member | None:
        return self._by_name.get(safe_name(name))

    @contextmanager
    def open(self, member: Member | str) -> Iterator[IO[bytes]]:
        """A binary stream of one member (closed when the block ends)."""
        item = self._by_name.get(member if isinstance(member, str) else member.name)
        if item is None:
            raise _refuse("missing", "That file isn't in the archive.")
        inner: IO[bytes] | None
        if isinstance(self._handle, zipfile.ZipFile):
            inner = self._handle.open(
                item.name if item.name in self._handle.NameToInfo else self._zip_name(item)
            )
        else:
            inner = self._handle.extractfile(self._tar_names[item.name])
            if inner is None:
                raise _refuse("special_file", "That file in the archive can't be read.", item.name)
        stream = io.BufferedReader(_Capped(inner, item.size, item.name), buffer_size=1 << 16)
        try:
            yield stream
        finally:
            stream.close()

    def _zip_name(self, member: Member) -> str:
        assert isinstance(self._handle, zipfile.ZipFile)
        for info in self._handle.infolist():
            if not info.is_dir() and safe_name(info.filename) == member.name:
                return info.filename
        raise _refuse("missing", "That file isn't in the archive.")

    def close(self) -> None:
        self._handle.close()


def _check_totals(members: list[Member], archive_size: int, limits: Limits) -> None:
    total = sum(m.size for m in members)
    if total > limits.max_total_bytes:
        raise _refuse("too_large", f"The archive unpacks to more than {limits.max_total_bytes // GB} GB.")
    if archive_size > 0 and total > archive_size * limits.max_ratio:
        raise _refuse("ratio", "The archive unpacks to far more than its own size (it may be a zip bomb).")


def _zip(path: Path, limits: Limits) -> Archive:
    try:
        handle = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        raise _refuse("not_an_archive", "This file isn't a readable ZIP archive.") from None
    try:
        infos = handle.infolist()
        if len(infos) > limits.max_members:
            raise _refuse("too_many_members", f"The archive has more than {limits.max_members:,} files.")
        members: list[Member] = []
        seen: set[str] = set()
        for info in infos:
            name = safe_name(info.filename)
            mode = info.external_attr >> 16
            if mode and (stat.S_ISLNK(mode) or stat.S_ISCHR(mode) or stat.S_ISBLK(mode) or stat.S_ISFIFO(mode)
                         or stat.S_ISSOCK(mode)):  # fmt: skip
                raise _refuse("link", "The archive contains a link or a special file.", info.filename)
            if info.is_dir():
                continue
            if info.flag_bits & 0x1:
                raise _refuse("encrypted", "The archive is encrypted.", info.filename)
            if info.file_size > limits.max_member_bytes:
                raise _refuse("member_too_large", "A file in the archive is too large.", info.filename)
            if info.compress_size > 0 and info.file_size > info.compress_size * limits.max_ratio:
                raise _refuse("ratio", "A file in the archive unpacks to far more than its size (zip bomb).",
                              info.filename)  # fmt: skip
            if name in seen:
                raise _refuse("unsafe_path", "The archive contains the same file twice.", info.filename)
            seen.add(name)
            members.append(Member(name=name, size=info.file_size, compressed_size=info.compress_size))
        _check_totals(members, path.stat().st_size, limits)
    except BaseException:
        handle.close()
        raise
    return Archive("zip", members, handle, limits)


def _tar(path: Path, limits: Limits) -> Archive:
    try:
        handle = tarfile.open(path, mode="r:*")  # noqa: SIM115 - closed by Archive.close
    except (tarfile.TarError, OSError):
        raise _refuse("not_an_archive", "This file isn't a readable tar archive.") from None
    try:
        members: list[Member] = []
        seen: set[str] = set()
        total = 0
        archive_size = path.stat().st_size
        for count, info in enumerate(handle, start=1):
            if count > limits.max_members:
                raise _refuse("too_many_members", f"The archive has more than {limits.max_members:,} files.")
            name = safe_name(info.name)
            if info.issym() or info.islnk():
                raise _refuse("link", "The archive contains a link.", info.name)
            if info.isdir():
                continue
            if not info.isreg():
                raise _refuse(
                    "special_file", "The archive contains a device or another special file.", info.name
                )
            if info.size > limits.max_member_bytes:
                raise _refuse("member_too_large", "A file in the archive is too large.", info.name)
            total += info.size
            if total > limits.max_total_bytes or (
                archive_size > 0 and total > archive_size * limits.max_ratio
            ):
                _check_totals([*members, Member(name, info.size)], archive_size, limits)
            if name in seen:
                raise _refuse("unsafe_path", "The archive contains the same file twice.", info.name)
            seen.add(name)
            members.append(Member(name=name, size=info.size))
        _check_totals(members, archive_size, limits)
    except tarfile.TarError:
        handle.close()
        raise _refuse("malformed", "The tar archive is damaged.") from None
    except BaseException:
        handle.close()
        raise
    return Archive("tar", members, handle, limits)


@contextmanager
def open_archive(path: Path, kind: Literal["zip", "tar"] | None = None, *,
                 limits: Limits = DEFAULT_LIMITS) -> Iterator[Archive]:  # fmt: skip
    """Open and validate an archive (``kind`` from the upload's sniffed kind, else guessed from its first bytes)."""
    if kind is None:
        with path.open("rb") as f:
            head = f.read(4)
        kind = "zip" if head.startswith((b"PK\x03\x04", b"PK\x05\x06")) else "tar"
    archive = _zip(path, limits) if kind == "zip" else _tar(path, limits)
    try:
        yield archive
    finally:
        archive.close()


__all__ = ["DEFAULT_LIMITS", "Archive", "Limits", "Member", "open_archive", "safe_name"]
