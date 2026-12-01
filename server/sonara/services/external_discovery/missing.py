"""Missing originals (§48.12, §48.19 ``missing_original_records``): one record per alternative version whose original
(or the recording it was made from) isn't in the library, kept library-wide.

Records are created for versions as soon as their original is missing (by the hourly pass and by a search) and
follow what happens: a validated candidate (``candidate``), someone's open wishlist entry for it (``wishlisted``)
or its download (``acquiring``), the original in the library (``resolved``), a person stopping the search
(``ignored``) or rejecting every candidate (``rejected``). A record whose recording stops being a version goes.

Rejections are kept per candidate and version: for everyone when someone who reviews versions rejects the
relationship, for one person when they dismiss a candidate. Searches never offer a rejected candidate again, and
nothing automatic acts on one.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, case, delete, exists, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    DiscoveryCandidate,
    ExternalRecording,
    ExternalRecordingIdentifier,
    MissingOriginalRecord,
    OriginalCandidateRejection,
    RecordingRelationshipReview,
    RecordingVersionAssignment,
    Track,
    User,
    WishlistItem,
)

OPEN = ("missing", "candidate", "wishlisted", "acquiring", "rejected")
SEARCHABLE = ("missing", "candidate", "rejected")
SEARCH_AGAIN = timedelta(days=7)
ACTIVE_WISHLIST = ("awaiting_approval", "queued", "processing")
PLAIN = ("original", "remastered", "explicit", "clean", "radio_edit")
MAX_BULK = 100
MAX_BULK_SEARCH = 20

# The conditions views.track_versions uses for "a version whose original isn't in the library", in SQL.
_IS_VERSION = """EXISTS (SELECT 1 FROM recording_version_assignments a
                           JOIN recording_version_types vt ON vt.slug = a.version_slug
                          WHERE a.track_id = {t}.id AND a.status <> 'rejected'
                            AND vt.category NOT IN ('original', 'release')
                            AND a.version_slug NOT IN ('original', 'remastered', 'explicit', 'clean', 'radio_edit'))"""
_LEAD = """(SELECT c.original_track_id FROM recording_relationships r JOIN compositions c ON c.id = r.composition_id
             WHERE r.track_id = {t}.id AND r.kind = 'recording_of' AND r.status <> 'rejected'
             ORDER BY (r.status <> 'confirmed'), r.confidence DESC LIMIT 1)"""
_PARENT = """(SELECT d.related_track_id FROM recording_relationships d
               WHERE d.track_id = {t}.id AND d.kind = 'derived_from' AND d.status <> 'rejected'
               ORDER BY (d.status <> 'confirmed'), d.confidence DESC LIMIT 1)"""
_CREATE = f"""
INSERT INTO missing_original_records (track_id, status, original_title, original_artist, identity_source, evidence,
                                      created_at, updated_at)
SELECT t.id, 'missing',
       (SELECT c.title FROM recording_relationships r JOIN compositions c ON c.id = r.composition_id
         WHERE r.track_id = t.id AND r.kind = 'recording_of' AND r.status <> 'rejected'
         ORDER BY (r.status <> 'confirmed'), r.confidence DESC LIMIT 1),
       (SELECT name FROM recording_artist_credits WHERE track_id = t.id AND role = 'original_artist'
         ORDER BY position LIMIT 1),
       NULL, '{{}}'::jsonb, now(), now()
  FROM tracks t
 WHERE {_IS_VERSION.format(t="t")}
   AND {_LEAD.format(t="t")} IS NULL AND {_PARENT.format(t="t")} IS NULL
   AND NOT EXISTS (SELECT 1 FROM missing_original_records m WHERE m.track_id = t.id)
 LIMIT 5000
ON CONFLICT (track_id) DO NOTHING
"""  # noqa: S608 - built from the constants above, no input
_RESOLVE = f"""
UPDATE missing_original_records m
   SET status = 'resolved', resolved_at = now(), updated_at = now(),
       original_track_id = COALESCE({_LEAD.format(t="t")}, {_PARENT.format(t="t")})
  FROM tracks t
 WHERE t.id = m.track_id AND m.status <> 'resolved'
   AND COALESCE({_LEAD.format(t="t")}, {_PARENT.format(t="t")}) IS NOT NULL
"""  # noqa: S608
_UNRESOLVE = f"""
UPDATE missing_original_records m
   SET status = 'missing', resolved_at = NULL, original_track_id = NULL, last_searched_at = NULL, updated_at = now()
  FROM tracks t
 WHERE t.id = m.track_id AND m.status = 'resolved'
   AND {_LEAD.format(t="t")} IS NULL AND {_PARENT.format(t="t")} IS NULL
"""  # noqa: S608
_GONE = f"""
DELETE FROM missing_original_records m USING tracks t
 WHERE t.id = m.track_id AND NOT {_IS_VERSION.format(t="t")}
"""  # noqa: S608


# --- the record's life -----------------------------------------------------------------------------------------


def sync_record(
    db: Session, track: Track, info: dict[str, Any] | None = None
) -> MissingOriginalRecord | None:
    """Create, resolve or remove the record of ``track`` from what is known now (None when it isn't a version)."""
    from sonara.services.external_discovery import originals

    info = info or originals.original_info(db, track)
    record = db.get(MissingOriginalRecord, track.id)
    if not info["is_version"]:
        if record is not None:
            db.delete(record)
            db.flush()
        return None
    if record is None:
        record = MissingOriginalRecord(track_id=track.id, status="missing", original_title=(info["title"] or "")[:500] or None,
                                       original_artist=(info["artist"] or None) and info["artist"][:500], evidence={})  # fmt: skip
        db.add(record)
        db.flush()
    original = info["original"]
    if original is not None:
        if record.status != "resolved":
            record.status, record.original_track_id, record.resolved_at = "resolved", original.id, utcnow()
    elif record.status == "resolved":
        record.status, record.original_track_id, record.resolved_at, record.last_searched_at = (
            "missing",
            None,
            None,
            None,
        )
        refresh(db, record)
    db.flush()
    return record


def refresh(db: Session, record: MissingOriginalRecord) -> None:
    """Derive the status of an open record from its candidate, wishlist entries and rejections."""
    if record.status in ("ignored", "resolved"):
        return
    db.flush()
    statuses = set(db.scalars(select(WishlistItem.status).where(WishlistItem.related_track_id == record.track_id,
                                                                WishlistItem.origin.in_(("original", "rule")),
                                                                WishlistItem.status.notin_(("added", "dismissed")))))  # fmt: skip
    if statuses & set(ACTIVE_WISHLIST):
        record.status = "acquiring"
    elif statuses:
        record.status = "wishlisted"
    elif record.candidate_recording_id is not None:
        record.status = "candidate"
    elif db.scalar(select(OriginalCandidateRejection.id).where(OriginalCandidateRejection.track_id == record.track_id,
                                                               OriginalCandidateRejection.user_id.is_(None)).limit(1)):  # fmt: skip
        record.status = "rejected"
    else:
        record.status = "missing"
    db.flush()


def touch(db: Session, track_id: uuid.UUID | None) -> None:
    """A wishlist entry about this version changed: follow it on the record."""
    if track_id is None:
        return
    record = db.get(MissingOriginalRecord, track_id)
    if record is not None:
        refresh(db, record)


def reconcile(db: Session) -> dict[str, int]:
    """Bring every record up to date in a few statements: new versions with a missing original get one, originals
    that arrived resolve theirs, lost ones open them again, recordings that are no longer versions lose theirs."""
    created = db.execute(text(_CREATE)).rowcount or 0  # type: ignore[attr-defined]
    resolved = db.execute(text(_RESOLVE)).rowcount or 0  # type: ignore[attr-defined]
    reopened = db.execute(text(_UNRESOLVE)).rowcount or 0  # type: ignore[attr-defined]
    removed = db.execute(text(_GONE)).rowcount or 0  # type: ignore[attr-defined]
    db.flush()
    return {"records_created": created, "records_resolved": resolved, "records_reopened": reopened,
            "records_removed": removed}  # fmt: skip


def due(db: Session, limit: int) -> list[uuid.UUID]:
    """Versions to search next: open, not searched in the last week, searched longest ago (never first), and
    never one Sonara acquired by itself."""
    auto = exists().where(WishlistItem.track_id == MissingOriginalRecord.track_id,
                          or_(WishlistItem.automatic.is_(True), WishlistItem.origin == "reverse"))  # fmt: skip
    return list(db.scalars(
        select(MissingOriginalRecord.track_id)
        .where(MissingOriginalRecord.status.in_(SEARCHABLE), ~auto,
               or_(MissingOriginalRecord.last_searched_at.is_(None),
                   MissingOriginalRecord.last_searched_at < utcnow() - SEARCH_AGAIN))
        .order_by(MissingOriginalRecord.last_searched_at.asc().nulls_first(), MissingOriginalRecord.created_at)
        .limit(limit)
    ))  # fmt: skip


def searched(db: Session, track_id: uuid.UUID) -> None:
    db.execute(update(MissingOriginalRecord).where(MissingOriginalRecord.track_id == track_id)
               .values(last_searched_at=utcnow()))  # fmt: skip


# --- rejections and decisions ----------------------------------------------------------------------------------


def rejected_recordings(db: Session, track_id: uuid.UUID, *, user: User | None = None) -> set[uuid.UUID]:
    who: Any = OriginalCandidateRejection.user_id.is_(None)
    if user is not None:
        who = or_(who, OriginalCandidateRejection.user_id == user.id)
    return set(db.scalars(select(OriginalCandidateRejection.recording_id).where(
        OriginalCandidateRejection.track_id == track_id, who)))  # fmt: skip


def _audit(db: Session, user: User, track_id: uuid.UUID, action: str, details: dict[str, Any]) -> None:
    db.add(RecordingRelationshipReview(track_id=track_id, subject="relationship", action=action,
                                       details={"missing_original": True, **details}, user_id=user.id))  # fmt: skip


def _record(db: Session, track_id: uuid.UUID) -> MissingOriginalRecord:
    record = db.get(MissingOriginalRecord, track_id)
    if record is None:
        raise NotFound("No missing original is recorded for this track.")
    return record


def _next_candidate(db: Session, record: MissingOriginalRecord) -> None:
    """After a rejection: the next candidate that isn't rejected for everyone becomes the record's."""
    rejected = rejected_recordings(db, record.track_id)
    row = next((c for c in db.scalars(select(DiscoveryCandidate).where(
        DiscoveryCandidate.user_id.is_(None), DiscoveryCandidate.related_track_id == record.track_id,
        DiscoveryCandidate.section == "original_recordings").order_by(DiscoveryCandidate.confidence.desc()))
        if c.recording_id not in rejected), None)  # fmt: skip
    ident = db.scalar(select(ExternalRecordingIdentifier).where(
        ExternalRecordingIdentifier.recording_id == row.recording_id).limit(1)) if row is not None else None  # fmt: skip
    record.candidate_recording_id = row.recording_id if row is not None else None
    record.candidate_provider = ident.provider if ident is not None else None
    record.candidate_external_id = ident.external_id if ident is not None else None
    record.confidence = row.confidence if row is not None else None
    record.confirmed_by_id = record.confirmed_at = None


def dismiss(db: Session, user: User, track_id: uuid.UUID, recording_id: uuid.UUID) -> None:
    """One person's "not this one": hidden for them, never acquired or wishlisted for them automatically."""
    db.execute(insert(OriginalCandidateRejection).values(track_id=track_id, recording_id=recording_id, user_id=user.id,
                                                         decided_by_id=user.id).on_conflict_do_nothing())  # fmt: skip
    db.flush()


def reject(
    db: Session, user: User, track_id: uuid.UUID, recording_id: uuid.UUID | None = None
) -> MissingOriginalRecord:
    """The candidate is not this version's original, for everyone (people who review versions)."""
    record = _record(db, track_id)
    recording_id = recording_id or record.candidate_recording_id
    if recording_id is None:
        raise Conflict("There is no candidate to reject.")
    db.execute(insert(OriginalCandidateRejection).values(track_id=track_id, recording_id=recording_id, user_id=None,
                                                         decided_by_id=user.id).on_conflict_do_nothing())  # fmt: skip
    if record.candidate_recording_id == recording_id:
        _next_candidate(db, record)
    _audit(db, user, track_id, "reject", {"recording_id": str(recording_id)})
    db.flush()
    refresh(db, record)
    return record


def confirm(
    db: Session, user: User, track_id: uuid.UUID, recording_id: uuid.UUID | None = None
) -> MissingOriginalRecord:
    """A person confirms a candidate (``recording_id``, else the record's best one) is this version's original: it
    becomes the record's candidate and counts as certain (automatic modes may acquire it, searches stop replacing
    it), and the link made when it arrives is confirmed in their name. Confirming a candidate lifts its rejections."""
    record = _record(db, track_id)
    if record.status == "resolved":
        raise Conflict("The original is in the library already.")
    if recording_id is not None and recording_id != record.candidate_recording_id:
        row = db.scalar(select(DiscoveryCandidate).where(
            DiscoveryCandidate.user_id.is_(None), DiscoveryCandidate.related_track_id == track_id,
            DiscoveryCandidate.section == "original_recordings", DiscoveryCandidate.recording_id == recording_id))  # fmt: skip
        if row is None:
            raise NotFound("Candidate not found.")
        ident = db.scalar(select(ExternalRecordingIdentifier).where(
            ExternalRecordingIdentifier.recording_id == recording_id).limit(1))  # fmt: skip
        record.candidate_recording_id, record.confidence = recording_id, row.confidence
        record.candidate_provider = ident.provider if ident is not None else None
        record.candidate_external_id = ident.external_id if ident is not None else None
    if record.candidate_recording_id is None:
        raise Conflict("There is no candidate to confirm.")
    db.execute(delete(OriginalCandidateRejection).where(
        OriginalCandidateRejection.track_id == track_id,
        OriginalCandidateRejection.recording_id == record.candidate_recording_id,
        or_(OriginalCandidateRejection.user_id.is_(None), OriginalCandidateRejection.user_id == user.id)))  # fmt: skip
    record.confirmed_by_id, record.confirmed_at = user.id, utcnow()
    _audit(db, user, track_id, "confirm", {"recording_id": str(record.candidate_recording_id)})
    rec = db.get(ExternalRecording, record.candidate_recording_id)
    if rec is not None and record.identity_source in (None, "none"):
        # Only the title was known: a person has now said who the original is.
        record.identity_source = "person"
        record.original_artist = rec.artists[0][:500] if rec.artists else record.original_artist
    track = db.get(Track, track_id)
    if rec is not None and track is not None:
        from sonara.services.external_discovery import engine, originals

        local = rec.local_track_id or engine.match_local(db, rec)
        original = db.get(Track, local) if local is not None and local != track_id else None
        if original is not None:  # it is in the library already: link it now
            originals.link(db, track, original, confidence=1.0, method=originals.METHOD_IN_LIBRARY,
                           evidence={"confirmed": True}, reviewer=user.id)  # fmt: skip
            sync_record(db, track)
    refresh(db, record)
    db.flush()
    return record


def choose(db: Session, user: User, track: Track, recording_id: uuid.UUID) -> MissingOriginalRecord:
    """A person names a recording found on a service (by a search of their own or a pasted link) as this version's
    original: it is kept as a candidate for everyone, before the others, and confirmed in their name."""
    record = sync_record(db, track)
    if record is None:
        raise Conflict("This recording isn't an alternative version.")
    rec = db.get(ExternalRecording, recording_id)
    if rec is None:
        raise NotFound("Recording not found.")
    if rec.local_track_id == track.id:
        raise ValidationFailed({"recording_id": ["that is this recording"]})
    row = db.scalar(select(DiscoveryCandidate).where(
        DiscoveryCandidate.user_id.is_(None), DiscoveryCandidate.related_track_id == track.id,
        DiscoveryCandidate.section == "original_recordings", DiscoveryCandidate.recording_id == rec.id))  # fmt: skip
    if row is None:
        providers = list(dict.fromkeys(db.scalars(select(ExternalRecordingIdentifier.provider).where(
            ExternalRecordingIdentifier.recording_id == rec.id))))  # fmt: skip
        row = DiscoveryCandidate(user_id=None, recording_id=rec.id, section="original_recordings",
                                 related_track_id=track.id, providers=providers[:10],
                                 reasons=[{"code": "original", "text": f"The original of “{track.title}”."},
                                          {"code": "chosen", "text": "Chosen by a person."}])  # fmt: skip
        db.add(row)
    row.score, row.confidence = 1.0, 1.0
    db.flush()
    return confirm(db, user, track.id, rec.id)


def ignore(db: Session, user: User, track_id: uuid.UUID, ignored: bool = True) -> MissingOriginalRecord:
    """Stop (or resume) looking for this version's original, for everyone."""
    record = _record(db, track_id)
    if ignored:
        if record.status == "resolved":
            raise Conflict("The original is in the library already.")
        record.status, record.ignored_by_id, record.ignored_at = "ignored", user.id, utcnow()
    elif record.status == "ignored":
        record.status, record.ignored_by_id, record.ignored_at = "missing", None, None
        refresh(db, record)
    _audit(db, user, track_id, "edit", {"ignored": ignored})
    db.flush()
    return record


def always(db: Session, user: User, slugs: set[str] | list[str]) -> str:
    """ "Always acquire originals of this type": an ``auto`` override for the version's main type."""
    from sonara.models import UserDiscoveryPreferences
    from sonara.services.external_discovery.policy import policy
    from sonara.services.versions import detect

    main = detect.main_type(set(slugs))
    if main is None:
        raise ValidationFailed({"action": ["this track has no version type"]})
    current = policy(db, user)
    row = db.get(UserDiscoveryPreferences, user.id)
    if row is None:
        row = UserDiscoveryPreferences(user_id=user.id)
        db.add(row)
    if not row.original_chosen:  # start from what applied until now (the administrator's defaults)
        row.original_mode, row.original_overrides = current.mode, dict(current.overrides)
    row.original_overrides = {**(row.original_overrides or {}), main: "auto"}
    row.original_chosen = True
    db.flush()
    return main


# --- the collection --------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Listing:
    rows: list[tuple[MissingOriginalRecord, Track]]
    total: int
    counts: dict[str, int]


def listing(db: Session, *, status: str | None, version_type: str | None, q: str | None, limit: int,
            offset: int) -> Listing:  # fmt: skip
    """Records with their versions, open ones by default (``status``: one status, ``open`` or ``all``)."""
    query = select(MissingOriginalRecord, Track).join(Track, Track.id == MissingOriginalRecord.track_id)
    if status in (None, "", "open"):
        query = query.where(MissingOriginalRecord.status.in_(OPEN))
    elif status != "all":
        query = query.where(MissingOriginalRecord.status == status)
    if version_type:
        query = query.where(exists().where(RecordingVersionAssignment.track_id == MissingOriginalRecord.track_id,
                                           RecordingVersionAssignment.version_slug == version_type,
                                           RecordingVersionAssignment.status != "rejected"))  # fmt: skip
    if q and q.strip():
        like = f"%{q.strip().lower()}%"
        query = query.where(or_(func.lower(Track.title).like(like), func.lower(MissingOriginalRecord.original_title).like(like),
                                func.lower(MissingOriginalRecord.original_artist).like(like)))  # fmt: skip
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    order = case({"candidate": 0, "wishlisted": 1, "acquiring": 2, "missing": 3, "rejected": 4}, value=MissingOriginalRecord.status,
                 else_=5)  # fmt: skip
    rows = [(r, t) for r, t in db.execute(query.order_by(order, MissingOriginalRecord.confidence.desc().nulls_last(),
                                                         func.lower(Track.title), Track.id).limit(limit).offset(offset))]  # fmt: skip
    counts = dict.fromkeys(
        ("missing", "candidate", "wishlisted", "acquiring", "resolved", "ignored", "rejected"), 0
    )
    for value, count in db.execute(
        select(MissingOriginalRecord.status, func.count()).group_by(MissingOriginalRecord.status)
    ):
        counts[value] = int(count)
    return Listing(rows=rows, total=int(total), counts=counts)


def availability(db: Session, recording_ids: list[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Whether an authorized source is known for each recording, from everyone's wishlist searches:
    ``available`` (one was found), ``unavailable`` (searched, none authorized) or ``unknown``."""
    out: dict[uuid.UUID, str] = {}
    if not recording_ids:
        return out
    for rid, found, searched_at in db.execute(
        select(WishlistItem.recording_id, func.bool_or(WishlistItem.source_url.is_not(None)),
               func.max(WishlistItem.searched_at))
        .where(WishlistItem.recording_id.in_(recording_ids)).group_by(WishlistItem.recording_id)
    ):  # fmt: skip
        if rid is not None:
            out[rid] = "available" if found else ("unavailable" if searched_at is not None else "unknown")
    return out


# --- bulk actions ----------------------------------------------------------------------------------------------

ACTIONS = ("wishlist", "acquire", "find_source", "search", "dismiss", "confirm", "reject", "ignore", "unignore",
           "always")  # fmt: skip
PERMISSIONS = {"acquire": "acquisition.request", "always": "acquisition.request", "confirm": "metadata.edit",
               "reject": "metadata.edit", "ignore": "metadata.edit", "unignore": "metadata.edit"}  # fmt: skip


def required_permission(action: str) -> str:
    return PERMISSIONS.get(action, "library.stream")


def act(db: Session, user: User, track_ids: list[uuid.UUID], action: str) -> list[dict[str, Any]]:
    """Apply one action to several missing originals. Each one succeeds or fails on its own."""
    from sonara.core.errors import SonaraError

    if action not in ACTIONS:
        raise ValidationFailed({"action": [f"one of {', '.join(ACTIONS)}"]})
    ids = list(dict.fromkeys(track_ids))
    if not ids or len(ids) > (MAX_BULK_SEARCH if action == "search" else MAX_BULK):
        raise ValidationFailed(
            {"track_ids": [f"1 to {MAX_BULK_SEARCH if action == 'search' else MAX_BULK} tracks"]}
        )
    perm = required_permission(action)
    if not user.has_permission(perm):
        raise Forbidden(f"You need the {perm} permission for this.", details={"missing": [perm]})
    from sonara.services import demo

    if action == "search":
        demo.refuse(user, "shared_changes")
    if action == "find_source":
        demo.refuse(user, "acquisition")
    results: list[dict[str, Any]] = []
    for track_id in ids:
        try:
            with db.begin_nested():
                message = _act_one(db, user, track_id, action)
            record = db.get(MissingOriginalRecord, track_id)
            results.append({"track_id": track_id, "ok": True, "status": record.status if record else None,
                            "message": message})  # fmt: skip
        except SonaraError as exc:
            record = db.get(MissingOriginalRecord, track_id)
            results.append({"track_id": track_id, "ok": False, "status": record.status if record else None,
                            "message": exc.message})  # fmt: skip
    return results


def _candidate_for(db: Session, user: User, track: Track) -> DiscoveryCandidate:
    from sonara.services.external_discovery import originals

    found = originals.candidates(db, track, user=user)
    if not found:
        raise Conflict("No candidate for the original has been found.")
    return found[0]


def _act_one(db: Session, user: User, track_id: uuid.UUID, action: str) -> str | None:
    from sonara.services.external_discovery import originals, wishlist
    from sonara.services.versions.service import active_types

    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    if action == "confirm":
        confirm(db, user, track_id)
        return None
    if action == "reject":
        reject(db, user, track_id)
        return None
    if action in ("ignore", "unignore"):
        ignore(db, user, track_id, action == "ignore")
        return None
    if action == "always":
        main = always(db, user, active_types(db, [track_id]).get(track_id, []))
        return f"Originals of {main.replace('_', ' ')} versions will be acquired automatically."
    if action == "search":
        found = originals.search(db, track)
        return f"{len(found)} candidate{'s' if len(found) != 1 else ''} found."
    candidate = _candidate_for(db, user, track)
    if action == "dismiss":
        dismiss(db, user, track_id, candidate.recording_id)
        return None
    item = wishlist.add(
        db, user, recording_id=candidate.recording_id, origin="original", related_track_id=track_id
    )
    if action == "acquire":
        wishlist.acquire(db, user, item)
    elif action == "find_source" and item.status not in (
        "awaiting_approval",
        "queued",
        "processing",
        "added",
    ):
        wishlist.find_source(db, user, item)
    touch(db, track_id)
    return item.message


def wishlist_entries(db: Session, user: User, track_ids: list[uuid.UUID]) -> dict[uuid.UUID, WishlistItem]:
    """This person's latest wishlist entry for the original of each version."""
    out: dict[uuid.UUID, WishlistItem] = {}
    if track_ids:
        for item in db.scalars(select(WishlistItem).where(
                WishlistItem.user_id == user.id, WishlistItem.related_track_id.in_(track_ids),
                WishlistItem.origin.in_(("original", "rule"))).order_by(WishlistItem.created_at)):  # fmt: skip
            if item.related_track_id is not None:
                out[item.related_track_id] = item
    return out


def user_rejections(db: Session, user: User, track_ids: list[uuid.UUID]) -> set[tuple[uuid.UUID, uuid.UUID]]:
    if not track_ids:
        return set()
    return {(t, r) for t, r in db.execute(select(OriginalCandidateRejection.track_id, OriginalCandidateRejection.recording_id)
                                         .where(OriginalCandidateRejection.track_id.in_(track_ids),
                                                or_(OriginalCandidateRejection.user_id.is_(None),
                                                    and_(OriginalCandidateRejection.user_id == user.id))))}  # fmt: skip
