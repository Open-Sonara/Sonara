"""Subsonic lyrics (Phase 39, B2): ``getLyrics`` and ``getLyricsBySongId`` (OpenSubsonic ``songLyrics`` 1 and 2).

Only the lyrics Sonara has stored for a track (``track_lyrics``, status ``found``): a Subsonic request never looks
anything up on LRCLIB or another provider (apps ask for lyrics constantly). Instrumental tracks and tracks without
stored lyrics answer an empty list.

Timing: synced lines come from ``lyrics.parse_lrc`` (sorted, the file's own ``[offset:]`` applied, like the website's
lines). Sonara's ``offset_ms`` delays lyrics when positive (the web player shows a line at ``time + offset_ms``);
OpenSubsonic's ``offset`` shows them sooner when positive, so ``offset`` is ``-offset_ms``.

Word timings (enhanced LRC) become ``cueLine`` entries with ``enhanced=true``: one per line that has them, ``index``
into ``line``, the line's text as ``value``, and a cue per word with inclusive UTF-8 byte offsets into that text
(a word keeps the space after it, as the words of a line join into its text). Cues carry ``end`` only when every word
of the line has one (the last word's end is known only from a closing time stamp); lines never do (Sonara keeps no
exact line ends).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import exists, select

from sonara.models import Artist, Track, TrackArtist, TrackLyrics
from sonara.services.library import lyrics as lyrics_service
from sonara.services.library.text import fold
from sonara.services.subsonic import visibility
from sonara.services.subsonic.context import Ctx

Payload = dict[str, Any]

# ISO 639-1 → ISO 639-2/T for common languages; three-letter values pass through, anything else is "und".
LANGUAGES = {
    "af": "afr", "ar": "ara", "bg": "bul", "bn": "ben", "ca": "cat", "cs": "ces", "cy": "cym", "da": "dan",
    "de": "deu", "el": "ell", "en": "eng", "es": "spa", "et": "est", "eu": "eus", "fa": "fas", "fi": "fin",
    "fr": "fra", "ga": "gle", "gl": "glg", "he": "heb", "hi": "hin", "hr": "hrv", "hu": "hun", "hy": "hye",
    "id": "ind", "is": "isl", "it": "ita", "ja": "jpn", "ka": "kat", "ko": "kor", "la": "lat", "lt": "lit",
    "lv": "lav", "ms": "msa", "nb": "nob", "nl": "nld", "nn": "nno", "no": "nor", "pa": "pan", "pl": "pol",
    "pt": "por", "ro": "ron", "ru": "rus", "sk": "slk", "sl": "slv", "sr": "srp", "sv": "swe", "sw": "swa",
    "ta": "tam", "th": "tha", "tl": "tgl", "tr": "tur", "uk": "ukr", "ur": "urd", "vi": "vie", "zh": "zho",
}  # fmt: skip


def language(value: str | None) -> str:
    """``lang``: the stored language as ISO 639-2 (``en``, ``en-US`` → ``eng``; ``jpn`` stays), else ``und``."""
    primary = (value or "").strip().lower().replace("_", "-").split("-")[0]
    if len(primary) == 3 and primary.isascii() and primary.isalpha():
        return primary
    return LANGUAGES.get(primary, "und")


def _artist_line(track: Track) -> str:
    return ", ".join(a.name for a in track.display_artists)


def _cue_line(index: int, line: lyrics_service.Line) -> Payload | None:
    """One line's word cues; None when the line is timed as a whole."""
    if not line.words:
        return None
    ends = all(w.end_ms is not None for w in line.words)
    value = "".join(w.text for w in line.words)
    cues: list[Payload] = []
    position = 0
    for word in line.words:
        size = len(word.text.encode("utf-8"))
        if size:
            cues.append({"start": word.time_ms, "end": word.end_ms if ends else None, "value": word.text,
                         "byteStart": position, "byteEnd": position + size - 1})  # fmt: skip
        position += size
    if not cues:
        return None
    return {"index": index, "start": line.time_ms, "end": line.words[-1].end_ms if ends else None, "value": value,
            "cue": cues}  # fmt: skip


def structured(track: Track, row: TrackLyrics | None, *, enhanced: bool) -> list[Payload]:
    """``structuredLyrics`` for the track's stored lyrics: one entry (synced when the LRC has timed lines, else
    plain), or none."""
    if row is None or row.status != "found":
        return []
    head: Payload = {"displayArtist": _artist_line(track), "displayTitle": track.title,
                     "lang": language(row.language)}  # fmt: skip
    if enhanced:
        head["kind"] = "main"
    lines: Sequence[lyrics_service.Line] = lyrics_service.parse_lrc(row.synced_lrc) if row.synced_lrc else []
    if lines:
        entry: Payload = {**head, "synced": True, "offset": -int(row.offset_ms or 0),
                          "line": [{"start": line.time_ms, "value": line.text} for line in lines]}  # fmt: skip
        if enhanced:
            cue_lines = [c for c in (_cue_line(i, line) for i, line in enumerate(lines)) if c is not None]
            if cue_lines:
                entry["cueLine"] = cue_lines
        return [entry]
    plain = row.plain_text or (lyrics_service.plain_from_lrc(row.synced_lrc) if row.synced_lrc else None)
    if not plain or not plain.strip():
        return []
    return [{**head, "synced": False, "line": [{"value": text} for text in plain.split("\n")]}]


def by_song(ctx: Ctx) -> Payload:
    """``getLyricsBySongId`` (``library.view``, like the website's lyrics): ``{lyricsList: {structuredLyrics}}``."""
    ctx.require("library.view")
    track = visibility.get_visible_track(ctx, ctx.params.required("id"))
    enhanced = ctx.params.bool("enhanced")
    row = ctx.db.get(TrackLyrics, track.id)
    return {"lyricsList": {"structuredLyrics": structured(track, row, enhanced=enhanced)}}


def _plain(row: TrackLyrics) -> str | None:
    if row.plain_text and row.plain_text.strip():
        return row.plain_text
    return lyrics_service.plain_from_lrc(row.synced_lrc) if row.synced_lrc else None


def by_name(ctx: Ctx) -> Payload:
    """``getLyrics`` (``library.view``): the plain text of the best visible song with stored lyrics whose title is
    ``title`` (compared folded: case, accents and spacing aside) and, when ``artist`` is given, credited to that artist
    (primary or featured). The exact spelling of the title first, then the oldest in the library. No title, or no
    match: an empty ``lyrics`` element."""
    ctx.require("library.view")
    title = (ctx.params.str("title") or "").strip()
    artist = (ctx.params.str("artist") or "").strip()
    if not title:
        return {"lyrics": {}}
    stmt = (
        visibility.visible_tracks_query(ctx)
        .join(TrackLyrics, TrackLyrics.track_id == Track.id)
        .where(
            Track.title_normalized == fold(title)[:500],
            TrackLyrics.status == "found",
            (TrackLyrics.plain_text.isnot(None)) | (TrackLyrics.synced_lrc.isnot(None)),
        )
        .add_columns(TrackLyrics)
    )
    if artist:
        stmt = stmt.where(
            exists(
                select(TrackArtist.track_id)
                .join(Artist, Artist.id == TrackArtist.artist_id)
                .where(
                    TrackArtist.track_id == Track.id,
                    TrackArtist.role.in_(("primary", "featured")),
                    Artist.name_normalized == fold(artist)[:500],
                )
            )
        )
    stmt = stmt.order_by((Track.title == title).desc(), Track.added_at, Track.id).limit(20)
    for track, row in ctx.db.execute(stmt):
        text = _plain(row)
        if text and text.strip():
            return {"lyrics": {"artist": _artist_line(track) or None, "title": track.title, "value": text}}
    return {"lyrics": {}}


__all__ = ["LANGUAGES", "by_name", "by_song", "language", "structured"]
