"""What tastes have in common and where they meet (decisions §6.6; builder BT). Nothing here uses other people's
listening than the participants' own, and that only as ``taste.for_blend`` gave it.

**In two steps.** :func:`prepare` looks at the participants' profiles and the library and finds what is the same for
everyone, as ids. It takes seconds in a large library, so only the ``compatibility`` job does it; what it found is kept in
Redis. :func:`shared` turns that into an answer for one person: tracks through ``items.resolve``, names in their own
restrictions, people as ``naming`` allows. In a small group where one person isn't named nobody but the viewer is
mentioned, and what divides people is left out.

What is kept is only used while everyone in the Blend and all their switches are exactly as they were then: after any change
of those the page says that the tastes are being read, until the job is through. Newer profiles or another day ask for the
job too, and the last findings stay until it's done.

**What may be said.**

* Only people with enough behind their profile count (about 20 plays or 5 likes).
* "New to" someone is only said about people who share everything they listened to, and checked against it.
* Contrasts and bridges compare people, so they need everyone's ``compatibility`` switch.
* Someone's share of listening is a number about them: it needs ``statistics``.

``bridges`` and ``similar_artists`` are in ``bridging.py``; :func:`group_version` picks the recording of a song that suits
several people.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from math import sqrt
from statistics import fmean
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendGuest,
    BlendMember,
    BlendTasteProfile,
    RecordingRelationship,
    Track,
    User,
    UserTrackStatistics,
)
from sonara.services import restrictions
from sonara.services.blend import config, jobs, registry
from sonara.services.blend.naming import People
from sonara.services.blend.taste import _queue
from sonara.services.blend.taste.bridging import ENJOYED, Bridge, bridges, similar_artists
from sonara.services.blend.taste.build import Catalog
from sonara.services.blend.taste.document import MAX_AFFINITIES, VERSION, MemberTaste
from sonara.services.blend.taste.fit import SOUND_RANGE, Fit, average_sound, known_share
from sonara.services.blend.taste.gate import for_blend

__all__ = [
    "Bridge",
    "VersionChoice",
    "bridges",
    "forget",
    "group_version",
    "prepare",
    "shared",
    "similar_artists",
    "whole_library",
]

logger = logging.getLogger(__name__)

ALGORITHM = 1
KEPT_S = 7 * 86400
ASK_EVERY_S = 60
MIN_CONFIDENCE = 0.3  # about 20 plays or 5 likes
SURE = 0.5  # for what sets people apart: 50 plays or 10 likes
MIN_KNOWN = 0.5  # of someone's music, before "hardly any" means something

TRACKS, ARTISTS, GENRES, ALBUMS, VERSIONS, KNOWN, DISCOVERIES, BRIDGES, CONTRASTS = 30, 20, 15, 15, 15, 30, 30, 12, 12  # fmt: skip
OWN = 80  # of each person's strongest recordings, for what others don't know
FITS = 0.45  # how well something must fit someone to be a possible discovery
ARTIST_SHARE = 0.003  # of someone's music before an artist is "shared"
GENRE_SHARE = 0.03
MUCH, HARDLY = 0.15, 0.03  # the parts that make a contrast

REASONS = {
    "few_people": "This needs at least two participants who share their taste.",
    "too_little": "There isn't enough music to compare yet.",
    "waiting": "The participants' taste is still being read. This takes a few minutes.",
    "closed": "This Blend isn't active anymore, so its participants' taste isn't read.",
}


@contextmanager
def whole_library(db: Session) -> Iterator[None]:
    """Without the restrictions of the person asking, for work whose result is the same for everyone. What they get to
    see is filtered afterwards."""
    with restrictions.scoped(db, User(restrictions={})):
        yield


# --- what the participants' tastes say, as ids ----------------------------------------------------------------------


def _geo(values: Iterable[float]) -> float:
    found = list(values)
    product = 1.0
    for v in found:
        product *= max(v, 0.0)
    return float(product ** (1 / len(found))) if found else 0.0


def _rows(values: dict[str, dict[uuid.UUID, float]], limit: int, shares: Mapping[uuid.UUID, Mapping[str, float]] | None
          ) -> list[dict[str, Any]]:  # fmt: skip
    """What at least two people have, what most of them have first. ``shares``: of those who share statistics."""
    rows = [(len(who), _geo(who.values()), value, who) for value, who in values.items() if len(who) > 1]
    rows.sort(key=lambda r: (-r[0], -r[1], r[2]))
    return [
        {
            "id": value, "members": [str(i) for i in sorted(who, key=lambda i: (-who[i], str(i)))],
            "shares": {str(i): round(shares[i][value], 4) for i in who if i in shares and value in shares[i]}
            if shares is not None else {},
        }
        for _, _, value, who in rows[:limit]
    ]  # fmt: skip


def _in_common(tastes: Mapping[uuid.UUID, MemberTaste]) -> dict[str, Any]:
    """Tracks, artists, genres and albums that several people like, and who could have been counted."""
    out: dict[str, Any] = {}
    tracks: dict[str, dict[uuid.UUID, float]] = defaultdict(dict)
    albums: dict[str, dict[uuid.UUID, float]] = defaultdict(dict)
    for i, t in tastes.items():
        for a in t.profile.affinities:
            if a.score >= ENJOYED:
                tracks[a.key][i] = a.score
        played = list(t.profile.blended("albums").items())
        top = max((v for _, v in played), default=0.0)
        for album, v in played[:40]:
            if v >= 0.1 * top:
                albums[album][i] = sqrt(v / top)
        for album in t.profile.likes.albums:
            albums[album][i] = 1.0
    out["tracks"] = _rows(tracks, TRACKS, None)
    out["albums"] = _rows(albums, ALBUMS, None)
    for name, dimension, least, limit in (
        ("artists", "artists", ARTIST_SHARE, ARTISTS),
        ("genres", "genres", GENRE_SHARE, GENRES),
        ("subgenres", "subgenres", GENRE_SHARE / 2, GENRES),
    ):
        found: dict[str, dict[uuid.UUID, float]] = defaultdict(dict)
        numbers: dict[uuid.UUID, Mapping[str, float]] = {}
        for i, t in tastes.items():
            shares = t.profile.blended(dimension)
            if t.allows("statistics"):
                numbers[i] = shares
            for value, v in shares.items():
                if v >= least:
                    found[value][i] = v
        out[name] = _rows(found, limit, numbers)
    for name, switch in (("tracks", "tracks"), ("albums", "tracks"), ("artists", "artists"), ("genres", "genres"),
                         ("subgenres", "genres")):  # fmt: skip
        out[f"{name}_of"] = [str(i) for i, t in tastes.items() if t.allows(switch)]
    return out


def _versions(tastes: Mapping[uuid.UUID, MemberTaste]) -> list[dict[str, Any]]:
    """Songs that different people like in different recordings."""
    works: dict[uuid.UUID, dict[uuid.UUID, tuple[float, str]]] = defaultdict(dict)
    for i, t in tastes.items():
        for a in t.profile.affinities:
            if a.work_id is not None and a.score >= ENJOYED:
                best = works[a.work_id].get(i)
                if best is None or a.score > best[0]:
                    works[a.work_id][i] = (a.score, a.key)
    rows = []
    for work_id, who in works.items():
        by_key: dict[str, list[uuid.UUID]] = defaultdict(list)
        for i, (_, key) in who.items():
            by_key[key].append(i)
        if len(by_key) > 1:
            score = len(who) + _geo(s for s, _ in who.values())
            rows.append((score, str(work_id), by_key))
    rows.sort(key=lambda r: (-r[0], r[1]))
    return [
        {"work_id": work_id, "versions": [{"key": k, "members": [str(i) for i in sorted(ids)]}
                                          for k, ids in sorted(by_key.items(), key=lambda r: (-len(r[1]), r[0]))]}
        for _, work_id, by_key in rows[:VERSIONS]
    ]  # fmt: skip


def _tells_all(taste: MemberTaste) -> bool:
    """Whether what someone doesn't have in their profile is new to them, as far as Sonara knows."""
    return (
        taste.allows("history", "historical", "tracks")
        and taste.profile.since is None
        and taste.user_id is not None
        and taste.profile.basis.source == "time_machine"
    )


def _new_to(
    db: Session, tastes: Mapping[uuid.UUID, MemberTaste], candidates: Mapping[str, uuid.UUID | None]
) -> dict[uuid.UUID, set[str]]:
    """Which of these recordings (key → song) each person doesn't know, in any version. Only for people who share all
    of their listening. A profile holds the strongest 1,500 recordings: where it's full, what isn't in it is looked up."""
    out: dict[uuid.UUID, set[str]] = {}
    for i, t in tastes.items():
        if not _tells_all(t):
            continue
        profile = t.profile
        keys = {a.key for a in profile.affinities} | {*profile.likes.tracks, *profile.dislikes.tracks}
        works = {a.work_id for a in profile.affinities if a.work_id is not None}
        new = {k for k, work in candidates.items() if k not in keys and (work is None or work not in works)}
        if len(profile.affinities) >= MAX_AFFINITIES and new:
            ids = {uuid.UUID(k[2:]): k for k in new if k.startswith("t:")}
            s = UserTrackStatistics
            heard = db.scalars(
                select(s.track_id).where(s.user_id == t.user_id, in_values(s.track_id, list(ids)))
            )
            new = {*ids.values()} - {ids[h] for h in heard}
        out[i] = new
    return out


def _turns(rows: Mapping[uuid.UUID, Sequence[Any]], limit: int) -> list[Any]:
    """Taking turns, so that one person's music doesn't fill the list."""
    out: list[Any] = []
    for n in range(max((len(r) for r in rows.values()), default=0)):
        out += [r[n] for _, r in sorted(rows.items()) if n < len(r)]
        if len(out) >= limit:
            break
    return out[:limit]


def _known_to_one(
    db: Session, tastes: Mapping[uuid.UUID, MemberTaste], catalog: Catalog
) -> dict[str, list[dict[str, Any]]]:
    """What one person likes and others don't know, and of that what fits the others' taste."""
    likes: dict[str, list[uuid.UUID]] = defaultdict(list)
    for i, t in tastes.items():
        for a in t.profile.affinities:
            if a.score >= ENJOYED:
                likes[a.key].append(i)
    mine: dict[uuid.UUID, list[Any]] = {}
    for i, t in tastes.items():
        strongest = [a for a in t.profile.affinities if a.score >= ENJOYED and likes[a.key] == [i]]
        mine[i] = strongest[:OWN]
    new = _new_to(db, tastes, {a.key: a.work_id for found in mine.values() for a in found})
    if not new:
        return {"known": [], "discoveries": []}
    facts = catalog.tracks(t for found in mine.values() for a in found if (t := a.track_id) is not None)
    fits = {i: Fit(tastes[i].profile) for i in new}
    known: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    fitting: dict[uuid.UUID, list[tuple[float, dict[str, Any]]]] = defaultdict(list)
    for i, found in mine.items():
        for a in found:
            facts_of = facts.get(a.track_id) if a.track_id is not None else None
            to = [o for o, keys in new.items() if o != i and a.key in keys]
            if facts_of is not None:
                to = [o for o in to if not fits[o].disliked(a.key, facts_of)]
            if not to:
                continue
            known[i].append({"key": a.key, "members": [str(i)], "new_to": [str(o) for o in to]})
            if facts_of is None:
                continue
            good = {o: f for o in to if (f := fits[o].of(facts_of)) is not None and f.score >= FITS}
            if not good:
                continue
            best = sorted(good, key=lambda o: (-good[o].score, str(o)))
            why = good[best[0]]
            fitting[i].append((
                fmean(f.score for f in good.values()) * sqrt(a.score),
                {"key": a.key, "members": [str(i)], "for": [str(o) for o in best],
                 "artists": list(why.artists[:3]), "genres": list(why.genres[:3]), "moods": list(why.moods[:3])},
            ))  # fmt: skip
    ranked = {
        i: [r for _, r in sorted(rows, key=lambda r: (-r[0], r[1]["key"]))] for i, rows in fitting.items()
    }
    return {"known": _turns(known, KNOWN), "discoveries": _turns(ranked, DISCOVERIES)}


def _contrasts(tastes: Mapping[uuid.UUID, MemberTaste]) -> list[dict[str, Any]]:
    """What some play much of and others hardly, and how the sound of their music differs."""
    rows: list[tuple[float, dict[str, Any]]] = []
    for kind, dimension in (("genre", "genres"), ("decade", "decades"), ("language", "languages")):
        shares = {i: t.profile.blended(dimension) for i, t in tastes.items()
                  if known_share(t.profile, dimension) >= MIN_KNOWN}  # fmt: skip
        shares = {i: s for i, s in shares.items() if s}
        for value in sorted({v for s in shares.values() for v, part in s.items() if part >= MUCH}):
            more = [i for i, s in shares.items() if s.get(value, 0.0) >= MUCH]
            less = [i for i, s in shares.items() if s.get(value, 0.0) <= HARDLY]
            if more and less:
                gap = fmean(shares[i][value] for i in more) - fmean(shares[i].get(value, 0.0) for i in less)
                rows.append((gap, _contrast(kind, value, more, less, tastes, shares)))
    sounds = {}
    for i, t in tastes.items():
        sound, known = average_sound(t.profile)
        if known >= MIN_KNOWN:
            sounds[i] = sound
    for feature, span in SOUND_RANGE.items():
        values = {i: s[feature] for i, s in sounds.items() if feature in s}
        if len(values) < 2:
            continue
        low, high = min(values.values()), max(values.values())
        apart = (high - low) / (max(high, 1.0) if feature == "bpm" else 1.0) / span
        if apart < 0.5:
            continue
        near = 0.25 * (high - low)
        more = [i for i, v in values.items() if v >= high - near]
        less = [i for i, v in values.items() if v <= low + near]
        rows.append((min(1.0, apart) / 2, _contrast("sound", feature, more, less, tastes, {})))
    rows.sort(key=lambda r: (-r[0], r[1]["kind"], r[1]["value"]))
    return [row for _, row in rows[:CONTRASTS]]


def _contrast(
    kind: str, value: str, more: Sequence[uuid.UUID], less: Sequence[uuid.UUID],
    tastes: Mapping[uuid.UUID, MemberTaste], shares: Mapping[uuid.UUID, Mapping[str, float]],
) -> dict[str, Any]:  # fmt: skip
    numbers = {str(i): round(shares[i].get(value, 0.0), 4) for i in (*more, *less)
               if i in shares and tastes[i].allows("statistics")}  # fmt: skip
    return {"kind": kind, "value": value, "more": [str(i) for i in more], "less": [str(i) for i in less],
            "shares": numbers}  # fmt: skip


def _found(db: Session, tastes: Mapping[uuid.UUID, MemberTaste]) -> dict[str, Any]:
    """Everything the analysis says, as ids and recording keys, the same for whoever looks."""
    enough = {i: t for i, t in tastes.items() if not t.missing and t.confidence >= MIN_CONFIDENCE}
    if len(enough) < 2:
        waiting = any(t.missing for t in tastes.values())
        reason = "few_people" if len(tastes) < 2 else "waiting" if waiting else "too_little"
        return {"reason": reason, "counted": len(enough), "waiting": waiting}
    comparable = {i: t for i, t in enough.items() if t.allows("compatibility") and t.confidence >= SURE}
    catalog = Catalog(db)
    return {
        "reason": None,
        "counted": len(enough),
        "waiting": any(t.missing for t in tastes.values()),
        **_in_common(enough),
        "versions": _versions(enough),
        **_known_to_one(db, enough, catalog),
        "bridges": [
            {"kind": b.kind, "keys": list(b.keys), "sides": [[str(i) for i in b.side_a], [str(i) for i in b.side_b]],
             "ref_id": str(b.ref_id) if b.ref_id else None, **b.evidence}
            for b in bridges(db, comparable, limit=BRIDGES, catalog=catalog)
        ],
        "contrasts": _contrasts(comparable) if len(comparable) > 1 else [],
    }  # fmt: skip


# --- keeping it -----------------------------------------------------------------------------------------------------


def _key(blend_id: uuid.UUID) -> str:
    return f"blend:analysis:{blend_id}"


def _hash(*values: Any) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


def _fingerprint(db: Session, blend: Blend) -> tuple[str, str]:
    """``(who, what)``: who takes part with which switches, and the profiles and the day the findings rest on. Read from the
    database, whatever the session remembers."""
    m, g, p = BlendMember, BlendGuest, BlendTasteProfile
    members = db.execute(
        select(m.id, m.user_id, m.sharing, m.history_from, m.consented_at.is_not(None), g.taste)
        .outerjoin(User, User.id == m.user_id)
        .outerjoin(g, g.member_id == m.id)
        .where(
            m.blend_id == blend.id, m.status == "active", m.role != "viewer",
            or_(User.is_active.is_(True), and_(m.kind == "guest", g.revoked_at.is_(None), g.expires_at > utcnow())),
        )
        .order_by(m.id)
    ).all()  # fmt: skip
    profiles = db.execute(
        select(p.user_id, p.since, p.with_private, p.built_at, p.status, p.stale_since.is_not(None))
        .where(p.user_id.in_([row[1] for row in members if row[1] is not None]))
        .order_by(p.user_id, p.since, p.with_private)
    ).all()
    who = _hash(
        ALGORITHM, VERSION, config.settings(db).advanced_analysis, [tuple(row[:5]) for row in members]
    )
    what = _hash(
        registry.ALGORITHM_VERSIONS["profile"], utcnow().date(), [tuple(row) for row in profiles],
        [row[5] for row in members if row[1] is None],
    )  # fmt: skip
    return who, what


def _kept(blend: Blend, who: str) -> dict[str, Any] | None:
    """What was found for exactly these people with these switches: ``{what, found}``."""
    try:
        raw = get_redis().get(_key(blend.id))
        kept = json.loads(raw) if raw else None
        if isinstance(kept, dict) and kept.get("who") == who and isinstance(kept.get("found"), dict):
            return kept
    except Exception:
        logger.debug("no kept analysis", exc_info=True)
    return None


def prepare(db: Session, blend: Blend) -> None:
    """Find what these tastes have in common and keep it, unless that was done already. For jobs: no request does this."""
    who, what = _fingerprint(db, blend)
    kept = _kept(blend, who)
    if kept is not None and kept.get("what") == what:
        return
    _queue.fresh(db)  # (no switch as it was before ``who`` was read)
    with whole_library(db):
        found = _found(db, for_blend(db, blend, purpose="analysis"))
    if _fingerprint(db, blend)[0] != who:
        return  # a switch changed meanwhile; that change asked for the next comparison
    try:
        get_redis().set(_key(blend.id), json.dumps({"who": who, "what": what, "found": found}), ex=KEPT_S)
    except Exception:
        logger.warning("could not keep an analysis", exc_info=True)


def _ask(db: Session, blend: Blend) -> None:
    """Have the job prepare it; at most once a minute per Blend, however often the page is opened."""
    from sonara.services.blend.taste import compatibility

    try:
        if not get_redis().set(f"{_key(blend.id)}:asked", "1", nx=True, ex=ASK_EVERY_S):
            return
    except Exception:
        logger.debug("could not note that an analysis was asked for", exc_info=True)
    compatibility.request(db, blend.id)


def _ready(db: Session, blend: Blend, people: People) -> dict[str, Any]:
    """What was found last, if it may still be shown, else why there is nothing. Asks for the job where it's needed."""
    who, what = _fingerprint(db, blend)
    kept = _kept(blend, who)
    if kept is None and people.contributing < 2:
        return {"reason": "few_people", "counted": None, "waiting": False}
    open_ = blend.status in jobs.OPEN_BLEND
    if open_ and (kept is None or kept.get("what") != what):
        _ask(db, blend)
    if kept is None:
        return {"reason": "waiting" if open_ else "closed", "counted": None, "waiting": open_}
    found: dict[str, Any] = kept["found"]
    return found


def forget(db: Session, *, user_id: uuid.UUID | None = None, blend_id: uuid.UUID | None = None) -> None:
    """Drop what is kept: for a Blend, or for every Blend a person is in (their listening history was deleted)."""
    ids = [blend_id] if blend_id is not None else []
    if user_id is not None:
        ids += db.scalars(select(BlendMember.blend_id).where(BlendMember.user_id == user_id)).all()
    if not ids:
        return
    try:
        get_redis().delete(*(_key(i) for i in ids if i is not None))
    except Exception:
        logger.debug("could not drop a kept analysis", exc_info=True)


# --- the answer for one person ---------------------------------------------------------------------------------------

_FEATURES = {"energy": "energy", "bpm": "tempo", "danceability": "danceability", "loudness": "loudness"}
_MORE = {"energy": "more energetic", "bpm": "faster", "danceability": "more danceable", "loudness": "louder"}


class _Who:
    """People as one viewer may read about them."""

    def __init__(self, people: People) -> None:
        self.people = people

    def out(
        self, ids: Iterable[str], shares: Mapping[str, float] | None = None, *, share: bool = False
    ) -> dict[str, Any]:
        """``{people: [{member_id, name, color, you, share?}], others}``: ``others`` is how many more there are who
        aren't named (None where saying so would name them)."""
        members = [uuid.UUID(i) for i in ids]
        named = [p for p in self.people.named(members) if p.you or not self.people.guarded]
        found = []
        for p in named:
            row: dict[str, Any] = {"member_id": str(p.member_id), "name": "You" if p.you else p.name, "color": p.color,
                                   "you": p.you}  # fmt: skip
            if share:
                row["share"] = (shares or {}).get(str(p.member_id))
            found.append(row)
        here = sum(i in self.people.present for i in members)
        return {"people": found, "others": None if self.people.guarded else here - len(named)}


def _music_of(who: Mapping[str, Any]) -> str:
    """``"your music"``, ``"Ana's music"``, ``"the music of Ana, 2 others and you"``."""
    people, others = who["people"], who["others"] or 0
    if len(people) == 1 and not others:
        return "your music" if people[0]["you"] else f"{people[0]['name']}'s music"
    names = [p["name"] for p in people if not p["you"]]
    if others:
        counted = "one" if others == 1 else str(others)
        more = "other" if names or any(p["you"] for p in people) else "participant"
        names.append(f"{counted} {more}{'s' if others > 1 else ''}")
    if any(p["you"] for p in people):
        names.append("you")
    return f"the music of {_join(names)}"


def _join(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}" if names else ""


def _upper(text: str) -> str:
    return text[:1].upper() + text[1:]


SECTIONS = ("tracks", "artists", "genres", "subgenres", "albums", "versions", "known", "discoveries", "bridges",
            "contrasts")  # fmt: skip


def shared(db: Session, blend: Blend, viewer: User, *, people: People | None = None) -> dict[str, Any]:
    """The answer of ``GET /blends/{id}/analysis`` for one viewer (tracks they may see, names the switches allow).
    ``people``: from ``naming.people``, for guests and API keys."""
    from sonara.services.blend.naming import people as load_people

    people = people if people is not None else load_people(db, blend, viewer)
    found = _ready(db, blend, people)
    answer: dict[str, Any] = {
        "participants": people.contributing,
        "counted": found["counted"],
        "waiting": found["waiting"],
        "reason": {"code": found["reason"], "message": REASONS[found["reason"]]} if found["reason"] else None,
        "sections": {},
    }
    if found["reason"] is None:
        answer["sections"] = _Answer(db, blend, viewer, people, found).sections()
    return answer


class _Answer:
    def __init__(
        self, db: Session, blend: Blend, viewer: User, people: People, found: Mapping[str, Any]
    ) -> None:
        from sonara.services.blend import items
        from sonara.services.blend.taste import _names

        self.found, self.people, self.who = found, people, _Who(people)
        self.names = _names.Names(db, viewer, blend, people)
        want = self.names.want
        for kind in ("artists", "albums"):
            want(kind, [r["id"] for r in found[kind]])
        for kind in ("genres", "subgenres"):
            want("genres", [r["id"] for r in found[kind]])
        for row in found["discoveries"]:
            want("artists", row["artists"])
            want("genres", row["genres"])
            want("moods", row["moods"])
        for row in found["bridges"]:
            want("genres", row.get("genres") or ())
            want("artists", row.get("artists") or ())
            want("moods", row.get("moods") or ())
            if row["ref_id"]:
                want("genres" if row["kind"] == "genre" else "artists", [row["ref_id"]])
        for row in found["contrasts"]:
            if row["kind"] != "sound":
                want(
                    {"genre": "genres", "decade": "decades", "language": "languages"}[row["kind"]],
                    [row["value"]],
                )
        self.names.load()
        keys = [r["id"] for r in found["tracks"]]
        keys += [v["key"] for r in found["versions"] for v in r["versions"]]
        keys += [r["key"] for name in ("known", "discoveries") for r in found[name]]
        keys += [k for r in found["bridges"] for k in r["keys"]]
        rows = [items.EntryRow(key=k) for k in dict.fromkeys(keys)]
        resolved = items.resolve(db, viewer, blend, rows, people=people)
        self.tracks = {i.row.key: i.out() for i in resolved.items}
        version_types = _types(db, [v["key"] for r in found["versions"] for v in r["versions"]])
        self.types = version_types

    def sections(self) -> dict[str, Any]:
        out = {name: getattr(self, f"_{name}")() for name in SECTIONS if name not in ("genres", "subgenres")}
        out["genres"], out["subgenres"] = (
            self._values("genres", "genres"),
            self._values("subgenres", "genres"),
        )
        return {name: out[name] for name in SECTIONS}

    def _everyone(self, name: str, row: Mapping[str, Any]) -> bool:
        of = set(self.found[f"{name}_of"])
        return len(of) > 1 and of <= set(row["members"])

    def _tracks(self) -> dict[str, Any]:
        rows = [
            {"item": item, "everyone": self._everyone("tracks", r), **self.who.out(r["members"])}
            for r in self.found["tracks"]
            if (item := self.tracks.get(r["id"])) is not None
        ]
        return {
            "items": rows,
            "hidden": len(self.found["tracks"]) - len(rows),
            "of": len(self.found["tracks_of"]),
        }

    def _values(self, name: str, kind: str) -> dict[str, Any]:
        rows = [
            {
                **value,
                "everyone": self._everyone(name, r),
                **self.who.out(r["members"], r["shares"], share=True),
            }
            for r in self.found[name]
            if (value := self.names.one(kind, r["id"])) is not None
        ]
        return {
            "items": rows,
            "hidden": len(self.found[name]) - len(rows),
            "of": len(self.found[f"{name}_of"]),
        }

    def _artists(self) -> dict[str, Any]:
        return self._values("artists", "artists")

    def _albums(self) -> dict[str, Any]:
        section = self._values("albums", "albums")
        for row in section["items"]:  # (how much of it is theirs isn't told: it may be a like alone)
            for p in row["people"]:
                p.pop("share", None)
        return section

    def _versions(self) -> dict[str, Any]:
        rows = []
        for r in self.found["versions"]:
            seen = [
                {"item": item, "types": self.types.get(v["key"], []), **self.who.out(v["members"])}
                for v in r["versions"]
                if (item := self.tracks.get(v["key"])) is not None
            ]
            if len(seen) > 1:
                rows.append({"versions": seen})
        return {"items": rows, "hidden": len(self.found["versions"]) - len(rows)}

    def _known(self) -> dict[str, Any]:
        rows = [
            {"item": item, **self.who.out(r["members"]), "new_to": self.who.out(r["new_to"])}
            for r in self.found["known"]
            if (item := self.tracks.get(r["key"])) is not None
        ]
        return {"items": rows, "hidden": len(self.found["known"]) - len(rows)}

    def _discoveries(self) -> dict[str, Any]:
        rows = []
        for r in self.found["discoveries"]:
            item = self.tracks.get(r["key"])
            if item is not None:
                fits = {k: [v for i in r[k] if (v := self.names.one(k, i)) is not None]
                        for k in ("artists", "genres", "moods")}  # fmt: skip
                rows.append(
                    {"item": item, **self.who.out(r["members"]), "for": self.who.out(r["for"]), "fits": fits}
                )
        return {"items": rows, "hidden": len(self.found["discoveries"]) - len(rows)}

    def _bridges(self) -> dict[str, Any]:
        rows = []
        for r in self.found["bridges"]:
            row = self._bridge(r)
            if row is not None:
                rows.append(row)
        return {"items": rows, "hidden": len(self.found["bridges"]) - len(rows)}

    def _bridge(self, r: Mapping[str, Any]) -> dict[str, Any] | None:
        tracks = [t for k in r["keys"] if (t := self.tracks.get(k)) is not None]
        kind, one = r["kind"], self.names.one
        genres = [one("genres", g) for g in r.get("genres") or ()]
        artists = [one("artists", a) for a in r.get("artists") or ()]
        ref = one("genres" if kind == "genre" else "artists", r["ref_id"]) if r["ref_id"] else None
        # what it rests on must be visible to them, or it would tell that it's there
        if not tracks or None in genres or None in artists or (r["ref_id"] and ref is None):
            return None
        if kind in ("cover", "artist") and len(tracks) < min(2, len(r["keys"])):
            return None
        g, a = [x["name"] for x in genres if x], [x["name"] for x in artists if x]
        name = ref["name"] if ref else ""
        features = [_FEATURES[f] for f in r.get("features") or () if f in _FEATURES]
        moods = [m for i in r.get("moods") or () if (m := one("moods", i)) is not None]
        text = {
            "genre": lambda: f"{name} connects {g[0]} and {g[1]}." if name else f"Tracks that are both {g[0]} and {g[1]}.",
            "artist": lambda: f"{name} made both {g[0]} and {g[1]}.",
            "cover": lambda: f"A song that exists as {g[0]} and as {g[1]}.",
            "remix": lambda: f"{a[1]} remixed {a[0]}.",
            "collaboration": lambda: f"{a[0]} and {a[1]} made music together.",
            "sound": lambda: f"{g[0]} that sounds like {g[1]}: alike in {_join([*features, *(['mood'] if moods else [])])}.",
        }[kind]()  # fmt: skip
        sides = [
            {"genre": genres[n] if genres else None, "artist": artists[n] if artists else None, **self.who.out(r["sides"][n])}
            for n in (0, 1)
        ]  # fmt: skip
        return {"kind": kind, "text": text, "about": ref, "sides": sides, "moods": moods, "tracks": tracks}

    def _contrasts(self) -> dict[str, Any]:
        rows = []
        # (with one person unnamed in a small group, "more than someone else" would be about exactly them)
        for r in [] if self.people.guarded else self.found["contrasts"]:
            kind, value = r["kind"], r["value"]
            if kind == "sound":
                about: dict[str, Any] | None = {"id": value, "name": _FEATURES[value]}
            else:
                about = self.names.one(
                    {"genre": "genres", "decade": "decades", "language": "languages"}[kind], value
                )
            if about is None:
                continue
            more, less = (self.who.out(r[side], r["shares"], share=True) for side in ("more", "less"))
            if kind == "sound":
                text = f"{_upper(_music_of(more))} is {_MORE[value]} than {_music_of(less)}."
            else:
                what = {"genre": "{}", "decade": "music from the {}", "language": "music in {}"}[kind].format(
                    about["name"]
                )
                text = f"There's much more {what} in {_music_of(more)} than in {_music_of(less)}."
            rows.append({"kind": kind, "about": about, "text": text, "more": more, "less": less})
        return {"items": rows, "hidden": 0}


def _types(db: Session, keys: Iterable[str]) -> dict[str, list[dict[str, str]]]:
    """The version types of recordings, by key, as ``{id, name}``."""
    from sonara.services.versions.service import active_types, types_map

    ids = [uuid.UUID(k[2:]) for k in dict.fromkeys(keys) if k.startswith("t:")]
    if not ids:
        return {}
    names = types_map(db)
    return {f"t:{i}": [{"id": s, "name": names[s].name} for s in slugs if s in names]
            for i, slugs in active_types(db, ids).items()}  # fmt: skip


# --- which recording of a song ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class VersionChoice:
    """Which recording of a song suits the group. ``other``: a second one, when groups clearly differ. ``ranks``: the
    cost per member id (lower is better)."""

    track_id: uuid.UUID
    other: uuid.UUID | None = None
    ranks: dict[uuid.UUID, float] = field(default_factory=dict)


NEVER = 20.0  # what someone excluded or disliked: weighs heavily, without always deciding
WORST = 5.0  # any other preference
OTHER_EXPLICIT = 0.5  # the clean one for someone who prefers explicit, or the other way round
OTHER_VERSION = 0.4  # they play another recording of it instead of this one
UNHEARD = 0.2  # they play none of them
APART = 0.35  # by how much a second version must suit someone better
GROUP = 1 / 3  # of the weight, before there are two groups


def group_version(
    db: Session, tastes: Mapping[uuid.UUID, MemberTaste], work_id: uuid.UUID, *, allow_two: bool = False
) -> VersionChoice | None:
    """The recording of a composition the group would like best (None: none of them fits anyone).

    Over its available recordings (confirmed links only, with recordings made from them, such as a remix): everyone's
    version preferences by their weight, and the recording most of them play already where those leave it open.
    ``allow_two``: also the second one, when a third or more of the group clearly prefers it."""
    from sonara.services.versions.prefs import Prefs
    from sonara.services.versions.service import active_types

    r, t = RecordingRelationship.__table__, Track.__table__
    performs = select(r.c.track_id).where(
        r.c.composition_id == work_id, r.c.kind == "recording_of", r.c.status == "confirmed"
    )
    made_from = select(r.c.track_id).where(
        r.c.related_track_id.in_(performs), r.c.kind == "derived_from", r.c.status == "confirmed"
    )
    rows = db.execute(
        select(t.c.id, t.c.explicit)
        .where(or_(t.c.id.in_(performs), t.c.id.in_(made_from)), t.c.available.is_(True), t.c.deleted_at.is_(None))
        .order_by(t.c.added_at, t.c.id)
    ).all()  # fmt: skip
    if not rows:
        return None
    ids = [row[0] for row in rows]
    types = active_types(db, ids)
    costs: dict[uuid.UUID, dict[uuid.UUID, float]] = {i: {} for i in ids}
    weights: dict[uuid.UUID, float] = {}
    for member_id, taste in tastes.items():
        weights[member_id] = max(0.0, taste.weight if taste.weight is not None else 1.0)
        v = taste.profile.versions
        prefs = Prefs(v.mode, v.preferred_types, v.excluded_types, v.explicit or "any")
        disliked = set(taste.profile.dislikes.tracks)
        played = {a.track_id: a.score for a in taste.profile.affinities if a.track_id in costs}
        best = max(played.values(), default=0.0)
        for track_id, explicit in rows:
            version, words = prefs.rank(types.get(track_id, ()), explicit)
            if version == 99 or f"t:{track_id}" in disliked:
                cost = NEVER
            else:
                familiar = OTHER_VERSION * (1 - played.get(track_id, 0.0) / best) if best > 0 else UNHEARD
                cost = min(WORST, float(version)) + OTHER_EXPLICIT * words + familiar
            costs[track_id][member_id] = round(cost, 4)
    if not weights:
        return VersionChoice(ids[0])
    if not any(weights.values()):
        weights = dict.fromkeys(weights, 1.0)
    total = sum(weights.values())

    def group_cost(track_id: uuid.UUID) -> float:
        return sum(weights[m] * c for m, c in costs[track_id].items())

    best_id = min(ids, key=lambda i: (group_cost(i), ids.index(i)))
    if all(c >= NEVER for c in costs[best_id].values()):
        return None
    other: uuid.UUID | None = None
    if allow_two:
        found: list[tuple[float, int, uuid.UUID]] = []
        for i in ids:
            gains = {m: costs[best_id][m] - costs[i][m] for m in weights}
            group = sum(weights[m] for m, gain in gains.items() if gain >= APART and costs[i][m] < NEVER)
            if i != best_id and group >= GROUP * total and group < total:
                saved = sum(weights[m] * max(0.0, gain) for m, gain in gains.items())
                found.append((-saved, ids.index(i), i))
        if found:
            other = min(found)[2]
    return VersionChoice(best_id, other, dict(costs[best_id]))
