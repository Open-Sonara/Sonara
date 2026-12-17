"""A guest's taste (decisions §6.2): what they entered (``document.GuestInput``, stored by BQ) as a ``TasteProfile`` whose
basis says ``chosen``, not played. Nothing is in the windows and no plays or dates are made up: artists, genres, liked
tracks and answers are shares in ``chosen``, ratings and tracks of a list are affinities, what they rated 1 or 2 is a
dislike.

Names are looked up in the library (ISRC, MusicBrainz id, else title and artist exactly); what isn't found is left out. A
taste document they brought counts until its end. The library is read as a whole: nothing from here is shown to anyone, and
every track that comes out of it later is filtered for the person who looks.

The gate asks for this every time something is read for a Blend, so the answer is kept in Redis for a few minutes, under the
hash of what was entered.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.sql import in_values
from sonara.models import Artist, ExternalRecording, Genre, Track, TrackArtist, User
from sonara.services import restrictions, statistics
from sonara.services.blend import registry
from sonara.services.blend.taste import exchange
from sonara.services.blend.taste.build import Catalog, Mix, artists_named, decade_of, language_of
from sonara.services.blend.taste.document import (
    Basis,
    GuestInput,
    Habits,
    Said,
    TasteProfile,
    TrackAffinity,
    VersionTaste,
    Window,
)
from sonara.services.library.text import fold, split_artists
from sonara.services.timemachine import keys

logger = logging.getLogger("sonara.blend.taste")

__all__ = ["DISCOVERY", "ENERGY", "match_tracks", "profile"]

CACHE_S = 600
DISCOVERY = {"familiar": 0.1, "new": 0.6}  # ``habits.discovery``: the part of new music they say they like
ENERGY = {"calm": 0.3, "energetic": 0.75}
LIKED_WEIGHT = 0.5  # recordings of a document from this weight on count as liked
Wanted = tuple[str, str | None, str | None, str | None]  # (title, artist, ISRC, MusicBrainz recording id)


def profile(db: Session, entered: Mapping[str, Any]) -> TasteProfile:
    """The profile of what a guest entered (empty when nothing in it can be read)."""
    try:
        given = GuestInput.model_validate(entered)
    except ValidationError:
        logger.warning("a guest's entries could not be read")
        return TasteProfile(basis=Basis(source="chosen"))
    if given.document is not None and exchange.expired(given.document):
        given.document = None
    raw = json.dumps([registry.ALGORITHM_VERSIONS["profile"], given.model_dump(mode="json")], sort_keys=True)
    key = f"blend:guest-taste:{hashlib.sha256(raw.encode()).hexdigest()}"
    try:
        cached = get_redis().get(key)
        if cached:
            return TasteProfile.from_json(json.loads(cached))
    except Exception:
        logger.debug("no cached guest taste", exc_info=True)
    with restrictions.scoped(db, User(restrictions={})):  # whoever is looking: the same answer
        found = _build(db, given)
    try:
        get_redis().set(key, json.dumps(found.to_json()), ex=CACHE_S)
    except Exception:
        logger.debug("could not cache a guest taste", exc_info=True)
    return found


def _existing(db: Session, model: Any, ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    wanted = list(dict.fromkeys(ids))
    table = model.__table__
    return set(db.scalars(select(table.c.id).where(in_values(table.c.id, wanted)))) if wanted else set()


def _credited(artist: str) -> list[str]:
    """The names an artist field may stand for: all of it first ("Tyler, The Creator"), then its parts. Lists from the guest
    page have several artists with commas between them."""
    parts = split_artists(artist)
    commas = [name.strip() for part in parts for name in part.split(",") if name.strip()]
    return list(dict.fromkeys([artist, *parts, *commas]))


def match_tracks(db: Session, wanted: Sequence[Wanted]) -> list[uuid.UUID | None]:
    """The library track of each ``(title, artist, ISRC, MBID)``: by ISRC or MusicBrainz id, else the same title by the
    same artist (or the only track of that title when no artist is given). None: not in the library."""
    if not wanted:
        return []
    t, link, artist = Track.__table__, TrackArtist.__table__, Artist.__table__
    titles = [k for k in dict.fromkeys(fold(w[0])[:500] for w in wanted) if k]
    isrcs = list({w[2] for w in wanted if w[2]})
    mbids = list({uuid.UUID(str(w[3])) for w in wanted if w[3]})
    places = [in_values(t.c.title_normalized, titles)]
    if isrcs:
        places.append(in_values(t.c.isrc, isrcs))
    if mbids:
        places.append(in_values(t.c.musicbrainz_recording_id, mbids))
    rows = db.execute(
        select(t.c.id, t.c.title_normalized, t.c.isrc, t.c.musicbrainz_recording_id, artist.c.name_normalized)
        .select_from(
            t.outerjoin(link, link.c.track_id == t.c.id).outerjoin(artist, artist.c.id == link.c.artist_id)
        )
        .where(or_(*places), t.c.deleted_at.is_(None))
        .order_by(t.c.available.desc(), t.c.added_at, t.c.id)
    ).all()
    by_isrc: dict[str, uuid.UUID] = {}
    by_mbid: dict[str, uuid.UUID] = {}
    by_name: dict[tuple[str, str], uuid.UUID] = {}
    by_title: dict[str, dict[uuid.UUID, None]] = defaultdict(dict)
    for track_id, title, isrc, mbid, name in rows:
        if isrc:
            by_isrc.setdefault(isrc, track_id)
        if mbid is not None:
            by_mbid.setdefault(str(mbid), track_id)
        if name:
            by_name.setdefault((title, name), track_id)
        by_title[title][track_id] = None

    def find(row: Wanted) -> uuid.UUID | None:
        title = fold(row[0])[:500]
        found = by_isrc.get(row[2] or "") or by_mbid.get(str(row[3]) if row[3] else "")
        if found is not None:
            return found
        if row[1]:
            return next(
                (v for n in _credited(row[1]) if (v := by_name.get((title, fold(n)))) is not None), None
            )
        return next(iter(by_title[title])) if len(by_title.get(title) or ()) == 1 else None

    return [find(row) for row in wanted]


def _build(db: Session, given: GuestInput) -> TasteProfile:
    catalog = Catalog(db)
    brought = given.document or {}
    mix = Mix()

    # artists
    ids = _existing(db, Artist, (a.id for a in given.artists if a.id is not None))
    named = artists_named(
        db, [*(a.name for a in given.artists), *(a["name"] for a in brought.get("artists") or [])]
    )
    by_mbid = _artists_by_mbid(db, [a["mbid"] for a in brought.get("artists") or [] if a.get("mbid")])
    artists: dict[str, float] = {}
    for a in given.artists:
        found = a.id if a.id in ids else named.get(fold(a.name))
        if found is not None:
            artists[str(found)] = 1.0
    liked_artists = list(artists)
    for row in brought.get("artists") or []:
        found = by_mbid.get(str(row.get("mbid"))) or named.get(fold(row["name"]))
        if found is not None:
            artists[str(found)] = max(artists.get(str(found), 0.0), float(row["weight"]))

    # genres
    genres: dict[uuid.UUID, float] = dict.fromkeys(_existing(db, Genre, given.genres), 1.0)
    liked_genres = [str(g) for g in given.genres if g in genres]
    for row in brought.get("genres") or []:
        genre = catalog.genre_named(row["name"])
        if genre is not None:
            genres[genre] = max(genres.get(genre, 0.0), float(row["weight"]))

    # recordings: the list they pasted, the document's, and their ratings
    listed: list[Wanted] = [(t.title, t.artist, None, None) for t in given.tracks]
    from_document = brought.get("recordings") or []
    listed += [(r["title"], r.get("artist"), r.get("isrc"), r.get("mbid")) for r in from_document]
    matched = match_tracks(db, listed)
    weights: dict[str, float] = {}
    for n, track_id in enumerate(matched):
        if track_id is not None:
            own = n < len(given.tracks)
            weight = 1.0 if own else float(from_document[n - len(given.tracks)]["weight"])
            weights[f"t:{track_id}"] = max(weights.get(f"t:{track_id}", 0.0), weight)
    ratings = {r.key: r.rating for r in given.ratings}
    tracks = catalog.tracks([t for k in {**weights, **ratings} if (t := keys.track_id(k)) is not None])
    facts = {f"t:{i}": known for i, known in tracks.items()}
    outside = [x for k in ratings if (x := keys.external_id(k)) is not None]
    facts |= catalog.references(sorted(_existing(db, ExternalRecording, outside), key=str), {})

    disliked = [k for k, r in ratings.items() if r <= 2]
    affinities: list[TrackAffinity] = []
    likes: list[str] = []
    for key in {**weights, **ratings}:
        rating = ratings.get(key)
        if rating is not None and rating <= 2:
            continue
        weight = weights.get(key, 0.0)
        liked = weight >= LIKED_WEIGHT
        if key.startswith("t:") and key not in facts:
            continue  # gone from the library
        mix.add(facts.get(key), max(weight, {3: 0.3, 4: 1.0, 5: 1.5}.get(rating or 0, 0.0)))
        if liked or (rating or 0) >= 4:
            likes.append(key)
        if liked or rating is not None:  # (a weak one of a document only counts in the shares)
            affinities.append(TrackAffinity(key=key, liked=liked, rating=rating))
    # artists of listed tracks that aren't in the library
    missing = [
        w
        for w, track_id in zip(listed[: len(given.tracks)], matched, strict=False)
        if track_id is None and w[1]
    ]
    names = artists_named(db, [n for w in missing for n in _credited(w[1] or "")])
    for w in missing:
        whole = names.get(fold(w[1]))  # (an artist whose name has a comma in it isn't two)
        credited = [whole] if whole else [names.get(fold(name)) for name in _credited(w[1] or "")]
        for credit in credited:
            if credit is not None:
                artists.setdefault(str(credit), 0.3)

    for artist_id, weight in artists.items():
        mix.value("artists", [artist_id], 3.0 * weight)
    for genre, weight in genres.items():
        tops, subs = catalog.genres([genre])
        mix.value("genres", tops, 3.0 * weight)
        if subs:
            mix.value("subgenres", subs, 3.0 * weight)
    _answers(given, brought, mix)
    chosen = mix.into(Window())
    _sound(given, brought, chosen)

    works = statistics.confirmed_compositions(db, [t for a in affinities if (t := a.track_id) is not None])
    for affinity in affinities:
        found_works = works.get(affinity.track_id) if affinity.track_id is not None else None
        affinity.work_id = found_works[0] if found_works else None
    said = Said(tracks=likes, artists=liked_artists, genres=liked_genres)
    said.artists += [a for a, w in artists.items() if w >= LIKED_WEIGHT and a not in said.artists]
    return TasteProfile(
        chosen=chosen, affinities=affinities, likes=said, dislikes=Said(tracks=disliked),
        versions=_versions(given, brought),
        habits=Habits(discovery=DISCOVERY.get(given.answers.discovery or "")),
        basis=Basis(source="chosen", likes=said.count),
    ).capped()  # fmt: skip


def _artists_by_mbid(db: Session, mbids: list[str]) -> dict[str, uuid.UUID]:
    if not mbids:
        return {}
    table = Artist.__table__
    wanted = [uuid.UUID(str(m)) for m in mbids]
    rows = db.execute(
        select(table.c.musicbrainz_id, table.c.id).where(in_values(table.c.musicbrainz_id, wanted))
    )
    return {str(mbid): artist_id for mbid, artist_id in rows}


def _answers(given: GuestInput, brought: Mapping[str, Any], mix: Mix) -> None:
    for year in given.answers.decades:
        decade = decade_of(year)
        if decade is not None:
            mix.value("decades", [decade], 3.0)
    for row in brought.get("decades") or []:
        mix.value("decades", [str(row["decade"])], 3.0 * float(row["weight"]))
    for language in given.answers.languages:
        code = language_of(language)
        if code is not None:
            mix.value("languages", [code], 3.0)
    for row in brought.get("languages") or []:
        mix.value("languages", [row["code"]], 3.0 * float(row["weight"]))


def _sound(given: GuestInput, brought: Mapping[str, Any], chosen: Window) -> None:
    """The answer about energy and a document's averages, where no analyzed track of theirs says more."""
    features = {k: float(v) for k, v in (brought.get("features") or {}).items() if v is not None}
    if given.answers.energy is not None:
        features["energy"] = ENERGY[given.answers.energy]
    if features:
        chosen.sound = {**chosen.sound, **features}
        chosen.sound_known = max(chosen.sound_known, 0.5)


def _versions(given: GuestInput, brought: Mapping[str, Any]) -> VersionTaste:
    entered = brought.get("versions") or {}
    out = VersionTaste(
        mode=entered.get("mode") or "include_all", preferred_types=list(entered.get("preferred") or []),
        excluded_types=list(entered.get("excluded") or []), explicit=entered.get("explicit"),
    )  # fmt: skip
    if given.answers.versions is not None:
        out.mode = "prefer_original" if given.answers.versions == "original" else "include_all"
        out.preferred_types = []
    if given.answers.explicit is not None:
        out.explicit = given.answers.explicit
    return out
