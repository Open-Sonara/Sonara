"""What a duplicate merge does to recording data (Phase 33, §48.8 and §48.19).

Merging duplicates folds one ``tracks`` row into another (:func:`sonara.services.library.duplicates.merge_track_into`).
Before the folded row is deleted, what Sonara knows about the recording moves to the kept one, in the same
transaction:

- version types: a person's decision beats detection, then the stronger status (confirmed, rejected, suggested),
  then the higher confidence;
- credits: the same role and name once (a person's credit beats a detected one); when the kept track's credits are
  locked (a person set them) its list stays as it is, and the folded track's lock moves over when the kept one has
  none;
- relationships in both directions: links to compositions, "derived from" links it has and links other recordings
  have to it. A link the kept track already has is combined (the stronger one wins), and links that would point the
  kept track at itself or close a derivation loop are dropped;
- similarity evidence, a composition's original recording, the review trail and the local fingerprint database.

A ``merge`` review row (subject ``recording``) records what moved and what had to be dropped.

:func:`conflicts` says why recordings shouldn't be merged without a person looking: different confirmed version
types (or one confirmed what the other rejected) and confirmed links to different compositions. Automatic merges
skip such groups; a merge someone starts shows the warning first.
"""

from __future__ import annotations

import itertools
import uuid
from collections import defaultdict
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from sonara.models import (
    Composition,
    MetadataLock,
    RecordingArtistCredit,
    RecordingRelationship,
    RecordingRelationshipReview,
    RecordingVersionAssignment,
    RecordingVersionType,
    Track,
)

_STATUS_RANK = {"confirmed": 2, "rejected": 1, "suggested": 0}
_PERSON_ORIGINS = ("user", "module")


def _assignment_strength(row: RecordingVersionAssignment) -> tuple[bool, int, float]:
    return row.origin in _PERSON_ORIGINS, _STATUS_RANK.get(row.status, 0), row.confidence


def _credit_strength(row: RecordingArtistCredit) -> tuple[bool, float]:
    return row.verified or row.origin == "user", row.confidence


def _relationship_strength(row: RecordingRelationship) -> tuple[bool, int, float]:
    person = row.origin == "user" or row.reviewed_at is not None or row.reviewed_by_id is not None
    return person, _STATUS_RANK.get(row.status, 0), row.confidence


def _reaches(db: Session, starts: set[uuid.UUID], nodes: set[uuid.UUID]) -> bool:
    """Does any of ``starts`` derive, directly or not, from any of ``nodes`` (rejected links don't count)?"""
    found = db.execute(text("""
        WITH RECURSIVE chain(id) AS (
            SELECT related_track_id FROM recording_relationships
             WHERE track_id = ANY(:starts) AND kind = 'derived_from' AND status <> 'rejected'
            UNION
            SELECT r.related_track_id FROM recording_relationships r JOIN chain c ON r.track_id = c.id
             WHERE r.kind = 'derived_from' AND r.status <> 'rejected'
        )
        SELECT 1 FROM chain WHERE id = ANY(:nodes) LIMIT 1
    """), {"starts": list(starts), "nodes": list(nodes)}).first()  # fmt: skip
    return found is not None


def _would_loop(db: Session, a: uuid.UUID, b: uuid.UUID, same: set[uuid.UUID]) -> bool:
    """Would "a derives from b" close a loop, counting the two merged recordings (``same``) as one?"""
    starts = {b} | (same if b in same else set())
    nodes = {a} | (same if a in same else set())
    return bool(starts & nodes) or _reaches(db, starts, nodes)


def _describe(db: Session, row: RecordingRelationship) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": row.kind, "status": row.status, "origin": row.origin}
    if row.composition_id is not None:
        composition = db.get(Composition, row.composition_id)
        out["composition"] = composition.title if composition is not None else str(row.composition_id)
    if row.related_track_id is not None:
        out["related_track_id"] = str(row.related_track_id)
    return out


def _absorb(
    db: Session, kept: RecordingRelationship, other: RecordingRelationship, same: set[uuid.UUID]
) -> None:
    """Combine a link into the same link the kept track already has: the stronger decision wins, and the review trail
    follows the kept row. A rejected derivation isn't brought back when that would close a loop."""
    stronger = _relationship_strength(other) > _relationship_strength(kept)
    revives = kept.status == "rejected" and other.status != "rejected" and kept.kind == "derived_from"
    if stronger and revives:
        assert kept.related_track_id is not None
        stronger = not _would_loop(db, kept.track_id, kept.related_track_id, same)
    if stronger:
        for name in ("status", "origin", "method", "confidence", "evidence", "reviewed_by_id", "reviewed_at"):
            setattr(kept, name, getattr(other, name))
    db.execute(update(RecordingRelationshipReview).where(RecordingRelationshipReview.relationship_id == other.id)
               .values(relationship_id=kept.id))  # fmt: skip
    db.delete(other)
    db.flush()


def _move_types(db: Session, source_id: uuid.UUID, target_id: uuid.UUID, summary: dict[str, Any]) -> None:
    kept = {r.version_slug: r for r in db.scalars(
        select(RecordingVersionAssignment).where(RecordingVersionAssignment.track_id == target_id))}  # fmt: skip
    for row in list(db.scalars(
            select(RecordingVersionAssignment).where(RecordingVersionAssignment.track_id == source_id))):  # fmt: skip
        mine = kept.get(row.version_slug)
        if mine is None:
            db.add(RecordingVersionAssignment(track_id=target_id, version_slug=row.version_slug, status=row.status,
                                              origin=row.origin, confidence=row.confidence, evidence=row.evidence))  # fmt: skip
            summary["types_moved"] += 1
        else:
            if _assignment_strength(row) > _assignment_strength(mine):
                mine.status, mine.origin = row.status, row.origin
                mine.confidence, mine.evidence = row.confidence, row.evidence
            summary["types_combined"] += 1
        db.delete(row)
    db.flush()


def _move_credits(db: Session, source_id: uuid.UUID, target_id: uuid.UUID, summary: dict[str, Any]) -> None:
    target_lock = db.get(MetadataLock, ("track", target_id, "credits"))
    source_lock = db.get(MetadataLock, ("track", source_id, "credits"))
    kept = {(c.role, c.name.lower()): c for c in db.scalars(
        select(RecordingArtistCredit).where(RecordingArtistCredit.track_id == target_id))}  # fmt: skip
    moved = 0
    for credit in list(db.scalars(
            select(RecordingArtistCredit).where(RecordingArtistCredit.track_id == source_id))):  # fmt: skip
        key = (credit.role, credit.name.lower())
        mine = kept.get(key)
        if mine is not None:
            if _credit_strength(credit) > _credit_strength(mine):
                mine.origin, mine.verified = credit.origin, credit.verified
                mine.confidence, mine.evidence = credit.confidence, credit.evidence
            mine.artist_id = mine.artist_id or credit.artist_id
            summary["credits_combined"] += 1
            db.delete(credit)
        elif target_lock is not None:
            # The kept track's credits were set by a person: its list stays exactly as it is.
            summary["dropped"].append({"credit": {"role": credit.role, "name": credit.name},
                                       "reason": "the kept track's credits are locked"})  # fmt: skip
            db.delete(credit)
        else:
            credit.track_id = target_id
            kept[key] = credit
            moved += 1
    summary["credits_moved"] += moved
    if source_lock is not None and target_lock is None:
        db.add(MetadataLock(entity_type="track", entity_id=target_id, field="credits",
                            locked_by_id=source_lock.locked_by_id))  # fmt: skip
    db.flush()


def _move_relationships(
    db: Session, source_id: uuid.UUID, target_id: uuid.UUID, summary: dict[str, Any]
) -> None:
    same = {source_id, target_id}

    def drop(row: RecordingRelationship, reason: str) -> None:
        if (
            row.origin == "user"
            or row.reviewed_at is not None
            or row.reviewed_by_id is not None
            or row.status == "confirmed"
        ):
            summary["dropped"].append({"relationship": _describe(db, row), "reason": reason})
        db.execute(update(RecordingRelationshipReview).where(RecordingRelationshipReview.relationship_id == row.id)
                   .values(relationship_id=None))  # fmt: skip
        db.delete(row)
        db.flush()
        summary["relationships_dropped"] += 1

    # The folded track's own links: the compositions it performs and the recordings it was made from.
    for row in list(db.scalars(select(RecordingRelationship).where(RecordingRelationship.track_id == source_id)
                               .order_by(RecordingRelationship.created_at))):  # fmt: skip
        if row.kind == "recording_of":
            clash = db.scalar(select(RecordingRelationship).where(
                RecordingRelationship.track_id == target_id, RecordingRelationship.kind == "recording_of",
                RecordingRelationship.composition_id == row.composition_id))  # fmt: skip
        else:
            assert row.related_track_id is not None
            if row.related_track_id in same:
                drop(row, "it linked the merged recordings to each other")
                continue
            clash = db.scalar(select(RecordingRelationship).where(
                RecordingRelationship.track_id == target_id, RecordingRelationship.kind == "derived_from",
                RecordingRelationship.related_track_id == row.related_track_id))  # fmt: skip
        if clash is not None:
            _absorb(db, clash, row, same)
            summary["relationships_combined"] += 1
            continue
        if (row.kind == "derived_from" and row.status != "rejected" and row.related_track_id is not None
                and _would_loop(db, target_id, row.related_track_id, same)):  # fmt: skip
            drop(row, "it would make a derivation loop")
            continue
        row.track_id = target_id
        db.flush()
        summary["relationships_moved"] += 1
    # Links other recordings have to it (a nightcore edit of the folded track is now an edit of the kept one).
    for row in list(db.scalars(select(RecordingRelationship).where(RecordingRelationship.related_track_id == source_id)
                               .order_by(RecordingRelationship.created_at))):  # fmt: skip
        if row.track_id in same:
            drop(row, "it linked the merged recordings to each other")
            continue
        clash = db.scalar(select(RecordingRelationship).where(
            RecordingRelationship.track_id == row.track_id, RecordingRelationship.kind == "derived_from",
            RecordingRelationship.related_track_id == target_id))  # fmt: skip
        if clash is not None:
            _absorb(db, clash, row, same)
            summary["relationships_combined"] += 1
            continue
        if row.status != "rejected" and _would_loop(db, row.track_id, target_id, same):
            drop(row, "it would make a derivation loop")
            continue
        row.related_track_id = target_id
        db.flush()
        summary["relationships_moved"] += 1


def carry_over(db: Session, source_id: uuid.UUID, target_id: uuid.UUID, *, user_id: uuid.UUID | None = None,
               group_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Move the recording data of ``source`` (about to be deleted by a merge) to ``target``. Returns what it did."""
    db.flush()
    summary: dict[str, Any] = defaultdict(int)
    summary["dropped"] = []
    _move_types(db, source_id, target_id, summary)
    _move_credits(db, source_id, target_id, summary)
    _move_relationships(db, source_id, target_id, summary)
    params = {"s": source_id, "t": target_id}
    moved = db.execute(text("""
        INSERT INTO recording_similarity_scores (track_a_id, track_b_id, method, score, details, computed_at)
        SELECT LEAST(CAST(:t AS uuid), other), GREATEST(CAST(:t AS uuid), other), method, score, details, computed_at
          FROM (SELECT CASE WHEN track_a_id = :s THEN track_b_id ELSE track_a_id END AS other, method, score, details,
                       computed_at
                  FROM recording_similarity_scores WHERE track_a_id = :s OR track_b_id = :s) AS mine
         WHERE other <> :t
        ON CONFLICT DO NOTHING
    """), params)  # fmt: skip
    summary["scores_moved"] = int(moved.rowcount or 0)  # type: ignore[attr-defined]
    db.execute(
        text("DELETE FROM recording_similarity_scores WHERE track_a_id = :s OR track_b_id = :s"), params
    )
    summary["originals_moved"] = int(db.execute(update(Composition).where(Composition.original_track_id == source_id)
                                                .values(original_track_id=target_id)).rowcount or 0)  # type: ignore[attr-defined]  # fmt: skip
    db.execute(update(RecordingRelationshipReview).where(RecordingRelationshipReview.track_id == source_id)
               .values(track_id=target_id))  # fmt: skip
    db.execute(text("UPDATE recording_fingerprints SET track_id = :t WHERE track_id = :s"), params)
    source = db.get(Track, source_id)
    details = {k: v for k, v in summary.items() if v}
    details |= {"merged_track_id": str(source_id), "title": source.title if source is not None else None}
    if group_id is not None:
        details["group_id"] = str(group_id)
    db.add(RecordingRelationshipReview(track_id=target_id, subject="recording", action="merge", details=details,
                                       user_id=user_id))  # fmt: skip
    db.flush()
    return dict(summary)


# --- what makes a merge need a person --------------------------------------------------------------------------


def conflicts_for(db: Session, groups: dict[Any, list[uuid.UUID]]) -> dict[Any, list[str]]:
    """Why each group's recordings shouldn't be merged without a person (empty when nothing stands in the way)."""
    ids = list({t for members in groups.values() for t in members})
    out: dict[Any, list[str]] = {key: [] for key in groups}
    if not ids:
        return out
    confirmed: dict[uuid.UUID, set[str]] = defaultdict(set)
    rejected: dict[uuid.UUID, set[str]] = defaultdict(set)
    for track_id, slug, status in db.execute(
        select(RecordingVersionAssignment.track_id, RecordingVersionAssignment.version_slug,
               RecordingVersionAssignment.status)
        .where(RecordingVersionAssignment.track_id.in_(ids), RecordingVersionAssignment.status != "suggested")
    ):  # fmt: skip
        (confirmed if status == "confirmed" else rejected)[track_id].add(slug)
    works: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for track_id, composition_id in db.execute(
        select(RecordingRelationship.track_id, RecordingRelationship.composition_id)
        .where(RecordingRelationship.track_id.in_(ids), RecordingRelationship.kind == "recording_of",
               RecordingRelationship.status == "confirmed")
    ):  # fmt: skip
        if composition_id is not None:
            works[track_id].add(composition_id)
    if not confirmed and not works:
        return out
    titles = dict(db.execute(select(Track.id, Track.title).where(Track.id.in_(ids))).all())
    names = dict(db.execute(select(RecordingVersionType.slug, RecordingVersionType.name)).all())
    songs = {c.id: c.title for c in db.scalars(
        select(Composition).where(Composition.id.in_([c for s in works.values() for c in s])))} if works else {}  # fmt: skip

    def kinds(slugs: set[str]) -> str:
        return ", ".join(sorted(names.get(s, s) for s in slugs)) or "none"

    for key, members in groups.items():
        for a, b in itertools.combinations(sorted(set(members), key=str), 2):
            ca, cb, ra, rb = confirmed[a], confirmed[b], rejected[a], rejected[b]
            if (ca and cb and ca != cb) or (ca & rb) or (cb & ra):
                out[key].append(f"“{titles.get(a, '?')}” and “{titles.get(b, '?')}” have different confirmed version "
                                f"types ({kinds(ca)}; {kinds(cb)}).")  # fmt: skip
            wa, wb = works[a], works[b]
            if wa and wb and wa != wb:
                out[key].append(f"“{titles.get(a, '?')}” and “{titles.get(b, '?')}” are confirmed recordings of "
                                f"different songs ({', '.join(sorted(songs.get(c, '?') for c in wa))}; "
                                f"{', '.join(sorted(songs.get(c, '?') for c in wb))}).")  # fmt: skip
    return out


def conflicts(db: Session, track_ids: list[uuid.UUID]) -> list[str]:
    return conflicts_for(db, {0: track_ids})[0]
