"""WD: the Discovery Inbox (§53.26): one aggregated, per-person view over the sources in :data:`SOURCES` (each an
``InboxSource``: ``(db, user, *, since, limit) -> list[InboxItem]``; a source raising NotSupported is skipped and
named in ``unavailable``) plus Collections review (acquisition opportunities and approvals, adapted by WD). Decisions
(dismiss, snooze, ignore, done) live in ``watch_inbox_state`` by stable ``item_key`` (WX19). Every action calls the
existing service, which checks permissions again; restrictions apply (WX22); reasons are the owner's only (WX37).

How a page is made: every source is asked for its newest :data:`PER_SOURCE` items (each in a savepoint, so one
failing source never breaks the page; it's named in ``unavailable``), items with the same key are merged (first
source wins, reasons and actions joined), the person's restrictions are applied again (sources apply them too; the
catalog tables have no loader criteria), their decisions are applied (a snooze that ran out is open again), the
filters, then the sort: newest first, or by relevance (:mod:`relevance`; ``score`` set only then). With
personalization off, no reason cites listening. The Collections review part is shown to people with
``collections.use``: missing recordings with a source found (``candidate_found``) or one a person should check
(``review``) are acquisition opportunities, downloads awaiting approval and downloads Sonara couldn't verify are
approvals (key ``missing:<id>``).

Actions: dismiss, snooze, ignore, done and restore are decisions (``watch_inbox_state``; ignoring a recording found
outside the library also tells Discover the person isn't interested). The others call the service that owns them:
acquire, approve and wishlist (Collections' missing recordings, Discover's wishlist, Watch's videos for a music
video), monitor artist (WE ``monitors.monitor``), monitor release (``monitors.monitor_release``), monitor composition
(WS ``targets.create``), remind (WN ``reminders.create``) and add to playlist (the playlists service, or an external
entry). Play, preview, view source and adjust profile happen in the app. An action that's done with the item
(acquire, approve, wishlist, monitor, remind) marks it done. Only actions that can work are offered
(:func:`offerable`), whichever source made the item.
"""

from __future__ import annotations

import importlib
import logging
import uuid
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import and_, delete, exists, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, SonaraError, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    Artist,
    AudioFile,
    Collection,
    CollectionRequirement,
    ExternalRecording,
    MissingRecording,
    ReleaseEdition,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
    WatchInboxState,
)
from sonara.services import restrictions
from sonara.services.watch import clock, events, preferences, relevance
from sonara.services.watch.base import NotSupported, Page
from sonara.services.watch.types import INBOX_ACTIONS, INBOX_KINDS, InboxItem, InboxReason, item_key

logger = logging.getLogger("sonara.watch.inbox")

# (module under sonara.services.watch, function): the sources, in this order
SOURCES = (
    ("changes", "inbox_items"),  # WR: announcements, new releases, additions, older releases, upcoming
    ("targets", "inbox_items"),  # WS: label releases, versions, search matches, feed announcements
    ("collaborations", "inbox_items"),  # WS: collaborations, proposed collaborators
    ("videos", "inbox_items"),  # WM
    ("playlists", "inbox_items"),  # WM
    ("schedule", "inbox_items"),  # WE: monitoring issues, enrollment proposals
)
Decision = Literal["dismiss", "snooze", "ignore", "done", "restore"]
DECISIONS = ("dismiss", "snooze", "ignore", "done", "restore")
STATES = {"dismiss": "dismissed", "snooze": "snoozed", "ignore": "ignored", "done": "done"}
PER_SOURCE = 500  # newest items asked of each source
MAX_SNOOZE_DAYS = 365
IN_APP = ("play", "preview", "view_source", "adjust_profile")  # the app does these (open, play, link)
FINISHES = (
    "acquire",
    "approve",
    "wishlist",
    "monitor_artist",
    "monitor_composition",
    "monitor_release",
    "remind",
)
REVIEW_STATUSES = ("candidate_found", "review", "awaiting_approval")


@dataclass(slots=True)
class InboxFilters:
    kinds: list[str] = field(default_factory=list)  # INBOX_KINDS
    state: Literal["open", "snoozed", "dismissed", "ignored", "done", "all"] = "open"
    sort: Literal["chronological", "relevance"] | None = None  # None: the person's default
    artist_id: uuid.UUID | None = None
    release_group_id: uuid.UUID | None = None  # items about one release (the release page)
    since: datetime | None = None
    q: str | None = None


@dataclass(slots=True)
class InboxPage:
    items: list[InboxItem] = field(default_factory=list)
    next_cursor: str | None = None
    counts: dict[str, int] = field(default_factory=dict)  # open items per kind
    unavailable: list[str] = field(default_factory=list)  # sources not built or failing


# --- restrictions (WX22) ------------------------------------------------------------------------------------------


def _visible_track_clause(r: restrictions.Restrictions, track: Any) -> Any:
    """A track the restricted person may see, written out (Core columns: the session's loader criteria don't
    apply here, so the check doesn't depend on whose session it runs in)."""
    parts: list[Any] = []
    if r.hide_explicit:
        parts.append(track.c.explicit.isnot(True))
    if r.library_root_ids:
        files = AudioFile.__table__
        parts.append(track.c.primary_audio_file_id.in_(
            select(files.c.id).where(files.c.library_root_id.in_(list(r.library_root_ids)))))  # fmt: skip
    return and_(*parts)


def hidden_artists(db: Session, user: User, artist_ids: set[uuid.UUID],
                   musicbrainz_ids: set[uuid.UUID] | None = None) -> tuple[set[uuid.UUID], set[uuid.UUID]]:  # fmt: skip
    """The artists (library ids, MusicBrainz ids) the person's restrictions hide: a library artist without a track
    they may see; a MusicBrainz artist whose library artists are all hidden (one the library doesn't have isn't
    restricted content). Empty sets without restrictions."""
    r = restrictions.of(user)
    musicbrainz_ids = musicbrainz_ids or set()
    if not r.active or not (artist_ids or musicbrainz_ids):
        return set(), set()
    tracks, credits, artists = Track.__table__, TrackArtist.__table__, Artist.__table__
    visible_q = exists(select(credits.c.track_id).join(tracks, tracks.c.id == credits.c.track_id).where(
        credits.c.artist_id == artists.c.id, _visible_track_clause(r, tracks)))  # fmt: skip
    which = [
        c
        for c in (
            artists.c.id.in_(artist_ids) if artist_ids else None,
            artists.c.musicbrainz_id.in_(musicbrainz_ids) if musicbrainz_ids else None,
        )
        if c is not None
    ]
    hidden: set[uuid.UUID] = set()
    rows = db.execute(
        select(artists.c.id, artists.c.musicbrainz_id, visible_q.label("visible")).where(or_(*which))
    ).all()
    by_mb: dict[uuid.UUID, list[bool]] = {}
    for artist_id, mbid, visible in rows:
        if artist_id in artist_ids and not visible:
            hidden.add(artist_id)
        if mbid is not None and mbid in musicbrainz_ids:
            by_mb.setdefault(mbid, []).append(bool(visible))
    hidden_mb = {mbid for mbid, seen in by_mb.items() if not any(seen)}
    return hidden, hidden_mb


def hidden_tracks(db: Session, user: User, track_ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """The tracks the person's restrictions hide."""
    r = restrictions.of(user)
    if not r.active or not track_ids:
        return set()
    tracks = Track.__table__
    visible = set(
        db.scalars(select(tracks.c.id).where(tracks.c.id.in_(track_ids), _visible_track_clause(r, tracks)))
    )
    return set(track_ids) - visible


def hidden_groups(db: Session, user: User, group_ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """The release groups the person's restrictions hide (``releases.visible_clause``: a hidden library artist, by
    id or by MusicBrainz id, and, when explicit music is hidden, a release whose every edition is explicit)."""
    from sonara.services.watch import releases

    clause = releases.visible_clause(user)
    if clause is None or not group_ids:
        return set()
    rows = db.execute(select(ReleaseGroup.id, clause.label("visible")).where(ReleaseGroup.id.in_(group_ids)))
    return {group_id for group_id, visible in rows if not visible}


def allowed(db: Session, user: User, items: list[InboxItem]) -> list[InboxItem]:
    """``items`` without what the person's restrictions hide: a release group they may not see (the full rule of
    :func:`hidden_groups`), a track they can't see, an artist (library or MusicBrainz) whose music they can't see,
    and an explicit recording outside the library when they don't see explicit music. Checked here for every
    source, whatever the source already left out."""
    r = restrictions.of(user)
    if not r.active or not items:
        return items
    hidden_g = hidden_groups(
        db, user, {it.release_group_id for it in items if it.release_group_id is not None}
    )
    hidden_a, hidden_m = hidden_artists(db, user, {it.artist_id for it in items if it.artist_id is not None},
                                        {it.musicbrainz_artist_id for it in items
                                         if it.musicbrainz_artist_id is not None})  # fmt: skip
    hidden_t = hidden_tracks(db, user, {it.track_id for it in items if it.track_id is not None})
    recordings = {it.external_recording_id for it in items if it.external_recording_id is not None}
    explicit = set(db.scalars(select(ExternalRecording.id).where(
        ExternalRecording.id.in_(recordings), ExternalRecording.explicit.is_(True)))) \
        if r.hide_explicit and recordings else set()  # fmt: skip
    return [it for it in items if not (
        (it.release_group_id is not None and it.release_group_id in hidden_g)
        or (it.artist_id is not None and it.artist_id in hidden_a)
        or (it.musicbrainz_artist_id is not None and it.musicbrainz_artist_id in hidden_m)
        or (it.track_id is not None and it.track_id in hidden_t)
        or (it.external_recording_id is not None and it.external_recording_id in explicit))]  # fmt: skip


def _composition_of(it: InboxItem) -> uuid.UUID | None:
    raw = it.details.get("composition_id")
    try:
        return uuid.UUID(str(raw)) if raw else None
    except ValueError:
        return None


def offerable(db: Session, user: User, items: list[InboxItem]) -> list[InboxItem]:
    """Only actions that can work, in place (a control that always fails is never offered): ``remind`` for a
    release still to come for the person (reminders refuse the rest), ``monitor_composition`` for an item naming a
    composition they don't monitor yet, and ``add_to_playlist`` wherever there's a recording to add (a library
    track, or a recording outside the library as an external entry), whichever source made the item."""
    from sonara.models import MonitoringTarget
    from sonara.services.watch import reminders

    wanted = {
        it.release_group_id for it in items if "remind" in it.actions and it.release_group_id is not None
    }
    remindable: set[uuid.UUID] = set()
    if wanted and user.has_permission("library.stream"):
        today = clock.today_for(db, user)
        remindable = {g.id for g in db.scalars(select(ReleaseGroup).where(ReleaseGroup.id.in_(wanted)))
                      if reminders.still_to_come(g, today)}  # fmt: skip
    named = {
        c for it in items if "monitor_composition" in it.actions and (c := _composition_of(it)) is not None
    }
    monitored = set(db.scalars(select(MonitoringTarget.composition_id).where(
        MonitoringTarget.user_id == user.id, MonitoringTarget.kind == "composition",
        MonitoringTarget.state != "archived", MonitoringTarget.composition_id.in_(named)))) if named else set()  # fmt: skip
    for it in items:
        actions = list(it.actions)
        if "remind" in actions and it.release_group_id not in remindable:
            actions.remove("remind")
        composition = _composition_of(it)
        if "monitor_composition" in actions and (composition is None or composition in monitored):
            actions.remove("monitor_composition")
        if ("add_to_playlist" not in actions and it.kind != "music_video"
                and (it.track_id is not None or it.external_recording_id is not None)):  # fmt: skip
            actions.append("add_to_playlist")
        it.actions = actions
    return items


# --- the Collections review part ----------------------------------------------------------------------------------


def review_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Collections review as Inbox items (people with ``collections.use``): missing recordings with a source found
    or one to check are ``acquisition_opportunity``, downloads awaiting approval and downloads to verify are
    ``approval``. The actions are what the person may do (Collections checks again)."""
    if not user.has_permission("collections.use"):
        return []
    from sonara.services.collections import access
    from sonara.services.collections import missing as missing_service

    stmt = select(MissingRecording).where(
        MissingRecording.status.in_(REVIEW_STATUSES), missing_service._visible(user)
    )
    if since is not None:
        stmt = stmt.where(MissingRecording.updated_at >= since)
    rows = list(
        db.scalars(stmt.order_by(MissingRecording.updated_at.desc(), MissingRecording.id.desc()).limit(limit))
    )
    if not rows:
        return []
    names: dict[uuid.UUID, tuple[uuid.UUID, str]] = {}
    for missing_id, collection_id, name in db.execute(
        select(CollectionRequirement.missing_recording_id, Collection.id, Collection.name)
        .join(Collection, Collection.id == CollectionRequirement.collection_id)
        .where(CollectionRequirement.missing_recording_id.in_([m.id for m in rows]), access.visible(user))
        .order_by(Collection.name)):  # fmt: skip
        if missing_id is not None:
            names.setdefault(missing_id, (collection_id, name))
    editions = {m.edition_id for m in rows if m.edition_id is not None}
    group_of: dict[uuid.UUID, uuid.UUID | None] = dict(db.execute(
        select(ReleaseEdition.id, ReleaseEdition.release_group_id).where(ReleaseEdition.id.in_(editions))
    ).tuples().all()) if editions else {}  # fmt: skip
    approver = user.has_permission("acquisition.approve")
    out: list[InboxItem] = []
    for m in rows:
        failure = m.failure or {}
        verification = m.status == "review" and failure.get("kind") == "verification"
        decide = missing_service.can_decide(db, user, m)
        if m.status == "awaiting_approval":
            kind, detail = "approval", "A download for it waits for approval."
            actions = ["approve"] if approver else []
        elif verification:
            kind = "approval"
            detail = str(failure.get("message") or "Sonara couldn't verify the downloaded recording.")
            actions = ["approve"] if decide else []
        elif m.status == "review":
            kind = "acquisition_opportunity"
            detail = str(
                failure.get("message") or "The best source isn't close enough to request it by itself."
            )
            actions = ["approve"] if decide else []
            actions.append("wishlist")
        else:  # candidate_found
            kind, detail = "acquisition_opportunity", "An authorized source has it."
            actions = ["acquire", "wishlist"]
        collection = names.get(m.id)
        track_id = None
        if verification and failure.get("track_id"):
            try:
                track_id = uuid.UUID(str(failure["track_id"]))
            except ValueError:
                track_id = None
        best = next(
            (c for c in (m.source_candidates or []) if isinstance(c, dict) and not c.get("rejected")), None
        )
        details: dict[str, Any] = {"status": m.status, "message": detail, "artist_name": m.artist_name,
                                   "release_title": m.release_title, "link": f"/collections/missing?focus={m.id}",
                                   "collection_name": collection[1] if collection else None}  # fmt: skip
        if m.candidate_confidence is not None:
            details["confidence"] = m.candidate_confidence
        if best is not None and best.get("provider"):
            details["provider"] = str(best["provider"])
        out.append(InboxItem(
            item_key=item_key("missing", m.id), kind=kind, title=m.title,
            subtitle=" · ".join(x for x in (m.artist_name, m.release_title) if x) or None, source="review",
            observed_at=m.updated_at, actions=[*actions, "view_source"] if best is not None else actions,
            playable=track_id is not None, artist_id=m.artist_id,
            release_group_id=group_of.get(m.edition_id) if m.edition_id is not None else None,
            musicbrainz_artist_id=None, track_id=track_id, external_recording_id=m.external_recording_id,
            collection_id=collection[0] if collection else None, missing_recording_id=m.id, details=details,
            reasons=[InboxReason("collection_requirement", f"{collection[1]} needs it." if collection
                                 else "It's on your wishlist.")],
        ))  # fmt: skip
    return out


# --- gathering ----------------------------------------------------------------------------------------------------


def _source(name: str, fn: str) -> Any:
    return getattr(importlib.import_module(f"sonara.services.watch.{name}"), fn)


def _gather(db: Session, user: User, *, since: datetime | None) -> tuple[list[InboxItem], list[str]]:
    """Every source's items, merged by key, restrictions applied; and the sources that couldn't answer."""
    found: list[InboxItem] = []
    unavailable: list[str] = []
    parts: list[tuple[str, Any]] = [(name, _source(name, fn)) for name, fn in SOURCES]
    parts.append(("review", review_items))
    for name, source in parts:
        try:
            with db.begin_nested():
                got = list(source(db, user, since=since, limit=PER_SOURCE))
        except NotSupported:
            unavailable.append(name)
            continue
        except Exception:  # one failing source never breaks the Inbox
            logger.exception("discovery inbox source failed", extra={"source": name})
            unavailable.append(name)
            continue
        found += [it for it in got if it.kind in INBOX_KINDS]
    merged: dict[str, InboxItem] = {}
    for it in found:
        first = merged.get(it.item_key)
        if first is None:
            merged[it.item_key] = replace(it, reasons=list(it.reasons), actions=list(it.actions),
                                          details=dict(it.details))  # fmt: skip
            continue
        first.reasons = relevance.merge_reasons(first.reasons, it.reasons)
        first.actions = list(dict.fromkeys([*first.actions, *it.actions]))
        first.playable = first.playable or it.playable
        for attr in (
            "release_group_id",
            "artist_id",
            "musicbrainz_artist_id",
            "track_id",
            "external_recording_id",
            "music_video_id",
            "target_id",
            "collection_id",
            "missing_recording_id",
            "change_event_id",
        ):
            if getattr(first, attr) is None and getattr(it, attr) is not None:
                setattr(first, attr, getattr(it, attr))
        first.details = {**it.details, **first.details}
    return offerable(db, user, allowed(db, user, list(merged.values()))), unavailable


def _states(db: Session, user: User, keys: list[str]) -> dict[str, WatchInboxState]:
    if not keys:
        return {}
    rows = db.scalars(select(WatchInboxState).where(WatchInboxState.user_id == user.id,
                                                    WatchInboxState.item_key.in_(keys)))  # fmt: skip
    return {r.item_key: r for r in rows}


def _apply_state(it: InboxItem, row: WatchInboxState | None, now: datetime) -> None:
    state = row.state if row is not None else None
    if state == "snoozed" and row is not None and (row.snooze_until is None or row.snooze_until <= now):
        state = None  # the snooze ran out
    it.state = state
    it.snooze_until = row.snooze_until if state == "snoozed" and row is not None else None
    actions = [a for a in it.actions if a in INBOX_ACTIONS and a not in DECISIONS]
    it.actions = [*actions, "dismiss", "snooze", "ignore", "done"] if state is None else [*actions, "restore"]


def _decorate(db: Session, user: User, found: list[InboxItem]) -> list[InboxItem]:
    """Decisions and (personalization off) reasons applied, in place."""
    rows = _states(db, user, [it.item_key for it in found])
    now = clock.now()
    personal = preferences.get(db, user).personalization
    for it in found:
        _apply_state(it, rows.get(it.item_key), now)
        if not personal:
            it.reasons = relevance.strip_listening(it.reasons)
    return found


def _artist_match(db: Session, artist_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID | None]:
    return artist_id, db.scalar(select(Artist.musicbrainz_id).where(Artist.id == artist_id))


def items(
    db: Session, user: User, filters: InboxFilters, *, limit: int = 50, cursor: str | None = None
) -> InboxPage:
    """``GET /watch/discoveries``."""
    unknown = [k for k in filters.kinds if k not in INBOX_KINDS]
    if unknown:
        raise ValidationFailed({"kind": [f"one of {', '.join(INBOX_KINDS)}"]})
    offset = 0
    if cursor:
        (raw,) = decode_cursor(cursor, 1)
        if not isinstance(raw, int) or raw < 0:
            raise ValidationFailed({"cursor": ["invalid"]})
        offset = raw
    found, unavailable = _gather(db, user, since=filters.since)
    found = _decorate(db, user, found)
    if filters.since is not None:
        found = [it for it in found if it.observed_at >= filters.since]
    if filters.artist_id is not None:
        artist_id, mbid = _artist_match(db, filters.artist_id)
        found = [it for it in found if it.artist_id == artist_id
                 or (mbid is not None and it.musicbrainz_artist_id == mbid)]  # fmt: skip
    if filters.release_group_id is not None:
        found = [it for it in found if it.release_group_id == filters.release_group_id]
    if filters.q:
        needle = filters.q.casefold().strip()
        found = [
            it for it in found if needle in it.title.casefold() or needle in (it.subtitle or "").casefold()
        ]
    counts: dict[str, int] = {}
    for it in found:
        if it.state is None:
            counts[it.kind] = counts.get(it.kind, 0) + 1
    counts["total"] = sum(counts.values())
    if filters.state != "all":
        wanted = None if filters.state == "open" else filters.state
        found = [it for it in found if it.state == wanted]
    if filters.kinds:
        found = [it for it in found if it.kind in filters.kinds]
    sort = filters.sort or preferences.get(db, user).default_sort
    found.sort(key=lambda it: it.item_key)
    found.sort(key=lambda it: it.observed_at, reverse=True)
    if sort == "relevance":
        for it, (value, reasons) in zip(found, relevance.score(db, user, found), strict=True):
            it.score = value
            it.reasons = relevance.merge_reasons(it.reasons, reasons)[: relevance.MAX_REASONS]
        found.sort(key=lambda it: it.score or 0.0, reverse=True)  # stable: newer first among equals
    else:
        for it in found:
            it.score = None
    window = found[offset : offset + limit]
    more = offset + limit < len(found)
    return InboxPage(items=window, next_cursor=encode_cursor([offset + limit]) if more else None, counts=counts,
                     unavailable=unavailable)  # fmt: skip


def _find(db: Session, user: User, key: str) -> InboxItem:
    found, _ = _gather(db, user, since=None)
    match = next((it for it in found if it.item_key == key), None)
    if match is None:
        raise NotFound("That item isn't in your Discovery Inbox.", details={"item_key": key})
    return _decorate(db, user, [match])[0]


def item(db: Session, user: User, item_key: str) -> InboxItem:
    """``GET /watch/discoveries/{item_key}`` (NotFound when it isn't the person's)."""
    return _find(db, user, item_key)


# --- decisions ----------------------------------------------------------------------------------------------------


def _check_snooze(until: datetime | None) -> datetime:
    now = clock.now()
    if until is None:
        raise ValidationFailed({"until": ["when the item should come back"]})
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)  # a time without a zone is UTC, like the API's other times
    if until <= now:
        raise ValidationFailed({"until": ["a time in the future"]})
    if until > now + timedelta(days=MAX_SNOOZE_DAYS):
        raise ValidationFailed({"until": [f"at most {MAX_SNOOZE_DAYS} days ahead"]})
    return until


def _decide(
    db: Session, user: User, it: InboxItem, decision: str, snooze_until: datetime | None
) -> InboxItem:
    if decision not in DECISIONS:
        raise ValidationFailed({"decision": [f"one of {', '.join(DECISIONS)}"]})
    if decision == "snooze":
        snooze_until = _check_snooze(snooze_until)
    row = db.scalar(select(WatchInboxState).where(WatchInboxState.user_id == user.id,
                                                  WatchInboxState.item_key == it.item_key))  # fmt: skip
    if decision == "restore":
        if row is not None:
            db.execute(delete(WatchInboxState).where(WatchInboxState.id == row.id))
        row = None
    else:
        if row is None:
            row = WatchInboxState(user_id=user.id, item_key=it.item_key, state=STATES[decision])
            db.add(row)
        row.state = STATES[decision]
        row.snooze_until = snooze_until if decision == "snooze" else None
        if decision == "ignore" and it.external_recording_id is not None:
            # Discover agrees: the person isn't interested in this recording
            from sonara.services.external_discovery import engine

            engine.feedback(
                db, user, subject="recording", key=str(it.external_recording_id), action="not_interested"
            )
    db.flush()
    _apply_state(it, row, clock.now())
    return it


def _changed(db: Session, user: User, kinds: list[str], count: int) -> None:
    if count:
        events.publish(
            db, [user.id], "watch.discoveries_changed", {"count": count, "kinds": sorted(set(kinds))}
        )


def decide(db: Session, user: User, item_key: str, decision: Decision, *,
           snooze_until: datetime | None = None) -> InboxItem:  # fmt: skip
    """``POST /watch/discoveries/{item_key}/dismiss|snooze|ignore|done|restore``."""
    it = _decide(db, user, _find(db, user, item_key), decision, snooze_until)
    _changed(db, user, [it.kind], 1)
    return it


# --- actions ------------------------------------------------------------------------------------------------------


def _uuid(value: Any, name: str) -> uuid.UUID:
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise ValidationFailed({name: ["choose one"]}) from exc


def _artist_name(it: InboxItem) -> str | None:
    """The artist's name: what the source named, else an artist proposal's title (its subtitle says why it's
    proposed: "Suggested by…", "Worked with…"), else the subtitle (a release's artist)."""
    for key in ("artist_name", "artist"):
        name = it.details.get(key)
        if isinstance(name, str) and name.strip():
            return name
    return it.title if it.kind == "artist_proposal" else it.subtitle


def _wishlist(db: Session, user: User, it: InboxItem) -> dict[str, Any]:
    from sonara.services.collections import missing
    from sonara.services.external_discovery import wishlist

    if it.missing_recording_id is not None:
        return missing.act(db, user, it.missing_recording_id, "wishlist")
    if it.external_recording_id is not None:
        entry = wishlist.add(db, user, recording_id=it.external_recording_id)
        return {"wishlist_item_id": entry.id, "status": entry.status}
    raise ValidationFailed({"action": ["only a recording can go on the wishlist"]})


def _run(db: Session, user: User, it: InboxItem, action: str, params: dict[str, Any]) -> dict[str, Any]:
    from sonara.services import demo

    if action in IN_APP:
        raise ValidationFailed({"action": ["this one happens in the app: open the item"]})
    if it.music_video_id is not None and action in ("wishlist", "acquire"):
        # a music video: Watch's videos keep it for later or download it (the existing video rules)
        from sonara.services.watch import videos

        if action == "acquire":
            demo.refuse(user, "acquisition")
            view = videos.act(db, user, it.music_video_id, "acquire")
        else:
            view = videos.act(db, user, it.music_video_id, "wishlist")
        return {"music_video_id": view.id, "state": view.state}
    if action == "wishlist":
        return _wishlist(db, user, it)
    if action == "acquire":
        demo.refuse(user, "acquisition")
        from sonara.services.collections import missing
        from sonara.services.external_discovery import wishlist

        if it.missing_recording_id is not None:
            return missing.act(db, user, it.missing_recording_id, "acquire")
        if it.external_recording_id is not None:
            entry = wishlist.add(db, user, recording_id=it.external_recording_id)
            entry = wishlist.acquire(db, user, entry)
            return {"wishlist_item_id": entry.id, "status": entry.status}
        if it.release_group_id is not None:
            from sonara.services.watch import monitors

            mode = params.get("acquisition_mode", "ask")
            if mode not in ("ask", "wishlist", "auto"):
                raise ValidationFailed({"acquisition_mode": ["ask, wishlist or auto"]})
            collection = monitors.monitor_release(db, user, it.release_group_id,
                                                  {"mode": "selected", "acquisition_mode": mode})  # fmt: skip
            return {"collection_id": collection.id}
        raise ValidationFailed({"action": ["there's nothing to acquire here"]})
    if action == "approve":
        if it.missing_recording_id is not None:
            demo.refuse(user, "acquisition")
            from sonara.services.collections import missing

            return missing.act(db, user, it.missing_recording_id, "approve")
        if it.kind == "artist_proposal" and (
            it.artist_id is not None or it.musicbrainz_artist_id is not None
        ):
            return _monitor_artist(db, user, it, params)
        raise ValidationFailed({"action": ["nothing about this item waits for approval"]})
    if action == "monitor_artist":
        return _monitor_artist(db, user, it, params)
    if action == "monitor_release":
        if it.release_group_id is None:
            raise ValidationFailed({"action": ["this item isn't about a release"]})
        from sonara.services.watch import monitors

        settings: dict[str, Any] = {"mode": "selected"}
        if params.get("acquisition_mode") in ("disabled", "suggest", "ask", "wishlist", "auto"):
            settings["acquisition_mode"] = params["acquisition_mode"]
        collection = monitors.monitor_release(db, user, it.release_group_id, settings)
        return {"collection_id": collection.id}
    if action == "monitor_composition":
        composition = it.details.get("composition_id") or params.get("composition_id")
        if composition is None:
            raise ValidationFailed({"action": ["this item isn't about a song"]})
        from sonara.services.watch import targets

        target = targets.create(db, user, {"kind": "composition",
                                           "subject": {"composition_id": str(_uuid(composition, "composition_id"))}})  # fmt: skip
        return {"target_id": getattr(target, "id", None)}
    if action == "remind":
        if it.release_group_id is None:
            raise ValidationFailed({"action": ["this item isn't about a release"]})
        from sonara.services.watch import reminders

        made = reminders.create(db, user, it.release_group_id)
        return {"reminders": len(made)}
    if action == "add_to_playlist":
        return _add_to_playlist(db, user, it, params)
    raise ValidationFailed({"action": [f"one of {', '.join(INBOX_ACTIONS)}"]})


def _monitor_artist(db: Session, user: User, it: InboxItem, params: dict[str, Any]) -> dict[str, Any]:
    from sonara.services.watch import monitors

    if it.artist_id is None and it.musicbrainz_artist_id is None:
        raise ValidationFailed({"action": ["this item isn't about an artist Sonara can identify"]})
    raw = params.get("settings")
    settings: dict[str, Any] = raw if isinstance(raw, dict) else {}
    view = monitors.monitor(db, user, monitors.ArtistIdentity(artist_id=it.artist_id,
                                                              musicbrainz_artist_id=it.musicbrainz_artist_id,
                                                              name=_artist_name(it)), settings)  # fmt: skip
    return {"follow_id": getattr(view, "id", None)}


def _add_to_playlist(db: Session, user: User, it: InboxItem, params: dict[str, Any]) -> dict[str, Any]:
    from sonara.services import playlists as playlist_service

    playlist_id = _uuid(params.get("playlist_id"), "playlist_id")
    if it.track_id is not None:
        playlist, _ = playlist_service.get_for_entries(db, playlist_id, user, "add")
        result = playlist_service.add_tracks(
            db, playlist, user, track_ids=[it.track_id], skip_duplicates=True
        )
        return {
            "playlist_id": playlist.id,
            "added": result.added,
            "skipped_duplicates": result.skipped_duplicates,
        }
    if it.external_recording_id is not None:
        from sonara.services.external_discovery import references

        playlist, _ = playlist_service.get_for_entries(db, playlist_id, user, "add")
        entry = references.add(db, playlist, user, it.external_recording_id)
        return {"playlist_id": playlist.id, "added": 1, "in_library": entry.track_id is not None}
    raise ValidationFailed({"action": ["only a recording can be added to a playlist"]})


def _act(db: Session, user: User, it: InboxItem, action: str, params: dict[str, Any]) -> dict[str, Any]:
    if action in DECISIONS:
        until = params.get("snooze_until") if action == "snooze" else None
        if isinstance(until, str):
            try:
                until = datetime.fromisoformat(until)
            except ValueError as exc:
                raise ValidationFailed({"snooze_until": ["a date and time"]}) from exc
        decided = _decide(db, user, it, action, until)
        return {"item_key": it.item_key, "action": action, "state": decided.state, "result": {}}
    if action not in INBOX_ACTIONS:
        raise ValidationFailed({"action": [f"one of {', '.join(INBOX_ACTIONS)}"]})
    if action not in it.actions:
        raise ValidationFailed({"action": ["that isn't something you can do with this item"]})
    result = _run(db, user, it, action, params)
    if action in FINISHES:
        _decide(db, user, it, "done", None)
    return {"item_key": it.item_key, "action": action, "state": it.state, "result": result}


def act(
    db: Session, user: User, item_key: str, action: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    """``POST /watch/discoveries/{item_key}/approve`` and the other ``INBOX_ACTIONS``: call the existing service
    (acquire, wishlist, monitor, add to playlist …); returns its result."""
    it = _find(db, user, item_key)
    out = _act(db, user, it, action, dict(params or {}))
    _changed(db, user, [it.kind], 1)
    return out


def bulk(db: Session, user: User, item_keys: list[str], action: str,
         params: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """``POST /watch/discoveries/actions``: one action on up to 100 items: ``{done: [keys], failed: [{key,
    error}]}``."""
    if action not in INBOX_ACTIONS:
        raise ValidationFailed({"action": [f"one of {', '.join(INBOX_ACTIONS)}"]})
    if len(item_keys) > 100:
        raise ValidationFailed({"item_keys": ["at most 100 at a time"]})
    found, _ = _gather(db, user, since=None)
    by_key = {it.item_key: it for it in _decorate(db, user, found)}
    done: list[str] = []
    failed: list[dict[str, Any]] = []
    kinds: list[str] = []
    for key in dict.fromkeys(item_keys):
        it = by_key.get(key)
        if it is None:
            failed.append(
                {"key": key, "error": "not_found", "message": "That item isn't in your Discovery Inbox."}
            )
            continue
        try:
            with db.begin_nested():
                _act(db, user, it, action, dict(params or {}))
        except SonaraError as exc:
            failed.append({"key": key, "error": exc.code, "message": exc.message})
            continue
        done.append(key)
        kinds.append(it.kind)
    _changed(db, user, kinds, len(done))
    return {"done": done, "failed": failed}


def page(items_: list[InboxItem], next_cursor: str | None) -> Page[InboxItem]:
    """A plain page of items (helper for sources and tests)."""
    return Page(items=items_, next_cursor=next_cursor)


__all__ = [
    "DECISIONS",
    "PER_SOURCE",
    "SOURCES",
    "Decision",
    "InboxFilters",
    "InboxPage",
    "act",
    "allowed",
    "bulk",
    "decide",
    "hidden_artists",
    "hidden_groups",
    "hidden_tracks",
    "item",
    "items",
    "offerable",
    "page",
    "review_items",
]
