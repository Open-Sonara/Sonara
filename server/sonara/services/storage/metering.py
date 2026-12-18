"""Transfer metering (spec §50.21.5, §50.21.6, §50.21.14; Phase 34): bytes delivered to listeners per day, location,
user, device, media type, traffic class, delivery and network, billing periods, and what each delivery method can
enforce.

Recording (contract)
    :func:`record_transfer` adds to Redis counters (one hash per day, a field per dimension tuple and metric; cheap,
    from any thread, never raises) that ``storage.usage_flush`` moves into ``transfer_usage_records`` with
    :func:`flush`. Dashboards add today's and yesterday's unflushed counts (:func:`rows`). A response that ends in
    the event loop leaves its counts to a background thread (:func:`counters.later`), so metering never holds up
    other requests.

    * ``exact_bytes``: counted as sent. Proxied streams count what reached the client; local files, cached copies
      and transcodes count what Sonara served; a gateway reports its own counts (``delivery="gateway"``). Since
      Phase 43 servers with only local folders are metered too, unless ``insights.meter_local_streams`` is off
      (:func:`wanted`), and a stored variant sent from this server's disk is ``transcoded`` (it was ``local``).
    * ``estimated_bytes``: direct streaming hands out a signed link and never sees the bytes. Sonara estimates them
      when it signs: the requested range, else the rest of the object, else the remaining duration * bitrate
      (:meth:`Meter.estimate`). A link can be used again until it expires, so this is a floor, never a measurement.
    * ``requests``: stream requests Sonara answered; ``presigns``: signed links it handed out.

    * ``network``: null when a trusted proxy didn't say who the client is (:func:`client_network`).

    A person's rows lose the person and the device when the account is deleted (:func:`forget`); the totals stay.

    These never feed the location totals in ``storage_usage_records`` (Sonara's own provider requests and bytes);
    cost estimates add direct estimates and gateway traffic to them (see :mod:`~sonara.services.storage.pricing`).

Traffic classes
    ``purpose`` on ``/stream``, ``/stream-info`` and ``/videos/{id}/stream`` (``stream``, ``prefetch``, ``offline``,
    ``sync``) is recorded as the traffic class (``interactive``, ``prefetch``, ``offline``, ``sync``); background work
    records ``background``.

Billing periods
    :func:`billing_period` gives the current period from the cycle start day (``storage_budget.billing_cycle_day``,
    overridden by a provider's ``pricing.billing_cycle_day``); days 29-31 mean the month's last day in shorter
    months. Month-to-date estimates, projections, budgets and the cost threshold's notifications follow it.

Enforcement capabilities
    :func:`capabilities` says per delivery method whether transfer limits can be enforced (``strict``: Sonara or a
    gateway sees every byte) or only estimated (direct links), and whether access can be revoked before a link
    expires. CORS is never access control.
"""

from __future__ import annotations

import calendar
import logging
import uuid
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import ColumnElement, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.responses import FileResponse
from starlette.types import Message, Receive, Scope, Send

from sonara.core.ids import uuid7
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import StorageLocation, StorageProvider, TransferUsageRecord, User
from sonara.models.storage import DELIVERIES, NETWORKS, TRAFFIC_CLASSES, TRANSFER_MEDIA_TYPES
from sonara.services import counters
from sonara.services import metrics as server_metrics

logger = logging.getLogger("sonara.storage.metering")

METRICS = ("exact_bytes", "estimated_bytes", "requests", "presigns")
DIMENSIONS = ("location_id", "user_id", "device_id", "media_type", "traffic_class", "delivery", "network")
PURPOSES = ("stream", "prefetch", "offline", "sync")
PURPOSE_CLASSES = {"stream": "interactive", "prefetch": "prefetch", "offline": "offline", "sync": "sync"}
# Deliveries that transfer from a cloud provider (as opposed to the server's disks and the cache)
CLOUD_DELIVERIES = ("proxied", "direct", "gateway")
COUNTERS = counters.DayCounters("storage:transfer")


def traffic_class(purpose: str | None) -> str:
    return PURPOSE_CLASSES.get(purpose or "stream", "interactive")


# --- recording ----------------------------------------------------------------------------------------------------


def wanted(db: Session) -> bool:
    """Whether stream requests are metered: always with a remote location (costs and allowances need it), and on
    servers with only local folders while ``insights.meter_local_streams`` is on."""
    from sonara.services.insights import config
    from sonara.services.storage import media

    return media.remote_enabled(db) or config.settings(db).meter_local_streams


def record_transfer(
    *,
    location_id: uuid.UUID | str | None,
    user_id: uuid.UUID | str | None = None,
    device_id: uuid.UUID | str | None = None,
    media_type: str = "audio",
    traffic_class: str,
    delivery: str,
    exact_bytes: int = 0,
    estimated_bytes: int = 0,
    requests: int = 0,
    presigns: int = 0,
    network: str | None = None,
) -> None:
    """Add to today's transfer counters. Never raises (metering must not break playback); unknown values are
    dropped with a debug log."""
    values = _increments(
        location_id=location_id, user_id=user_id, device_id=device_id, media_type=media_type,
        traffic_class=traffic_class, delivery=delivery, exact_bytes=exact_bytes, estimated_bytes=estimated_bytes,
        requests=requests, presigns=presigns, network=network,
    )  # fmt: skip
    if not values:
        return
    try:
        pipe = get_redis().pipeline()
        COUNTERS.add_to(pipe, values)
        pipe.execute()
    except Exception:
        logger.debug("transfer not recorded", exc_info=True)


def _increments(*, location_id: uuid.UUID | str | None, user_id: uuid.UUID | str | None,
                device_id: uuid.UUID | str | None, media_type: str, traffic_class: str, delivery: str,
                exact_bytes: int, estimated_bytes: int, requests: int, presigns: int,
                network: str | None) -> dict[str, int]:  # fmt: skip
    """What a transfer adds to the day's hash: a field per dimension tuple and metric (empty for nothing to add)."""
    try:
        if (media_type not in TRANSFER_MEDIA_TYPES or traffic_class not in TRAFFIC_CLASSES
                or delivery not in DELIVERIES or (network is not None and network not in NETWORKS)):  # fmt: skip
            logger.debug("transfer not recorded: unknown dimension",
                         extra={"media_type": media_type, "traffic_class": traffic_class, "delivery": delivery})  # fmt: skip
            return {}
        values = {"exact_bytes": exact_bytes, "estimated_bytes": estimated_bytes, "requests": requests,
                  "presigns": presigns}  # fmt: skip
        dims = "|".join(str(v) if v else "-" for v in (location_id, user_id, device_id, media_type, traffic_class,
                                                       delivery, network))  # fmt: skip
        return {f"{dims}|{name}": int(v) for name, v in values.items() if v and int(v) > 0}
    except Exception:
        logger.debug("transfer not recorded", exc_info=True)
        return {}


def _uuid(raw: str) -> uuid.UUID | None:
    if raw == "-":
        return None
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def _parse(values: Mapping[Any, Any]) -> dict[tuple[Any, ...], dict[str, int]]:
    """``{dimension tuple: {metric: amount}}`` from a counter hash."""
    out: dict[tuple[Any, ...], dict[str, int]] = {}
    for field, amount in values.items():
        parts = str(field).split("|")
        if len(parts) != len(DIMENSIONS) + 1 or parts[-1] not in METRICS:
            continue
        loc, user, device, media_type, cls, delivery, network = parts[:-1]
        if loc != "-" and _uuid(loc) is None:
            continue
        dims = (
            _uuid(loc),
            _uuid(user),
            _uuid(device),
            media_type,
            cls,
            delivery,
            None if network == "-" else network,
        )
        out.setdefault(dims, dict.fromkeys(METRICS, 0))[parts[-1]] += int(amount)
    return out


def flush(db: Session) -> int:
    """Move the transfer counters into ``transfer_usage_records`` (adding to each day's row). Returns rows touched.

    Each count is written once (:mod:`~sonara.services.counters`). Traffic of an account that was deleted since it
    was counted is kept without the person."""
    touched = 0
    for claim in COUNTERS.claim(db):
        grouped = _without_gone(db, _parse(claim.values))
        locations = {d[0] for d in grouped if d[0] is not None}
        known = set(db.scalars(select(StorageLocation.id).where(StorageLocation.id.in_(locations)))) if locations \
            else set()  # fmt: skip
        try:
            with db.begin_nested():
                for dims, metrics in grouped.items():
                    if dims[0] is not None and dims[0] not in known:
                        continue  # the location was deleted meanwhile
                    values = {k: v for k, v in metrics.items() if v}
                    if not values:
                        continue
                    stmt = insert(TransferUsageRecord).values(id=uuid7(), day=claim.day, **dict(zip(DIMENSIONS, dims,
                                                                                              strict=True)), **values)  # fmt: skip
                    stmt = stmt.on_conflict_do_update(
                        constraint="uq_transfer_usage_records_dims",
                        set_={
                            name: getattr(TransferUsageRecord, name) + stmt.excluded[name] for name in values
                        },
                    )
                    db.execute(stmt)
                    touched += 1
        except Exception:
            logger.warning(
                "transfer flush failed; counts kept", extra={"day": claim.day.isoformat()}, exc_info=True
            )
            claim.put_back()
    return touched


def _without_gone(
    db: Session, grouped: dict[tuple[Any, ...], dict[str, int]]
) -> dict[tuple[Any, ...], dict[str, int]]:
    """The same counts, with the person and the device left out where the account doesn't exist any more."""
    people = {d[1] for d in grouped if d[1] is not None}
    gone = people - set(db.scalars(select(User.id).where(User.id.in_(people)))) if people else set()
    if not gone:
        return grouped
    out: dict[tuple[Any, ...], dict[str, int]] = {}
    for dims, values in grouped.items():
        key = (dims[0], None, None, *dims[3:]) if dims[1] in gone else dims
        entry = out.setdefault(key, dict.fromkeys(METRICS, 0))
        for name, amount in values.items():
            entry[name] += amount
    return out


_FORGET = text("""
WITH gone AS (
    DELETE FROM transfer_usage_records t
    WHERE (t.user_id IS NOT NULL OR t.device_id IS NOT NULL) AND (t.user_id = ANY(:users) OR t.day < CAST(:before AS date)
          OR (:everyone AND NOT EXISTS (SELECT 1 FROM users u WHERE u.id = t.user_id)))
    RETURNING *
)
INSERT INTO transfer_usage_records AS kept (id, day, location_id, user_id, device_id, media_type, traffic_class,
    delivery, network, exact_bytes, estimated_bytes, requests, presigns)
SELECT gen_random_uuid(), day, location_id, NULL, NULL, media_type, traffic_class, delivery, network,
       sum(exact_bytes), sum(estimated_bytes), sum(requests), sum(presigns)
FROM gone GROUP BY day, location_id, media_type, traffic_class, delivery, network
ON CONFLICT ON CONSTRAINT uq_transfer_usage_records_dims DO UPDATE SET
    exact_bytes = kept.exact_bytes + EXCLUDED.exact_bytes,
    estimated_bytes = kept.estimated_bytes + EXCLUDED.estimated_bytes,
    requests = kept.requests + EXCLUDED.requests,
    presigns = kept.presigns + EXCLUDED.presigns
""")


def forget(db: Session, user_ids: Collection[uuid.UUID] = ()) -> None:
    """Keep the totals of these accounts' traffic without the person and the device (Phase 43). Without ids: of every
    account that doesn't exist any more (the daily clean-up, for accounts removed some other way)."""
    db.execute(_FORGET, {"users": list(user_ids), "everyone": not user_ids, "before": None})


def forget_before(db: Session, before: date) -> int:
    """Keep the totals of the days before ``before`` without whose traffic it was and on which device
    (``insights.retention.transfers``). Returns how many rows were added up."""
    mine = or_(TransferUsageRecord.user_id.is_not(None), TransferUsageRecord.device_id.is_not(None))
    count = (
        db.scalar(
            select(func.count())
            .select_from(TransferUsageRecord)
            .where(TransferUsageRecord.day < before, mine)
        )
        or 0
    )
    if count:
        db.execute(_FORGET, {"users": [], "everyone": False, "before": before})
    return count


def export(db: Session, user_id: uuid.UUID) -> Iterator[dict[str, Any]]:
    """The person's own traffic for their data export, a row per day and dimension. Locations are the server's
    business: ``delivery`` says whether it came from the cloud."""
    from sonara.models import Device
    from sonara.models.subsonic import SubsonicCredential

    names: dict[uuid.UUID, str] = {}
    for owned in (SubsonicCredential, Device):
        for own_id, name in db.execute(select(owned.id, owned.name).where(owned.user_id == user_id)):
            names[own_id] = name
    rows = db.execute(
        select(TransferUsageRecord).where(TransferUsageRecord.user_id == user_id)
        .order_by(TransferUsageRecord.day, TransferUsageRecord.id).execution_options(yield_per=1000)
    ).scalars()  # fmt: skip
    for r in rows:
        yield {
            "day": r.day.isoformat(), "device": names.get(r.device_id) if r.device_id else None,
            "media": r.media_type, "purpose": r.traffic_class, "delivery": r.delivery, "network": r.network,
            "bytes": int(r.exact_bytes or 0), "estimated_bytes": int(r.estimated_bytes or 0),
            "requests": int(r.requests or 0), "signed_links": int(r.presigns or 0),
        }  # fmt: skip


def pending(day: date) -> list[dict[str, Any]]:
    """A day's counts not flushed yet, as rows like :func:`rows` returns."""
    return [
        {"day": day, **dict(zip(DIMENSIONS, dims, strict=True)), **metrics}
        for dims, metrics in _parse(COUNTERS.read(day)).items()
    ]


def rows(db: Session, since: date, until: date) -> list[dict[str, Any]]:
    """Every transfer row from ``since`` to ``until`` (inclusive), today's and yesterday's unflushed counts added."""
    stmt = select(TransferUsageRecord).where(
        TransferUsageRecord.day >= since, TransferUsageRecord.day <= until
    )
    out = [{"day": r.day, **{d: getattr(r, d) for d in DIMENSIONS}, **{m: int(getattr(r, m) or 0) for m in METRICS}}
           for r in db.scalars(stmt)]  # fmt: skip
    today = utcnow().date()
    for day in (today - timedelta(days=1), today):
        if since <= day <= until:
            out.extend(pending(day))
    return out


def grouped(db: Session, since: date, until: date, by: Sequence[str], *,
            where: ColumnElement[bool] | None = None,
            keep: Callable[[dict[str, Any]], bool] | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """Transfers from ``since`` to ``until`` (inclusive) added up by ``by`` (``day`` and :data:`DIMENSIONS`) in the
    database, with today's and yesterday's counts that aren't written yet. ``where`` picks rows; ``keep`` has to say the
    same of a row of :func:`pending`."""
    columns = [getattr(TransferUsageRecord, name) for name in by]
    stmt = select(*columns, *(func.sum(getattr(TransferUsageRecord, m)) for m in METRICS)).where(
        TransferUsageRecord.day >= since, TransferUsageRecord.day <= until
    )
    if where is not None:
        stmt = stmt.where(where)
    out: dict[tuple[Any, ...], dict[str, int]] = {}
    for row in db.execute(stmt.group_by(*columns) if columns else stmt).all():
        values = [int(v or 0) for v in row[len(columns) :]]
        out[tuple(row[: len(columns)])] = dict(zip(METRICS, values, strict=True))
    today = utcnow().date()
    for day in (today - timedelta(days=1), today):
        for waiting in pending(day) if since <= day <= until else ():
            if keep is not None and not keep(waiting):
                continue
            sums = out.setdefault(tuple(waiting[name] for name in by), dict.fromkeys(METRICS, 0))
            for metric in METRICS:
                sums[metric] += int(waiting[metric])
    return [{**dict(zip(by, key, strict=True)), **sums} for key, sums in out.items()]


# --- metering a response ------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Meter:
    """Who a stream request is for, carried to where the bytes are sent (:func:`media.stream_object` and friends)."""

    traffic_class: str = "interactive"
    user_id: uuid.UUID | None = None
    device_id: uuid.UUID | None = None
    media_type: str = "audio"
    network: str | None = None
    duration_s: float | None = None
    bitrate_kbps: int | None = None
    ranged: bool = False  # the client asked for a part of the file

    def _request(self, delivery: str) -> counters.Increment:
        """Phase 43: one answered stream request, for the server's own numbers (no person, no file)."""
        kind = "range" if self.ranged else "full"
        return server_metrics.increment("range_request", self.media_type, delivery, kind)

    def record(self, *, location_id: uuid.UUID | None, delivery: str, exact_bytes: int = 0,
               estimated_bytes: int = 0, requests: int = 0, presigns: int = 0) -> None:  # fmt: skip
        record_transfer(location_id=location_id, user_id=self.user_id, device_id=self.device_id,
                        media_type=self.media_type, traffic_class=self.traffic_class, delivery=delivery,
                        exact_bytes=exact_bytes, estimated_bytes=estimated_bytes, requests=requests, presigns=presigns,
                        network=self.network)  # fmt: skip

    def served(self, location_id: uuid.UUID | None, delivery: str) -> Callable[[int], None]:
        """A callback for a response that ends having sent ``n`` bytes. It never waits: responses end in the event
        loop, where a slow Redis would hold up every other request."""

        def done(n: int) -> None:
            values = _increments(
                location_id=location_id, user_id=self.user_id, device_id=self.device_id, media_type=self.media_type,
                traffic_class=self.traffic_class, delivery=delivery, exact_bytes=n, estimated_bytes=0, requests=1,
                presigns=0, network=self.network,
            )  # fmt: skip
            counters.later([(COUNTERS, values), self._request(delivery)])

        return done

    def estimate(self, *, size: int | None, range_header: str | None) -> int:
        """What a signed link is expected to transfer: the requested range, else the rest of the object from the
        range's start, else the remaining duration * bitrate (0 when nothing is known)."""
        start, end = _range_bounds(range_header)
        if size is not None and size > 0:
            if start is None:
                return int(size)
            if start < 0:  # a suffix range: the last -start bytes
                return min(int(size), -start)
            last = min(end if end is not None else size - 1, size - 1)
            return max(0, last - start + 1)
        if start is not None and end is not None and start >= 0:
            return max(0, end - start + 1)
        if self.duration_s and self.bitrate_kbps:
            return int(self.duration_s * self.bitrate_kbps * 1000 / 8)
        return 0

    def direct(self, location_id: uuid.UUID | None, *, size: int | None, range_header: str | None) -> None:
        """Record a signed link handed out for direct streaming (an estimate)."""
        self.record(location_id=location_id, delivery="direct", presigns=1,
                    estimated_bytes=self.estimate(size=size, range_header=range_header))  # fmt: skip
        counters.later([self._request("direct")])


def _range_bounds(header: str | None) -> tuple[int | None, int | None]:
    """(start, end) of the first range of a ``Range`` header; a suffix range ``-N`` is (-N, None)."""
    if not header:
        return None, None
    unit, sep, spec = header.partition("=")
    if not sep or unit.strip().lower() != "bytes":
        return None, None
    first = spec.split(",")[0].strip()
    a, dash, b = first.partition("-")
    a, b = a.strip(), b.strip()
    if not dash:
        return None, None
    if not a:
        return (-int(b), None) if b.isdigit() else (None, None)
    if not a.isdigit():
        return None, None
    return int(a), int(b) if b.isdigit() else None


def client_network(request: Any) -> str | None:
    """``local`` or ``remote`` as playback routing sees the client, for the records. None when the request came through
    a trusted proxy that didn't say who the client is (Phase 43): routing then goes by the proxy's own address, which
    is a fine guess for picking a copy and a wrong one to write down."""
    from sonara.core import net, network

    try:
        return network.client_network(request) if net.client_known(request) else None
    except Exception:
        return None


def meter_for(
    request: Any,
    *,
    user: Any,
    purpose: str | None = None,
    device_id: uuid.UUID | None = None,
    media_type: str = "audio",
    duration_s: float | None = None,
    bitrate_kbps: int | None = None,
) -> Meter:
    headers = getattr(request, "headers", None)
    if device_id is None:  # a Subsonic app's credential (``subsonic.media.mark``)
        device_id = getattr(getattr(request, "state", None), "meter_device", None)
    return Meter(traffic_class=traffic_class(purpose), user_id=getattr(user, "id", None), device_id=device_id,
                 media_type=media_type, network=client_network(request), duration_s=duration_s,
                 bitrate_kbps=bitrate_kbps, ranged=bool(headers and headers.get("range")))  # fmt: skip


class MeteredFileResponse(FileResponse):
    """A ``FileResponse`` that reports how many body bytes it sent (ranges, HEAD and disconnects included) when it
    ends."""

    def __init__(self, *args: Any, on_done: Callable[[int], None], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.on_done = on_done

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        sent = 0
        length = 0

        async def counting(message: Message) -> None:
            nonlocal sent, length
            kind = message.get("type")
            if kind == "http.response.start":
                for name, value in message.get("headers", []):
                    if name.lower() == b"content-length" and value.isdigit():
                        length = int(value)
            elif kind == "http.response.body":
                sent += len(message.get("body", b""))
            elif kind == "http.response.pathsend":  # the server sends the whole file itself
                sent += length
            await send(message)

        try:
            await super().__call__(scope, receive, counting)
        finally:
            if scope.get("type") == "http" and str(scope.get("method", "GET")).upper() == "GET":
                try:
                    self.on_done(sent)
                except Exception:
                    logger.debug("served bytes not recorded", exc_info=True)


def file_response(path: Any, *, meter: Meter | None, location_id: uuid.UUID | None, delivery: str,
                  **kwargs: Any) -> FileResponse:  # fmt: skip
    """A file response, metered when there's a meter."""
    if meter is None:
        return FileResponse(path, **kwargs)
    return MeteredFileResponse(path, on_done=meter.served(location_id, delivery), **kwargs)


# --- billing periods (contract) -----------------------------------------------------------------------------------


def _anchor(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _shift(year: int, month: int, by: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + by
    return index // 12, index % 12 + 1


def period_containing(cycle_day: int, day: date) -> tuple[date, date]:
    """The billing period (start inclusive, end exclusive) containing ``day`` when periods start on ``cycle_day``."""
    cycle_day = max(1, min(31, int(cycle_day)))
    start = _anchor(day.year, day.month, cycle_day)
    if day < start:
        start = _anchor(*_shift(day.year, day.month, -1), cycle_day)
    end = _anchor(*_shift(start.year, start.month, 1), cycle_day)
    return start, end


def cycle_day(db: Session, *, provider_id: uuid.UUID | None = None) -> int:
    """The day billing periods start: the provider's own (its profile's ``billing_cycle_day``) or the installation's."""
    from sonara.services.settings import StorageBudgetSettings, get_group

    if provider_id is not None:
        provider = db.get(StorageProvider, provider_id)
        value = (provider.pricing or {}).get("billing_cycle_day") if provider is not None else None
        if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 31:
            return value
    return get_group(db, "storage_budget", StorageBudgetSettings).billing_cycle_day


def billing_period(
    db: Session, *, provider_id: uuid.UUID | None = None, today: date | None = None
) -> tuple[date, date]:
    """The current billing period (start inclusive, end exclusive) of the installation or a provider (contract)."""
    return period_containing(cycle_day(db, provider_id=provider_id), today or utcnow().date())


# --- enforcement capabilities (contract) --------------------------------------------------------------------------

DIRECT_NOTE = ("Direct links are estimated: Sonara signs a short-lived link and never sees the bytes. Anyone who has a "
               "link can use it again until it expires; it can't be revoked. CORS settings aren't access control.")  # fmt: skip
PROXIED_NOTE = (
    "Every byte passes through Sonara, so limits are enforced exactly; it uses this server's bandwidth."
)
GATEWAY_NOTE = ("The gateway checks each request against Sonara's authorization and counts the bytes it sends, so "
                "limits are enforced before the provider is read.")  # fmt: skip


def _entry(*, available: bool, enforcement: str, metering: str, revocable: bool, active: bool,
           server_bandwidth: bool, note: str) -> dict[str, Any]:  # fmt: skip
    return {"available": available, "enforcement": enforcement, "metering": metering, "revocable": revocable,
            "single_use": False, "uses_server_bandwidth": server_bandwidth, "active": active, "note": note}  # fmt: skip


def remaining_budget(db: Session) -> float | None:
    """What's left of the installation's estimated cost allowance this billing period, from the last budget
    evaluation (None without an allowance). An estimate, like every budget figure."""
    from sonara.models import StorageBudgetState
    from sonara.services.storage import budgets

    if budgets.settings(db).monthly_allowance is None:
        return None
    state = db.scalars(select(StorageBudgetState).where(StorageBudgetState.provider_id.is_(None))).first()
    if state is None or state.allowance is None:
        return None
    return round(max(0.0, float(state.allowance) - float(state.estimated_cost or 0)), 4)


def capabilities(db: Session, location: StorageLocation) -> dict[str, Any]:
    """What each delivery method can enforce for ``location`` (contract): ``direct`` (estimated, never revocable),
    ``proxied`` (strict), ``gateway`` (strict, only when the location has a gateway option; None otherwise), the
    location's ``mode`` and the ``effective`` enforcement of that mode."""
    from sonara.services.storage import registry
    from sonara.services.storage.base import Capability

    provider = (
        location.provider if location.provider is not None else db.get(StorageProvider, location.provider_id)
    )
    local = provider is not None and provider.kind == "local"
    caps = registry.capabilities_for(db, location, provider)
    mode = location.streaming_mode
    can_sign = not local and Capability.PRESIGNED_URLS in caps
    gateway_option = (getattr(location, "options", None) or {}).get("gateway") or {}
    gateway_option = (
        gateway_option if gateway_option.get("credential_id") else None
    )  # set up: an address and a secret
    direct = _entry(available=can_sign, enforcement="estimated", metering="estimated", revocable=False,
                    active=can_sign and mode in ("direct", "auto"), server_bandwidth=False, note=DIRECT_NOTE)  # fmt: skip
    proxied = _entry(available=True, enforcement="strict", metering="exact", revocable=True,
                     active=local or mode in ("proxied", "auto") or not can_sign, server_bandwidth=not local,
                     note="Served from this server's disks." if local else PROXIED_NOTE)  # fmt: skip
    gateway = (
        _entry(available=True, enforcement="strict", metering="reported", revocable=True, active=mode == "gateway",
               server_bandwidth=False, note=GATEWAY_NOTE)
        if gateway_option and not local
        else None
    )  # fmt: skip
    if local or (mode == "gateway" and gateway is not None):
        effective = "strict"
    elif mode == "direct" and can_sign:
        effective = "estimated"
    elif mode == "auto" and can_sign:
        effective = "mixed"  # direct for files the client plays as they are, proxied for the rest
    else:
        effective = "strict"
    return {"direct": direct, "proxied": proxied, "gateway": gateway, "mode": mode, "effective": effective}


def flavor_capabilities(kind: str, presigned: bool) -> dict[str, Any]:
    """The same matrix for a provider flavor, before any location exists (``GET /storage/flavors``)."""
    local = kind == "local"
    return {
        "direct": _entry(available=presigned and not local, enforcement="estimated", metering="estimated",
                         revocable=False, active=False, server_bandwidth=False, note=DIRECT_NOTE),
        "proxied": _entry(available=True, enforcement="strict", metering="exact", revocable=True, active=False,
                          server_bandwidth=not local, note=PROXIED_NOTE),
        "gateway": _entry(available=kind == "s3", enforcement="strict", metering="reported", revocable=True,
                          active=False, server_bandwidth=False, note=GATEWAY_NOTE),
    }  # fmt: skip


__all__ = [
    "CLOUD_DELIVERIES",
    "PURPOSES",
    "Meter",
    "MeteredFileResponse",
    "billing_period",
    "capabilities",
    "cycle_day",
    "file_response",
    "flavor_capabilities",
    "flush",
    "forget",
    "grouped",
    "meter_for",
    "pending",
    "period_containing",
    "record_transfer",
    "rows",
    "traffic_class",
    "wanted",
]
