"""Taste evolution (decisions §9.2): comparing 2 to 6 periods of one person's listening. **Owned by BE (eras).**

:func:`compare` profiles each period (``analytics.profile``: rollups for complete months, bounded raw reads for the
rest) and compares them on the chosen dimensions (``analytics.DIMENSIONS``: artists, genres, albums, recordings,
version types, listening frequency, artist diversity, discovery rate, release decades, languages, moods, audio
features and delivered quality). Counts are normalized per covered day (the days some source of the person's history
covers, so a period half outside the history isn't diluted) and as shares; each period carries its coverage;
differences between consecutive periods are labeled ``measured`` (counts, shares) or ``estimated`` (moods, audio
features), and trends across three or more periods ``inferred``.

Results are cached in ``timemachine_comparisons`` under a key built from the resolved days of every period, the
dimensions, the person's time zone, sources, exclusions and restrictions, the rollups' ``data_version`` and the
algorithm (a rebuild or any of those changes misses the cache). Answers reaching the months not yet in the rollups
(read raw, so new plays show up) are kept an hour, others a week. A cached comparison can be shared (subject
``comparison``, its id).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import ListeningEvent, TimeMachineComparison, User
from sonara.services.timemachine import analytics, history, registry, shares
from sonara.services.timemachine.history import HistoryScope
from sonara.services.timemachine.periods import Period

__all__ = ["LIVE_TTL", "MAX_PERIODS", "MIN_PERIODS", "STABLE_TTL", "compare", "get_comparison", "now_period"]

VERSION = registry.ALGORITHM_VERSIONS["compare"]
MIN_PERIODS, MAX_PERIODS = 2, 6
LIVE_TTL = timedelta(hours=1)
STABLE_TTL = timedelta(days=7)
KEEP_PER_PERSON = 100
DEFAULT_TOP = 10
BASIS_LABELS = {"measured": "Measured from your plays", "estimated": "Estimated from audio analysis",
                "inferred": "A trend inferred from three or more periods"}  # fmt: skip


def now_period(sc: HistoryScope) -> Period:
    """ "Now": the last 12 months up to today (what comparisons against current listening use)."""
    first = sc.today - timedelta(days=364)
    return analytics.range_period(first, sc.today, "The last 12 months")


def _dimensions(dimensions: Sequence[str] | None) -> list[str]:
    if not dimensions:
        return list(analytics.DIMENSIONS)
    unknown = sorted({d for d in dimensions if d not in analytics.DIMENSIONS})
    if unknown:
        raise ValidationFailed(
            {"dimensions": [f"unknown: {', '.join(unknown)} (use {', '.join(analytics.DIMENSIONS)})"]}
        )
    return list(dict.fromkeys(dimensions))


def _unbuilt_mark(db: Session, sc: HistoryScope) -> list[Any] | None:
    """Before the first count (or once a full recount was asked for) no month can be marked to count again, so new or
    deleted plays wouldn't change the cache key: there, the number of plays and the latest one recorded are part of it
    (one index-only count). ``None`` once the history is counted."""
    if sc.complete_through is not None:
        return None
    count, latest = db.execute(
        select(func.count(), func.max(ListeningEvent.created_at)).where(ListeningEvent.user_id == sc.user_id)
    ).one()
    return [int(count), latest.isoformat() if latest is not None else None]


def _cache_key(
    sc: HistoryScope,
    periods: Sequence[Period],
    dimensions: Sequence[str],
    top: int,
    unbuilt: list[Any] | None = None,
) -> str:
    ex = sc.exclusions
    exclusions = hashlib.sha256(json.dumps(
        [sorted(map(str, ex.track_ids)), sorted(map(str, ex.external_ids)), sorted(ex.snapshot_keys),
         [[a.isoformat(), b.isoformat()] for a, b in ex.ranges]]).encode()).hexdigest()  # fmt: skip
    material = {
        "periods": [[p.spec, p.start_day.isoformat(), p.end_day.isoformat()] for p in periods],
        "dimensions": list(dimensions), "top": top, "today": sc.today.isoformat(), "scope": sc.cache_key,
        "sources": [sc.sources.imported, sorted(sc.sources.excluded)], "exclusions": exclusions,
        "restrictions": sc.restrictions.out(), "algorithm": VERSION, "unbuilt": unbuilt,
    }  # fmt: skip
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


def _warnings(
    covs: Sequence[dict[str, Any]], dimensions: Sequence[str], hidden: bool
) -> list[dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for cov in covs:
        for w in cov.get("warnings", []):
            found.setdefault(w["code"], w)
    if any(d in analytics.ESTIMATED for d in dimensions):
        found.setdefault("estimated_features", registry.warning("estimated_features"))
    if hidden:
        found.setdefault("restricted_hidden", registry.warning("restricted_hidden"))
    return list(found.values())


def compare(
    db: Session, user: User, periods: Sequence[Period], dimensions: Sequence[str] | None = None, *,
    top: int = DEFAULT_TOP,
) -> dict[str, Any]:  # fmt: skip
    """Compare 2 to 6 periods on ``dimensions`` (default all): ``{id, cached, computed_at, expires_at, tz,
    data_version, periods: [Period + {coverage, totals, scalars}], dimensions: {name: {dimension, kind, basis,
    values, items, differences, trends}}, basis_labels, warnings}``. Cached in ``timemachine_comparisons``."""
    if not MIN_PERIODS <= len(periods) <= MAX_PERIODS:
        raise ValidationFailed({"periods": [f"compare {MIN_PERIODS} to {MAX_PERIODS} periods"]})
    dims = _dimensions(dimensions)
    top = max(1, min(int(top), 50))
    sc = history.scope(db, user)
    key = _cache_key(sc, periods, dims, top, _unbuilt_mark(db, sc))
    now = utcnow()
    row = db.scalar(select(TimeMachineComparison).where(TimeMachineComparison.user_id == user.id,
                                                        TimeMachineComparison.cache_key == key,
                                                        TimeMachineComparison.expires_at > now))  # fmt: skip
    if row is not None:
        return {**row.result, "id": str(row.id), "cached": True}
    result = _compute(db, user, sc, periods, dims, top)
    # read from raw events (recent days, or months waiting to be counted again): more plays may still arrive there
    live = (sc.complete_through is None or any(p.end_day >= sc.complete_through for p in periods)
            or any(p.start_day.replace(day=1) <= month <= p.end_day for month in sc.dirty for p in periods))  # fmt: skip
    expires = now + (LIVE_TTL if live else STABLE_TTL)
    result.update(computed_at=utc_iso(now), expires_at=utc_iso(expires))
    stored = db.execute(insert(TimeMachineComparison).values(
        user_id=user.id, cache_key=key, result=result, created_at=now, expires_at=expires,
    ).on_conflict_do_update(constraint="uq_timemachine_comparisons_user_key",
                            set_={"result": result, "created_at": now, "expires_at": expires})
        .returning(TimeMachineComparison.id)).scalar_one()  # fmt: skip
    _prune(db, user, now)
    return {**result, "id": str(stored), "cached": False}


def _compute(db: Session, user: User, sc: HistoryScope, periods: Sequence[Period], dims: list[str], top: int
             ) -> dict[str, Any]:  # fmt: skip
    found = analytics.comparison(db, user, periods, dims, top=top, sc=sc)
    out_periods = []
    for p, cov, prof in zip(periods, found.coverage, found.profiles, strict=True):
        body = prof.out(top=0)
        out_periods.append({**p.out(), "coverage": cov, "totals": body["totals"], "scalars": body["scalars"]})
    return {"tz": sc.tz, "data_version": sc.data_version, "algorithm_version": VERSION, "periods": out_periods,
            "dimensions": {name: dc.out() for name, dc in found.dimensions.items()}, "basis_labels": BASIS_LABELS,
            "warnings": _warnings(found.coverage, dims, any(p.hidden for p in found.profiles))}  # fmt: skip


def _prune(db: Session, user: User, now: Any) -> None:
    """Forget the person's comparisons that expired more than a day ago, and keep at most 100."""
    db.execute(delete(TimeMachineComparison).where(TimeMachineComparison.user_id == user.id,
                                                   TimeMachineComparison.expires_at < now - timedelta(days=1)))  # fmt: skip
    old = list(db.scalars(select(TimeMachineComparison.id).where(TimeMachineComparison.user_id == user.id)
                          .order_by(TimeMachineComparison.created_at.desc()).offset(KEEP_PER_PERSON)))  # fmt: skip
    if old:
        db.execute(delete(TimeMachineComparison).where(TimeMachineComparison.id.in_(old)))


def get_comparison(db: Session, user: User, comparison_id: uuid.UUID) -> TimeMachineComparison:
    """A comparison the person made (NotFound for anyone else's or one that was forgotten)."""
    row = db.get(TimeMachineComparison, comparison_id)
    if row is None or row.user_id != user.id:
        raise NotFound("Comparison not found. Compare the periods again.")
    return row


def _share(
    db: Session, owner: User, subject_id: uuid.UUID | None, redactions: dict[str, bool]
) -> dict[str, Any]:
    """The frozen snapshot of a shared comparison: periods with their coverage state (source names only when not
    redacted), every dimension; listening minutes are left out with ``durations``."""
    if subject_id is None:
        raise NotFound("Comparison not found. Compare the periods again.")
    result = dict(get_comparison(db, owner, subject_id).result)
    durations = not redactions.get("durations", True)
    source_names = not redactions.get("source_names", True)
    out_periods = []
    for p in result.get("periods", []):
        cov = p.get("coverage") or {}
        totals = dict(p.get("totals") or {})
        scalars = dict(p.get("scalars") or {})
        if not durations:
            totals.pop("listened_ms", None)
            scalars.pop("minutes_per_day", None)
        # The kind lets `chapter_names` find a life chapter among the periods (its label is the chapter's name).
        out_periods.append({"kind": p.get("kind"), "label": p.get("label"), "start_day": p.get("start_day"),
                            "end_day": p.get("end_day"),
                            "coverage": {"state": cov.get("state"), "sources": [s.get("name") for s in
                                                                                cov.get("sources", [])]
                                         if source_names else None},
                            "totals": totals, "scalars": scalars})  # fmt: skip
    dimensions = {}
    for name, dim in (result.get("dimensions") or {}).items():
        dim = dict(dim)
        if name == "frequency" and not durations:
            dim["values"] = [
                {k: v for k, v in value.items() if k != "minutes_per_day"} for value in dim["values"]
            ]
        if name in ("artists", "albums"):  # library ids by the key recipients' restrictions are checked by
            id_key = "artist_id" if name == "artists" else "album_id"
            dim["items"] = [{**i, id_key: i.get("key")} for i in dim.get("items", [])]
            dim["differences"] = [{**d, "rising": [{**m, id_key: m.get("key")} for m in d.get("rising", [])],
                                   "falling": [{**m, id_key: m.get("key")} for m in d.get("falling", [])]}
                                  for d in dim.get("differences", [])]  # fmt: skip
            dim["trends"] = [{**t, id_key: t.get("key")} for t in dim.get("trends", [])]
        if name == "recordings":
            dim["items"] = [{"key": i.get("key"), "track_id": (i.get("track") or {}).get("id"),
                             "title": (i.get("track") or {}).get("title") or (i.get("reference") or {}).get("title"),
                             "values": i.get("values")} for i in dim.get("items", [])]  # fmt: skip
        dimensions[name] = dim
    return {"kind": "comparison", "label": "Taste comparison", "periods": out_periods, "dimensions": dimensions,
            "basis_labels": result.get("basis_labels"), "warnings": result.get("warnings", [])}  # fmt: skip


shares.register_subject("comparison", _share)
