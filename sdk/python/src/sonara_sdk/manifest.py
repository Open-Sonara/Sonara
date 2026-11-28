"""Building and checking module manifests before registering them with Sonara.

The server validates manifests strictly (``POST /api/v1/modules/validate`` gives the full report); :meth:`check`
catches the common mistakes offline.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

ID = re.compile(r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+$")
SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
PERMISSIONS = {"library:read", "library:write", "playback:read", "playback:write", "playlists:read", "playlists:write",
               "statistics:read", "imports:create", "downloads:read", "downloads:request", "events:subscribe",
               "users:read"}  # fmt: skip
EVENTS = {"track.discovered", "track.imported", "track.identification_requested", "track.metadata_updated",
          "track.analysis_completed", "track.duplicate_detected", "playlist.created", "playlist.updated",
          "playlist.sync_completed", "playback.started", "playback.completed", "discovery.requested",
          "library.scan_requested", "library.scan_completed", "download.requested", "download.completed",
          "rewind.generated", "user.created", "system.started"}  # fmt: skip


@dataclass
class Manifest:
    id: str
    name: str
    version: str
    entrypoint: str
    description: str = ""
    author: str = ""
    license: str = ""
    sonara_api_version: str = "1"
    minimum_sonara_version: str = "1.0.0"
    runtime: str = "container"
    capabilities: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    config_schema: dict[str, Any] = field(default_factory=dict)
    frontend: dict[str, Any] = field(default_factory=dict)
    provider: dict[str, Any] | None = None
    homepage: str | None = None
    repository: str | None = None
    documentation: str | None = None
    maximum_sonara_version: str | None = None
    network: dict[str, Any] = field(default_factory=dict)
    hooks: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> Manifest:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Manifest:
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v not in (None, [], {})} | {
            "sonara_api_version": self.sonara_api_version
        }

    def check(self) -> list[str]:
        """Problems Sonara would refuse (empty when it looks fine)."""
        problems = []
        if not ID.fullmatch(self.id):
            problems.append("id: use a reverse-DNS style id such as community.example.scanner")
        if not SEMVER.fullmatch(self.version):
            problems.append("version: use 1.2.3")
        if self.runtime not in ("container", "remote"):
            problems.append("runtime: container or remote")
        if not re.fullmatch(r"https?://\S+", self.entrypoint):
            problems.append("entrypoint: an http(s) address")
        problems += [f"permissions: unknown {p}" for p in self.permissions if p not in PERMISSIONS]
        problems += [f"events: unknown {e}" for e in self.events if e not in EVENTS]
        if self.events and "events:subscribe" not in self.permissions:
            problems.append("events need the events:subscribe permission")
        return problems
