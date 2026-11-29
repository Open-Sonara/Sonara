"""Lyrics for a track: read (works offline), look up on LRCLIB, edit, reset and adjust timing."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.core.errors import Forbidden, ServiceUnavailable
from sonara.models import Track, TrackLyrics, User
from sonara.schemas.common import Schema, UTCDateTime
from sonara.services import audit
from sonara.services.library import browse
from sonara.services.library import lyrics as service

router = APIRouter(tags=["lyrics"])
Viewer = Annotated[User, Depends(require("library.view"))]
Editor = Annotated[User, Depends(require("metadata.edit"))]


class LyricWord(Schema):
    time_ms: int
    end_ms: int | None  # null when nothing marks the end (the line's last word, without a closing time)
    text: str  # with the space that follows it: a line's words join into its text


class LyricLine(Schema):
    time_ms: int
    text: str
    words: list[LyricWord]  # empty when the line is timed as a whole


class LyricsOut(Schema):
    track_id: uuid.UUID
    status: str  # unknown | found | none | instrumental | error
    source: str | None  # user | embedded | sidecar | lrclib
    synced: bool
    word_synced: bool
    lines: list[LyricLine]
    plain: str | None
    lrc: str | None
    language: str | None
    offset_ms: int
    locked: bool
    fetched_at: UTCDateTime | None
    next_retry_at: UTCDateTime | None
    error: str | None
    lookup: str  # available | disabled | not_needed | later

    @classmethod
    def build(cls, db: DB, track: Track, row: TrackLyrics | None) -> LyricsOut:
        lookup = service.lookup_state(db, row)
        if row is None:
            return cls(track_id=track.id, status="unknown", source=None, synced=False, word_synced=False, lines=[],
                       plain=None, lrc=None, language=None, offset_ms=0, locked=False, fetched_at=None,
                       next_retry_at=None, error=None, lookup=lookup)  # fmt: skip
        lines = service.parse_lrc(row.synced_lrc) if row.synced_lrc else []
        out = [
            LyricLine(time_ms=line.time_ms, text=line.text,
                      words=[LyricWord(time_ms=w.time_ms, end_ms=w.end_ms, text=w.text) for w in line.words])
            for line in lines
        ]  # fmt: skip
        return cls(
            track_id=track.id, status=row.status, source=row.source, synced=bool(lines),
            word_synced=any(line.words for line in lines), lines=out, plain=row.plain_text,
            lrc=row.synced_lrc, language=row.language, offset_ms=row.offset_ms, locked=row.locked,
            fetched_at=row.fetched_at, next_retry_at=row.next_retry_at, error=row.error, lookup=lookup,
        )  # fmt: skip


class LyricsIn(Schema):
    lrc: str | None = Field(default=None, max_length=service.MAX_CHARS)
    plain: str | None = Field(default=None, max_length=service.MAX_CHARS)
    instrumental: bool = False
    language: str | None = Field(default=None, max_length=16)


class OffsetIn(Schema):
    offset_ms: int = Field(ge=-60_000, le=60_000)


@router.get("/tracks/{track_id}/lyrics", response_model=LyricsOut)
def get_lyrics(track_id: uuid.UUID, db: DB, _: Viewer) -> LyricsOut:
    track = browse.get_track(db, track_id)
    return LyricsOut.build(db, track, db.get(TrackLyrics, track.id))


@router.post(
    "/tracks/{track_id}/lyrics/fetch",
    response_model=LyricsOut,
    dependencies=[Depends(no_demo("shared_changes"))],
)
def fetch_lyrics(
    track_id: uuid.UUID, db: DB, user: Viewer, force: Annotated[bool, Query()] = False
) -> LyricsOut:
    """Look the track up on LRCLIB now. Without ``force`` (editors only) the retry schedule is respected."""
    track = browse.get_track(db, track_id)
    if force and not user.has_permission("metadata.edit"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["metadata.edit"]})
    row = db.get(TrackLyrics, track.id)
    state = service.lookup_state(db, row)
    if state == "disabled":
        raise ServiceUnavailable("Lyrics lookups are turned off on this server.")
    if state == "available" or (force and not (row is not None and row.locked)):
        service.fetch(db, track)
        db.flush()
        row = db.get(TrackLyrics, track.id)
    return LyricsOut.build(db, track, row)


@router.put("/tracks/{track_id}/lyrics", response_model=LyricsOut)
def put_lyrics(track_id: uuid.UUID, body: LyricsIn, db: DB, user: Editor, ip: ClientIP) -> LyricsOut:
    track = browse.get_track(db, track_id)
    row = service.save_user(db, track, lrc=body.lrc, plain=body.plain, instrumental=body.instrumental,
                            language=body.language)  # fmt: skip
    audit.record(db, "lyrics.update", actor=user, target_type="track", target_id=track.id, ip_address=ip,
                 details={"instrumental": body.instrumental, "synced": bool(row.synced_lrc)})  # fmt: skip
    db.flush()
    return LyricsOut.build(db, track, row)


@router.delete("/tracks/{track_id}/lyrics", response_model=LyricsOut)
def reset_lyrics(track_id: uuid.UUID, db: DB, user: Editor, ip: ClientIP) -> LyricsOut:
    """Remove the stored lyrics (and any hand edit), then read them again from the file."""
    track = browse.get_track(db, track_id)
    row = service.reset(db, track)
    audit.record(db, "lyrics.reset", actor=user, target_type="track", target_id=track.id, ip_address=ip)
    db.flush()
    return LyricsOut.build(db, track, row)


@router.put("/tracks/{track_id}/lyrics/offset", response_model=LyricsOut)
def put_offset(track_id: uuid.UUID, body: OffsetIn, db: DB, _: Editor) -> LyricsOut:
    """Shift synced lyrics for everyone: a positive offset shows each line later."""
    track = browse.get_track(db, track_id)
    row = service.set_offset(db, track, body.offset_ms)
    db.flush()
    return LyricsOut.build(db, track, row)
