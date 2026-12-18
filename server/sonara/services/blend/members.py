"""The people in a Blend: joining, leaving, removing, roles, weights and handing over (decisions §8.4).

**Every way out** (leaving, being removed, a guest's link ending, a deleted account) goes the same way:

* :func:`erase` deletes what was the person's own in the Blend and clears their row, so that what stays (snapshots,
  tracks they added) names a member id that leads to nobody. :func:`clear` is the part that deletes rows; a
  ``member_cleanup`` job runs it once more after every job that was already running has ended, because one of those may
  have read the person before they left and stored something about them afterwards.
* :func:`succeed` finds the next owner when there is none left.
* :func:`end` does all of it in the order it has to happen; leaving, removing and deleted accounts go through it. Guests
  have no account, playlist or invitations: ``guests.revoke`` and the tick do :func:`erase` and :func:`clean_up_later`.

**Who may do what to whom** is decided here as well as in the routes, for the person acting (``actor``), so a workflow
can't do more than its owner. Nobody changes someone else's switches: not the owner, not an administrator of the server.

Every function expects the Blend's row to be locked (``access.get_blend(…, lock=True)``), so two people can't take the last
place and an owner can't leave while handing over. They flush but don't commit; the routers write the audit entries.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import (
    BlendArchived,
    BlendConsentRequired,
    BlendFull,
    BlendOwnerMustTransfer,
    Conflict,
    Forbidden,
    NotFound,
    ValidationFailed,
)
from sonara.core.timeutil import utcnow
from sonara.models import (
    Blend,
    BlendChallengePlay,
    BlendCompatibility,
    BlendCurated,
    BlendDiscovery,
    BlendExclusion,
    BlendFeedback,
    BlendGuest,
    BlendInfluence,
    BlendJob,
    BlendMember,
    BlendNote,
    BlendSuggestion,
    User,
)
from sonara.services.blend import access, config, consent, jobs, registry, service, signals

__all__ = [
    "MAX_WEIGHT",
    "away",
    "change_role",
    "clean_up_later",
    "clear",
    "count",
    "drop_derived",
    "end",
    "erase",
    "join",
    "leave",
    "next_color",
    "on_account_switched",
    "on_user_deleted",
    "removable",
    "remove",
    "roles_for",
    "set_weight",
    "succeed",
    "target",
    "transfer",
    "transferable",
]

_SUCCESSION = ("administrator", "curator", "participant")
JOIN_ROLES = ("administrator", "curator", "participant", "viewer")
MAX_WEIGHT = 10.0  # custom weighting: 1 counts like everyone else, 0 not at all
CLEANUP_RETRY = timedelta(minutes=2)  # how often ``member_cleanup`` looks whether the running jobs have ended
CLEANUP_PATIENCE = timedelta(hours=6)  # it doesn't wait longer than this after someone left


def count(db: Session, blend: Blend) -> int:
    """Who takes part now, guests included (what ``member_joined`` and ``member_left`` carry)."""
    return service.participant_counts(db, [blend.id])[blend.id]["participants"]


def next_color(db: Session, blend_id: uuid.UUID) -> int:
    """The participant color used least in this Blend."""
    used = dict(
        db.execute(
            select(BlendMember.color, func.count())
            .where(BlendMember.blend_id == blend_id, BlendMember.status == "active")
            .group_by(BlendMember.color)
        ).all()
    )
    return min(range(registry.COLORS), key=lambda color: (used.get(color, 0), color))


def drop_derived(
    db: Session, blend_id: uuid.UUID, member_id: uuid.UUID, *, since: date | None = None, brought: bool = True
) -> int:
    """Delete what was worked out from someone's listening and stored (``since``: from that day on): their scores with
    others, and what they took up or brought to others through the Blend (``brought`` false: not what they brought, when
    only their own numbers were taken back). With only two people taking part the Blend's own scores are theirs too, so
    those go as well. For someone who leaves, for a switch turned off (what is stored came from more than they share now)
    and for deleted listening history. The jobs work it out again from what is left. Returns how many rows went."""
    pairs = (BlendCompatibility.member_a == member_id) | (BlendCompatibility.member_b == member_id)
    others = db.scalar(
        select(func.count())
        .select_from(BlendMember)
        .where(BlendMember.blend_id == blend_id, BlendMember.status == "active", BlendMember.role != "viewer",
               BlendMember.id != member_id)
    )  # fmt: skip
    if (others or 0) < 2:
        pairs = pairs | BlendCompatibility.member_a.is_(None)
    scores = [BlendCompatibility.blend_id == blend_id, pairs]
    heard = [BlendInfluence.listener_id == member_id]
    given = [BlendInfluence.blend_id == blend_id, BlendInfluence.introducer_ids.contains([member_id])]
    if since is not None:
        scores.append(BlendCompatibility.day >= since)
        heard.append(BlendInfluence.occurred_on >= since)
        given.append(BlendInfluence.occurred_on >= since)
    gone = _rows(db.execute(delete(BlendCompatibility).where(*scores)))
    gone += _rows(db.execute(delete(BlendInfluence).where(*heard)))
    if not brought:
        return gone
    gone += _rows(
        db.execute(
            update(BlendInfluence)
            .where(*given)
            .values(introducer_ids=func.array_remove(BlendInfluence.introducer_ids, member_id))
            .execution_options(synchronize_session=False)
        )
    )
    db.execute(
        delete(BlendInfluence).where(
            BlendInfluence.blend_id == blend_id, func.cardinality(BlendInfluence.introducer_ids) == 0
        )
    )
    return gone


def clear(db: Session, blend_id: uuid.UUID, member_id: uuid.UUID) -> int:
    """Delete everything in the Blend that is one person's own: votes, vetoes, exclusions, notes, answers to
    challenges, suggestions nobody decided on, scores with others, influence and the discoveries found for them alone.
    Returns how many rows went. The one place that knows all these tables; running it again changes nothing."""
    gone = drop_derived(db, blend_id, member_id)
    for model in (BlendFeedback, BlendNote, BlendChallengePlay, BlendExclusion, BlendGuest):
        gone += _rows(db.execute(delete(model).where(model.member_id == member_id)))
    gone += _rows(
        db.execute(
            delete(BlendSuggestion).where(
                BlendSuggestion.member_id == member_id, BlendSuggestion.status == "pending"
            )
        )
    )
    return gone + _found_for(db, blend_id, member_id)


def _found_for(db: Session, blend_id: uuid.UUID, member_id: uuid.UUID) -> int:
    """Discoveries stop naming someone who is gone. One found for them alone (their artists, their genres) that nobody
    did anything with goes, or their taste would go on filling the playlist after them: one somebody added, asked for,
    turned down, liked or voted on stays the Blend's. Returns how many went."""
    mine = str(member_id)
    rows = db.scalars(
        select(BlendDiscovery)
        .where(BlendDiscovery.blend_id == blend_id, BlendDiscovery.sources["members"].contains([mine]))
        .with_for_update()
    ).all()
    if not rows:
        return 0
    spoken = set(
        db.scalars(
            select(BlendFeedback.recording_key).where(
                BlendFeedback.blend_id == blend_id,
                BlendFeedback.recording_key.in_([r.recording_key for r in rows]),
            )
        )
    )
    gone = 0
    for row in rows:
        others = [m for m in row.sources.get("members") or [] if m != mine]
        if (
            not others
            and row.status == "new"
            and row.everyone_liked_at is None
            and row.recording_key not in spoken
        ):
            db.delete(row)
            gone += 1
        else:
            row.sources = {**row.sources, "members": others}
    db.flush()
    return gone


def _rows(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def erase(
    db: Session, blend: Blend, member: BlendMember, *, status: str = "left", now: datetime | None = None
) -> uuid.UUID | None:
    """End a membership (the Blend's row is locked): votes, vetoes, exclusions, notes, pair scores, influence, answers
    to challenges and pending suggestions are deleted; switches, weight and choices are cleared; the link to the
    account (or the guest's name and entries) goes. Their consent record is closed and stays with them, notifications
    and sidebar items of this Blend are removed. Returns whose membership it was.

    It says nothing (``member_left``/``member_removed`` are the caller's, after this). A kept playlist that
    ``kept.release`` hasn't settled before stays as an ordinary one; the taste profile is the caller's too
    (``taste.drop_unused``, after this)."""
    from sonara.services import workspace
    from sonara.services.blend import kept

    if status not in ("left", "removed"):
        raise ValueError("a membership ends as left or removed")
    now = now or utcnow()
    user_id = member.user_id
    kept.let_go(db, [member.playlist_id] if member.playlist_id is not None else [])
    clear(db, blend.id, member.id)
    member.status, member.left_at = status, now
    # ``anonymous`` now says "wasn't named": what they leave behind must not name "a former participant" either
    member.anonymous = member.anonymous or not config.Sharing.read(member.sharing).on("attribution")
    member.user_id, member.weight, member.sharing, member.notify = None, None, {}, {}
    member.history_from, member.consented_at = None, None
    member.keep_playlist, member.playlist_id, member.taste_mark = False, None, None
    db.flush()
    if user_id is not None:
        consent.withdraw(db, blend.id, user_id, now=now)
        service.forget_notifications(db, blend.id, user_id)
        workspace.forget(db, f"blend:{blend.id}", [user_id])
    return user_id


def succeed(db: Session, blend: Blend, *, now: datetime | None = None) -> BlendMember | None:
    """Give a Blend whose owner is gone a new one: the longest-serving administrator, else curator, else participant,
    with an active account that may run Blends. With nobody like that the Blend is deleted (None). An owner whose row
    leads to nobody (the account went without :func:`on_user_deleted`, or a restore left it so) is ended first, and that
    is said like any other ending (``member_left``): handlers delete what they stored about the person."""
    lost = db.scalars(
        select(BlendMember).where(
            BlendMember.blend_id == blend.id,
            BlendMember.role == "owner",
            BlendMember.status == "active",
            BlendMember.user_id.is_(None),
        )
    ).all()
    for gone in lost:
        erase(db, blend, gone, now=now)
        gone.role = "participant"
    db.flush()
    candidates = [
        (member, user)
        for member, user in db.execute(
            select(BlendMember, User)
            .join(User, User.id == BlendMember.user_id)
            .where(BlendMember.blend_id == blend.id, BlendMember.status == "active", User.is_active.is_(True))
        ).all()
        if member.role in _SUCCESSION and user.has_permission(access.PERMISSION)
    ]
    if not candidates:
        service.delete(db, blend)
        return None
    heir, _ = min(candidates, key=lambda row: (_SUCCESSION.index(row[0].role), row[0].joined_at, row[0].id))
    heir.role = "owner"
    blend.version += 1
    db.flush()
    signals.send(db, blend, "owner_changed", member_id=heir.id, reason="account")
    for gone in lost:
        signals.send(db, blend, "member_left", member_id=gone.id, participants=count(db, blend))
    if lost:
        service.mark_dirty(db, [blend.id], "leave", now=now)
    return heir


# --- joining --------------------------------------------------------------------------------------------------------


def as_viewer(choices: consent.Choices) -> consent.Choices:
    """What a viewer agrees to: nothing about them is used, whatever the dialog sent. Only whether they're listed by
    name is theirs to say."""
    off = config.Sharing(**dict.fromkeys(registry.SWITCHES, False))
    return consent.Choices(sharing=off, anonymous=choices.anonymous)


def join(
    db: Session,
    blend: Blend,
    user: User,
    choices: consent.Choices,
    *,
    role: str = "participant",
    consent_version: int,
    now: datetime | None = None,
) -> BlendMember:
    """Take part in a Blend (its row is locked; the invitation was checked by the caller: ``invitations.accept``).
    ``consent_version``: what the Blend asked for when the person chose; BlendConsentRequired when it asks for more by
    now. Someone who was in it before starts anew: their earlier membership leads to nobody."""
    from sonara.services.blend import taste

    now = now or utcnow()
    if role not in JOIN_ROLES:
        raise ValueError(f"nobody joins as {role!r}")
    if user.kind != "person" or not user.is_active:
        raise Forbidden("This account can't take part in Blends.")
    if blend.status not in access.OPEN_STATUSES:
        raise BlendArchived("This Blend is over.", details={"status": blend.status})
    if access.member_of(db, blend.id, user) is not None:
        raise Conflict("You're already in this Blend.", details={"blend_id": str(blend.id)})
    if consent_version != blend.consent_version:
        raise BlendConsentRequired(
            "The Blend asks for something else by now. Look at it again before you join.",
            details={"consent_version": blend.consent_version},
        )
    service.check_room(db, blend, role)
    member = BlendMember(
        blend_id=blend.id, user_id=user.id, role=role, color=next_color(db, blend.id), joined_at=now
    )
    if choices.anonymous:
        member.id = uuid.uuid4()  # a UUIDv7 would say when they joined
    db.add(member)
    db.flush()
    consent.record(db, blend, member, as_viewer(choices) if role == "viewer" else choices, now=now)
    signals.send(
        db, blend, "member_joined", actor_id=user.id, member_id=member.id, participants=count(db, blend)
    )
    service.mark_dirty(db, [blend.id], "join", now=now)
    if consent.contributes(member):
        taste.ensure(db, [user.id])
    return member


# --- the ways out ---------------------------------------------------------------------------------------------------


def end(
    db: Session,
    blend: Blend,
    member: BlendMember,
    *,
    status: str = "left",
    actor_id: uuid.UUID | None = None,
    keep_playlist: bool = True,
    remove_tracks: bool = False,
    now: datetime | None = None,
) -> None:
    """End a membership, whoever it is and whoever asks (no checks; the Blend's row is locked): the steps every way out
    takes, in this order: the kept playlist, what was theirs, what follows from it, the playlist's refresh, their
    profile. An owner's Blend passes to someone else, or goes with them. People use :func:`leave` and :func:`remove`; this
    is for deleted accounts and for Sonara Vault, when an older backup brought a membership back that had ended."""
    from sonara.services.blend import curation, invitations, kept, taste

    now = now or utcnow()
    owner = member.role == "owner"
    kept.release(db, member, remove=not keep_playlist)
    invitations.withdraw_from(db, blend, member, now=now)
    user_id = erase(db, blend, member, status=status, now=now)
    added = remove_tracks and _remove_added(db, blend, member)
    if owner:
        member.role = "participant"  # there is one owner: the next
        db.flush()
        if succeed(db, blend, now=now) is None:
            return  # nobody left who may run it: the Blend is gone, and everyone in it was told
    signals.send(
        db, blend, "member_removed" if status == "removed" else "member_left",
        actor_id=actor_id, member_id=member.id, user_id=user_id, participants=count(db, blend),
    )  # fmt: skip
    if added and blend.current_snapshot_id is not None:
        curation.apply(db, blend)
    service.mark_dirty(db, [blend.id], "leave", now=now)
    clean_up_later(db, blend, member)
    if user_id is not None:
        taste.drop_unused(db, user_id)


def clean_up_later(db: Session, blend: Blend, member: BlendMember) -> None:
    """Have :func:`clear` run once more when the jobs that run now have ended."""
    jobs.create_or_get(
        db, "member_cleanup", blend_id=blend.id, job_key=f"member_cleanup:{member.id}",
        params={"member_id": str(member.id)},
    )  # fmt: skip


def _remove_added(db: Session, blend: Blend, member: BlendMember) -> bool:
    """Take back the tracks someone added by hand (pins stay: they keep a track that was in the playlist anyway)."""
    return bool(
        _rows(
            db.execute(
                delete(BlendCurated).where(
                    BlendCurated.blend_id == blend.id,
                    BlendCurated.member_id == member.id,
                    BlendCurated.kind == "added",
                )
            )
        )
    )


def leave(
    db: Session, blend: Blend, member: BlendMember, *, keep_playlist: bool = True, remove_tracks: bool = False
) -> None:
    """Leave (also an archived Blend). The owner can't (BlendOwnerMustTransfer). ``keep_playlist``: their kept copy
    stays as an ordinary playlist; ``remove_tracks``: tracks they added go too (otherwise they stay without a name)."""
    _there(db, blend, member)
    if member.role == "owner":
        raise BlendOwnerMustTransfer(
            "You own this Blend. Hand it over to someone or delete it before you leave."
        )
    end(db, blend, member, actor_id=member.user_id, keep_playlist=keep_playlist, remove_tracks=remove_tracks)


def remove(
    db: Session, blend: Blend, member: BlendMember, *, actor: User, remove_tracks: bool = False
) -> None:
    """Remove someone else: what leaving does, and ``member_removed``. Guests too. Links that are open end as well, or
    the person could come straight back with one."""
    from sonara.services.blend import guests, invitations

    _there(db, blend, member)
    granted = _acting(db, blend, actor)
    if member.id == granted.member_id:
        raise Conflict("That's you. Leave the Blend instead.")
    _check_manages(granted, member)
    if member.kind == "guest":
        guests.revoke(db, blend, member, actor=actor)
        return
    invitations.close_links(db, blend)
    end(db, blend, member, status="removed", actor_id=actor.id, remove_tracks=remove_tracks)


def on_user_deleted(db: Session, user: User) -> None:
    """Called by ``accounts.delete_user`` before the account goes (and when demo guests are purged, and when Sonara
    Vault deletes an account again that an older backup brought back): their Blends pass to someone else
    (:func:`succeed`) or go, their memberships end like any other. Works while Blend is off. Their profiles, invitations
    and consent records go with the account."""
    ids = db.scalars(
        select(BlendMember.blend_id)
        .where(BlendMember.user_id == user.id, BlendMember.status == "active")
        .order_by(BlendMember.blend_id)
    ).all()
    now = utcnow()
    for blend_id in ids:
        blend = service.get_any(db, blend_id)
        member = db.scalar(
            select(BlendMember)
            .where(
                BlendMember.blend_id == blend_id,
                BlendMember.user_id == user.id,
                BlendMember.status == "active",
            )
            .execution_options(populate_existing=True)
        )
        if member is not None:
            end(db, blend, member, actor_id=user.id, now=now)


def on_account_switched(db: Session, user: User) -> None:
    """An account was turned off or on again (``accounts.update_user``). Its place in every Blend waits: while it's off
    the person isn't listed, isn't counted in votes and nothing about them is read (``access.members``). The playlists
    of their Blends have to follow."""
    ids = db.scalars(
        select(BlendMember.blend_id).where(
            BlendMember.user_id == user.id, BlendMember.status == "active", BlendMember.role != "viewer"
        )
    ).all()
    if ids:
        service.mark_dirty(db, ids, "join" if user.is_active else "leave")


@jobs.handler("member_cleanup")
def _cleanup(ctx: jobs.JobContext) -> dict[str, Any]:
    """Delete what a job wrote about someone after they left (:func:`clear` once more). It waits for the jobs of this
    Blend that were running at that time. Nothing in it says whose membership it was."""
    db = ctx.db
    member_id = uuid.UUID(str(ctx.params["member_id"]))
    blend = ctx.lock_blend()
    member = db.get(BlendMember, member_id, populate_existing=True)
    if member is None or member.blend_id != blend.id or member.status == "active" or member.left_at is None:
        return {"rows": 0}
    running = db.scalar(
        select(BlendJob.id)
        .where(BlendJob.blend_id == blend.id, BlendJob.id != ctx.job.id, BlendJob.kind != "member_cleanup",
               BlendJob.status.in_(registry.ACTIVE_JOB_STATUSES), BlendJob.started_at <= member.left_at)
        .limit(1)
    )  # fmt: skip
    if running is not None and utcnow() < member.left_at + CLEANUP_PATIENCE:
        ctx.wait("running_jobs", retry_in=CLEANUP_RETRY)
    return {"rows": clear(db, blend.id, member_id)}


# --- roles and weights ----------------------------------------------------------------------------------------------


def roles_for(granted: access.Access, *, inviting: bool = False) -> tuple[str, ...]:
    """The roles someone with this access may give: to a participant (``manage_members``), or with an invitation
    (``invite``). Curators need ``manage_members`` either way, administrators ``manage_admins``. Never ``owner``
    (:func:`transfer`) or ``guest``."""
    if not (granted.invite if inviting else granted.manage_members):
        return ()
    roles = ["participant", "viewer"]
    if granted.manage_members:
        roles.insert(0, "curator")
    if granted.manage_admins:
        roles.insert(0, "administrator")
    return tuple(roles)


def removable(granted: access.Access, member: BlendMember) -> bool:
    """Whether someone with this access may remove ``member`` (or change their role)."""
    return (
        granted.manage_members
        and member.id != granted.member_id
        and member.role != "owner"
        and (member.role != "administrator" or granted.manage_admins)
    )


def _check_manages(granted: access.Access, member: BlendMember) -> None:
    if member.role == "owner":
        raise Forbidden("The owner can't be removed or given another role.", details={"role": "owner"})
    need = "manage_admins" if member.role == "administrator" else "manage_members"
    if not granted.can(need):
        raise _forbidden(granted, need)


def _forbidden(granted: access.Access, need: str) -> Forbidden:
    return Forbidden("You can't do that in this Blend.", details={"need": need, "role": granted.role})


def _acting(db: Session, blend: Blend, actor: User) -> access.Access:
    """What ``actor`` may do in the Blend now (NotFound when they aren't in it)."""
    mine = access.member_of(db, blend.id, actor)
    if mine is None:
        raise NotFound("This Blend doesn't exist or you're not in it.")
    return access.access_of(blend, mine, actor.permission_codes)


def _there(db: Session, blend: Blend, member: BlendMember) -> None:
    """The membership as it is now that the Blend's row is locked; NotFound when it ended meanwhile."""
    db.flush()
    db.refresh(member)
    if member.blend_id != blend.id or member.status != "active":
        raise NotFound("This person isn't in the Blend.")


def target(db: Session, blend: Blend, member_id: uuid.UUID) -> BlendMember:
    """Someone in the Blend by member id, also while their account is turned off (NotFound otherwise)."""
    member = db.scalar(
        select(BlendMember).where(
            BlendMember.id == member_id, BlendMember.blend_id == blend.id, BlendMember.status == "active"
        )
    )
    if member is None:
        raise NotFound("This person isn't in the Blend.")
    return member


def away(db: Session, blend: Blend) -> list[tuple[BlendMember, str]]:
    """People whose account is turned off, with their name: their place in the Blend is kept (``access.members`` leaves
    them out). Only for those who manage the Blend's people, so they can free the place."""
    rows = db.execute(
        select(BlendMember, User.display_name)
        .join(User, User.id == BlendMember.user_id)
        .where(BlendMember.blend_id == blend.id, BlendMember.status == "active", User.is_active.is_(False))
        .order_by(BlendMember.joined_at, BlendMember.id)
    ).all()
    return [(member, name) for member, name in rows]


def change_role(
    db: Session, blend: Blend, member: BlendMember, role: str, *, actor: User, now: datetime | None = None
) -> bool:
    """Give someone another role; returns whether it changed. Making someone a viewer stops using their taste, their
    choices stay as they were. Someone who joined as a viewer agreed to share nothing: as a participant they still share
    nothing until they choose (``consent.outdated`` asks them)."""
    _there(db, blend, member)
    granted = _acting(db, blend, actor)
    if member.id == granted.member_id:
        raise Conflict("You can't change your own role.")
    _check_manages(granted, member)
    if member.kind == "guest":
        raise ValidationFailed({"role": ["Guests stay guests. Someone with an account can be invited."]})
    if role not in JOIN_ROLES:
        raise ValidationFailed({"role": ["Choose administrator, curator, participant or viewer."]})
    if role not in roles_for(granted):
        raise _forbidden(granted, "manage_admins")
    before = member.role
    if role == before:
        return False
    if before == "viewer":
        _check_place(db, blend, member)
        if not config.Sharing.read(member.sharing).contributes:
            member.consent_version = 0
    member.role = role
    if role == "viewer":
        member.weight = None
    db.flush()
    signals.send(db, blend, "role_changed", actor_id=actor.id, member_id=member.id, before=before, after=role)
    if "viewer" in (before, role):  # whose taste counts is different now
        service.mark_dirty(db, [blend.id], "rules", now=now)
        _profiles_changed(db, member)
    return True


def _check_place(db: Session, blend: Blend, member: BlendMember) -> None:
    """Room for a viewer to take part (they have a place already, a Duo's two may be taken)."""
    limit = service.capacity(blend, config.settings(db))
    taking_part = db.scalar(
        select(func.count())
        .select_from(BlendMember)
        .where(BlendMember.blend_id == blend.id, BlendMember.status == "active", BlendMember.role != "viewer",
               BlendMember.id != member.id)
    )  # fmt: skip
    if (taking_part or 0) >= limit:
        raise BlendFull("A Duo is for two people. Change its type to let more people in." if blend.type == "duo"
                        else f"This Blend is full: this server allows {limit} people in one.")  # fmt: skip


def _profiles_changed(db: Session, member: BlendMember) -> None:
    """What is read of the person is different now: get it built, drop what nothing reads anymore."""
    from sonara.services.blend import taste

    if member.user_id is None:
        return
    if consent.contributes(member):
        taste.ensure(db, [member.user_id])
    taste.drop_unused(db, member.user_id)


def set_weight(
    db: Session,
    blend: Blend,
    member: BlendMember,
    weight: float | None,
    *,
    actor: User,
    now: datetime | None = None,
) -> bool:
    """How much someone counts with the weighting ``custom``: 0 (not at all) to 10, 1 or None like everyone else. One
    of the Blend's settings (``configure``). Returns whether it changed."""
    _there(db, blend, member)
    granted = _acting(db, blend, actor)
    if not granted.configure:
        raise _forbidden(granted, "configure")
    if member.role == "viewer":
        raise ValidationFailed({"weight": ["Nothing about a viewer is used, so they have no weight."]})
    if weight is not None:
        if not 0 <= weight <= MAX_WEIGHT:
            raise ValidationFailed({"weight": [f"Between 0 and {MAX_WEIGHT:g}."]})
        weight = round(float(weight), 2)
    if (1.0 if member.weight is None else round(member.weight, 2)) == (1.0 if weight is None else weight):
        return False
    member.weight = weight
    blend.version += 1
    db.flush()
    signals.send(db, blend, "updated", actor_id=actor.id, fields=("weights",))
    if blend.weighting == "custom":
        service.mark_dirty(db, [blend.id], "rules", now=now)
    return True


def transferable(member: BlendMember, user: User | None) -> bool:
    """Whether the Blend can be handed to them: they take part under their name and may run Blends on this server.
    Nobody without their name: whether it works would say something about their account, and so about who they are."""
    return (
        member.status == "active"
        and member.role in _SUCCESSION
        and not member.anonymous
        and user is not None
        and user.is_active
        and user.has_permission(access.PERMISSION)
    )


def transfer(db: Session, blend: Blend, to: BlendMember, *, actor: User) -> None:
    """Hand the Blend over to an active administrator, curator or participant who shows their name and may run Blends
    (also an archived one); it takes effect at once. The old owner stays as an administrator. Sends ``owner_changed``."""
    _there(db, blend, to)
    mine = access.member_of(db, blend.id, actor)
    if mine is None:
        raise NotFound("This Blend doesn't exist or you're not in it.")
    if mine.role != "owner":
        raise Forbidden(
            "Only the owner can hand the Blend over.", details={"need": "transfer", "role": mine.role}
        )
    if to.id == mine.id:
        raise ValidationFailed({"member_id": ["You already own this Blend."]})
    if not transferable(to, db.get(User, to.user_id) if to.user_id is not None else None):
        raise ValidationFailed(
            {
                "member_id": [
                    "Only someone who takes part under their name and may run Blends here can take it over."
                ]
            }
        )
    mine.role = "administrator"
    db.flush()  # one owner at a time (uq_blend_members_owner)
    to.role = "owner"
    blend.version += 1
    db.flush()
    signals.send(
        db,
        blend,
        "owner_changed",
        actor_id=actor.id,
        member_id=to.id,
        previous_member_id=mine.id,
        reason="transfer",
    )
    if blend.weighting == "host_priority":  # the host's taste counts most: that's someone else now
        service.mark_dirty(db, [blend.id], "rules")
