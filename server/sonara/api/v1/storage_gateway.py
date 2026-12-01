"""Calls from a location's cloud gateway (Phase 34): ``/api/v1/storage/gateway/{location id}/{usage|reserve}``.

No sign-in: an HMAC of the body with the location's gateway secret authenticates the Worker
(``X-Sonara-Gateway-Timestamp``, ``X-Sonara-Gateway-Signature``). See :mod:`sonara.services.storage.gateway`.
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from sonara.core.net import client_ip
from sonara.services.storage import gateway

router = APIRouter(prefix="/storage/gateway", tags=["storage"])


@router.post("/{location_id}/{kind}")
async def gateway_callback(
    location_id: uuid.UUID, kind: Literal["usage", "reserve"], request: Request
) -> JSONResponse:
    """``usage``: a batch of what the gateway sent (``{id, entries: [...]}``); ``reserve``: a budget top-up for a
    playback token (``{id, token, nbytes, open_ended}``). Each ``id`` is processed once. Body up to 1 MB."""
    from starlette.concurrency import run_in_threadpool

    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > gateway.MAX_BODY_BYTES:
        raise gateway.PayloadTooLarge("A gateway call can be at most 1 MB.")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > gateway.MAX_BODY_BYTES:
            raise gateway.PayloadTooLarge("A gateway call can be at most 1 MB.")
    result = await run_in_threadpool(
        _receive,
        location_id,
        kind,
        request.headers.get("x-sonara-gateway-timestamp"),
        request.headers.get("x-sonara-gateway-signature"),
        bytes(body),
        client_ip(request),
    )
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def _receive(
    location_id: uuid.UUID,
    kind: Literal["usage", "reserve"],
    timestamp: str | None,
    signature: str | None,
    body: bytes,
    ip: str | None,
) -> dict[str, object]:
    from sonara.db.session import session_scope

    with session_scope() as db:
        return gateway.receive(db, location_id, kind, timestamp=timestamp, signature=signature, body=body,
                               ip_address=ip)  # fmt: skip
