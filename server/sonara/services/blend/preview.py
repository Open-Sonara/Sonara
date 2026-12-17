"""A person's own data as a Blend would see it, shown to nobody but them (decisions §8.2): before they join, and in "My
privacy" while they try out switches.

It goes through the consent gate with the choices they are looking at (``taste.for_members`` on a membership that only
exists for this), so it can't show less than the Blend would get. It reads the stored taste profile: nothing is built for
it, nothing is stored and nothing is shared by looking. Someone who was never in a Blend usually has no profile yet
("nothing yet"); ``POST /blends/taste/rebuild`` builds it for themselves.

The document holds ids; names are looked up here, under the person's own library restrictions.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import Album, Artist, BlendMember, ExternalRecording, Genre, Mood, Track, User
from sonara.services import restrictions
from sonara.services.blend import jobs, registry
from sonara.services.blend.consent import Choices
from sonara.services.blend.taste.document import PLAY_WEIGHTS, TasteProfile, split_key

__all__ = ["SHOWN", "own"]

SHOWN = 10  # of each kind
ENOUGH = 0.5  # MemberTaste.confidence: 50 plays or 10 likes
_CHOSEN_WEIGHT = 0.5  # what someone said counts in the order like their latest listening
_LOOKED_AT = 3  # times as many ids as are shown: some lead to nothing this person may see

MESSAGES = {
    "ready": "This is what the Blend gets from you with these choices.",
    "building": "Your taste is being worked out. Look again in a few minutes.",
    "none": "Nothing yet: your taste hasn't been worked out so far.",
    "nothing_shared": "With these choices the Blend gets nothing about your music. You could join as a viewer.",
}


@dataclass(frozen=True)
class _Read:
    profile: TasteProfile
    name: str | None
    confidence: float
    stale: bool
    warnings: tuple[str, ...]


def own(db: Session, user: User, choices: Choices, *, today: date | None = None) -> dict[str, Any]:
    """``{status, message, …}``: ``ready`` with what would be used, else ``building``, ``none`` or ``nothing_shared``."""
    today = today or utcnow().date()
    if not choices.sharing.contributes:
        return _said("nothing_shared")
    read = _read(db, user, choices, today=today)
    if read is None:
        waiting = jobs.active(db, f"profile:{user.id}") is not None
        return _said("building" if waiting else "none")
    with restrictions.scoped(db, user):
        return {**_said("ready"), **_shown(db, read, choices)}


def _said(status: str) -> dict[str, Any]:
    return {"status": status, "message": MESSAGES[status]}


def _read(db: Session, user: User, choices: Choices, *, today: date) -> _Read | None:
    """The person's taste under these choices, as ``taste.for_blend`` would hand it out (None: no profile that fits)."""
    from sonara.services.blend import taste
    from sonara.services.blend.taste import gate, profile

    member = BlendMember(
        id=uuid.uuid4(),
        blend_id=uuid.uuid4(),
        kind="user",
        user_id=user.id,
        role="participant",
        status="active",
        sharing=choices.sharing.model_dump(),
        anonymous=choices.anonymous,
        history_from=choices.history_from,
        consented_at=utcnow(),
    )  # fmt: skip - never added to the session
    found = taste.for_members(db, [member], purpose="generation", today=today).get(member.id)
    name = user.display_name if choices.sharing.attribution and not choices.anonymous else None
    if found is not None and not found.missing:
        return _Read(found.profile, name, found.confidence, found.stale, found.warnings)
    variant = gate.variant(member)
    if variant is None or variant[1] is not None:
        return None  # "only from that day on": a profile with everything in it would show too much
    full = profile.own(db, user)
    if full is None or full.since is not None or full.with_private != variant[2]:
        return None
    seen = gate.filtered(full, choices.sharing, today=today)
    confidence = gate.filtered(full, choices.sharing, today=today, counts=True).confidence
    return _Read(seen, name, confidence, False, tuple(seen.basis.warnings))


def _shown(db: Session, read: _Read, choices: Choices) -> dict[str, Any]:
    p, sharing = read.profile, choices.sharing
    return {
        "name": read.name,
        "enough": read.confidence >= ENOUGH,
        "stale": read.stale,
        "artists": _artists(db, _top(p, "artists", p.likes.artists)),
        "tracks": _tracks(db, [a.key for a in p.affinities]),
        "albums": _albums(db, _top(p, "albums", p.likes.albums)),
        "genres": _genres(db, _top(p, "genres", p.likes.genres)),
        "decades": _top(p, "decades")[:SHOWN],
        "languages": _top(p, "languages")[:SHOWN],
        "moods": _moods(db, _top(p, "moods")),
        "forgotten": _tracks(db, [f.key for f in p.forgotten]),
        "dislikes": {kind: len(getattr(p.dislikes, kind)) for kind in p.dislikes.KINDS},
        "statistics": {
            "plays": p.basis.plays,
            "plays_last_year": p.basis.plays_year,
            "likes": p.basis.likes,
        }
        if sharing.on("statistics")
        else None,
        "history": {
            "from": p.basis.first_on.isoformat() if p.basis.first_on else None,
            "to": p.basis.last_on.isoformat() if p.basis.last_on else None,
            "imported": p.basis.imported,
        }
        if sharing.on("history")
        else None,
        "explicit": p.versions.explicit,
        "warnings": [_about_you(code) for code in read.warnings if code in _ABOUT_YOU],
    }


# The gate's warnings are written about "some participants"; here they're about the reader.
_ABOUT_YOU = {
    "limited_history": "There is little listening yet, so your likes and similar music count more.",
    "no_history": "Nothing in Sonara says yet what you like.",
    "time_machine_off": "Only your last 12 months of listening are known, because Time Machine is off.",
    "stale_profile": "Your latest listening isn't counted yet.",
    "history_paused": "Your listening history is paused, so new plays aren't counted.",
    "private_plays_unknown": registry.WARNINGS["private_plays_unknown"],
}


def _about_you(code: str) -> dict[str, str]:
    return {"code": code, "message": _ABOUT_YOU[code]}


def _top(profile: TasteProfile, dimension: str, liked: Iterable[str] = ()) -> list[str]:
    """The ids that count most in a dimension, what was liked outright added at the end."""
    weights: dict[str, float] = {}
    for name, window in profile.windows.items():
        for key, share in window.of(dimension).items():
            weights[key] = weights.get(key, 0.0) + PLAY_WEIGHTS[name] * share
    for key, share in profile.chosen.of(dimension).items():
        weights[key] = weights.get(key, 0.0) + _CHOSEN_WEIGHT * share
    ordered = sorted(weights, key=lambda key: (-weights[key], key))
    return list(dict.fromkeys([*ordered, *liked]))


def _uuids(ids: Iterable[str]) -> list[uuid.UUID]:
    found = []
    for value in ids:
        try:
            found.append(uuid.UUID(value))
        except ValueError:
            continue
        if len(found) >= SHOWN * _LOOKED_AT:
            break
    return found


def _artists(db: Session, ids: list[str]) -> list[dict[str, Any]]:
    wanted = _uuids(ids)
    rows = {a.id: a for a in db.scalars(select(Artist).where(in_values(Artist.id, wanted)))} if wanted else {}
    return [{"id": str(i), "name": rows[i].name} for i in wanted if i in rows][:SHOWN]


def _albums(db: Session, ids: list[str]) -> list[dict[str, Any]]:
    wanted = _uuids(ids)
    rows = {a.id: a for a in db.scalars(select(Album).where(in_values(Album.id, wanted)))} if wanted else {}
    return [{"id": str(i), "title": rows[i].title} for i in wanted if i in rows][:SHOWN]


def _genres(db: Session, ids: list[str]) -> list[dict[str, Any]]:
    wanted = _uuids(ids)
    rows = {g.id: g for g in db.scalars(select(Genre).where(in_values(Genre.id, wanted)))} if wanted else {}
    return [{"id": str(i), "name": rows[i].name} for i in wanted if i in rows][:SHOWN]


def _moods(db: Session, slugs: list[str]) -> list[dict[str, Any]]:
    wanted = slugs[:SHOWN]
    names = {m.slug: m.name for m in db.scalars(select(Mood).where(Mood.slug.in_(wanted)))} if wanted else {}
    return [{"id": slug, "name": names.get(slug, slug)} for slug in wanted]


def _tracks(db: Session, keys: list[str]) -> list[dict[str, Any]]:
    """Titles for recording keys; library tracks the person may not see (anymore) are left out."""
    wanted = keys[: SHOWN * _LOOKED_AT]
    split = {key: split_key(key) for key in wanted}
    track_ids = [t for t, _ in split.values() if t is not None]
    external_ids = [x for _, x in split.values() if x is not None]
    tracks = {
        t.id: t
        for t in db.scalars(
            select(Track).where(in_values(Track.id, track_ids)).options(selectinload(Track.artist_links))
        ).unique()
    } if track_ids else {}  # fmt: skip
    outside = {
        x.id: x for x in db.scalars(select(ExternalRecording).where(in_values(ExternalRecording.id, external_ids)))
    } if external_ids else {}  # fmt: skip
    clean = (rules := restrictions.current(db)) is not None and rules.hide_explicit
    out: list[dict[str, Any]] = []
    for key in wanted:
        track_id, external_id = split[key]
        if track_id in tracks:
            track = tracks[track_id]
            artist = ", ".join(a.name for a in track.display_artists) or None
            out.append({"key": key, "title": track.title, "artist": artist})
        elif external_id in outside and not (clean and outside[external_id].explicit):
            row = outside[external_id]
            out.append({"key": key, "title": row.title, "artist": ", ".join(row.artists) or None})
        if len(out) == SHOWN:
            break
    return out
