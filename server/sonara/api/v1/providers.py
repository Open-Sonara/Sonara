"""Music-service integrations: status and capabilities, catalog search, universal link import, recording
identifiers and listening-history import."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.core.errors import IntegrationError, NotFound
from sonara.models import User
from sonara.schemas.common import Schema
from sonara.services import audit, providers

router = APIRouter(tags=["integrations"])
Admin = Annotated[User, Depends(require("system.manage"))]
Viewer = Annotated[User, Depends(require("library.view"))]
Importer = Annotated[User, Depends(require("imports.create"))]
Listener = Annotated[User, Depends(require("library.stream"))]
# Phase 38: the history import is a migration job (and demo guests can't start one)
Migrator = Annotated[User, Depends(require("migration.use"))]
# A service failing is 424, not 502: proxies such as Cloudflare replace 502 and 504 answers with their own
# page, and the reason ("Sign in to confirm you're not a bot", "playlist is private") would never arrive.
STATUS = {"unsupported": 422, "unrecognized": 422, "auth_required": 409, "disabled": 409, "unavailable": 503,
          "not_found": 404, "unknown_provider": 404, "provider_error": 424}  # fmt: skip


@contextmanager
def _structured() -> Iterator[None]:
    try:
        yield
    except providers.ProviderProblem as exc:
        raise IntegrationError(exc.message, code=f"integration_{exc.code}", status_code=STATUS.get(exc.code, 424),
                               details={"provider": exc.provider, "reason": exc.code}) from exc  # fmt: skip


def _run[T](fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    with _structured():
        return fn(*args, **kwargs)


class ProviderPatch(Schema):
    enabled: bool


SUBSCRIBABLE_PROVIDERS = ("youtube", "spotify", "jamendo", "internet_archive", "soundcloud")


class LinkIn(Schema):
    url: str = Field(min_length=8, max_length=2000)
    name: str | None = Field(default=None, max_length=200)
    # Only for importing: what to do once matching is done (see services/imports/after_match.py).
    after_match: Literal["match", "find", "download"] = "match"


class HistoryImportIn(Schema):
    provider: Literal["listenbrainz"] = "listenbrainz"
    username: str = Field(min_length=1, max_length=64)


@router.get("/integrations/providers")
def list_providers(db: DB, _: Viewer) -> dict[str, Any]:
    """Every music service Sonara can use, with capabilities, status and health, and the ones it can't."""
    return {"items": providers.overview(db)}


@router.put("/integrations/providers/{provider_id}")
def set_enabled(provider_id: str, body: ProviderPatch, db: DB, user: Admin, ip: ClientIP) -> dict[str, Any]:
    from sonara.providers.catalog import registry
    from sonara.services.settings import IntegrationSettings, get_group, put_group

    if registry.get(provider_id) is None:
        raise NotFound("Unknown integration.")
    cfg = get_group(db, "integrations", IntegrationSettings)
    off = set(cfg.disabled_providers)
    off = off - {provider_id} if body.enabled else off | {provider_id}
    put_group(db, "integrations", cfg.model_copy(update={"disabled_providers": sorted(off)}), actor=user)
    audit.record(db, "integration.enable" if body.enabled else "integration.disable", actor=user, ip_address=ip,
                 details={"provider": provider_id})  # fmt: skip
    return next(p for p in providers.overview(db) if p["id"] == provider_id)


@router.post("/integrations/providers/{provider_id}/check")
def check(provider_id: str, db: DB, _: Admin) -> dict[str, Any]:
    return _run(providers.check, db, provider_id)


@router.get("/integrations/providers/{provider_id}/search")
def search(
    provider_id: str,
    db: DB,
    user: Viewer,
    q: Annotated[str, Query(min_length=1, max_length=200)],
    kind: Annotated[Literal["track", "album", "artist"], Query()] = "track",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    return {"items": _run(providers.search, db, user, provider_id, q, kind, limit)}


@router.post("/integrations/resolve")
def resolve(body: LinkIn, db: DB, user: Importer) -> dict[str, Any]:
    """What a music link contains and how it matches your library (nothing is changed).

    ``subscribable`` says whether the link can also be followed as a subscription (a playlist, channel or feed
    Sonara can check on a schedule), so the page can offer "Subscribe instead"."""
    from sonara.core.errors import ValidationFailed
    from sonara.services import subscriptions

    out = _run(providers.preview, db, user, body.url)
    out["subscribable"] = out.get("provider") == "feeds"
    # Only collections of services a subscription can follow; checked without fetching anything else.
    if out.get("kind") in ("playlist", "artist") and out.get("provider") in SUBSCRIBABLE_PROVIDERS:
        try:
            subscriptions.parse_link(db, user, body.url)
            out["subscribable"] = True
        except ValidationFailed:
            pass
    return out


@router.post("/integrations/import", status_code=status.HTTP_201_CREATED)
def import_link(body: LinkIn, db: DB, user: Importer, ip: ClientIP) -> dict[str, Any]:
    """Import a link as a playlist import (matching, review and apply work as for any import)."""
    from sonara.services.imports import after_match

    batch = _run(providers.import_url, db, user, body.url, body.name)
    after_match.plan(db, batch, user, body.after_match)
    audit.record(db, "imports.link", actor=user, target_type="import_batch", target_id=batch.id, ip_address=ip,
                 details={"source": batch.source_type})  # fmt: skip
    return {"batch_id": batch.id, "name": batch.name, "source_type": batch.source_type, "total": batch.total}


@router.get("/tracks/{track_id}/identifiers")
def identifiers(track_id: uuid.UUID, db: DB, _: Viewer) -> dict[str, Any]:
    """The recording's identity across services: ISRC, MusicBrainz id, fingerprint and service ids."""
    return providers.identifiers(db, track_id)


@router.post("/me/history/import", status_code=status.HTTP_202_ACCEPTED,
             dependencies=[Depends(no_demo("migration"))])  # fmt: skip
def import_history(body: HistoryImportIn, db: DB, user: Migrator) -> dict[str, Any]:
    """Import your public ListenBrainz listens: a personal Sonara Migration job, approved by this request (Phase 38).
    An import already under way is returned instead of starting another."""
    return _run(providers.start_history_import, db, user, body.provider, body.username)


@router.get("/me/history/import")
def history_import_status(db: DB, user: Listener) -> dict[str, Any]:
    return {"status": providers.history_status(db, user.id)}


class ImportedHistoryIn(Schema):
    statistics: bool | None = None
    rewind: bool | None = None
    recommendations: bool | None = None
    timemachine: bool | None = None
    excluded_source_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)


@router.get("/me/history/imported")
def imported_history_preferences(db: DB, user: Listener) -> dict[str, Any]:
    """What imported listening history counts for (statistics, Rewind, recommendations, Time Machine, sources left
    out), with the sources you imported history from."""
    from sonara.services import imported_history

    return imported_history.overview(db, user)


@router.put("/me/history/imported")
def imported_history_update(body: ImportedHistoryIn, db: DB, user: Listener) -> dict[str, Any]:
    """Change what imported listening history counts for (fields left out keep their value)."""
    from sonara.services import imported_history

    imported_history.save(db, user, body.model_dump(exclude_none=True, mode="json"))
    return imported_history.overview(db, user)
