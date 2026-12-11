"""Lyrics for a track: read (works offline), look up on LRCLIB, edit, reset and adjust timing."""

from __future__ import annotations

import uuid
from contextlib import AbstractContextManager
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.core.errors import Forbidden, ServiceUnavailable
from sonara.models import LyricsContribution, Track, TrackLyrics, User
from sonara.schemas.common import Schema, UTCDateTime
from sonara.services import audit
from sonara.services.library import browse, lyrics_candidates, lyrics_sharing
from sonara.services.library import lyrics as service
from sonara.services.vault import revisions_metadata

router = APIRouter(tags=["lyrics"])
Viewer = Annotated[User, Depends(require("library.view"))]
Editor = Annotated[User, Depends(require("metadata.edit"))]
Sharer = Annotated[User, Depends(require("lyrics.share"))]


def _recording(db: DB, user: User, track: Track, summary: str) -> AbstractContextManager[None]:
    """People's lyrics edits are recorded in the metadata history (Phase 40), so they can be undone and restored."""
    return revisions_metadata.recording(db, user, [track.id], ("lyrics", "lyrics_offset"), action="lyrics",
                                        summary=summary)  # fmt: skip


class LyricWord(Schema):
    time_ms: int
    end_ms: int | None  # null when nothing marks the end (the line's last word, without a closing time)
    text: str  # with the space that follows it: a line's words join into its text


class LyricLine(Schema):
    time_ms: int
    text: str
    words: list[LyricWord]  # empty when the line is timed as a whole


def lines_of(lrc: str | None) -> list[LyricLine]:
    """Parsed LRC as the API sends it (sorted, the file's own ``[offset:]`` applied)."""
    return [
        LyricLine(time_ms=line.time_ms, text=line.text,
                  words=[LyricWord(time_ms=w.time_ms, end_ms=w.end_ms, text=w.text) for w in line.words])
        for line in (service.parse_lrc(lrc) if lrc else [])
    ]  # fmt: skip


class LyricsOut(Schema):
    track_id: uuid.UUID
    status: str  # unknown | found | none | instrumental | error
    source: str | None  # user | embedded | sidecar | lrclib | lrcred | lrclib_original | retimed
    # lrc.red lyrics: the song's page there (lrc.red's terms ask apps to credit and link it wherever it's shown)
    source_url: str | None = None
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
    # Sharing with LRCLIB, for the person asking: available | unavailable (see share_reason) | not_allowed | disabled
    share: str = "disabled"
    share_reason: str | None = None
    can_report: bool = False  # these lyrics came from LRCLIB and can be reported there

    @classmethod
    def build(cls, db: DB, track: Track, row: TrackLyrics | None, user: User | None = None) -> LyricsOut:
        out = cls._build(db, track, row)
        if user is not None:
            if not lyrics_sharing.enabled(db):
                out.share = "disabled"
            elif not user.has_permission("lyrics.share"):
                out.share = "not_allowed"
            else:
                reason = lyrics_sharing.unshareable_reason(db, track, row)
                out.share, out.share_reason = ("unavailable", reason) if reason else ("available", None)
                out.can_report = bool(row and row.source == "lrclib" and (row.provider_id or "").isdigit())
        return out

    @classmethod
    def _build(cls, db: DB, track: Track, row: TrackLyrics | None) -> LyricsOut:
        lookup = service.lookup_state(db, row)
        if row is None:
            return cls(track_id=track.id, status="unknown", source=None, synced=False, word_synced=False, lines=[],
                       plain=None, lrc=None, language=None, offset_ms=0, locked=False, fetched_at=None,
                       next_retry_at=None, error=None, lookup=lookup)  # fmt: skip
        out = lines_of(row.synced_lrc)
        from sonara.providers.metadata import lrcred

        url = lrcred.page_url(row.provider_id) if row.source == service.LRCRED and row.provider_id else None
        return cls(
            track_id=track.id, status=row.status, source=row.source, source_url=url, synced=bool(out),
            word_synced=any(line.words for line in out), lines=out, plain=row.plain_text,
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


class CandidateOut(Schema):
    id: str  # current | embedded | sidecar | lrclib:<id> | lrcred:<isrc> | retimed:library | retimed:lrclib:<id>
    source: (
        str  # lrclib | lrcred | embedded | sidecar | retimed | lrclib_original; current: the stored source
    )
    current: bool
    provider_id: str | None
    title: str | None  # as LRCLIB has them (null for the file's own lyrics)
    artist: str | None
    album: str | None
    duration_ms: int | None
    duration_match: bool | None  # within 3 s of the track's length (null when unknown or not applicable)
    signature: bool  # LRCLIB's exact match for the track's title, artist, album and length
    kind: str  # word_synced | synced | plain | instrumental
    synced: bool
    word_synced: bool
    instrumental: bool
    lines: list[LyricLine]
    plain: str | None
    lrc: str | None
    offset_ms: int  # the stored timing correction (current only)
    locked: bool  # current only: a hand edit or an earlier choice
    ratio: float | None = (
        None  # retimed: how much faster (above 1) or slower the edit plays than its original
    )
    ratio_basis: str | None = None  # retimed: bpm | duration
    original_track_id: str | None = None  # retimed from the original in the library
    link: str | None = None  # lrc.red: the song's page there

    @classmethod
    def of(cls, c: lyrics_candidates.Candidate) -> CandidateOut:
        lines = lines_of(c.lrc)
        return cls(id=c.id, source=c.source, current=c.current, provider_id=c.provider_id, title=c.title,
                   artist=c.artist, album=c.album, duration_ms=c.duration_ms, duration_match=c.duration_match,
                   signature=c.signature, kind=c.kind, synced=bool(lines),
                   word_synced=any(line.words for line in lines), instrumental=c.instrumental, lines=lines,
                   plain=c.plain, lrc=c.lrc, offset_ms=c.offset_ms, locked=c.locked, ratio=c.ratio,
                   ratio_basis=c.ratio_basis, original_track_id=c.original_track_id, link=c.link)  # fmt: skip


class CandidatesOut(Schema):
    track_id: uuid.UUID
    duration_ms: int | None  # the track's length
    items: list[CandidateOut]
    lrclib: str  # ok | disabled | not_searched | unavailable | error
    lrclib_error: str | None
    lrcred: str = "disabled"  # the same states, for lrc.red
    lrcred_error: str | None = None


class ChooseIn(Schema):
    candidate: str = Field(min_length=1, max_length=40)
    lrc: str | None = Field(default=None, max_length=service.MAX_CHARS)
    plain: str | None = Field(default=None, max_length=service.MAX_CHARS)
    instrumental: bool = False
    offset_ms: int = Field(default=0, ge=-60_000, le=60_000)
    language: str | None = Field(default=None, max_length=16)


class ReportIn(Schema):
    reason: str | None = Field(default=None, max_length=500)


class ContributionOut(Schema):
    id: uuid.UUID
    kind: str  # publish | report
    status: str  # queued | working | sent | failed
    title: str
    artist: str
    word_synced: bool
    message: str | None
    created_at: UTCDateTime
    finished_at: UTCDateTime | None

    @classmethod
    def of(cls, c: LyricsContribution) -> ContributionOut:
        return cls(id=c.id, kind=c.kind, status=c.status, title=c.title, artist=c.artist, word_synced=c.word_synced,
                   message=c.message, created_at=c.created_at, finished_at=c.finished_at)  # fmt: skip


class ContributionsOut(Schema):
    items: list[ContributionOut]


@router.get("/tracks/{track_id}/lyrics", response_model=LyricsOut)
def get_lyrics(track_id: uuid.UUID, db: DB, user: Viewer) -> LyricsOut:
    track = browse.get_track(db, track_id)
    return LyricsOut.build(db, track, db.get(TrackLyrics, track.id), user)


@router.post(
    "/tracks/{track_id}/lyrics/fetch",
    response_model=LyricsOut,
    dependencies=[Depends(no_demo("shared_changes"))],
)
def fetch_lyrics(
    track_id: uuid.UUID, db: DB, user: Viewer, force: Annotated[bool, Query()] = False
) -> LyricsOut:
    """Look the track up now (LRCLIB, and lrc.red when it's on). Without ``force`` (editors only) the retry schedule
    is respected."""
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
    return LyricsOut.build(db, track, row, user)


@router.put("/tracks/{track_id}/lyrics", response_model=LyricsOut)
def put_lyrics(track_id: uuid.UUID, body: LyricsIn, db: DB, user: Editor, ip: ClientIP) -> LyricsOut:
    track = browse.get_track(db, track_id)
    with _recording(db, user, track, "Lyrics edited"):
        row = service.save_user(db, track, lrc=body.lrc, plain=body.plain, instrumental=body.instrumental,
                                language=body.language)  # fmt: skip
    audit.record(db, "lyrics.update", actor=user, target_type="track", target_id=track.id, ip_address=ip,
                 details={"instrumental": body.instrumental, "synced": bool(row.synced_lrc)})  # fmt: skip
    db.flush()
    return LyricsOut.build(db, track, row, user)


@router.get(
    "/tracks/{track_id}/lyrics/candidates",
    response_model=CandidatesOut,
    dependencies=[Depends(no_demo("shared_changes"))],
)
def list_candidates(
    track_id: uuid.UUID, db: DB, _: Editor, refresh: Annotated[bool, Query()] = False
) -> CandidatesOut:
    """Every lyrics the track could use (stored, the file's, LRCLIB's records). Nothing is saved."""
    track = browse.get_track(db, track_id)
    found = lyrics_candidates.list_for(db, track, refresh=refresh)
    return CandidatesOut(track_id=track.id, duration_ms=track.duration_ms,
                         items=[CandidateOut.of(c) for c in found.items], lrclib=found.lrclib,
                         lrclib_error=found.lrclib_error, lrcred=found.lrcred, lrcred_error=found.lrcred_error)  # fmt: skip


@router.post(
    "/tracks/{track_id}/lyrics/choose",
    response_model=LyricsOut,
    dependencies=[Depends(no_demo("shared_changes"))],
)
def choose_lyrics(track_id: uuid.UUID, body: ChooseIn, db: DB, user: Editor, ip: ClientIP) -> LyricsOut:
    """Make one of the candidates the track's lyrics (possibly retimed), with a timing offset, locked."""
    track = browse.get_track(db, track_id)
    with _recording(db, user, track, "Lyrics chosen"):
        choice = lyrics_candidates.choose(db, track, candidate_id=body.candidate, lrc=body.lrc, plain=body.plain,
                                          instrumental=body.instrumental, offset_ms=body.offset_ms,
                                          language=body.language)  # fmt: skip
    audit.record(db, "lyrics.choose", actor=user, target_type="track", target_id=track.id, ip_address=ip,
                 details={**lyrics_candidates.describe(choice.candidate), "retimed": choice.retimed,
                          "stored_source": choice.row.source, "offset_ms": choice.row.offset_ms,
                          "synced": bool(choice.row.synced_lrc)})  # fmt: skip
    db.flush()
    return LyricsOut.build(db, track, choice.row, user)


@router.delete("/tracks/{track_id}/lyrics", response_model=LyricsOut)
def reset_lyrics(track_id: uuid.UUID, db: DB, user: Editor, ip: ClientIP) -> LyricsOut:
    """Remove the stored lyrics (and any hand edit), then read them again from the file."""
    track = browse.get_track(db, track_id)
    with _recording(db, user, track, "Lyrics reset"):
        row = service.reset(db, track)
    audit.record(db, "lyrics.reset", actor=user, target_type="track", target_id=track.id, ip_address=ip)
    db.flush()
    return LyricsOut.build(db, track, row, user)


@router.put("/tracks/{track_id}/lyrics/offset", response_model=LyricsOut)
def put_offset(track_id: uuid.UUID, body: OffsetIn, db: DB, user: Editor) -> LyricsOut:
    """Shift synced lyrics for everyone: a positive offset shows each line later."""
    track = browse.get_track(db, track_id)
    with _recording(db, user, track, "Lyrics timing changed"):
        row = service.set_offset(db, track, body.offset_ms)
    db.flush()
    return LyricsOut.build(db, track, row, user)


@router.post("/tracks/{track_id}/lyrics/share", response_model=ContributionOut, status_code=202,
             dependencies=[Depends(no_demo("public_sharing"))])  # fmt: skip
def share_lyrics(track_id: uuid.UUID, db: DB, user: Sharer, ip: ClientIP) -> ContributionOut:
    """Publish the track's lyrics to LRCLIB (public and permanent; sent in the background)."""
    track = browse.get_track(db, track_id)
    contribution = lyrics_sharing.share(db, user, track)
    audit.record(db, "lyrics.share", actor=user, target_type="track", target_id=track.id, ip_address=ip,
                 details={"word_synced": contribution.word_synced})  # fmt: skip
    return ContributionOut.of(contribution)


@router.post("/tracks/{track_id}/lyrics/report", response_model=ContributionOut, status_code=202,
             dependencies=[Depends(no_demo("public_sharing"))])  # fmt: skip
def report_lyrics(track_id: uuid.UUID, body: ReportIn, db: DB, user: Sharer, ip: ClientIP) -> ContributionOut:
    """Report the LRCLIB lyrics this track got as wrong (sent in the background)."""
    track = browse.get_track(db, track_id)
    contribution = lyrics_sharing.report(db, user, track, body.reason)
    audit.record(db, "lyrics.report", actor=user, target_type="track", target_id=track.id, ip_address=ip,
                 details={"lrclib_id": contribution.lrclib_id})  # fmt: skip
    return ContributionOut.of(contribution)


@router.get("/tracks/{track_id}/lyrics/contributions", response_model=ContributionsOut)
def list_contributions(track_id: uuid.UUID, db: DB, _: Sharer) -> ContributionsOut:
    """What was shared with or reported to LRCLIB for this track, newest first."""
    track = browse.get_track(db, track_id)
    return ContributionsOut(items=[ContributionOut.of(c) for c in lyrics_sharing.for_track(db, track.id)])
