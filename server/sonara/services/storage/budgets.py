"""Budget protection and usage alerts (spec §50.21.9, §50.21.5 reporting side, §50.21.13 events; Phase 34).

:func:`evaluate` runs after every usage flush (``storage.usage_flush``, every five minutes) and with the hourly
``storage.costs`` check. It does nothing on a server without remote locations and without ``storage_budget``
settings. Otherwise, per billing period (:func:`metering.billing_period`):

* **Billing period resets**: when the installation's or a provider's period moves on, ``storage.billing_period_reset``
  is emitted and that scope's flags are cleared (a scope seen for the first time emits nothing).
* **Estimated cost allowances**: the installation's ``monthly_allowance`` (locations priced in the budget's currency,
  over the installation's billing period) and ``provider_allowances`` (each provider's own period and currency).
  Crossing each of ``warning_percents`` notifies administrators once per period and emits
  ``storage.budget_threshold_reached``. At ``emergency_suspend_percent`` the scope is **suspended**: the quota
  enforcement reads :func:`suspended` (``costs.suspended``) to stop cloud playback, and background work pauses.
  An estimate, not a spending cap: a provider's bill can differ and arrive later.
* **Replication storage** (``max_replication_storage_gb``): stored copies (``media_asset_locations`` present,
  archived or restoring) at or over it pause replication (``costs.background_allowed(purpose="replication")``).
* **Background requests** (``max_background_requests``): requests background work made this billing period at or
  over it pause background work until the period ends.
* **Transfer and request alerts** (``transfer_alerts``, ``request_alerts``): report-only allowances per installation,
  provider, location or user and per day, ISO week, calendar month or billing period; crossings of each percentage
  emit ``storage.bandwidth_threshold_reached`` / ``storage.request_threshold_reached`` and notify once.
* **Cache hit rate** (``cache_hit_rate_floor``): below it over ``cache_hit_rate_days`` (with enough lookups), emits
  ``storage.cache_hit_rate_low`` once a day.

Flags live in ``storage_budget_states`` (one row for the installation, one per provider); lifting a flag resumes jobs
that waited for it. Nothing here deletes or moves media, and suspending cloud playback never marks files missing.
"""

from __future__ import annotations

import logging
import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy import ColumnElement, exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import (
    MediaAssetLocation,
    StorageBudgetState,
    StorageLocation,
    StorageProvider,
    StorageUsageRecord,
    User,
)
from sonara.services.settings import StorageBudgetSettings, get_group
from sonara.services.storage import metering, usage

logger = logging.getLogger("sonara.storage.budgets")

GB = 1024**3
ONCE_TTL_S = 40 * 86400


def settings(db: Session) -> StorageBudgetSettings:
    return get_group(db, "storage_budget", StorageBudgetSettings)


# --- flags (read by enforcement and background work) --------------------------------------------------------------


def _flagged(db: Session, provider_id: uuid.UUID | None) -> list[StorageBudgetState]:
    scope: ColumnElement[bool] = StorageBudgetState.provider_id.is_(None)
    if provider_id is not None:
        scope = or_(scope, StorageBudgetState.provider_id == provider_id)
    return list(db.scalars(select(StorageBudgetState).where(
        scope, or_(StorageBudgetState.suspended.is_(True), StorageBudgetState.background_paused.is_(True),
                   StorageBudgetState.replication_paused.is_(True)))))  # fmt: skip


def suspended(db: Session, *, provider_id: uuid.UUID | None = None) -> bool:
    """Whether cloud playback is suspended by the budget (installation-wide, or for ``provider_id``)."""
    return any(s.suspended for s in _flagged(db, provider_id))


def any_suspended(db: Session) -> bool:
    """Whether the budget suspended cloud playback anywhere (installation-wide or for any provider)."""
    return bool(db.scalar(select(exists().where(StorageBudgetState.suspended.is_(True)))))


def background_reason(
    db: Session, *, provider_id: uuid.UUID | None = None, purpose: str | None = None
) -> str | None:
    """Why the budget pauses background work now (None when it doesn't)."""
    for state in _flagged(db, provider_id):
        if state.suspended:
            return "the estimated cost reached the budget's emergency suspension"
        if state.background_paused:
            return "background work reached its request allowance for this billing period"
        if state.replication_paused and purpose == "replication":
            return "stored copies reached the budget's replication storage allowance"
    return None


def _state(
    db: Session, provider_id: uuid.UUID | None, period: tuple[date, date]
) -> tuple[StorageBudgetState, bool]:
    """The scope's state row (created on first sight) and whether its billing period just moved on."""
    stmt = select(StorageBudgetState).where(
        StorageBudgetState.provider_id.is_(None) if provider_id is None else StorageBudgetState.provider_id == provider_id
    )  # fmt: skip
    state = db.scalar(stmt)
    if state is None:
        state = StorageBudgetState(provider_id=provider_id, period_start=period[0], period_end=period[1])
        db.add(state)
        db.flush()
        return state, False
    reset = state.period_start != period[0]
    if reset:
        state.period_start, state.period_end = period
        state.suspended, state.suspended_at = False, None
        state.background_paused = False
        state.estimated_cost, state.percent = None, None
    state.checked_at = utcnow()
    return state, reset


# --- helpers ------------------------------------------------------------------------------------------------------


def _once(key: str, ttl_s: int = ONCE_TTL_S) -> bool:
    try:
        return bool(get_redis().set(key, "1", nx=True, ex=ttl_s))
    except Exception:
        logger.debug("redis unavailable for storage budget notifications", exc_info=True)
        return False


def _notify(
    db: Session, title: str, body: str, *, kind: str, group: str, data: dict[str, Any] | None = None
) -> None:
    from sonara.services import notifications

    notifications.notify_permission(db, "storage.manage", "system", title, body, data={"kind": kind, **(data or {})},
                                    group_key=f"storage-budget:{group}")  # fmt: skip


def _emit(db: Session, event: str, payload: dict[str, Any]) -> None:
    from sonara.services import hooks

    try:
        hooks.emit(db, event, payload)
    except Exception:
        logger.warning("storage budget event not emitted", extra={"event": event}, exc_info=True)


def _money(amount: float, currency: str | None) -> str:
    return f"{amount:,.2f} {currency}" if currency else f"{amount:,.2f}"


def calendar_period(kind: str, today: date, *, cycle_day: int) -> tuple[date, date]:
    """(start inclusive, end exclusive) of ``day``, ``week`` (ISO, from Monday), ``month`` or ``billing``."""
    if kind == "day":
        return today, today + timedelta(days=1)
    if kind == "week":
        start = today - timedelta(days=today.weekday())
        return start, start + timedelta(days=7)
    if kind == "month":
        return metering.period_containing(1, today)
    return metering.period_containing(cycle_day, today)


def _usage_sum(
    db: Session, location_ids: list[uuid.UUID], since: date, until: date, *columns: str
) -> dict[str, int]:
    """Sums of ``storage_usage_records`` columns over locations and days (unflushed counts of today and yesterday
    added)."""
    out = dict.fromkeys(columns, 0)
    if not location_ids:
        return out
    row = db.execute(select(*(func.coalesce(func.sum(getattr(StorageUsageRecord, c)), 0) for c in columns))
                     .where(StorageUsageRecord.location_id.in_(location_ids), StorageUsageRecord.day >= since,
                            StorageUsageRecord.day <= until)).one()  # fmt: skip
    for name, value in zip(columns, row, strict=True):
        out[name] = int(value or 0)
    today = utcnow().date()
    for day in (today - timedelta(days=1), today):
        if since <= day <= until:
            for location_id in location_ids:
                pending = usage.pending(location_id, day)
                for name in columns:
                    out[name] += int(pending.get(name, 0))
    return out


# --- evaluation ---------------------------------------------------------------------------------------------------


def evaluate(db: Session) -> dict[str, Any]:
    """Evaluate budgets and alerts now (see the module docstring). Never raises on a single failing part."""
    from sonara.services.storage import media

    cfg = settings(db)
    remote = media.remote_enabled(db)
    if not cfg.configured() and not remote:
        _clear_stale(db)
        return {"evaluated": False}
    today = utcnow().date()
    result: dict[str, Any] = {"evaluated": True, "resets": 0, "crossings": 0}
    install_period = metering.period_containing(cfg.billing_cycle_day, today)
    install, reset = _state(db, None, install_period)
    if reset:
        result["resets"] += 1
        _emit(db, "storage.billing_period_reset", {"provider_id": None, "period_start": install_period[0].isoformat(),
                                                    "period_end": install_period[1].isoformat()})  # fmt: skip
    providers = list(db.scalars(select(StorageProvider).where(StorageProvider.kind != "local")))
    provider_states: dict[uuid.UUID, StorageBudgetState] = {}
    for provider in providers:
        period = metering.billing_period(db, provider_id=provider.id, today=today)
        state, reset = _state(db, provider.id, period)
        provider_states[provider.id] = state
        if reset:
            result["resets"] += 1
            _emit(db, "storage.billing_period_reset", {"provider_id": str(provider.id),
                                                        "period_start": period[0].isoformat(),
                                                        "period_end": period[1].isoformat()})  # fmt: skip
    was = {s.id: (s.suspended, s.background_paused, s.replication_paused)
           for s in [install, *provider_states.values()]}  # fmt: skip
    for part in (
        _budgets,
        _replication,
        _background_requests,
        _transfer_alerts,
        _request_alerts,
        _cache_rate,
    ):
        try:
            with db.begin_nested():
                result["crossings"] += int(part(db, cfg, today, install, provider_states, providers) or 0)
        except Exception:
            logger.warning("storage budget check failed", extra={"part": part.__name__}, exc_info=True)
    now_flags = {s.id: (s.suspended, s.background_paused, s.replication_paused)
                 for s in [install, *provider_states.values()]}  # fmt: skip
    lifted = any(
        b and not a for sid, before in was.items() for b, a in zip(before, now_flags[sid], strict=True)
    )
    # a new period clears flags before `was` is taken: resume whatever waited for them too
    if lifted or result["resets"]:
        _resume_jobs(db)
    db.flush()
    return result


def _clear_stale(db: Session) -> None:
    """Lift flags left over after the budget was switched off."""
    stale = list(db.scalars(select(StorageBudgetState).where(or_(
        StorageBudgetState.suspended.is_(True), StorageBudgetState.background_paused.is_(True),
        StorageBudgetState.replication_paused.is_(True)))))  # fmt: skip
    for state in stale:
        state.suspended, state.suspended_at = False, None
        state.background_paused = state.replication_paused = False
        state.reasons = []
    if stale:
        db.flush()
        _resume_jobs(db)


def _resume_jobs(db: Session) -> None:
    from sonara.services.storage.jobs import common as jobs_common

    location_id = db.scalar(select(StorageLocation.id).limit(1))
    if location_id is not None:
        jobs_common.resume_restricted(db, location_id)


def _estimate(
    db: Session, locations: list[StorageLocation], since: date, until: date
) -> dict[uuid.UUID, Any]:
    from sonara.services.storage import costs

    if not locations:
        return {}
    return costs.Usage(db, locations, since=since, until=until).estimates()


def _crossed(db: Session, cfg: StorageBudgetSettings, *, key: str, percent: float) -> list[int]:
    """The warning percentages reached for the first time under ``key``."""
    return [p for p in cfg.warning_percents if percent >= p and _once(f"{key}:{p}")]


def _apply_budget(db: Session, cfg: StorageBudgetSettings, state: StorageBudgetState, *, scope: str,
                  scope_id: str | None, name: str, estimate: float, allowance: float, currency: str | None) -> int:  # fmt: skip
    state.estimated_cost, state.allowance, state.currency = round(estimate, 6), allowance, currency
    percent = estimate / allowance * 100 if allowance else 0.0
    state.percent = round(percent, 2)
    crossings = _crossed(db, cfg, key=f"storage:budget:{scope}:{scope_id or 'all'}:{state.period_start}",
                         percent=percent)  # fmt: skip
    for p in crossings:
        _emit(db, "storage.budget_threshold_reached", {"scope": scope, "scope_id": scope_id, "percent": p,
                                                        "estimated_cost": round(estimate, 6), "allowance": allowance,
                                                        "currency": currency})  # fmt: skip
    if crossings:
        top = max(crossings)
        _notify(db, f"Storage budget: {name} reached {top}% of its estimated allowance",
                f"Sonara estimates {name} at {_money(estimate, currency)} this billing period, {percent:.0f}% of the "
                f"allowance of {_money(allowance, currency)}. This is an estimate, not a spending cap: your "
                "provider's bill can differ and arrive later.",
                kind="storage_budget", group=f"{scope}:{scope_id or 'all'}",
                data={"scope": scope, "scope_id": scope_id, "percent": top})  # fmt: skip
    emergency = cfg.emergency_suspend_percent
    reasons = [r for r in (state.reasons or []) if not r.startswith("budget:")]
    if emergency is not None and percent >= emergency:
        if not state.suspended:
            state.suspended, state.suspended_at = True, utcnow()
            _notify(db, f"Storage budget: cloud playback suspended for {name}",
                    f"The estimated cost of {name} reached {percent:.0f}% of its allowance ({_money(estimate, currency)} "
                    f"of {_money(allowance, currency)}), past the emergency suspension at {emergency}%. Cloud playback "
                    "and background work stay suspended until the billing period ends or the allowance is raised. "
                    "Files stay in the library; nothing is deleted. This is an estimate, not a spending cap.",
                    kind="storage_budget_suspended", group=f"{scope}:{scope_id or 'all'}:suspended",
                    data={"scope": scope, "scope_id": scope_id})  # fmt: skip
        reasons.append(f"budget:emergency suspension at {emergency}%")
    elif state.suspended:
        state.suspended, state.suspended_at = False, None
    state.reasons = reasons
    return len(crossings)


def outlook(db: Session, report: dict[str, Any]) -> dict[str, Any]:
    """The estimated costs of a :func:`costs.usage_report` against the installation's allowance: ``{currency, cost,
    projected, budget, projected_percent, over_budget, left_out}`` for the current billing periods. One currency: the
    locations', when they share one, otherwise the budget's. ``left_out``: how many locations aren't in the numbers (a
    remote one without a price, or one priced in another currency). What isn't known is None, never 0."""
    cfg = settings(db)
    remote = {str(i) for i in db.scalars(
        select(StorageLocation.id).join(StorageProvider, StorageProvider.id == StorageLocation.provider_id)
        .where(StorageProvider.kind != "local"))}  # fmt: skip
    priced = [i for i in report["locations"] if i["month_to_date_estimate"] is not None]
    currencies = {i["currency"] for i in priced}
    currency = next(iter(currencies)) if len(currencies) == 1 else cfg.currency
    counted = [i for i in priced if i["currency"] == currency or len(currencies) == 1]
    unpriced = [
        i
        for i in report["locations"]
        if i["month_to_date_estimate"] is None and i["location"]["id"] in remote
    ]
    projections = [i["projected_month_estimate"] for i in counted]
    projected = round(sum(projections), 4) if projections and None not in projections else None
    allowance = cfg.monthly_allowance if currency is None or cfg.currency in (None, currency) else None
    return {
        "currency": currency if counted else None,
        "cost": round(sum(i["month_to_date_estimate"] for i in counted), 4) if counted else None,
        "projected": projected, "budget": allowance,
        "projected_percent": round(100 * projected / allowance, 1) if projected is not None and allowance else None,
        "over_budget": projected > allowance if projected is not None and allowance else None,
        "left_out": len(priced) - len(counted) + len(unpriced),
    }  # fmt: skip


def _budgets(db: Session, cfg: StorageBudgetSettings, today: date, install: StorageBudgetState,
             provider_states: dict[uuid.UUID, StorageBudgetState], providers: list[StorageProvider]) -> int:  # fmt: skip
    crossings = 0
    locations = list(db.scalars(select(StorageLocation)))
    if cfg.monthly_allowance:
        estimates = _estimate(db, locations, install.period_start, today)
        total = sum(c.total or 0.0 for lid, c in estimates.items() if c.priced
                    and (cfg.currency is None or c.currency == cfg.currency))  # fmt: skip
        crossings += _apply_budget(db, cfg, install, scope="installation", scope_id=None, name="the installation",
                                   estimate=total, allowance=cfg.monthly_allowance, currency=cfg.currency)  # fmt: skip
    else:
        install.estimated_cost = install.allowance = install.percent = None
        install.suspended, install.suspended_at = False, None
    by_id = {p.id: p for p in providers}
    for provider_id, state in provider_states.items():
        allowance = cfg.provider_allowances.get(str(provider_id))
        if not allowance:
            state.estimated_cost = state.allowance = state.percent = None
            state.suspended, state.suspended_at = False, None
            continue
        provider = by_id[provider_id]
        own = [loc for loc in locations if loc.provider_id == provider_id]
        estimates = _estimate(db, own, state.period_start, today)
        total = sum(c.total or 0.0 for c in estimates.values() if c.priced)
        currency = (provider.pricing or {}).get("currency") or next(
            (c.currency for c in estimates.values() if c.currency), None)  # fmt: skip
        crossings += _apply_budget(db, cfg, state, scope="provider", scope_id=str(provider_id),
                                   name=f"“{provider.name}”", estimate=total, allowance=allowance, currency=currency)  # fmt: skip
    return crossings


def _replication(db: Session, cfg: StorageBudgetSettings, today: date, install: StorageBudgetState,
                 provider_states: dict[uuid.UUID, StorageBudgetState], providers: list[StorageProvider]) -> int:  # fmt: skip
    limit = cfg.max_replication_storage_gb
    if not limit:
        install.replication_paused = False
        return 0
    stored = int(db.scalar(select(func.coalesce(func.sum(MediaAssetLocation.size_bytes), 0)).where(
        MediaAssetLocation.state.in_(("present", "archived", "restoring", "copying")))) or 0)  # fmt: skip
    over = stored >= limit * GB
    if over and not install.replication_paused:
        _notify(db, "Storage budget: replication paused",
                f"Stored copies reached {stored / GB:,.1f} GB, the replication storage allowance of {limit:g} GB. "
                "New replication waits until copies are removed or the allowance is raised; playback isn't affected.",
                kind="storage_budget_replication", group="replication")  # fmt: skip
    install.replication_paused = over
    return int(over)


def _background_requests(db: Session, cfg: StorageBudgetSettings, today: date, install: StorageBudgetState,
                         provider_states: dict[uuid.UUID, StorageBudgetState],
                         providers: list[StorageProvider]) -> int:  # fmt: skip
    limit = cfg.max_background_requests
    if not limit:
        install.background_paused = False
        return 0
    ids = list(db.scalars(select(StorageLocation.id)))
    used = _usage_sum(db, ids, install.period_start, today, "requests_background")["requests_background"]
    over = used >= limit
    if over and not install.background_paused:
        _notify(db, "Storage budget: background work paused",
                f"Background work made {used:,} storage requests this billing period, the allowance of {limit:,}. It "
                "waits until the next billing period or a higher allowance; playback isn't affected.",
                kind="storage_budget_background", group="background")  # fmt: skip
    install.background_paused = over
    return int(over)


def _scope_locations(db: Session, scope: str, scope_id: str | None) -> list[uuid.UUID]:
    if scope == "installation":
        return list(db.scalars(select(StorageLocation.id)))
    if scope == "provider" and scope_id:
        return list(
            db.scalars(select(StorageLocation.id).where(StorageLocation.provider_id == uuid.UUID(scope_id)))
        )
    if scope == "location" and scope_id:
        return [uuid.UUID(scope_id)]
    return []


def _alert_cycle(db: Session, cfg: StorageBudgetSettings, scope: str, scope_id: str | None) -> int:
    if scope == "provider" and scope_id:
        return metering.cycle_day(db, provider_id=uuid.UUID(scope_id))
    if scope == "location" and scope_id:
        location = db.get(StorageLocation, uuid.UUID(scope_id))
        if location is not None:
            return metering.cycle_day(db, provider_id=location.provider_id)
    return cfg.billing_cycle_day


def _extras(db: Session, location_ids: set[uuid.UUID], since: date, until: date) -> dict[str, int]:
    out = {"direct_bytes": 0, "gateway_bytes": 0, "presigns": 0, "gateway_requests": 0}
    for row in metering.rows(db, since, until):
        if row["location_id"] not in location_ids:
            continue
        if row["delivery"] == "direct":
            out["direct_bytes"] += int(row["estimated_bytes"]) + int(row["exact_bytes"])
            out["presigns"] += int(row["presigns"])
        elif row["delivery"] == "gateway":
            out["gateway_bytes"] += int(row["exact_bytes"])
            out["gateway_requests"] += int(row["requests"])
    return out


def _scope_name(db: Session, scope: str, scope_id: str | None) -> str:
    if scope == "installation":
        return "the installation"
    model: Any = {"provider": StorageProvider, "location": StorageLocation, "user": User}[scope]
    row = db.get(model, uuid.UUID(scope_id)) if scope_id else None
    label = getattr(row, "username", None) or getattr(row, "name", None) or scope_id
    return f"{scope} “{label}”"


def _transfer_alerts(db: Session, cfg: StorageBudgetSettings, today: date, install: StorageBudgetState,
                     provider_states: dict[uuid.UUID, StorageBudgetState], providers: list[StorageProvider]) -> int:  # fmt: skip
    crossings = 0
    for alert in cfg.transfer_alerts:
        start, _end = calendar_period(
            alert.period, today, cycle_day=_alert_cycle(db, cfg, alert.scope, alert.scope_id)
        )
        limit = int(alert.limit_gb * GB)
        measured: dict[str | None, int] = {}
        if alert.scope == "user":
            for row in metering.rows(db, start, today):
                if row["delivery"] not in metering.CLOUD_DELIVERIES or row["user_id"] is None:
                    continue
                user_id = str(row["user_id"])
                if alert.scope_id and user_id != str(uuid.UUID(alert.scope_id)):
                    continue
                amount = int(row["exact_bytes"]) + (
                    int(row["estimated_bytes"]) if alert.count_estimated else 0
                )
                measured[user_id] = measured.get(user_id, 0) + amount
        else:
            ids = _scope_locations(db, alert.scope, alert.scope_id)
            used = _usage_sum(db, ids, start, today, "downloaded_bytes")["downloaded_bytes"]
            extra = _extras(db, set(ids), start, today)
            used += extra["gateway_bytes"] + (extra["direct_bytes"] if alert.count_estimated else 0)
            measured[alert.scope_id] = used
        for scope_id, used in measured.items():
            percent = used / limit * 100
            key = f"storage:alert:bytes:{alert.scope}:{scope_id or 'all'}:{alert.period}:{start}:{limit}"
            reached = _crossed(db, cfg, key=key, percent=percent)
            for p in reached:
                _emit(db, "storage.bandwidth_threshold_reached", {"scope": alert.scope, "scope_id": scope_id,
                                                                  "period": alert.period, "percent": p,
                                                                  "used_bytes": used, "limit_bytes": limit})  # fmt: skip
            if reached:
                name = _scope_name(db, alert.scope, scope_id)
                _notify(db, f"Storage transfer: {name} reached {max(reached)}% of its {alert.period} allowance",
                        f"{name[0].upper()}{name[1:]} transferred {used / GB:,.2f} GB this {alert.period} "
                        f"(since {start.isoformat()}), {percent:.0f}% of {alert.limit_gb:g} GB. "
                        + ("Direct streaming is included as an estimate." if alert.count_estimated
                           else "Direct streaming isn't counted: Sonara doesn't see those bytes.")
                        + " Nothing is blocked by this alert.",
                        kind="storage_transfer_alert", group=f"bytes:{alert.scope}:{scope_id or 'all'}")  # fmt: skip
                crossings += len(reached)
    return crossings


def _request_alerts(db: Session, cfg: StorageBudgetSettings, today: date, install: StorageBudgetState,
                    provider_states: dict[uuid.UUID, StorageBudgetState], providers: list[StorageProvider]) -> int:  # fmt: skip
    crossings = 0
    for alert in cfg.request_alerts:
        start, _end = calendar_period(alert.period, today, cycle_day=_alert_cycle(db, cfg, alert.scope,
                                                                                  alert.scope_id))  # fmt: skip
        ids = _scope_locations(db, alert.scope, alert.scope_id)
        sums = _usage_sum(db, ids, start, today, "requests_class_a", "requests_class_b")
        extra = _extras(db, set(ids), start, today)
        used = sums["requests_class_a"] + sums["requests_class_b"] + extra["gateway_requests"] + (
            extra["presigns"] if alert.count_estimated else 0)  # fmt: skip
        percent = used / alert.limit * 100
        key = f"storage:alert:requests:{alert.scope}:{alert.scope_id or 'all'}:{alert.period}:{start}:{alert.limit}"
        reached = _crossed(db, cfg, key=key, percent=percent)
        for p in reached:
            _emit(db, "storage.request_threshold_reached", {"scope": alert.scope, "scope_id": alert.scope_id,
                                                            "period": alert.period, "percent": p, "requests": used,
                                                            "limit": alert.limit})  # fmt: skip
        if reached:
            name = _scope_name(db, alert.scope, alert.scope_id)
            _notify(db, f"Storage requests: {name} reached {max(reached)}% of its {alert.period} allowance",
                    f"Sonara made {used:,} storage requests for {name} this {alert.period} (since {start.isoformat()}), "
                    f"{percent:.0f}% of {alert.limit:,}. Nothing is blocked by this alert.",
                    kind="storage_request_alert", group=f"requests:{alert.scope}:{alert.scope_id or 'all'}")  # fmt: skip
            crossings += len(reached)
    return crossings


def _cache_rate(db: Session, cfg: StorageBudgetSettings, today: date, install: StorageBudgetState,
                provider_states: dict[uuid.UUID, StorageBudgetState], providers: list[StorageProvider]) -> int:  # fmt: skip
    floor = cfg.cache_hit_rate_floor
    if not floor:
        return 0
    since = today - timedelta(days=cfg.cache_hit_rate_days - 1)
    ids = list(db.scalars(select(StorageLocation.id)))
    sums = _usage_sum(db, ids, since, today, "cache_hits", "cache_misses")
    lookups = sums["cache_hits"] + sums["cache_misses"]
    if lookups < cfg.cache_hit_rate_min_lookups:
        return 0
    rate = sums["cache_hits"] / lookups * 100
    if rate >= floor or not _once(f"storage:alert:cache_rate:{today.isoformat()}", 2 * 86400):
        return 0
    _emit(db, "storage.cache_hit_rate_low", {"rate": round(rate, 2), "threshold": floor,
                                              "period_days": cfg.cache_hit_rate_days})  # fmt: skip
    _notify(db, "Storage cache: hit rate is low",
            f"The cache answered {rate:.0f}% of {lookups:,} lookups over the last {cfg.cache_hit_rate_days} days, below "
            f"the floor of {floor:g}%. More remote music is downloaded again instead of played from the cache.",
            kind="storage_cache_rate", group="cache-rate")  # fmt: skip
    return 1


# --- listing ------------------------------------------------------------------------------------------------------


def state_json(state: StorageBudgetState, *, name: str | None = None) -> dict[str, Any]:
    return {
        "scope": "installation" if state.provider_id is None else "provider",
        "provider_id": str(state.provider_id) if state.provider_id else None, "name": name,
        "period_start": state.period_start.isoformat(),
        "period_end": (state.period_end - timedelta(days=1)).isoformat(),
        "estimated_cost": state.estimated_cost, "allowance": state.allowance, "currency": state.currency,
        "percent": state.percent, "suspended": state.suspended,
        "suspended_at": state.suspended_at.isoformat() if state.suspended_at else None,
        "background_paused": state.background_paused, "replication_paused": state.replication_paused,
        "checked_at": state.checked_at.isoformat() if state.checked_at else None, "measurement": "estimated",
    }  # fmt: skip


def overview(db: Session) -> dict[str, Any]:
    """The budget settings in force, each scope's last evaluation, and the wording every budget figure carries."""
    from sonara.services.storage import costs

    names = {p.id: p.name for p in db.scalars(select(StorageProvider))}
    states = list(
        db.scalars(select(StorageBudgetState).order_by(StorageBudgetState.provider_id.is_not(None)))
    )
    return {"settings": settings(db).model_dump(mode="json"), "notice": costs.BUDGET_NOTICE,
            "states": [state_json(s, name=names.get(s.provider_id) if s.provider_id else None) for s in states],
            "suspended": any(s.suspended for s in states)}  # fmt: skip
