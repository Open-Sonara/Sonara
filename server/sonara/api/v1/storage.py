"""Sonara Storage (Phase 31): providers, credentials and locations (``/api/v1/storage``).

Everything needs ``storage.manage`` except ``GET /storage/media-origins`` (any signed-in user) and
``POST /storage/locations/{id}/events`` (no sign-in: the secret token in its address authenticates the provider).
Changes are refused to demo guests. Validation errors on these routes never repeat what was sent (credentials may be in the body).
Cache, jobs and reports routes live in ``storage_cache.py``, ``storage_jobs.py`` and ``storage_reports.py``.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse

from sonara.api.deps import DB, ClientIP, CurrentUser, no_demo, require
from sonara.core.net import client_ip
from sonara.models import User
from sonara.schemas.common import Items
from sonara.schemas.storage import (
    BrowseOut,
    BucketOut,
    CorsIn,
    CorsOut,
    CredentialIn,
    CredentialOut,
    DirectCheckOut,
    EventsUrlOut,
    HealthRecordOut,
    LocationIn,
    LocationOut,
    LocationPatch,
    OriginsOut,
    ProviderIn,
    ProviderOut,
    ProviderPatch,
    Purpose,
    TestReportOut,
    UnsavedTestIn,
    credential_input,
)
from sonara.services.storage import (
    credentials,
    events_intake,
    flavors,
    gateway,
    health,
    locations,
    media,
    metering,
)

router = APIRouter(prefix="/storage", tags=["storage"])
Manager = Annotated[User, Depends(require("storage.manage"))]
NO_DEMO = [Depends(no_demo("outbound"))]


# --- flavors ------------------------------------------------------------------------------------------------------


@router.get("/flavors")
def list_flavors(db: DB, _: Manager) -> dict[str, list[dict[str, object]]]:
    """Every provider flavor, with what each delivery method can enforce on it (``enforcement``, Phase 34)."""
    return {
        "items": [
            {
                **f.to_dict(),
                "enforcement": metering.flavor_capabilities(
                    f.kind, "presigned_urls" in {c.value for c in f.capabilities}
                ),
            }
            for f in flavors.listing(db)
        ]
    }


# --- providers ----------------------------------------------------------------------------------------------------


@router.get("/providers", response_model=Items[ProviderOut])
def list_providers(db: DB, _: Manager) -> Items[ProviderOut]:
    counts = locations.location_counts(db)
    return Items(
        items=[ProviderOut.of(db, p, locations=counts.get(p.id, 0)) for p in locations.list_providers(db)]
    )


@router.post(
    "/providers", response_model=ProviderOut, status_code=status.HTTP_201_CREATED, dependencies=NO_DEMO
)
def create_provider(body: ProviderIn, db: DB, user: Manager, ip: ClientIP) -> ProviderOut:
    data = body.model_dump(exclude={"credential"})
    provider = locations.create_provider(
        db, data, credential_input(body.credential), actor=user, ip_address=ip
    )
    db.refresh(provider)
    return ProviderOut.of(db, provider, locations=0)


@router.get("/providers/{provider_id}", response_model=ProviderOut)
def get_provider(provider_id: uuid.UUID, db: DB, _: Manager) -> ProviderOut:
    return ProviderOut.of(db, locations.get_provider(db, provider_id))


@router.patch("/providers/{provider_id}", response_model=ProviderOut, dependencies=NO_DEMO)
def update_provider(
    provider_id: uuid.UUID, body: ProviderPatch, db: DB, user: Manager, ip: ClientIP
) -> ProviderOut:
    provider = locations.get_provider(db, provider_id)
    changes = {k: getattr(body, k) for k in body.model_fields_set}
    locations.update_provider(db, provider, changes, actor=user, ip_address=ip)
    db.refresh(provider)
    return ProviderOut.of(db, provider)


@router.delete("/providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=NO_DEMO)
def delete_provider(provider_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> Response:
    locations.delete_provider(db, locations.get_provider(db, provider_id), actor=user, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/providers/{provider_id}/credentials", response_model=CredentialOut,
             status_code=status.HTTP_201_CREATED, dependencies=NO_DEMO)  # fmt: skip
def add_credential(
    provider_id: uuid.UUID, body: CredentialIn, db: DB, user: Manager, ip: ClientIP
) -> CredentialOut:
    provider = locations.get_provider(db, provider_id)
    cred = locations.add_credential(db, provider, credential_input(body), actor=user, ip_address=ip)
    db.refresh(cred)
    return CredentialOut.of(cred)


@router.post("/providers/{provider_id}/credentials/{credential_id}/test", response_model=TestReportOut,
             dependencies=NO_DEMO)  # fmt: skip
def check_credential(
    provider_id: uuid.UUID, credential_id: uuid.UUID, db: DB, user: Manager
) -> TestReportOut:
    provider = locations.get_provider(db, provider_id)
    report = locations.test_credential(db, provider, credentials.get(db, provider, credential_id), actor=user)
    return TestReportOut.model_validate(report.to_dict())


@router.post("/providers/{provider_id}/credentials/{credential_id}/activate", response_model=ProviderOut,
             dependencies=NO_DEMO)  # fmt: skip
def activate_credential(
    provider_id: uuid.UUID, credential_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP
) -> ProviderOut:
    provider = locations.get_provider(db, provider_id)
    credentials.activate(
        db, provider, credentials.get(db, provider, credential_id), actor=user, ip_address=ip
    )
    db.refresh(provider)
    return ProviderOut.of(db, provider)


@router.delete("/providers/{provider_id}/credentials/{credential_id}", status_code=status.HTTP_204_NO_CONTENT,
               dependencies=NO_DEMO)  # fmt: skip
def delete_credential(
    provider_id: uuid.UUID, credential_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP
) -> Response:
    provider = locations.get_provider(db, provider_id)
    credentials.delete(db, provider, credentials.get(db, provider, credential_id), actor=user, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/providers/{provider_id}/buckets", response_model=Items[BucketOut])
def list_buckets(provider_id: uuid.UUID, db: DB, _: Manager) -> Items[BucketOut]:
    buckets = locations.list_buckets(db, locations.get_provider(db, provider_id))
    return Items(items=[BucketOut.model_validate(b) for b in buckets])


# --- locations ----------------------------------------------------------------------------------------------------


@router.get("/locations", response_model=Items[LocationOut])
def list_locations(db: DB, _: Manager, purpose: Purpose | None = None) -> Items[LocationOut]:
    roots = locations.library_roots_by_location(db)
    return Items(items=[LocationOut.of(db, loc, root=roots.get(loc.id))
                        for loc in locations.list_locations(db, purpose=purpose)])  # fmt: skip


@router.post(
    "/locations", response_model=LocationOut, status_code=status.HTTP_201_CREATED, dependencies=NO_DEMO
)
def create_location(body: LocationIn, db: DB, user: Manager, ip: ClientIP) -> LocationOut:
    data = {**body.changes(), "provider_id": body.provider_id, "name": body.name}
    location = locations.create_location(db, data, actor=user, ip_address=ip)
    db.refresh(location)
    return LocationOut.of(db, location, root=None)


@router.post("/test", response_model=TestReportOut, dependencies=NO_DEMO)
def check_unsaved(body: UnsavedTestIn, db: DB, _: Manager) -> TestReportOut:
    report = locations.test_unsaved(db, body.provider.model_dump(exclude={"credential"}),
                                    credential_input(body.provider.credential), body.location.changes())  # fmt: skip
    return TestReportOut.model_validate(report.to_dict())


@router.get("/locations/{location_id}", response_model=LocationOut)
def get_location(location_id: uuid.UUID, db: DB, _: Manager) -> LocationOut:
    return LocationOut.of(db, locations.get_location(db, location_id))


@router.patch("/locations/{location_id}", response_model=LocationOut, dependencies=NO_DEMO)
def update_location(
    location_id: uuid.UUID, body: LocationPatch, db: DB, user: Manager, ip: ClientIP
) -> LocationOut:
    location = locations.get_location(db, location_id)
    locations.update_location(db, location, body.changes(), actor=user, ip_address=ip)
    db.refresh(location)
    return LocationOut.of(db, location)


@router.delete("/locations/{location_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=NO_DEMO)
def delete_location(location_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> Response:
    locations.delete_location(db, locations.get_location(db, location_id), actor=user, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/locations/{location_id}/test", response_model=TestReportOut, dependencies=NO_DEMO)
def check_location(location_id: uuid.UUID, db: DB, user: Manager) -> TestReportOut:
    report = locations.test_location(db, locations.get_location(db, location_id), actor=user)
    return TestReportOut.model_validate(report.to_dict())


@router.post("/locations/{location_id}/enable", response_model=LocationOut, dependencies=NO_DEMO)
def enable_location(location_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> LocationOut:
    location = locations.enable(db, locations.get_location(db, location_id), actor=user, ip_address=ip)
    db.refresh(location)
    return LocationOut.of(db, location)


@router.post("/locations/{location_id}/disable", response_model=LocationOut, dependencies=NO_DEMO)
def disable_location(location_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> LocationOut:
    location = locations.disable(db, locations.get_location(db, location_id), actor=user, ip_address=ip)
    db.refresh(location)
    return LocationOut.of(db, location)


@router.get("/locations/{location_id}/health", response_model=Items[HealthRecordOut])
def location_health(
    location_id: uuid.UUID, db: DB, _: Manager, days: Annotated[int, Query(ge=1, le=30)] = 7
) -> Items[HealthRecordOut]:
    location = locations.get_location(db, location_id)
    return Items(items=[HealthRecordOut.model_validate(r, from_attributes=True)
                        for r in health.history(db, location.id, days=days)])  # fmt: skip


@router.post("/locations/{location_id}/usage/refresh", response_model=LocationOut, dependencies=NO_DEMO)
def refresh_usage(location_id: uuid.UUID, db: DB, _: Manager) -> LocationOut:
    location = locations.refresh_usage(db, locations.get_location(db, location_id))
    db.refresh(location)
    return LocationOut.of(db, location)


@router.get("/locations/{location_id}/browse", response_model=BrowseOut)
def browse_location(
    location_id: uuid.UUID,
    db: DB,
    _: Manager,
    prefix: Annotated[str, Query(max_length=1024)] = "",
    cursor: Annotated[str | None, Query(max_length=2048)] = None,
) -> BrowseOut:
    page = locations.browse(db, locations.get_location(db, location_id), prefix=prefix, cursor=cursor)
    return BrowseOut.model_validate(page)


@router.post("/locations/{location_id}/events-token", response_model=EventsUrlOut, dependencies=NO_DEMO)
def rotate_events_token(location_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> EventsUrlOut:
    url = locations.rotate_events_token(
        db, locations.get_location(db, location_id), actor=user, ip_address=ip
    )
    return EventsUrlOut(url=url)


@router.post("/locations/{location_id}/cors", response_model=CorsOut, dependencies=NO_DEMO)
def configure_cors(
    location_id: uuid.UUID, request: Request, db: DB, user: Manager, ip: ClientIP, body: CorsIn | None = None
) -> CorsOut:
    """Allow GET and HEAD on the bucket from ``body.origins`` (default: this page's address) and SONARA_PUBLIC_URL."""
    ok, detail = locations.configure_cors(
        db,
        locations.get_location(db, location_id),
        actor=user,
        origins=body.origins if body else None,
        request_origin=request.headers.get("origin"),
        ip_address=ip,
    )
    return CorsOut(ok=ok, detail=detail)


@router.get("/media-origins", response_model=OriginsOut)
def media_origins(db: DB, _: CurrentUser) -> OriginsOut:
    """The origins direct streaming sends browsers to (any signed-in user): the web server adds them to the page's
    Content Security Policy."""
    return OriginsOut(origins=locations.media_origins(db))


@router.post("/locations/{location_id}/direct-check", response_model=DirectCheckOut, dependencies=NO_DEMO)
def direct_check(location_id: uuid.UUID, db: DB, _: Manager) -> DirectCheckOut:
    """A temporary link to a short silent WAV on the location, for the browser to try direct playback."""
    link = media.direct_check(db, locations.get_location(db, location_id))
    return DirectCheckOut(url=link.url, expires_at=link.expires_at)


@router.post("/locations/{location_id}/gateway-check", response_model=DirectCheckOut, dependencies=NO_DEMO)
def gateway_check(location_id: uuid.UUID, db: DB, user: Manager) -> DirectCheckOut:
    """The cloud gateway's address for a short silent WAV on the location, for the browser to try playback through
    the gateway (Phase 34)."""
    url, expires_at = gateway.check_link(db, locations.get_location(db, location_id), user=user)
    return DirectCheckOut(url=url, expires_at=expires_at)


# --- provider event notifications (no sign-in: the secret token in the address authenticates) -------------------


@router.post("/locations/{location_id}/events")
async def receive_events(
    location_id: uuid.UUID,
    request: Request,
    token: Annotated[str | None, Query(max_length=200)] = None,
) -> JSONResponse:
    """Bucket notifications (S3 event JSON or an SNS envelope) for a location's library. Body up to 1 MB."""
    from starlette.concurrency import run_in_threadpool

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > events_intake.MAX_BODY_BYTES:
        raise events_intake.PayloadTooLarge("An event notification can be at most 1 MB.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > events_intake.MAX_BODY_BYTES:
            raise events_intake.PayloadTooLarge("An event notification can be at most 1 MB.")
    result = await run_in_threadpool(_receive_events, location_id, token, bytes(body), client_ip(request))
    return JSONResponse(result)


def _receive_events(
    location_id: uuid.UUID, token: str | None, body: bytes, ip: str | None
) -> dict[str, object]:
    from sonara.db.session import session_scope

    with session_scope() as db:
        return events_intake.receive(db, location_id, token, body, ip_address=ip)
