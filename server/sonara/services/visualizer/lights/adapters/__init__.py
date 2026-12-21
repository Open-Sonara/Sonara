"""One adapter per kind of device (``base.Adapter`` says what each does and when it's called)."""

from __future__ import annotations

from sonara.services.visualizer.lights.adapters.base import Adapter, Link
from sonara.services.visualizer.lights.adapters.home_assistant import HomeAssistant
from sonara.services.visualizer.lights.adapters.hue import Hue
from sonara.services.visualizer.lights.adapters.openrgb import OpenRgb
from sonara.services.visualizer.lights.adapters.wled import Wled

ADAPTERS: dict[str, type[Adapter]] = {
    "wled": Wled,
    "home_assistant": HomeAssistant,
    "hue": Hue,
    "openrgb": OpenRgb,
}

__all__ = ["ADAPTERS", "Adapter", "Link", "adapter"]


def adapter(link: Link) -> Adapter:
    return ADAPTERS[link.address_kind](link)
