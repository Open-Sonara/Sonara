"""One's own devices and apps (spec §58.29): the datasets ``devices`` (what was played on them) and ``device_traffic`` (what was sent to
them). Both are only ever about the person who asks.

A play says which device it was on, or, when that device was removed since or was an external app, only a name. An external app
signs in with an app password or key, and what is sent to it is recorded under that, not under the app's name. So plays and
traffic are two datasets: for external apps their rows aren't about the same things, and their days aren't the same either (a
play's is the person's, traffic's is UTC's)."""

from __future__ import annotations

import hashlib
import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import Device, SubsonicCredential, TransferUsageRecord
from sonara.services.insights.infrastructure.cells import (
    DAY_WEEK_MONTH,
    DAYS,
    UTC_DAYS,
    Cell,
    Cells,
    Found,
    Sums,
    rate,
    rows_in,
    total,
)
from sonara.services.insights.infrastructure.names import DEVICE_TYPES, device_kind
from sonara.services.insights.infrastructure.traffic import MEDIA, NETWORKS, PURPOSES
from sonara.services.insights.query import filters, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Items,
    Label,
    Metric,
    Plan,
    Row,
    Table,
    Value,
    register,
)
from sonara.services.insights.query.history_days import _item, _stretches
from sonara.services.timemachine import history
from sonara.services.timemachine.history import Counts, RecordingRow
from sonara.services.timemachine.keys import NATIVE

__all__ = ["NO_GROUP", "QUALITIES", "SOURCES", "TYPES", "DeviceTraffic", "Devices", "Mine", "Thing"]

TYPES = (
    *DEVICE_TYPES.items(),
    ("external", "External app"),
    ("removed", "Removed device or app"),
    ("import", "Named by an import"),
)
QUALITIES = (("lossless", "Lossless"), ("lossy", "Compressed"), ("transcoded", "Converted by this server"))
SOURCES = (("mix", "A mix"), ("radio", "Radio"), ("autoplay", "Autoplay"), ("discover", "Discover"), ("related", "Related songs"),
           ("artist_page", "An artist's page"), ("search", "Search"), ("blend", "Blend"), ("watch", "Watch"),
           ("time_machine", "Time Machine"), ("flow", "Flow"), ("module", "A module"), ("shared_playlist", "A shared playlist"),
           ("playlist", "A playlist"), ("import", "An import"), ("library", "The library"), ("history", "The history"),
           ("insights", "Insights"), ("other", "Something else"))  # fmt: skip
NO_GROUP = "none"
# players of plays that don't say more; the website runs on phones and computers alike
_PLAYERS = {"web": ("Sonara's website", None), "desktop": ("Sonara Desktop", "desktop")}
THINGS = (
    Dimension("device", "Device or app"),
    Dimension("type", "Kind of device", "choice", values=TYPES),
    Dimension("group", "Your group", description="The groups you put your devices in."),
)


@dataclass(frozen=True)
class Thing:
    """A device or app in an answer. ``key`` starts with ``d:`` (a device's id), ``l:`` (only a name is known), ``c:`` (only which
    player it was) or ``s:`` (an app password or key)."""

    key: str
    name: str
    type: str | None
    group: str = NO_GROUP
    detail: str | None = None

    def keys(self) -> dict[str, str | None]:
        return {"device": self.key, "type": self.type, "group": self.group}


UNKNOWN: dict[str, str | None] = {"device": None, "type": None, "group": None}


class Mine:
    """The devices and app passwords of one person, to name what plays and traffic only have a key of."""

    def __init__(self, db: Session, user_id: uuid.UUID) -> None:
        self.devices = {
            str(d.id): d for d in db.scalars(select(Device).where(Device.user_id == user_id).order_by(Device.id))
        }  # fmt: skip
        self.sign_ins = {
            str(c.id): c for c in db.scalars(select(SubsonicCredential).where(SubsonicCredential.user_id == user_id))
        }  # fmt: skip
        self.apps = {c.last_client for c in self.sign_ins.values() if c.last_client}
        self._seen: dict[tuple[str, bool], Thing | None] = {}

    def of_play(self, client_key: str, *, native: bool = True) -> Thing | None:
        """What a play was on (None: it doesn't say)."""
        if (client_key, native) not in self._seen:
            self._seen[client_key, native] = self._of_play(client_key, native)
        return self._seen[client_key, native]

    def _of_play(self, client_key: str, native: bool) -> Thing | None:
        kind, _, name = client_key.partition(":")
        if not name:
            return None
        if kind == "d":
            return self.of_device(name)
        if not native:
            return Thing(client_key, name, "import")
        if kind == "l":
            return Thing(client_key, name, "external" if name in self.apps else "removed")
        app = name.partition(":")[2] if name.startswith("subsonic:") else None
        if app is not None:
            return Thing(client_key, app or "External app", "external")
        player, runs_on = _PLAYERS.get(name, (name, None))
        return Thing(client_key, player, runs_on)

    def of_device(self, device_id: str) -> Thing:
        device = self.devices.get(device_id)
        if device is None:
            return Thing(f"d:{device_id}", "Removed device", "removed")
        kind = device.device_type if device.device_type in DEVICE_TYPES else "other"
        group = f"g:{device.group_name}" if device.group_name else NO_GROUP
        return Thing(f"d:{device_id}", device.name, kind, group, device_kind(device))

    def of_traffic(self, sent_to: Any) -> Thing | None:
        """What data was sent to: a device, or an app password or key."""
        if sent_to is None:
            return None
        if (sign_in := self.sign_ins.get(str(sent_to))) is not None:
            return Thing(f"s:{sign_in.id}", sign_in.name, "external", detail="App password or key")
        return self.of_device(str(sent_to))


def _labels(things: Mapping[str, Thing]) -> dict[tuple[str, str], Label]:
    found = {("device", key): Label(t.name, detail=t.detail) for key, t in things.items()}
    groups = {t.group for t in things.values()}
    found |= {("group", g): Label("In no group" if g == NO_GROUP else g.partition(":")[2]) for g in groups}
    return found


def _names(ctx: Context) -> str:
    """Another name, group or app: other rows for the same plays."""
    devices = select(Device.id, Device.name, Device.group_name, Device.device_type)
    apps = select(SubsonicCredential.id, SubsonicCredential.name, SubsonicCredential.last_client)
    rows = [*ctx.db.execute(devices.where(Device.user_id == ctx.user_id).order_by(Device.id)),
            *ctx.db.execute(apps.where(SubsonicCredential.user_id == ctx.user_id).order_by(SubsonicCredential.id))]  # fmt: skip
    return hashlib.sha256(repr([tuple(r) for r in rows]).encode()).hexdigest()


# --- plays --------------------------------------------------------------------------------------------------------------

_ASKED = {"device": ("client_key", "source_key"), "type": ("client_key", "source_key"), "group": ("client_key", "source_key"),
          "quality": ("quality",), "source": ("source_kind",), "network": ("network",)}  # fmt: skip
_ONLY = {
    "client_key": "clients",
    "source_kind": "source_kinds",
    "quality": "qualities",
    "network": "networks",
}


class Devices(Dataset):
    """Counted from the plays' hours (``history.hours``), where each play says its device, quality, network and what started
    it, as far as it was known."""

    key = "devices"
    label = "Your devices"
    description = "What you played on each of your devices and apps, how well it sounded and what started it."
    listening = True
    evidence = "plays"
    tiebreak = "listened_ms"
    has_items = True
    metrics = (
        Metric("listened_ms", "Listening time", "ms"),
        Metric("plays", "Plays"),
        Metric("completed", "Completed plays"),
        Metric("skips", "Skips"),
        Metric("converted_plays", "Converted", "percent", additive=False,
               description="Plays this server converted to another format or quality, of the plays whose quality is known."),
        Metric("lossless_plays", "Lossless", "percent", additive=False,
               description="Plays that arrived in lossless quality, of the plays whose quality is known."),
    )  # fmt: skip
    dimensions = (
        *DAY_WEEK_MONTH,
        *THINGS,
        Dimension("quality", "Quality", "choice", values=QUALITIES, description="What was sent to the player, not what the file is."),
        Dimension("source", "Started from", "choice", values=SOURCES),
        Dimension("network", "Network", "choice", values=NETWORKS),
    )  # fmt: skip

    def version(self, ctx: Context) -> str:
        return _names(ctx)

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return 20 * plan.span.days

    def run(self, ctx: Context, plan: Plan) -> Table:
        rated = {"converted_plays", "lossless_plays"} & set(plan.metrics)
        read = _Read(ctx, plan, extra=("quality",) if rated else ())
        groups: dict[tuple[str | None, ...], _Counts] = defaultdict(_Counts)
        if not plan.dimensions:
            groups[()] = _Counts()
        seen = _Counts()
        unknown = dict.fromkeys(_ASKED, 0)
        for row, value_of in read.rows():
            ids = tuple(value_of(key) for key in plan.dimensions)
            if any(ids[plan.dimension(key)] not in only for key, only in plan.only.items()):
                continue
            quality = read.column(row, "quality")
            groups[ids].add(row, quality)
            seen.add(row, quality)
            for key in unknown:
                if key in read.asked and value_of(key) is None:
                    unknown[key] += row.plays
        coverage = [
            Coverage(key, seen.plays - n, seen.plays, "plays")
            for key, n in unknown.items() if n
        ]  # fmt: skip
        if rated and seen.plays > seen.quality_known and not unknown["quality"]:
            coverage.append(Coverage("quality", seen.quality_known, seen.plays, "plays"))
        if seen.without_time:
            coverage.append(Coverage("listened_ms", seen.starts - seen.without_time, seen.starts, "starts"))
        return Table([Row(ids, found.values(plan.metrics)) for ids, found in groups.items()], coverage=coverage,
                     labels=_labels(read.things))  # fmt: skip

    def items(self, ctx: Context, plan: Plan) -> Items:
        """The songs behind a row. The reader narrows by lists of values, so a filter has to come down to those."""
        read = _Read(ctx, plan)
        matched = [row.by for row, _value_of in read.rows()]
        if not matched:
            return Items([], 0)
        allowed = [set(values) for values in zip(*matched, strict=True)]
        found = set(matched)
        for group in read.groups:
            if group.by not in found and all(v in some for v, some in zip(group.by, allowed, strict=True)):
                raise ValidationFailed({"filters": ["songs can't be listed for these conditions together; ask for fewer"]})  # fmt: skip
        lists = {_ONLY[c]: sorted(some) for c, some in zip(read.columns, allowed, strict=True) if c in _ONLY}
        days = (
            _stretches(sorted(allowed[read.columns.index("day")]))
            if "day" in read.columns
            else [(plan.span.first, plan.span.last)]
        )
        rows: dict[str, RecordingRow] = {}
        for first, last in days:
            for row in history.recordings(ctx.db, ctx.history, first, last, only=history.Only(**lists)):
                if row.key in rows:
                    rows[row.key].merge(row)
                else:
                    rows[row.key] = row
        library = history.visible_rows(ctx.db, ctx.history, list(rows.values())).tracks
        # a song that isn't there may be gone, or out of the person's sight: without restrictions it can only be gone
        restricted = ctx.history.restrictions.active
        shown = [r for r in rows.values() if r.track_id is None or r.track_id in library or not restricted]
        shown.sort(key=lambda r: (-r.plays, -r.listened_ms, r.key))
        page = shown[plan.offset :] if plan.limit is None else shown[plan.offset : plan.offset + plan.limit]
        # (of summarized plays it isn't known any more which recordings were played where)
        summarized = (
            bool(lists) and history.summarized_until(ctx.db, ctx.history, plan.span.first) is not None
        )
        return Items(
            [_item(r, r.track_id in library) for r in page], len(shown), len(rows) - len(shown), summarized
        )


class _Read:
    """The groups of plays a question needs, and what each is in its dimensions."""

    def __init__(self, ctx: Context, plan: Plan, extra: tuple[str, ...] = ()) -> None:
        self.ctx, self.plan = ctx, plan
        self.asked = {*plan.dimensions, *filters.used_fields(plan.filters), *plan.only}
        wanted = [c for key in (*sorted(self.asked), *extra) for c in _ASKED.get(key, ())]
        days = ("day",) if self.asked & set(DAYS) else ()
        self.columns = tuple(dict.fromkeys((*days, *wanted))) or (
            "year",
        )  # totals need no grouping: any small one does
        self.mine = Mine(ctx.db, ctx.user_id) if "client_key" in self.columns else None
        self.things: dict[str, Thing] = {}
        self.groups = history.hours(ctx.db, ctx.history, plan.span.first, plan.span.last, by=self.columns)  # fmt: skip

    def column(self, row: history.Group, name: str) -> Any:
        return row.by[self.columns.index(name)] if name in self.columns else None

    def rows(self) -> Any:
        for row in self.groups:
            named = self._named(row)

            def value_of(key: str, row: history.Group = row, named: Mapping[str, str | None] = named) -> str | None:  # fmt: skip
                if key in DAYS:
                    return periods.bucket(DAYS[key], self.column(row, "day"), self.ctx.week_starts)
                return named[key]

            if filters.matches(self.plan.filters, value_of):
                yield row, value_of

    def _named(self, row: history.Group) -> dict[str, str | None]:
        named: dict[str, str | None] = {
            "quality": self.column(row, "quality") or None, "source": self.column(row, "source_kind") or None,
            "network": self.column(row, "network") or None, **UNKNOWN,
        }  # fmt: skip
        if self.mine is not None:
            native = self.column(row, "source_key") == NATIVE
            thing = self.mine.of_play(self.column(row, "client_key"), native=native)
            if thing is not None:
                self.things[thing.key] = thing
                named |= thing.keys()
        return named


class _Counts:
    def __init__(self) -> None:
        self.starts = self.plays = self.listened_ms = self.completed = self.skips = self.without_time = 0
        self.quality_known = self.converted = self.lossless = 0

    def add(self, row: Counts, quality: str | None) -> None:
        self.starts += row.events
        self.plays += row.plays
        self.listened_ms += row.listened_ms
        self.completed += row.completed
        self.skips += row.skipped
        self.without_time += row.unknown_duration
        if quality:
            self.quality_known += row.plays
            self.converted += row.plays if quality == "transcoded" else 0
            self.lossless += row.plays if quality == "lossless" else 0

    def values(self, wanted: tuple[str, ...]) -> dict[str, Value]:
        def part(n: int) -> float | None:
            return round(100 * n / self.quality_known, 1) if self.quality_known else None

        found: dict[str, Value] = {
            "listened_ms": self.listened_ms, "plays": self.plays, "completed": self.completed, "skips": self.skips,
            "converted_plays": part(self.converted), "lossless_plays": part(self.lossless),
        }  # fmt: skip
        return {key: found[key] for key in wanted}


# --- what was sent ------------------------------------------------------------------------------------------------------


class DeviceTraffic(Cells):
    key = "device_traffic"
    label = "Data sent to your devices"
    description = f"How much data your devices and apps received from this server and its storage. {UTC_DAYS}"
    metrics = (
        Metric("bytes", "Data sent", "bytes", description="Counted as it was sent; estimated where a signed link was used."),
        Metric("converted_share", "Converted", "percent", additive=False,
               description="Part of the data that this server converted to another format or quality."),
        Metric("remote_share", "Remote", "percent", additive=False,
               description="Part of the data that left the home network, of what is known about it."),
    )  # fmt: skip
    dimensions = (
        *DAY_WEEK_MONTH,
        *THINGS,
        Dimension("media", "Kind of file", "choice", values=MEDIA),
        Dimension("purpose", "Purpose", "choice", values=PURPOSES),
        Dimension("network", "Network", "choice", values=NETWORKS),
    )
    measures = {
        "bytes": total("sent"),
        "converted_share": rate("converted", "not_converted"),
        "remote_share": rate("remote", "home"),
    }

    def first_day(self, ctx: Context) -> date | None:
        from sonara.core.timeutil import utcnow
        from sonara.services.storage import metering

        stored: date | None = ctx.db.scalar(
            select(func.min(TransferUsageRecord.day)).where(TransferUsageRecord.user_id == ctx.user_id)
        )
        if stored is not None:
            return stored
        today = utcnow().date()
        return today if any(_is(row, ctx.user_id) for row in metering.pending(today)) else None

    def version(self, ctx: Context) -> str:
        return _names(ctx)

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return min(20 * plan.span.days, rows_in(ctx.db, TransferUsageRecord.__tablename__))

    def cells(self, ctx: Context, plan: Plan, keys: tuple[str, ...], since: date, until: date) -> Found:
        from sonara.services.storage import metering

        columns = {"media": "media_type", "purpose": "traffic_class", "network": "network"}
        asked_things = {"device", "type", "group"} & set(keys)
        by = list(dict.fromkeys(["day", "delivery", "network", *(columns[k] for k in keys if k in columns),
                                 *(("device_id",) if asked_things else ())]))  # fmt: skip
        rows = metering.grouped(ctx.db, since, until, by, where=TransferUsageRecord.user_id == ctx.user_id,
                                keep=lambda row: _is(row, ctx.user_id))  # fmt: skip
        mine = Mine(ctx.db, ctx.user_id) if asked_things else None
        things: dict[str, Thing] = {}
        cells = []
        for row in rows:
            named: dict[str, str | None] = {k: row[columns[k]] for k in keys if k in columns}
            if mine is not None:
                thing = mine.of_traffic(row["device_id"])
                named |= thing.keys() if thing is not None else UNKNOWN
                if thing is not None:
                    things[thing.key] = thing
            cells.append(Cell(row["day"], named, _sent(row)))
        return Found(cells, labels=_labels(things))

    def covered(self, plan: Plan, sums: Sums) -> list[Coverage]:
        sent, known = sums.get("sent", 0), sums.get("remote", 0) + sums.get("home", 0)
        out = []
        if sums.get("estimated"):
            out.append(Coverage("bytes", round(sent - sums["estimated"]), round(sent), "bytes"))
        if known < sent and ("remote_share" in plan.metrics or "network" in self.needed(plan)):
            out.append(Coverage("network", round(known), round(sent), "bytes"))
        return out


def _is(row: Mapping[str, Any], user_id: uuid.UUID) -> bool:
    return str(row["user_id"]) == str(user_id)


def _sent(row: Mapping[str, Any]) -> dict[str, float]:
    size = row["exact_bytes"] + row["estimated_bytes"]
    out: dict[str, float] = {"sent": size, "estimated": row["estimated_bytes"]}
    out["converted" if row["delivery"] == "transcoded" else "not_converted"] = size
    if row["network"] is not None:
        out["remote" if row["network"] == "remote" else "home"] = size
    return out


register(Devices())
register(DeviceTraffic())
