"""What a guest enters and sees (decisions §8.5, §6.2; builder BQ). Who the guest is and whether they may is settled before
(``guests.enter``).

**What they enter** is stored as a :class:`GuestInput` and mapped by ``taste.from_guest``: favorite artists, genres and
answers (:func:`save`), a list of tracks or a taste document they bring (:func:`import_music`), ratings of the playlist
(:func:`rate`). Nothing is looked up in the library when it arrives: an artist that was typed stays a typed name, so no
answer can tell whether the library has them. Nothing in it is opened, fetched or run.

**What they see** is made here from scratch: titles, artists, albums and signed covers of the Blend's playlist, what they
rated themselves and how votes ended. Never ids, files, formats, how many tracks are hidden, whether something is in the
library, how many voted how, or a person. Tracks and artists are named by ``guests.ref``.

**Votes.** Where guests may vote (``permissions.guest.vote``), a rating is also their like or dislike, and they can approve or
reject what the Blend votes on. They don't veto and don't suggest.
"""

from __future__ import annotations

import csv
import hmac
import html
import json
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.text import plain_text
from sonara.core.timeutil import utcnow
from sonara.models import BlendEntry, BlendFeedback, BlendSuggestion, Genre
from sonara.services.blend import generate, items, naming, service, signals, voting
from sonara.services.blend.guests import Guest, artwork, is_address, ref, stored
from sonara.services.blend.taste import exchange
from sonara.services.blend.taste.document import GuestInput

__all__ = [
    "Imported",
    "Playlist",
    "Shown",
    "Vote",
    "for_guest",
    "import_music",
    "options",
    "playlist",
    "rate",
    "save",
    "vote",
    "votes",
]

MAX_ROWS = 500  # of a list a guest brings, and of their ratings
TASTE_FORMAT = "sonara-taste-profile"
FIRST_DECADE = 1900
LANGUAGES = (
    "en", "es", "fr", "de", "it", "pt", "nl", "sv", "no", "da", "fi", "is", "pl", "cs", "sk", "hu", "ro", "bg", "hr",
    "sr", "sl", "el", "tr", "ru", "uk", "et", "lv", "lt", "ar", "he", "fa", "hi", "ur", "ja", "ko", "zh", "yue", "th",
    "vi", "id", "ms", "fil", "sw", "af", "ca", "eu", "gl", "cy", "ga", "ka", "hy", "la",
)  # fmt: skip


# --- what they can choose from --------------------------------------------------------------------------------------


def options(db: Session) -> dict[str, Any]:
    """Sonara's own genres, decades and languages: the same on every server, whatever is in its library."""
    rows = db.execute(
        select(Genre.id, Genre.slug, Genre.name, Genre.parent_id).where(Genre.is_system.is_(True))
        .order_by(func.lower(Genre.name), Genre.slug)
    ).all()  # fmt: skip
    slugs = {row.id: row.slug for row in rows}
    return {
        "genres": [{"slug": r.slug, "name": r.name, "parent": slugs.get(r.parent_id)} for r in rows],
        "decades": list(_decades()),
        "languages": list(LANGUAGES),
    }


def _decades() -> range:
    return range(FIRST_DECADE, utcnow().year + 1, 10)


def genre_slugs(db: Session, ids: Iterable[uuid.UUID]) -> list[str]:
    """The slugs of the genres a guest chose (ones that are gone are left out)."""
    wanted = list(ids)
    found = dict(db.execute(select(Genre.id, Genre.slug).where(Genre.id.in_(wanted))).all()) if wanted else {}
    return [found[i] for i in wanted if i in found]


# --- what they enter ------------------------------------------------------------------------------------------------


def _store(db: Session, guest: Guest, changes: Mapping[str, Any]) -> None:
    """Put new parts into what the guest entered. The first time the playlist is out of date as if somebody joined, later as
    after any change of taste."""
    before = stored(guest.row)
    try:
        after = GuestInput.model_validate({**before.model_dump(), **changes})
    except ValidationError as exc:  # everything was checked before; this is the last door
        raise ValidationFailed({"music": ["This can't be used."]}) from exc
    if after == before:
        return
    guest.row.taste = after.model_dump(mode="json")
    db.flush()
    last = guest.blend.last_generated_at
    fresh = before.empty or last is None or last < guest.member.joined_at
    service.mark_dirty(db, [guest.blend.id], "join" if fresh else "taste")


def _words(value: str, limit: int) -> str:
    """A title or a name from outside as one line of text. What looks like a tag stays what it is: songs are called
    ``<3``, and this is never markup anywhere."""
    return plain_text(html.escape(html.unescape(value), quote=False), limit)


def artist_ref(guest: Guest, name: str, artist_id: object | None) -> str:
    return ref(guest.member.id, "artist", artist_id if artist_id is not None else f"name:{name.casefold()}")


def save(
    db: Session,
    guest: Guest,
    *,
    artists: Sequence[tuple[str, str | None]] | None = None,
    genres: Sequence[str] | None = None,
    answers: Mapping[str, Any] | None = None,
    clear: Iterable[Literal["list", "profile", "ratings"]] = (),
) -> None:
    """Store what the guest chose; parts that are None stay. ``artists``: names, with the ``ref`` of those picked from the
    playlist. A ``ref`` that isn't known (anymore) makes it a typed name, without a word about it."""
    changes: dict[str, Any] = {}
    if artists is not None:
        known = _known_artists(db, guest) if any(given for _, given in artists) else {}
        chosen: dict[str, dict[str, Any]] = {}
        for typed, given in artists:
            name, artist_id = known.get(given or "", (typed, None))
            name = _words(name, 200)
            if not name:
                raise ValidationFailed({"artists": ["Enter a name."]})
            chosen.setdefault(name.casefold(), {"name": name, "id": artist_id})
        changes["artists"] = list(chosen.values())
    if genres is not None:
        changes["genres"] = _genre_ids(db, genres)
    if answers is not None:
        changes["answers"] = _answers(answers)
    for part in clear:
        if part == "list":
            changes["tracks"] = []
        elif part == "profile":
            changes["document"] = None
        else:
            changes["ratings"] = []
            _forget_reactions(db, guest)
    if changes:
        _store(db, guest, changes)


def _genre_ids(db: Session, slugs: Sequence[str]) -> list[uuid.UUID]:
    """Sonara's own genres by slug. Others tell about this library, so for guests they don't exist."""
    wanted = list(dict.fromkeys(slugs))
    rows = db.execute(select(Genre.slug, Genre.id).where(Genre.slug.in_(wanted), Genre.is_system.is_(True)))
    found = dict(rows.all())
    if len(found) != len(wanted):
        raise ValidationFailed({"genres": ["Choose from the genres shown."]})
    return [found[slug] for slug in wanted]


def _answers(given: Mapping[str, Any]) -> dict[str, Any]:
    decades, languages = set(given.get("decades") or []), set(given.get("languages") or [])
    errors: dict[str, list[str]] = {}
    if not decades <= set(_decades()):
        errors["answers.decades"] = ["Choose from the decades shown."]
    if not languages <= set(LANGUAGES):
        errors["answers.languages"] = ["Choose from the languages shown."]
    if errors:
        raise ValidationFailed(errors)
    return {**given, "decades": sorted(decades), "languages": sorted(languages)}


# --- a list they bring ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Imported:
    """``tracks``: rows taken over; ``skipped``: rows without a title, twice, or past the first 500."""

    kind: Literal["list", "profile"]
    tracks: int = 0
    skipped: int = 0


def import_music(db: Session, guest: Guest, text: str) -> Imported:
    """Take over a list of tracks (plain text, CSV or M3U: titles and artists only) or a taste document somebody downloaded
    from their own Sonara. It replaces the one before. Addresses and paths in it are dropped."""
    text = text.replace("\x00", " ").lstrip("\ufeff").strip()
    if not text:
        raise ValidationFailed({"text": ["Paste a list or choose a file."]})
    if text.startswith(("{", "[")):
        _store(db, guest, {"document": _document(text)})
        return Imported("profile")
    rows = _rows(text)
    taken: dict[tuple[str, str], dict[str, str | None]] = {}
    for title, artist in rows:
        if title and len(taken) < MAX_ROWS:
            taken.setdefault(
                (title.casefold(), artist.casefold()), {"title": title, "artist": artist or None}
            )
    if not taken:
        raise ValidationFailed(
            {"text": ["There are no tracks in this list. Write one per line: Artist - Title."]}
        )
    _store(db, guest, {"tracks": list(taken.values())})
    return Imported("list", tracks=len(taken), skipped=len(rows) - len(taken))


def _document(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict) or data.get("format") != TASTE_FORMAT:
        raise ValidationFailed({"text": ["This isn't a list of tracks or a Sonara taste profile."]})
    return exchange.parse(text)


def _rows(text: str) -> list[tuple[str, str]]:
    """Title and artist of every row."""
    from sonara.services.imports import parsers

    first = text.split("\n", 1)[0].casefold()
    try:
        if first.startswith("#extm3u"):
            parsed = parsers.parse_m3u(text, name="list")
        elif _is_table(first):
            parsed = parsers.parse_csv(text, name="list")
        else:
            parsed = parsers.parse_text(text, name="list")
    except csv.Error:
        raise ValidationFailed({"text": ["This table can't be read. Save it as CSV again."]}) from None
    except ValidationFailed as exc:  # the parsers speak of a file
        fields = (exc.details or {}).get("fields") or {}
        raise ValidationFailed({"text": next(iter(fields.values()), ["This list can't be read."])}) from None
    return [
        ("" if is_address(entry.title) else _words(entry.title, 500), _words(", ".join(entry.artists), 500))
        for entry in parsed.entries
    ]


_TITLE_COLUMNS = frozenset({"track name", "title", "name", "song", "track"})


def _is_table(first_line: str) -> bool:
    cells = {cell.strip().strip('"') for cell in re.split(r"[,;\t]", first_line)}
    return len(cells) > 1 and bool(cells & _TITLE_COLUMNS)


# --- the playlist ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Shown:
    """One recording as a guest sees it (``artists``: ``(name, ref)``). ``key`` and ``source``, the Blend's row it comes
    from, stay on the server."""

    ref: str
    title: str
    artists: tuple[tuple[str, str], ...]
    album: str | None
    cover: str | None
    duration_ms: int | None
    key: str
    source: Any


def _shown(guest: Guest, item: items.BlendItem, source: Any) -> Shown:
    mine = ref(guest.member.id, "track", item.key)
    if item.track is not None:
        track = item.track
        return Shown(
            mine, track.title, tuple((a.name, artist_ref(guest, a.name, a.id)) for a in track.artists),
            track.album.title if track.album is not None else None,
            artwork(uuid.UUID(track.artwork_url.rsplit("/", 1)[-1])) if track.artwork_url else None,
            track.duration_ms, item.key, source,
        )  # fmt: skip
    about = item.reference or {}
    name = about.get("artist")
    return Shown(
        mine, about.get("title") or "Unknown title", ((name, artist_ref(guest, name, None)),) if name else (),
        about.get("album"), None, item.row.duration_ms, item.key, source,
    )  # fmt: skip


def _resolve(db: Session, guest: Guest, rows: Sequence[Any]) -> list[items.BlendItem]:
    """Rows with recording columns under the guest's restrictions, without reasons (those speak of people)."""
    asked = [replace(items.EntryRow.of(r), reason=None, sources={}) for r in rows]
    return items.resolve(db, guest.viewer, guest.blend, asked, people=naming.People()).items


def _show(db: Session, guest: Guest, rows: Sequence[Any]) -> list[Shown]:
    """Rows as this guest may see them. What the restrictions hide is left out without a trace."""
    return [_shown(guest, item, rows[item.index]) for item in _resolve(db, guest, rows)]


def _known_artists(db: Session, guest: Guest) -> dict[str, tuple[str, str | None]]:
    """``ref → (name, artist id)`` of every artist this guest was shown: in the playlist, or chosen before."""
    known = {
        artist_ref(guest, a.name, a.id): (a.name, str(a.id) if a.id else None)
        for a in stored(guest.row).artists
    }
    for item in _resolve(db, guest, generate.current(db, guest.blend)):
        for a in item.track.artists if item.track is not None else ():
            known[artist_ref(guest, a.name, a.id)] = (a.name, str(a.id))
    return known


@dataclass(frozen=True)
class Playlist:
    """``ratings``: the guest's own, by recording key; ``next``: where to go on (None: that was all)."""

    tracks: list[Shown]
    ratings: Mapping[str, int]
    next: int | None


def playlist(db: Session, guest: Guest, *, after: int = 0, limit: int = 50) -> Playlist:
    """The Blend's playlist as it stands, ``limit`` rows at a time."""
    entries = generate.current(db, guest.blend)
    more = after + limit < len(entries)
    return Playlist(
        _show(db, guest, entries[after : after + limit]),
        {r.key: r.rating for r in stored(guest.row).ratings},
        after + limit if more else None,
    )


def for_guest(guest: Guest, track: Shown) -> bool:
    """Whether a track is there (also) because of what this guest entered."""
    sources = getattr(track.source, "sources", None) or {}
    return str(guest.member.id) in {str(m) for m in sources.get("members") or []}


def _pick(db: Session, guest: Guest, rows: Iterable[Any], track_ref: str) -> Shown | None:
    """The row with this ``ref``, if the guest may see it."""
    given = track_ref.encode()
    for row in rows:
        if hmac.compare_digest(ref(guest.member.id, "track", row.recording_key).encode(), given):
            shown = _show(db, guest, [row])
            if shown:
                return shown[0]
    return None


def rate(db: Session, guest: Guest, track_ref: str, rating: int | None) -> None:
    """Rate a track of the playlist from 1 to 5 (None: take it back). It counts as the guest's taste and, where guests may
    vote, as their vote: 4 and 5 for the track, 1 and 2 against it."""
    track = _pick(db, guest, generate.current(db, guest.blend), track_ref)
    if track is None:
        raise NotFound("This track isn't in the playlist anymore.")
    before = stored(guest.row)
    others = [r.model_dump() for r in before.ratings if r.key != track.key]
    mine = [{"key": track.key, "rating": rating}] if rating is not None else []
    after = GuestInput.model_validate({**before.model_dump(), "ratings": [*others[-(MAX_ROWS - 1) :], *mine]})
    if after == before:
        return
    guest.row.taste = after.model_dump(mode="json")
    db.flush()
    if guest.can_vote:
        _put(
            db, guest, track, "reaction", {1: "dislike", 2: "dislike", 4: "like", 5: "love"}.get(rating or 0)
        )
    service.mark_dirty(db, [guest.blend.id], "taste" if before.empty else "feedback")


# --- votes ----------------------------------------------------------------------------------------------------------


def _put(
    db: Session, guest: Guest, track: Shown, aspect: Literal["reaction", "approval"], value: str | None
) -> None:
    """Store a guest's vote among the Blend's feedback, like everybody's (None: take it back)."""
    row = db.scalar(
        select(BlendFeedback).where(
            BlendFeedback.blend_id == guest.blend.id, BlendFeedback.member_id == guest.member.id,
            BlendFeedback.recording_key == track.key, BlendFeedback.aspect == aspect,
        )
    )  # fmt: skip
    if (row.value if row is not None else None) == value:
        return
    if row is None:
        source = track.source
        db.add(BlendFeedback(
            blend_id=guest.blend.id, member_id=guest.member.id, aspect=aspect, value=value, anonymous=guest.unnamed,
            recording_key=track.key, track_id=source.track_id, external_recording_id=source.external_recording_id,
            title=source.title, artist=source.artist, album=source.album, duration_ms=source.duration_ms,
        ))  # fmt: skip
    elif value is None:
        db.delete(row)
    else:
        row.value, row.anonymous = value, guest.unnamed
    db.flush()
    signals.send(db, guest.blend, "feedback_changed", recording_key=track.key, anonymous=guest.unnamed)


def _forget_reactions(db: Session, guest: Guest) -> None:
    db.execute(
        delete(BlendFeedback).where(
            BlendFeedback.member_id == guest.member.id, BlendFeedback.aspect == "reaction"
        )
    )


Outcome = Literal["open", "in", "out", "undecided"]
_OUTCOMES: dict[str, Outcome] = {"approved": "in", "rejected": "out", "expired": "undecided"}


@dataclass(frozen=True)
class Vote:
    """Something that is or was voted on. ``vote``: the guest's own (``approve``, ``reject`` or None). ``outcome``:
    ``open``, ``in``, ``out`` or ``undecided`` (nobody decided in time). ``version``: another version of a track in the
    playlist."""

    track: Shown
    vote: str | None
    outcome: Outcome
    version: bool


def _open_rows(db: Session, guest: Guest) -> list[BlendSuggestion | BlendEntry]:
    """What is being voted on now: suggestions, and the playlist's own tracks where the Blend votes on those."""
    rows: list[BlendSuggestion | BlendEntry] = list(
        db.scalars(
            select(BlendSuggestion)
            .where(BlendSuggestion.blend_id == guest.blend.id, BlendSuggestion.status == "pending")
            .order_by(BlendSuggestion.created_at.desc(), BlendSuggestion.id)
            .limit(100)
        )
    )
    if guest.settings.voting.applies_to != "suggestions":
        suggested = {r.recording_key for r in rows}
        rows += [e for e in generate.current(db, guest.blend) if e.recording_key not in suggested]
    if not rows:
        return []
    states = voting.state(db, guest.blend, [r.recording_key for r in rows])
    return [r for r in rows if (state := states.get(r.recording_key)) is not None and state.state == "open"]


def votes(db: Session, guest: Guest) -> list[Vote]:
    """What this guest can vote on, and how what they voted on ended: outcomes only, never how many voted how, or who."""
    if not guest.can_vote:
        return []
    mine = dict(
        db.execute(
            select(BlendFeedback.recording_key, BlendFeedback.value).where(
                BlendFeedback.member_id == guest.member.id, BlendFeedback.aspect == "approval"
            )
        ).all()
    )
    still_open = _show(db, guest, _open_rows(db, guest))
    out = [Vote(t, mine.get(t.key), "open", _is_version(t)) for t in still_open]
    if mine:
        decided = db.scalars(
            select(BlendSuggestion)
            .where(BlendSuggestion.blend_id == guest.blend.id, BlendSuggestion.status.in_(list(_OUTCOMES)),
                   BlendSuggestion.recording_key.in_(list(mine)),
                   BlendSuggestion.decided_at >= guest.member.joined_at)
            .order_by(BlendSuggestion.decided_at.desc(), BlendSuggestion.id)
            .limit(50)
        ).all()  # fmt: skip
        listed = {t.key for t in still_open}
        for track in _show(db, guest, decided):
            if track.key not in listed:  # the latest decision on a recording
                listed.add(track.key)
                out.append(Vote(track, mine[track.key], _OUTCOMES[track.source.status], _is_version(track)))
    return out


def _is_version(track: Shown) -> bool:
    return getattr(track.source, "kind", None) == "version"


def vote(db: Session, guest: Guest, track_ref: str, value: Literal["approve", "reject"] | None) -> None:
    """Vote on something that is open (None: take the vote back)."""
    if not guest.can_vote:
        raise Conflict("Guests can't vote in this Blend.")
    track = _pick(db, guest, _open_rows(db, guest), track_ref)
    if track is None:
        raise NotFound("This vote is over.")
    _put(db, guest, track, "approval", value)
    service.mark_dirty(db, [guest.blend.id], "feedback")
