"""Sonara Time Machine (Phase 41) routes owned by BM (mixes): On This Day (``/timemachine/on-this-day``), historical
soundtracks (``/timemachine/mixes``: generate, snapshots, regenerate, save as playlist, dynamic playlists), the
official presets (``/timemachine/presets``), reconstructed sessions (``/timemachine/sessions``) and approved
substitutions (``/timemachine/substitutions``).

Every route needs ``library.stream`` and Time Machine on (``TMUser``) and answers about the caller's own data only
(another person's ids are 404). Routes that make a playlist also need ``playlists.create``.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import Body, Query, Response
from fastapi.responses import JSONResponse

from sonara.api.deps import DB
from sonara.api.timemachine_common import (
    DEFAULT,
    Cursor,
    Limit,
    TMUser,
    accepted,
    next_time_cursor,
    obj,
    scope,
    time_cursor,
    timemachine_router,
)
from sonara.core.errors import BadRequest, Forbidden, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import TimeMachineJob, TimeMachineMixSnapshot, User
from sonara.schemas.timemachine_mixes import (
    MixRegenerateIn,
    MixSaveIn,
    MixUpdateIn,
    OnThisDaySaveIn,
    PresetCreateIn,
    SubstitutionIn,
)
from sonara.services import audit
from sonara.services.timemachine import identity, mixes, on_this_day, preferences, presets, sessions

router = timemachine_router()

MAX_ITEMS = 2000


def _can_make_playlists(user: User) -> None:
    if not user.has_permission("playlists.create"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["playlists.create"]})


def _generated(db: DB, user: User, result: TimeMachineMixSnapshot | TimeMachineJob) -> Any:
    """201 with the mix and its new snapshot, or 202 with the job generating it."""
    if isinstance(result, TimeMachineJob):
        return JSONResponse(status_code=202, content=obj(accepted(result)))
    return JSONResponse(status_code=201, content=obj(mixes.detail(db, user, result.mix_id, result)))


# --- On This Day ----------------------------------------------------------------------------------------------------


@router.get("/on-this-day")
def timemachine_on_this_day(
    db: DB,
    user: TMUser,
    day: date | None = Query(default=None, alias="date"),
    window: int | None = Query(default=None, ge=0, le=7),
) -> dict[str, Any]:
    """What you played on a date (default today, in your time zone) in earlier years, newest year first: exact-date
    recordings, then nearby ones within ``window`` days (default your preference), albums and artists first known
    that day, sessions, your playlists created or changed and favorites added that day. Years without any are left
    out."""
    sc = scope(db, user)
    if day is not None and day > sc.today:
        raise ValidationFailed({"date": ["a date up to today"]})
    return obj(on_this_day.collect(db, user, sc, day, window=window))


@router.post("/on-this-day/save", status_code=201)
def timemachine_on_this_day_save(body: OnThisDaySaveIn, db: DB, user: TMUser) -> Any:
    """Keep On This Day as a stable soundtrack (strategy ``on_this_day``, its date fixed) and, with
    ``save_playlist``, as a new playlist."""
    if body.save_playlist:
        _can_make_playlists(user)
    sc = scope(db, user)
    day = body.date or sc.today
    if day > sc.today:
        raise ValidationFailed({"date": ["a date up to today"]})
    config: dict[str, Any] = {"strategy": "on_this_day", "day": day.isoformat(), "include_nearby": body.include_nearby,
                              "max_tracks": body.max_tracks, "window": body.window}  # fmt: skip
    if body.name:
        config["name"] = body.name
    snap = mixes.generate(db, user, config, origin="on_this_day", inline=True)
    assert isinstance(snap, TimeMachineMixSnapshot)
    out = mixes.detail(db, user, snap.mix_id, snap)
    out["playlist"] = (
        mixes.save_playlist(db, user, snap.id, name=body.playlist_name) if body.save_playlist else None
    )
    return obj(out)


# --- soundtracks ----------------------------------------------------------------------------------------------------


@router.post("/mixes/generate", status_code=201, responses={202: {"description": "Generating in a job"}})
def timemachine_mix_generate(
    db: DB,
    user: TMUser,
    body: dict[str, Any] = Body(
        ..., description="The soundtrack's configuration (strategy, periods, max_tracks…)"
    ),
) -> Any:
    """Make a new soundtrack and generate its first snapshot: 201 with the mix and the snapshot's items, or 202 with
    the ``mix`` job when the work is large (its result names the snapshot; ``timemachine.mix.ready`` follows)."""
    return _generated(db, user, mixes.generate(db, user, body))


@router.get("/mixes")
def timemachine_mixes(
    db: DB,
    user: TMUser,
    origin: str | None = Query(default=None, max_length=16),
    preset: str | None = Query(default=None, max_length=40),
    dynamic: bool | None = None,
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """Your soundtracks, newest first, each with its latest snapshot (without items)."""
    found = mixes.list_mixes(db, user, origin=origin, preset=preset, dynamic=dynamic, limit=limit,
                             after=time_cursor(cursor))  # fmt: skip
    return obj(
        {"items": [out for _, out in found], "next_cursor": next_time_cursor([m for m, _ in found], limit)}
    )


@router.get("/mixes/{mix_id}")
def timemachine_mix(
    mix_id: uuid.UUID,
    db: DB,
    user: TMUser,
    limit: int = Query(default=MAX_ITEMS, ge=1, le=MAX_ITEMS),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """A soundtrack: its definition and its latest snapshot with the entries as items as they are now."""
    return obj(mixes.detail(db, user, mix_id, limit=limit, offset=offset))


@router.get("/mixes/{mix_id}/snapshots")
def timemachine_mix_snapshots(mix_id: uuid.UUID, db: DB, user: TMUser) -> dict[str, Any]:
    """A soundtrack's snapshots, newest first (without items)."""
    return obj({"items": mixes.list_snapshots(db, user, mix_id)})


@router.get("/mixes/{mix_id}/snapshots/{number}")
def timemachine_mix_snapshot(
    mix_id: uuid.UUID,
    number: int,
    db: DB,
    user: TMUser,
    limit: int = Query(default=MAX_ITEMS, ge=1, le=MAX_ITEMS),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """One snapshot of a soundtrack with its entries as items."""
    snap = mixes.snapshot_by_number(db, user, mix_id, number)
    return obj(mixes.snapshot_detail(db, user, snap, limit=limit, offset=offset))


@router.post(
    "/mixes/{mix_id}/regenerate", status_code=201, responses={202: {"description": "Generating in a job"}}
)
def timemachine_mix_regenerate(
    mix_id: uuid.UUID, db: DB, user: TMUser, body: MixRegenerateIn | None = None
) -> Any:
    """A new snapshot with the soundtrack's configuration and today's data (a new seed unless you give one or the
    configuration fixes one). Earlier snapshots and playlists saved from them don't change; a dynamic soundtrack's
    playlist follows."""
    return _generated(db, user, mixes.regenerate(db, user, mix_id, seed=body.seed if body else None))


@router.patch("/mixes/{mix_id}")
def timemachine_mix_update(mix_id: uuid.UUID, body: MixUpdateIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Rename a soundtrack, make it dynamic (a linked playlist Time Machine keeps up to date on its cadence) or
    freeze it (the playlist stays as it is), or change the cadence."""
    changes = body.model_dump(exclude_unset=True)
    if changes.get("dynamic"):
        _can_make_playlists(user)
    if "name" in changes and changes["name"] is None:
        raise ValidationFailed({"name": ["a name can't be blank"]})
    if "dynamic" in changes and changes["dynamic"] is None:
        raise ValidationFailed({"dynamic": ["true or false"]})
    if "refresh" in changes and changes["refresh"] is None:
        raise ValidationFailed({"refresh": ["daily, weekly or monthly"]})
    mixes.update_mix(db, user, mix_id, **changes)
    return obj(mixes.detail(db, user, mix_id, with_items=False)["mix"])


@router.delete("/mixes/{mix_id}", status_code=204)
def timemachine_mix_delete(mix_id: uuid.UUID, db: DB, user: TMUser) -> Response:
    """Delete a soundtrack and its snapshots. Playlists made from it stay."""
    mixes.delete_mix(db, user, mix_id)
    return Response(status_code=204)


@router.post("/mixes/{mix_id}/save", status_code=201)
def timemachine_mix_save(
    mix_id: uuid.UUID, db: DB, user: TMUser, body: MixSaveIn | None = None
) -> dict[str, Any]:
    """Save a snapshot (default the latest) as a new playlist: order and repeats kept, recordings never in your
    library kept as empty slots when Sonara knows them, the rest listed in ``skipped``. The playlist never changes
    when the soundtrack is generated again."""
    _can_make_playlists(user)
    if body is not None and body.snapshot is not None:
        snap = mixes.snapshot_by_number(db, user, mix_id, body.snapshot)
    else:
        found = mixes.latest_snapshot(db, mixes.get_mix(db, user, mix_id))
        if found is None:
            raise BadRequest("This soundtrack has no snapshot yet.")
        snap = found
    return obj(mixes.save_playlist(db, user, snap.id, name=body.name if body else None))


# --- presets --------------------------------------------------------------------------------------------------------


@router.get("/presets")
def timemachine_presets(db: DB, user: TMUser) -> dict[str, Any]:
    """The ten official historical playlists, whether each can be made now and your soundtrack for it."""
    return obj({"items": presets.list_presets(db, user)})


@router.post("/presets/{key}", status_code=201, responses={200: {"description": "You had made it already"}})
def timemachine_preset_create(key: str, db: DB, user: TMUser, body: PresetCreateIn | None = None) -> Any:
    """Make a preset into your dynamic soundtrack with a linked playlist (unless ``playlist`` is false). Asking
    again returns the same soundtrack."""
    playlist = body.playlist if body is not None else True
    if playlist:
        _can_make_playlists(user)
    mix, created = presets.create(db, user, key, playlist=playlist)
    return JSONResponse(status_code=201 if created else 200,
                        content=obj(mixes.detail(db, user, mix.id)))  # fmt: skip


# --- sessions -------------------------------------------------------------------------------------------------------


@router.get("/sessions")
def timemachine_sessions(
    db: DB,
    user: TMUser,
    first: date | None = Query(default=None, alias="from"),
    last: date | None = Query(default=None, alias="to"),
    gap: int | None = Query(default=None, ge=sessions.MIN_GAP_MIN, le=sessions.MAX_GAP_MIN),
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """Reconstructed listening sessions whose first play's local day lies in ``from``…``to`` (default the last 30
    days; at most 92 days), newest first. ``gap``: minutes between plays that end a session (default your
    preference)."""
    sc = scope(db, user)
    last = last or sc.today
    first = first or last - timedelta(days=29)
    if last < first:
        raise ValidationFailed({"to": ["on or after from"]})
    if (last - first).days + 1 > sessions.MAX_RANGE_DAYS:
        raise ValidationFailed({"from": [f"at most {sessions.MAX_RANGE_DAYS} days"]})
    found = list(reversed(sessions.list_sessions(db, sc, first, last, gap_min=gap)))
    if cursor:
        start, last_id = decode_cursor(cursor, 2)
        try:
            after = (datetime.fromisoformat(str(start)), str(last_id))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
        found = [s for s in found if (datetime.fromisoformat(s["start"]), s["id"]) < after]
    page = found[:limit]
    more = len(found) > limit
    next_cursor = encode_cursor([page[-1]["start"], page[-1]["id"]]) if more and page else None
    return obj({"items": page, "next_cursor": next_cursor, "from": first.isoformat(), "to": last.isoformat(),
                "gap_min": page[0]["gap_min"] if page else (gap or preferences.get(db, user).session_gap_min)})  # fmt: skip


@router.get("/sessions/{session_id}")
def timemachine_session(
    session_id: uuid.UUID,
    db: DB,
    user: TMUser,
    gap: int | None = Query(default=None, ge=sessions.MIN_GAP_MIN, le=sessions.MAX_GAP_MIN),
) -> dict[str, Any]:
    """One reconstructed session (its id is its first play's id) with its plays in order as items to replay
    (playing them makes ordinary new plays; nothing is backdated)."""
    return obj(sessions.get(db, scope(db, user), session_id, gap_min=gap))


# --- approved substitutions -----------------------------------------------------------------------------------------


@router.get("/substitutions")
def timemachine_substitutions(db: DB, user: TMUser) -> dict[str, Any]:
    """The versions you approved to play instead of recordings that can't (used when your substitution mode is
    ``related_approved``)."""
    return obj({"items": identity.approved(db, user),
                "mode": preferences.get(db, user).substitution.mode})  # fmt: skip


@router.get("/substitutions/candidates")
def timemachine_substitution_candidates(
    db: DB, user: TMUser, recording_key: str = Query(min_length=3, max_length=80)
) -> dict[str, Any]:
    """The versions of a library recording you may approve (empty for recordings never in your library: any library
    recording may be approved for those)."""
    return obj({"items": identity.candidates(db, user, recording_key)})


@router.post("/substitutions", status_code=201)
def timemachine_substitution_approve(body: SubstitutionIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Approve a version to play instead of a recording when that recording can't play. ``in_effect`` says whether
    it plays now (your mode is ``related_approved`` and the recording can't play)."""
    row = identity.approve(db, user, body.recording_key, body.track_id)
    audit.record(db, "timemachine.substitution.approve", actor=user, target_type="timemachine_substitution",
                 target_id=row.id, details={"recording_key": row.recording_key, "track_id": str(row.track_id)})  # fmt: skip
    now = identity.resolve(db, user, [row.recording_key]).get(row.recording_key)
    return obj({"id": str(row.id), "recording_key": row.recording_key, "track_id": str(row.track_id),
                "approved_at": row.approved_at.isoformat(),
                "in_effect": now is not None and now.mode == "related_approved" and now.track_id == row.track_id})  # fmt: skip


@router.delete("/substitutions", status_code=204)
def timemachine_substitution_remove(
    db: DB, user: TMUser, recording_key: str = Query(min_length=3, max_length=80)
) -> Response:
    """Withdraw an approved substitution."""
    identity.remove(db, user, recording_key)
    audit.record(db, "timemachine.substitution.remove", actor=user, target_type="timemachine_substitution",
                 details={"recording_key": recording_key})  # fmt: skip
    return Response(status_code=204)
