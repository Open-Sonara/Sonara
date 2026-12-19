"""What a player is called: the client keys of ``timemachine/counting.py`` in words."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from sonara.services.insights.query.datasets import Label

__all__ = ["client_labels"]

_APPS = {"web": "Website", "desktop": "Desktop app", "subsonic": "Subsonic app", "module": "Module"}


def client_labels(devices: Mapping[str, tuple[str, str | None]], keys: Iterable[str]) -> dict[str, Label]:
    """Names of client keys: the device's own name, the name a removed device or an app had, or the kind of app."""
    out: dict[str, Label] = {}
    for key in keys:
        kind, _, value = key.partition(":")
        if kind == "d":
            name, group = devices.get(value, ("Removed device", None))
            out[key] = Label(name, None, group)
        elif kind == "c":
            app, _, name = value.partition(":")
            out[key] = Label(name or _APPS.get(app, app), None, _APPS.get(app) if name else None)
        else:
            out[key] = Label(value)
    return out
