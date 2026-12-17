"""Sonara Blend (Phase 42), taste and compatibility (builder BT): ``GET /blends/taste`` (my own profile in words and numbers),
``POST /blends/taste/rebuild``, ``POST /blends/taste/export``, ``GET /blends/{id}/compatibility`` and
``GET /blends/{id}/analysis``. Other people's taste is only ever shown as ``compatibility`` and ``analysis`` allow
(``services/blend/taste``).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import Response

from sonara.api.blend_common import (
    BlendUser,
    WithNames,
    accepted,
    blends_router,
    refuse_demo,
)
from sonara.api.deps import DB, Limiter
from sonara.core.ratelimit import Limit as RateLimit
from sonara.core.timeutil import utcnow
from sonara.schemas.blend import BlendJobAccepted
from sonara.schemas.blend_taste import TasteExportIn
from sonara.services import audit
from sonara.services.blend import access, naming
from sonara.services.blend.taste import analysis, compatibility, exchange, mine, profile

router = blends_router()


# --- my own taste ---------------------------------------------------------------------------------------------------


@router.get("/taste")
def taste_mine(db: DB, user: BlendUser) -> dict[str, Any]:
    """What Sonara knows about your music: the last 45 days beside everything before. Only you can see this; what a Blend
    gets of it is decided by your choices there."""
    return mine.out(db, user)


@router.post("/taste/rebuild", status_code=202, response_model=BlendJobAccepted)
def taste_rebuild(db: DB, user: BlendUser, limiter: Limiter) -> BlendJobAccepted:
    """Build your profile again now (6 an hour). It's kept current by itself; this is for seeing a change at once."""
    limiter.consume(RateLimit(f"blend-taste-rebuild:{user.id}", 6, 3600))
    return accepted(profile.rebuild_own(db, user), user)


@router.post("/taste/export")
def taste_export(body: TasteExportIn, db: DB, user: BlendUser, limiter: Limiter) -> Response:
    """Download your taste as a ``sonara-taste-profile`` document, for a guest link on another Sonara server. It holds
    names and weights, never plays, dates or files."""
    refuse_demo(user)
    limiter.consume(RateLimit(f"blend-taste-export:{user.id}", 20, 3600))
    document = exchange.export(db, user, body.include.sharing(), days=body.days)
    audit.record(db, "blend.taste_export", actor=user, target_type="user", target_id=user.id,
                 details={"include": [k for k, v in body.include.model_dump().items() if v], "days": body.days})  # fmt: skip
    name = f"sonara-taste-{utcnow().date().isoformat()}.json"
    return Response(
        json.dumps(document, ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


# --- in a Blend -----------------------------------------------------------------------------------------------------


@router.get("/{blend_id}/compatibility")
def blend_compatibility(blend_id: uuid.UUID, db: DB, user: BlendUser, names: WithNames) -> dict[str, Any]:
    """How similar the participants' music is: the Blend's score, each category with what it rests on, and the pairs you may
    see. It's about music, and only about people who allow it."""
    blend = access.get_blend(db, user, blend_id)[0]
    return compatibility.out(db, blend, user, people=naming.people(db, blend, user, names=names))


@router.get("/{blend_id}/analysis")
def blend_analysis(blend_id: uuid.UUID, db: DB, user: BlendUser, names: WithNames) -> dict[str, Any]:
    """What the participants' tastes have in common, what one knows and others don't, what connects them and where they
    differ."""
    blend = access.get_blend(db, user, blend_id)[0]
    return analysis.shared(db, blend, user, people=naming.people(db, blend, user, names=names))
