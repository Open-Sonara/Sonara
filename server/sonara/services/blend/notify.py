"""Blend notifications (category ``blend``, decisions §13): the category's rules for ``notifications.notify``
(``notifications.CATEGORY_HOOKS``), the texts, the sender, and what is told when.

A notification's ``data`` is ``{"event": kind, "blend_id": id, …}`` with ids, codes, counts and days only (never ``kind``:
the website routes that to Sonara Flow). ``event`` is one of ``registry.NOTIFICATION_KINDS``, or ``digest``.

Whether someone gets one (:func:`wanted`): Blend is on, they're in the Blend (an invitation: they accept invitations),
they didn't mute this Blend, and the kind is on for this Blend or, when nothing was chosen there, in their
preferences. ``blend_members.notify`` is ``{"muted": bool, "kinds": {kind: bool}}``; a kind left out follows the
preferences. Being handed a Blend is always said, also in a muted one.

**Texts** are written for one reader at a time (:class:`_Reader`): participants are named as ``naming`` allows, and
somebody who may not see a recording isn't told about it at all. Titles never say anything about anyone's taste. A
notification that names a participant keeps their ``member_id``, so :func:`unname` can write it again when they leave
or no longer want their name shown. Who left a Blend has no notifications about it (``service.forget_notifications``).

**Once.** :func:`send` claims ``(kind, subject, period)`` in the Blend's ledger (``notice:<kind>``), so a job that runs
twice or two workflows of two participants tell people once.

**Batches.** Unread notifications of one kind and Blend merge (``group_key``). Where the server makes digests (setting
``digest_frequency``) and the person gets one, what :data:`DIGEST_KINDS` names is held in the ledger row (``held``:
member ids) and told by the step ``notify.digests``: one notification per Blend, a day or a week after the first of it
was held. Quiet hours hold what leaves Sonara (webhooks); Sonara itself shows it at once (``notify.quiet`` sends it).
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.text import plain_text
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendDiscovery,
    BlendEntry,
    BlendInvitation,
    BlendLedgerEntry,
    BlendMember,
    BlendSuggestion,
    Notification,
    User,
)
from sonara.services import notifications
from sonara.services.blend import (
    access,
    config,
    events,
    items,
    jobs,
    ledger,
    naming,
    preferences,
    registry,
    signals,
    tick,
)

CATEGORY = "blend"
DIGEST = "digest"  # ``data.event`` of a digest
# the digest's lines, in this order: (kind, one, many)
LINES: tuple[tuple[str, str, str], ...] = (
    ("suggestion", "suggestion", "suggestions"),
    ("vote_result", "voting result", "voting results"),
    ("shared_favorite", "new shared favorite", "new shared favorites"),
    ("discoveries", "batch of discoveries", "batches of discoveries"),
    ("available", "track that can be played now", "tracks that can be played now"),
    ("refreshed", "new playlist", "new playlists"),
    ("member_joined", "new participant", "new participants"),
    ("compatibility", "compatibility milestone", "compatibility milestones"),
    ("recap", "Blend Rewind", "Blend Rewinds"),
)
# what a digest may hold back: exactly what it counts. Invitations, messages, endings, problems and ownership are told
# at once.
DIGEST_KINDS: frozenset[str] = frozenset(kind for kind, _, _ in LINES)
PERIODS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
SLACK = timedelta(minutes=10)  # the step runs hourly: don't make a day 25 hours long for a few minutes
ENDING_SOON = timedelta(days=3)
KEEP_NOTICES = timedelta(days=400)  # ledger rows of notifications (nothing recurs after that)
_NOTICE = "notice:"

__all__ = [
    "CATEGORY",
    "DIGEST_KINDS",
    "choices",
    "choose",
    "defer_outbound",
    "digest_choice",
    "kinds_for",
    "send",
    "summarizes",
    "unname",
    "wanted",
]


# --- the category's rules (notifications.CATEGORY_HOOKS) ------------------------------------------------------------


def _uuid(value: Any) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def wanted(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether the person gets this notification (see the module)."""
    data = data or {}
    kind = str(data.get("event") or "")
    if kind not in registry.NOTIFICATION_KINDS or not config.enabled(db):
        return False
    prefs = preferences.get(db, user_id)
    default = bool(getattr(prefs.notify, kind))
    if kind == "invitation":
        return default and prefs.allow_invites
    blend_id = _uuid(data.get("blend_id"))
    if blend_id is None:
        return False
    member = db.scalar(
        select(BlendMember).where(
            BlendMember.blend_id == blend_id, BlendMember.user_id == user_id, BlendMember.status == "active"
        )
    )
    if member is None:
        return False
    if kind == "ownership":
        return default
    chosen = member.notify or {}
    if chosen.get("muted") is True:
        return False
    own = (chosen.get("kinds") or {}).get(kind)
    return own if isinstance(own, bool) else default


def summarizes(data: dict[str, Any] | None) -> bool:
    """Whether the Blend digest counts it (only then may it wait for the digest)."""
    return str((data or {}).get("event") or "") in DIGEST_KINDS


def defer_outbound(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether webhooks wait: during the person's Blend quiet hours. Sonara itself shows it at once."""
    return preferences.in_quiet_hours(db, user_id)


# --- one reader at a time -------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Text:
    """One person's notification. ``data``: ids, codes, counts and days besides ``event`` and ``blend_id``;
    ``member_id`` only when the text names that participant, so it can be taken back (:func:`unname`)."""

    title: str
    body: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)


class _Reader:
    """The person a notification is written for: what they may be told about people and recordings."""

    def __init__(self, db: Session, blend: Blend, user: User) -> None:
        self.db, self.blend, self.user = db, blend, user

    @cached_property
    def people(self) -> naming.People:
        return naming.people(self.db, self.blend, self.user)

    @cached_property
    def member(self) -> BlendMember | None:
        return access.member_of(self.db, self.blend.id, self.user)

    def who(self, member_id: uuid.UUID | None, *, hide_name: bool = False) -> tuple[str, dict[str, Any]]:
        """Who did something, to start a sentence with, and the ``member_id`` to keep when they're named."""
        found = naming.attribution(self.people, member_id, hide_name=hide_name)
        if found is None:
            return naming.A_PARTICIPANT.capitalize(), {}
        named = {} if found["you"] or found["member_id"] is None else {"member_id": found["member_id"]}
        return str(found["name"]), named

    def recording(self, row: items.EntryRow | None) -> str | None:
        """``“Title” by Artist`` (None: they may not see it, so they aren't told)."""
        if row is None:
            return None
        with jobs.as_person(self.db, self.user):
            item = items.resolve_one(self.db, self.user, self.blend, row, people=self.people)
        if item is None:
            return None
        if item.track is not None:
            title: str | None = item.track.title
            artist: str | None = ", ".join(a.name for a in item.track.artists)
        else:
            reference = item.reference or {}
            title, artist = reference.get("title"), reference.get("artist")
        if not title:
            return None
        return f"“{title}” by {artist}" if artist else f"“{title}”"


Writer = Callable[[_Reader, Mapping[str, Any]], _Text | None]
_writers: dict[str, Writer] = {}


def _writes(kind: str) -> Callable[[Writer], Writer]:
    def keep(fn: Writer) -> Writer:
        _writers[kind] = fn
        return fn

    return keep


def _count(n: int, one: str, many: str) -> str:
    return f"1 {one}" if n == 1 else f"{n} {many}"


def _plain(stored: BlendDiscovery | BlendSuggestion | BlendEntry) -> items.EntryRow:
    """A stored recording without its reason (the text says what it is about)."""
    return replace(items.EntryRow.of(stored), reason=None)


def _row(reader: _Reader, data: Mapping[str, Any]) -> items.EntryRow | None:
    """The recording ``data`` is about, with the title and artist the Blend keeps for outside recordings."""
    key = data.get("recording_key")
    if not key:
        return None
    db, blend = reader.db, reader.blend
    stored: BlendDiscovery | BlendSuggestion | BlendEntry | None = db.scalar(
        select(BlendDiscovery).where(BlendDiscovery.blend_id == blend.id, BlendDiscovery.recording_key == key)
    )
    if stored is None:
        stored = db.scalar(
            select(BlendSuggestion)
            .where(BlendSuggestion.blend_id == blend.id, BlendSuggestion.recording_key == key)
            .order_by(BlendSuggestion.created_at.desc())
            .limit(1)
        )
    if stored is None and blend.current_snapshot_id is not None:
        stored = db.scalar(
            select(BlendEntry)
            .where(BlendEntry.snapshot_id == blend.current_snapshot_id, BlendEntry.recording_key == key)
            .limit(1)
        )
    return _plain(stored) if stored is not None else items.EntryRow(key=str(key))


def _of_track(data: Mapping[str, Any]) -> dict[str, Any]:
    return {k: data[k] for k in ("recording_key", "track_id") if data.get(k) is not None}


# --- the texts ------------------------------------------------------------------------------------------------------


@_writes("invitation")
def _invitation(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    invitation = reader.db.get(BlendInvitation, _uuid(data.get("invitation_id")) or uuid.UUID(int=0))
    if invitation is None or invitation.invited_user_id != reader.user.id:
        return None
    name, named = reader.who(invitation.created_by_member_id)
    does = "invites you to listen along" if invitation.role == "viewer" else "invites you to blend your music"
    return _Text(
        f"Invitation to the Blend “{reader.blend.name}”",
        f"{name} {does}. Before you join, you see what would be shared and choose for yourself.",
        {"invitation_id": invitation.id, **named},
    )


@_writes("member_joined")
def _member_joined(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    person = reader.people.present.get(_uuid(data.get("member_id")) or uuid.UUID(int=0))
    if data.get("member_id") and (person is None or person.you):
        return None  # they left again
    name = person.listed if person is not None else None  # in the list of participants, as they chose
    there = _count(len(reader.people.present), "person is", "people are")
    return _Text(
        f"{name or 'Someone'} joined “{reader.blend.name}”",
        f"{there} in this Blend now.",
        {"member_id": person.member_id} if person is not None and name else {},
    )


@_writes("refreshed")
def _refreshed(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    tracks, fresh = int(data.get("tracks") or 0), int(data.get("new_tracks") or 0)
    body = _count(tracks, "track", "tracks") + (f", {fresh} of them new" if 0 < fresh < tracks else "") + "."
    return _Text(
        f"New playlist in “{reader.blend.name}”",
        body,
        {"snapshot_id": data.get("snapshot_id"), "tracks": tracks, "new_tracks": fresh},
    )


@_writes("discoveries")
def _discoveries(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    """Only what this person may see counts."""
    ids = [i for i in (_uuid(v) for v in data.get("discovery_ids") or ()) if i is not None]
    rows = reader.db.scalars(
        select(BlendDiscovery).where(BlendDiscovery.blend_id == reader.blend.id, BlendDiscovery.id.in_(ids))
    ).all()
    with jobs.as_person(reader.db, reader.user):
        found = items.resolve(
            reader.db, reader.user, reader.blend, [_plain(r) for r in rows], people=reader.people
        )
    n = len(found.items)
    if not n:
        return None
    return _Text(
        f"New discoveries for “{reader.blend.name}”",
        f"Sonara found {_count(n, 'recording', 'recordings')} that may suit all of you.",
        {"count": n},
    )


def _suggested(reader: _Reader, data: Mapping[str, Any]) -> tuple[BlendSuggestion, str] | None:
    """The suggestion and its recording's name (None: it's gone, or the reader may not see the recording)."""
    row = reader.db.get(BlendSuggestion, _uuid(data.get("suggestion_id")) or uuid.UUID(int=0))
    if row is None or row.blend_id != reader.blend.id:
        return None
    what = reader.recording(_plain(row))
    return (row, what) if what is not None else None


@_writes("suggestion")
def _suggestion(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    found = _suggested(reader, data)
    if found is None:
        return None
    row, what = found
    name, named = reader.who(row.member_id, hide_name=row.hide_name)
    does = "suggests another version" if row.kind == "version" else "suggests"
    return _Text(
        f"New suggestion in “{reader.blend.name}”",
        f"{name} {does}: {what}.",
        {"suggestion_id": row.id, **named},
    )


_DECIDED = {"approved": "was approved", "rejected": "was declined", "expired": "wasn't decided on in time"}


@_writes("vote_result")
def _vote_result(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    found, result = _suggested(reader, data), str(data.get("result"))
    if found is None or result not in _DECIDED:
        return None
    row, what = found
    by_vote = bool(data.get("by_vote")) and result != "expired"
    yours = reader.member is not None and row.member_id == reader.member.id
    if not yours and not by_vote:
        return None  # one person decided: that is between them and whoever suggested it
    title = f"Your suggestion {_DECIDED[result]}" if yours else "Voting result"
    return _Text(
        f"{title} in “{reader.blend.name}”",
        f"{what} {_DECIDED[result]}{' by vote' if by_vote else ''}.",
        {"suggestion_id": row.id, "result": result, "by_vote": by_vote},
    )


@_writes("shared_favorite")
def _shared_favorite(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    what = reader.recording(_row(reader, data))
    if what is None:
        return None
    return _Text(
        f"New shared favorite in “{reader.blend.name}”",
        f"Everyone who votes here likes {what}.",
        _of_track(data),
    )


@_writes("compatibility")
def _compatibility(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    reached = int(data.get("threshold") or 0)
    return _Text(
        f"“{reader.blend.name}” reached a milestone",
        f"The Blend's musical compatibility reached {reached} out of 100 for the first time.",
        {"threshold": reached},
    )


@_writes("recap")
def _recap(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    kind, period = str(data.get("kind") or ""), str(data.get("period_key") or "")
    about = "everything since the Blend started"
    if kind == "month":
        try:
            about = datetime.strptime(period, "%Y-%m").strftime("%B %Y")
        except ValueError:
            about = period
    elif kind == "year":
        about = period
    return _Text(
        f"Blend Rewind for “{reader.blend.name}” is ready",
        f"It's about {about}.",
        {"recap_id": data.get("recap_id"), "recap_kind": kind, "period_key": period},
    )


@_writes("available")
def _available(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    what = reader.recording(_row(reader, data))
    if what is None:
        return None
    return _Text(
        f"Now in the library, for “{reader.blend.name}”", f"{what} can be played now.", _of_track(data)
    )


@_writes("expiring")
def _expiring(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    if reader.blend.expires_at is None:
        return None
    day = reader.blend.expires_at.astimezone(ZoneInfo(reader.blend.timezone)).date()
    own = reader.member is not None and reader.member.role == "owner"
    more = "You can choose another date in its settings." if own else "Its owner can choose another date."
    return _Text(
        f"“{reader.blend.name}” ends soon",
        f"It ends on {day.day} {day.strftime('%B %Y')}. After that its playlist isn't renewed anymore. {more}",
        {"day": day},
    )


@_writes("problem")
def _problem(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    code = str(data.get("code") or "")
    hint = registry.FAILURE_HINTS.get(code, registry.FAILURE_HINTS["generation_failed"])
    last = " The last one stays." if reader.blend.current_snapshot_id else ""
    return _Text(
        f"No new playlist for “{reader.blend.name}”", f"It couldn't be made.{last} {hint}", {"code": code}
    )


@_writes("ownership")
def _ownership(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    gone = data.get("reason") == "account"
    why = "The owner's account is gone, so it went to you." if gone else "The previous owner handed it over."
    return _Text(
        f"“{reader.blend.name}” is yours now",
        f"{why} You decide about its rules, its people and whether it goes on.",
    )


@_writes("message")
def _message(reader: _Reader, data: Mapping[str, Any]) -> _Text | None:
    """What a participant's workflow says (``text``), from them when they let others see their name."""
    text = plain_text(str(data.get("text") or ""), 1000)
    if not text:
        return None
    about: dict[str, Any] = {}
    if data.get("recording_key"):
        what = reader.recording(_row(reader, data))
        if what is None:
            return None  # it's about a recording they may not see
        text, about = f"{text} {what}", _of_track(data)
    name, named = reader.who(_uuid(data.get("sender_id")))
    if named:
        whose = f"{name}'" if name.endswith("s") else f"{name}'s"
    else:
        whose = "your" if name == "You" else "a participant's"
    return _Text(f"“{reader.blend.name}”: from {whose} workflow", text, {**about, **named})


assert set(_writers) == set(registry.NOTIFICATION_KINDS)


def _write(reader: _Reader, kind: str, data: Mapping[str, Any]) -> tuple[_Text, dict[str, Any]] | None:
    """The text and what goes into the notification's ``data``."""
    text = _writers[kind](reader, data)
    if text is None:
        return None
    facts = events.clean({k: v for k, v in text.data.items() if v is not None})
    return text, {**facts, "event": kind, "blend_id": str(reader.blend.id)}


# --- sending --------------------------------------------------------------------------------------------------------


def _group(kind: str, blend_id: uuid.UUID) -> str:
    return f"blend:{'invite' if kind == 'invitation' else kind}:{blend_id}"


def send(
    db: Session,
    blend: Blend,
    kind: str,
    *,
    to: list[uuid.UUID] | None = None,
    subject: str = "",
    period: str = "",
    actor_id: uuid.UUID | None = None,
    data: dict[str, Any] | None = None,
) -> int:
    """Notify people about ``kind`` once per (kind, subject, period), each in their own words (names and tracks as
    they may see them). ``to``: accounts (default: everyone in the Blend but ``actor_id``). Returns how many were
    reached, people who get it with their next digest included.

    ``data`` holds the facts the kind's text is written from (ids, codes, counts; a message's ``text``). It isn't what the
    notification carries: that depends on who reads it. Someone who may not see the recording it's about isn't told."""
    if kind not in _writers:
        raise ValueError(f"unknown Blend notification {kind!r}")
    if not ledger.once(db, blend.id, f"{_NOTICE}{kind}", subject, period):
        return 0
    told = [u for u in access.user_ids(db, blend.id) if u != actor_id] if to is None else to
    reached = 0
    held: list[str] = []
    for user_id in dict.fromkeys(told):
        user = db.get(User, user_id)
        if user is None or not user.is_active:
            continue
        if not wanted(db, user_id, {"event": kind, "blend_id": blend.id}):
            continue
        reader = _Reader(db, blend, user)
        written = _write(reader, kind, data or {})
        if written is None:
            continue
        if kind in DIGEST_KINDS and notifications.frequency(db, user_id, CATEGORY) != "instant":
            if reader.member is not None and CATEGORY not in notifications.muted(db, user_id):
                held.append(str(reader.member.id))
                reached += 1
            continue
        text, payload = written
        row = notifications.notify(
            db, user_id, CATEGORY, text.title, text.body, data=payload, group_key=_group(kind, blend.id)
        )
        reached += row is not None
    if held:
        db.execute(
            update(BlendLedgerEntry)
            .where(
                BlendLedgerEntry.blend_id == blend.id,
                BlendLedgerEntry.kind == f"{_NOTICE}{kind}",
                BlendLedgerEntry.subject_key == str(subject),
                BlendLedgerEntry.period_key == str(period),
            )
            .values(data={"held": held})
            .execution_options(synchronize_session=False)
        )
    return reached


def unname(db: Session, blend: Blend, member_id: uuid.UUID) -> int:
    """Write the notifications that name this participant again, as their readers may see it now (they left, or no
    longer want their name shown); one that can't be written anymore is deleted. Returns how many named them."""
    rows = db.scalars(
        select(Notification)
        .where(
            Notification.category == CATEGORY,
            Notification.data["blend_id"].astext == str(blend.id),
            Notification.data["member_id"].astext == str(member_id),
        )
        .with_for_update()
    ).all()
    for row in rows:
        user = db.get(User, row.user_id)
        kind = str((row.data or {}).get("event") or "")
        written = None
        if user is not None and kind in _writers and kind != "message":  # a message's words aren't kept apart
            written = _write(_Reader(db, blend, user), kind, row.data or {})
        if written is None:
            db.delete(row)
            continue
        text, payload = written
        waiting = {k: v for k, v in (row.data or {}).items() if k == notifications.OUTBOUND}
        row.title, row.body, row.data = text.title[:200], text.body[:2000], {**payload, **waiting}
    db.flush()
    return len(rows)


# --- what is told when ----------------------------------------------------------------------------------------------


def _user_of(db: Session, member_id: uuid.UUID | None) -> uuid.UUID | None:
    if member_id is None:
        return None
    return db.scalar(select(BlendMember.user_id).where(BlendMember.id == member_id))


def _others(db: Session, blend: Blend, *but: uuid.UUID | None) -> list[uuid.UUID]:
    return [u for u in access.user_ids(db, blend.id) if u not in but]


@signals.on("invited", order=600)
def _on_invited(db: Session, blend: Blend, data: signals.Invited) -> None:
    send(db, blend, "invitation", to=[data.user_id], subject=str(data.invitation_id),
         data={"invitation_id": data.invitation_id})  # fmt: skip


@signals.on("invitation_closed", order=600)
def _on_invitation_closed(db: Session, blend: Blend, data: signals.InvitationClosed) -> None:
    """An invitation that is settled needs nobody's attention; one taken back leaves nothing behind."""
    db.execute(
        delete(Notification)
        .where(
            Notification.user_id == data.user_id,
            Notification.category == CATEGORY,
            Notification.data["blend_id"].astext == str(blend.id),
            Notification.data["event"].astext == "invitation",
        )
        .execution_options(synchronize_session=False)
    )


@signals.on("member_joined", order=600)
def _on_joined(db: Session, blend: Blend, data: signals.MemberJoined) -> None:
    send(db, blend, "member_joined", to=_others(db, blend, data.actor_id, _user_of(db, data.member_id)),
         subject=str(data.member_id), data={"member_id": data.member_id})  # fmt: skip


@signals.on("member_left", "member_removed", order=600)
def _on_left(db: Session, blend: Blend, data: signals.MemberLeft) -> None:
    unname(db, blend, data.member_id)


@signals.on("consent_changed", order=600)
def _on_consent(db: Session, blend: Blend, data: signals.ConsentChanged) -> None:
    member = db.get(BlendMember, data.member_id)
    if member is None or member.anonymous or not config.Sharing.read(member.sharing).on("attribution"):
        unname(db, blend, data.member_id)


@signals.on("generated", order=600)
def _on_generated(db: Session, blend: Blend, data: signals.Generated) -> None:
    send(db, blend, "refreshed", subject=str(data.snapshot_id), actor_id=data.actor_id,
         data={"snapshot_id": data.snapshot_id, "tracks": data.tracks, "new_tracks": data.new_tracks})  # fmt: skip


@signals.on("generation_failed", order=600)
def _on_failed(db: Session, blend: Blend, data: signals.GenerationFailed) -> None:
    """Once per cause (``first``), to the people who can do something about it."""
    if not data.first:
        return
    runs = [m.user_id for m in access.members(db, blend.id, guests=False)
            if m.role in ("owner", "administrator") and m.user_id is not None]  # fmt: skip
    send(db, blend, "problem", to=runs, subject=data.code[:120],
         period=data.job_id.hex if data.job_id else _moment(), data={"code": data.code})  # fmt: skip


def _moment() -> str:
    """A period of its own, for what may happen again."""
    return utcnow().strftime("%Y-%m-%dT%H:%M:%S.%f")


@signals.on("suggested", order=600)
def _on_suggested(db: Session, blend: Blend, data: signals.Suggested) -> None:
    send(db, blend, "suggestion", to=_others(db, blend, data.actor_id, _user_of(db, data.member_id)),
         subject=str(data.suggestion_id), data={"suggestion_id": data.suggestion_id})  # fmt: skip


@signals.on("approved", "rejected", order=600)
def _on_decided(db: Session, blend: Blend, data: signals.Approved) -> None:
    """Whoever suggested it hears how it went; a vote's result everyone does."""
    result = "approved"
    if isinstance(data, signals.Rejected):
        result = "expired" if data.expired else "rejected"
    proposer = _user_of(db, data.member_id)
    everyone = data.by_vote and result != "expired"
    to = access.user_ids(db, blend.id) if everyone else [proposer] if proposer is not None else []
    send(db, blend, "vote_result", to=[u for u in to if u != data.actor_id], subject=str(data.suggestion_id),
         data={"suggestion_id": data.suggestion_id, "result": result, "by_vote": data.by_vote})  # fmt: skip


@signals.on("shared_favorite", order=600)
def _on_shared_favorite(db: Session, blend: Blend, data: signals.SharedFavorite) -> None:
    send(db, blend, "shared_favorite", subject=data.recording_key,
         data={"recording_key": data.recording_key, "track_id": data.track_id})  # fmt: skip


@signals.on("discovery_created", order=600)
def _on_discoveries(db: Session, blend: Blend, data: signals.DiscoveryCreated) -> None:
    if data.discovery_ids:
        send(db, blend, "discoveries", subject=str(min(data.discovery_ids)),
             data={"discovery_ids": data.discovery_ids})  # fmt: skip


@signals.on("compatibility_reached", order=600)
def _on_compatibility(db: Session, blend: Blend, data: signals.CompatibilityReached) -> None:
    send(db, blend, "compatibility", subject=str(data.threshold), data={"threshold": data.threshold})


@signals.on("track_available", order=600)
def _on_available(db: Session, blend: Blend, data: signals.TrackAvailable) -> None:
    send(db, blend, "available", subject=data.recording_key,
         data={"recording_key": data.recording_key, "track_id": data.track_id})  # fmt: skip


@signals.on("recap_ready", order=600)
def _on_recap(db: Session, blend: Blend, data: signals.RecapReady) -> None:
    send(db, blend, "recap", subject=data.kind, period=data.period_key,
         data={"recap_id": data.recap_id, "kind": data.kind, "period_key": data.period_key})  # fmt: skip


@signals.on("owner_changed", order=600)
def _on_owner(db: Session, blend: Blend, data: signals.OwnerChanged) -> None:
    owner = _user_of(db, data.member_id)
    if owner is not None:
        send(db, blend, "ownership", to=[owner], subject=str(data.member_id), period=_moment(),
             data={"reason": data.reason})  # fmt: skip


# --- later: ending soon, digests, quiet hours -----------------------------------------------------------------------


@tick.step("notify.expiring", every=timedelta(hours=1), order=290)
def _ending(db: Session, now: datetime) -> int:
    """Say that a Blend ends in a few days (a short one: in the last quarter of its time), once per end date."""
    rows = db.scalars(
        select(Blend)
        .where(
            Blend.status.in_(access.OPEN_STATUSES),
            Blend.expires_at > now,
            Blend.expires_at <= now + ENDING_SOON,
        )
        .order_by(Blend.expires_at, Blend.id)
        .limit(tick.PER_STEP)
    ).all()
    told = 0
    for blend in rows:
        end = blend.expires_at
        if end is None or end - now > min(ENDING_SOON, (end - blend.created_at) / 4):
            continue
        told += send(db, blend, "expiring", subject=end.date().isoformat()) > 0
    return told


@tick.step("notify.digests", every=timedelta(hours=1), order=300)
def _digests(db: Session, now: datetime) -> int:
    """One notification per Blend and person with what was held since the last one, a day (or a week) after the first
    of it was. When someone gets notifications at once again, what was held is told with the next run."""
    rows = db.scalars(
        select(BlendLedgerEntry)
        .where(BlendLedgerEntry.kind.startswith(_NOTICE), BlendLedgerEntry.data.has_key("held"))
        .order_by(BlendLedgerEntry.created_at, BlendLedgerEntry.id)
        .with_for_update(skip_locked=True)
    ).all()
    waiting: dict[uuid.UUID, list[BlendLedgerEntry]] = {}
    for row in rows:
        for raw in row.data.get("held") or []:
            if (member_id := _uuid(raw)) is not None:
                waiting.setdefault(member_id, []).append(row)
    sent = 0
    for member_id, notices in waiting.items():
        if sent >= tick.PER_STEP:
            break
        told = _digest(db, member_id, notices, now)
        if told is None:
            continue  # its day (or week) isn't over
        sent += told
        for row in notices:
            left = [m for m in row.data.get("held") or [] if m != str(member_id)]
            row.data = {**row.data, "held": left} if left else {}
    db.flush()
    db.execute(
        delete(BlendLedgerEntry)
        .where(BlendLedgerEntry.kind.startswith(_NOTICE), BlendLedgerEntry.created_at < now - KEEP_NOTICES)
        .execution_options(synchronize_session=False)
    )
    return sent


def _digest(db: Session, member_id: uuid.UUID, notices: list[BlendLedgerEntry], now: datetime) -> bool | None:
    """Tell one participant what was held for them in one Blend: True (told), False (nobody to tell, or nothing they
    still want), None (not yet)."""
    member = db.get(BlendMember, member_id)
    blend = db.get(Blend, notices[0].blend_id)
    if blend is None or member is None or member.status != "active" or member.user_id is None:
        return False
    frequency = notifications.frequency(db, member.user_id, CATEGORY)
    if frequency in PERIODS and now - notices[0].created_at < PERIODS[frequency] - SLACK:
        return None
    counts: Counter[str] = Counter()
    for row in notices:
        kind = row.kind.removeprefix(_NOTICE)
        counts[kind] += wanted(db, member.user_id, {"event": kind, "blend_id": blend.id})
    lines = [_count(counts[kind], one, many) for kind, one, many in LINES if counts[kind]]
    if not lines:
        return False
    when = {"daily": " today", "weekly": " this week"}.get(frequency, "")
    row_ = notifications.notify(
        db, member.user_id, CATEGORY, f"“{blend.name}”{when}", " · ".join(lines),
        data={"event": DIGEST, "blend_id": str(blend.id), "frequency": frequency, "count": counts.total()},
        group_key=_group(DIGEST, blend.id), digest=True,
    )  # fmt: skip
    return row_ is not None


@tick.step("notify.quiet", order=310)
def _after_quiet_hours(db: Session, now: datetime) -> int:
    """Send outside Sonara what waited for people's quiet hours to end."""
    held = db.scalar(
        select(Notification.id)
        .where(
            Notification.category == CATEGORY,
            Notification.data[notifications.OUTBOUND].astext == "deferred",
        )
        .limit(1)
    )
    return notifications.deliver_deferred(db) if held is not None else 0


# --- choices --------------------------------------------------------------------------------------------------------


def kinds_for(role: str) -> list[str]:
    """The kinds a person can choose in a Blend: invitations come before it, being handed one is always said, and
    problems go to whoever runs it."""
    runs = role in ("owner", "administrator")
    return [k for k in registry.NOTIFICATION_KINDS
            if k not in ("invitation", "ownership") and (runs or k != "problem")]  # fmt: skip


def choices(db: Session, member: BlendMember) -> dict[str, Any]:
    """``{muted, kinds: {kind: true | false | null}, defaults: {kind: bool}}`` of one person in one Blend."""
    stored = member.notify or {}
    own = stored.get("kinds") or {}
    prefs = preferences.get(db, member.user_id).notify if member.user_id is not None else None
    mine = kinds_for(member.role)
    return {
        "muted": stored.get("muted") is True,
        "kinds": {k: own[k] if isinstance(own.get(k), bool) else None for k in mine},
        "defaults": {k: bool(getattr(prefs, k, True)) for k in mine},
    }


def choose(
    db: Session,
    member: BlendMember,
    *,
    muted: bool | None = None,
    kinds: Mapping[str, bool | None] | None = None,
) -> None:
    """Change a person's choices for one Blend; a kind set to None follows their preferences again."""
    unknown = sorted(set(kinds or {}) - set(kinds_for(member.role)))
    if unknown:
        raise ValidationFailed({"kinds": [f"not a kind you can choose here: {', '.join(unknown)}"]})
    stored = dict(member.notify or {})
    own = {**(stored.get("kinds") or {}), **(kinds or {})}
    stored["kinds"] = {k: v for k, v in own.items() if v is not None}
    if muted is not None:
        stored["muted"] = muted
    member.notify = stored
    db.flush()


def digest_choice(db: Session, user: User) -> dict[str, Any]:
    """How the person gets Blend notifications: ``frequency`` now, what they ``chose`` (None: the server's default), the
    ``server_default``, whether this server makes digests at all (``available``) and whether they muted all of them."""
    return {
        "frequency": notifications.frequency(db, user.id, CATEGORY),
        "chosen": notifications.chosen_frequency(db, user.id, CATEGORY),
        "server_default": notifications.default_frequency(db, CATEGORY),
        "available": config.settings(db).digest_frequency != "off",
        "muted": CATEGORY in notifications.muted(db, user.id),
    }
