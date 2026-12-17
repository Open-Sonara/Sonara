"""What participants say about recordings, for one Blend only (decisions §9.1; builder BV): reactions, "more like this",
vetoes and votes on proposals. ``voting`` decides what follows from it.

* **It stays here.** Nothing touches a person's favorites, ratings, hides or Discover, unless they tick "also for my own
  recommendations" (:func:`apply_globally`), once, as them. Playing or skipping a track is never turned into feedback.
* **Without a name.** A vote is anonymous when the person asks for it, and always when they are anonymous in this Blend or
  don't share their name. Such a vote is stored at once (its author sees it) but counts, shows and has consequences only
  from the next tick on (``held``, ``next_value``; :func:`publish`), so nobody can tell from the moment who it was. The
  request says nothing to anybody: no signal, no changed Blend, no log line.
* **Who said what** (:func:`named`) is told for votes given with a name by people who share theirs now. Where naming
  some would leave no doubt about who cast the hidden ones, nobody is named for that recording.

Functions take a membership, not an account, so guests use them too. They expect the Blend's row to be locked, flush and
don't commit.

**Whoever else queries** ``BlendFeedback`` starts from :func:`counting` and takes ``value``: a vote that waits, and what one
is about to change to (``next_value``), are for its author only (:func:`own`).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import Blend, BlendFeedback, BlendMember, ExternalRecording, User
from sonara.services.blend import config, recordings, voting
from sonara.services.blend.naming import People
from sonara.services.blend.recordings import Recording
from sonara.services.timemachine import keys as keys_of

__all__ = [
    "VALUES",
    "Anonymity",
    "Steering",
    "anonymity",
    "apply_globally",
    "ballots",
    "counting",
    "give",
    "hidden",
    "named",
    "own",
    "publish",
    "rule_out",
    "steering",
    "take_all_back",
]

VALUES: dict[str, tuple[str, ...]] = {
    "reaction": ("like", "love", "dislike", "skip"),
    "steer": ("more", "less"),
    "veto": ("veto",),
    "approval": ("approve", "reject"),
}
_CLEARED = "cleared"


def counting(blend_id: uuid.UUID, *aspects: str, named: bool = False) -> ColumnElement[bool]:
    """The votes of a Blend that count now, as a condition: without those that wait for the next tick (of ``aspects``, of all
    without any). ``named``: only those given with a name; the person's switches are still the caller's to check."""
    where = [BlendFeedback.blend_id == blend_id, BlendFeedback.held.is_(False)]
    if aspects:
        where.append(BlendFeedback.aspect.in_(aspects))
    if named:
        where.append(BlendFeedback.anonymous.is_(False))
    return and_(*where)


# --- giving it ---------------------------------------------------------------------------------------------------------


def hidden(member: BlendMember) -> bool:
    """Whether everything this person says here is without their name."""
    return member.anonymous or not config.Sharing.read(member.sharing).on("attribution")


def give(
    db: Session,
    blend: Blend,
    member: BlendMember,
    what: Recording,
    aspect: str,
    value: str | None,
    *,
    anonymous: bool = False,
    unnamed: bool = False,
    now: datetime | None = None,
) -> bool:
    """Store what ``member`` says about ``what`` (``value`` None: take it back) and draw the consequences. The caller
    checked that they may vote. ``unnamed``: without their name even where the Blend takes no anonymous votes (it would
    tell who suggested a track). Returns whether others see it now; False: with the next tick, or nothing changed."""
    now = now or utcnow()
    _check_value(aspect, value)
    key = recordings.canonical(db, [what.recording_key])[what.recording_key]
    row = _row(db, blend, member, key, aspect)
    if value is None:
        return _take_back(db, blend, member, [row] if row is not None else [], now)
    rules = config.load(blend).voting
    _check_rules(db, blend, member, rules, key, aspect, anonymous)
    quiet = anonymous or unnamed or hidden(member)
    if row is None:
        columns = {**what.columns(), "recording_key": key, "track_id": keys_of.track_id(key) or what.track_id}
        row = BlendFeedback(blend_id=blend.id, member_id=member.id, aspect=aspect, value=value, anonymous=quiet,
                            held=quiet, **columns)  # fmt: skip
        db.add(row)
    elif not quiet:
        if (row.value, row.anonymous, row.held, row.next_value) == (value, False, False, None):
            return False
        row.value, row.anonymous, row.held, row.next_value = value, False, False, None
    elif row.held:
        row.value = value
    elif value == row.value:  # the same, but without their name from now on
        row.anonymous, row.next_value = True, None
    else:  # what they said before stays as it is, also with their name, until this counts
        row.next_value = value
    if quiet and not row.held:
        _keep_date(row)
    else:
        row.updated_at = now
    db.flush()
    if quiet:
        if row.held or row.next_value is not None:
            voting.hold(db, blend)
        return False
    voting.settle(db, blend, [key], actor_id=member.user_id, now=now)
    return True


def _keep_date(row: BlendFeedback) -> None:
    """Statistics and recaps count votes by their date: it moves with the value, not when a change starts to wait."""
    flag_modified(row, "updated_at")  # otherwise the column's ``onupdate`` would set it


def _check_value(aspect: str, value: str | None) -> None:
    if aspect not in VALUES:
        raise ValidationFailed({"aspect": [f"one of {', '.join(VALUES)}"]})
    if value is not None and value not in VALUES[aspect]:
        raise ValidationFailed({"value": [f"one of {', '.join(VALUES[aspect])}"]})


def _check_rules(
    db: Session,
    blend: Blend,
    member: BlendMember,
    rules: config.Voting,
    key: str,
    aspect: str,
    anonymous: bool,
) -> None:
    """Votes and vetoes only where they decide something: a button that does nothing would be a lie."""
    if aspect not in ("veto", "approval"):
        return
    wanted = voting.REMOVAL_RULES if aspect == "veto" else voting.APPROVAL_RULES
    if not rules.enabled or rules.rule not in wanted:
        raise ValidationFailed({"aspect": ["this Blend has no vetoes" if aspect == "veto"
                                           else "this Blend doesn't vote on tracks"]})  # fmt: skip
    if aspect == "approval" and rules.rule == "host" and member.role != "owner":
        raise Forbidden("In this Blend the host decides.")
    if not voting.standings(db, blend, [key])[key].in_scope:
        about = {"suggestions": "suggestions", "discoveries": "suggestions and discoveries"}[rules.applies_to]
        raise ValidationFailed({"recording_key": [f"this Blend only votes on {about}"]})
    if anonymous and not rules.anonymous_vetoes and not hidden(member):
        raise ValidationFailed({"anonymous": ["this Blend doesn't take anonymous votes"]})


def _row(db: Session, blend: Blend, member: BlendMember, key: str, aspect: str) -> BlendFeedback | None:
    """The person's own row on this recording: under its key, or an older one from before it was in the library (that
    one moves to the track's key)."""
    rows = list(
        db.scalars(
            select(BlendFeedback)
            .where(BlendFeedback.blend_id == blend.id, BlendFeedback.member_id == member.id,
                   BlendFeedback.aspect == aspect,
                   in_values(BlendFeedback.recording_key, recordings.variants(db, [key])))
            .order_by(BlendFeedback.recording_key != key, BlendFeedback.updated_at.desc())
        )
    )  # fmt: skip
    if not rows:
        return None
    for extra in rows[1:]:
        db.delete(extra)
    if rows[0].recording_key != key:
        db.flush()
        rows[0].recording_key, rows[0].track_id = key, keys_of.track_id(key)
    return rows[0]


def take_all_back(
    db: Session, blend: Blend, member: BlendMember, aspect: str, *, now: datetime | None = None
) -> bool:
    """:func:`give` with None for everything ``member`` said of this ``aspect``."""
    rows = db.scalars(
        select(BlendFeedback)
        .where(BlendFeedback.blend_id == blend.id, BlendFeedback.member_id == member.id,
               BlendFeedback.aspect == aspect)
        .order_by(BlendFeedback.id)
    ).all()  # fmt: skip
    return _take_back(db, blend, member, rows, now or utcnow())


def _take_back(
    db: Session, blend: Blend, member: BlendMember, rows: Sequence[BlendFeedback], now: datetime
) -> bool:
    gone, waits = [], False
    for row in rows:
        if not row.held and (row.anonymous or hidden(member)):
            row.next_value, waits = _CLEARED, True
            _keep_date(row)
            continue
        if not row.held:  # otherwise nobody saw it
            gone.append(row.recording_key)
        db.delete(row)
    db.flush()
    if waits:
        voting.hold(db, blend)
    if gone:
        voting.settle(db, blend, gone, actor_id=member.user_id, now=now)
    return bool(gone)


def publish(db: Session, blend: Blend) -> list[str]:
    """Let the held votes of a Blend count (the tick). Returns the recordings they are about."""
    rows = db.scalars(
        select(BlendFeedback)
        .where(BlendFeedback.blend_id == blend.id,
               or_(BlendFeedback.held.is_(True), BlendFeedback.next_value.is_not(None)))
        .with_for_update()
    ).all()  # fmt: skip
    for row in rows:
        if row.next_value == _CLEARED:
            db.delete(row)
            continue
        if row.next_value is not None:
            row.value, row.next_value = row.next_value, None
        row.held, row.anonymous = False, True
    db.flush()
    return sorted({row.recording_key for row in rows})


# --- for the person's own recommendations too -----------------------------------------------------------------------


def apply_globally(db: Session, user: User, what: Recording, aspect: str, value: str | None) -> str | None:
    """Use it for the person's own recommendations as well, the way they would have done it themselves: a like becomes a
    favorite; a dislike or veto "don't recommend this"; for music outside the library, Discover's own feedback. Returns
    what was done (``favorite``, ``hidden``, ``discover``) or None. Taking the feedback back changes nothing here."""
    from sonara.services import playback
    from sonara.services.discovery import recommend
    from sonara.services.external_discovery import engine

    good, bad = value in ("like", "love"), value in ("dislike", "veto")
    if value is None or aspect == "approval" or value == "skip":
        return None
    key = recordings.canonical(db, [what.recording_key])[what.recording_key]
    track_id, outside_id = keys_of.track_id(key), keys_of.external_id(key)
    if track_id is not None and good:
        playback.set_favorite(db, user, "track", track_id, True)
        return "favorite"
    if track_id is not None and bad:
        recommend.hide(db, user, "track", track_id)
        return "hidden"
    if outside_id is not None and (row := db.get(ExternalRecording, outside_id)) is not None:
        action = "like" if good else "dislike" if bad else value
        engine.feedback(db, user, subject="recording", key=str(outside_id), action=action, label=row.title)
        return "discover"
    if track_id is not None and what.artist:  # "more like this" is about the artist
        first = _first_artist(db, track_id)
        if first is not None:
            engine.feedback(db, user, subject="artist", key=first, action=value, label=first)
            return "discover"
    return None


def _first_artist(db: Session, track_id: uuid.UUID) -> str | None:
    from sonara.models import Artist, TrackArtist

    return db.scalar(
        select(Artist.name)
        .join(TrackArtist, TrackArtist.artist_id == Artist.id)
        .where(TrackArtist.track_id == track_id, TrackArtist.role == "primary")
        .order_by(TrackArtist.position)
        .limit(1)
    )


# --- for the next playlist ------------------------------------------------------------------------------------------

# How much one person's word counts, from -1 to 1.
_REACTION = {"love": 1.0, "like": 0.6, "skip": -0.3, "dislike": -1.0}
_STEER = {"more": 1.0, "less": -1.0}


@dataclass(frozen=True)
class Steering:
    """What the Blend's feedback asks of the next playlist, each value from -1 (everyone against) to 1 (everyone for);
    what nobody spoke about is missing. ``recordings``: likes and dislikes of the recording itself, by key. ``artists``
    and ``genres``: "more like this" and "less like this". Never says whose."""

    recordings: Mapping[str, float] = field(default_factory=dict)
    artists: Mapping[uuid.UUID, float] = field(default_factory=dict)
    genres: Mapping[uuid.UUID, float] = field(default_factory=dict)


def steering(db: Session, blend: Blend) -> Steering:
    """:class:`Steering` from the votes that count now. Everyone's voice weighs the same, however much they vote: what one
    person says about an artist or a genre is the mean of what they said about its tracks."""
    who = voting.voters(db, blend)
    if not who.ids:
        return Steering()
    rows = db.execute(
        select(BlendFeedback.member_id, BlendFeedback.recording_key, BlendFeedback.aspect, BlendFeedback.value)
        .where(counting(blend.id, "reaction", "steer"), BlendFeedback.member_id.in_(who.ids))
        .order_by(BlendFeedback.updated_at, BlendFeedback.id)
    ).all()  # fmt: skip
    stands = recordings.canonical(db, {row[1] for row in rows})
    said: dict[tuple[uuid.UUID, str, str], str] = {
        (member_id, stands[key], aspect): value for member_id, key, aspect, value in rows
    }
    per_recording: dict[str, float] = defaultdict(float)
    for (_, key, aspect), value in said.items():
        if aspect == "reaction":
            per_recording[key] += _REACTION[value] / who.count
    steered = {(m, k): _STEER[v] for (m, k, aspect), v in said.items() if aspect == "steer"}
    traits = recordings.traits(db, {key for _, key in steered})
    artists: dict[uuid.UUID, dict[uuid.UUID, list[float]]] = defaultdict(lambda: defaultdict(list))
    genres: dict[uuid.UUID, dict[uuid.UUID, list[float]]] = defaultdict(lambda: defaultdict(list))
    for (member_id, key), weight in steered.items():
        for artist_id in traits[key].artists:
            artists[artist_id][member_id].append(weight)
        for genre_id in traits[key].genres:
            genres[genre_id][member_id].append(weight)

    def mean(found: Mapping[uuid.UUID, Mapping[uuid.UUID, list[float]]]) -> dict[uuid.UUID, float]:
        return {
            ref: round(sum(sum(v) / len(v) for v in by_member.values()) / who.count, 4)
            for ref, by_member in found.items()
        }

    return Steering({k: round(v, 4) for k, v in per_recording.items()}, mean(artists), mean(genres))


# --- showing it ----------------------------------------------------------------------------------------------------------


def own(
    db: Session, blend: Blend, member_id: uuid.UUID, keys: Iterable[str] | None = None
) -> dict[str, dict[str, Any]]:
    """What one person said about these recordings, for themselves: ``{reaction, steer, veto, approval, anonymous,
    pending}`` by key. ``pending``: some of it counts only with the next update. ``keys`` None: everything they said here, by
    the key that stands for each recording."""
    query = (
        select(BlendFeedback)
        .where(BlendFeedback.blend_id == blend.id, BlendFeedback.member_id == member_id)
        .order_by(BlendFeedback.updated_at, BlendFeedback.id)
    )
    if keys is not None:
        asked = list(keys)
        wanted = recordings.variants(db, asked)
        if not wanted:
            return {}
        query = query.where(in_values(BlendFeedback.recording_key, wanted))
    rows = db.scalars(query).all()
    also = recordings.canonical(db, {row.recording_key for row in rows})
    if keys is None:
        asked = sorted(set(also.values()))
    stands = recordings.canonical(db, asked)
    out: dict[str, dict[str, Any]] = {
        key: {**dict.fromkeys(VALUES), "anonymous": False, "pending": False} for key in set(stands.values())
    }
    for row in rows:
        mine = out[also[row.recording_key]]
        value = row.next_value or row.value
        mine[row.aspect] = None if value == _CLEARED else value
        hides = row.anonymous or row.next_value is not None
        mine["anonymous"] = mine["anonymous"] or (hides and value != _CLEARED)
        mine["pending"] = mine["pending"] or row.held or row.next_value is not None
    return {key: out[stands[key]] for key in asked}


def named(
    db: Session,
    blend: Blend,
    people: People,
    found: Mapping[str, voting.Standing],
    who: voting.Voters,
    viewer: uuid.UUID | None,
) -> dict[str, list[dict[str, Any]]]:
    """Who said what, for everyone but the viewer themselves: ``{member_id, name, color, reaction, steer, veto, approval}``
    by key. ``viewer``: their membership (what they said is :func:`own`)."""
    if not found:
        return {}
    wanted = recordings.variants(db, found)
    rows = db.execute(
        select(BlendFeedback.member_id, BlendFeedback.recording_key, BlendFeedback.aspect).where(
            counting(blend.id), BlendFeedback.anonymous.is_(True),
            in_values(BlendFeedback.recording_key, wanted))
    ).all()  # fmt: skip
    stands = recordings.canonical(db, {*found, *(row[1] for row in rows)})
    unnamed: dict[str, set[tuple[uuid.UUID, str]]] = defaultdict(set)
    for member_id, key, aspect in rows:
        unnamed[stands[key]].add((member_id, aspect))
    out: dict[str, list[dict[str, Any]]] = {}
    for key, it in found.items():
        silent = unnamed[stands[key]]
        shown: dict[uuid.UUID, dict[str, str]] = {}
        hiding: set[uuid.UUID] = set()
        for member_id, cast in it.votes.items():
            if member_id == viewer:
                continue
            person = people.present.get(member_id)
            for aspect, value in cast.items():
                if person is None or person.name is None or (member_id, aspect) in silent:
                    hiding.add(member_id)
                else:
                    shown.setdefault(member_id, {})[aspect] = value
        # Everybody who could have cast the hidden votes, as far as the viewer can tell. If that's only those who did,
        # the names beside them would say who they are.
        maybe = len(who.ids - {viewer} - shown.keys())
        if hiding and maybe <= len(hiding):
            out[key] = []
            continue
        out[key] = [
            {
                "member_id": str(member_id),
                "name": person.name,
                "color": person.color,
                **{aspect: cast.get(aspect) for aspect in VALUES},
            }
            for member_id, cast in sorted(shown.items(), key=lambda item: str(people.present[item[0]].name))
            if (person := people.present[member_id]) is not None
        ]
    return out


@dataclass(frozen=True)
class Anonymity:
    """Whether someone may vote without their name, and what to say about it."""

    allowed: bool
    always: bool  # nothing they say here has their name
    note: str | None

    def out(self) -> dict[str, Any]:
        return {"allowed": self.allowed, "always": self.always, "note": self.note}


def anonymity(blend: Blend, member: BlendMember, eligible: int) -> Anonymity:
    """What the website says beside "vote without my name". In a Blend of two it's offered all the same."""
    always = hidden(member)
    note = None
    if eligible <= 2:
        note = "With only two people voting, the other one will know it was you."
    elif eligible == 3:
        note = "With three people voting, the others may guess that it was you."
    return Anonymity(config.load(blend).voting.anonymous_vetoes or always, always, note)


def ballots(
    db: Session, blend: Blend, member: BlendMember, people: People, keys: Iterable[str], *, now: datetime | None = None
) -> list[dict[str, Any]]:  # fmt: skip
    """How recordings stand for one participant (``people``: as they see them): totals without the votes that wait, what
    they said themselves, and who said what where that may be told. The caller leaves out what they may not see."""
    asked = list(dict.fromkeys(keys))
    who = voting.voters(db, blend)
    found = voting.standings(db, blend, asked, now=now, who=who)
    mine = own(db, blend, member.id, asked)
    others = named(db, blend, people, found, who, member.id)
    out = []
    for key in asked:
        it = found[key]
        totals = asdict(it.state)
        out.append({
            "key": key,
            "state": totals.pop("state"),
            "votable": it.in_scope,
            "closes_at": utc_iso(it.closes_at),
            "totals": totals,
            "you": mine[key],
            "named": others[key],
        })  # fmt: skip
    return out


def rule_out(db: Session, blend: Blend, member: BlendMember) -> dict[str, Any]:
    """The Blend's rule for the buttons of one participant: what they may do and how many votes decide."""
    rules = config.load(blend).voting
    who = voting.voters(db, blend)
    votes = member.id in who.ids and rules.enabled
    return {
        "enabled": rules.enabled,
        "rule": rules.rule if rules.enabled else "none",
        "applies_to": rules.applies_to,
        "open_days": rules.open_days,
        "eligible": who.count,
        "needed": voting.needed(rules, who.count),
        "can_react": member.id in who.ids,
        "can_veto": votes and rules.rule in voting.REMOVAL_RULES,
        "can_approve": votes
        and rules.rule in voting.APPROVAL_RULES
        and (rules.rule != "host" or member.role == "owner"),
        "anonymous": anonymity(blend, member, who.count).out(),
    }
