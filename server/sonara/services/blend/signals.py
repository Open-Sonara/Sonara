"""What happened in a Blend, said in one place (decisions §5.4).

Code that changes something calls ``signals.send(db, blend, "member_joined", member_id=…)``; what follows from it
(realtime and hook events, notifications, collections, kept playlists) registers a handler with :func:`on`:

    @signals.on("generated")
    def _sync(db: Session, blend: Blend, data: signals.Generated) -> None: ...

Handlers run at once, in the sender's transaction and in the order of ``order`` (state first: 0 to 499, events 500,
notifications 600), each in a savepoint of its own: one that fails is logged and undone, the others and the sender go
on. So a handler must be quick; anything long is a job it creates. Every signal has a payload class below; ``send``
refuses fields it doesn't declare.

Payloads stay inside the server. ``actor_id`` is the account that did it, there so that nobody is told about their own
action; it and member ids never go into an event, a notification's text or a log (people may be anonymous).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Blend
from sonara.services.blend import registry

__all__ = ["PAYLOADS", "Handler", "Signal", "handlers", "off", "on", "send"]

logger = logging.getLogger(__name__)
strict = False  # tests set it: a failing handler then fails the test instead of only being logged


@dataclass(frozen=True, kw_only=True)
class Signal:
    """What every payload has."""

    actor_id: uuid.UUID | None = None


@dataclass(frozen=True, kw_only=True)
class Created(Signal):
    """A Blend was made (its creator is in it already)."""


@dataclass(frozen=True, kw_only=True)
class Updated(Signal):
    """Settings changed: ``fields`` names them (``name``, ``rules``, ``sharing_request``…)."""

    fields: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class Archived(Signal):
    """The Blend was archived, or ended on its date (``expired``)."""

    expired: bool = False


@dataclass(frozen=True, kw_only=True)
class Restored(Signal):
    """An archived or ended Blend is open again."""


@dataclass(frozen=True, kw_only=True)
class Deleted(Signal):
    """Sent just before the rows go. ``user_ids``: everyone who was in it."""

    user_ids: tuple[uuid.UUID, ...] = ()


@dataclass(frozen=True, kw_only=True)
class MemberJoined(Signal):
    member_id: uuid.UUID
    participants: int = 0  # who is in it now, guests included


@dataclass(frozen=True, kw_only=True)
class MemberLeft(Signal):
    """Someone left. Their row says ``left`` already and leads to nobody; ``user_id`` is who it was (None: a guest)."""

    member_id: uuid.UUID
    user_id: uuid.UUID | None = None
    participants: int = 0


@dataclass(frozen=True, kw_only=True)
class MemberRemoved(MemberLeft):
    """Someone was removed by the owner or an administrator."""


@dataclass(frozen=True, kw_only=True)
class RoleChanged(Signal):
    member_id: uuid.UUID
    before: str
    after: str


@dataclass(frozen=True, kw_only=True)
class OwnerChanged(Signal):
    """``member_id`` is the new owner. ``reason``: ``transfer``, or ``account`` (the owner's account is gone)."""

    member_id: uuid.UUID
    previous_member_id: uuid.UUID | None = None
    reason: str = "transfer"


@dataclass(frozen=True, kw_only=True)
class ConsentChanged(Signal):
    """A participant changed their switches, anonymity or start day. Others may learn that something changed, never
    who or what."""

    member_id: uuid.UUID
    lowered: tuple[str, ...] = ()
    raised: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class GenerationStarted(Signal):
    job_id: uuid.UUID
    trigger: str = "manual"


@dataclass(frozen=True, kw_only=True)
class Generated(Signal):
    """A new playlist is the current one."""

    job_id: uuid.UUID | None
    snapshot_id: uuid.UUID
    trigger: str = "manual"
    tracks: int = 0
    new_tracks: int = 0
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class GenerationFailed(Signal):
    """The last playlist stays. ``first``: the first failure for this cause (the owner is told once per cause)."""

    job_id: uuid.UUID | None
    code: str
    first: bool = True


@dataclass(frozen=True, kw_only=True)
class SnapshotCreated(Signal):
    """A playlist was stored: ``generated``, ``saved`` or ``reconstructed``."""

    snapshot_id: uuid.UUID
    kind: str = "generated"


@dataclass(frozen=True, kw_only=True)
class PlaylistChanged(Signal):
    """The current playlist changed in place (a track added, taken out, pinned or moved by hand, a veto)."""

    snapshot_id: uuid.UUID


@dataclass(frozen=True, kw_only=True)
class Suggested(Signal):
    suggestion_id: uuid.UUID
    recording_key: str
    track_id: uuid.UUID | None = None
    kind: str = "track"
    member_id: uuid.UUID | None = None


@dataclass(frozen=True, kw_only=True)
class Approved(Suggested):
    """``by_vote``: the vote decided, not one person. ``member_id`` is who suggested it."""

    by_vote: bool = False


@dataclass(frozen=True, kw_only=True)
class Rejected(Approved):
    """As ``approved``, the other way. ``expired``: nobody decided in time."""

    expired: bool = False


@dataclass(frozen=True, kw_only=True)
class FeedbackChanged(Signal):
    """Someone voted. ``anonymous``: they asked not to be recognized; then others hear about it later, with other
    changes, so the moment doesn't give them away. Never set ``actor_id`` for those."""

    recording_key: str
    anonymous: bool = False


@dataclass(frozen=True, kw_only=True)
class SharedFavorite(Signal):
    """Everyone who may vote likes it (once per recording)."""

    recording_key: str
    track_id: uuid.UUID | None = None
    participants: int = 0


@dataclass(frozen=True, kw_only=True)
class DiscoveryCreated(Signal):
    """New discoveries were found (one signal for all of them)."""

    discovery_ids: tuple[uuid.UUID, ...] = ()


@dataclass(frozen=True, kw_only=True)
class DiscoveryLiked(Signal):
    """One more participant likes a discovery: ``likes`` of ``participants``."""

    discovery_id: uuid.UUID
    recording_key: str
    track_id: uuid.UUID | None = None
    likes: int = 0
    participants: int = 0
    state: str = "new"


@dataclass(frozen=True, kw_only=True)
class CompatibilityUpdated(Signal):
    """The Blend's rounded score changed (None: not enough data)."""

    score: int | None = None
    previous: int | None = None


@dataclass(frozen=True, kw_only=True)
class CompatibilityReached(Signal):
    """The score is at or above ``threshold`` (50 or 75) for the first time. ``events.py`` sends it."""

    threshold: int
    score: int


@dataclass(frozen=True, kw_only=True)
class TrackUnavailable(Signal):
    recording_key: str
    track_id: uuid.UUID | None = None
    state: str = "unavailable"


@dataclass(frozen=True, kw_only=True)
class TrackAvailable(Signal):
    """Something the Blend was waiting for is in the library now."""

    recording_key: str
    track_id: uuid.UUID
    discovery_id: uuid.UUID | None = None


@dataclass(frozen=True, kw_only=True)
class Milestone(Signal):
    """A milestone was reached (once; claim it in the ledger first)."""

    kind: str
    value: int
    day: date


@dataclass(frozen=True, kw_only=True)
class RecapReady(Signal):
    recap_id: uuid.UUID
    kind: str
    period_key: str


@dataclass(frozen=True, kw_only=True)
class ChallengeCreated(Signal):
    challenge_id: uuid.UUID
    kind: str


@dataclass(frozen=True, kw_only=True)
class Invited(Signal):
    """A person of this server was invited directly (links send nothing)."""

    invitation_id: uuid.UUID
    user_id: uuid.UUID
    role: str = "participant"


@dataclass(frozen=True, kw_only=True)
class InvitationClosed(Signal):
    """A direct invitation is settled: ``accepted``, ``declined``, ``revoked`` or ``expired``."""

    invitation_id: uuid.UUID
    user_id: uuid.UUID
    status: str


PAYLOADS: dict[str, type[Signal]] = {
    "created": Created,
    "updated": Updated,
    "archived": Archived,
    "restored": Restored,
    "deleted": Deleted,
    "member_joined": MemberJoined,
    "member_left": MemberLeft,
    "member_removed": MemberRemoved,
    "role_changed": RoleChanged,
    "owner_changed": OwnerChanged,
    "consent_changed": ConsentChanged,
    "generation_started": GenerationStarted,
    "generated": Generated,
    "generation_failed": GenerationFailed,
    "snapshot_created": SnapshotCreated,
    "playlist_changed": PlaylistChanged,
    "suggested": Suggested,
    "approved": Approved,
    "rejected": Rejected,
    "feedback_changed": FeedbackChanged,
    "shared_favorite": SharedFavorite,
    "discovery_created": DiscoveryCreated,
    "discovery_liked": DiscoveryLiked,
    "compatibility_updated": CompatibilityUpdated,
    "compatibility_reached": CompatibilityReached,
    "track_unavailable": TrackUnavailable,
    "track_available": TrackAvailable,
    "milestone": Milestone,
    "recap_ready": RecapReady,
    "challenge_created": ChallengeCreated,
    "invited": Invited,
    "invitation_closed": InvitationClosed,
}
assert tuple(PAYLOADS) == registry.SIGNALS

Handler = Callable[[Session, Blend, Any], None]


@dataclass(frozen=True, order=True)
class _Registered:
    order: int
    number: int
    fn: Handler = field(compare=False)
    label: str = field(compare=False)


_handlers: dict[str, list[_Registered]] = {name: [] for name in PAYLOADS}
_count = 0


def on(*names: str, order: int = 100) -> Callable[[Handler], Handler]:
    """Decorator: run the function for these signals. ``order``: lower runs earlier. Registering the same function
    again for a signal replaces it (a module imported twice in tests)."""
    unknown = [n for n in names if n not in PAYLOADS]
    if unknown or not names:
        raise ValueError(f"unknown Blend signal {unknown}")

    def register(fn: Handler) -> Handler:
        global _count
        label = f"{fn.__module__}.{fn.__qualname__}"
        for name in names:
            _count += 1
            kept = [h for h in _handlers[name] if h.label != label]
            _handlers[name] = sorted([*kept, _Registered(order, _count, fn, label)])
        return fn

    return register


def off(fn: Handler) -> None:
    """Forget a handler (tests)."""
    for name, rows in _handlers.items():
        _handlers[name] = [h for h in rows if h.fn is not fn]


def handlers(name: str) -> list[str]:
    """The registered handlers' names, in the order they run."""
    return [h.label for h in _handlers[name]]


def send(db: Session, blend: Blend, name: str, **data: Any) -> Signal:
    """Say that ``name`` happened in ``blend``: every handler runs now, in this transaction. Raises ValueError for an
    unknown signal or field; a failing handler is logged and undone. Returns the payload."""
    from sonara.services.blend import jobs

    payload_type = PAYLOADS.get(name)
    if payload_type is None:
        raise ValueError(f"unknown Blend signal {name!r}")
    unknown = set(data) - {f.name for f in fields(payload_type)}
    if unknown:
        raise ValueError(f"the signal {name!r} has no {', '.join(sorted(unknown))}")
    payload = payload_type(**data)
    jobs.load_modules()
    db.flush()
    for handler in list(_handlers[name]):
        try:
            with db.begin_nested():
                handler.fn(db, blend, payload)
        except Exception:
            logger.exception("a Blend signal handler failed", extra={"signal": name, "handler": handler.label,
                                                                     "blend_id": str(blend.id)})  # fmt: skip
            if strict:
                raise
    return payload
