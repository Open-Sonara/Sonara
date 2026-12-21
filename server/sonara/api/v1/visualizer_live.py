"""Sonara Visualizer (Phase 44), what is connected now (``/visualizer/sessions``) and pages for streaming software
(``/visualizer/overlays``). Builder S3. Who may call, limits and sizes: ``api/visualizer_common.py``. What goes over the wire:
``api/visualizer_ws.py``; what an overlay's page loads: ``visualizer_public.py``.

Everything here is about the person who asks: an administrator sees and ends nobody else's screens.
"""

from __future__ import annotations

import uuid

from fastapi import Response
from sqlalchemy.orm import Session

from sonara.api.deps import DB, ClientIP, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizPerson,
    VizReader,
    VizUser,
    limit_writes,
    visualizer_router,
)
from sonara.core.errors import NotFound
from sonara.models import User, WidgetToken
from sonara.schemas.visualizer_live import (
    DisplayPatch,
    EndedOut,
    OverlayIn,
    OverlayListOut,
    OverlayOut,
    OverlayPatch,
    ReportIn,
    SessionsOut,
)
from sonara.services.visualizer import live, overlays, presets
from sonara.services.visualizer.live import messages, reports, sessions

router = visualizer_router()


# --- players and what follows them ----------------------------------------------------------------------------------------


@router.get("/sessions")
def visualizer_sessions(user: VizReader) -> SessionsOut:
    """The person's players, and the displays, overlays and programs that follow them now."""
    return SessionsOut.model_validate(sessions.overview(live.hub, user.id))


@router.post("/sessions/report", status_code=204)
def visualizer_session_report(body: ReportIn, user: VizUser, limiter: Limiter) -> Response:
    """What became of the picture on one of the person's devices, for a page without a socket: opened, closed, another preset,
    or that it couldn't be drawn. In codes: never text."""
    limit_writes(limiter, user)
    report = messages.report(body.model_dump(exclude={"device_id", "client"}))
    if not reports.take(user.id, body.device_id, body.client, report):
        raise NotFound("Device not found.")
    return Response(status_code=204)


@router.delete("/sessions")
def visualizer_sessions_end(user: VizPerson, limiter: Limiter) -> EndedOut:
    """End everything that follows one of the person's players."""
    limit_writes(limiter, user)
    return EndedOut(ended=live.hub.cut(user.id))


@router.patch("/sessions/{session_id}", status_code=204)
def visualizer_session_update(session_id: uuid.UUID, body: DisplayPatch, db: DB, user: VizEditor, limiter: Limiter) -> Response:  # fmt: skip
    """Tell a display something from afar: its name, whom it follows, which preset it draws, how bright, or to load again."""
    limit_writes(limiter, user)
    display = sessions.find(live.hub, user.id, session_id, role=messages.DISPLAY)
    changes = body.model_dump(include=body.model_fields_set)
    if changes.get("preset_ref") is not None:
        changes["preset_ref"] = presets.readable(db, user, changes["preset_ref"], field="preset_ref").ref
    sessions.tell(live.hub, user.id, display, changes)
    return Response(status_code=204)


@router.delete("/sessions/{session_id}", status_code=204)
def visualizer_session_end(session_id: uuid.UUID, user: VizPerson, limiter: Limiter) -> Response:
    """End one display, overlay or program. It stays away until somebody connects it again."""
    limit_writes(limiter, user)
    if not live.hub.cut(user.id, session_id):
        raise NotFound(sessions.UNKNOWN)
    return Response(status_code=204)


# --- overlays ---------------------------------------------------------------------------------------------------------------


def _out(db: Session, user: User, row: WidgetToken, connected: int | None = None) -> OverlayOut:
    if connected is None:
        connected = _connected(user).get(str(row.id), 0)
    return OverlayOut.model_validate({**overlays.out(db, user, row), "connected": connected})


def _connected(user: User) -> dict[str, int]:
    found: dict[str, int] = {}
    for info in live.hub.displays(user.id):
        if info.role == messages.OVERLAY and info.credential is not None:
            found[info.credential] = found.get(info.credential, 0) + 1
    return found


@router.get("/overlays")
def visualizer_overlays(db: DB, user: VizPerson) -> OverlayListOut:
    """The person's overlays with their addresses, the newest first; also while the Visualizer is off, so they can be deleted."""
    shown = _connected(user)
    items = [_out(db, user, row, shown.get(str(row.id), 0)) for row in overlays.listing(db, user)]
    return OverlayListOut(items=items, limit=overlays.MAX_OVERLAYS)


@router.post("/overlays", status_code=201)
def visualizer_overlay_create(body: OverlayIn, db: DB, user: VizEditor, limiter: Limiter, ip: ClientIP) -> OverlayOut:  # fmt: skip
    """A new overlay with an address of its own."""
    limit_writes(limiter, user)
    return _out(db, user, overlays.create(db, user, name=body.name, options=body.options, ip=ip), 0)


@router.get("/overlays/{overlay_id}")
def visualizer_overlay(overlay_id: uuid.UUID, db: DB, user: VizPerson) -> OverlayOut:
    return _out(db, user, overlays.get(db, user, overlay_id))


@router.patch("/overlays/{overlay_id}")
def visualizer_overlay_update(
    overlay_id: uuid.UUID, body: OverlayPatch, db: DB, user: VizEditor, limiter: Limiter, ip: ClientIP
) -> OverlayOut:
    """Another name or other options. Pages that show it load it again by themselves."""
    limit_writes(limiter, user)
    return _out(db, user, overlays.update_overlay(db, user, overlay_id, name=body.name, options=body.options, ip=ip))  # fmt: skip


@router.post("/overlays/{overlay_id}/rotate")
def visualizer_overlay_rotate(overlay_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter, ip: ClientIP) -> OverlayOut:  # fmt: skip
    """A new address. The old one stops at once, also where it's open."""
    limit_writes(limiter, user)
    return _out(db, user, overlays.rotate(db, user, overlay_id, ip=ip), 0)


@router.delete("/overlays/{overlay_id}", status_code=204)
def visualizer_overlay_delete(overlay_id: uuid.UUID, db: DB, user: VizPerson, limiter: Limiter, ip: ClientIP) -> Response:  # fmt: skip
    """Delete it. Pages that show it go blank at once."""
    limit_writes(limiter, user)
    overlays.revoke(db, user, overlay_id, ip=ip)
    return Response(status_code=204)
