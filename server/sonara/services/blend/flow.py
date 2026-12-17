"""A Blend in Sonara Flow (decisions §12.1, §12.2; builder BA): what workflows may know about a Blend and its tracks, and
what their actions do to it (``services/flow/nodes/actions_blend.py`` calls this).

* **As the workflow's owner.** A Blend exists only for the people in it, so a system workflow gets nothing
  (``viewer`` None), nor does someone who left, and a track its owner may not see is nothing too. Everything is read
  when a step runs: a role, a switch or a restriction that changed in between counts at once.
* **Counts, never people.** People with ``flow.manage`` can open other people's runs, so the values hold ids, codes and
  counts: how many like a track, never who; how many take part, never their names.
* **What participants said** comes from ``voting.state``, the score from ``taste.compatibility.latest``: both already leave
  out what nobody may know. They are only asked when a workflow reads one of their values.
"""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import (
    Blend,
    BlendCurated,
    BlendDiscovery,
    BlendEntry,
    BlendFeedback,
    BlendLedgerEntry,
    BlendRecap,
    BlendSnapshot,
    BlendSuggestion,
    ExternalRecording,
    Track,
    User,
)
from sonara.services import restrictions
from sonara.services.blend import access, config, generate, items, ledger, registry, service, signals
from sonara.services.blend.notify import NOTICE
from sonara.services.timemachine import keys

__all__ = [
    "MESSAGES_PER_DAY",
    "SETTINGS",
    "add_track",
    "blend_values",
    "collection_item",
    "may_send",
    "named_key",
    "outdated",
    "recap_of",
    "recap_period",
    "remove_track",
    "said",
    "save_snapshot",
    "track_of_event",
    "track_values",
    "visible_track",
]

MESSAGES_PER_DAY = 10  # messages of workflows to one Blend
MESSAGE = f"{NOTICE}message"
# The settings a workflow may change: what the playlist is made of and when. Not who may do what (``permissions``), what
# people are asked to share (``sharing_request``), how votes count, who gets in, or which modules are asked.
SETTINGS = ("mode", "weighting", "length", "familiarity", "artist_max", "order", "cadence", "paused")
PERMISSION = "library.stream"  # what every page of a Blend needs


# --- the Blend ------------------------------------------------------------------------------------------------------


def _viewing(db: Session, blend_id: uuid.UUID, viewer: User | None) -> tuple[Blend, access.Access] | None:
    if viewer is None or not config.enabled(db) or not viewer.has_permission(PERMISSION):
        return None
    granted = access.access_map(db, viewer, [blend_id]).get(blend_id)
    blend = db.get(Blend, blend_id) if granted is not None and granted.view else None
    return (blend, granted) if blend is not None and granted is not None else None


def outdated(blend: Blend) -> bool:
    """Whether something changed that the playlist doesn't know yet (or there is none)."""
    return blend.dirty_since is not None or blend.current_snapshot_id is None


def _days_left(blend: Blend) -> int | None:
    if blend.expires_at is None:
        return None
    return max(0, math.ceil((blend.expires_at - utcnow()).total_seconds() / 86400))


def blend_values(db: Session, blend_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    """The ``blend`` entity (its keys: ``services/flow/entities.py``)."""
    from sonara.services.flow.entities import LazyDict

    found = _viewing(db, blend_id, viewer)
    if found is None or viewer is None:
        return None
    blend, granted = found
    counts = service.participant_counts(db, [blend.id])[blend.id]

    def compatibility() -> float | None:
        from sonara.services.blend.taste import compatibility

        overall = compatibility.latest(db, blend, viewer).overall
        return overall.score if overall is not None else None

    return LazyDict(
        {
            "id": str(blend.id), "name": blend.name, "type": blend.type, "status": blend.status,
            "open": blend.status in service.OPEN, "mode": blend.mode, "weighting": blend.weighting,
            "role": granted.role, **counts, "outdated": outdated(blend),
            "snapshot_id": str(blend.current_snapshot_id) if blend.current_snapshot_id else None,
            "last_generated_at": utc_iso(blend.last_generated_at),
            "next_refresh_at": utc_iso(blend.next_refresh_at),
            "failed": str((blend.last_error or {}).get("code") or "") or None,
            "expires_at": utc_iso(blend.expires_at), "days_left": _days_left(blend),
        },
        {"tracks": lambda: len(generate.current(db, blend)), "compatibility": compatibility},
    )  # fmt: skip


# --- one track of it ------------------------------------------------------------------------------------------------


def _stored(db: Session, blend_id: uuid.UUID, key: str) -> Any | None:
    """A row of the Blend that names this recording (its saved title is only ever shown through ``items``)."""
    here = (
        select(BlendEntry)
        .join(BlendSnapshot, BlendSnapshot.id == BlendEntry.snapshot_id)
        .where(BlendSnapshot.blend_id == blend_id, BlendEntry.recording_key == key)
        .order_by(BlendSnapshot.number.desc())
        .limit(1)
    )
    for query in (
        select(BlendDiscovery).where(
            BlendDiscovery.blend_id == blend_id, BlendDiscovery.recording_key == key
        ),
        select(BlendCurated).where(BlendCurated.blend_id == blend_id, BlendCurated.recording_key == key),
        here,
        select(BlendSuggestion)
        .where(BlendSuggestion.blend_id == blend_id, BlendSuggestion.recording_key == key)
        .order_by(BlendSuggestion.created_at.desc())
        .limit(1),
        select(BlendFeedback)
        .where(BlendFeedback.blend_id == blend_id, BlendFeedback.recording_key == key)
        .limit(1),
    ):
        found = db.scalar(query)
        if found is not None:
            return found
    return None


def _arrived(db: Session, row: Any) -> uuid.UUID | None:
    """The library track a recording from outside became."""
    found = getattr(row, "resolved_track_id", None)
    if found is not None or row.external_recording_id is None:
        return found
    return db.scalar(
        select(ExternalRecording.local_track_id).where(ExternalRecording.id == row.external_recording_id)
    )


def _track(db: Session, viewer: User, blend: Blend, row: Any) -> dict[str, Any] | None:
    from sonara.services.flow.entities import LazyDict

    key = str(row.recording_key)
    track_id = row.track_id or _arrived(db, row)
    shown = replace(items.EntryRow.of(row), reason=None)
    if track_id is not None and not key.startswith("t:"):
        shown = replace(shown, key=f"t:{track_id}")
    item = items.resolve_one(db, viewer, blend, shown)
    if item is None:
        return None
    discovery = row if isinstance(row, BlendDiscovery) else db.scalar(
        select(BlendDiscovery).where(BlendDiscovery.blend_id == blend.id, BlendDiscovery.recording_key == key)
    )  # fmt: skip
    suggestion = row if isinstance(row, BlendSuggestion) else None
    words: Mapping[str, Any] = item.reference or {}
    title = item.track.title if item.track is not None else words.get("title")
    by = ", ".join(a.name for a in item.track.artists) if item.track is not None else words.get("artist")
    box: list[Any] = []

    def votes() -> Any:
        from sonara.services.blend import voting

        if not box:
            box.append(voting.state(db, blend, [key]).get(key) or voting.VoteState())
        return box[0]

    def likes() -> int:
        return int(votes().likes + votes().loves)

    def missing() -> str | None:
        return _missing_id(db, viewer, row, discovery)

    def quality() -> str | None:
        from sonara.services.flow.entities import ENTITIES

        track = ENTITIES["track"].loader(db, item.track.id, viewer) if item.track is not None else None
        return track.get("quality_compliance") if track else None

    return LazyDict(
        {
            "id": str(row.id), "blend_id": str(blend.id), "recording_key": key,
            "discovery_id": str(discovery.id) if discovery is not None else None,
            "suggestion_id": str(suggestion.id) if suggestion is not None else None,
            "track_id": str(item.track.id) if item.track is not None else None,
            "external_recording_id": str(row.external_recording_id) if row.external_recording_id else None,
            "title": title, "artist": by, "available": item.playable, "availability": item.availability,
            "discovery_status": discovery.status if discovery is not None else None,
            "suggestion_status": suggestion.status if suggestion is not None else None,
        },
        {
            "participants": lambda: int(votes().eligible), "likes": likes,
            "dislikes": lambda: int(votes().dislikes),
            "all_liked": lambda: votes().eligible >= 2 and likes() >= votes().eligible,
            "state": lambda: votes().state, "missing_recording_id": missing, "quality_compliance": quality,
            "in_playlist": lambda: any(e.recording_key in (key, shown.key) for e in generate.current(db, blend)),
        },
    )  # fmt: skip


def _missing_id(db: Session, viewer: User, row: Any, discovery: BlendDiscovery | None) -> str | None:
    """Sonara Collections' missing recording for it, when the viewer may see that one: the one a request through the Blend
    remembered (``acquire.request``; also when another provider's entry with the same ISRC made it), otherwise one made
    for its recording from outside."""
    from sonara.models import MissingRecording
    from sonara.services.collections import flow as collections_flow

    asked = discovery.missing_recording_id if discovery is not None else None
    if asked is not None and collections_flow.visible_missing(db, viewer, asked) is not None:
        return str(asked)
    if row.external_recording_id is None:
        return None
    found = db.scalar(
        select(MissingRecording.id)
        .where(MissingRecording.external_recording_id == row.external_recording_id)
        .order_by(MissingRecording.discovered_at.desc())
        .limit(1)
    )
    if found is None or found == asked or collections_flow.visible_missing(db, viewer, found) is None:
        return None
    return str(found)


def track_values(db: Session, row_id: uuid.UUID, viewer: User | None) -> dict[str, Any] | None:
    """The ``blend_track`` entity of a discovery or a suggestion."""
    row: BlendDiscovery | BlendSuggestion | None = db.get(BlendDiscovery, row_id) or db.get(
        BlendSuggestion, row_id
    )
    found = _viewing(db, row.blend_id, viewer) if row is not None else None
    if row is None or found is None or viewer is None:
        return None
    return _track(db, viewer, found[0], row)


def track_of_event(db: Session, data: Mapping[str, Any], viewer: User | None) -> dict[str, Any] | None:
    """The ``blend_track`` entity of an event that names a track by its Blend and recording key (such as
    ``blend.shared_favorite``)."""
    from sonara.services.flow.entities import as_uuid

    blend_id, key = as_uuid(data.get("blend_id")), data.get("recording_key")
    found = _viewing(db, blend_id, viewer) if blend_id is not None and isinstance(key, str) else None
    if found is None or viewer is None or blend_id is None:
        return None
    row = _stored(db, blend_id, str(key))
    return _track(db, viewer, found[0], row) if row is not None else None


# --- what actions do ------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Recording:
    key: str
    track_id: uuid.UUID | None
    external_recording_id: uuid.UUID | None
    title: str | None
    artist: str | None
    album: str | None
    duration_ms: int | None

    def columns(self) -> dict[str, Any]:
        return {"recording_key": self.key, "track_id": self.track_id, "artist": self.artist, "title": self.title,
                "external_recording_id": self.external_recording_id, "album": self.album,
                "duration_ms": self.duration_ms}  # fmt: skip


def named_key(value: Any) -> str | None:
    """A recording key from what a workflow names: a key (``t:…``, ``x:…``, ``s:…``), a track's id, or an entity."""
    if isinstance(value, Mapping):
        value = value.get("recording_key") or value.get("track_id") or value.get("id")
    text = str(value or "").strip()
    try:
        return f"t:{uuid.UUID(text)}"
    except ValueError:
        pass
    try:
        keys.parse(text)
    except ValueError:
        return None
    return text


def _recording(db: Session, user: User, blend: Blend, key: str) -> _Recording:
    """The recording a key names, if the person may see it."""
    missing = NotFound("This track doesn't exist or you can't see it.")
    stored = _stored(db, blend.id, key)
    shown = replace(items.EntryRow.of(stored), reason=None) if stored is not None else None
    if stored is not None and shown is not None and items.resolve_one(db, user, blend, shown) is not None:
        return _Recording(key, stored.track_id, stored.external_recording_id, stored.title, stored.artist,
                          stored.album, stored.duration_ms)  # fmt: skip
    track_id = keys.track_id(key)
    if track_id is not None:
        with restrictions.scoped(db, user):
            track = db.scalar(select(Track).where(Track.id == track_id))
            if track is None:
                raise missing
            return _Recording(key, track.id, None, track.title, ", ".join(a.name for a in track.display_artists),
                              track.album.title if track.album else None, track.duration_ms)  # fmt: skip
    raise missing


def visible_track(db: Session, user: User, blend: Blend, key: str) -> uuid.UUID | None:
    """The library track a recording key stands for, also one from outside that arrived (None: it isn't in the library).
    Raises NotFound when the person may not see it or the Blend doesn't know it."""
    from sonara.services.flow.entities import as_uuid

    stored = _stored(db, blend.id, key)
    if stored is None:
        return _recording(db, user, blend, key).track_id
    values = _track(db, user, blend, stored)
    if values is None:
        raise NotFound("This track doesn't exist or you can't see it.")
    return as_uuid(values["track_id"])


def collection_item(db: Session, user: User, blend: Blend, key: str) -> dict[str, Any]:
    """A recording as Sonara Collections takes it: the library track, or the recording from outside it stands for."""
    from sonara.schemas.collections import RequirementItemIn

    track_id = visible_track(db, user, blend, key)
    if track_id is not None:
        return RequirementItemIn(track_id=track_id).model_dump()
    stored = _stored(db, blend.id, key)
    if stored is None or stored.external_recording_id is None:
        raise Conflict("Nothing but a title is known of this recording, so a collection can't look for it.",
                       details={"reason": "unidentified"})  # fmt: skip
    return RequirementItemIn(external_recording_id=stored.external_recording_id).model_dump()


def add_track(
    db: Session, blend: Blend, member_id: uuid.UUID, user: User, key: str, *, hide_name: bool = False
) -> str:
    """Put a track into the part of the playlist people choose, in its current playlist at once (the Blend's row is locked
    and ``curate`` was checked). Returns ``added`` or ``already`` (it's there, added or pinned).

    Raises Conflict when the Blend's rules, a veto or someone's exclusion keep it out; whose is never said."""
    from sonara.services.blend import curation

    what = _recording(db, user, blend, key)
    if db.scalar(
        select(exists().where(BlendCurated.blend_id == blend.id, BlendCurated.recording_key == key))
    ):
        return "already"
    there = db.execute(
        select(func.count(), func.max(BlendCurated.position)).where(
            BlendCurated.blend_id == blend.id, BlendCurated.kind == "added"
        )
    ).one()
    most = config.settings(db).max_tracks
    if there[0] >= most:
        raise Conflict(f"People can add at most {most} tracks to a Blend.", details={"maximum": most})
    row = BlendCurated(blend_id=blend.id, kind="added", position=(there[1] if there[1] is not None else -1) + 1,
                       member_id=member_id, hide_name=hide_name, **what.columns())  # fmt: skip
    db.add(row)
    db.flush()
    if key not in {r.key for r in curation.rows(db, blend)}:
        db.delete(row)
        db.flush()
        raise Conflict("This track can't be in the Blend now: its rules or what participants said keep it out.",
                       details={"reason": "track_blocked"})  # fmt: skip
    curation.apply(db, blend)
    return "added"


def remove_track(db: Session, blend: Blend, key: str) -> bool:
    """Take a track out of the current playlist (the Blend's row is locked and ``curate`` was checked): one people added
    or pinned, or a generated one, which a later playlist may choose again. False when it isn't in it."""
    from sonara.services.blend import curation

    taken = db.execute(
        delete(BlendCurated)
        .where(BlendCurated.blend_id == blend.id, BlendCurated.recording_key == key)
        .returning(BlendCurated.id)
    ).all()
    left = []
    if blend.current_snapshot_id is not None:
        left = list(
            db.execute(
                update(BlendEntry)
                .where(
                    BlendEntry.snapshot_id == blend.current_snapshot_id,
                    BlendEntry.recording_key == key,
                    BlendEntry.removed_at.is_(None),
                )
                .values(removed_at=utcnow())
                .returning(BlendEntry.id)
            ).all()
        )
    if taken:
        curation.apply(db, blend)
    elif left:
        db.flush()
        signals.send(db, blend, "playlist_changed", snapshot_id=blend.current_snapshot_id)
    return bool(taken or left)


_ENTRY_COLUMNS = ("recording_key", "track_id", "external_recording_id", "title", "artist", "album", "duration_ms",
                  "position", "section", "pinned", "reason", "sources", "first_added_at")  # fmt: skip


def save_snapshot(db: Session, blend: Blend, *, title: str = "") -> tuple[BlendSnapshot, bool]:
    """Keep the playlist as it is now: a copy (``saved``) that later playlists and the retention leave alone (the Blend's
    row is locked). Returns it and whether it's new: a playlist that didn't change since its last copy isn't copied again.
    Raises Conflict without a playlist."""
    entries = generate.current(db, blend)
    current = db.get(BlendSnapshot, blend.current_snapshot_id) if blend.current_snapshot_id else None
    if current is None or not entries:
        raise Conflict("This Blend has no playlist to keep yet.", details={"reason": "no_playlist"})
    last = db.scalar(
        select(BlendSnapshot)
        .where(BlendSnapshot.blend_id == blend.id, BlendSnapshot.kind == "saved")
        .order_by(BlendSnapshot.number.desc())
        .limit(1)
    )
    now_there = [(e.recording_key, e.section, e.pinned) for e in entries]
    if last is not None:
        before = db.scalars(
            select(BlendEntry)
            .where(BlendEntry.snapshot_id == last.id, BlendEntry.removed_at.is_(None))
            .order_by(BlendEntry.position, BlendEntry.id)
        )
        if [(e.recording_key, e.section, e.pinned) for e in before] == now_there:
            return last, False
    number = int(
        db.scalar(select(func.max(BlendSnapshot.number)).where(BlendSnapshot.blend_id == blend.id)) or 0
    )
    kept = BlendSnapshot(
        blend_id=blend.id, number=number + 1, kind="saved", title=title.strip()[:200] or None, trigger="flow",
        config=current.config, seed=current.seed, algorithm_version=current.algorithm_version,
        participants=current.participants, coverage=current.coverage, counts=current.counts,
        warnings=current.warnings, keep=True,
    )  # fmt: skip
    db.add(kept)
    db.flush()
    for position, entry in enumerate(entries):
        copied = {name: getattr(entry, name) for name in _ENTRY_COLUMNS}
        db.add(BlendEntry(snapshot_id=kept.id, **{**copied, "position": position}))
    db.flush()
    signals.send(db, blend, "snapshot_created", snapshot_id=kept.id, kind="saved")
    return kept, True


# --- Rewind ---------------------------------------------------------------------------------------------------------

_MONTH = re.compile(r"\d{4}-(0[1-9]|1[0-2])")
_YEAR = re.compile(r"\d{4}")


def recap_period(blend: Blend, kind: str, value: str = "", *, now: datetime | None = None) -> str:
    """The period key of a Rewind: ``value`` (``2027-01``, ``2027``), or the last month or year that is over where the
    Blend is when it's empty. A lifetime's is ``all``."""
    if kind not in registry.RECAP_KINDS:
        raise ValidationFailed({"kind": ["Choose a month, a year or everything."]})
    if kind == "lifetime":
        return "all"
    zone = blend.timezone if config.valid_zone(blend.timezone) else "UTC"
    today = (now or utcnow()).astimezone(ZoneInfo(zone)).date()
    value = value.strip()
    if not value:
        if kind == "year":
            return str(today.year - 1)
        return (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    if not (_MONTH if kind == "month" else _YEAR).fullmatch(value):
        raise ValidationFailed(
            {"period": ["Give a month like 2027-01." if kind == "month" else "Give a year."]}
        )
    begins = date(int(value[:4]), int(value[5:]) if kind == "month" else 1, 1)
    if begins > today:
        raise ValidationFailed({"period": ["That hasn't begun yet."]})
    return value


def recap_of(db: Session, blend: Blend, kind: str, period_key: str) -> BlendRecap | None:
    return db.scalar(
        select(BlendRecap).where(
            BlendRecap.blend_id == blend.id, BlendRecap.kind == kind, BlendRecap.period_key == period_key
        )
    )


# --- messages -------------------------------------------------------------------------------------------------------


def may_send(db: Session, blend: Blend, *, now: datetime | None = None) -> bool:
    """Whether another message of a workflow may reach this Blend today (:data:`MESSAGES_PER_DAY` in 24 hours, whoever's
    workflows send them)."""
    since = (now or utcnow()) - timedelta(days=1)
    sent = db.scalar(
        select(func.count())
        .select_from(BlendLedgerEntry)
        .where(
            BlendLedgerEntry.blend_id == blend.id,
            BlendLedgerEntry.kind == MESSAGE,
            BlendLedgerEntry.created_at > since,
        )
    )
    return int(sent or 0) < MESSAGES_PER_DAY


def said(db: Session, blend: Blend, subject: str, period: str) -> bool:
    """Whether a message about ``subject`` was sent in ``period`` already."""
    return ledger.seen(db, blend.id, MESSAGE, subject, period)
