"""The consent gate (decisions §6.4, §8.3): the only way out of the stored taste profiles.

:func:`for_blend` answers "what may this Blend use of each participant, right now, for this purpose". Switches are applied
every time a profile is read, to what is stored: turning one off works at once, for everything that reads afterwards
(a generation that is running is stopped by ``service.mark_dirty``, see ``consent.change``). No role, setting or
permission goes around it.

What each switch removes while it's off (a profile is never changed in the table)::

    artists              artist shares, likes and dislikes
    tracks               single tracks and albums: affinities, likes and dislikes, album and version-type shares,
                         recent discoveries, forgotten favorites
    genres               genres, subgenres, decades, languages, moods, keys and sound; genre likes and dislikes
    history              everything from plays: the windows, each track's play parts and dates, habits, recent
                         discoveries, forgotten favorites; what was said (likes, ratings, interests, version
                         preferences) stays
    historical           what is older than 12 months: the ``earlier`` window and parts, dates before, forgotten
                         favorites
    statistics           every count and length about the person (None); confidence is rounded, so it doesn't tell one
    explicit_preference  ``versions.explicit`` (None)
    attribution          ``named`` is false (reasons and notes are written without their name)
    compatibility        they aren't in the answer for the purposes of that name; ``historical`` needs ``history`` too
    statistics, historical, modules
    private_sessions     the profile without plays from private sessions is read

A switch works on dimensions: with ``tracks`` off and ``artists`` on, the Blend knows which artists someone plays or likes,
not which of their tracks. ``history_from``: the profile built from that day on is read; while it doesn't exist the person
counts as ``missing``, the full one is never used instead. With artists, tracks and genres all off there is nothing to
read and the person isn't in the answer; neither are viewers, people who left, turned-off accounts and guests whose access
ended.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import replace
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Blend, BlendGuest, BlendMember, BlendTasteProfile
from sonara.services.blend import access, config, registry
from sonara.services.blend.taste.document import (
    DIMENSIONS,
    YEAR_DAYS,
    Basis,
    Habits,
    MemberTaste,
    Said,
    TasteProfile,
    TrackAffinity,
    VersionTaste,
    Window,
)

__all__ = ["allowing", "filtered", "for_blend", "for_members", "variant", "variants_in_use"]

# Warnings that only say something about plays.
_ABOUT_PLAYS = ("time_machine_off", "history_counting", "history_paused", "private_plays_unknown")

Variant = tuple[uuid.UUID, date | None, bool]  # (user_id, since, with_private)


def variant(member: BlendMember) -> Variant | None:
    """Which stored profile this membership reads: ``(user_id, since, with_private)`` (None: a guest has none)."""
    if member.user_id is None:
        return None
    sharing = config.Sharing.read(member.sharing)
    if not sharing.on("history"):  # nothing from plays is read: the plain one has everything that was said
        return (member.user_id, None, False)
    return (member.user_id, member.history_from, sharing.on("private_sessions"))


def variants_in_use(
    db: Session, user_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, set[tuple[date | None, bool]]]:
    """Which profiles each person's memberships read: ``{user_id: {(since, with_private)}}``. Someone who is only a
    viewer, shares nothing or is in no open Blend needs none (an empty set), so nothing is built for them and what is
    stored can go."""
    out: dict[uuid.UUID, set[tuple[date | None, bool]]] = {i: set() for i in user_ids}
    if not out:
        return out
    rows = db.scalars(
        select(BlendMember)
        .join(Blend, Blend.id == BlendMember.blend_id)
        .where(BlendMember.user_id.in_(list(out)), BlendMember.status == "active", BlendMember.role != "viewer",
               BlendMember.consented_at.is_not(None), Blend.status.in_(("active", "paused")))
    ).all()  # fmt: skip
    for member in rows:
        found = variant(member) if config.Sharing.read(member.sharing).contributes else None
        if found is not None:
            out[found[0]].add((found[1], found[2]))
    return out


def allowing(db: Session, blend: Blend, *switches: str) -> list[BlendMember]:
    """The participants (no viewers) who allow all of these switches now, in the order they joined: for reading something
    that isn't in a profile, such as someone's plays from the Blend (``"history", "statistics"``)."""
    unknown = set(switches) - set(registry.SWITCHES)
    if unknown:
        raise ValueError(f"unknown Blend switches {sorted(unknown)}")
    return [
        m
        for m in access.members(db, blend.id)
        if m.role != "viewer" and m.consented_at is not None and config.Sharing.read(m.sharing).on(*switches)
    ]


def for_blend(
    db: Session, blend: Blend, *, purpose: str, today: date | None = None
) -> dict[uuid.UUID, MemberTaste]:
    """``{member id: MemberTaste}`` of everyone whose taste this Blend may use for ``purpose``
    (``registry.PURPOSES``), in the order they joined. See the module for what their switches remove. Reads stored
    profiles only (``taste.ensure`` gets them built); someone whose profile isn't there yet is in the answer with
    ``missing``, an empty profile and no confidence."""
    return for_members(db, access.members(db, blend.id), purpose=purpose, today=today)


def for_members(
    db: Session, members: Iterable[BlendMember], *, purpose: str, today: date | None = None
) -> dict[uuid.UUID, MemberTaste]:
    """:func:`for_blend` for memberships that were already read with ``access.members`` (which leaves out turned-off
    accounts; this doesn't check them again)."""
    if purpose not in registry.PURPOSES:
        raise ValueError(f"unknown purpose {purpose!r} (one of {', '.join(registry.PURPOSES)})")
    today = today or utcnow().date()
    chosen: list[tuple[BlendMember, config.Sharing]] = []
    for member in members:
        sharing = config.Sharing.read(member.sharing)
        if member.status != "active" or member.role == "viewer" or member.consented_at is None:
            continue
        if sharing.contributes and sharing.on(*registry.PURPOSES[purpose]):
            chosen.append((member, sharing))
    stored = _stored(db, {v for member, _ in chosen if (v := variant(member)) is not None})
    guests = _guests(db, [m.id for m, _ in chosen if m.kind == "guest"])
    out: dict[uuid.UUID, MemberTaste] = {}
    for member, sharing in chosen:
        profile: TasteProfile | None
        stale = False
        wanted = variant(member)
        if wanted is not None:
            profile, stale = stored.get(wanted, (None, False))
        elif member.id in guests:
            from sonara.services.blend import taste

            profile = taste.from_guest(db, guests[member.id])
        else:
            continue
        out[member.id] = _member_taste(member, sharing, profile, stale=stale, purpose=purpose, today=today)
    return out


def _guests(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, BlendGuest]:
    if not ids:
        return {}
    now = utcnow()
    return {
        g.member_id: g
        for g in db.scalars(select(BlendGuest).where(BlendGuest.member_id.in_(ids)))
        if g.revoked_at is None and g.expires_at > now
    }


def _stored(db: Session, wanted: set[Variant]) -> dict[Variant, tuple[TasteProfile, bool]]:
    """The stored profiles of these variants that can be used, and whether each is stale."""
    if not wanted:
        return {}
    found: dict[Variant, tuple[TasteProfile, bool]] = {}
    for row in db.scalars(
        select(BlendTasteProfile).where(BlendTasteProfile.user_id.in_({v[0] for v in wanted}))
    ):
        key = (row.user_id, row.since, row.with_private)
        if key not in wanted or not row.data:  # (while it's being built again, the last one still counts)
            continue
        try:
            profile = TasteProfile.from_json(row.data)
        except (ValueError, KeyError, TypeError):
            continue  # an older shape: missing until it's built again
        if profile.since != row.since or profile.with_private != row.with_private:
            continue  # never a profile with more in it than its row says
        found[key] = (profile, row.stale_since is not None or row.status == "failed")
    return found


def _member_taste(
    member: BlendMember,
    sharing: config.Sharing,
    profile: TasteProfile | None,
    *,
    stale: bool,
    purpose: str,
    today: date,
) -> MemberTaste:
    seen = filtered(profile or TasteProfile(), sharing, today=today)
    if profile is None:
        confidence = 0.0
    elif sharing.on("statistics"):
        confidence = seen.confidence
    else:  # from the counts before they were removed, to one decimal
        exact = filtered(profile, sharing, today=today, counts=True).confidence
        confidence = max(0.1, round(exact, 1)) if exact > 0 else 0.0
    warnings: list[str] = []
    if profile is None or stale:
        warnings.append("stale_profile")
    if profile is not None and confidence < 0.5:
        warnings.append("no_history" if seen.empty else "limited_history")
    warnings += [w for w in seen.basis.warnings if w not in warnings]
    module = purpose == "module"
    return MemberTaste(
        member_id=member.id,
        user_id=None if module else member.user_id,
        kind=member.kind,
        role="participant" if module else member.role,
        profile=seen,
        sharing=frozenset(name for name in registry.SWITCHES if sharing.on(name)),
        weight=member.weight,
        anonymous=member.anonymous,
        named=sharing.on("attribution") and not member.anonymous and not module,
        stale=stale,
        missing=profile is None,
        confidence=confidence,
        warnings=tuple(warnings),
    )


# --- applying the switches ------------------------------------------------------------------------------------------


def _window(window: Window, sharing: config.Sharing, *, counts: bool) -> Window:
    kept = {d for d, switch in DIMENSIONS.items() if sharing.on(switch)}
    sound = sharing.on("genres")
    return Window(
        plays=window.plays if counts else None,
        listened_ms=window.listened_ms if counts else None,
        recordings=window.recordings if counts else None,
        shares={d: dict(v) for d, v in window.shares.items() if d in kept},
        known={d: v for d, v in window.known.items() if d in kept},
        sound=dict(window.sound) if sound else {},
        sound_known=window.sound_known if sound else 0.0,
    )


def _affinity(
    a: TrackAffinity, *, history: bool, historical: bool, counts: bool, year_start: date
) -> TrackAffinity | None:
    if not history:
        a = replace(a, now=0.0, year=0.0, earlier=0.0, plays=0, plays_year=0, completion=None, repeats=None,
                    first_on=None, last_on=None)  # fmt: skip
    elif not historical:
        a = replace(a, earlier=0.0, plays=a.plays_year, first_on=_not_before(a.first_on, year_start),
                    last_on=_not_before(a.last_on, year_start))  # fmt: skip
    if not (a.now or a.year or a.earlier or a.liked or a.rating is not None):
        return None  # only what was removed said anything about it
    return a if counts else replace(a, plays=None, plays_year=None)


def _not_before(day: date | None, first: date) -> date | None:
    return day if day is not None and day >= first else None


def _said(said: Said, sharing: config.Sharing) -> Said:
    tracks = sharing.on("tracks")
    return Said(
        tracks=list(said.tracks) if tracks else [],
        albums=list(said.albums) if tracks else [],
        artists=list(said.artists) if sharing.on("artists") else [],
        genres=list(said.genres) if sharing.on("genres") else [],
    )


def filtered(
    profile: TasteProfile, sharing: config.Sharing, *, today: date, counts: bool | None = None
) -> TasteProfile:
    """A copy of ``profile`` with only what these switches allow (``counts``: instead of the ``statistics`` switch).
    Pure; ``for_blend`` is what others call."""
    history = sharing.on("history")
    historical = sharing.on("history", "historical")
    tracks = sharing.on("tracks")
    if counts is None:
        counts = sharing.on("statistics")
    year_start = today - timedelta(days=YEAR_DAYS)
    empty = Window() if counts else Window(plays=None, listened_ms=None, recordings=None)
    windows = {
        name: _window(window, sharing, counts=counts)
        if (historical if name == "earlier" else history)
        else replace(empty, shares={}, known={}, sound={})
        for name, window in profile.windows.items()
    }
    affinities: list[TrackAffinity] = []
    for a in profile.affinities if tracks else []:
        kept = _affinity(a, history=history, historical=historical, counts=counts, year_start=year_start)
        if kept is not None:
            affinities.append(kept)
    affinities.sort(key=lambda a: (-a.score, a.key))
    likes = _said(profile.likes, sharing)
    basis = profile.basis
    first_on, last_on = (basis.first_on, basis.last_on) if history else (None, None)
    if not historical:
        last_on = _not_before(last_on, year_start)
        first_on = max(first_on, year_start) if first_on is not None and last_on is not None else None
    plays = (basis.plays if historical else basis.plays_year) if history else 0
    said = basis.likes or 0
    if not sharing.on("artists", "tracks", "genres"):
        said = min(said, likes.count)
    habits = profile.habits if history else Habits()
    return TasteProfile(
        windows=windows,
        chosen=_window(profile.chosen, sharing, counts=counts),
        affinities=affinities,
        likes=likes,
        dislikes=_said(profile.dislikes, sharing),
        versions=VersionTaste(
            mode=profile.versions.mode,
            preferred_types=list(profile.versions.preferred_types),
            excluded_types=list(profile.versions.excluded_types),
            explicit=profile.versions.explicit if sharing.on("explicit_preference") else None,
        ),
        habits=replace(habits) if counts else replace(habits, plays_per_day=None),
        discovered=[replace(d) for d in profile.discovered] if history and tracks else [],
        forgotten=[replace(f, plays=f.plays if counts else None) for f in profile.forgotten]
        if historical and tracks
        else [],
        basis=Basis(
            source=basis.source if history else "chosen",
            plays=plays if counts else None,
            plays_year=(basis.plays_year if history else 0) if counts else None,
            likes=said if counts else None,
            first_on=first_on,
            last_on=last_on,
            imported=basis.imported and history,
            warnings=[w for w in basis.warnings if history or w not in _ABOUT_PLAYS],
        ),
        since=profile.since if history else None,
        with_private=profile.with_private and history,
    )
