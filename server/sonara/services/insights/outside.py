"""What other people may see of somebody's listening: the one door for shares, links, the public profile, embeds and cards
(Phase 43, decisions §15; threat model in the phase's notes). **Owned by IF.**

:func:`scope_for` gives a history scope without

* plays of private sessions, the running one included;
* recordings credited to an artist the person hides (as performer, primary or featured artist, or as their album's), explicit
  ones while they hide those, and plays started from a playlist they hide (Settings > Privacy, ``public_profiles``);
* recordings their own account may not see, and recordings that aren't in the library: nothing is known about those, so
  nothing could be checked;
* imported history, unless it is asked for.

The history reader takes these plays out of sums, days, hours and lists alike. So what others see is what it would be if
they had never been played, and no number gives away that something was left out.

:func:`state` names everything such an answer rests on and belongs into every cache key: after a change of mind the next
request has another name, so nothing has to be emptied. Frozen content is kept with :func:`hiding`, what was hidden when it was
made; :func:`still_fine` says whether that covers what is hidden today.

:func:`why_not` is asked at every request without an account: whether anything of this person may be shown at all.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from functools import cached_property
from typing import Any, NoReturn
from zoneinfo import ZoneInfo

from sqlalchemy import Date, Text, cast, delete, exists, func, or_, select, text, union, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session
from sqlalchemy.types import Uuid

from sonara.core import cache
from sonara.core.errors import Forbidden
from sonara.core.sql import in_values
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import (
    Album,
    Artist,
    Composition,
    InsightsCard,
    InsightsLink,
    InsightsReportRun,
    InsightsShare,
    ListeningEvent,
    PrivateSession,
    PublicProfile,
    TimeMachineDirty,
    TimeMachineMonth,
    TimeMachineState,
    Track,
    TrackArtist,
    User,
)
from sonara.services import demo, imported_history, restrictions, statistics
from sonara.services.insights import config, merges, preferences, registry, scope
from sonara.services.insights.query import engine
from sonara.services.insights.query.context import Context
from sonara.services.timemachine import history
from sonara.services.timemachine.counting import LOCAL_DAY_SQL
from sonara.services.timemachine.exclusions import ExclusionSet
from sonara.services.timemachine.history import HistoryScope, LeftOut, SourceFilter

__all__ = ["DATASETS", "LEFT_OUT", "MIN_PLAYS", "NOTHING", "OutsideContext", "days_around", "digest", "frozen_from", "hiding", "history_deleted", "left_out", "refuse", "scope_for",
           "sentences", "state", "still_fine", "through", "why_not"]  # fmt: skip

MIN_PLAYS = 20  # with fewer, a share or a ranking is a list of what was played
#: The datasets whose every number is read through the context's ``history``, so they can be asked through this door.
#: ``test_insights_links.py`` asks each of them with and without hidden plays: add one only together with that test.
DATASETS = frozenset({"history_days", "listening"})

#: Why nothing is shown without an account (for the owner; everybody else gets the same 404)
NOTHING: dict[str, str] = {
    "server": "Sonara Insights is turned off on this server.",
    "sharing": "This server doesn't allow public pages and links. An administrator can turn them on in the settings.",
    "person": "You turned Sonara Insights off.",
    "history": "Your listening history is turned off.",
    "permission": "Your account may not share statistics.",
    "demo": "Demo accounts can't make anything public.",
    "inactive": "This account isn't active.",
}

#: What the person's own preview says is left out; pages for others never mention it
LEFT_OUT: dict[str, str] = {
    "private_sessions": "What you played in private sessions.",
    "not_in_library": "Recordings that aren't in the library.",
    "hidden_artists": "The artists you hide.",
    "explicit": "Explicit tracks.",
    "hidden_playlists": "What you started from playlists you hide.",
    "imported": "Imported history.",
}


def why_not(db: Session, user: User) -> str | None:
    """The reason nothing of this person is shown to people without an account (a key of :data:`NOTHING`), or None."""
    if not config.enabled(db):
        return "server"
    if not config.settings(db).public_sharing:
        return "sharing"
    if not user.is_active:
        return "inactive"
    if demo.is_guest(user):
        return "demo"
    if not (user.has_permission("library.stream") and user.has_permission(registry.USE)):
        return "permission"
    if not preferences.get(db, user).enabled:
        return "person"
    if not user.history_enabled:
        return "history"
    return None


def takes_part(db: Session, user: User) -> bool:
    """Whether the person uses Insights now. What others of this server got from them can be read only as long."""
    return user.is_active and user.has_permission(registry.USE) and preferences.get(db, user).enabled


def refuse(reason: str) -> NoReturn:
    """Say why nothing can be made public (:func:`why_not`), to the person themselves."""
    raise Forbidden(NOTHING[reason], details={"reason": f"public_{reason}"})


# --- what is hidden ---------------------------------------------------------------------------------------------------


def _profile(db: Session, user_id: uuid.UUID) -> PublicProfile | None:
    return db.get(PublicProfile, user_id)


def hiding(db: Session, user: User) -> dict[str, Any]:
    """What the person hides from others now, for keeping with frozen content (ids: it never leaves the server)."""
    row = _profile(db, user.id)
    return {
        "explicit": row.hide_explicit
        if row is not None
        else True,  # the default of a profile nobody opened yet
        "artists": sorted(str(i) for i in (row.hidden_artist_ids if row else None) or ()),
        "playlists": sorted(str(i) for i in (row.hidden_playlist_ids if row else None) or ()),
        "restrictions": scope.restriction_signature(user),
    }


def still_fine(db: Session, user: User, then: Mapping[str, Any] | None, *, explicit: bool = True) -> bool:
    """Whether content made while ``then`` was hidden hides everything that is hidden today. Somebody who hides less than
    before loses nothing; a narrower account does."""
    if not then:
        return False
    now = hiding(db, user)
    return (
        set(now["artists"]) <= set(then.get("artists") or ())
        and set(now["playlists"]) <= set(then.get("playlists") or ())
        and (not explicit or not now["explicit"] or bool(then.get("explicit")))
        and now["restrictions"] == then.get("restrictions")
    )


def left_out(db: Session, user: User, *, include_imported: bool, explicit: bool = True) -> list[str]:
    """What the numbers others see don't hold, for the person's own eyes (:data:`LEFT_OUT` has the sentences)."""
    now = hiding(db, user)
    out = ["private_sessions", "not_in_library"]
    if now["artists"]:
        out.append("hidden_artists")
    if explicit and now["explicit"]:
        out.append("explicit")
    if now["playlists"]:
        out.append("hidden_playlists")
    if not include_imported and imported_history.get(db, user).includes("statistics"):
        out.append("imported")
    return out


def sentences(db: Session, user: User, *, include_imported: bool, explicit: bool = True) -> list[str]:
    """:func:`left_out` in words."""
    return [LEFT_OUT[k] for k in left_out(db, user, include_imported=include_imported, explicit=explicit)]


def _is_hidden(db: Session, user: User, now: Mapping[str, Any], *, explicit: bool) -> list[Any]:
    """The conditions any of which hides a recording from everybody else. Core statements: the session's restrictions mustn't
    keep a recording from being hidden."""
    table = Track.__table__
    conditions: list[Any] = []
    if explicit and now["explicit"]:
        conditions.append(table.c.explicit.is_(True))
    artists = [uuid.UUID(i) for i in now["artists"]]
    if artists:
        counted = [t for t, _ in statistics.tracks_of_artists(db, artists)]
        named, albums = TrackArtist.__table__, Album.__table__
        of_artists = union(
            select(named.c.track_id).where(in_values(named.c.artist_id, artists), named.c.role.in_(("primary", "featured"))),
            select(table.c.id).join(albums, albums.c.id == table.c.album_id)
            .where(in_values(albums.c.album_artist_id, artists)),
        )  # fmt: skip
        conditions.append(table.c.id.in_(of_artists))
        if counted:
            conditions.append(in_values(table.c.id, counted))
    rules = restrictions.of(user)
    if rules.active:
        conditions.append(~func.coalesce(restrictions.track_clause(rules, table), False))
    return conditions


def names_hidden(db: Session, user: User, named: Iterable[tuple[str, str]]) -> bool:
    """Whether something of this (``(kind, id)``: tracks, albums, artists, works) can't be named to others of this server today:
    who made it is hidden, or the person themselves may not see it. Explicit tracks are their reader's own setting."""
    now = hiding(db, user)
    ids: dict[str, list[uuid.UUID]] = {}
    for kind, ident in named:
        ids.setdefault(kind, []).append(uuid.UUID(ident))
    artists = [uuid.UUID(i) for i in now["artists"]]
    if set(artists) & set(ids.get("artist", ())):
        return True
    tracks, conditions = Track.__table__, _is_hidden(db, user, now, explicit=False) if "track" in ids else []
    asked = (
        [select(tracks.c.id).where(in_values(tracks.c.id, ids["track"]), or_(*conditions))]
        if conditions
        else []
    )
    if artists:
        albums, works, people = Album.__table__, Composition.__table__, Artist.__table__
        if "album" in ids:
            asked.append(select(albums.c.id).where(in_values(albums.c.id, ids["album"]),
                                                   in_values(albums.c.album_artist_id, artists)))  # fmt: skip
        if "work" in ids:  # it says its artist by name
            said = func.lower(people.c.name) == func.lower(works.c.original_artist_name)
            asked.append(select(works.c.id).where(in_values(works.c.id, ids["work"]),
                                                  exists(select(people.c.id).where(in_values(people.c.id, artists), said))))  # fmt: skip
    return any(db.scalar(stmt.limit(1)) is not None for stmt in asked)


def _hidden_tracks(
    db: Session, user: User, now: Mapping[str, Any], *, explicit: bool
) -> frozenset[uuid.UUID]:
    """The recordings the person played that nobody else sees."""
    table, conditions = Track.__table__, _is_hidden(db, user, now, explicit=explicit)
    if not conditions:
        return frozenset()
    played = exists(select(ListeningEvent.id).where(ListeningEvent.user_id == user.id,
                                                    ListeningEvent.track_id == table.c.id))  # fmt: skip
    month = TimeMachineMonth  # (and those of old plays that are only left as sums)
    summed = exists(
        select(month.user_id).where(month.user_id == user.id, month.track_id == table.c.id, month.sealed)
    )
    return frozenset(db.scalars(select(table.c.id).where(or_(*conditions), or_(played, summed))))


def _sessions(db: Session, user_id: uuid.UUID) -> list[tuple[datetime, datetime]]:
    found = db.execute(select(PrivateSession.started_at, PrivateSession.ends_at)
                       .where(PrivateSession.user_id == user_id).order_by(PrivateSession.started_at))  # fmt: skip
    return [(a, b) for a, b in found]


def _months(db: Session, sc: HistoryScope, playlists: frozenset[uuid.UUID],
            private: Iterable[tuple[datetime, datetime]]) -> set[date]:  # fmt: skip
    """The counted months with a play that is left out by itself: their rollups hold it, so they're read from the plays."""
    if sc.complete_through is None:
        return set()
    zone, out = ZoneInfo(sc.tz), set()
    end = datetime.combine(sc.complete_through, time.min, tzinfo=zone)
    for start, stop in private:
        if start < end:
            out.update(
                history.months_between(start.astimezone(zone).date(), min(stop, end).astimezone(zone).date())
            )
    src, params = sc.sources.rollup_sql()
    bound = {"user_id": sc.user_id, "through": sc.complete_through, **params}
    unmatched = text(f"""SELECT DISTINCT date_trunc('month', day)::date FROM timemachine_days
WHERE user_id = :user_id AND day < :through AND unmatched > 0{src}""")  # noqa: S608 - fixed SQL
    out.update(db.scalars(unmatched, bound))
    if playlists:
        started = text(f"""SELECT DISTINCT date_trunc('month', {LOCAL_DAY_SQL})::date FROM listening_events le
WHERE le.user_id = :user_id AND le.context_type = 'playlist' AND le.context_id = ANY(:playlists)""")  # noqa: S608
        out.update(db.scalars(started, {"user_id": sc.user_id, "tz": sc.tz, "playlists": list(playlists)}))
        # A track put into the queue from a playlist only says so in what started it, and there is no index for that: every
        # month with such a play. Of old plays that are only left as sums, the playlist isn't known either.
        queued = text(f"""SELECT DISTINCT date_trunc('month', day)::date FROM listening_hours
WHERE user_id = :user_id AND day < :through AND (source_kind = 'playlist' AND context_type <> 'playlist'
  OR sealed AND context_type = 'playlist'){src}""")  # noqa: S608
        out.update(db.scalars(queued, bound))
    return {m for m in out if m < sc.complete_through}


# --- the door -----------------------------------------------------------------------------------------------------------


def scope_for(
    db: Session,
    user: User,
    *,
    include_imported: bool = False,
    explicit: bool = True,
    now: datetime | None = None,
    ensure: bool = True,
) -> HistoryScope:
    """The person's history as others may see it (see the module). ``explicit``: follow their choice to hide explicit tracks,
    which is about people outside; recipients on this server have their own. Read inside ``scope.as_person``."""
    base = scope.listening_scope(db, user, ensure=ensure, now=now)
    sources = base.sources if include_imported else SourceFilter(imported=False)
    chosen = hiding(db, user)
    tracks = _hidden_tracks(db, user, chosen, explicit=explicit)
    playlists = frozenset(uuid.UUID(i) for i in chosen["playlists"])
    private = _sessions(db, user.id)
    key = cache.digest("outside", include_imported, explicit, tracks, chosen,
                       [(utc_iso(a), utc_iso(b)) for a, b in private])[:24]  # fmt: skip
    sc = replace(
        base, sources=sources, left_out=LeftOut(key, playlists),
        exclusions=ExclusionSet(track_ids=tracks, count=len(tracks), _keys=frozenset(f"t:{t}" for t in tracks)),
    )  # fmt: skip
    return replace(sc, dirty=base.dirty | _months(db, sc, playlists, private))


def state(db: Session, user: User) -> str:
    """Everything an answer through this door rests on besides the question and the day, read in a few rows."""
    row = db.get(TimeMachineState, user.id)
    dirty = db.scalars(
        select(TimeMachineDirty.month)
        .where(TimeMachineDirty.user_id == user.id)
        .order_by(TimeMachineDirty.month)
    )
    sessions = db.execute(select(func.count(), func.max(PrivateSession.started_at), func.max(PrivateSession.ends_at))
                          .where(PrivateSession.user_id == user.id)).one()  # fmt: skip
    return cache.digest(
        registry.CALCULATION_VERSION, user.id, hiding(db, user), list(sessions),
        [row.data_version, row.tz, row.complete_through] if row is not None else None, list(dirty),
        imported_history.get(db, user).model_dump(mode="json"), cache.generation(f"{engine.CACHE}:{user.id}"),
    )  # fmt: skip


def through(today: date, delay_days: int) -> date:
    """The last day whose plays are shown."""
    return today - timedelta(days=max(0, delay_days))


class OutsideContext(Context):
    """A question asked through the door. Only datasets of :data:`DATASETS` read nothing but ``history``: ask no others."""

    def __init__(self, db: Session, user: User, *, include_imported: bool = False, explicit: bool = True,
                 delay_days: int = 0, **rest: Any) -> None:  # fmt: skip
        """``delay_days``: asked as if it were so many days ago."""
        super().__init__(db, user, **rest)
        self.include_imported, self.explicit = include_imported, explicit
        self.now -= timedelta(days=max(0, delay_days))

    @cached_property
    def history(self) -> HistoryScope:
        return scope_for(
            self.db, self.user, include_imported=self.include_imported, explicit=self.explicit, now=self.now
        )

    @cached_property
    def known(self) -> tuple[date, date] | None:
        """The first and last day with a play others may see: "all time" doesn't begin with a hidden one."""
        bounds = history.first_last(self.db, self.history)
        if bounds is None:
            return None
        played = [d.day for d in history.days(self.db, self.history, *bounds) if d.plays > 0]
        return (played[0], played[-1]) if played else None


# --- what else changes --------------------------------------------------------------------------------------------------


@merges.on_merge
def _hidden_artist_merged(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """A hidden artist that becomes part of another one stays hidden. Where only one of the two was, what was frozen may
    name the other, and doesn't always say by id whom it names: all of it closes."""
    if kind != "artist":
        return
    column, both = PublicProfile.hidden_artist_ids, {source_id, target_id}
    for row in db.scalars(select(PublicProfile).where(column.op("&&")(cast(list(both), ARRAY(Uuid()))))):
        hidden = set(row.hidden_artist_ids)
        if source_id in hidden:
            row.hidden_artist_ids = list(
                dict.fromkeys(target_id if i == source_id else i for i in row.hidden_artist_ids)
            )
            row.updated_at = utcnow()
        if not both <= hidden:
            _close_frozen(db, row.user_id)


def _close_frozen(db: Session, user_id: uuid.UUID) -> None:
    """Forget what was hidden when things were frozen: :func:`still_fine` refuses them, and their owner is told to make them
    again."""
    links, shares, runs = InsightsLink, InsightsShare, InsightsReportRun
    for model, column, path in ((links, links.snapshot, ("hiding",)), (shares, shares.data, ("hiding",)),
                                (runs, runs.data, ("others", "hiding"))):  # fmt: skip
        unknown = func.jsonb_set(column, cast(list(path), ARRAY(Text)), text("'null'::jsonb"))
        db.execute(update(model).where(model.user_id == user_id, column[path].is_not(None))
                   .values({column.key: unknown}))  # fmt: skip


@merges.on_merge
def _frozen_merged(db: Session, kind: str, source_id: uuid.UUID, target_id: uuid.UUID) -> None:
    """What links and shares were frozen with keeps saying what it names and what was hidden then."""
    del kind  # an id is in there whatever it is of
    old, new = str(source_id), str(target_id)
    for link in db.scalars(select(InsightsLink).where(cast(InsightsLink.snapshot, Text).contains(old))).all():
        link.snapshot = merges.renamed(link.snapshot, old, new)
    for share in db.scalars(select(InsightsShare).where(cast(InsightsShare.data, Text).contains(old))).all():
        share.data = merges.renamed(share.data, old, new)
    others = InsightsReportRun.data["others"]
    for run in db.scalars(select(InsightsReportRun).where(cast(others, Text).contains(old))).all():
        data = run.data or {}
        run.data = {**data, "others": merges.renamed(data["others"], old, new)}


def digest(value: Any) -> str:
    """The same content has the same digest: what a person saw in a preview is what is stored."""
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def days_around(since: datetime | None, until: datetime | None) -> tuple[date | None, date | None]:
    """The days a deletion touched, with a day of slack each side for the person's own time zone."""
    first = since.astimezone(UTC).date() - timedelta(days=1) if since is not None else None
    return first, until.astimezone(UTC).date() + timedelta(days=1) if until is not None else None


def frozen_from(
    user_id: uuid.UUID,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    before: datetime | None = None,
) -> dict[str, list[Any]]:
    """What was frozen from listening of that time, as conditions on its table: ``links``, ``shares`` and ``cards`` of the
    person, and ``runs`` that went to others."""
    first, last = days_around(since, until)

    def when(model: Any, start: Any, end: Any) -> list[Any]:
        found = [model.user_id == user_id]
        if first is not None:
            found.append(or_(end.is_(None), end >= first))
        if last is not None:
            found.append(or_(start.is_(None), start <= last))
        if before is not None:
            found.append(model.created_at <= before)
        return found

    def day(column: Any, name: str) -> Any:
        return cast(column[name].astext, Date)

    def begin(column: Any) -> Any:  # what is compared with an earlier period rests on that one too
        return func.coalesce(day(column, "since"), day(column, "first"))

    links, shares, others = InsightsLink, InsightsShare, InsightsReportRun.data["others"]
    return {
        "links": [*when(links, begin(links.snapshot), day(links.snapshot, "last")), links.snapshot.is_not(None)],
        "shares": [*when(shares, begin(shares.data), day(shares.data, "last")), shares.kind != "setup",
                   shares.revoked_at.is_(None)],
        "runs": [*when(InsightsReportRun, begin(others), day(others, "last")),
                 others["listening"].as_boolean().is_(True)],
        "cards": when(InsightsCard, InsightsCard.first_day, InsightsCard.last_day),
    }  # fmt: skip


def history_deleted(
    db: Session,
    user_id: uuid.UUID,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    before: datetime | None = None,
) -> int:
    """The person deleted listening (all of it, or from ``since`` on, ``until`` some moment; in the deleting transaction):
    what was frozen from that time goes. Links and shares are taken back, those who got a report no longer have it, kept cards
    deleted, achievements reached then too and
    the others worked out again. What is live counts what is left by itself. ``before``: only what was made by then (an old
    deletion applied again after a restore). Returns how many frozen things it took."""
    from sonara.services.insights import achievements

    now, links, shares, runs = utcnow(), InsightsLink, InsightsShare, InsightsReportRun
    frozen = frozen_from(user_id, since=since, until=until, before=before)
    done = [
        db.execute(update(links).where(*frozen["links"]).values(snapshot=None, revoked_at=now)),
        db.execute(update(shares).where(*frozen["shares"]).values(data={}, revoked_at=now)),
        db.execute(update(runs).where(*frozen["runs"]).values(data=runs.data.op("-")("others"))),
        db.execute(delete(InsightsCard).where(*frozen["cards"])),
    ]
    first, last = days_around(since, until)
    achievements.history_deleted(db, user_id, since=first, until=last)
    return sum(int(getattr(r, "rowcount", 0) or 0) for r in done)
