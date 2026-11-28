"""Declarative interface blocks (the only content Sonara shows for modules: no HTML, no script)."""

from __future__ import annotations

from typing import Any, Literal

Tone = Literal["neutral", "good", "warning", "bad"]


def page(title: str | None = None, *blocks: dict[str, Any], refresh_s: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"blocks": list(blocks)}
    if title:
        out["title"] = title
    if refresh_s:
        out["refresh_s"] = refresh_s
    return out


def heading(text: str) -> dict[str, Any]:
    return {"type": "heading", "text": text[:120]}


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value[:2000]}


def stats(*items: tuple[str, str] | tuple[str, str, str]) -> dict[str, Any]:
    """``stats(("Files", "42"), ("Errors", "0", "since noon"))``"""
    out = []
    for item in items[:8]:
        stat = {"type": "stat", "label": item[0][:60], "value": item[1][:40]}
        if len(item) > 2:
            stat["hint"] = item[2][:120]
        out.append(stat)
    return {"type": "stats", "items": out}


def list_(*items: dict[str, Any]) -> dict[str, Any]:
    return {"type": "list", "items": list(items)[:50]}


def item(title: str, subtitle: str | None = None, *, href: str | None = None, track_id: str | None = None,
         badge: str | None = None) -> dict[str, Any]:  # fmt: skip
    return {k: v for k, v in {"title": title[:120], "subtitle": subtitle, "href": href, "track_id": track_id,
                              "badge": badge}.items() if v is not None}  # fmt: skip


def table(columns: list[str], rows: list[list[str]]) -> dict[str, Any]:
    return {"type": "table", "columns": columns[:8], "rows": [[str(c)[:200] for c in r[:8]] for r in rows[:100]]}


def tracks(*track_ids: str) -> dict[str, Any]:
    return {"type": "tracks", "track_ids": list(track_ids)[:100]}


def badge(value: str, tone: Tone = "neutral") -> dict[str, Any]:
    return {"type": "badge", "text": value[:30], "tone": tone}


def link(value: str, href: str) -> dict[str, Any]:
    if not href.startswith(("https://", "/")):
        raise ValueError("links must be https:// addresses or Sonara paths")
    return {"type": "link", "text": value[:120], "href": href}


def button(value: str, action: str) -> dict[str, Any]:
    return {"type": "button", "text": value[:60], "action": action}


def divider() -> dict[str, Any]:
    return {"type": "divider"}


def result(message: str, *blocks: dict[str, Any]) -> dict[str, Any]:
    """An action's answer."""
    return {"message": message[:300], "blocks": list(blocks)}
