"""Sonara Time Machine (Phase 41) routes owned by BE (eras): listening eras (``/timemachine/eras``: list, analyze,
accept, rename, edit, merge, split, hide, delete, create), taste evolution (``/timemachine/compare``) and nostalgia
recommendations (``/timemachine/recommendations``).

Registered in ``api/v1/__init__.py`` (Phase 41 block); routes use ``api/timemachine_common.py`` (``TMUser``,
``timemachine_router``, ``accepted``, ``scope``, ``period``). One's own eras only: another person's era answers 404.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import Query, Response

from sonara.api.deps import DB
from sonara.api.timemachine_common import (
    TMUser,
    accepted,
    job_out,
    obj,
    period,
    scope,
    timemachine_router,
)
from sonara.core.errors import NotFound
from sonara.schemas.timemachine import TimeMachineJobAccepted
from sonara.schemas.timemachine_eras import CompareIn, EraCreateIn, EraMergeIn, EraSplitIn, EraUpdateIn
from sonara.services.timemachine import compare, eras, jobs, preferences, recommend
from sonara.services.timemachine.periods import Period

router = timemachine_router()

EraStatus = Literal["proposed", "accepted", "hidden"]


# --- listening eras -------------------------------------------------------------------------------------------------


@router.get("/eras")
def timemachine_eras(db: DB, user: TMUser,
                     status: Annotated[list[EraStatus] | None, Query()] = None) -> dict[str, Any]:  # fmt: skip
    """Your listening eras (proposed and accepted by default; ``status`` to choose), oldest first, with how many
    there are per status, the latest analysis (``stale`` once your history changed since) and the analysis job
    running now."""
    sc = scope(db, user)
    found = eras.list_eras(db, user, statuses=status or eras.VISIBLE)
    analysis = eras.latest_analysis(db, user)
    job = jobs.active(db, eras.job_key(user.id))
    return obj({"items": [eras.era_out(e) for e in found], "counts": eras.counts(db, user),
                "window": preferences.get(db, user).era_window,
                "analysis": eras.analysis_out(analysis, data_version=sc.data_version) if analysis else None,
                "job": job_out(job) if job is not None else None})  # fmt: skip


@router.post("/eras/analyze", status_code=202)
def timemachine_eras_analyze(db: DB, user: TMUser) -> TimeMachineJobAccepted:
    """Analyse your listening history for listening eras (the ``eras`` job; one at a time). Eras you accepted,
    edited, hid or created are kept; untouched proposals are replaced."""
    return accepted(eras.analyze(db, user, actor_id=user.id))


@router.get("/eras/analysis")
def timemachine_eras_analysis(db: DB, user: TMUser) -> dict[str, Any]:
    """The latest analysis with every window's features and change score, and how windows were grouped."""
    analysis = eras.latest_analysis(db, user)
    if analysis is None:
        raise NotFound("No listening-era analysis yet. Analyse your history first.")
    return obj(eras.analysis_out(analysis, data_version=scope(db, user).data_version, full=True))


@router.post("/eras", status_code=201)
def timemachine_era_create(body: EraCreateIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Name a listening era yourself (accepted; its signals are measured over its days)."""
    era = eras.create(db, user, title=body.title, start_day=body.start_day, end_day=body.end_day,
                      description=body.description)  # fmt: skip
    return obj(eras.era_out(era))


@router.post("/eras/merge")
def timemachine_eras_merge(body: EraMergeIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Merge 2 to 20 of your eras into the earliest one (it spans them all; the others are deleted)."""
    return obj(eras.era_out(eras.merge(db, user, body.ids, title=body.title)))


@router.get("/eras/{era_id}")
def timemachine_era(era_id: uuid.UUID, db: DB, user: TMUser) -> dict[str, Any]:
    """One era with its signals, its period and statistics (top recordings, artists, albums, genres)."""
    return obj(eras.detail(db, user, eras.get_era(db, user, era_id)))


@router.patch("/eras/{era_id}")
def timemachine_era_update(era_id: uuid.UUID, body: EraUpdateIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Accept, hide, rename, describe or re-date an era (only the fields sent change; ``description`` null clears
    it)."""
    return obj(eras.era_out(eras.update(db, user, era_id, body.model_dump(exclude_unset=True))))


@router.delete("/eras/{era_id}", status_code=204)
def timemachine_era_delete(era_id: uuid.UUID, db: DB, user: TMUser) -> Response:
    """Delete an era (a later analysis may propose a detected one again: hide it to keep it away)."""
    eras.delete(db, user, era_id)
    return Response(status_code=204)


@router.post("/eras/{era_id}/split")
def timemachine_era_split(era_id: uuid.UUID, body: EraSplitIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Split an era: ``day`` starts the second part. Both parts are accepted; titles default to measured ones."""
    parts = eras.split(
        db, user, era_id, body.day, title_before=body.title_before, title_after=body.title_after
    )
    return obj({"items": [eras.era_out(e) for e in parts]})


# --- taste evolution ------------------------------------------------------------------------------------------------


def _period(db: Any, user: Any, sc: Any, spec: str) -> Period:
    return compare.now_period(sc) if spec.strip() == "now" else period(db, sc, spec)


@router.post("/compare")
def timemachine_compare(body: CompareIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Compare 2 to 6 periods (years, ranges, eras, chapters, ``now`` = the last 12 months) on the dimensions you
    choose: values per covered day and as shares, each period's coverage, measured/estimated differences and
    inferred trends. Cached until your history changes."""
    sc = scope(db, user)
    chosen = [_period(db, user, sc, spec) for spec in body.periods]
    return obj(compare.compare(db, user, chosen, body.dimensions, top=body.top))


# --- nostalgia recommendations --------------------------------------------------------------------------------------


@router.get("/recommendations")
def timemachine_recommendations(
    db: DB, user: TMUser, period_spec: Annotated[str, Query(alias="period", min_length=1, max_length=400)],
    mode: Annotated[Literal["authentic", "historical_library", "era_discovery", "then_and_now", "extended"],
                    Query()] = "authentic",
    limit: Annotated[int, Query(ge=1, le=recommend.MAX_LIMIT)] = 50,
) -> dict[str, Any]:  # fmt: skip
    """Music for a period: ``authentic`` (only what you played then), ``historical_library`` (what was in your
    library then, approximate), ``era_discovery`` (released by then, not played by then), ``then_and_now`` (what its
    artists released after it) or ``extended`` (versions, covers, related artists). Everything but ``authentic`` is a
    suggestion with its reason."""
    from sonara.services.insights.discovery import offers

    sc = scope(db, user)
    found = recommend.recommendations(db, user, _period(db, user, sc, period_spec), mode, limit=limit)
    if not found["verified"]:  # what they played then is a memory, not a recommendation
        offers.record(db, user, "time_machine", [
            offers.Offer(i["key"], mode, mode) for i in found["items"]
            if i["key"][:2] in ("t:", "x:") and "played" not in (i["evidence"].get("kinds") or ())
        ])  # fmt: skip
    return obj(found)
