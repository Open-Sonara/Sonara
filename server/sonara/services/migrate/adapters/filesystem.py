"""Folders and buckets: a filesystem, NAS or mounted share (``filesystem``) and an S3 storage location (``s3``);
builder MA (decisions §12, §13).

Contract: ``filesystem`` is a folder under ``library_bases`` (Docker mounts, SMB/NFS mounted by the operator: Sonara
never mounts shares); the probe reports readable/writable, file counts by format and size; sub-libraries discovered.
``s3`` is an existing read-only storage location and remote root (credentials stay in ``storage_credentials``).
Media is adopted through library roots and the scanner (zero-copy, read-only) or copied/moved through Sonara Storage
jobs; nothing at the source is ever changed unless an administrator authorized move mode.
"""

from __future__ import annotations

from typing import ClassVar

from sonara.services.migrate.adapters.base import BaseAdapter, Media, Scope, Support, full, partial


class FilesystemAdapter(BaseAdapter):
    id: ClassVar[str] = "filesystem"
    name: ClassVar[str] = "Folder, NAS or mounted share"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("path",)
    supported_versions: ClassVar[str | None] = "Any folder Sonara can read under its library bases"
    categories: ClassVar[dict[str, Support]] = {
        "media": full(),
        "library": partial("Recordings come from the files' tags, read by Sonara's scanner."),
    }
    media: ClassVar[Media] = "paths"
    requirements: ClassVar[tuple[str, ...]] = (
        "The folder mounted into Sonara (Sonara never mounts network shares itself).",
    )
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


class S3Adapter(BaseAdapter):
    id: ClassVar[str] = "s3"
    name: ClassVar[str] = "S3 bucket (Sonara Storage location)"
    scopes: ClassVar[tuple[Scope, ...]] = ("server",)
    auth_methods: ClassVar[tuple[str, ...]] = ("storage_location",)
    supported_versions: ClassVar[str | None] = "S3-compatible storage configured in Sonara Storage"
    categories: ClassVar[dict[str, Support]] = {
        "media": full(),
        "storage": full(),
        "library": partial("Recordings come from the files' tags, read by Sonara's scanner."),
    }
    media: ClassVar[Media] = "storage"
    requirements: ClassVar[tuple[str, ...]] = ("A storage location set up in Sonara Storage.",)
    built: ClassVar[bool] = False  # until its builder implements it (the registry lists it as unavailable)


ADAPTERS = (FilesystemAdapter(), S3Adapter())
