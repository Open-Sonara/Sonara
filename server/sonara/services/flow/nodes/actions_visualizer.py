"""Sonara Visualizer actions (Phase 44): open and close it on one of the person's devices, choose what it shows, change its
colors, strength and quality, switch lights that move with the music, change connected displays.

Rules on top of the developer guide (``sonara/services/flow/__init__.py``):

* **The acting person's own devices only**, looked up like for playback, by default the one that plays. The command goes over
  Sonara Connect (``services/visualizer/commands.py``) and the step waits for the device's answer: a step succeeds when the
  device says that it does it. A device that isn't connected, doesn't answer or can't do it fails the step, or lets the
  workflow go on with ``done: false`` when the step says so.
* **Checked when the step runs**: the person may play music, the Visualizer is on for the server and for them, they can still
  see the preset or collection. A preset with strong flashing only starts by itself on a device where somebody accepted
  the warning (``devices.strong_allowed``), and never one of a kind the person switched off.
* **What a command changes starts no workflow** by default, and never the one that sent it (``commands.cause``).
* A browser goes full screen only after a click: the page then fills the window and shows "Tap for full screen"
  (``result: needs_click``, a success).
* **Lights and displays** belong to other parts of the Visualizer (``flow_links``); where one isn't there the action says so.
* **Test runs simulate** every action.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sonara.models import Device, User, VisualizerCollection
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes import _common as common
from sonara.services.flow.nodes.actions_playback import DEVICE, _device, _device_label
from sonara.services.visualizer import commands, flow_links, registry

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.services.flow.runtime import RunContext
    from sonara.services.visualizer.presets import Found

GROUP = "Visualizer"
OFF_SERVER = "The Visualizer is turned off on this server."
NOT_THERE = {
    "displays": "This server can't change displays from a workflow.",
    "lights": "This server has no lights for the Visualizer.",
}
ON_MISS = Field("on_miss", "If the device can't do it", "select", default="fail", expressions=False,
                options=(Option("fail", "This step fails"), Option("continue", "Go on with the workflow")),
                help="When it isn't connected, doesn't answer or can't show it. Going on, the step's output says done: "
                     "no, with the reason.")  # fmt: skip
PRESET_HELP = "Presets with strong flashing only start on devices where you allowed them."
MODE_NAMES = {"view": "in the player", "immersive": "over the whole window", "ambient": "as a calm display"}
PALETTE_NAMES = {
    "preset": "The preset's own", "artwork": "From the cover", "theme": "From the theme", "genre": "By genre",
    "time": "By time of day", "procedural": "Made for each song", "custom": "Colors you choose",
}  # fmt: skip
PROFILE_NAMES = {"battery": "Battery saver", "minimal": "Minimal", "low": "Low", "balanced": "Balanced", "high": "High",
                 "ultra": "Ultra"}  # fmt: skip
PRODUCES = (Produced("done", "boolean", "The device did it"), Produced("result", "text", "What the device answered"),
            Produced("device_id", "text", "Device"), Produced("device", "text", "Device name"))  # fmt: skip


def _why(result: str, name: str) -> str:
    """What to tell somebody whose device didn't do it."""
    return {
        "device_offline": f"{name} isn't connected right now.",
        "no_answer": f"{name} didn't answer. Sonara may be asleep there, or an older version.",
        "off": f"The Visualizer is switched off on {name}.",
        "not_open": f"The Visualizer isn't open on {name}.",
        "unavailable": f"What is open on {name} has no Visualizer.",
        "not_found": f"{name} couldn't load what it should show.",
    }.get(result, f"{name} couldn't do it.")


def _code(result: str) -> str:
    return result if result == "device_offline" else f"visualizer_{result}"


def _text(config: dict[str, Any], key: str) -> str:
    return expr.to_text(config.get(key)).strip()


def _percent(config: dict[str, Any], key: str) -> float | None:
    """A share from a percentage; None when the field is empty (leave it as it is)."""
    value = config.get(key)
    if value in (None, ""):
        return None
    try:
        return round(float(value) / 100, 4)
    except (TypeError, ValueError) as exc:
        raise StepError("config_invalid", f"“{str(value)[:40]}” isn't a percentage.", retry=False) from exc


def _body(action: str, **values: Any) -> dict[str, Any]:
    try:
        return commands.clean(action, **values)
    except ValueError as exc:
        raise StepError("config_invalid", f"That isn't possible: {exc}.", retry=False) from exc


class _Visualizer(NodeType):
    category = "action"
    group = GROUP
    permission = registry.READ
    idempotent = False  # it reaches a device outside the step's transaction
    needs: str | None = None  # a part of ``flow_links``

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        from sonara.services.visualizer import config

        if not config.enabled(db):
            return False, OFF_SERVER
        if self.needs is not None and not flow_links.connected(self.needs):
            return False, NOT_THERE[self.needs]
        return super().availability(db, user)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return common.check_person(config, scope)

    def user(self, ctx: RunContext, config: dict[str, Any]) -> User:
        """Who it is for, when the Visualizer is there for them."""
        from sonara.services.visualizer import config as server
        from sonara.services.visualizer import preferences

        user = common.person(ctx, config, permission=self.permission)
        if not server.enabled(ctx.db):
            raise StepError("visualizer_disabled", OFF_SERVER, retry=False)
        if not preferences.available(ctx.db, user):
            raise StepError(
                "visualizer_disabled", "The Visualizer is turned off in this person's settings.", retry=False
            )
        return user

    def linked(self) -> Any:
        assert self.needs is not None
        part = flow_links.part(self.needs)
        if part is None:
            raise StepError("not_available", NOT_THERE[self.needs], retry=False)
        return part


# --- presets and collections ------------------------------------------------------------------------------------------


def _preset(ctx: RunContext, user: User, config: dict[str, Any], device: Device | None) -> Found | None:
    """The chosen preset, if this person can see it and it may start by itself there."""
    from sonara.services.visualizer import devices, preferences, presets

    ref = _text(config, "preset")
    if not ref:
        return None
    with common.service_errors():
        found = presets.get(ctx.db, user, ref)
    if found.category in preferences.get(ctx.db, user).disabled_categories:
        raise StepError(
            "visualizer_kind_off", f"{common.quote(found.name)} is of a kind you switched off.", retry=False
        )
    if found.flashing == "strong" and not devices.strong_allowed(ctx.db, user, device.id if device else None):
        where = f"on {common.quote(device.name)}" if device is not None else "on displays"
        raise StepError("visualizer_strong", f"{common.quote(found.name)} has strong flashing, which isn't allowed "
                        f"{where}.", retry=False)  # fmt: skip
    return found


def _preset_name(ctx: RunContext, user: User, config: dict[str, Any]) -> str:
    from sonara.services.visualizer import presets, refs

    try:
        ref = str(refs.parse(_text(config, "preset")))
    except ValueError:
        return "the preset"
    found = presets.brief(ctx.db, user, [ref]).get(ref)
    return common.quote(found.name) if found else "the preset"


def _collection(ctx: RunContext, user: User, config: dict[str, Any]) -> VisualizerCollection:
    from sonara.services.visualizer import presets

    collection_id = as_uuid(config.get("collection"))
    if collection_id is None:
        raise StepError("config_invalid", "Choose a collection of presets.", retry=False)
    with common.service_errors():
        presets.check_collection(ctx.db, user, collection_id)
    found = ctx.db.get(VisualizerCollection, collection_id)
    if found is None:  # pragma: no cover - it was there a line ago
        raise StepError("not_found", "The collection doesn't exist any more.", retry=False)
    return found


# --- on a device ------------------------------------------------------------------------------------------------------


class _OnDevice(_Visualizer):
    """A command to one of the person's devices."""

    produces: tuple[Produced, ...] = PRODUCES

    def body(self, ctx: RunContext, user: User, config: dict[str, Any], device: Device) -> dict[str, Any]:
        raise NotImplementedError

    def says(self, ctx: RunContext, user: User, config: dict[str, Any]) -> str:
        raise NotImplementedError

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = self.user(ctx, config)
        return f"{self.says(ctx, user, config)} on {_device_label(ctx, user, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.flow.context import current_origin

        user = self.user(ctx, config)
        goes_on = config.get("on_miss") == "continue"
        try:
            device = _device(ctx, user, config)
        except StepError as exc:
            if not goes_on or exc.code != "device_offline":
                raise
            return NodeResult(
                output={"done": False, "result": exc.code, "device_id": _chosen(config), "device": None}
            )
        assert device is not None
        body = self.body(ctx, user, config, device)
        result = commands.send(user.id, device.id, body, origin=current_origin.get())
        done = result in commands.SUCCESS
        if not done and not goes_on:
            raise StepError(_code(result), _why(result, common.quote(device.name)))
        output = {"done": done, "result": result, "device_id": str(device.id), "device": device.name}
        return NodeResult(
            output={**output, **{k: v for k, v in body.items() if k not in ("action", "colors")}}
        )


def _chosen(config: dict[str, Any]) -> str | None:
    found = as_uuid(config.get("device_id"))
    return str(found) if found else None


@node
class StartVisualizer(_OnDevice):
    type = "action.visualizer.start"
    label = "Open the Visualizer"
    description = (
        "Opens the Visualizer on one of your devices, or changes how it is open there. Browsers go full screen only "
        "after a click: until then it fills the window and shows “Tap for full screen”."
    )
    icon = "audio-lines"
    fields = (
        Field("mode", "Show it", "select", default="view", expressions=False,
              options=(Option("view", "In the full-screen player"), Option("immersive", "Immersive, over the whole window"),
                       Option("ambient", "Ambient, a calm display"))),
        Field("preset", "Preset", "visualizer_preset",
              help=f"Empty: what your settings and rules choose. {PRESET_HELP}"),
        DEVICE,
        ON_MISS,
        common.AS_USER,
    )  # fmt: skip
    produces = (*PRODUCES, Produced("mode", "text", "How it is shown"), Produced("preset", "text", "Preset"))
    emits = ("visualizer.started", "visualizer.preset.changed")

    def body(self, ctx: RunContext, user: User, config: dict[str, Any], device: Device) -> dict[str, Any]:
        found = _preset(ctx, user, config, device)
        return _body("start", mode=config.get("mode") or "view", preset=found.ref if found else None)

    def says(self, ctx: RunContext, user: User, config: dict[str, Any]) -> str:
        what = f" with {_preset_name(ctx, user, config)}" if _text(config, "preset") else ""
        return f"Open the Visualizer {MODE_NAMES.get(str(config.get('mode') or 'view'), '')}{what}"


@node
class StopVisualizer(_OnDevice):
    type = "action.visualizer.stop"
    label = "Close the Visualizer"
    description = "Closes the Visualizer on one of your devices. The music goes on."
    icon = "circle-stop"
    fields = (DEVICE, ON_MISS, common.AS_USER)
    emits = ("visualizer.stopped",)

    def body(self, ctx: RunContext, user: User, config: dict[str, Any], device: Device) -> dict[str, Any]:
        return _body("stop")

    def says(self, ctx: RunContext, user: User, config: dict[str, Any]) -> str:
        return "Close the Visualizer"


@node
class ChoosePreset(_OnDevice):
    type = "action.visualizer.preset"
    label = "Choose a preset"
    description = "Shows a preset in the Visualizer that is open on one of your devices."
    icon = "sparkles"
    fields = (
        Field("preset", "Preset", "visualizer_preset", required=True, help=PRESET_HELP),
        DEVICE, ON_MISS, common.AS_USER,
    )  # fmt: skip
    produces = (*PRODUCES, Produced("preset", "text", "Preset"))
    emits = ("visualizer.preset.changed",)

    def body(self, ctx: RunContext, user: User, config: dict[str, Any], device: Device) -> dict[str, Any]:
        found = _preset(ctx, user, config, device)
        if found is None:
            raise StepError("config_invalid", "Choose a preset.", retry=False)
        return _body("preset", preset=found.ref)

    def says(self, ctx: RunContext, user: User, config: dict[str, Any]) -> str:
        return f"Show the preset {_preset_name(ctx, user, config)}"


@node
class ChooseCollection(_OnDevice):
    type = "action.visualizer.collection"
    label = "Choose a collection of presets"
    description = (
        "Presets of the collection take turns in the Visualizer that is open on one of your devices."
    )
    icon = "gallery-horizontal-end"
    fields = (
        Field("collection", "Collection", "visualizer_collection", required=True),
        DEVICE, ON_MISS, common.AS_USER,
    )  # fmt: skip
    produces = (*PRODUCES, Produced("collection", "text", "Collection"))
    emits = ("visualizer.preset.changed",)

    def body(self, ctx: RunContext, user: User, config: dict[str, Any], device: Device) -> dict[str, Any]:
        return _body("collection", collection=_collection(ctx, user, config).id)

    def says(self, ctx: RunContext, user: User, config: dict[str, Any]) -> str:
        return f"Let the presets of {common.quote(_collection(ctx, user, config).name)} take turns"


@node
class NextPreset(_OnDevice):
    type = "action.visualizer.next"
    label = "Next preset"
    description = (
        "Changes to the next or the previous preset in the Visualizer that is open on one of your devices."
    )
    icon = "skip-forward"
    fields = (
        Field("direction", "Change to", "select", default="next", expressions=False,
              options=(Option("next", "The next preset"), Option("previous", "The previous preset"))),
        DEVICE, ON_MISS, common.AS_USER,
    )  # fmt: skip
    emits = ("visualizer.preset.changed",)

    def body(self, ctx: RunContext, user: User, config: dict[str, Any], device: Device) -> dict[str, Any]:
        return _body("previous" if config.get("direction") == "previous" else "next")

    def says(self, ctx: RunContext, user: User, config: dict[str, Any]) -> str:
        return f"Change to the {'previous' if config.get('direction') == 'previous' else 'next'} preset"


@node
class ChoosePalette(_OnDevice):
    type = "action.visualizer.palette"
    label = "Set the Visualizer's colors"
    description = "Where the colors come from, for as long as the Visualizer is open on that device."
    icon = "palette"
    fields = (
        Field("source", "Colors", "select", default="artwork", expressions=False,
              options=tuple(Option(k, v) for k, v in PALETTE_NAMES.items())),
        Field("colors", "Chosen colors", "list", help="One to six, like #ff8800.",
              show_if={"field": "source", "equals": "custom"}),
        Field("behavior", "Over time", "select", default="fixed", expressions=False,
              options=(Option("fixed", "They stay"), Option("rotate", "They take turns"),
                       Option("beat", "They change with the beat"))),
        DEVICE, ON_MISS, common.AS_USER,
    )  # fmt: skip
    produces = (*PRODUCES, Produced("source", "text", "Where the colors come from"))

    def body(self, ctx: RunContext, user: User, config: dict[str, Any], device: Device) -> dict[str, Any]:
        source = config.get("source") or "artwork"
        colors = config.get("colors") if source == "custom" else None
        if isinstance(colors, str):
            colors = [c.strip() for c in colors.split(",") if c.strip()]
        return _body("palette", source=source, colors=colors, behavior=config.get("behavior") or "fixed")

    def says(self, ctx: RunContext, user: User, config: dict[str, Any]) -> str:
        name = PALETTE_NAMES.get(str(config.get("source") or "artwork"), "chosen")
        return f"Set the Visualizer's colors ({name[0].lower()}{name[1:]})"


@node
class SetLook(_OnDevice):
    type = "action.visualizer.look"
    label = "Set intensity and brightness"
    description = (
        "How strong, bright and fast the picture is, for as long as the Visualizer is open on that device. The limits you "
        "set for accessibility still hold."
    )
    icon = "sun-dim"
    fields = (
        Field("intensity", "Intensity (%)", "number", min=0, max=100, help="Empty: leave it as it is."),
        Field("brightness", "Brightness (%)", "number", min=10, max=100),
        Field("speed", "Speed (%)", "number", min=10, max=200),
        DEVICE, ON_MISS, common.AS_USER,
    )  # fmt: skip
    KEYS = ("intensity", "brightness", "speed")

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        found = super().check(config, scope)
        if all(config.get(k) in (None, "") for k in self.KEYS):
            found.append((None, "Set at least one of intensity, brightness and speed."))
        return found

    def body(self, ctx: RunContext, user: User, config: dict[str, Any], device: Device) -> dict[str, Any]:
        return _body("look", **{k: _percent(config, k) for k in self.KEYS})

    def says(self, ctx: RunContext, user: User, config: dict[str, Any]) -> str:
        said = [f"{k} {_text(config, k)} %" for k in self.KEYS if _text(config, k)]
        return f"Set {', '.join(said) or 'nothing'}"


@node
class SetQuality(_OnDevice):
    type = "action.visualizer.quality"
    label = "Set the Visualizer's quality"
    description = (
        "How much work the picture may be, for as long as the Visualizer is open on that device. The device's own setting "
        "stays as it is."
    )
    icon = "gauge"
    fields = (
        Field("profile", "Quality", "select", default="balanced", expressions=False,
              options=tuple(Option(k, v) for k, v in PROFILE_NAMES.items())),
        DEVICE, ON_MISS, common.AS_USER,
    )  # fmt: skip
    produces = (*PRODUCES, Produced("profile", "text", "Quality"))

    def body(self, ctx: RunContext, user: User, config: dict[str, Any], device: Device) -> dict[str, Any]:
        return _body("quality", profile=config.get("profile") or "balanced")

    def says(self, ctx: RunContext, user: User, config: dict[str, Any]) -> str:
        return f"Set the quality to {PROFILE_NAMES.get(str(config.get('profile') or 'balanced'), 'the chosen one')}"


# --- displays ---------------------------------------------------------------------------------------------------------


@node
class ChangeDisplays(_Visualizer):
    type = "action.visualizer.display"
    label = "Change displays"
    description = (
        "Changes the displays that are connected right now: a preset of their own, the player's again, less light, or ending "
        "them. It fails when no display is connected, unless the step says to go on."
    )
    icon = "monitor"
    permission = registry.USE
    needs = "displays"
    fields = (
        Field("do", "What", "select", default="preset", expressions=False,
              options=(Option("preset", "Show a preset"), Option("follow", "Show what the player shows again"),
                       Option("look", "Set the brightness"),
                       Option("stop", "Disconnect them"))),
        Field("preset", "Preset", "visualizer_preset", show_if={"field": "do", "equals": "preset"},
              help="Presets with strong flashing never start on displays by themselves."),
        Field("brightness", "Brightness (%)", "number", default=50, min=10, max=100,
              show_if={"field": "do", "equals": "look"}),
        Field("device_id", "Displays that follow", "device", help="Empty: all your connected displays."),
        ON_MISS, common.AS_USER,
    )  # fmt: skip
    produces = (
        Produced("done", "boolean", "A display was told"),
        Produced("displays", "number", "Displays told"),
    )

    def _command(self, ctx: RunContext, user: User, config: dict[str, Any]) -> dict[str, Any]:
        action = config.get("do") or "preset"
        if action == "stop":
            return _body("stop")
        if action == "look":
            return _body("look", brightness=_percent(config, "brightness") or 0.5)
        if action == "follow":
            return {"action": "preset", "preset": None}
        found = _preset(ctx, user, config, None)
        if found is None:
            raise StepError("config_invalid", "Choose a preset.", retry=False)
        return _body("preset", preset=found.ref)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = self.user(ctx, config)
        what = {"preset": f"Show {_preset_name(ctx, user, config)} on", "look": "Set the brightness of",
                "follow": "Show what the player shows on", "stop": "Disconnect"}[str(config.get("do") or "preset")]  # fmt: skip
        whose = f" that follow {_device_label(ctx, user, config)}" if config.get("device_id") else ""
        return f"{what} the connected displays{whose}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        user, tell = self.user(ctx, config), self.linked()
        body = self._command(ctx, user, config)
        device = _own_device(ctx, user, config)
        with common.service_errors():
            told = int(tell(ctx.db, user, body, device_id=device.id if device else None))
        if not told and config.get("on_miss") != "continue":
            raise StepError("visualizer_no_display", "No display is connected right now.")
        return NodeResult(output={"done": bool(told), "displays": told})


def _own_device(ctx: RunContext, user: User, config: dict[str, Any]) -> Device | None:
    """The chosen device whether or not it is connected; None when none is chosen."""
    from sonara.services import devices

    device_id = as_uuid(config.get("device_id")) if config.get("device_id") else None
    if device_id is None:
        return None
    with common.service_errors():
        return devices.get_own(ctx.db, user, device_id)


# --- lights -----------------------------------------------------------------------------------------------------------


class _Lights(_Visualizer):
    permission = registry.USE
    needs = "lights"
    on: bool
    fields = (
        Field("light_id", "Lights", "visualizer_light", help="Empty: all lights you may use."),
        Field("device_id", "With the music on", "device", help="Empty: the device that plays."),
        common.AS_USER,
    )
    produces = (Produced("lights", "number", "Lights"),)

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        from sonara.services.visualizer import config

        found = super().availability(db, user)
        if found[0] and not config.settings(db).lights_enabled:
            return False, "Lights are turned off on this server."
        return found

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = self.user(ctx, config)
        if not self.on:
            return "End the lights and put them back as they were"
        return f"Let the lights move with the music on {_device_label(ctx, user, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.visualizer import config as server

        user, switch = self.user(ctx, config), self.linked()
        if not server.settings(ctx.db).lights_enabled:
            raise StepError("lights_disabled", "Lights are turned off on this server.", retry=False)
        device = _own_device(ctx, user, config)
        with common.service_errors():
            output = switch(ctx.db, user, on=self.on, light_id=as_uuid(config.get("light_id")),
                            device_id=device.id if device else None)  # fmt: skip
        return NodeResult(output=dict(output or {}))


@node
class LightsOn(_Lights):
    type = "action.visualizer.lights_on"
    label = "Lights on"
    description = "Lets the lights you may use move with the music, in the colors of the picture."
    icon = "lamp"
    on = True


@node
class LightsOff(_Lights):
    type = "action.visualizer.lights_off"
    label = "Lights off"
    description = "Ends the lights and puts them back as they were, where the device can do that."
    icon = "lamp-desk"
    on = False
