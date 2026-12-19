"""What Sonara recommended to a person (``recommendation_offers``; spec §58.15): written where a list is made, marked when
it was on a screen. What was *chosen* isn't written anywhere: plays say what they were started from, and ``outcomes``
puts the two together.

It is a record about one person like their history, with the same switches: nothing is written while their history or
"Remember recommendations" is off, in a private session, or when the server doesn't keep offers. It goes with the history,
the account and into ``GET /me/export``, and after ``insights.retention.offers`` days only sums per day stay
(``retention``). Writing one never disturbs the list: what goes wrong here is logged and the list is shown.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, func, select, text, tuple_
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    ExternalRecording,
    PrivateSession,
    RecommendationOffer,
    RecommendationOfferDay,
    User,
)
from sonara.models.recommendation_offers import OFFER_OUTCOMES
from sonara.services.insights import config, merges, preferences
from sonara.services.insights.discovery import algorithms

logger = logging.getLogger(__name__)

__all__ = ["Offer", "export", "history_deleted", "module_removed", "record", "recording", "shown"]

BATCH = 1000
MAX_SETS = 20  # lists one recording is remembered in; more of one month add nothing
MAX_SHOWN = 100  # lists one request may say were on a screen


@dataclass(frozen=True, slots=True)
class Offer:
    """``key``: ``t:<track>``, ``x:<reference recording>`` or ``a:<artist>``. ``set``: the list it was in. ``providers``: the
    services or modules it came from."""

    key: str
    algorithm: str
    set: str = ""
    providers: tuple[str, ...] = ()


def recording(db: Session, user: User, *, now: datetime | None = None) -> bool:
    """Whether Sonara may remember what it recommends to this person now."""
    if not user.history_enabled:
        return False
    settings = config.settings(db)
    if not (settings.enabled and settings.record_offers):
        return False
    mine = preferences.get(db, user)
    if not (mine.enabled and mine.record_outcomes):
        return False
    now = now or utcnow()
    private = select(PrivateSession.id).where(
        PrivateSession.user_id == user.id, PrivateSession.started_at <= now, PrivateSession.ends_at > now
    )
    return db.scalar(private.limit(1)) is None


_UPSERT = text(f"""
INSERT INTO recommendation_offers AS o (user_id, month, surface, algorithm, recording_key, algorithm_version, providers,
  sets, first_at, last_at)
SELECT :user_id, :month, :surface, n.algorithm, n.key, n.version, string_to_array(n.providers, E'\\n')::varchar[],
  string_to_array(n.sets, E'\\n')::varchar[], :now, :now
FROM unnest(CAST(:algorithms AS text[]), CAST(:keys AS text[]), CAST(:versions AS int[]), CAST(:providers AS text[]),
  CAST(:sets AS text[])) AS n(algorithm, key, version, providers, sets)
ON CONFLICT (user_id, month, surface, algorithm, recording_key) DO UPDATE SET times = o.times + 1, last_at = excluded.last_at,
  algorithm_version = excluded.algorithm_version,
  providers = ARRAY(SELECT DISTINCT p FROM unnest(o.providers || excluded.providers) AS p ORDER BY p),
  sets = (ARRAY(SELECT DISTINCT s FROM unnest(o.sets || excluded.sets) AS s ORDER BY s))[1:{MAX_SETS}]
""")  # noqa: S608 - a constant, values are bound


def record(
    db: Session, user: User, surface: str, offered: Iterable[Offer], *, now: datetime | None = None
) -> int:
    """Remember a list that was just made: one statement per thousand recordings. Returns how many."""
    if surface not in algorithms.SURFACES:
        raise ValueError(f"unknown surface {surface!r}")
    found: dict[tuple[str, str], tuple[set[str], set[str]]] = {}
    for offer in offered:
        providers, sets = found.setdefault((offer.algorithm[:64], offer.key), (set(), set()))
        providers.update(p[:64] for p in offer.providers if p)
        if offer.set:
            sets.add(algorithms.set_of(surface, offer.set))
    if not found:
        return 0
    now = now or utcnow()
    try:
        if not recording(db, user, now=now):
            return 0
        rows = sorted(found.items())  # one order, so two lists made at once can't block each other
        with db.begin_nested():
            for start in range(0, len(rows), BATCH):
                part = rows[start : start + BATCH]
                db.execute(_UPSERT, {
                    "user_id": user.id, "month": month_of(now), "surface": surface, "now": now,
                    "algorithms": [a for (a, _), _ in part], "keys": [k for (_, k), _ in part],
                    "versions": [_version(a) for (a, _), _ in part],
                    "providers": ["\n".join(sorted(p)) for _, (p, _) in part],
                    "sets": ["\n".join(sorted(s)) for _, (_, s) in part],
                })  # fmt: skip
        return len(rows)
    except Exception:
        logger.warning(
            "could not remember a list of recommendations", exc_info=True, extra={"surface": surface}
        )
        return 0


def _version(algorithm: str) -> int:
    found = algorithms.ALGORITHMS.get(algorithm)
    return found.version if found is not None else 1


def month_of(at: datetime) -> date:
    return at.date().replace(day=1)


# Which recordings of a list are on the screen now; an older making of it may have had others.
_MADE_TO_LOOK_AT = (
    "last_at > :now - interval '2 days'"  # made when it's opened; yesterday's may still be open
)
_LATEST = """(algorithm, last_at) IN (SELECT r.algorithm, max(r.last_at) FROM recommendation_offers r
  WHERE r.user_id = :user_id AND r.month = ANY(:months) AND r.surface = :surface GROUP BY r.algorithm)"""  # made by a job
_ON_SCREEN = {"discover": _LATEST, "watch": _LATEST, "blend": "true"}  # a Blend's discoveries only grow


def shown(db: Session, user: User, lists: Sequence[tuple[str, str]], *, now: datetime | None = None) -> int:
    """These lists (surface, name of the list) were on the person's screen: their recordings count as shown from now on,
    those that were already stay as they are. Returns how many are new."""
    now = now or utcnow()
    if not lists or not recording(db, user, now=now):
        return 0
    this = month_of(now)
    last = (this.replace(month=this.month - 1) if this.month > 1 else this.replace(year=this.year - 1, month=12))  # fmt: skip
    wanted = sorted({(surface, algorithms.set_of(surface, name)) for surface, name in lists})[:MAX_SHOWN]
    count = 0
    for surface in sorted({s for s, _ in wanted}):
        names = [name for s, name in wanted if s == surface]
        statement = f"""UPDATE recommendation_offers SET shown_at = :now
WHERE user_id = :user_id AND month = ANY(:months) AND surface = :surface AND shown_at IS NULL
  AND sets && CAST(:names AS varchar[]) AND {_ON_SCREEN.get(surface, _MADE_TO_LOOK_AT)}"""  # noqa: S608 - fixed SQL
        marked = db.execute(text(statement), {
            "now": now, "user_id": user.id, "months": [last, this], "surface": surface, "names": names,
        })  # fmt: skip
        count += int(getattr(marked, "rowcount", 0) or 0)
    return count


# --- it goes with the history, and follows the library --------------------------------------------------------------------


def history_deleted(
    db: Session, user_id: uuid.UUID, *, since: datetime | None = None, until: datetime | None = None,
    before: datetime | None = None, about: Collection[str] | None = None, dry_run: bool = False,
) -> int:  # fmt: skip
    """The person deleted their listening history: all of it, what was played from ``since`` to ``until``, or only of some
    music (``about``: recording keys, and ``a:<artist>``). Goes what was recommended to them then. The sums of a day name no
    music, so they stay in the last case. ``before``: a deletion applied again after a restore spares what happened after it.
    Returns how many recommendations it is about; with ``dry_run`` nothing goes."""
    model, day = RecommendationOffer, RecommendationOfferDay
    mine, sums = [model.user_id == user_id], [day.user_id == user_id]
    if since is not None:
        mine.append(model.last_at >= since)
        sums.append(day.day >= since.date())
    if until is not None:
        mine.append(model.first_at < until)
        sums.append(day.day < until.date())
    if before is not None:
        mine.append(model.first_at <= before)
        sums.append(day.day <= before.date())
    if about is not None:
        mine.append(in_values(model.recording_key, list(about)))
    if dry_run:
        return int(db.scalar(select(func.count()).select_from(model).where(*mine)) or 0)
    if about is None:
        db.execute(delete(day).where(*sums))
    return int(getattr(db.execute(delete(model).where(*mine)), "rowcount", 0) or 0)


def export(db: Session, user_id: uuid.UUID, *, batch: int = 2000) -> Iterator[list[dict[str, Any]]]:
    """For ``GET /me/export``, in batches. Somebody whose library is limited gets nothing about tracks they can't see."""
    from sonara.services import restrictions

    user = db.get(User, user_id)
    limited = user is not None and restrictions.of(user).active
    model = RecommendationOffer
    order = (model.month, model.surface, model.algorithm, model.recording_key)
    last: tuple[Any, ...] | None = None
    while True:
        stmt = select(model).where(model.user_id == user_id)
        if last is not None:
            stmt = stmt.where(tuple_(*order) > tuple_(*last))
        rows = list(db.scalars(stmt.order_by(*order).limit(batch)))
        if not rows:
            return
        names = _names(db, [r.recording_key for r in rows])
        told = [{"recording": r.recording_key, **names.get(r.recording_key, {}), "surface": r.surface, "algorithm": r.algorithm,
                "version": r.algorithm_version, "providers": list(r.providers), "lists": list(r.sets), "times": r.times,
                "first_at": r.first_at.isoformat(), "last_at": r.last_at.isoformat(),
                "shown_at": r.shown_at.isoformat() if r.shown_at else None}
                for r in rows if not (limited and r.recording_key[:2] == "t:" and r.recording_key not in names)]  # fmt: skip
        if told:
            yield told
        last = tuple(getattr(rows[-1], column.key) for column in order)


def _names(db: Session, recordings: Sequence[str]) -> dict[str, dict[str, Any]]:
    """What these are called: tracks the person may see, recordings from outside, artists."""
    from sonara.services import privacy

    ids: dict[str, list[uuid.UUID]] = {"t": [], "x": [], "a": []}
    for key in recordings:
        if key[:1] in ids:
            ids[key[:1]].append(uuid.UUID(key[2:]))
    out: dict[str, dict[str, Any]] = {
        f"t:{i}": {"title": track.title, "artists": ", ".join(a.name for a in track.display_artists)}
        for i, track in privacy._tracks(db, set(ids["t"])).items()
    }
    outside = select(ExternalRecording.id, ExternalRecording.title, ExternalRecording.artists)
    for ident, title, artists in db.execute(outside.where(in_values(ExternalRecording.id, ids["x"]))):
        out[f"x:{ident}"] = {"title": title, "artists": ", ".join(artists or [])}
    for ident, name in db.execute(select(Artist.id, Artist.name).where(in_values(Artist.id, ids["a"]))):
        out[f"a:{ident}"] = {"artists": name}
    return out


def export_days(db: Session, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """What is left of older ones, for ``GET /me/export``."""
    rows = db.scalars(select(RecommendationOfferDay).where(RecommendationOfferDay.user_id == user_id)
                      .order_by(RecommendationOfferDay.day, RecommendationOfferDay.surface, RecommendationOfferDay.algorithm))  # fmt: skip
    return [{"day": r.day.isoformat(), "surface": r.surface, "algorithm": r.algorithm, "version": r.algorithm_version,
             "providers": list(r.providers), **{name: getattr(r, name) for name in OFFER_OUTCOMES}} for r in rows]  # fmt: skip


_KEYS = {"track": "t", "artist": "a"}
_MOVE = text("""
INSERT INTO recommendation_offers AS o (user_id, month, surface, algorithm, recording_key, algorithm_version, providers,
  sets, times, first_at, last_at, shown_at)
SELECT user_id, month, surface, algorithm, :new, algorithm_version, providers, sets, times, first_at, last_at, shown_at
FROM recommendation_offers WHERE recording_key = :old
ON CONFLICT (user_id, month, surface, algorithm, recording_key) DO UPDATE SET times = o.times + excluded.times,
  first_at = least(o.first_at, excluded.first_at), last_at = greatest(o.last_at, excluded.last_at),
  shown_at = least(o.shown_at, excluded.shown_at),
  providers = ARRAY(SELECT DISTINCT p FROM unnest(o.providers || excluded.providers) AS p ORDER BY p),
  sets = (ARRAY(SELECT DISTINCT s FROM unnest(o.sets || excluded.sets) AS s ORDER BY s))[1:20]
""")


@merges.on_merge
def merged(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """Two tracks or artists became one: what was offered of one was offered of the other."""
    if kind not in _KEYS:
        return
    old = f"{_KEYS[kind]}:{source_id}"
    db.execute(_MOVE, {"old": old, "new": f"{_KEYS[kind]}:{target_id}"})
    db.execute(delete(RecommendationOffer).where(RecommendationOffer.recording_key == old))


_DAY = "user_id, day, surface, algorithm, algorithm_version"
_RENAMED = text(f"""
WITH gone AS (DELETE FROM recommendation_offer_days WHERE providers @> ARRAY[CAST(:p AS varchar)] RETURNING *)
INSERT INTO recommendation_offer_days AS d ({_DAY}, providers, {", ".join(OFFER_OUTCOMES)})
SELECT {_DAY}, array_remove(providers, CAST(:p AS varchar)) AS rest, {", ".join(f"sum({c})" for c in OFFER_OUTCOMES)}
FROM gone GROUP BY {_DAY}, rest
ON CONFLICT ({_DAY}, providers) DO UPDATE SET {", ".join(f"{c} = d.{c} + excluded.{c}" for c in OFFER_OUTCOMES)}
""")  # noqa: S608 - constants, the value is bound


def module_removed(db: Session, provider: str) -> None:
    """A module's data is removed: offers only it made go, others no longer name it."""
    for model in (RecommendationOffer, RecommendationOfferDay):
        db.execute(delete(model).where(model.providers == [provider]))
    db.execute(text("UPDATE recommendation_offers SET providers = array_remove(providers, CAST(:p AS varchar)) "
                    "WHERE providers @> ARRAY[CAST(:p AS varchar)]"), {"p": provider})  # fmt: skip
    # the services are part of a sum's key, so two of them may become one
    db.execute(_RENAMED, {"p": provider})
