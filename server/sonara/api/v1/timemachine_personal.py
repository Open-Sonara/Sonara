"""Sonara Time Machine (Phase 41) routes owned by BP (personal): life chapters (``/timemachine/chapters``), memories
(``/timemachine/memories``), images (``/timemachine/images``, owner-only serving), exclusions
(``/timemachine/exclusions``), in-instance shares (``/timemachine/shares``, ``/timemachine/shared-with-me``) and
deleting all Time Machine data (``DELETE /timemachine/data``).

Everything acts on the caller's own data (another person's ids answer 404). Deleting Time Machine data, listing
your shares and revoking them also answer while Time Machine is off for you. API keys never reach images or shares
(``services/api_keys.py``).
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import Depends, File, Query, Response, UploadFile, status
from fastapi.responses import FileResponse

from sonara.api.deps import DB, no_demo
from sonara.api.timemachine_common import (
    DEFAULT,
    Cursor,
    Limit,
    TMSettingsUser,
    TMUser,
    accepted,
    next_time_cursor,
    obj,
    time_cursor,
    timemachine_router,
)
from sonara.core.errors import NotFound, ValidationFailed
from sonara.schemas.timemachine import TimeMachineJobAccepted
from sonara.schemas.timemachine_personal import (
    TimeMachineChapterIn,
    TimeMachineChapterPatch,
    TimeMachineExclusionIn,
    TimeMachineMemoryIn,
    TimeMachineMemoryPatch,
    TimeMachineShareIn,
    TimeMachineSharePreviewIn,
    dump,
)
from sonara.services.timemachine import chapters, exclusions, images, memories, privacy, shares

router = timemachine_router()

Tag = Annotated[str | None, Query(max_length=40)]
Day = Annotated[date | None, Query()]


# --- life chapters --------------------------------------------------------------------------------------------------


@router.get("/chapters")
def timemachine_chapters(
    db: DB, user: TMUser, tag: Tag = None, first: Day = None, last: Day = None
) -> dict[str, Any]:
    """Your life chapters, newest start first (``tag``; ``first``/``last``: chapters overlapping those days)."""
    rows = chapters.list_chapters(db, user, tag=tag, first=first, last=last)
    return obj({"items": chapters.out(db, user, rows)})


@router.post("/chapters", status_code=status.HTTP_201_CREATED)
def timemachine_chapter_create(body: TimeMachineChapterIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Name a stretch of your life. Its period is ``chapter:<id>`` (soundtracks, statistics, comparisons)."""
    row = chapters.create(db, user, dump(body))
    return obj(chapters.out(db, user, [row], detail=True)[0])


@router.get("/chapters/{chapter_id}")
def timemachine_chapter(chapter_id: uuid.UUID, db: DB, user: TMUser) -> dict[str, Any]:
    """One of your life chapters with its references as they read now."""
    return obj(chapters.out(db, user, [chapters.get_chapter(db, user, chapter_id)], detail=True)[0])


@router.patch("/chapters/{chapter_id}")
def timemachine_chapter_update(
    chapter_id: uuid.UUID, body: TimeMachineChapterPatch, db: DB, user: TMUser
) -> dict[str, Any]:
    """Change some fields of a life chapter."""
    row = chapters.update(db, user, chapters.get_chapter(db, user, chapter_id), dump(body, patch=True))
    return obj(chapters.out(db, user, [row], detail=True)[0])


@router.delete("/chapters/{chapter_id}", status_code=status.HTTP_204_NO_CONTENT)
def timemachine_chapter_delete(chapter_id: uuid.UUID, db: DB, user: TMUser) -> Response:
    """Delete a life chapter (memories that refer to it keep a reference that says it was deleted)."""
    chapters.delete(db, user, chapters.get_chapter(db, user, chapter_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- memories -------------------------------------------------------------------------------------------------------


@router.get("/memories")
def timemachine_memories(
    db: DB,
    user: TMUser,
    tag: Tag = None,
    first: Day = None,
    last: Day = None,
    ref_kind: Annotated[str | None, Query(max_length=20)] = None,
    ref_id: uuid.UUID | None = None,
    ref_key: Annotated[str | None, Query(max_length=600)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    reminders: bool = False,
    order: Literal["date", "created"] = "date",
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """Your memories, newest first by their date (or by when you wrote them: ``order=created``). Filters: ``tag``,
    ``first``/``last`` (dated memories overlapping those days), a reference (``ref_kind`` with ``ref_id`` or
    ``ref_key``), ``q`` (title or note), ``reminders`` (a reminder today or later)."""
    rows, next_cursor = memories.list_memories(db, user, tag=tag, first=first, last=last, ref_kind=ref_kind,
                                               ref_id=ref_id, ref_key=ref_key, q=q, reminders=reminders, order=order,
                                               limit=limit, cursor=cursor)  # fmt: skip
    return obj({"items": memories.out(db, user, rows), "next_cursor": next_cursor})


@router.post("/memories", status_code=status.HTTP_201_CREATED)
def timemachine_memory_create(body: TimeMachineMemoryIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Write a memory down."""
    row = memories.create(db, user, dump(body))
    return obj(memories.out(db, user, [row], detail=True)[0])


@router.get("/memories/{memory_id}")
def timemachine_memory(memory_id: uuid.UUID, db: DB, user: TMUser) -> dict[str, Any]:
    """One of your memories with its references as they read now."""
    return obj(memories.out(db, user, [memories.get_memory(db, user, memory_id)], detail=True)[0])


@router.patch("/memories/{memory_id}")
def timemachine_memory_update(
    memory_id: uuid.UUID, body: TimeMachineMemoryPatch, db: DB, user: TMUser
) -> dict[str, Any]:
    """Change some fields of a memory."""
    row = memories.update(db, user, memories.get_memory(db, user, memory_id), dump(body, patch=True))
    return obj(memories.out(db, user, [row], detail=True)[0])


@router.delete("/memories/{memory_id}", status_code=status.HTTP_204_NO_CONTENT)
def timemachine_memory_delete(memory_id: uuid.UUID, db: DB, user: TMUser) -> Response:
    """Delete a memory (its shares end)."""
    memories.delete(db, user, memories.get_memory(db, user, memory_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- images ---------------------------------------------------------------------------------------------------------


@router.post("/images", status_code=status.HTTP_201_CREATED, dependencies=[Depends(no_demo("uploads"))])
def timemachine_image_upload(db: DB, user: TMUser, file: Annotated[UploadFile, File()]) -> dict[str, Any]:
    """Upload an image for a memory or life chapter (JPEG, PNG, WebP or GIF). It's kept as WebP, at most 2048 px,
    without its metadata, and only you can open it. Attach it with ``image_id``; unattached images go after a day."""
    data = file.file.read(images.MAX_BYTES + 1)
    if len(data) > images.MAX_BYTES:
        raise ValidationFailed({"file": [f"images up to {images.MAX_BYTES // (1024 * 1024)} MB"]})
    return obj(images.out(images.store(db, user, data)))


@router.get("/images/{image_id}", response_class=FileResponse)
def timemachine_image(image_id: uuid.UUID, db: DB, user: TMUser) -> FileResponse:
    """One of your images (only you can open it; cached privately)."""
    row = images.get(db, user, image_id)
    path = images.file_path(row)
    if not path.is_file():
        raise NotFound("Image not found.")
    return FileResponse(path, media_type=row.mime, content_disposition_type="inline",
                        headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})  # fmt: skip


@router.delete("/images/{image_id}", status_code=status.HTTP_204_NO_CONTENT)
def timemachine_image_delete(image_id: uuid.UUID, db: DB, user: TMUser) -> Response:
    """Delete one of your images (memories and life chapters that showed it lose it)."""
    images.delete(db, user, image_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- exclusions -----------------------------------------------------------------------------------------------------


@router.get("/exclusions")
def timemachine_exclusions(
    db: DB,
    user: TMUser,
    kind: Literal["track", "artist", "album", "recording", "range"] | None = None,
    reason: Literal["hidden", "excluded", "missing_ignored"] | None = None,
) -> dict[str, Any]:
    """What you keep out of Time Machine, newest first."""
    return obj({"items": exclusions.items(db, user, kind=kind, reason=reason)})


@router.post("/exclusions")
def timemachine_exclusion_create(
    body: TimeMachineExclusionIn, db: DB, user: TMUser, response: Response
) -> dict[str, Any]:
    """Keep a track, artist, album, recording or date range out of Time Machine (201; 200 when it already was)."""
    row, created = exclusions.create(db, user, dump(body))
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    found = [x for x in exclusions.items(db, user, kind=row.kind) if x["id"] == str(row.id)]
    return obj(found[0])


@router.delete("/exclusions/{exclusion_id}", status_code=status.HTTP_204_NO_CONTENT)
def timemachine_exclusion_delete(exclusion_id: uuid.UUID, db: DB, user: TMUser) -> Response:
    """Bring something back into Time Machine."""
    exclusions.delete(db, user, exclusion_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- deleting everything --------------------------------------------------------------------------------------------


@router.delete("/data", status_code=status.HTTP_202_ACCEPTED)
def timemachine_data_delete(db: DB, user: TMSettingsUser) -> TimeMachineJobAccepted:
    """Delete all your Time Machine data (memories, life chapters, images, eras, soundtracks, shares, exclusions,
    rollups…) with a ``delete_data`` job. Your listening history and preferences stay. Answers while Time Machine is
    off; asking again while it runs answers the same job."""
    return accepted(privacy.request_delete(db, user))


# --- shares ---------------------------------------------------------------------------------------------------------


@router.post("/shares/preview", dependencies=[Depends(no_demo("public_sharing"))])
def timemachine_share_preview(body: TimeMachineSharePreviewIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Exactly what sharing would store: the redacted, frozen snapshot."""
    return obj(
        shares.preview(db, user, body.subject_kind, body.subject_id, body.redactions, title=body.title)
    )


@router.post(
    "/shares", status_code=status.HTTP_201_CREATED, dependencies=[Depends(no_demo("public_sharing"))]
)
def timemachine_share_create(body: TimeMachineShareIn, db: DB, user: TMUser) -> dict[str, Any]:
    """Share something with people or a role of this server: the snapshot the preview shows, frozen, once per
    recipient."""
    recipients = [r.model_dump(mode="json") for r in body.recipients]
    rows = shares.create(
        db, user, body.subject_kind, body.subject_id, body.redactions, recipients, title=body.title
    )
    return obj({"items": shares.owner_out(db, rows)})


@router.get("/shares")
def timemachine_shares(
    db: DB,
    user: TMSettingsUser,
    subject_kind: Annotated[str | None, Query(max_length=40)] = None,
    subject_id: uuid.UUID | None = None,
    active: bool | None = None,
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """The shares you made, newest first (``active``: only current or only revoked ones), and whether this server
    allows sharing now (``allow_sharing``)."""
    rows = shares.list_mine(db, user, subject_kind=subject_kind, subject_id=subject_id, active=active, limit=limit,
                            after=time_cursor(cursor))  # fmt: skip
    return obj({"items": shares.owner_out(db, rows), "next_cursor": next_time_cursor(rows, limit),
                "allow_sharing": shares.sharing_on(db)})  # fmt: skip


@router.get("/shares/{share_id}")
def timemachine_share(share_id: uuid.UUID, db: DB, user: TMSettingsUser) -> dict[str, Any]:
    """One of your shares with the snapshot its recipients see (none once revoked)."""
    return obj(shares.owner_out(db, [shares.get_mine(db, user, share_id)], snapshot=True)[0])


@router.delete("/shares/{share_id}", status_code=status.HTTP_204_NO_CONTENT)
def timemachine_share_revoke(share_id: uuid.UUID, db: DB, user: TMSettingsUser) -> Response:
    """End a share now: its recipients lose it and the stored snapshot is deleted."""
    shares.revoke(db, user, share_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/shared-with-me")
def timemachine_shared_with_me(
    db: DB, user: TMUser, limit: Limit = DEFAULT, cursor: Cursor = None
) -> dict[str, Any]:
    """What other people shared with you or one of your roles, newest first."""
    rows = shares.shared_with_me(db, user, limit=limit, after=time_cursor(cursor))
    return obj({"items": shares.recipient_out(db, rows, user), "next_cursor": next_time_cursor(rows, limit)})


@router.get("/shared-with-me/{share_id}")
def timemachine_shared_with_me_one(share_id: uuid.UUID, db: DB, user: TMUser) -> dict[str, Any]:
    """A share made with you, as frozen when it was shared; what your library access hides reads "A recording you
    can't access"."""
    return obj(shares.view(db, user, share_id))


__all__ = ["router"]
