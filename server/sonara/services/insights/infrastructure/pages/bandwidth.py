"""Bandwidth (58.26): what was sent to players, which way, and how well it played.

Traffic to listeners only: what Sonara and its storage providers send each other is on the Costs page. The two are never
added together, because a file read from a provider and sent to a player is in both."""

from __future__ import annotations

from typing import Any

from sonara.services.insights.infrastructure.sections import Page, known
from sonara.services.insights.query import Period
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare

__all__ = ["page"]

SENT = ("bytes", "requests", "links")


def page(ctx: Context, period: Period, compare: Compare | None) -> dict[str, Any]:
    found = Page(ctx, "bandwidth", dataset="traffic", period=period, compare=compare)
    found.add("traffic", lambda: _traffic(found))
    found.add("breakdown", lambda: _by(found, "delivery", "network", "media", "purpose"))
    found.add("places", lambda: _by(found, "provider", "location", "backend"))
    found.add("people", lambda: _by(found, "person", "device"))
    found.add("cache", lambda: _cache(found))
    found.add("playback", lambda: _playback(found))
    found.add("conversions", lambda: conversions(found))
    found.add("requests", lambda: _requests(found))
    found.add("limits", lambda: _limits(ctx, found))
    return found.out()


def _traffic(page: Page) -> dict[str, Any] | None:
    total = page.ask(
        "traffic", ["bytes", "counted_bytes", "estimated_bytes", "requests", "links"], compare=True
    )
    if not known(total):
        return None
    return {
        "total": total,
        "shares": page.ask("traffic", ["cached_share", "direct_share", "converted_share", "remote_share"], compare=True),
        "over_time": page.ask("traffic", ["bytes", "counted_bytes", "estimated_bytes"], [page.grain]),
        "by_way_over_time": page.ask("traffic", ["bytes"], [page.grain, "delivery"]),
    }  # fmt: skip


def _by(page: Page, *dimensions: str) -> dict[str, Any] | None:
    answers = {f"by_{d}": page.ask("traffic", SENT, [d], limit=20, other=True) for d in dimensions}
    return answers if any(known(a) for a in answers.values()) else None


def _cache(page: Page) -> dict[str, Any] | None:
    """How often a remote file was on this server already."""
    metrics = ["cache_hits", "cache_misses", "cache_hit_rate"]
    total = page.ask("costs", metrics, compare=True)
    return {"total": total, "over_time": page.ask("costs", metrics, [page.grain])} if known(total) else None


def _playback(page: Page) -> dict[str, Any] | None:
    total = page.ask(
        "server",
        ["starts", "start_time", "stalls", "stalls_per_100", "errors", "errors_per_100"],
        compare=True,
    )
    if not known(total, "starts", "stalls", "errors"):
        return None
    start = ["starts", "start_time", "stalls", "stalls_per_100"]
    return {
        "total": total,
        "over_time": page.ask("server", ["start_time", "stalls_per_100", "errors_per_100"], [page.grain]),
        "by_client": page.ask("server", [*start, "errors", "errors_per_100"], ["client"]),
        "by_delivery": page.ask("server", [*start, "errors", "errors_per_100"], ["delivery"]),
        "by_network": page.ask("server", start, ["network"]),
        "by_error": page.ask("server", ["errors"], ["error"]),
    }  # fmt: skip


def conversions(page: Page) -> dict[str, Any] | None:
    metrics = ["transcodes", "transcode_failures", "transcode_hits", "transcode_hit_rate", "transcode_success_rate",
               "transcode_time"]  # fmt: skip
    total = page.ask("server", metrics, compare=True)
    if not known(total, "transcodes", "transcode_hits"):
        return None
    return {
        "total": total,
        "over_time": page.ask("server", ["transcodes", "transcode_hits", "transcode_failures"], [page.grain]),
        "by_codec": page.ask("server", metrics, ["codec"]),
        "by_kind": page.ask("server", metrics, ["conversion"]),
    }


def _requests(page: Page) -> dict[str, Any] | None:
    metrics = ["stream_requests", "range_requests"]
    total = page.ask("server", metrics, compare=True)
    if not known(total):
        return None
    return {
        "total": total,
        "by_media": page.ask("server", metrics, ["media"]),
        "by_delivery": page.ask("server", metrics, ["delivery"]),
    }


def _limits(ctx: Context, page: Page) -> list[dict[str, Any]]:
    """What these numbers can't show on this server, and why."""
    from sonara.core.config import get_settings
    from sonara.services.insights import config
    from sonara.services.storage import metering

    sent = page.ask("traffic", ["bytes", "estimated_bytes", "remote_share"])
    total, estimated = (sent["totals"][m]["value"] or 0 for m in ("bytes", "estimated_bytes"))
    network = next((c for c in sent["coverage"] if c["key"] == "network"), None)
    proxied = bool(get_settings().trusted_proxies)
    out = []

    def say(code: str, message: str, part: float | None = None) -> None:
        out.append(
            {"code": code, "message": message, "percent": round(part, 1) if part is not None else None}
        )

    if not metering.wanted(ctx.db):
        say(
            "not_counted",
            "Streams from this server's own folders aren't counted. You can turn that on in the settings of Insights.",
        )
    if estimated:
        say("direct_links", "Signed links lead straight to the storage provider. Sonara never sees those bytes, so they are estimated from "
            "the length of what was played.", 100 * estimated / total)  # fmt: skip
    if estimated or proxied:
        say("cdn", "A content delivery network or a proxy can answer from its own copies. Sonara doesn't see those requests "
            "and can't tell how many there were. Your provider's own statistics can.")  # fmt: skip
    if network is not None:
        say("network_unknown", "For a part of the data it isn't known whether it left your home network, because the proxy in front of "
            "Sonara doesn't say where a request came from. Let it send X-Forwarded-For.",
            100 * (network["total"] - network["known"]) / network["total"])  # fmt: skip
    if not config.settings(ctx.db).diagnostics:
        say("diagnostics_off", "Players don't report start-up times, interruptions and errors, because that is turned off in the settings "
            "of Insights.")  # fmt: skip
    say(
        "external_apps",
        "Apps that connect to Sonara as a Subsonic server don't report start-up times, interruptions or errors.",
    )
    return out
