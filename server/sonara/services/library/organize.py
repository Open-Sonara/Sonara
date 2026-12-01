"""Render the library organization template into a safe relative path.

The version placeholders (``{version_type}``, ``{original_artist}``, ``{original_title}``, ``{performing_artist}``,
``{remix_artist}``, ``{editor}``, ``{composition_id}``) of a track in the catalog come from the database
(:func:`version_values`: confirmed version types, credits, the composition and the recording an edit was made from);
what the title says only fills what the database doesn't know. A file that isn't catalogued yet (the Inbox, a
download) only has its title, tags and what its source says.

``version_templates`` (library settings) give recordings of a version type their own folders, for example
``nightcore: "{original_artist}/Nightcore/{title}"``: the template of the track's main version type wins over the
library's template. Originals, and versions without a template of their own, keep the library's template (by
default the album artist and release). Nothing moves until someone organizes a file.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sonara.core.paths import sanitize_component

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import Track

VERSION_KEYS = ("version_type", "original_artist", "original_title", "performing_artist", "remix_artist", "editor",
                "composition_id")  # fmt: skip

_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")
_EDGE_SEPARATORS = re.compile(r"^[\s\-_.,]+|[\s\-_,]+$")
_DUPLICATE_SEPARATORS = re.compile(r"(\s[-_]\s)(\s*[-_]\s)+")


def template_values(
    *,
    artist: str | None,
    album_artist: str | None,
    album: str | None,
    title: str,
    year: int | None = None,
    disc: int | None = None,
    total_discs: int | None = None,
    track: int | None = None,
    genre: str | None = None,
    recording_id: str | None = None,
    language: str | None = None,
    codec: str | None = None,
    bitrate: int | None = None,
    source: str | None = None,
    date_added: str | None = None,
    versions: dict[str, str] | None = None,
) -> dict[str, str]:
    """Placeholder values. ``versions`` adds the version placeholders (``{version_type}``, ``{original_artist}``,
    ``{original_title}``, ``{performing_artist}``, ``{remix_artist}``, ``{editor}``, ``{composition_id}``); when it
    is not given they are worked out from the title (empty for originals, so "{version_type}/" folders vanish)."""
    from sonara.services.versions.detect import template_fields

    version = versions if versions is not None else template_fields(title, [artist] if artist else [])
    if "version_slug" not in version:
        version = {**version, "version_slug": version_slug(title) or ""}
    disc_track = ""
    if track:
        disc_track = f"{disc}-{track:02d}" if disc and (total_discs or 1) > 1 else f"{track:02d}"
    return {
        "track_number": f"{track:02d}" if track else "",
        "disc_number": str(disc) if disc else "",
        "decade": f"{year // 10 * 10}s" if year else "",
        "primary_genre": genre or "",
        "language": language or "",
        "codec": codec or "",
        "bitrate": f"{bitrate} kbps" if bitrate else "",
        "source": source or "",
        "date_added": date_added or "",
        "artist": artist or "Unknown Artist",
        "album_artist": album_artist or artist or "Unknown Artist",
        "album": album or "Singles",
        "title": title,
        "year": str(year) if year else "",
        "disc": str(disc) if disc else "",
        "track": f"{track:02d}" if track else "",
        "disc_track": disc_track,
        "genre": genre or "",
        "recording_id": recording_id or "",
        **{key: version.get(key, "") for key in (*VERSION_KEYS, "version_slug")},
    }


def template_for_version(templates: dict[str, str] | None, slug: str | None, default: str) -> str:
    """The template of the version type ``slug`` when one is set (``version_templates``), else ``default``."""
    return (templates or {}).get(slug or "", "") or default


def version_slug(title: str, tags: dict[str, object] | None = None) -> str | None:
    """The main version type a file's title (or tags) names, for files that aren't in the catalog yet."""
    from sonara.services.versions import detect

    return detect.main_type(
        detect.parse(title).slugs | {d.slug for d in detect.from_tags(tags or {}).versions}
    )


def version_values(db: Session, track: Track) -> dict[str, str]:
    """The version placeholders of a catalogued track, from the database; the title fills only the gaps.

    * ``version_type``: the main kind among its confirmed version types (the title's, minus types someone
      rejected, while none is confirmed); empty for originals. ``version_slug`` (not a placeholder) is its slug.
    * ``original_artist`` / ``original_title``: from its confirmed composition (the composition's original artist
      and title), else the recording it was made from (a confirmed ``derived_from`` link), else an
      ``original_artist`` credit; only for versions.
    * ``performing_artist``: who the performance is credited to, as statistics credit it (a nightcore edit: the
      original performers; a cover: its performer).
    * ``remix_artist`` / ``editor``: its remixer and editor credits.
    * ``composition_id``: its confirmed composition's MusicBrainz work id, else Sonara's composition id.
    """
    from sqlalchemy import select

    from sonara.models import (
        Artist,
        Composition,
        RecordingArtistCredit,
        RecordingRelationship,
        RecordingVersionAssignment,
    )
    from sonara.models import Track as TrackModel
    from sonara.services import statistics as stats
    from sonara.services.versions import detect
    from sonara.services.versions.service import types_map

    audio = track.primary_audio_file
    tags = dict(audio.tags_raw or {}) if audio is not None else {}
    artists = [a.name for a in track.primary_artists] or [a.name for a in track.display_artists]
    parsed = detect.template_fields(track.title, artists, tags)

    assigned = db.execute(select(RecordingVersionAssignment.version_slug, RecordingVersionAssignment.status)
                          .where(RecordingVersionAssignment.track_id == track.id)).all()  # fmt: skip
    confirmed = {slug for slug, status in assigned if status == "confirmed"}
    rejected = {slug for slug, status in assigned if status == "rejected"}
    titled = detect.parse(track.title).slugs | detect.from_tags(tags).slugs
    slug = detect.main_type(confirmed) if confirmed else detect.main_type(titled - rejected)
    if slug is not None:
        known = types_map(db).get(slug)
        name = detect.NAMES.get(slug) or (known.name if known else slug.replace("_", " ").title())
    else:
        name = ""

    credits: dict[str, list[str]] = {}
    for role, credit_name in db.execute(select(RecordingArtistCredit.role, RecordingArtistCredit.name)
                                        .where(RecordingArtistCredit.track_id == track.id)
                                        .order_by(RecordingArtistCredit.position, RecordingArtistCredit.name)):  # fmt: skip
        credits.setdefault(role, []).append(credit_name)

    links = db.execute(select(RecordingRelationship.kind, RecordingRelationship.composition_id,
                              RecordingRelationship.related_track_id)
                       .where(RecordingRelationship.track_id == track.id, RecordingRelationship.status == "confirmed")
                       .order_by(RecordingRelationship.confidence.desc())).all()  # fmt: skip
    composition = next((db.get(Composition, c) for k, c, _ in links if k == "recording_of" and c), None)
    source = next((db.get(TrackModel, r) for k, _, r in links if k == "derived_from" and r), None)

    original_artist = original_title = ""
    if slug is not None:
        if composition is not None:
            original_artist = composition.original_artist_name or ""
            original_title = composition.title
        if not original_artist and source is not None:
            original_artist = ", ".join(a.name for a in source.primary_artists)
        if not original_title and source is not None:
            original_title = detect.parse(source.title).base_title or source.title
        original_artist = (
            original_artist or ", ".join(credits.get("original_artist", [])) or parsed["original_artist"]
        )
        original_title = original_title or parsed["original_title"]

    credited = stats.credited_artists(select(TrackModel.id).where(TrackModel.id == track.id))
    performer_ids = set(db.scalars(select(credited.c.artist_id)))
    names = dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(performer_ids))).all())
    order: list[uuid.UUID] = [a.id for a in track.primary_artists]
    order += [a.id for a in source.primary_artists] if source is not None else []
    performing = [
        names[i] for i in dict.fromkeys([*order, *sorted(names, key=lambda i: names[i])]) if i in names
    ]

    work_id = ""
    if composition is not None:
        work_id = str(composition.musicbrainz_work_id or composition.id)
    return {
        "version_type": name,
        "version_slug": slug or "",
        "original_artist": original_artist,
        "original_title": original_title,
        "performing_artist": ", ".join(performing) or parsed["performing_artist"],
        "remix_artist": ", ".join(credits.get("remixer", [])) or parsed["remix_artist"],
        "editor": ", ".join(credits.get("editor", [])) or parsed["editor"],
        "composition_id": work_id,
    }


def upload_values(title: str, artist: str | None, edit: Any | None, uploader: str | None) -> dict[str, str]:
    """The version placeholders of a download: its title, and what the upload says about the song an edit was made
    from (``upload_source.EditSource``: the original artist; the channel is the editor)."""
    from sonara.services.versions import detect

    values = detect.template_fields(title, [artist] if artist else [])
    values["version_slug"] = version_slug(title) or ""
    if edit is not None:
        values["version_slug"] = values["version_slug"] or edit.kind
        values["version_type"] = values["version_type"] or edit.label
        values["original_title"] = edit.title
        if edit.artist:
            values["original_artist"] = edit.artist
        channel = re.sub(r"\s+-\s+topic$", "", uploader or "", flags=re.IGNORECASE).strip()
        if channel and channel.casefold() != (edit.artist or "").casefold():
            values["editor"] = values["editor"] or channel
    return values


def render(template: str, values: dict[str, str], extension: str) -> str:
    """Render ``template`` (validated by LibrarySettings) to a relative POSIX path with ``extension``.

    Empty placeholders are removed together with dangling separators ("{disc_track} - {title}" with no
    track number becomes just the title); each segment is sanitized for every major filesystem.
    """
    template = template.removesuffix(".{ext}")  # the real extension is always appended
    segments = [s for s in template.replace("\\", "/").split("/") if s.strip()]
    rendered: list[str] = []
    for index, segment in enumerate(segments):
        text = _PLACEHOLDER.sub(lambda m: values.get(m.group(1), ""), segment)
        text = _DUPLICATE_SEPARATORS.sub(r"\1", text)
        text = _EDGE_SEPARATORS.sub("", text).strip()
        is_last = index == len(segments) - 1
        if not text and not is_last:
            continue
        rendered.append(sanitize_component(text or values.get("title", "") or "Untitled", max_bytes=200))
    ext = extension.lstrip(".").lower()
    rendered[-1] = f"{rendered[-1]}.{ext}"
    return "/".join(rendered)


def unique_path(root: Path, relative: str) -> str:
    """Append " (2)", " (3)", … to the file name until it does not collide with an existing file."""
    candidate = relative
    stem, dot, ext = relative.rpartition(".")
    counter = 2
    while (root / candidate).exists():
        candidate = f"{stem} ({counter}){dot}{ext}"
        counter += 1
    return candidate
