"""Which plays a deletion of listening history is about (decisions §17, IL17): what a person chose, in the one form every
place that deletes, keeps out or deletes again uses.

A :class:`Selection` is what was asked for: a time, recordings (tracks, artists, albums, unmatched recordings), devices,
apps, sources and sessions. Kinds narrow each other, values of one kind add up, and everything that names music is one
kind: "these two artists on that phone in 2024". :func:`resolve` turns it into :class:`Chosen`, which only holds keys:

* as SQL over ``listening_events`` (:meth:`Chosen.where`), and as a test of one play (:meth:`Chosen.covers`) for a report
  that arrives later or a play a service sends again. Both say the same (``tests/integration/test_history_selection.py``);
* for summarized months (``timemachine/sealing.py``) as days, recordings and sources. What a play was played on and which
  session it belonged to isn't known there: such a selection leaves summarized plays alone, and says how many;
* as the subject of a deletion record (:meth:`Chosen.subject`, :func:`from_subject`): keys and moments only. Names of
  devices are hashed with the person's id. Up to :data:`MAX_IDS` deleted plays are named exactly; then a deletion applied
  again after a restore takes those and nothing else, whatever was merged or matched in between. When something was
  chosen that another service doesn't know (what it was played on, where it came from), the record also says when which
  recording was played, so that service's copy of the same play doesn't bring it back (:meth:`Chosen.same_play`).
"""

from __future__ import annotations

import base64
import hashlib
import re
import struct
import uuid
import zlib
from collections.abc import Collection, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Text, func, literal, select, text, union
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.models import (
    ListeningEvent,
    PreferenceChange,
    TimeMachineMonth,
    TimeMachineState,
    Track,
    User,
    UserTrackStatistics,
    VaultDeletionRecord,
)
from sonara.services.timemachine import counting, keys

_DAY = timedelta(days=1)
# What a record can name: a few MiB at most, far below what is read back from a destination (``store.MAX_SMALL_BYTES``)
MAX_RECORDINGS = 10_000
MAX_IDS = 20_000
_PATH = re.compile(r"(?:[A-Za-z]:)?[\\/]")  # a deletion record holds nothing that looks like one
MAX_VALUES = 200  # of one kind, as asked for
MAX_SESSIONS = 50

# What a play was played on, as ``counting.CLIENT_SQL`` names it, with a hash in place of a device's name
_DEVICE_SQL = (
    "(CASE WHEN le.device_id IS NOT NULL THEN 'd:' || le.device_id::text WHEN le.device_label <> '' THEN 'h:' || "
    "left(encode(sha256(convert_to(:s_salt || le.device_label, 'UTF8')), 'hex'), 32) "
    "WHEN le.client <> '' THEN 'c:' || le.client ELSE '' END)"
)


@dataclass(frozen=True, slots=True)
class Selection:
    """What a person chose. ``since`` and ``until`` are moments (``until`` isn't part of it), ``first_day`` and
    ``last_day`` whole days in their time zone. ``recordings`` are recording keys (``timemachine/keys.py``), ``devices``
    what the lists of devices call them (``d:<id>``, ``l:<name>``, ``c:<app>``), ``clients`` apps (``web``), ``sources``
    ``native``, ``imported`` or an import's id, ``sessions`` the ids of their first plays."""

    since: datetime | None = None
    until: datetime | None = None
    first_day: date | None = None
    last_day: date | None = None
    tracks: tuple[uuid.UUID, ...] = ()
    artists: tuple[uuid.UUID, ...] = ()
    albums: tuple[uuid.UUID, ...] = ()
    recordings: tuple[str, ...] = ()
    devices: tuple[str, ...] = ()
    clients: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    sessions: tuple[uuid.UUID, ...] = ()

    @property
    def plain(self) -> bool:
        """Everything, or everything since a moment: the forms there were before selections."""
        return self == Selection(since=self.since)


@dataclass(frozen=True, slots=True)
class SessionSpan:
    """A session as what tells its plays from others: the source and device, its first and its last play's start."""

    source: str
    device: str
    first: datetime
    last: datetime


@dataclass(frozen=True, slots=True)
class Chosen:
    """A selection as keys (see the module docstring). ``None``: not narrowed by it."""

    user_id: uuid.UUID
    tz: str = "UTC"
    since: datetime | None = None
    until: datetime | None = None
    recordings: frozenset[str] | None = None
    artists: frozenset[uuid.UUID] = frozenset()
    albums: frozenset[uuid.UUID] = frozenset()
    devices: frozenset[str] | None = None
    clients: frozenset[str] | None = None
    sources: frozenset[str] | None = None
    sessions: tuple[SessionSpan, ...] | None = None
    before: datetime | None = None  # when it was deleted: nothing that came later is part of it
    sealed_before: date | None = None  # what was summarized then
    ids: frozenset[uuid.UUID] = frozenset()
    complete: bool = False  # ``ids`` are all the single plays there were
    plays: frozenset[tuple[int, int]] = frozenset()  # (start in seconds, CRC of the recording) of those plays

    # -- what kind of selection it is --

    @property
    def everything(self) -> bool:
        return self.whole_time and self.only_time

    @property
    def whole_time(self) -> bool:
        return self.since is None and self.until is None

    @property
    def only_time(self) -> bool:
        """Nothing but a time (or nothing at all) was chosen."""
        return self.recordings is None and self.sources is None and not self.by_player

    @property
    def by_player(self) -> bool:
        """It says what a play was played on or which session it belongs to: summarized plays don't know."""
        return self.devices is not None or self.clients is not None or self.sessions is not None

    @property
    def elsewhere(self) -> bool:
        """Another service can send the same plays again without what they were chosen by: it doesn't say on what they
        were played, and a recording may be part of another one by then."""
        return self.by_player or self.sources is not None or self.recordings is not None

    @property
    def track_ids(self) -> set[uuid.UUID]:
        return {t for key in self.recordings or () if (t := keys.track_id(key)) is not None}

    # -- summarized months --

    @property
    def whole_days(self) -> tuple[date, date]:
        """The days that are chosen from beginning to end, in the person's zone: what is asked of plays that only know
        their day, and of summarized ones."""
        zone = ZoneInfo(self.tz)
        first, last = date(1900, 1, 1), date(2200, 1, 1)
        if self.since is not None:
            local = self.since.astimezone(zone)
            first = local.date() if local.time() == time.min else local.date() + timedelta(days=1)
        if self.until is not None:
            last = self.until.astimezone(zone).date() - timedelta(days=1)
        return first, last

    # -- one play --

    def covers(self, started_at: datetime, *, recording: str, device: str, client: str | None, source: str,
               day_only: bool = False) -> bool:  # fmt: skip
        """Whether a play is one of these. ``device`` as :func:`device_key` gives it. A play of which only the day is
        known (``day_only``: stored at midnight UTC) is one when that whole day is chosen."""
        if day_only:
            first, last = self.whole_days
            if not first <= started_at.astimezone(UTC).date() <= last:
                return False
        else:
            if self.since is not None and started_at < self.since:
                return False
            if self.until is not None and started_at >= self.until:
                return False
        if self.before is not None and started_at > self.before:
            return False
        if self.recordings is not None and recording not in self.recordings:
            return False
        if self.devices is not None and device not in self.devices:
            return False
        if self.clients is not None and (client or "") not in self.clients:
            return False
        if self.sources is not None and source not in self.sources:
            return False
        return self.sessions is None or any(
            not day_only and s.source == source and s.device == device and s.first <= started_at <= s.last
            for s in self.sessions
        )

    def same_play(self, started_at: datetime, recording: str, *, within: int, day_only: bool = False) -> bool:
        """Whether a play that another service tells of is one that was deleted: the same recording at the same time, give
        or take ``within`` seconds."""
        mark, at = zlib.crc32(recording.encode()), int(started_at.timestamp())
        low, high = (at, at + 86_400) if day_only else (at - within, at + within)
        return any(crc == mark and low <= when <= high for when, crc in self.plays)

    # -- SQL over the single plays --

    def _criteria(self, db: Session, params: dict[str, Any]) -> str:
        parts = ["TRUE"]
        exact = []
        for column, value, sign, slack in (
            ("s_since", self.since, ">=", -_DAY),
            ("s_until", self.until, "<", _DAY),
        ):
            if value is not None:
                exact.append(f"le.started_at {sign} :{column}")
                parts.append(f"le.started_at {sign} :{column}_near")  # (what the index can find)
                params |= {column: value, f"{column}_near": value + slack}
        if exact:
            first, last = self.whole_days
            parts.append("(CASE WHEN le.time_precision = 'day' THEN (le.started_at AT TIME ZONE 'UTC')::date "
                         f"BETWEEN :s_day_a AND :s_day_b ELSE {' AND '.join(exact)} END)")  # fmt: skip
            params |= {"s_day_a": first, "s_day_b": last}
        if self.recordings is not None:
            parts.append(self._recordings(db, params))
        if self.devices is not None:
            parts.append(f"{_DEVICE_SQL} = ANY(:s_devices)")
            params |= {"s_devices": sorted(self.devices), "s_salt": _salt(self.user_id)}
        if self.clients is not None:
            parts.append("coalesce(le.client, '') = ANY(:s_clients)")
            params["s_clients"] = sorted(self.clients)
        if self.sources is not None:
            parts.append(f"({keys.SOURCE_KEY_SQL}) = ANY(:s_sources)")
            params["s_sources"] = sorted(self.sources)
        if self.sessions is not None:
            each = ["FALSE"]
            for i, s in enumerate(self.sessions):
                each.append(f"(({keys.SOURCE_KEY_SQL}) = :s_src{i} AND {_DEVICE_SQL} = :s_dev{i}"
                            f" AND le.started_at BETWEEN :s_from{i} AND :s_to{i})")  # fmt: skip
                params |= {
                    f"s_src{i}": s.source,
                    f"s_dev{i}": s.device,
                    f"s_from{i}": s.first,
                    f"s_to{i}": s.last,
                }
            params["s_salt"] = _salt(self.user_id)
            parts.append(f"le.time_precision IS DISTINCT FROM 'day' AND ({' OR '.join(each)})")
        return " AND ".join(parts)

    def _recordings(self, db: Session, params: dict[str, Any]) -> str:
        found = [keys.parse(key) for key in self.recordings or ()]
        params["s_tracks"] = [uuid.UUID(v) for kind, v in found if kind == "t"]
        parts = ["le.track_id = ANY(CAST(:s_tracks AS uuid[]))"]
        external = [uuid.UUID(v) for kind, v in found if kind == "x"]
        if external:
            parts.append("le.track_id IS NULL AND le.external_recording_id = ANY(:s_external)")
            params["s_external"] = external
        names = {f"s:{v}" for kind, v in found if kind == "s"}
        if names:
            pairs = _snapshots(db, self.user_id, names)
            params["s_titles"], params["s_artists"] = [p[0] for p in pairs], [p[1] for p in pairs]
            parts.append("le.track_id IS NULL AND le.external_recording_id IS NULL AND "
                         "(coalesce(le.title_snapshot, ''), coalesce(le.artist_snapshot, '')) IN "
                         "(SELECT * FROM unnest(CAST(:s_titles AS text[]), CAST(:s_artists AS text[])))")  # fmt: skip
        return "(" + " OR ".join(f"({p})" for p in parts) + ")"

    def where(self, db: Session) -> tuple[str, dict[str, Any]]:
        """The condition on ``listening_events le`` and its parameters (all named ``s_…``). For a record (``before`` is
        set): the plays there were then, exactly those that are named when all of them are. Plays that were summarized by
        then were deleted by whole days, and not at all when the selection says what they were played on."""
        params: dict[str, Any] = {"s_user": self.user_id}
        criteria = self._criteria(db, params)
        if self.before is None:
            return f"le.user_id = :s_user AND {criteria}", params
        params["s_before"] = self.before
        border, after = "FALSE", "TRUE"
        if self.sealed_before is not None:
            day = counting.LOCAL_DAY_SQL.replace(":tz", ":s_tz")
            params |= {"s_sealed": self.sealed_before, "s_tz": self.tz}
            after = f"{day} >= :s_sealed"
            if not self.by_player:
                params["s_first"], params["s_last"] = self.whole_days
                border = f"({day} < :s_sealed AND {day} BETWEEN :s_first AND :s_last)"
        allowed = border if self.complete else f"({border} OR {after})"
        picked = f"({criteria} AND {allowed})"
        if self.ids:
            picked = f"(le.id = ANY(:s_ids) OR {picked})"
            params["s_ids"] = sorted(self.ids)
        return f"le.user_id = :s_user AND le.created_at <= :s_before AND {picked}", params

    # -- records --

    def subject(self, *, before: datetime, sealed_before: date | None, ids: Collection[uuid.UUID],
                complete: bool, plays: Iterable[tuple[datetime, str]] = ()) -> dict[str, Any]:  # fmt: skip
        """What a deletion record says: no names, no paths."""
        out: dict[str, Any] = {"user_id": str(self.user_id), "before": before.isoformat(), "tz": self.tz,
                               "since": self.since.isoformat() if self.since else None,
                               "until": self.until.isoformat() if self.until else None,
                               "ids": _pack(ids), "complete": complete}  # fmt: skip
        if sealed_before is not None:
            out["sealed_before"] = sealed_before.isoformat()
        if marks := [(int(at.timestamp()), zlib.crc32(key.encode())) for at, key in plays]:
            out["plays"] = _marks(marks)
        if self.recordings is not None:
            out["tracks"] = _pack(self.track_ids)
            out["recordings"] = sorted(k for k in self.recordings if not k.startswith("t:"))
        for name in ("artists", "albums", "devices", "clients", "sources"):
            values: Collection[Any] | None = getattr(self, name)
            if values:
                out[name] = sorted(str(v) for v in values)
        if self.sessions is not None:
            out["sessions"] = [
                [s.source, s.device, s.first.isoformat(), s.last.isoformat()] for s in self.sessions
            ]
        return out


def _marks(found: Iterable[tuple[int, int]]) -> str:
    """When a deleted play started and a checksum of its recording's key: enough to know it again, not what it was."""
    return base64.urlsafe_b64encode(b"".join(struct.pack(">II", *m) for m in sorted(found))).decode()


def _salt(user_id: uuid.UUID) -> str:
    return f"{user_id}:"


def device_key(user_id: uuid.UUID, device_id: uuid.UUID | None, label: str | None, client: str | None) -> str:
    """What a play was played on (``counting.CLIENT_SQL``), with a hash in place of the device's name."""
    if device_id is not None:
        return f"d:{device_id}"
    if label:
        return "h:" + hashlib.sha256((_salt(user_id) + label).encode()).hexdigest()[:32]
    return f"c:{client}" if client else ""


def _pack(ids: Iterable[uuid.UUID]) -> str:
    return base64.urlsafe_b64encode(b"".join(i.bytes for i in sorted(ids))).decode()


def _unpack(value: Any) -> list[uuid.UUID]:
    raw = base64.urlsafe_b64decode(value) if value else b""
    return [uuid.UUID(bytes=raw[i : i + 16]) for i in range(0, len(raw), 16)]


def _moment(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) and value else None
    except ValueError:
        return None
    return parsed if parsed is None or parsed.tzinfo else parsed.replace(tzinfo=UTC)


def from_subject(subject: dict[str, Any]) -> Chosen | None:
    """A record's subject read back. None when it can't be read: then nothing is deleted."""
    try:
        since, until, before = (subject.get(k) for k in ("since", "until", "before"))
        chosen = Chosen(user_id=uuid.UUID(str(subject["user_id"])), tz=str(subject.get("tz") or "UTC"),
                        since=_moment(since), until=_moment(until), before=_moment(before))  # fmt: skip
        ZoneInfo(chosen.tz)
        if chosen.before is None or (since and not chosen.since) or (until and not chosen.until):
            return None
        recordings = None
        if "tracks" in subject or "recordings" in subject:
            recordings = frozenset(
                {f"t:{t}" for t in _unpack(subject.get("tracks"))}
                | {str(k) for k in subject.get("recordings") or ()}
            )
            for key in recordings:
                keys.parse(key)
        sealed = subject.get("sealed_before")
        return replace(
            chosen,
            recordings=recordings,
            artists=frozenset(uuid.UUID(a) for a in subject.get("artists") or ()),
            albums=frozenset(uuid.UUID(a) for a in subject.get("albums") or ()),
            devices=frozenset(subject["devices"]) if subject.get("devices") else None,
            clients=frozenset(subject["clients"]) if subject.get("clients") else None,
            sources=frozenset(subject["sources"]) if subject.get("sources") else None,
            sessions=tuple(SessionSpan(s, d, datetime.fromisoformat(a), datetime.fromisoformat(b))
                           for s, d, a, b in subject["sessions"]) if "sessions" in subject else None,
            sealed_before=date.fromisoformat(sealed) if sealed else None,
            ids=frozenset(_unpack(subject.get("ids"))),
            complete=subject.get("complete") is True,
            plays=frozenset(struct.iter_unpack(">II", base64.urlsafe_b64decode(subject.get("plays") or ""))),
        )  # fmt: skip
    except (KeyError, TypeError, ValueError, struct.error):
        return None


# --- what was deleted before ------------------------------------------------------------------------------------------


def deleted(db: Session, user_id: uuid.UUID, *, since: datetime | None = None) -> list[Chosen]:
    """What the person deleted of their listening history (``since``: from then on), without the ids of single plays:
    for plays that arrive afterwards. A song that was playing, a phone that was offline or a service that sends its
    history again must not bring back what is gone."""
    subject = VaultDeletionRecord.subject.op("-", return_type=JSONB())(literal("ids", Text))
    found = select(subject).where(
        VaultDeletionRecord.kind.in_(("listening_history", "listening_selection")),
        VaultDeletionRecord.subject["user_id"].astext == str(user_id))  # fmt: skip
    if since is not None:
        found = found.where(VaultDeletionRecord.created_at >= since)
    subjects: list[Any] = list(db.scalars(found))
    return [chosen for s in subjects if (chosen := from_subject(s or {})) is not None]


def renamed(db: Session, old: str, new: str) -> None:
    """The recording ``old`` is ``new`` now (two tracks were merged): a deleted play of it that a service sends again is
    recognized by either name. Only the moments of the plays that were deleted get the second name; what a record deletes
    after a restore stays the same."""
    mark = struct.pack(">I", zlib.crc32(old.encode()))
    other = zlib.crc32(new.encode())
    column = VaultDeletionRecord.subject["plays"].astext
    for record_id, packed in db.execute(select(VaultDeletionRecord.id, column).where(
            VaultDeletionRecord.kind == "listening_selection", column.is_not(None))).all():  # fmt: skip
        raw = base64.urlsafe_b64decode(packed)
        if mark not in raw:
            continue
        marks = set(struct.iter_unpack(">II", raw))
        more = {(at, other) for at, crc in marks if crc == zlib.crc32(old.encode())} - marks
        if more:
            record = db.get_one(VaultDeletionRecord, record_id)
            record.subject = {**record.subject, "plays": _marks(marks | more)}
    db.flush()


# --- from what was asked for ------------------------------------------------------------------------------------------


def _check(selection: Selection) -> None:
    problems: dict[str, list[str]] = {}
    for name in ("tracks", "artists", "albums", "recordings", "devices", "clients", "sources"):
        if len(getattr(selection, name)) > MAX_VALUES:
            problems[name] = [f"at most {MAX_VALUES} at once"]
    if len(selection.sessions) > MAX_SESSIONS:
        problems["sessions"] = [f"at most {MAX_SESSIONS} at once"]
    for key in selection.recordings:
        try:
            keys.parse(key)
        except ValueError:
            problems["recordings"] = ["not a recording key"]
    if any(d[:2] not in ("d:", "l:", "c:") for d in selection.devices):
        problems["devices"] = ["what the lists of devices call it: d:<id>, l:<name> or c:<app>"]
    for name in ("clients", "devices"):
        if any(_PATH.match(v) for v in getattr(selection, name) if not v.startswith("l:")):
            problems[name] = ["not the name of an app or a device"]
    for source in selection.sources:
        if source not in (keys.NATIVE, keys.IMPORTED):
            try:
                uuid.UUID(source)
            except ValueError:
                problems["sources"] = ["native, imported or the id of an import"]
    if problems:
        raise ValidationFailed(problems)


def resolve(db: Session, user: User, selection: Selection, *, tz: str | None = None) -> Chosen:
    """The selection as keys. ValidationFailed when it can't be read, is empty in time or too large; NotFound for a
    session that isn't the person's."""
    _check(selection)
    if tz is None:
        tz = db.scalar(select(TimeMachineState.tz).where(TimeMachineState.user_id == user.id))
    if tz is None:
        from sonara.services.insights.scope import listening_scope

        tz = listening_scope(db, user, ensure=False).tz
    zone = ZoneInfo(tz)

    def day(value: date) -> datetime:
        return datetime.combine(value, time.min, tzinfo=zone).astimezone(UTC)

    def moment(value: datetime) -> datetime:
        return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC)

    for name in ("since", "until", "first_day", "last_day"):
        if (
            given := getattr(selection, name)
        ) is not None and not 1 < given.year < 9999:  # (in every time zone)
            raise ValidationFailed({name: ["not a day that can be read"]})
    lows = [moment(selection.since)] if selection.since else []
    highs = [moment(selection.until)] if selection.until else []
    lows += [day(selection.first_day)] if selection.first_day else []
    highs += [day(selection.last_day + timedelta(days=1))] if selection.last_day else []
    since, until = max(lows, default=None), min(highs, default=None)
    if since is not None and until is not None and since >= until:
        raise ValidationFailed({"until": ["must be after the beginning"]})
    music = bool(selection.tracks or selection.artists or selection.albums or selection.recordings)
    return Chosen(
        user_id=user.id, tz=tz, since=since, until=until,
        recordings=_music(db, user.id, selection) if music else None,
        artists=frozenset(selection.artists), albums=frozenset(selection.albums),
        devices=frozenset(
            device_key(user.id, None, d[2:], None) if d.startswith("l:") else d for d in selection.devices
        ) if selection.devices else None,
        clients=frozenset(selection.clients) if selection.clients else None,
        sources=frozenset(selection.sources) if selection.sources else None,
        sessions=_sessions(db, user, selection.sessions) if selection.sessions else None,
    )  # fmt: skip


def _heard(user_id: uuid.UUID) -> Any:
    """Every track the person's history or lists say something about."""
    found = [
        select(model.track_id).where(model.user_id == user_id, model.track_id.is_not(None))
        for model in (ListeningEvent, TimeMachineMonth, UserTrackStatistics, PreferenceChange)
    ]
    return union(*found).subquery()


def _music(db: Session, user_id: uuid.UUID, selection: Selection) -> frozenset[str]:
    """Recording keys of the tracks, of what plays of these artists count for (``statistics.credited_artists``, with
    unmatched plays that name them), of the albums and of the recordings themselves."""
    from sonara.services import statistics

    found = {f"t:{t}" for t in selection.tracks} | set(selection.recordings)
    heard = _heard(user_id)
    if selection.artists:
        wanted = list(selection.artists)
        credited = statistics.credited_artists(select(heard.c.track_id))
        found.update(f"t:{t}" for t in db.scalars(
            select(credited.c.track_id).where(in_values(credited.c.artist_id, wanted)).distinct()
        ))  # fmt: skip
        found |= _unmatched_by(db, user_id, wanted)
    if selection.albums:
        table = Track.__table__  # whatever the person's restrictions hide: it is their history
        found.update(f"t:{t}" for t in db.scalars(
            select(table.c.id).where(in_values(table.c.album_id, list(selection.albums)),
                                     table.c.id.in_(select(heard.c.track_id)))
        ))  # fmt: skip
    if len(found) > MAX_RECORDINGS:
        raise ValidationFailed({"artists": [f"more than {MAX_RECORDINGS:,} recordings at once: choose less"]})
    return frozenset(found)


def _unmatched_by(db: Session, user_id: uuid.UUID, artist_ids: list[uuid.UUID]) -> set[str]:
    from sonara.models import Artist

    table = Artist.__table__
    names = [n.lower() for n in db.scalars(select(table.c.name).where(in_values(table.c.id, artist_ids)))]
    if not names:
        return set()
    rows = db.execute(
        select(ListeningEvent.external_recording_id, ListeningEvent.title_snapshot, ListeningEvent.artist_snapshot)
        .where(ListeningEvent.user_id == user_id, ListeningEvent.track_id.is_(None),
               in_values(func.lower(ListeningEvent.artist_snapshot, type_=Text), names))
        .distinct()
    )  # fmt: skip
    found = {keys.recording_key(None, external, title, name) for external, title, name in rows}
    found.update(db.scalars(
        select(TimeMachineMonth.recording_key)
        .where(TimeMachineMonth.user_id == user_id, TimeMachineMonth.track_id.is_(None),
               in_values(func.lower(TimeMachineMonth.artist, type_=Text), names))
        .distinct()
    ))  # fmt: skip
    return found


def _snapshots(db: Session, user_id: uuid.UUID, names: Collection[str]) -> list[tuple[str, str]]:
    """The titles and artists behind ``s:`` keys among the person's unmatched plays (SQL can't make the key)."""
    rows = db.execute(text(
        "SELECT DISTINCT coalesce(title_snapshot, ''), coalesce(artist_snapshot, '') FROM listening_events"
        " WHERE user_id = :u AND track_id IS NULL AND external_recording_id IS NULL"), {"u": user_id})  # fmt: skip
    return [(title, artist) for title, artist in rows if keys.snapshot_key(title, artist) in names]


def _sessions(db: Session, user: User, ids: Iterable[uuid.UUID]) -> tuple[SessionSpan, ...]:
    from sonara.services.insights import scope
    from sonara.services.timemachine import sessions

    out = []
    for session_id in dict.fromkeys(ids):
        with scope.as_person(db, user):
            sc = scope.listening_scope(db, user, ensure=False)
            _, events, _ = sessions.events_of(db, sc, session_id)
        first = db.get(ListeningEvent, session_id)
        if first is None or not events:
            raise NotFound("Session not found.")
        out.append(SessionSpan(events[0].source_key,
                               device_key(user.id, first.device_id, first.device_label, first.client),
                               events[0].started_at, events[-1].started_at))  # fmt: skip
    return tuple(out)


__all__ = [
    "MAX_IDS",
    "MAX_RECORDINGS",
    "Chosen",
    "Selection",
    "SessionSpan",
    "deleted",
    "device_key",
    "from_subject",
    "renamed",
    "resolve",
]
