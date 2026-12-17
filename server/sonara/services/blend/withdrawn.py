"""Taking people out of what is stored about a Blend (§57.27; builder BX): recaps, influence, what the ledger notes about
them (what modules said included), challenges and reconstructed playlists.

Everything is filtered again whenever it's read, so a switch that is turned off works at once, for whoever looks. This
deletes the rest of it, so nothing comes back when the switch is turned on again and nothing stays behind when someone
leaves:

* :func:`settle` after somebody changed their choices, left, was removed or became a viewer (signals);
* :func:`history_deleted` when somebody deletes their listening history (``privacy._delete_history``, and Vault when it
  repeats that after a restore).

Accounts that are only turned off keep theirs: they're left out while they are.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendInfluence, BlendLedgerEntry, BlendMember, BlendRecap
from sonara.services.blend import config, influence, ledger, period, recaps, signals

__all__ = ["history_deleted", "settle", "settle_recaps"]

# What each part of a recap needs people to allow
RECAP_PARTS: dict[str, tuple[str, ...]] = {
    "members": ("history", "statistics"),
    "contributed": ("statistics",),
    "likes": (),
    "forgotten": ("history", "statistics", "tracks"),
}
FROM_PLAYS = ("first_play", "later_play", "artist_growth", "genre_growth")  # influence that rests on plays


def _sharing(member: BlendMember | None) -> config.Sharing | None:
    """What someone allows (None: they don't take part anymore)."""
    if member is None or member.status != "active" or member.role == "viewer":
        return None
    return config.Sharing.read(member.sharing) if member.consented_at is not None else None


def _everyone(db: Session, blend: Blend) -> dict[uuid.UUID, config.Sharing]:
    rows = db.scalars(select(BlendMember).where(BlendMember.blend_id == blend.id))
    return {m.id: sharing for m in rows if (sharing := _sharing(m)) is not None}


# --- recaps ---------------------------------------------------------------------------------------------------------


def settle_recaps(db: Session, blend: Blend) -> None:
    """Take everyone out of the Blend's recaps who doesn't allow them anymore."""
    present = _everyone(db, blend)
    allowed = {
        part: {str(i) for i, sharing in present.items() if sharing.on(*switches)}
        for part, switches in RECAP_PARTS.items()
    }
    for recap in db.scalars(select(BlendRecap).where(BlendRecap.blend_id == blend.id)):
        data = recap.data or {}
        mentioned = {
            "members": set(data.get("members") or {}),
            "contributed": set(data.get("contributed") or {}),
            "likes": {m for who in (data.get("likes") or {}).values() for m in who},
            "forgotten": {m for f in data.get("forgotten") or [] for m in f["members"]},
        }
        recaps.strip(recap, {part: ids - allowed[part] for part, ids in mentioned.items()})
    db.flush()


# --- influence ------------------------------------------------------------------------------------------------------


def _delete_influence(
    db: Session, blend_id: uuid.UUID, listener: uuid.UUID, kinds: Collection[str], *, since: datetime | None = None
) -> None:  # fmt: skip
    """Delete a listener's rows of these kinds, and the "became a favorite" ones that only rested on them."""
    mine = [BlendInfluence.blend_id == blend_id, BlendInfluence.listener_id == listener]
    late = [BlendInfluence.occurred_on >= since.date()] if since is not None else []
    db.execute(
        delete(BlendInfluence)
        .where(*mine, BlendInfluence.kind.in_(kinds), *late)
        .execution_options(synchronize_session="fetch")
    )
    grounds = (
        select(BlendInfluence.subject_key)
        .where(*mine, BlendInfluence.kind.in_(("first_play", "later_play", "liked")))
        .scalar_subquery()
    )
    db.execute(
        delete(BlendInfluence)
        .where(*mine, BlendInfluence.kind == "personal_favorite", BlendInfluence.subject_key.notin_(grounds))
        .execution_options(synchronize_session="fetch")
    )


def _settle_influence(db: Session, blend: Blend, member: BlendMember, sharing: config.Sharing | None) -> None:
    """Delete what someone doesn't allow anymore, as a listener and as the one something came from."""
    off = [
        k for k, needs in influence.KINDS.items() if sharing is None or not sharing.on("statistics", *needs)
    ]
    if member.history_from is not None:  # nobody's first play is known without everything before it
        off += [k for k in ("first_play", "later_play") if k not in off]
    if off:
        _delete_influence(db, blend.id, member.id, off)
    named = sharing is not None and sharing.on("attribution") and not member.anonymous
    silent = [
        k
        for k, switch in influence.INTRODUCER.items()
        if not named or sharing is None or not sharing.on(switch)
    ]
    if not silent:
        return
    db.execute(
        update(BlendInfluence)
        .where(
            BlendInfluence.blend_id == blend.id,
            BlendInfluence.kind.in_(silent),
            BlendInfluence.introducer_ids.contains([member.id]),
        )
        .values(introducer_ids=func.array_remove(BlendInfluence.introducer_ids, member.id))
        .execution_options(synchronize_session="fetch")
    )
    db.execute(
        delete(BlendInfluence)
        .where(BlendInfluence.blend_id == blend.id, func.cardinality(BlendInfluence.introducer_ids) == 0)
        .execution_options(synchronize_session="fetch")
    )


# --- what the ledger notes about people --------------------------------------------------------------------------------


def _settle_ledger(db: Session, blend: Blend, member: BlendMember, sharing: config.Sharing | None) -> None:
    if sharing is None or not sharing.on("statistics", "history"):
        ledger.forget(db, blend.id, "taste_shift", member.id)
    for dimension, kind in (("artists", "shared_artist"), ("genres", "shared_genre")):
        if sharing is not None and sharing.on(dimension):
            continue
        # looked at again later, what they like then is what they come with
        ledger.forget(db, blend.id, f"{kind}_seen", member.id)
        for row in db.scalars(
            select(BlendLedgerEntry).where(
                BlendLedgerEntry.blend_id == blend.id,
                BlendLedgerEntry.kind == kind,
                BlendLedgerEntry.data["members"].contains([str(member.id)]),
            )
        ):
            row.data = {**row.data, "members": [m for m in row.data["members"] if m != str(member.id)]}
    db.flush()


# --- all of it --------------------------------------------------------------------------------------------------------


def settle(db: Session, blend: Blend, member_id: uuid.UUID) -> None:
    """Delete what one person doesn't allow anymore, by what their membership says now."""
    from sonara.services.blend import challenges, module_cards, reconstruct

    member = db.get(BlendMember, member_id)
    if member is None or member.blend_id != blend.id:
        return
    sharing = _sharing(member)
    _settle_influence(db, blend, member, sharing)
    _settle_ledger(db, blend, member, sharing)
    module_cards.settle(db, blend)
    settle_recaps(db, blend)
    challenges.settle(db, blend)
    reconstruct.settle(db, blend)


@signals.on("consent_changed", "member_left", "member_removed", order=200)
def _changed(
    db: Session, blend: Blend, data: signals.ConsentChanged | signals.MemberLeft | signals.MemberRemoved
) -> None:
    # Not only when a switch was turned off: somebody who wants to be anonymous or chose a later start day changed
    # their mind too, and ``lowered`` doesn't have that.
    settle(db, blend, data.member_id)


@signals.on("role_changed", order=200)
def _became_viewer(db: Session, blend: Blend, data: signals.RoleChanged) -> None:
    """Nothing about a viewer is used."""
    if data.after == "viewer":
        settle(db, blend, data.member_id)


def history_deleted(db: Session, user_id: uuid.UUID, *, since: datetime | None = None) -> None:
    """Somebody deleted their listening history (``since`` None: all of it): what Blends had counted from it goes. Recaps
    that are over and touch the time are made again from what is left when someone looks."""
    from sonara.services.blend import challenges, module_cards, reconstruct

    rows = db.execute(
        select(Blend, BlendMember)
        .join(BlendMember, BlendMember.blend_id == Blend.id)
        .where(BlendMember.user_id == user_id, BlendMember.status == "active")
    ).all()
    for blend, member in rows:
        _delete_influence(db, blend.id, member.id, FROM_PLAYS, since=since)
        db.execute(
            update(BlendInfluence)
            .where(BlendInfluence.blend_id == blend.id, BlendInfluence.listener_id == member.id)
            .values(evidence=BlendInfluence.evidence.op("-")("plays"))
            .execution_options(synchronize_session="fetch")
        )
        ledger.forget(db, blend.id, "taste_shift", member.id)
        module_cards.settle(db, blend, without=member.id)
        gone = {str(member.id)}
        for recap in db.scalars(select(BlendRecap).where(BlendRecap.blend_id == blend.id)):
            touched = period.known(blend, recap.kind, recap.period_key)
            if since is None or touched is None or touched.end > since:
                recaps.strip(
                    recap, {"members": gone, "contributed": set(), "likes": set(), "forgotten": gone}
                )
                recap.finalized = False
        challenges.history_deleted(db, blend, member)
        reconstruct.settle(db, blend, without=member.id)
    db.flush()
