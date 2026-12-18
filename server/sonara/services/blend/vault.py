"""Blends in the Vault (decisions §11.4; builder BL): what a restore may bring back and what must not come back with it.

Backups hold everything about a Blend except its jobs and people's taste profiles (``services/backup.TRANSIENT_TABLES``).
The recycle bin and the Recovery Explorer leave out its invitations and guests too (:data:`SKIP`): a link that ended with
the Blend stays ended.

**After every restore** (:func:`revalidate`) the Blend is checked against what people decided since:

* someone who left, was removed or whose account is gone or turned off becomes a former participant, as if they left
  (``members.erase``: their votes, exclusions and notes go again);
* **no guest comes back**, with any restore. Guests were told that what they entered is deleted when they leave or their
  time is over, and nothing outside the database knows who did (they have no account to write a record about). So a
  restored server ends every guest's part at once, also of those who were still there: their name, token, entries,
  votes and ratings are deleted, and guest links stop working (:func:`after_recovery`, :func:`revoke_links`). A Blend that is
  deleted takes its guests along before it goes into the recycle bin (:func:`end_guests`);
* someone who changed what they share after the state that came back shares nothing and is anonymous until they confirm
  their choices again (``consent.outdated``). Which switch they changed isn't written down anywhere;
* a Blend without its owner goes to the next person who may run it, or it is deleted;
* invitations that were open are closed, kept playlists and linked collections are kept only where they still fit, the
  collections' shares are brought in line, and the playlist is out of date.

**Where that is known from.** The person's own consent record (``blend_consents``) is enough while the database lives on.
A restored server only has an old copy of it, so leaving and changing choices also write deletion records
(``vault/deletions.py``): ``blend_membership`` (someone left) and ``blend_data`` (someone changed what they share), both
``{blend_id, user_id, before}``. They survive in the journal and on the destinations.

**A Blend that still exists** (:func:`apply`) only gets its settings and its playlists back, never people, votes or
consent: those belong to the participants, not to who restores. It can't be copied: people agreed to the one they joined.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import delete, exists, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendCollection,
    BlendConsent,
    BlendCurated,
    BlendGuest,
    BlendInfluence,
    BlendInvitation,
    BlendMember,
    BlendSnapshot,
    Playlist,
    User,
    VaultDeletionRecord,
)
from sonara.services.blend import config, consent, kept, library, members, service, signals

__all__ = [
    "SKIP",
    "after_recovery",
    "apply",
    "counts",
    "drop",
    "end_guests",
    "forget_influence",
    "owner_id",
    "reapply",
    "revalidate",
    "revoke_links",
    "undo",
    "user_gone",
]

# Left out of the recycle bin and of selective restores.
SKIP = ("blend_jobs", "blend_invitations", "blend_guests")
# What comes back into a Blend that still exists: its playlists and what people picked for them.
CONTENT = ("blend_snapshots", "blend_entries", "blend_curated")
# The settings that come back into it.
SETTINGS = ("name", "description", "type", "timezone", "allow_guests", "mode", "weighting", "rules", "permissions",
            "voting", "refresh", "sharing_request", "library")  # fmt: skip
# The tables whose row counts are shown: never how many votes, vetoes or exclusions there are.
COUNTED = (
    "blends",
    "blend_members",
    "blend_snapshots",
    "blend_entries",
    "blend_curated",
    "blend_collections",
)
NOT_COPIED = "A Blend can't be copied: the people in it agreed to take part in this one only."
NOBODY = "Nobody who was in this Blend and may run one has an account here anymore."
_LEFT, _CHANGED = "blend_membership", "blend_data"


# --- reading --------------------------------------------------------------------------------------------------------


def owner_id(bind: Session | Connection, blend_id: uuid.UUID | str) -> uuid.UUID | None:
    """Whose Blend it is (also in a staging database)."""
    found = bind.execute(
        text("SELECT user_id FROM blend_members WHERE blend_id = CAST(:b AS uuid) AND role = 'owner' "
             "AND status = 'active'"), {"b": str(blend_id)},
    ).scalar()  # fmt: skip
    return uuid.UUID(str(found)) if found is not None else None


def counts(rows: dict[str, int]) -> dict[str, int]:
    """The row counts of a Blend's snapshot that may be shown to who restores it."""
    return {name: n for name, n in rows.items() if name in COUNTED and n}


def relationships(db: Session, blend: Blend) -> dict[str, Any]:
    """What the recycle bin shows about a deleted Blend."""
    there = service.participant_counts(db, [blend.id])[blend.id]
    return {
        "type": blend.type,
        "status": blend.status,
        "participants": there["participants"] + there["viewers"],
    }


# --- what people decide is written down -----------------------------------------------------------------------------


def _note(db: Session, blend: Blend, user_id: uuid.UUID | None, kind: str, before: datetime) -> None:
    """A deletion record (people only, as for every other kind: VG4). It names no actor and gives one reason for
    everything: the list of records is for administrators, who needn't learn who did what in a Blend."""
    from sonara.services.vault import deletions

    user = db.get(User, user_id) if user_id is not None else None
    if user is None or user.kind not in deletions.RECORDED_USER_KINDS:
        return
    deletions.record(
        db, kind=kind, actor_id=None, reason="a participant left or changed what they share",
        subject={"blend_id": str(blend.id), "user_id": str(user.id), "before": before.isoformat()},
    )  # fmt: skip


@signals.on("member_left", "member_removed", order=20)
def _left(db: Session, blend: Blend, data: signals.MemberLeft) -> None:
    _note(db, blend, data.user_id, _LEFT, utcnow())


@signals.on("consent_changed", order=20)
def _changed(db: Session, blend: Blend, data: signals.ConsentChanged) -> None:
    member = db.get(BlendMember, data.member_id)
    if member is not None and member.consented_at is not None:
        _note(db, blend, member.user_id, _CHANGED, member.consented_at)


@dataclass
class Records:
    """The latest time per (Blend, person) of each kind of record."""

    left: dict[tuple[uuid.UUID, uuid.UUID], datetime] = field(default_factory=dict)
    changed: dict[tuple[uuid.UUID, uuid.UUID], datetime] = field(default_factory=dict)

    def add(self, kind: str, subject: dict[str, Any], at: datetime) -> None:
        try:
            key = (uuid.UUID(str(subject.get("blend_id"))), uuid.UUID(str(subject.get("user_id"))))
        except ValueError:
            return
        known = self.left if kind == _LEFT else self.changed
        known[key] = max(known.get(key, at), at)


def _records(db: Session, blend_ids: Iterable[uuid.UUID]) -> Records:
    ids = [str(i) for i in blend_ids]
    found = Records()
    rows = db.execute(
        select(VaultDeletionRecord.kind, VaultDeletionRecord.subject, VaultDeletionRecord.created_at).where(
            VaultDeletionRecord.kind.in_((_LEFT, _CHANGED)),
            VaultDeletionRecord.subject["blend_id"].astext.in_(ids),
        )
    )
    for kind, subject, created_at in rows:
        found.add(kind, subject or {}, _time((subject or {}).get("before")) or created_at)
    return found


def _time(value: Any) -> datetime | None:
    from sonara.services.vault.deletions import _time as parse

    return parse(value)


# --- after a restore ------------------------------------------------------------------------------------------------


def revalidate(
    db: Session,
    blend_ids: Iterable[uuid.UUID],
    *,
    actor_id: uuid.UUID | None = None,
    recovery: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    """Check Blends that came back with a restore (see the module). ``recovery``: the whole server was restored, so
    nothing is queued (the tick plans the refresh) and links are closed with the other credentials. Returns counts."""
    now = now or utcnow()
    ids = sorted(set(blend_ids))
    if not ids:
        return {}
    db.flush()
    records = _records(db, ids)
    total: Counter[str] = Counter()
    for blend_id in ids:
        blend = db.get(Blend, blend_id, with_for_update=True, populate_existing=True)
        if blend is None:
            continue
        people = _people(db, blend, records, now, guests=not recovery)
        total += people
        if _owner(db, blend, now) is None:
            total["deleted"] += 1
            continue
        _collections(db, blend)
        _current(db, blend)
        if not recovery:
            total["invitations"] += _close_invitations(db, [blend.id], now)
        reason = "leave" if people["ended"] or people["guests"] else "rules"
        if recovery:
            if blend.status in service.OPEN:
                service.note_dirty(blend, reason, now=now)
                service.plan(blend, config.settings(db), now=now)
        else:
            service.mark_dirty(db, [blend.id], reason, now=now)
        blend.version += 1
        db.flush()
        library.sync_shares(db, blend)
        if not recovery:
            signals.send(db, blend, "restored", actor_id=actor_id)
        total["blends"] += 1
    total["playlists"] += settle_playlists(db)
    db.flush()
    return {name: n for name, n in total.items() if n}


def _end(db: Session, blend: Blend, member: BlendMember, now: datetime) -> None:
    """Someone isn't in it anymore. Who it was isn't said: they left before, and were announced then. A guest's part ends
    the guests' own way (``guests.end``); the refresh is planned by :func:`revalidate`."""
    if member.kind == "guest":
        from sonara.services.blend import guests  # (it imports members and the tick)

        guests.end(db, blend, member, refresh=False)
        return
    members.erase(db, blend, member, now=now)
    if member.role == "owner":
        member.role = "participant"
        db.flush()
    signals.send(db, blend, "member_left", member_id=member.id, participants=members.count(db, blend))


def _ask_again(db: Session, blend: Blend, member: BlendMember, now: datetime) -> None:
    """Their choices changed after the state that came back: nothing is shared and nobody sees their name until they
    confirm (``consent.outdated``)."""
    lowered = tuple(config.Sharing.read(member.sharing).raised(config.Sharing.read({})))
    member.sharing, member.anonymous = {}, True
    member.consent_version, member.consented_at = 0, None
    db.flush()
    if member.user_id is not None:
        consent.withdraw(db, blend.id, member.user_id, now=now)
    signals.send(db, blend, "consent_changed", member_id=member.id, lowered=lowered)


def end_guests(db: Session, blend: Blend, *, now: datetime | None = None) -> int:
    """Delete everything about a Blend's guests before it goes into the recycle bin, which keeps things for weeks: as when
    they leave (``guests.end``), so what recaps, challenges and the ledger made of them goes too."""
    rows = db.scalars(
        select(BlendMember).where(
            BlendMember.blend_id == blend.id, BlendMember.kind == "guest", BlendMember.status == "active"
        )
    ).all()
    for member in rows:
        _end(db, blend, member, now or utcnow())
    return len(rows)


def _people(
    db: Session, blend: Blend, records: Records, now: datetime, *, guests: bool
) -> Counter[str]:  # fmt: skip
    """End and ask again as the module says. ``guests``: those who still have their access may stay."""
    from sonara.services.vault.deletions import RECORDED_USER_KINDS

    total: Counter[str] = Counter()
    rows = db.execute(
        select(BlendMember, User, BlendGuest.member_id)
        .outerjoin(User, User.id == BlendMember.user_id)
        .outerjoin(BlendGuest, BlendGuest.member_id == BlendMember.id)
        .where(BlendMember.blend_id == blend.id, BlendMember.status == "active")
        .order_by(BlendMember.joined_at, BlendMember.id)
        .execution_options(populate_existing=True)
    ).all()
    for member, user, guest in rows:
        if member.kind == "guest":
            if guest is None or not guests:
                _end(db, blend, member, now)
                total["guests"] += 1
            continue
        key = (blend.id, user.id) if user is not None else None
        left = records.left.get(key) if key is not None else None
        own = consent.mine(db, user.id, blend.id) if user is not None else []
        latest = own[0] if own else None
        agreed = member.consented_at
        gone = user is None or not user.is_active or (left is not None and member.joined_at <= left)
        if not gone and user is not None and user.kind not in RECORDED_USER_KINDS:
            gone = latest is None or latest.withdrawn_at is not None  # leaving isn't recorded for demo guests
        if gone or user is None:
            _end(db, blend, member, now)
            total["ended"] += 1
            continue
        if agreed is None:
            continue  # asked again already
        changed = records.changed.get((blend.id, user.id))
        if (changed is not None and agreed < changed) or latest is None or latest.given_at != agreed:
            _ask_again(db, blend, member, now)
            total["asked_again"] += 1
        elif latest.withdrawn_at is not None:  # closed only because the Blend was deleted
            latest.withdrawn_at = None
        if member.playlist_id is not None and not _keeps(db, member):
            member.playlist_id, member.keep_playlist = None, False
    db.flush()
    return total


def _owner(db: Session, blend: Blend, now: datetime) -> BlendMember | None:
    """The owner, or whoever runs the Blend from now on (None: nobody can, and it was deleted)."""
    found = library.owner_of(db, blend)
    return found[0] if found is not None else members.succeed(db, blend, now=now)


def _keeps(db: Session, member: BlendMember) -> bool:
    """Whether the kept playlist is still this person's and still follows a Blend."""
    playlist = db.get(Playlist, member.playlist_id) if member.playlist_id is not None else None
    return (
        playlist is not None
        and playlist.kind == "blend"
        and playlist.owner_id == member.user_id
        and member.keep_playlist
    )


def settle_playlists(db: Session) -> int:
    """Kept playlists no Blend keeps anymore become their owners' ordinary ones (nobody could change them otherwise)."""
    keeps = exists().where(
        BlendMember.playlist_id == Playlist.id,
        BlendMember.status == "active",
        BlendMember.keep_playlist.is_(True),
    )
    db.flush()
    ids = list(db.scalars(select(Playlist.id).where(Playlist.kind == "blend", ~keeps)))
    kept.let_go(db, ids)
    return len(ids)


def _collections(db: Session, blend: Blend) -> None:
    """Linked collections that belong to someone else by now aren't the Blend's (reading them through the Blend would
    show them to everyone in it)."""
    found = library.owner_of(db, blend)
    for item in library.links(db, blend.id):
        if found is None or item.collection.owner_id != found[1].id:
            db.delete(item.row)
    db.flush()


def _current(db: Session, blend: Blend) -> None:
    """The playlist it points at exists, else the last one that does."""
    if blend.current_snapshot_id is None or db.get(BlendSnapshot, blend.current_snapshot_id) is not None:
        return
    blend.current_snapshot_id = db.scalar(
        select(BlendSnapshot.id)
        .where(BlendSnapshot.blend_id == blend.id, BlendSnapshot.current_from.is_not(None))
        .order_by(BlendSnapshot.current_from.desc())
        .limit(1)
    )


def _close_invitations(db: Session, blend_ids: Iterable[uuid.UUID] | None, now: datetime) -> int:
    """Links, also ones that were used (they may work several times; guest links too), and unanswered invitations."""
    unanswered = BlendInvitation.accepted_at.is_(None) & BlendInvitation.declined_at.is_(None)
    where = [BlendInvitation.revoked_at.is_(None), BlendInvitation.token_hash.is_not(None) | unanswered]
    if blend_ids is not None:
        where.append(BlendInvitation.blend_id.in_(list(blend_ids)))
    result = db.execute(update(BlendInvitation).where(*where).values(revoked_at=now)
                        .execution_options(synchronize_session="fetch"))  # fmt: skip
    return int(getattr(result, "rowcount", 0) or 0)


def revoke_links(db: Session, *, now: datetime | None = None) -> dict[str, int]:
    """After a whole server was restored, with the other credentials (VG37): open invitations and links, guest links
    included, and the access of guests (:func:`after_recovery` has ended them all before; of any that are left, the tick
    deletes the rest)."""
    now = now or utcnow()
    guests = db.execute(update(BlendGuest).where(BlendGuest.revoked_at.is_(None)).values(revoked_at=now)
                        .execution_options(synchronize_session="fetch"))  # fmt: skip
    return {
        "blend_invitations": _close_invitations(db, None, now),
        "blend_guests": int(getattr(guests, "rowcount", 0) or 0),
    }


def after_recovery(db: Session) -> dict[str, int]:
    """A whole server was restored (``vault/recovery_instance.py``, after the deletion records were applied again)."""
    return revalidate(db, list(db.scalars(select(Blend.id))), recovery=True)


# --- deletion records and accounts, applied again after a restore ---------------------------------------------------


def reapply(db: Session, kind: str, subject: dict[str, Any], at: datetime) -> int:
    """One ``blend_membership`` or ``blend_data`` record after a restore (``vault/deletions.reapply``): end the
    membership, or ask the person again. Returns 1 when that changed something."""
    records = Records()
    records.add(kind, subject, at)
    key = next(iter((records.left or records.changed).keys()), None)
    if key is None:
        return 0
    blend = db.get(Blend, key[0], with_for_update=True, populate_existing=True)
    member = db.scalar(
        select(BlendMember).where(
            BlendMember.blend_id == key[0], BlendMember.user_id == key[1], BlendMember.status == "active"
        )
    )
    if blend is None or member is None:
        return 0
    now = utcnow()
    if kind == _LEFT and member.joined_at <= at:
        _end(db, blend, member, now)
        if _owner(db, blend, now) is not None:
            library.sync_shares(db, blend)
        return 1
    if kind == _CHANGED and member.consented_at is not None and member.consented_at < at:
        _ask_again(db, blend, member, now)
        return 1
    return 0


def user_gone(db: Session, user_id: uuid.UUID) -> int:
    """An account is deleted again after a restore: end its part in every Blend first, so a Blend it owned goes to
    someone else instead of losing its owner's collections with the account."""
    now, ended = utcnow(), 0
    for blend_id in db.scalars(
        select(BlendMember.blend_id)
        .where(BlendMember.user_id == user_id, BlendMember.status == "active")
        .order_by(BlendMember.blend_id)
    ).all():
        blend = db.get(Blend, blend_id, with_for_update=True, populate_existing=True)
        member = db.scalar(
            select(BlendMember).where(
                BlendMember.blend_id == blend_id,
                BlendMember.user_id == user_id,
                BlendMember.status == "active",
            )
        )
        if blend is None or member is None:
            continue
        _end(db, blend, member, now)
        _owner(db, blend, now)
        ended += 1
    return ended


def forget_influence(
    db: Session, user_id: uuid.UUID, *, since: datetime | None = None, before: datetime | None = None
) -> int:
    """The person's listening history (from ``since``; as it was at ``before``) was deleted: what Blends worked out from
    it about them goes too (what they took up, and when)."""
    mine = select(BlendMember.id).where(BlendMember.user_id == user_id)
    query = delete(BlendInfluence).where(BlendInfluence.listener_id.in_(mine))
    if since is not None:
        query = query.where(BlendInfluence.occurred_on >= since.date())
    if before is not None:
        query = query.where(BlendInfluence.created_at <= before)
    return int(getattr(db.execute(query), "rowcount", 0) or 0)


def drop(db: Session, blend: Blend) -> None:
    """Delete a Blend again that was deleted for good before a restore brought it back: as ``service.delete``, without
    telling anyone (they were told then)."""
    for item in library.links(db, blend.id):
        library.take_back(db, item)
    db.execute(
        update(BlendConsent)
        .where(BlendConsent.blend_id == blend.id, BlendConsent.withdrawn_at.is_(None))
        .values(withdrawn_at=utcnow())
    )
    db.flush()
    db.execute(delete(Blend).where(Blend.id == blend.id))
    db.expunge(blend)
    settle_playlists(db)


# --- the recycle bin ------------------------------------------------------------------------------------------------


def _prepare(db: Session, snapshot: Any) -> None:
    """A Blend's rows before they come back: collections aren't shared with anyone yet (that ended with the Blend), and
    a kept playlist that isn't one anymore doesn't turn into one again."""
    for row in snapshot.rows("blend_collections"):  # the rows themselves
        row["settings"] = {**(row.get("settings") or {}), library.SHARED_WITH: []}
    wanted = {str(r["playlist_id"]) for r in snapshot.rows("blend_members") if r.get("playlist_id")}
    there = {
        (str(i), str(o))
        for i, o in db.execute(
            select(Playlist.id, Playlist.owner_id).where(
                Playlist.id.in_([uuid.UUID(w) for w in wanted]), Playlist.kind == "blend"
            )
        )
    } if wanted else set()  # fmt: skip
    for row in snapshot.rows("blend_members"):
        if row.get("playlist_id") and (str(row["playlist_id"]), str(row.get("user_id"))) not in there:
            row["playlist_id"], row["keep_playlist"] = None, False


def before_bin_restore(db: Session, entry: Any, snapshot: Any) -> None:
    from sonara.services.vault import restore_apply

    owner = db.get(User, entry.owner_id) if entry.owner_id is not None else None
    if owner is not None and any(r.get("status") in service.OPEN for r in snapshot.rows("blends")):
        service._check_owned(db, owner, config.settings(db))
    _prepare(db, snapshot)
    restore_apply.fix_dangling(restore_apply.schema(db), snapshot)  # a linked collection that is gone


def after_bin_restore(db: Session, entry: Any, blend: Blend, actor: User | None) -> None:
    blend_id = blend.id
    revalidate(db, [blend_id], actor_id=actor.id if actor is not None else None)
    if db.get(Blend, blend_id) is None:
        raise Conflict(NOBODY, details={"reason": "no_owner"})


def before_collection_restore(db: Session, snapshot: Any, *, live: bool = False, copy: bool = False) -> None:
    """A collection comes back, and a Blend may use it. What its backup says about that is old: the shares the Blend
    gave then are left out (:func:`after_collection_restore` gives them to who is in it now), and so is its place in a
    Blend that is gone, or (``copy``) in any. A collection that is still there (``live``) keeps the Blends it has now."""
    rows = snapshot.rows("blend_collections")
    people = {str(u) for r in rows for u in (r.get("settings") or {}).get(library.SHARED_WITH) or []}
    if live:
        now = db.scalars(
            select(BlendCollection).where(
                BlendCollection.collection_id.in_(
                    [uuid.UUID(str(r["id"])) for r in snapshot.rows("collections")]
                )
            )
        ).all()
        rows = [
            {"blend_id": str(r.blend_id), "collection_id": str(r.collection_id), "role": r.role,
             "settings": dict(r.settings or {}), "created_at": r.created_at.isoformat()}
            for r in now
        ]  # fmt: skip
        if rows and "blend_collections" not in snapshot.tables:
            from sonara.services.vault.rowgraph import TableData

            snapshot.tables["blend_collections"] = TableData(
                list(rows[0]), {}, ["blend_id", "collection_id"], []
            )
    elif rows:
        ids = [uuid.UUID(str(r["blend_id"])) for r in rows]
        there = {str(i) for i in db.scalars(select(Blend.id).where(Blend.id.in_(ids)))}
        rows = [r for r in rows if str(r["blend_id"]) in there and not copy]
    if "blend_collections" in snapshot.tables:
        for row in rows:
            row["settings"] = {**(row.get("settings") or {}), library.SHARED_WITH: []}
        snapshot.tables["blend_collections"].rows = rows
    shares = snapshot.tables.get("collection_shares")
    if shares is None or not people:
        return
    shares.rows = [r for r in shares.rows if str(r.get("user_id")) not in people]
    if not shares.rows:
        for root in snapshot.rows("collections"):
            if root.get("scope") == "shared":
                root["scope"] = "personal"


def after_collection_restore(db: Session, collection_id: uuid.UUID, *, copy: bool = False) -> None:
    """A collection is back: no Blend uses a copy, and the others are shared with who is in the Blend now."""
    ids = db.scalars(
        select(BlendCollection.blend_id).where(BlendCollection.collection_id == collection_id)
    ).all()
    for blend_id in ids:
        blend = db.get(Blend, blend_id, with_for_update=True, populate_existing=True)
        if blend is None:
            continue
        if copy:
            db.execute(delete(BlendCollection).where(BlendCollection.collection_id == collection_id))
        _collections(db, blend)
        library.sync_shares(db, blend)


# --- restoring from a recovery point --------------------------------------------------------------------------------


def apply(
    db: Session, live: Any, snap: Any, *, exists_here: bool, action: str, restore_id: uuid.UUID
) -> dict[str, Any]:
    """Put a Blend from a recovery point back (``vault/restore_apply.apply_entity``; doesn't commit). One that is gone
    comes back as it was and is checked (:func:`revalidate`); one that is still there gets its settings
    (``use_backup``) and the playlists and picked tracks it doesn't have anymore."""
    blend_id = uuid.UUID(str(snap.rows("blends")[0]["id"]))
    if action == "copy":
        return {"outcome": "skipped", "reason": NOT_COPIED}
    if exists_here:
        return _into(db, live, snap, blend_id, action, restore_id)
    return _back(db, live, snap, blend_id, restore_id)


def _actor(db: Session, restore_id: uuid.UUID) -> uuid.UUID | None:
    from sonara.models import VaultRestore

    row = db.get(VaultRestore, restore_id)
    return row.requested_by_id if row is not None else None


def _back(db: Session, live: Any, snap: Any, blend_id: uuid.UUID, restore_id: uuid.UUID) -> dict[str, Any]:
    from sonara.services.vault import restore_apply, rowgraph

    _prepare(db, snap)
    fixes = restore_apply.fix_dangling(live, snap)
    restored = rowgraph.restore(db, snap, mode="same_ids", conflicts="skip")
    db.expire_all()
    revalidate(db, [blend_id], actor_id=_actor(db, restore_id))
    if db.get(Blend, blend_id) is None:
        return {"outcome": "skipped", "reason": NOBODY}
    return {"outcome": "restored", "live_id": str(blend_id), "inserted": counts(restored.inserted),
            "relinked": restored.relinked, **fixes}  # fmt: skip


def _into(
    db: Session, live: Any, snap: Any, blend_id: uuid.UUID, action: str, restore_id: uuid.UUID
) -> dict[str, Any]:
    from sonara.services.vault import restore_apply, rowgraph
    from sonara.services.vault.rowgraph import Snapshot

    blend = db.get(Blend, blend_id, with_for_update=True, populate_existing=True)
    if blend is None:
        return {"outcome": "failed", "reason": "It was deleted while this ran."}
    before = restore_apply.only_rows(rowgraph._connection(db), "blends", [str(blend_id)])
    safety = rowgraph.store(db, before, owner_kind="restore_safety", owner_id=restore_id, entity_type="blend",
                            entity_id=str(blend_id))  # fmt: skip
    root = snap.rows("blends")[0]
    content = Snapshot(
        snap.root_table, snap.root_keys, {t: snap.tables[t] for t in CONTENT if t in snap.tables}, []
    )
    active = {str(i) for i in db.scalars(
        select(BlendMember.id).where(BlendMember.blend_id == blend_id, BlendMember.status == "active"))}  # fmt: skip
    if (
        "blend_curated" in content.tables
    ):  # what people who left had added doesn't come back behind their back
        content.tables["blend_curated"].rows = [
            r
            for r in content.rows("blend_curated")
            if not r.get("member_id") or str(r["member_id"]) in active
        ]
    restore_apply.split_existing(live, content)
    new = {str(r["id"]) for r in content.rows("blend_snapshots")}
    if "blend_entries" in content.tables:  # playlists that are still there stay as they are
        content.tables["blend_entries"].rows = [
            r for r in content.rows("blend_entries") if str(r["snapshot_id"]) in new
        ]
    now = utcnow()
    for row in content.rows("blend_snapshots"):
        if row.get("current_from") and not row.get("current_to"):  # it was the playlist then, and isn't now
            row["current_to"] = now.isoformat()
    fixes = restore_apply.fix_dangling(live, content)
    restored = rowgraph.restore(db, content, mode="same_ids", conflicts="skip")
    db.expire_all()
    added = {
        table: [str(i) for i in db.scalars(select(model.id).where(
            model.id.in_([uuid.UUID(str(r["id"])) for r in content.rows(table)])))]
        for table, model in (("blend_snapshots", BlendSnapshot), ("blend_curated", BlendCurated))
    }  # fmt: skip
    actor_id = _actor(db, restore_id)
    changed = _settings(db, blend, root, now) if action == "use_backup" else []
    if added["blend_curated"]:
        changed.append("playlist")
    if changed:
        _announce(db, blend, changed, actor_id, now)
    return {"outcome": "replaced" if action == "use_backup" else "added_missing", "live_id": str(blend_id),
            "safety_snapshot_id": str(safety.id), "inserted": counts(restored.inserted),
            "skipped": counts(restored.skipped), "conflicts": len(restored.conflicts), "added": added,
            **fixes}  # fmt: skip


def _settings(db: Session, blend: Blend, row: dict[str, Any], now: datetime) -> list[str]:
    """The Blend's settings as they were (not its status, end or cover). When it asked people for more then than it does
    now, they confirm again before it counts."""
    if row.get("type") == "duo" and service.participant_counts(db, [blend.id])[blend.id]["participants"] > 2:
        raise Conflict("This Blend was a Duo then, and more than two people take part in it now.",
                       details={"reason": "duo"})  # fmt: skip
    asked = config.load(blend).sharing_request
    changed = [name for name in SETTINGS if name in row and getattr(blend, name) != row[name]]
    for name in changed:
        setattr(blend, name, row[name])
    if config.load(blend).sharing_request.raised(asked):
        blend.consent_version += 1
    return changed


def _announce(
    db: Session, blend: Blend, changed: list[str], actor_id: uuid.UUID | None, now: datetime
) -> None:
    blend.version += 1
    db.flush()
    service.mark_dirty(db, [blend.id], "rules", now=now)
    signals.send(db, blend, "updated", actor_id=actor_id, fields=tuple(changed))


def undo(db: Session, snapshot_row: Any) -> dict[str, Any]:
    """Undo :func:`apply` for a Blend that was there: its settings as they were before, without the playlists and tracks
    the restore had added. Nobody's membership, votes or consent were touched, so they aren't now either."""
    from sonara.models import VaultRestore
    from sonara.services.vault import rowgraph

    entity_id = str(snapshot_row.entity_id)
    blend = db.get(Blend, uuid.UUID(entity_id), with_for_update=True, populate_existing=True)
    if blend is None:
        return {"entity_id": entity_id, "outcome": "skipped", "reason": "It was deleted since."}
    restore = db.get(VaultRestore, snapshot_row.owner_id)
    outcome = ((restore.results or {}).get("entities") or {}).get(f"blend:{entity_id}") if restore else None
    added = (outcome or {}).get("added") or {}
    removed = 0
    for table, model in (("blend_snapshots", BlendSnapshot), ("blend_curated", BlendCurated)):
        ids = [uuid.UUID(i) for i in added.get(table) or [] if i != str(blend.current_snapshot_id)]
        if ids:
            removed += int(getattr(db.execute(
                delete(model).where(model.blend_id == blend.id, model.id.in_(ids))), "rowcount", 0) or 0)  # fmt: skip
    now = utcnow()
    changed = _settings(db, blend, rowgraph.load(snapshot_row).rows("blends")[0], now)
    if removed and added.get("blend_curated"):
        changed.append("playlist")
    if changed:
        _announce(db, blend, changed, restore.requested_by_id if restore is not None else None, now)
    return {"entity_id": entity_id, "removed": removed}
