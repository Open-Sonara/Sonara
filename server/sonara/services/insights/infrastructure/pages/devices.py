"""One's own devices and apps (58.29): which there are, what was played on them and what was sent to them.

Renaming, grouping and removing is done where devices are managed (``PATCH`` and ``DELETE /devices/{id}``)."""

from __future__ import annotations

from typing import Any

from sonara.models import Device
from sonara.services.insights.infrastructure.devices import Mine, Thing
from sonara.services.insights.infrastructure.sections import Nothing, Page, known
from sonara.services.insights.query import Period
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare
from sonara.services.insights.scope import as_person
from sonara.services.timemachine import history
from sonara.services.timemachine.keys import NATIVE

__all__ = ["page"]

PLAYED = ("listened_ms", "plays", "completed", "skips")
SOUNDED = ("converted_plays", "lossless_plays")
MAX_LISTED = 200


def page(ctx: Context, period: Period, compare: Compare | None) -> dict[str, Any]:
    with as_person(ctx.db, ctx.user):
        _ = ctx.known  # the first read of a history queues its counting, which a read-only section can't
    found = Page(ctx, "devices", dataset="devices", period=period, compare=compare)
    found.add("devices", lambda: _devices(ctx, found))
    found.add("listening", lambda: _listening(found))
    found.add("traffic", lambda: _traffic(found))
    found.add("limits", lambda: _limits(ctx, found))
    return found.out()


class _Use:
    """What was played on one device in the period."""

    def __init__(self) -> None:
        self.plays = self.listened_ms = 0
        self.qualities: dict[str, int] = {}

    def out(self) -> dict[str, Any]:
        known = sum(self.qualities.values())
        mostly = max(sorted(self.qualities), key=lambda q: self.qualities[q]) if known else None
        converted = round(100 * self.qualities.get("transcoded", 0) / known, 1) if known else None
        return {"plays": self.plays, "listened_ms": self.listened_ms, "mostly": mostly, "converted_plays": converted,
                "plays_with_quality": known}  # fmt: skip


def _devices(ctx: Context, page: Page) -> dict[str, Any]:
    """Every device and app, also those nothing was played on, the most used first. Hidden ones only when they were used."""
    assert page.span is not None
    mine = Mine(ctx.db, ctx.user_id)
    used: dict[str, _Use] = {}
    things: dict[str, Thing] = {}
    by = ("client_key", "source_key", "quality")
    for row in history.hours(ctx.db, ctx.history, page.span.first, page.span.last, by=by):
        client, source, quality = row.by
        thing = mine.of_play(client, native=source == NATIVE)
        if thing is None:
            continue
        things[thing.key] = thing
        use = used.setdefault(thing.key, _Use())
        use.plays += row.plays
        use.listened_ms += row.listened_ms
        if quality and row.plays:
            use.qualities[quality] = use.qualities.get(quality, 0) + row.plays
    for device_id, device in mine.devices.items():
        if device.hidden_at is None:
            things.setdefault(f"d:{device_id}", mine.of_device(device_id))
    if not things:
        raise Nothing("None of your devices has connected to Sonara yet.")
    nothing = _Use()
    out = []
    for key, thing in things.items():
        own = mine.devices.get(key[2:]) if key.startswith("d:") else None
        out.append({"key": key, "name": thing.name, "type": thing.type, "group": thing.group.partition(":")[2] or None,
                    **_managed(own), **used.get(key, nothing).out()})  # fmt: skip
    out.sort(key=lambda d: (-d["listened_ms"], -d["plays"], d["name"].lower(), d["key"]))
    return {"items": out[:MAX_LISTED], "more": max(0, len(out) - MAX_LISTED), "sign_ins": _sign_ins(mine)}


def _managed(device: Device | None) -> dict[str, Any]:
    """What is known about a device that is still there."""
    if device is None:
        return {"device_id": None, "app": None, "app_version": None, "last_active_at": None, "hidden": False,
                "quality": None, "remote_quality": None}  # fmt: skip
    return {"device_id": device.id, "app": device.client_name, "app_version": device.client_version,
            "last_active_at": device.last_active_at, "hidden": device.hidden_at is not None,
            "quality": device.quality_override, "remote_quality": device.remote_quality_override}  # fmt: skip


def _sign_ins(mine: Mine) -> list[dict[str, Any]]:
    """The app passwords and keys external apps use: the only thing that says when one was last here."""
    rows = [c for c in mine.sign_ins.values() if c.revoked_at is None]
    rows.sort(
        key=lambda c: (c.last_used_at is None, -(c.last_used_at.timestamp() if c.last_used_at else 0), c.name)
    )
    return [
        {"key": f"s:{c.id}", "name": c.name, "app": c.last_client, "last_used_at": c.last_used_at}
        for c in rows
    ]


def _listening(page: Page) -> dict[str, Any] | None:
    total = page.ask("devices", [*PLAYED, *SOUNDED], compare=True)
    if not known(total, "plays", "listened_ms"):
        return None
    return {
        "total": total,
        "over_time": page.ask("devices", ["listened_ms", "plays"], [page.grain, "type"]),
        "by_device": page.ask("devices", [*PLAYED, *SOUNDED], ["device"], limit=20, other=True),
        "by_type": page.ask("devices", [*PLAYED, *SOUNDED], ["type"]),
        "by_group": page.ask("devices", [*PLAYED, *SOUNDED], ["group"], limit=20),
        "by_quality": page.ask("devices", ["listened_ms", "plays"], ["quality"]),
        "by_source": page.ask("devices", ["listened_ms", "plays"], ["source"]),
        "by_network": page.ask("devices", ["listened_ms", "plays"], ["network"]),
    }


def _traffic(page: Page) -> dict[str, Any] | None:
    metrics = ["bytes", "converted_share", "remote_share"]
    total = page.ask("device_traffic", metrics, compare=True)
    if not known(total, "bytes"):
        return None
    return {
        "total": total,
        "over_time": page.ask("device_traffic", ["bytes"], [page.grain]),
        "by_device": page.ask("device_traffic", metrics, ["device"], limit=20, other=True),
        "by_type": page.ask("device_traffic", metrics, ["type"]),
        "by_media": page.ask("device_traffic", ["bytes"], ["media"]),
    }


def _limits(ctx: Context, page: Page) -> list[dict[str, Any]]:
    """What isn't known about one's own devices, and why."""
    from sonara.services.storage import metering

    out: list[dict[str, Any]] = []
    asked = page.ask("devices", ["plays"], ["device"], limit=1)
    device = next((c for c in asked["coverage"] if c["key"] == "device"), None)
    if device is not None:
        out.append({"code": "device_unknown", "percent": round(100 * (1 - device["known"] / device["total"]), 1), "message":
                    "Some plays don't say which device they were on: imported ones, and ones from before Sonara recorded it."})  # fmt: skip
    out.append({"code": "playback_not_per_device", "percent": None, "message":
                "Interruptions and errors are counted for the whole server by kind of player, not per person or device, so they "
                "aren't shown here."})  # fmt: skip
    if not metering.wanted(ctx.db):
        out.append({"code": "not_counted", "percent": None, "message":
                    "Data sent from this server's own folders isn't counted, because that is turned off in the settings of Insights."})  # fmt: skip
    if Mine(ctx.db, ctx.user_id).sign_ins:
        out.append({"code": "external_apps", "percent": None, "message":
                    "Plays in external apps are listed by the app's name, and data sent to them by the password or key they sign in with."})  # fmt: skip
    return out
