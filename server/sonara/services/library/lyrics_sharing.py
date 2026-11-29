"""Sharing lyrics with LRCLIB, and reporting wrong ones (Phase 28c).

LRCLIB is a free, public lyrics database many players read. People with ``lyrics.share`` can publish a track's
lyrics there when an administrator turned ``lyrics.sharing`` on; it's off by default because publishing is public
and permanent (LRCLIB keeps every version). Only the song's title, artist, album and length go with the lyrics:
never who shared them. Synced lyrics go as a Lyricsfile, with word timings when they have them.

What can be shared: lyrics from the person's own edit (the sync editor saves one) or from the file's tags or
``.lrc``. Lyrics that came from LRCLIB aren't sent back. The same lyrics aren't sent twice.

Publishing and reporting need a proof-of-work token (seconds of CPU), so a contribution is recorded first and sent
by a background task.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ServiceUnavailable, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Album, Artist, LyricsContribution, Track, TrackLyrics, User
from sonara.providers.metadata import lrclib
from sonara.services.library import lyrics, lyricsfile
from sonara.services.library.catalog import role_ids
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

SHAREABLE_SOURCES = ("user", "embedded", "sidecar")
ACTIVE = ("queued", "working")


def enabled(db: Session) -> bool:
    cfg = lyrics.settings(db)
    return cfg.lrclib_enabled and cfg.sharing


def _artist_names(db: Session, track: Track) -> str:
    ids = role_ids(track, "primary")
    names = dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(ids))).all()) if ids else {}
    return ", ".join(names[i] for i in ids if i in names)


def _lines(row: TrackLyrics) -> list[lyricsfile.Line]:
    """The stored lyrics as Lyricsfile lines, with the track's timing correction applied."""
    shift = row.offset_ms or 0
    out: list[lyricsfile.Line] = []
    for line in lyrics.parse_lrc(row.synced_lrc or ""):
        words = tuple(
            lyricsfile.Word(
                w.text, max(0, w.time_ms + shift), None if w.end_ms is None else max(0, w.end_ms + shift)
            )
            for w in line.words
        )
        end = words[-1].end_ms if words else None
        out.append(lyricsfile.Line(line.text, max(0, line.time_ms + shift), end, words))
    return out


def unshareable_reason(db: Session, track: Track, row: TrackLyrics | None) -> str | None:
    """Why this track's lyrics can't be shared now (None when they can)."""
    if row is None or row.status != "found" or not (row.synced_lrc or row.plain_text):
        return "There are no lyrics to share."
    if row.source not in SHAREABLE_SOURCES:
        return "These lyrics came from LRCLIB."
    if not track.duration_ms or track.duration_ms < 1000:
        return "The track's length is unknown."
    if not _artist_names(db, track):
        return "The track has no artist."
    return None


def _lrc(lines: list[lyricsfile.Line]) -> str:
    """Classic LRC, ``[mm:ss.xx]`` per line (what every LRCLIB client reads)."""
    rows = []
    for line in lines:
        cs = round(line.start_ms / 10)
        rows.append(f"[{cs // 6000:02d}:{cs % 6000 // 100:02d}.{cs % 100:02d}]{line.text}")
    return "\n".join(rows)


def body_for(db: Session, track: Track, row: TrackLyrics) -> dict[str, Any]:
    """What LRCLIB receives: the song's details and the lyrics. Word timings go as a Lyricsfile; lyrics timed by
    line as classic synced and plain lyrics, which every client reads."""
    album = db.get(Album, track.album_id) if track.album_id else None
    artist = _artist_names(db, track)
    duration_s = round((track.duration_ms or 0) / 1000)
    body: dict[str, Any] = {"trackName": track.title, "artistName": artist,
                            "albumName": album.title if album else track.title, "duration": duration_s}  # fmt: skip
    lines = _lines(row) if row.synced_lrc else []
    if any(line.words for line in lines):
        data = lyricsfile.document(lines, title=track.title, artist=artist, album=album.title if album else None,
                                   duration_ms=track.duration_ms, language=row.language, plain=row.plain_text)  # fmt: skip
        body["lyricsfile"] = lyricsfile.dump(data)
    elif lines:
        body["syncedLyrics"] = _lrc(lines)
        body["plainLyrics"] = row.plain_text or "\n".join(line.text for line in lines)
    else:
        body["plainLyrics"] = row.plain_text or ""
    return body


def _sha(body: dict[str, Any]) -> str:
    content = body.get("lyricsfile") or body.get("syncedLyrics") or body.get("plainLyrics") or ""
    key = json.dumps([body["trackName"], body["artistName"], body["duration"], content], ensure_ascii=False)
    return hashlib.sha256(key.encode()).hexdigest()


def _require_enabled(db: Session) -> None:
    if not enabled(db):
        raise ServiceUnavailable("Sharing lyrics with LRCLIB is turned off on this server.")


def share(db: Session, user: User, track: Track) -> LyricsContribution:
    """Record lyrics to publish (the background task sends them)."""
    _require_enabled(db)
    row = db.get(TrackLyrics, track.id)
    reason = unshareable_reason(db, track, row)
    if reason or row is None:
        raise ValidationFailed({"lyrics": [reason or "There are no lyrics to share."]})
    body = body_for(db, track, row)
    sha = _sha(body)
    earlier = db.scalar(
        select(LyricsContribution).where(LyricsContribution.kind == "publish", LyricsContribution.content_sha256 == sha,
                                         LyricsContribution.status.in_((*ACTIVE, "sent")))
    )  # fmt: skip
    if earlier is not None:
        raise Conflict(
            "These lyrics were already shared with LRCLIB."
            if earlier.status == "sent"
            else "These lyrics are being shared already."
        )
    contribution = LyricsContribution(track_id=track.id, user_id=user.id, kind="publish", title=body["trackName"][:500],
                                      artist=body["artistName"][:500], album=body["albumName"][:500],
                                      duration_s=body["duration"], word_synced=lyrics.has_words(row.synced_lrc),
                                      body=body, content_sha256=sha)  # fmt: skip
    db.add(contribution)
    db.flush()
    dispatch.enqueue_after_commit(db, "lyrics.contribute", contribution_id=str(contribution.id))
    return contribution


def report(db: Session, user: User, track: Track, reason: str | None) -> LyricsContribution:
    """Record a report about the LRCLIB lyrics this track got (the background task sends it)."""
    _require_enabled(db)
    row = db.get(TrackLyrics, track.id)
    if row is None or row.source != "lrclib" or not row.provider_id or not row.provider_id.isdigit():
        raise ValidationFailed({"lyrics": ["Only lyrics that came from LRCLIB can be reported there."]})
    if db.scalar(select(LyricsContribution.id).where(LyricsContribution.kind == "report", LyricsContribution.lrclib_id == row.provider_id,
                                                     LyricsContribution.status.in_(ACTIVE))):  # fmt: skip
        raise Conflict("A report about these lyrics is being sent already.")
    text = (reason or "").strip()[:500] or None
    body: dict[str, Any] = {"trackId": int(row.provider_id)}
    if text:
        body["content"] = text
    contribution = LyricsContribution(track_id=track.id, user_id=user.id, kind="report", title=track.title[:500],
                                      artist=_artist_names(db, track)[:500] or "", album="",
                                      duration_s=round((track.duration_ms or 0) / 1000), body=body,
                                      lrclib_id=row.provider_id)  # fmt: skip
    db.add(contribution)
    db.flush()
    dispatch.enqueue_after_commit(db, "lyrics.contribute", contribution_id=str(contribution.id))
    return contribution


def for_track(db: Session, track_id: uuid.UUID, *, limit: int = 20) -> list[LyricsContribution]:
    return list(db.scalars(select(LyricsContribution).where(LyricsContribution.track_id == track_id)
                           .order_by(LyricsContribution.created_at.desc()).limit(limit)))  # fmt: skip


def run(contribution_id: uuid.UUID) -> str:
    """Send one contribution to LRCLIB (solving its proof-of-work challenge first). Returns its final status."""
    from sonara.db.session import get_sessionmaker

    session_factory = get_sessionmaker()
    with session_factory() as db:
        contribution = db.get(LyricsContribution, contribution_id)
        if contribution is None or contribution.status not in ACTIVE:
            return contribution.status if contribution else "missing"
        contribution.status = "working"
        db.commit()
        kind, body = contribution.kind, dict(contribution.body)
    status, message = "sent", None
    try:
        if kind == "publish":
            lrclib.publish(body)
        else:
            lrclib.flag(int(body["trackId"]), body.get("content"))
    except lrclib.LrclibError as exc:
        status, message = "failed", str(exc)[:500]
        logger.info(
            "LRCLIB contribution failed", extra={"contribution_id": str(contribution_id), "reason": message}
        )
    with session_factory() as db:
        contribution = db.get(LyricsContribution, contribution_id)
        if contribution is not None:
            contribution.status, contribution.message, contribution.finished_at = status, message, utcnow()
            db.commit()
    return status
