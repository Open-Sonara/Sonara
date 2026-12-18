from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field, field_validator

from sonara.schemas.common import Schema, UTCDateTime
from sonara.services.devices import DeviceView

DeviceType = Literal["browser", "desktop", "mobile", "tablet", "tv", "speaker", "other"]
QualityOverride = Literal["original", "lossless", "high", "standard", "data_saver"]


class DeviceOut(Schema):
    id: uuid.UUID
    name: str
    device_type: str
    client_name: str | None
    client_version: str | None
    quality_override: str | None
    remote_quality_override: str | None = None  # Phase 34: on remote connections (None: quality_override)
    last_active_at: UTCDateTime | None
    created_at: UTCDateTime
    online: bool
    active: bool
    group_name: str | None = None  # Phase 43: the person's name for devices that belong together
    hidden: bool = False  # Phase 43: past the 50 shown; back in the list when it connects again

    @classmethod
    def from_view(cls, view: DeviceView) -> DeviceOut:
        d = view.device
        return cls(id=d.id, name=d.name, device_type=d.device_type, client_name=d.client_name,
                   client_version=d.client_version, quality_override=d.quality_override,
                   remote_quality_override=d.remote_quality_override,
                   last_active_at=d.last_active_at, created_at=d.created_at, online=view.online,
                   active=view.active, group_name=d.group_name, hidden=d.hidden_at is not None)  # fmt: skip


class DeviceIn(Schema):
    name: str = Field(min_length=1, max_length=64)
    device_type: DeviceType = "browser"
    client_name: str | None = Field(default=None, max_length=64)
    client_version: str | None = Field(default=None, max_length=32)
    capabilities: dict[str, Any] = Field(default_factory=dict)

    @field_validator("capabilities")
    @classmethod
    def _small(cls, value: dict[str, Any]) -> dict[str, Any]:
        import json

        if len(json.dumps(value)) > 2048:
            raise ValueError("at most 2 KB")
        return value

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value.strip()


class DeviceUpdateIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=64)
    quality_override: QualityOverride | None = None
    remote_quality_override: QualityOverride | None = None
    group_name: str | None = Field(default=None, max_length=64)

    @field_validator("group_name")
    @classmethod
    def _group(cls, value: str | None) -> str | None:
        return " ".join(value.split()) or None if value is not None else None


class ConnectOut(Schema):
    devices: list[DeviceOut]
    active_device_id: uuid.UUID | None
    state: dict[str, Any] | None
    server_time: UTCDateTime


class TransferIn(Schema):
    device_id: uuid.UUID
    play: bool = True
