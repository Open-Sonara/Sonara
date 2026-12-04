"""Stable identity strings (§51.5, §51.44): never filenames, titles or storage paths.

``identity_key`` names an *expected recording*: the same string wherever that recording is wanted, so recording
matches (``recording_matches``) and missing recordings (``missing_recordings``) are shared by every collection and
person. The strongest identifier wins:

    mbrec:<musicbrainz recording uuid>
    isrc:<ISRC, 12 characters, upper case>
    ext:<external_recordings uuid>
    comp:<composition uuid>[:v=<version slugs, sorted, joined by +>]
    pos:<release edition uuid>:<disc>:<position>        (a tracklist position without recording identifiers)
    track:<tracks uuid>                                  (an owned recording chosen by hand, with no identifier)

A version suffix ``:v=…`` is added only to composition identities (a recording identity is already one version).
Callers pass only identifiers they trust: a MusicBrainz recording id read from an ID3 "MusicBrainz Release Track Id"
tag (trap T1) is not one. Because one recording can be known by its MusicBrainz id in one place and only by its ISRC
in another, code that creates a missing recording also looks for an existing row by ``isrc`` and
``musicbrainz_recording_id`` before inserting (``missing.ensure``).

``requirement_key`` is stable *per collection*, so catalog refreshes update requirements in place: a tracklist
position keeps its ``pos:`` key even after its recording's MusicBrainz id is learned; other requirements use their
identity key (videos: ``video:<kind>:<identity>``).

Keys longer than their column (200 / 240 characters) are replaced by ``sha:<sha256 hex>`` of the long form.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Iterable

IDENTITY_MAX = 200
REQUIREMENT_MAX = 240
_ISRC = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")
_SLUG = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
VIDEO_KINDS = ("any", "official", "lyric", "live", "acoustic", "visualizer", "user", "alternate")
PREFIXES = ("mbrec", "isrc", "ext", "comp", "pos", "track", "sha")


def norm_uuid(value: object) -> str | None:
    """A UUID in canonical lower-case form, or None."""
    if value is None or value == "":
        return None
    try:
        return str(value if isinstance(value, uuid.UUID) else uuid.UUID(str(value).strip()))
    except (ValueError, AttributeError, TypeError):
        return None


def norm_isrc(value: object) -> str | None:
    """An ISRC without dashes or spaces, upper case, or None when it isn't one."""
    if not isinstance(value, str):
        return None
    text = value.replace("-", "").replace(" ", "").strip().upper()
    return text if _ISRC.fullmatch(text) else None


def version_suffix(versions: Iterable[str] = ()) -> str:
    slugs = sorted({v for v in versions if isinstance(v, str) and _SLUG.fullmatch(v)})
    return f":v={'+'.join(slugs)}" if slugs else ""


def _fit(key: str, limit: int) -> str:
    return key if len(key) <= limit else "sha:" + hashlib.sha256(key.encode("utf-8")).hexdigest()


def position_key(edition_id: object, disc_number: int | None, position: int) -> str:
    edition = norm_uuid(edition_id)
    if edition is None or position < 1:
        raise ValueError("a position key needs an edition id and a position from 1")
    return f"pos:{edition}:{max(1, int(disc_number or 1))}:{int(position)}"


def identity_key(*, musicbrainz_recording_id: object = None, isrc: object = None, external_recording_id: object = None,
                 composition_id: object = None, versions: Iterable[str] = (), edition_id: object = None,
                 disc_number: int | None = None, position: int | None = None, track_id: object = None) -> str:  # fmt: skip
    """The expected recording's identity from the strongest identifier given (see the module docstring)."""
    mbid = norm_uuid(musicbrainz_recording_id)
    if mbid:
        return f"mbrec:{mbid}"
    code = norm_isrc(isrc)
    if code:
        return f"isrc:{code}"
    ext = norm_uuid(external_recording_id)
    if ext:
        return f"ext:{ext}"
    comp = norm_uuid(composition_id)
    if comp:
        return _fit(f"comp:{comp}{version_suffix(versions)}", IDENTITY_MAX)
    if edition_id is not None and position:
        return position_key(edition_id, disc_number, position)
    track = norm_uuid(track_id)
    if track:
        return f"track:{track}"
    raise ValueError("an identity needs a MusicBrainz recording id, an ISRC, an external recording, a composition, "
                     "an edition position or a track")  # fmt: skip


def requirement_key(kind: str, *, identity: str | None = None, edition_id: object = None,
                    disc_number: int | None = None, position: int | None = None, video_kind: str = "any") -> str:  # fmt: skip
    """A requirement's key within its collection (see the module docstring)."""
    if kind == "edition_track":
        if position is None:
            raise ValueError("an edition track requirement needs its position")
        return position_key(edition_id, disc_number, position)
    if not identity or identity.split(":", 1)[0] not in PREFIXES:
        raise ValueError("this requirement needs an identity key")
    if kind in ("recording", "composition"):
        return _fit(identity, REQUIREMENT_MAX)
    if kind == "video":
        if video_kind not in VIDEO_KINDS:
            raise ValueError(f"video kind is one of {', '.join(VIDEO_KINDS)}")
        return _fit(f"video:{video_kind}:{identity}", REQUIREMENT_MAX)
    raise ValueError(f"unknown requirement kind {kind!r}")


def kind_of(identity: str) -> str:
    """The identity's prefix (``mbrec``, ``isrc``, ``ext``, ``comp``, ``pos``, ``track``, ``sha``)."""
    return identity.split(":", 1)[0]


def is_verified_identity(identity: str) -> bool:
    """Whether an identity names a recording by an identifier (MusicBrainz id or ISRC): only those can be verified
    by identifier joins; the others need a recording match."""
    return kind_of(identity) in ("mbrec", "isrc")
