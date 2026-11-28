"""Shared HTTP for catalog providers: identification, timeouts, throttling across workers, health bookkeeping."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from sonara import __version__
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.providers.catalog.base import NotFoundError, ProviderError, Unavailable

# Tests replace this with httpx.MockTransport.
transport: httpx.BaseTransport | None = None
_HEALTH = "integrations:health:"


def record(provider: str, *, ok: bool, error: str | None = None) -> None:
    try:
        client = get_redis()
        key = _HEALTH + provider
        if ok:
            client.hset(key, mapping={"last_success_at": utcnow().isoformat()})
        else:
            client.hset(
                key, mapping={"last_error": (error or "error")[:300], "last_error_at": utcnow().isoformat()}
            )
        client.hincrby(key, "requests", 1)
        client.expire(key, 30 * 86400)
    except Exception:  # noqa: S110 - bookkeeping must never break a request
        pass


def health(provider: str) -> dict[str, Any]:
    try:
        raw = get_redis().hgetall(_HEALTH + provider)
    except Exception:
        return {}
    out: dict[str, Any] = {
        (k.decode() if isinstance(k, bytes) else k): (v.decode() if isinstance(v, bytes) else v)
        for k, v in raw.items()
    }
    if "requests" in out:
        out["requests"] = int(out["requests"])
    return out


def _throttle(provider: str, interval_ms: int) -> None:
    if interval_ms <= 0:
        return
    client = get_redis()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if client.set(f"integrations:throttle:{provider}", "1", nx=True, px=interval_ms):
                return
        except Exception:
            time.sleep(interval_ms / 1000)
            return
        time.sleep(0.05)
    raise Unavailable(f"{provider} is busy; try again in a moment")


def get_json(provider: str, url: str, params: dict[str, Any] | None = None, *, interval_ms: int = 0,
             headers: dict[str, str] | None = None) -> Any:  # fmt: skip
    """GET JSON with retries on 429/5xx. 404 raises NotFoundError; other failures ProviderError/Unavailable."""
    delay = 1.0
    with httpx.Client(transport=transport, timeout=httpx.Timeout(15.0, connect=8.0), follow_redirects=True,
                      headers={"User-Agent": f"Sonara/{__version__} (+https://github.com/Open-Sonara/Sonara)",
                               "Accept": "application/json", **(headers or {})}) as http:  # fmt: skip
        for attempt in range(3):
            _throttle(provider, interval_ms)
            try:
                response = http.get(url, params=params)
            except httpx.HTTPError as exc:
                if attempt == 2:
                    record(provider, ok=False, error=f"unreachable ({type(exc).__name__})")
                    raise Unavailable(f"{provider} is unreachable") from exc
                time.sleep(delay)
                delay *= 2
                continue
            if response.status_code == 404:
                record(provider, ok=True)
                raise NotFoundError(f"{provider} has no such item")
            if response.status_code in (429, 500, 502, 503, 504):
                if attempt == 2:
                    record(provider, ok=False, error=f"HTTP {response.status_code}")
                    raise Unavailable(f"{provider} is busy (HTTP {response.status_code})")
                time.sleep(delay)
                delay *= 2
                continue
            if response.status_code >= 400:
                record(provider, ok=False, error=f"HTTP {response.status_code}")
                raise ProviderError(f"{provider} rejected the request (HTTP {response.status_code})")
            try:
                data = response.json()
            except (ValueError, json.JSONDecodeError) as exc:
                record(provider, ok=False, error="unreadable response")
                raise ProviderError(f"{provider} returned an unreadable response") from exc
            record(provider, ok=True)
            return data
    raise Unavailable(f"{provider} is unreachable")  # pragma: no cover
