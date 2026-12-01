"""The song an uploaded edit was made from: what a nightcore (sped up, slowed…) upload says about its original.

Edit channels usually credit the original in the video title or description ("「Nightcore」 Sweet but Psycho - Ava
Max", "Artist ➥ Ava Max", "✔ Ava Max - Sweet But Psycho"). YouTube's own "Music" card isn't available to Sonara
(yt-dlp doesn't read it), so this reads what the uploader wrote:

1. Labelled lines in the description ("Artist: …", "Song ➥ …", "Original: Artist - Song").
2. The video title without its edit decorations: "Song - Artist" or "Artist - Song". Which side is the artist is
   settled by the description (a line naming one of them with the other), by an artist already in the library, and
   otherwise by the usual "Artist - Song" order.
3. A title alone ("Nightcore - Sweet But Psycho") takes its artist from a description line "Artist - Song" whose
   song matches.

The download is then titled "Song (Nightcore)" and credited to the original artist (an edit keeps the original
performance); the channel is credited as the editor. Version detection and original-recording discovery take it
from there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.services.library.text import fold
from sonara.services.versions import detect

EDIT_TYPES = ("nightcore", "daycore", "slowed_reverb", "sped_up", "slowed", "8d_audio")
LABELS = {"nightcore": "Nightcore", "daycore": "Daycore", "slowed_reverb": "Slowed + Reverb", "sped_up": "Sped Up",
          "slowed": "Slowed", "8d_audio": "8D Audio"}  # fmt: skip
MAX_NAME = 120
_SEPARATORS = re.compile(r"\s+[-–—]\s+")  # noqa: RUF001
_ARROWS = r"[:：➥➜➤→>»\-–—|•=~]+"  # noqa: RUF001
_ARTIST_LINE = re.compile(
    r"^\W*(?:original\s+)?(?:artists?|singers?|vocals?|vocalists?|performed\s+by|band)\s*"
    + _ARROWS
    + r"\s*(.+)$",
    re.IGNORECASE,
)
_SONG_LINE = re.compile(
    r"^\W*(?:original\s+)?(?:songs?|song\s+name|titles?|tracks?)\s*" + _ARROWS + r"\s*(.+)$", re.IGNORECASE
)
_ORIGINAL_LINE = re.compile(
    r"^\W*original(?:\s+song|\s+track|\s+version)?\s*" + _ARROWS + r"\s*(.+)$", re.IGNORECASE
)
_DECOR = re.compile(r"^[\W_]+|[\W_]+$")  # symbols around a name: ♡ ✔ ★ ~ …
_URL = re.compile(r"https?://|www\.", re.IGNORECASE)
# "Song - Artist Lyrics", "Song - Artist | HD": noise at the very end only (a song may be called "Audio").
_TRAILING_NOISE = re.compile(r"[\s|]*\b(?:lyrics?|lyric\s+video|hd|hq|4k)\W*$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class EditSource:
    kind: str  # one of EDIT_TYPES
    title: str  # the original song's title
    artist: str | None  # the original artist, when the upload names one
    evidence: str  # description | title | library | order

    @property
    def label(self) -> str:
        return LABELS[self.kind]

    def track_title(self) -> str:
        """The download's title: the song with the kind of edit, "Sweet but Psycho (Nightcore)"."""
        return self.title if self.label.lower() in self.title.lower() else f"{self.title} ({self.label})"


def _clean(text: str | None) -> str:
    if not text:
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    return _DECOR.sub("", text).strip()


def _name(text: str | None) -> str | None:
    """A plausible artist or song name (not a link, not empty, not a sentence)."""
    value = _clean(text)
    if not value or _URL.search(value) or len(value) > MAX_NAME or not re.search(r"\w", value):
        return None
    return value


def _leads_with_edit(title: str) -> bool:
    """ "Nightcore - Song - Artist", "「Nightcore」 Song - Artist": the edit word takes the artist's place, so what
    follows is usually "Song - Artist" (a trailing "(sped up)" keeps the usual "Artist - Song")."""
    text = title.strip()
    if detect._PREFIX.match(text):
        return True
    first = detect._BRACKETED.match(text)
    return bool(
        first and any(rule.search(first.group(1)) for slug, rule in detect._RULES if slug in EDIT_TYPES)
    )


def edit_kind(title: str, uploader: str | None = None) -> str | None:
    slugs = detect.parse(title, origin="source_title").slugs
    for kind in EDIT_TYPES:
        if kind in slugs:
            return kind
    if uploader and re.search(r"\bnightcore\b", uploader, re.IGNORECASE) and not slugs:
        return "nightcore"  # a nightcore channel that leaves the word out of its titles
    return None


def _title_parts(title: str) -> list[str]:
    """The video title without edit decorations and noise, split at " - " (1 or 2 parts expected)."""
    _, rest = detect.decorations(title)
    rest = _TRAILING_NOISE.sub("", rest)
    parts = [p for p in (_name(x) for x in _SEPARATORS.split(rest)) if p]
    for kind in EDIT_TYPES:  # a leftover "Nightcore" part ("Song - Nightcore")
        parts = [p for p in parts if fold(p) not in (kind.replace("_", " "), fold(LABELS[kind]))]
    return parts


def _description_pairs(description: str | None) -> tuple[str | None, str | None, list[tuple[str, str]]]:
    """(labelled artist, labelled song, "A - B" lines) from a description."""
    artist = song = None
    pairs: list[tuple[str, str]] = []
    for raw in (description or "").splitlines()[:80]:
        line = raw.strip()
        if not line or _URL.search(line):
            continue
        if artist is None and (m := _ARTIST_LINE.match(line)):
            artist = _name(m.group(1))
            continue
        if song is None and (m := _SONG_LINE.match(line)):
            value = m.group(1)
            parts = _SEPARATORS.split(value, maxsplit=1)
            if len(parts) == 2 and artist is None:  # "Song: Artist - Title"
                artist, song = _name(parts[0]), _name(parts[1])
            else:
                song = _name(value)
            continue
        if m := _ORIGINAL_LINE.match(line):
            parts = _SEPARATORS.split(m.group(1), maxsplit=1)
            if len(parts) == 2 and (a := _name(parts[0])) and (b := _name(parts[1])):
                pairs.insert(0, (a, b))
            continue
        parts = _SEPARATORS.split(line, maxsplit=1)
        if len(parts) == 2 and (a := _name(parts[0])) and (b := _name(parts[1])):
            pairs.append((a, b))
    return artist, song, pairs


def _same(a: str, b: str) -> bool:
    return detect.title_key(a) == detect.title_key(b) or fold(a) == fold(b)


def _library_artist(db: Session | None, name: str) -> bool:
    if db is None:
        return False
    from sonara.models import Artist

    return db.scalar(select(Artist.id).where(Artist.name_normalized == fold(name)).limit(1)) is not None


def from_upload(
    title: str, description: str | None, uploader: str | None, *, db: Session | None = None
) -> EditSource | None:
    """The original behind an edit upload, or None when the upload isn't an edit (or names nothing usable)."""
    kind = edit_kind(title, uploader)
    if kind is None:
        return None
    song_first = _leads_with_edit(title) or not (
        detect.parse(title, origin="source_title").slugs & set(EDIT_TYPES)
    )
    labelled_artist, labelled_song, pairs = _description_pairs(description)
    parts = _title_parts(title)
    if labelled_artist and labelled_song:
        return EditSource(kind, labelled_song, labelled_artist, "description")
    if len(parts) >= 2:
        a, b = parts[0], " - ".join(parts[1:])
        named: list[tuple[str, str | None]] = [(labelled_artist, None)] if labelled_artist else []
        for who, what in named + [(x, y) for x, y in pairs]:
            if _same(who, a) and (what is None or _same(what, b)):
                return EditSource(kind, b, a, "description")
            if _same(who, b) and (what is None or _same(what, a)):
                return EditSource(kind, a, b, "description")
        if labelled_song:
            if _same(labelled_song, a):
                return EditSource(kind, a, b, "description")
            if _same(labelled_song, b):
                return EditSource(kind, b, a, "description")
        if _library_artist(db, b) and not _library_artist(db, a):
            return EditSource(kind, a, b, "library")
        if _library_artist(db, a) and not _library_artist(db, b):
            return EditSource(kind, b, a, "library")
        if song_first:  # "Nightcore - Song - Artist", or a nightcore channel's "Song - Artist"
            return EditSource(kind, a, b, "order")
        return EditSource(kind, b, a, "order")  # "Artist - Song (Sped Up)"
    song = labelled_song or (parts[0] if parts else None)
    if not song:
        return None
    artist = labelled_artist
    if artist is None:
        artist = next((x for x, y in pairs if _same(y, song)), None) or next(
            (y for x, y in pairs if _same(x, song)), None
        )
    return EditSource(kind, song, artist, "description" if artist else "title")


def credit(db: Session, track_id: object, source: EditSource, uploader: str | None) -> None:
    """Credit the original artist and the channel that made the edit (left alone when credits are locked)."""
    from sonara.services.versions import service

    if service._locked(db, track_id, "credits"):  # type: ignore[arg-type]
        return
    evidence = f"the upload's {source.evidence}"
    if source.artist:
        service._add_credit(db, track_id, source.artist, "original_artist", "source", evidence=evidence)  # type: ignore[arg-type]
    channel = _clean(re.sub(r"\s+-\s+topic$", "", uploader or "", flags=re.IGNORECASE))
    if channel and (source.artist is None or fold(channel) != fold(source.artist)):
        service._add_credit(db, track_id, channel, "editor", "source",  # type: ignore[arg-type]
                            evidence="the channel that uploaded the edit")  # fmt: skip
    db.flush()


# Providers whose "uploader" is the account that posted the item (elsewhere it repeats the artist).
UPLOADER_PROVIDERS = ("youtube", "soundcloud")


def credit_uploader(db: Session, track_id: object, uploader: str | None) -> bool:
    """Credit who uploaded a download or subscription item (role ``uploader``, origin ``source``). An uploader is
    never a performer by itself (§48.4); this keeps the name without making it one. Left alone when credits are
    locked."""
    from sonara.services.versions import service

    name = re.sub(r"\s+", " ", uploader or "").strip()
    if not name or service._locked(db, track_id, "credits"):  # type: ignore[arg-type]
        return False
    added = service._add_credit(db, track_id, name, "uploader", "source", evidence="the source's uploader")  # type: ignore[arg-type]
    db.flush()
    return added
