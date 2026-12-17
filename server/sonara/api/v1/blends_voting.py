"""Sonara Blend (Phase 42), voting and curating (builder BV): ``/blends/{id}/feedback``, ``/votes``, ``/exclusions...``,
``/suggestions...``, ``/curated...``, ``/pins/{key}``, ``/notes/{key}`` and ``POST /blends/{id}/playlists``.

Nothing here writes an audit entry: votes, exclusions and suggestions are between the people of a Blend.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Annotated, Any, Literal

from fastapi import Query, Response, status
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from sonara.api.blend_common import (
    DEFAULT,
    BlendUser,
    Cursor,
    Limit,
    blends_router,
    limit_feedback,
    next_time_cursor,
    refuse_demo,
    time_cursor,
)
from sonara.api.deps import DB, Limiter
from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utc_iso
from sonara.models import Blend, BlendMember, BlendNote, BlendSuggestion, User
from sonara.schemas.blend_voting import (
    CuratedIn,
    CuratedUpdate,
    DecisionIn,
    ExclusionIn,
    FeedbackIn,
    NoteIn,
    OrderIn,
    PinIn,
    PlaylistIn,
    SuggestionIn,
)
from sonara.services.blend import (
    access,
    curation,
    exclusions,
    feedback,
    generate,
    items,
    naming,
    recordings,
    suggestions,
)
from sonara.services.blend.access import Access

router = blends_router()


def _me(db: Session, blend: Blend, granted: Access) -> BlendMember:
    member = db.get(BlendMember, granted.member_id)
    if member is None:
        raise NotFound("This Blend doesn't exist or you're not in it.")
    return member


# --- feedback and votes ---------------------------------------------------------------------------------------------


@router.post("/{blend_id}/feedback")
def give_feedback(
    blend_id: uuid.UUID, body: FeedbackIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Say something about a recording of this Blend: a reaction, more or less like it, a veto, or a vote on a proposal
    (``value`` null takes it back). It counts here only. Votes without a name count with the next update."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "vote", lock=True)
    member = _me(db, blend, granted)
    if body.value is None and body.apply_globally:
        raise ValidationFailed({"apply_globally": ["there is nothing to apply when you take it back"]})
    what = _own_or_known(db, user, blend, member, body)
    feedback.give(db, blend, member, what, body.aspect, body.value, anonymous=body.anonymous)
    applied = (
        feedback.apply_globally(db, user, what, body.aspect, body.value) if body.apply_globally else None
    )
    people = naming.people(db, blend, user)
    return {
        **feedback.ballots(db, blend, member, people, [body.recording_key])[0],
        "applied_globally": applied,
    }


def _own_or_known(
    db: Session, user: User, blend: Blend, member: BlendMember, body: FeedbackIn
) -> recordings.Recording:
    """The recording a vote is about. Taking one's own vote back always works, also for what they can't see anymore."""
    try:
        return recordings.find(db, user, blend, body.recording_key)
    except NotFound:
        said = feedback.own(db, blend, member.id, [body.recording_key]).get(body.recording_key, {})
        if body.value is None and said.get(body.aspect) is not None:
            return recordings.Recording(body.recording_key)
        raise


@router.get("/{blend_id}/votes")
def votes(
    blend_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    keys: Annotated[list[str] | None, Query(max_length=200)] = None,
) -> dict[str, Any]:
    """The Blend's voting rule and how recordings stand: those of ``keys`` (at most 200), or of the playlist. ``hidden``:
    how many you can't see."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    member = _me(db, blend, granted)
    if keys is None:
        rows = [recordings.Recording.of(entry) for entry in generate.current(db, blend)]
    else:
        wanted = [recordings.check_key(key) for key in dict.fromkeys(keys)]
        found = recordings.known(db, blend, wanted)
        rows = [found[key] for key in wanted if key in found]
    visible = recordings.visible_keys(db, user, blend, rows)
    people = naming.people(db, blend, user)
    return {
        "rule": feedback.rule_out(db, blend, member),
        "items": feedback.ballots(db, blend, member, people, [r.recording_key for r in rows if r.recording_key in visible]),
        "hidden": len(rows) - len(visible),
    }  # fmt: skip


# --- what stays out ---------------------------------------------------------------------------------------------------


@router.get("/{blend_id}/exclusions")
def list_exclusions(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """What this Blend leaves out, and what you leave out here yourself (nobody else sees that)."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    shown, hidden = exclusions.shown(db, blend, _me(db, blend, granted), user)
    return {"items": [row.out() for row in shown], "hidden": hidden, "can_configure": granted.configure}


@router.post("/{blend_id}/exclusions", status_code=status.HTTP_201_CREATED)
def add_exclusion(
    blend_id: uuid.UUID, body: ExclusionIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Leave something out of the playlist, always or until a day: for yourself (in the next playlists) or, with
    ``configure``, for the Blend (at once)."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    need = "configure" if body.scope == "blend" else "vote"
    blend, granted = access.get_blend(db, user, blend_id, need, lock=True)
    member = _me(db, blend, granted)
    row = exclusions.add(
        db, blend, member if body.scope == "me" else None, user, body.kind, body.ref, until=body.until
    )
    shown, _ = exclusions.shown(db, blend, member, user)
    return next(item.out() for item in shown if item.id == row.id)


@router.delete("/{blend_id}/exclusions/{exclusion_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_exclusion(
    blend_id: uuid.UUID, exclusion_id: uuid.UUID, db: DB, user: BlendUser, limiter: Limiter
) -> Response:
    """Take an exclusion back: your own, or with ``configure`` one of the Blend's."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "view", lock=True)
    access.get_blend(db, user, blend_id, "configure" if granted.configure else "vote")
    exclusions.remove(db, blend, _me(db, blend, granted), exclusion_id, configure=granted.configure)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- suggestions --------------------------------------------------------------------------------------------------------


def _suggestions_out(
    db: Session, user: User, blend: Blend, granted: Access, rows: Iterable[BlendSuggestion]
) -> tuple[list[dict[str, Any]], int]:
    """Suggestions as the person sees them, and how many they can't see."""
    given = list(rows)
    member = _me(db, blend, granted)
    people = naming.people(db, blend, user)
    found = items.resolve(
        db, user, blend, [items.EntryRow.of(row, stored=row) for row in given], people=people
    )
    replaced = recordings.known(db, blend, [row.replaces_key for row in given if row.replaces_key])
    originals = {
        item.key: item.out()
        for item in items.resolve(db, user, blend, [items.EntryRow.of(r) for r in replaced.values()], people=people).items
    }  # fmt: skip
    ballots = {
        b["key"]: b
        for b in feedback.ballots(db, blend, member, people, [item.row.key for item in found.items])
    }
    voted = suggestions.by_vote(blend)
    may_vote = feedback.rule_out(db, blend, member)["can_approve"]
    out = []
    for item in found.items:
        row: BlendSuggestion = item.data["stored"]
        is_open = row.status == "pending"
        decides = may_vote if voted else granted.approve
        out.append({
            "id": str(row.id),
            "kind": row.kind,
            "status": row.status,
            "item": item.out(),
            "replaces": originals.get(row.replaces_key or ""),
            "note": row.note,
            "by": naming.attribution(people, row.member_id, hide_name=row.hide_name),
            "created_at": utc_iso(row.created_at),
            "closes_at": utc_iso(row.closes_at) if is_open else None,
            "decided_at": utc_iso(row.decided_at),
            # a rejection never says who; an approval by vote has nobody
            "decided_by": naming.attribution(people, row.decided_by_member_id) if row.status == "approved" else None,
            "by_vote": row.status in ("approved", "rejected") and row.decided_by_member_id is None,
            "votes": ballots[item.row.key],
            "can_decide": is_open and decides,
            "can_withdraw": is_open and row.member_id == member.id,
        })  # fmt: skip
    return out, found.hidden


def _suggestion_out(
    db: Session, user: User, blend: Blend, granted: Access, row: BlendSuggestion
) -> dict[str, Any]:
    shown, _ = _suggestions_out(db, user, blend, granted, [row])
    if not shown:
        raise NotFound("This suggestion doesn't exist.")
    return shown[0]


@router.get("/{blend_id}/suggestions")
def list_suggestions(
    blend_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    show: Annotated[Literal["open", "decided", "all"], Query(alias="status")] = "open",
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> dict[str, Any]:
    """Suggestions, the newest first: open ones, decided ones (approved, rejected, expired, withdrawn) or all."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    query = select(BlendSuggestion).where(BlendSuggestion.blend_id == blend.id)
    if show == "open":
        query = query.where(BlendSuggestion.status == "pending")
    elif show == "decided":
        query = query.where(BlendSuggestion.status != "pending")
    if (after := time_cursor(cursor)) is not None:
        query = query.where(tuple_(BlendSuggestion.created_at, BlendSuggestion.id) < after)
    rows = list(
        db.scalars(query.order_by(BlendSuggestion.created_at.desc(), BlendSuggestion.id.desc()).limit(limit))
    )
    shown, hidden = _suggestions_out(db, user, blend, granted, rows)
    return {
        "items": shown,
        "hidden": hidden,
        "by_vote": suggestions.by_vote(blend),
        "next_cursor": next_time_cursor(rows, limit),
    }


@router.post("/{blend_id}/suggestions", status_code=status.HTTP_201_CREATED)
def suggest(
    blend_id: uuid.UUID, body: SuggestionIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Suggest a track of the library, or music this Blend discovered; with ``replaces_key`` as another version of a track
    of the playlist. Where suggestions are voted on, it counts as your vote for it."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "suggest", lock=True)
    what = recordings.find(db, user, blend, body.recording_key, library=True)
    if body.replaces_key is not None:
        recordings.find(db, user, blend, body.replaces_key)
    row = suggestions.suggest(db, blend, _me(db, blend, granted), what, replaces=body.replaces_key, note=body.note,
                              hide_name=body.hide_name)  # fmt: skip
    return _suggestion_out(db, user, blend, granted, row)


def _decide(
    db: Session, user: User, blend_id: uuid.UUID, suggestion_id: uuid.UUID, body: DecisionIn | None, *, approve: bool
) -> dict[str, Any]:  # fmt: skip
    blend, granted = access.get_blend(db, user, blend_id, "view", lock=True)
    voted = suggestions.by_vote(blend)
    blend, granted = access.get_blend(db, user, blend_id, "vote" if voted else "approve")
    row = suggestions.get(db, blend, suggestion_id)
    _suggestion_out(db, user, blend, granted, row)  # not for music they may not see
    member = _me(db, blend, granted)
    if voted:
        if row.status != "pending":
            raise Conflict("This suggestion is decided already.", details={"status": row.status})
        feedback.give(db, blend, member, recordings.Recording.of(row), "approval", "approve" if approve else "reject",
                      anonymous=body is not None and body.anonymous)  # fmt: skip
    elif approve:
        suggestions.approve(db, blend, row, member)
    else:
        suggestions.reject(db, blend, row, member)
    return _suggestion_out(db, user, blend, granted, row)


@router.post("/{blend_id}/suggestions/{suggestion_id}/approve")
def approve_suggestion(
    blend_id: uuid.UUID, suggestion_id: uuid.UUID, db: DB, user: BlendUser, limiter: Limiter,
    body: DecisionIn | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Approve a suggestion: at once for people with ``approve``, or as your vote where suggestions are voted on."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    return _decide(db, user, blend_id, suggestion_id, body, approve=True)


@router.post("/{blend_id}/suggestions/{suggestion_id}/reject")
def reject_suggestion(
    blend_id: uuid.UUID, suggestion_id: uuid.UUID, db: DB, user: BlendUser, limiter: Limiter,
    body: DecisionIn | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Turn a suggestion down, or vote against it. Nobody is told who did."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    return _decide(db, user, blend_id, suggestion_id, body, approve=False)


@router.post("/{blend_id}/suggestions/{suggestion_id}/withdraw")
def withdraw_suggestion(
    blend_id: uuid.UUID, suggestion_id: uuid.UUID, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Take your own suggestion back while it's open."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "suggest", lock=True)
    row = suggestions.get(db, blend, suggestion_id)
    _suggestion_out(db, user, blend, granted, row)
    suggestions.withdraw(db, row, _me(db, blend, granted))
    return _suggestion_out(db, user, blend, granted, row)


# --- added and pinned tracks ---------------------------------------------------------------------------------------------


def _curated_out(db: Session, user: User, blend: Blend, granted: Access) -> dict[str, Any]:
    rows = curation.stored(db, blend)
    people = naming.people(db, blend, user)
    found = items.resolve(
        db, user, blend, [items.EntryRow.of(row, stored=row) for row in rows], people=people
    )
    playing = {entry.recording_key for entry in generate.current(db, blend)}
    out: dict[str, list[dict[str, Any]]] = {"added": [], "pinned": []}
    for item in found.items:
        row = item.data["stored"]
        out[row.kind].append({
            **item.out(),
            "note": row.note,
            "by": naming.attribution(people, row.member_id, hide_name=row.hide_name),
            "suggested": row.suggested,
            "hide_name": row.hide_name if row.member_id == granted.member_id else None,
            "in_playlist": row.recording_key in playing,
        })  # fmt: skip
    return {"version": blend.curation_version, **out, "hidden": found.hidden, "can_curate": granted.curate}


@router.get("/{blend_id}/curated")
def curated(blend_id: uuid.UUID, db: DB, user: BlendUser) -> dict[str, Any]:
    """The tracks people added, in order, and the pinned ones. ``in_playlist`` false: a veto or a rule keeps it out at the
    moment."""
    blend, granted = access.get_blend(db, user, blend_id, "view")
    return _curated_out(db, user, blend, granted)


@router.post("/{blend_id}/curated", status_code=status.HTTP_201_CREATED)
def add_curated(
    blend_id: uuid.UUID, body: CuratedIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Add tracks of the library, or music this Blend discovered, to the playlist at once. ``skipped``: the ones that
    can't come in, each with the reason."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "curate", lock=True)
    found = [
        recordings.find(db, user, blend, key, library=True) for key in dict.fromkeys(body.recording_keys)
    ]
    _, skipped = curation.add(db, blend, _me(db, blend, granted), found, position=body.position, note=body.note,
                              hide_name=body.hide_name)  # fmt: skip
    return {
        **_curated_out(db, user, blend, granted),
        "skipped": [{"key": row.key, "reason": row.reason} for row in skipped],
    }


@router.patch("/{blend_id}/curated")
def reorder_curated(
    blend_id: uuid.UUID, body: OrderIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Put the added tracks into a new order: every key you see, once. 409 with ``details.current_version`` when somebody
    changed them since you loaded them."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "curate", lock=True)
    curation.reorder(db, blend, user, body.order, expected_version=body.expected_version)
    return _curated_out(db, user, blend, granted)


@router.patch("/{blend_id}/curated/{key}")
def change_curated(
    blend_id: uuid.UUID, key: str, body: CuratedUpdate, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Change the note of an added track, or (only who added it) whether their name is shown."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "curate", lock=True)
    recordings.find(db, user, blend, key)
    curation.update(db, blend, _me(db, blend, granted), key, fields=body.model_dump(exclude_unset=True))
    return _curated_out(db, user, blend, granted)


@router.delete("/{blend_id}/curated/{key}")
def remove_curated(
    blend_id: uuid.UUID, key: str, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Take a track out of the playlist: an added one for good, a generated one out of the current playlist."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "curate", lock=True)
    recordings.find(db, user, blend, key)
    curation.remove(db, blend, key)
    return _curated_out(db, user, blend, granted)


@router.put("/{blend_id}/pins/{key}")
def pin(
    blend_id: uuid.UUID, key: str, db: DB, user: BlendUser, limiter: Limiter, body: PinIn | None = None
) -> dict[str, Any]:
    """Keep a generated track in every following playlist."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "curate", lock=True)
    recordings.find(db, user, blend, key)
    curation.pin(db, blend, _me(db, blend, granted), key, hide_name=body is not None and body.hide_name)
    return _curated_out(db, user, blend, granted)


@router.delete("/{blend_id}/pins/{key}")
def unpin(blend_id: uuid.UUID, key: str, db: DB, user: BlendUser, limiter: Limiter) -> dict[str, Any]:
    """Let a pinned track go: the next playlist may be without it."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "curate", lock=True)
    recordings.find(db, user, blend, key)
    curation.unpin(db, blend, key)
    return _curated_out(db, user, blend, granted)


# --- notes ------------------------------------------------------------------------------------------------------------------


def _notes_out(db: Session, user: User, blend: Blend, keys: Iterable[str]) -> dict[str, Any]:
    known = recordings.known(db, blend, list(dict.fromkeys(keys)))
    visible = recordings.visible_keys(db, user, blend, known.values())
    people = naming.people(db, blend, user)
    by_key: dict[str, list[dict[str, Any]]] = {}
    for row in db.scalars(
        select(BlendNote)
        .where(BlendNote.blend_id == blend.id, BlendNote.recording_key.in_(visible))
        .order_by(BlendNote.created_at, BlendNote.id)
    ):
        by = naming.attribution(people, row.member_id)
        by_key.setdefault(row.recording_key, []).append(
            {
                "text": row.text,
                "by": by,
                "yours": bool(by and by["you"]),
                "created_at": utc_iso(row.created_at),
            }
        )
    return {"items": [{"key": key, "notes": found} for key, found in by_key.items()]}


@router.get("/{blend_id}/notes")
def notes(
    blend_id: uuid.UUID,
    db: DB,
    user: BlendUser,
    keys: Annotated[list[str] | None, Query(max_length=200)] = None,
) -> dict[str, Any]:
    """What people wrote beside recordings: those of ``keys`` (at most 200), or of the playlist."""
    blend, _ = access.get_blend(db, user, blend_id, "view")
    if keys is None:
        keys = [entry.recording_key for entry in generate.current(db, blend)]
    return _notes_out(db, user, blend, keys)


@router.put("/{blend_id}/notes/{key}")
def write_note(
    blend_id: uuid.UUID, key: str, body: NoteIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Write your note beside a recording (one per person and recording; everyone in the Blend can read it)."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "suggest", lock=True)
    recordings.find(db, user, blend, key)
    curation.note(db, blend, _me(db, blend, granted), key, body.text)
    return _notes_out(db, user, blend, [key])


@router.delete("/{blend_id}/notes/{key}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(blend_id: uuid.UUID, key: str, db: DB, user: BlendUser, limiter: Limiter) -> Response:
    """Delete your note beside a recording."""
    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, granted = access.get_blend(db, user, blend_id, "view", lock=True)
    curation.note(db, blend, _me(db, blend, granted), recordings.check_key(key), None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- an ordinary playlist out of it --------------------------------------------------------------------------------------


@router.post("/{blend_id}/playlists", status_code=status.HTTP_201_CREATED)
def create_playlist(
    blend_id: uuid.UUID, body: PlaylistIn, db: DB, user: BlendUser, limiter: Limiter
) -> dict[str, Any]:
    """Make an ordinary playlist of yours from the tracks of this one that you can play, shared with the participants you
    choose. It doesn't change with the Blend."""
    from sonara.services import playlists

    refuse_demo(user)
    limit_feedback(limiter, user)
    blend, _ = access.get_blend(db, user, blend_id, "view")
    if not user.has_permission("playlists.create"):
        raise Forbidden("Your account can't create playlists.")
    people = naming.people(db, blend, user)
    shared: list[uuid.UUID] = []
    for member_id in dict.fromkeys(body.share_with):
        person = people.present.get(member_id)
        member = db.get(BlendMember, member_id) if person is not None else None
        if (
            person is None
            or member is None
            or member.user_id is None
            or (person.listed is None and not person.you)
        ):
            raise ValidationFailed(
                {"share_with": ["choose participants with an account whose name you can see"]}
            )
        if not person.you:
            shared.append(member.user_id)
    found = items.resolve(db, user, blend, [items.EntryRow.of(e) for e in generate.current(db, blend)],
                          unavailable="skip", people=people)  # fmt: skip
    track_ids = list(dict.fromkeys(uuid.UUID(str(i.track.id)) for i in found.items if i.playable and i.track))
    if not track_ids:
        raise Conflict("There is no track in this playlist that you can play.")
    playlist = playlists.create_playlist(db, user, name=body.name, description=body.description)
    playlists.add_tracks(db, playlist, user, track_ids=track_ids)
    for user_id in shared:
        playlists.set_member(db, playlist, user, user_id, role=body.role)
    db.flush()
    return {
        "playlist_id": str(playlist.id),
        "name": playlist.name,
        "tracks": len(track_ids),
        "left_out": found.hidden + found.skipped,
        "shared_with": len(shared),
    }
