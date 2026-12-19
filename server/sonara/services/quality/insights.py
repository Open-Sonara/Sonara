"""QC: Sonara Rewind's ``quality_insights`` (§52.41): library quality changes, upgrades completed (history entries
with ``verified`` true), the compliance trend; listening quality only for periods with ``listening_events.delivered``
(captured from 1.8.0 on by QS), and said so; nothing fabricated for earlier periods (QD30).

Two kinds of insight, kept apart:

* **Library** (the shared library's quality, for people with ``quality.use``): verified upgrades completed in the
  period (``asset_replaced``/``asset_attached`` with ``verified``), how many brought lossless where there was none,
  how many replaced a temporary fallback, the formats they arrived in, restorations of previous assets, and the
  compliance trend (recordings whose compliance improved or worsened, from QP's ``classified`` entries), each from
  the durable history's ``before``/``after``. A card exists only when its count isn't zero.
* **Listening** (the person's own plays): the share of plays delivered lossless, hi-res (lossless above 16 bits or
  48 kHz) or transcoded, played remotely, or from a fallback asset — counted only over plays that recorded what was
  delivered. Plays before 1.8.0 have no such record: a period without any is ``available: false`` with the reason,
  and a period that only partly has them says how many plays it covers and since when.

Cards (``QUALITY_CARDS``) can be hidden like the other Rewind insights (``preferences.rewind.hidden_cards``).
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

if TYPE_CHECKING:
    from sonara.models import User

QUALITY_CARDS = ("quality_upgrades", "quality_formats", "quality_restorations", "quality_compliance",
                 "quality_listening")  # fmt: skip
LIBRARY_CARDS = ("quality_upgrades", "quality_formats", "quality_restorations", "quality_compliance")
COMPLIANCE_ORDER = ("preferred", "acceptable", "temporary", "below_minimum")
UPGRADES = ("asset_replaced", "asset_attached")
MAX_ROWS = 5000
NO_DELIVERED = "Sonara records the quality it delivered for each play from version 1.8.0 on; plays in this period " \
               "were before that, so there's nothing to show."  # fmt: skip
SUMMARIZED = "The plays of this period were summarized: which file each one delivered isn't known any more."
NO_PERMISSION = "Library quality insights need the quality.use permission."


def _window(column: Any, start: datetime | None, end: datetime) -> list[Any]:
    clauses = [column < end]
    if start is not None:
        clauses.append(column >= start)
    return clauses


def _summary(value: Any) -> dict[str, Any]:
    data = value if isinstance(value, dict) else {}
    return {k: data.get(k) for k in ("codec", "bitrate_kbps", "sample_rate_hz", "bit_depth", "lossless", "tier",
                                     "tier_kind")}  # fmt: skip


def _library(db: Session, start: datetime | None, end: datetime) -> list[dict[str, Any]]:
    from sonara.models import QualityHistory

    cards: list[dict[str, Any]] = []
    rows = db.execute(select(QualityHistory.track_id, QualityHistory.track_title, QualityHistory.artist_name,
                             QualityHistory.before, QualityHistory.after, QualityHistory.created_at,
                             QualityHistory.count.label("n"))
                      .where(QualityHistory.action.in_(UPGRADES), QualityHistory.verified.is_(True),
                             *_window(QualityHistory.created_at, start, end))
                      .order_by(QualityHistory.created_at.desc()).limit(MAX_ROWS)).all()  # fmt: skip
    if rows:
        total = sum(int(r.n or 1) for r in rows)
        lossless = sum(
            int(r.n or 1)
            for r in rows
            if (r.after or {}).get("lossless") is True and (r.before or {}).get("lossless") is not True
        )
        fallbacks = sum(
            int(r.n or 1) for r in rows if (r.before or {}).get("tier_kind") in ("temporary", "emergency")
        )
        examples = [{"track_id": str(r.track_id) if r.track_id else None, "title": r.track_title,
                     "artist": r.artist_name, "before": _summary(r.before), "after": _summary(r.after),
                     "at": r.created_at.isoformat() if r.created_at else None} for r in rows[:5]]  # fmt: skip
        cards.append({"type": "quality_upgrades", "count": total, "lossless": lossless, "fallbacks_replaced": fallbacks,
                      "examples": examples})  # fmt: skip
        formats = Counter(str((r.after or {}).get("codec")) for r in rows if (r.after or {}).get("codec"))
        if formats:
            cards.append({"type": "quality_formats",
                          "formats": [{"codec": c, "count": n} for c, n in formats.most_common(5)]})  # fmt: skip
    restored = db.scalar(select(func.coalesce(func.sum(QualityHistory.count), 0)).where(
        QualityHistory.action == "rollback_completed", *_window(QualityHistory.created_at, start, end))) or 0  # fmt: skip
    if restored:
        cards.append({"type": "quality_restorations", "count": int(restored)})
    improved = worsened = 0
    for before, after, count in db.execute(select(QualityHistory.before, QualityHistory.after, QualityHistory.count)
                                           .where(QualityHistory.action == "classified",
                                                  *_window(QualityHistory.created_at, start, end))
                                           .limit(MAX_ROWS)):  # fmt: skip
        was, now = (before or {}).get("compliance"), (after or {}).get("compliance")
        if was in COMPLIANCE_ORDER and now in COMPLIANCE_ORDER and was != now:
            if COMPLIANCE_ORDER.index(now) < COMPLIANCE_ORDER.index(was):
                improved += int(count or 1)
            else:
                worsened += int(count or 1)
    if improved or worsened:
        from sonara.services.quality.digest import compliance_now

        cards.append({"type": "quality_compliance", "improved": improved, "worsened": worsened,
                      "now": compliance_now(db)})  # fmt: skip
    return cards


def _listening(db: Session, user: User, start: datetime | None, end: datetime) -> tuple[dict[str, Any] | None,
                                                                                         dict[str, Any]]:  # fmt: skip
    """(the listening card or None, the listening part's availability)."""
    from sonara.models import ListeningEvent, TimeMachineState
    from sonara.services.imported_history import native_only

    window = (
        ListeningEvent.user_id == user.id,
        ListeningEvent.counted.is_(True),
        native_only(),  # delivered quality exists only for plays streamed here (never for imported history)
        *_window(ListeningEvent.started_at, start, end),
    )
    total = int(db.scalar(select(func.count()).select_from(ListeningEvent).where(*window)) or 0)
    rows = db.execute(select(ListeningEvent.delivered, ListeningEvent.started_at)
                      .where(*window, ListeningEvent.delivered.isnot(None)).limit(50_000)).all()  # fmt: skip
    covered = [d for d, _ in rows if isinstance(d, dict)]
    if not covered:
        reason = NO_DELIVERED if total else "No plays in this period."
        state = db.get(TimeMachineState, user.id)
        if (
            state is not None
            and state.sealed_before is not None
            and (start is None or start.date() < state.sealed_before)
        ):
            reason = SUMMARIZED
        return None, {"available": False, "reason": reason,
                      "covered_plays": 0, "total_plays": total, "since": None}  # fmt: skip
    since = min(at for _, at in rows)
    n = len(covered)

    def share(test: Any) -> float:
        return round(sum(1 for d in covered if test(d)) * 100.0 / n, 1)

    def hires(d: dict[str, Any]) -> bool:
        return (
            bool(d.get("lossless"))
            and not d.get("transcoded")
            and (int(d.get("bit_depth") or 0) > 16 or int(d.get("sample_rate_hz") or 0) > 48000)
        )

    card = {"type": "quality_listening", "plays": n,
            "lossless_share": share(lambda d: bool(d.get("lossless")) and not d.get("transcoded")),
            "hires_share": share(hires), "transcoded_share": share(lambda d: bool(d.get("transcoded"))),
            "remote_share": share(lambda d: d.get("network") == "remote"),
            "fallback_plays": sum(1 for d in covered if d.get("fallback"))}  # fmt: skip
    part = {"available": True, "reason": None if n == total else
            f"Only {n} of {total} plays recorded what was delivered (Sonara records it from version 1.8.0 on).",
            "covered_plays": n, "total_plays": total, "since": since.isoformat()}  # fmt: skip
    return card, part


def for_period(db: Session, user: User, start: datetime | None, end: datetime) -> dict[str, Any]:
    """The ``quality_insights`` block of a Rewind report (``{"available": false, "reason"}`` parts where data
    doesn't exist for the period). ``start`` None: all time. Returns ``{cards, library, listening}``."""
    from sonara.models import QualityHistory

    cards: list[dict[str, Any]] = []
    if user.has_permission("quality.use"):
        used = db.scalar(select(exists().where(QualityHistory.created_at.isnot(None))))
        library_cards = _library(db, start, end) if used else []
        cards.extend(library_cards)
        library = {"available": bool(library_cards),
                   "reason": None if library_cards else "Nothing changed in the library's quality in this period."}  # fmt: skip
    else:
        library = {"available": False, "reason": NO_PERMISSION}
    card, listening = _listening(db, user, start, end)
    if card is not None:
        cards.append(card)
    return {"cards": cards, "library": library, "listening": listening}


__all__ = ["LIBRARY_CARDS", "NO_PERMISSION", "QUALITY_CARDS", "for_period"]
