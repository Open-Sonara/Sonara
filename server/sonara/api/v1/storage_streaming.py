"""Sonara Storage, Phase 34: network-aware routing and stored streaming variants (``/api/v1/storage/...``).

Everything needs ``storage.manage``; changes are refused to demo guests. The settings live in the
``storage_streaming`` group (``/settings/storage_streaming``); each location's routing preferences are its
``route_local`` / ``route_remote`` fields (``PATCH /storage/locations/{id}``)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field, model_validator

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.core.net import client_ip, client_known
from sonara.core.network import client_network
from sonara.models import User
from sonara.schemas.common import Schema
from sonara.services import audit
from sonara.services.storage import variants

router = APIRouter(prefix="/storage", tags=["storage"])
Manager = Annotated[User, Depends(require("storage.manage"))]
NO_DEMO = [Depends(no_demo("outbound"))]


class NetworkOut(Schema):
    network: Literal["local", "remote"]
    client_ip: str | None
    client_known: bool


class VariantProfileOut(Schema):
    key: str
    label: str
    enabled: bool
    quality: str | None
    encoding_key: str | None
    counts: dict[str, int]
    stored_bytes: int


class VariantsOut(Schema):
    enabled: bool
    made_today: int
    daily_limit: int
    profiles: list[VariantProfileOut]


class GenerateIn(Schema):
    profile: str = Field(min_length=1, max_length=32)
    track_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    all: bool = False

    @model_validator(mode="after")
    def _scope(self) -> GenerateIn:
        if not self.all and not self.track_ids:
            raise ValueError("name track_ids, or set all")
        return self


class GenerateOut(Schema):
    queued: int


@router.get("/network", response_model=NetworkOut)
def network(request: Request, _: Manager) -> NetworkOut:
    """Where the server thinks this browser is (local or remote), for checking the local networks setting.
    ``client_known`` false: a trusted proxy in front of Sonara doesn't send ``X-Forwarded-For``, so the address is the
    proxy's and every listener counts as being there. Transfers are then recorded without a network."""
    return NetworkOut(network=client_network(request), client_ip=client_ip(request),
                      client_known=client_known(request))  # fmt: skip


@router.get("/variants", response_model=VariantsOut)
def list_variants(db: DB, _: Manager) -> VariantsOut:
    """Stored streaming variants per profile: how many in each state, their size, and today's generations."""
    return VariantsOut.model_validate(variants.overview(db))


@router.post("/variants/generate", response_model=GenerateOut, dependencies=NO_DEMO)
def generate_variants(body: GenerateIn, db: DB, admin: Manager, ip: ClientIP) -> GenerateOut:
    """Queue a profile's variants for some tracks or the whole library (background work, within the daily limit)."""
    if body.all:
        queued = variants.request_all(db, body.profile, origin="bulk")
    else:
        ids = variants.audio_ids_for_tracks(db, body.track_ids or [])
        queued = variants.request(db, ids, body.profile, origin="request")
    audit.record(db, "storage.variants.generate", actor=admin, target_type="settings", target_id="storage_streaming",
                 ip_address=ip, details={"profile": body.profile, "all": body.all, "queued": queued})  # fmt: skip
    return GenerateOut(queued=queued)


@router.post("/variants/sweep", dependencies=NO_DEMO)
def sweep_variants(db: DB, _: Manager) -> dict[str, Any]:
    """Look for outdated variants now (and queue them again), and delete variant objects nothing uses."""
    return variants.sweep(db)
