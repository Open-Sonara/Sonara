"""WE: catalog providers as Watch sees them (§53.6, 53.45, the Provider Status page): what each can do (its catalog
capabilities, including the Phase 37 ones: ``catalog_changes``, ``release_availability``, ``regional_availability``,
``event_notifications``, ``label_releases``, ``catalog_search``), what it can't (plainly, from the audit's table),
health, budget use, blocks and the last success. Module catalog providers count too (their declared capabilities).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.services.watch import clock, usage
from sonara.services.watch.base import settings
from sonara.services.watch.types import ProviderStatus

# The catalog capabilities Watch uses (``Capability`` values), in the order the Provider Status page lists them.
WATCH_CAPABILITIES = ("artist_discography", "release_groups", "release_tracklists", "upcoming_releases",
                      "catalog_changes", "release_availability", "regional_availability", "event_notifications",
                      "label_releases", "catalog_search", "music_videos", "playlist_import", "playlist_sync",
                      "watch_targets")  # fmt: skip
_NO_PUSH = "It doesn't push changes; Sonara checks on a schedule within its limits."

# What built-in providers can't do, per capability (WE fills it from audit-catalog's table): {provider: {capability:
# reason}}; the Provider Status page and the Watch settings show the reason instead of hiding the option.
UNAVAILABLE: dict[str, dict[str, str]] = {
    "musicbrainz": {
        "event_notifications": "MusicBrainz has no push and asks not to be polled for changes: Sonara checks at "
        "random times within one request a second.",
        "catalog_changes": 'MusicBrainz has no "changed since" query: Sonara compares what it stored.',
    },
    "listenbrainz": {
        "artist_discography": "ListenBrainz only lists recent and upcoming releases (from MusicBrainz data): Sonara "
        "uses it once a day to find which monitored artists have something new.",
    },
    "spotify": {
        "artist_discography": (
            "Sonara uses Spotify for playlists you own or collaborate on only (metadata, with your account): since February"
            " 2026 Spotify returns no other playlists' contents."
        ),
        "upcoming_releases": "Spotify removed its new-releases listing (February 2026).",
        "label_releases": "Spotify no longer returns album labels (February 2026).",
        "regional_availability": "Spotify no longer returns available markets (February 2026).",
        "event_notifications": _NO_PUSH,
    },
    "deezer": {
        "upcoming_releases": "Deezer doesn't document listing releases before they come out.",
        "release_groups": "Deezer lists albums, not release groups with their editions.",
        "label_releases": "Deezer's public API has no label browse.",
        "regional_availability": "Deezer's per-country availability isn't verified for its public API.",
        "event_notifications": _NO_PUSH,
    },
    "apple_music": {
        "artist_discography": "Not built: Sonara uses the public iTunes Search API for searches only.",
        "upcoming_releases": "Pre-orders aren't verified in the public iTunes API.",
        "regional_availability": "Per-storefront lookups (one request per country) aren't offered.",
        "playlist_sync": "Apple Music playlists need a paid developer token (MusicKit).",
        "event_notifications": _NO_PUSH,
    },
    "tidal": {
        "artist_discography": "Not built: Sonara uses TIDAL for playlist imports.",
        "upcoming_releases": "TIDAL doesn't offer announced releases.",
    },
    "youtube": {
        "artist_discography": "YouTube Music has no public API.",
        "upcoming_releases": "YouTube Music has no public API.",
        "event_notifications": "Channel push needs a public HTTPS address; Sonara reads channel feeds instead.",
    },
    "feeds": {
        "upcoming_releases": "Feeds announce releases as unconfirmed items only.",
    },
}


def _registry() -> Any:
    from sonara.providers.catalog import registry

    return registry


def capabilities(provider: str) -> list[str]:
    """A provider's catalog capabilities (``Capability`` values) as Watch uses them."""
    found = _registry().get(provider)
    if found is None:
        return []
    have = {str(c) for c in found.capabilities}
    return [c for c in WATCH_CAPABILITIES if c in have]


def _health(*, configured: bool, blocked: datetime | None, counts: dict[str, int], failing_refs: int,
            used: bool) -> str:  # fmt: skip
    if blocked is not None:
        return "blocked"
    if not used and not counts.get("requests") and not failing_refs:
        return "unused"
    if failing_refs or (
        counts.get("errors", 0) >= 3 and counts.get("errors", 0) >= counts.get("requests", 0) / 2
    ):
        return "failing"
    if counts.get("errors") or counts.get("throttled"):
        return "degraded"
    return "ok" if configured else "unused"


def status(db: Session) -> list[ProviderStatus]:
    """Every catalog provider's status for ``GET /watch/providers`` (configured or not, in a stable order)."""
    from sonara.models import ExternalCatalogReference, MonitoringProviderUsage
    from sonara.providers.catalog import http
    from sonara.services.collections.refresh import FAILURES_BEFORE_NOTICE
    from sonara.services.providers import disabled

    registry = _registry()
    caps = settings(db).provider_requests_per_day
    blocked = usage.blocks(db)
    counts = usage.today(db)
    off = disabled(db)
    since = clock.today_utc() - timedelta(days=7)
    used = set(db.scalars(select(MonitoringProviderUsage.provider).where(MonitoringProviderUsage.day >= since,
                                                                         MonitoringProviderUsage.requests > 0)))  # fmt: skip
    used |= set(db.scalars(select(ExternalCatalogReference.provider).distinct()))
    failing = dict(db.execute(select(ExternalCatalogReference.provider, func.count()).where(
        ExternalCatalogReference.failures >= FAILURES_BEFORE_NOTICE).group_by(ExternalCatalogReference.provider)).all())  # fmt: skip
    out: list[ProviderStatus] = []
    for provider in registry.all_providers():
        if provider.id in (
            "local",
            "listenbrainz",
        ):  # ListenBrainz gets one row below (its history import adds none)
            continue
        try:
            available = bool(provider.available())
        except Exception:
            available = False
        configured = available and provider.id not in off
        mine = counts.get(provider.id, {})
        health_info = http.health(provider.id)
        last = health_info.get("last_success_at")
        try:
            last_success = datetime.fromisoformat(str(last)) if last else None
        except ValueError:
            last_success = None
        until = blocked.get(provider.id)
        offered = capabilities(provider.id)
        out.append(ProviderStatus(
            provider=provider.id, name=provider.name, configured=configured, capabilities=offered,
            unavailable=[{"capability": c, "reason": r} for c, r in UNAVAILABLE.get(provider.id, {}).items()
                         if c not in offered],  # a capability is never both
            health=_health(configured=configured, blocked=until, counts=mine,
                           failing_refs=int(failing.get(provider.id, 0)), used=provider.id in used),
            requests_today=int(mine.get("requests", 0)), cap_today=caps.get(provider.id),
            errors_today=int(mine.get("errors", 0)), throttled_today=int(mine.get("throttled", 0)),
            blocked_until=until, last_success_at=last_success))  # fmt: skip
    # ListenBrainz: the registry has it for listening history imports only; Watch's batched detection asks its fresh
    # releases (dates before and after today, so announced releases too) once a day
    lb = counts.get("listenbrainz", {})
    lb_on = settings(db).batch_detection and "listenbrainz" not in off
    lb_health = http.health("listenbrainz").get("last_success_at")
    try:
        lb_success = datetime.fromisoformat(str(lb_health)) if lb_health else None
    except ValueError:
        lb_success = None
    out.append(ProviderStatus(
        provider="listenbrainz", name="ListenBrainz", configured=lb_on, capabilities=["upcoming_releases"],
        unavailable=[{"capability": c, "reason": r} for c, r in UNAVAILABLE["listenbrainz"].items()],
        health=_health(configured=lb_on, blocked=blocked.get("listenbrainz"), counts=lb, failing_refs=0,
                       used="listenbrainz" in used),
        requests_today=int(lb.get("requests", 0)), cap_today=caps.get("listenbrainz"),
        errors_today=int(lb.get("errors", 0)), throttled_today=int(lb.get("throttled", 0)),
        blocked_until=blocked.get("listenbrainz"), last_success_at=lb_success))  # fmt: skip
    for provider_id, name, reason in registry.NOT_AVAILABLE:
        out.append(ProviderStatus(provider=provider_id, name=name, configured=False, capabilities=[],
                                  unavailable=[{"capability": "*", "reason": reason}], health="unused",
                                  requests_today=0, cap_today=None, errors_today=0, throttled_today=0,
                                  blocked_until=None, last_success_at=None))  # fmt: skip
    return out


__all__ = ["UNAVAILABLE", "WATCH_CAPABILITIES", "capabilities", "status"]
