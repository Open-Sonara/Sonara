"""The library's audio quality in distributions (spec 58.24), from what the scanner read and what Sonara Quality found.

* **Per recording** (the file that plays) and **per file** (all that are there) are two different countings; every list
  says which of the two it is.
* **A lossless format is a claim.** Whether a file really is lossless is only known after the deep analysis, and that is
  off by default: ``authenticity`` tells formats, analyzed files and what was found apart, and "not analyzed" is a number
  of its own, never "no problems".
* **Without a quality profile** nothing is above or below what is wanted: those tracks are counted as such, not as 0
  tracks below quality. Tracks Quality hasn't looked at yet (``unassessed``) are another number.

Numbers need ``quality.use`` wherever they are shown.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from typing import Any

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import aliased

from sonara.models import AudioAnalysisResult, AudioFile, RecordingQualityStatus, Track
from sonara.models.quality import AUTHENTICITY_VERDICTS, COMPLIANCE, TIER_KINDS
from sonara.services.insights import registry
from sonara.services.insights.library import checks
from sonara.services.insights.library.checks import Reader
from sonara.services.insights.library.formats import FORMATS
from sonara.services.insights.registry import Definition

__all__ = ["COMPLIANCE_NAMES", "TIER_NAMES", "VERDICT_NAMES", "count"]

COMPLIANCE_NAMES = {
    "preferred": "Preferred quality",
    "acceptable": "Acceptable",
    "temporary": "Only until something better comes",
    "below_minimum": "Below the wanted quality",
    "not_assessable": "Can't be told",
    "unavailable": "File not there",
    "no_profile": "No quality profile",
    "unassessed": "Not looked at yet",
}
TIER_NAMES = {
    "preferred": "Preferred",
    "acceptable": "Acceptable",
    "temporary": "Temporary",
    "emergency": "Emergency",
    "rejected": "Not wanted",
}
VERDICT_NAMES = {
    "no_indicators": "Nothing suspicious found",
    "possible_lossy_origin": "Possibly made from a lossy file",
    "likely_lossy_origin": "Probably made from a lossy file",
    "confirmed_by_source": "Confirmed by its source",
    "not_assessable": "Can't be told",
    "not_analyzed": "Not analyzed",
}
MAX_ROWS = 60  # sample rates and codecs of a strange library; the rest is added up

registry.define(
    Definition("below_quality", "Below the wanted quality", "count",
               "Tracks whose file is below what their quality profile asks for.",
               "A quality profile. Tracks without one are counted apart.", group="library"),
    Definition("authenticity", "Where the sound came from", "count",
               "What the deep analysis says about files: a lossless format alone doesn't make a file lossless, its sound can "
               "show that it was made from a lossy one. It is a judgment from the sound, not a proof.",
               "The deep analysis of Sonara Quality, which is off until somebody turns it on.", group="library"),
)  # fmt: skip


def count(reader: Reader, *, progress: Callable[[float], None] | None = None) -> dict[str, Any]:
    from sonara.services.quality.analysis import seen_files

    db = reader.db
    primary = aliased(AudioFile)
    per_recording = _shares(reader, primary, lambda columns: select(*columns).select_from(Track).join(
        primary, primary.id == Track.primary_audio_file_id).where(Track.available.is_(True)))  # fmt: skip
    per_file = _shares(reader, AudioFile, lambda columns: seen_files(
        db, select(*columns).select_from(AudioFile)).where(AudioFile.status == "present"))  # fmt: skip
    if progress is not None:
        progress(50)
    found = {"recordings": per_recording, "files": per_file, **_assessed(reader)}
    found["checks"] = {
        c.key: int(db.scalar(select(func.count(Track.id)).where(checks.condition(reader, c))) or 0)
        for c in checks.library_checks()
        if c.group == "quality"
    }
    return found


def _shares(reader: Reader, file: Any, statement: Callable[[list[Any]], Any]) -> dict[str, Any]:
    """Every distribution from one read: the files grouped by all their facts at once (a few hundred combinations),
    then added up per fact."""
    keys = list(FORMATS)
    grouped = [FORMATS[k].sql(file).label(k) for k in keys]
    sums = [
        func.count(),
        func.coalesce(func.sum(file.size_bytes), 0),
        func.coalesce(func.sum(file.duration_ms), 0),
        func.count(file.duration_ms),
    ]
    rows = reader.db.execute(statement([*grouped, *sums]).group_by(*grouped)).all()
    by: dict[str, dict[str | None, list[int]]] = {k: defaultdict(lambda: [0, 0, 0, 0]) for k in keys}
    total = [0, 0, 0, 0]
    for row in rows:
        amounts = [int(n) for n in row[len(keys) :]]
        for sum_of in (total, *(by[k][row[n]] for n, k in enumerate(keys))):
            for n, amount in enumerate(amounts):
                sum_of[n] += amount
    return {
        **_sums(total),
        "by": {k: _rows(k, by[k]) for k in keys},
    }  # fmt: skip


def _rows(key: str, found: dict[str | None, list[int]]) -> list[dict[str, Any]]:
    """Steps in their order, everything else by how many there are; not known last."""
    order = {v: n for n, (v, _) in enumerate(FORMATS[key].values)} if FORMATS[key].steps else {}
    sort = sorted(found.items(), key=lambda i: (i[0] is None, order.get(i[0] or "", 0), -i[1][0], i[0] or ""))
    rows: list[dict[str, Any]] = [{"id": i, **_sums(amounts)} for i, amounts in sort]
    if len(rows) <= MAX_ROWS:
        return rows
    kept, rest = rows[: MAX_ROWS - 1], rows[MAX_ROWS - 1 :]
    other = [sum(found[r["id"]][n] for r in rest) for n in range(4)]
    return [*kept, {"id": "other", **_sums(other)}]


def _sums(amounts: list[int]) -> dict[str, Any]:
    """``duration_ms`` is that of the files whose length is known: None when none of them is, not 0."""
    count, size, duration, timed = amounts
    return {"count": count, "bytes": size, "duration_ms": duration if timed or not count else None}


def _assessed(reader: Reader) -> dict[str, Any]:
    """One read of the recordings with what Quality stored about them and their playing file."""
    from sonara.services.quality import base
    from sonara.services.quality.analysis import ALGORITHM_VERSION

    primary, result, status = aliased(AudioFile), AudioAnalysisResult, RecordingQualityStatus
    current = and_(result.algorithm_version == ALGORITHM_VERSION,
                   result.content_version.is_not_distinct_from(primary.media_version))  # fmt: skip
    verdict = case(
        (and_(result.status == "ok", current),
         func.coalesce(result.authenticity_override, result.authenticity, "not_assessable")),
        else_="not_analyzed",
    ).label("verdict")  # fmt: skip
    failed = and_(result.status == "failed", current).label("failed")
    compliance = func.coalesce(status.compliance, "unassessed").label("compliance")
    columns: list[Any] = [
        primary.lossless,
        verdict,
        failed,
        compliance,
        status.tier_kind,
        status.upgrade_available,
    ]
    rows = reader.db.execute(
        select(*columns, func.count()).select_from(Track)
        .join(primary, primary.id == Track.primary_audio_file_id)
        .outerjoin(result, result.audio_file_id == primary.id)
        .outerjoin(status, status.track_id == Track.id)
        .where(Track.available.is_(True)).group_by(*columns)
    ).all()  # fmt: skip
    authenticity = {
        kind: dict.fromkeys((*AUTHENTICITY_VERDICTS, "not_analyzed"), 0)
        for kind in ("lossless", "lossy", "unknown")
    }
    by_compliance = dict.fromkeys((*COMPLIANCE, "unassessed"), 0)
    tiers = dict.fromkeys(TIER_KINDS, 0)
    failures = upgrades = 0
    for lossless, found, broken, wanted, tier, upgrade, n in (tuple(r) for r in rows):
        kind = "unknown" if lossless is None else "lossless" if lossless else "lossy"
        authenticity[kind][found] += int(n)
        by_compliance[wanted] += int(n)
        if tier is not None:
            tiers[tier] += int(n)
        failures += int(n) if broken else 0
        upgrades += int(n) if upgrade else 0
    counted = sum(by_compliance.values())
    not_analyzed = sum(kind["not_analyzed"] for kind in authenticity.values())
    return {
        "authenticity": authenticity,
        "analysis": {"analyzed": counted - not_analyzed, "not_analyzed": not_analyzed, "failed": failures,
                     "scanning": bool(base.settings(reader.db).analysis_scan_enabled)},
        "compliance": by_compliance,
        "tiers": tiers,
        "with_profile": counted - by_compliance["no_profile"] - by_compliance["unassessed"],
        "upgrades": upgrades,
    }  # fmt: skip
