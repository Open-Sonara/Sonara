"""Playback actions through Sonara Connect, on the acting person's own devices only.

They use the same paths as people do: Connect commands (``play``, ``pause``, ``volume``, ``shuffle``, ``repeat``,
the ``command`` message of ``/ws/connect``), the transfer of ``POST /playback/transfer``, and the remembered queue
(``PUT /playback/queue``). Starting playback, adding to the queue and playing next change the remembered queue, then
send the device a ``transfer`` event, after which it loads the queue from the server (web: ``takeOver`` in
``connect-bridge.tsx``). Events are published only after the step's transaction commits, so a device never loads a
queue that was rolled back. Devices are looked up with ``devices.get_own`` and events go to the person's own Connect
channel: a workflow can never reach someone else's devices.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sonara.models import Device, User
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes import _common as common
from sonara.services.flow.nodes.actions_playlists import visible_track_ids

if TYPE_CHECKING:
    from sonara.services.flow.runtime import RunContext

GROUP = "Playback"
DEVICE = Field("device_id", "Device", "device", help="Default: the device playing now (the active device).")
TRACKS = Field("track_id", "Track(s)", "track", required=True, default="{{trigger.track.id}}",
               help="One track, or a list of tracks from an earlier step.")  # fmt: skip
SOURCES = (Option("track", "A track"), Option("tracks", "A list of tracks"), Option("album", "An album"),
           Option("playlist", "A playlist"))  # fmt: skip
REPEAT = (Option("off", "Off"), Option("all", "Repeat the queue"), Option("one", "Repeat the track"))


# --- devices and delivery -------------------------------------------------------------------------------------


def _device(ctx: RunContext, user: User, config: dict[str, Any], *, required: bool = False,
            online: bool = True) -> Device | None:  # fmt: skip
    """The chosen device of ``user`` (default: their active device). ``device_offline`` when it isn't connected
    (or, with ``online=False``, ``None``)."""
    from sonara.services import connect, devices

    device_id = as_uuid(config.get("device_id")) if config.get("device_id") else None
    if device_id is None:
        if required:
            raise StepError("config_invalid", "Choose a device.", retry=False)
        device_id = connect.active_device(user.id)
        if device_id is None:
            if not online:
                return None
            raise StepError("device_offline", "Nothing is playing on any device right now: choose a device.")
    with common.service_errors():
        device = devices.get_own(ctx.db, user, device_id)
    if device.id not in connect.online_ids(user.id, [device.id]):
        if not online:
            return None
        raise StepError("device_offline", f"“{device.name}” isn't connected right now.")
    return device


def _device_label(ctx: RunContext, user: User, config: dict[str, Any]) -> str:
    device_id = as_uuid(config.get("device_id")) if config.get("device_id") else None
    if device_id is None:
        return "the device playing now"
    device = ctx.db.get(Device, device_id)
    return (
        common.quote(device.name) if device is not None and device.user_id == user.id else "the chosen device"
    )


def _after_commit(ctx: RunContext, publish: Any) -> None:
    from sonara.worker import dispatch

    dispatch.after_commit(ctx.db, publish)


def _send_command(ctx: RunContext, user: User, device: Device, action: str, value: Any) -> None:
    """A Connect command (the ``command`` message of ``/ws/connect``) to one of the person's devices."""
    from sonara.services import connect

    command = connect.clean_command({"action": action, "value": value})
    if command is None:
        raise StepError("config_invalid", "That command or value isn't valid.", retry=False)
    name, checked = command
    user_id, device_id = user.id, device.id
    _after_commit(ctx, lambda: connect.hub.publish(
        user_id, {"type": "command", "from": "flow", "action": name, "value": checked}, to=device_id))  # fmt: skip


def _send_transfer(
    ctx: RunContext, user: User, device: Device, *, play: bool, state: dict[str, Any] | None
) -> None:
    """What ``POST /playback/transfer`` does: the device becomes active, loads the server queue and continues from
    ``state`` (``None``: from the queue's own position); the person's other devices stop."""
    from sonara.services import connect, devices

    user_id, device_id = user.id, device.id

    def publish() -> None:
        from sonara.db.session import session_scope

        connect.set_active(user_id, device_id)
        with session_scope() as db:
            snapshot = devices.snapshot(db, user_id)
        connect.hub.publish(
            user_id, {"type": "transfer", "device_id": str(device_id), "play": play, "state": state}
        )
        connect.hub.publish(user_id, {"type": "devices", **snapshot})

    _after_commit(ctx, publish)


class _PlaybackAction(NodeType):
    category = "action"
    group = GROUP
    permission = "library.stream"
    idempotent = False  # it reaches a player outside the step's transaction
    emits: tuple[str, ...] = ()

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return common.check_person(config, scope)

    def user(self, ctx: RunContext, config: dict[str, Any]) -> User:
        return common.person(ctx, config, permission=self.permission)


class _Command(_PlaybackAction):
    """A plain Connect command to a device."""

    action: str
    verb: str

    def value(self, config: dict[str, Any]) -> Any:
        return None

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"{self.verb} on {_device_label(ctx, self.user(ctx, config), config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        user = self.user(ctx, config)
        device = _device(ctx, user, config)
        assert device is not None
        value = self.value(config)
        _send_command(ctx, user, device, self.action, value)
        return NodeResult(output={"device_id": str(device.id), "device": device.name, "action": self.action,
                                  "value": value})  # fmt: skip


# --- the queue ------------------------------------------------------------------------------------------------


def _source_tracks(ctx: RunContext, user: User, config: dict[str, Any]) -> tuple[list[uuid.UUID], str | None,
                                                                                  uuid.UUID | None]:  # fmt: skip
    """The tracks to play, with the queue's context (album or playlist)."""
    from sonara.services import playback, playlists
    from sonara.services.discovery.smart import ensure_fresh
    from sonara.services.library import browse

    source = config.get("source") or "track"
    if source in ("track", "tracks"):
        return (
            visible_track_ids(ctx, user, config.get("track_id" if source == "track" else "track_ids")),
            None,
            None,
        )
    if source == "album":
        album_id = as_uuid(config.get("album_id"))
        if album_id is None:
            raise StepError("config_invalid", "Choose an album.", retry=False)
        with common.service_errors():
            _, tracks = browse.get_album(ctx.db, album_id)
        return [t.id for t in tracks], "album", album_id
    playlist_id = as_uuid(config.get("playlist_id"))
    if playlist_id is None:
        raise StepError("config_invalid", "Choose a playlist.", retry=False)
    with common.service_errors():
        playlist = playlists.get_visible(ctx.db, playlist_id, user)
        ensure_fresh(ctx.db, playlist, user)
        entries, _ = playlists.list_entries(ctx.db, playlist, limit=playback.MAX_QUEUE, cursor=None,
                                            available_only=True)  # fmt: skip
    return (
        [e.track_id for e in entries if e.track_id is not None and e.track is not None],
        "playlist",
        playlist_id,
    )


def _source_phrase(ctx: RunContext, user: User, config: dict[str, Any]) -> str:
    from sonara.models import Album, Playlist
    from sonara.services import playlists

    source = config.get("source") or "track"
    if source == "track":
        return common.quote(common.title(ctx, config.get("track_id")))
    if source == "tracks":
        try:
            return f"{len(common.ids(config.get('track_ids'), what='tracks'))} tracks"
        except StepError:
            return "the tracks"
    if source == "album":
        album = (
            ctx.db.get(Album, as_uuid(config.get("album_id"))) if as_uuid(config.get("album_id")) else None
        )
        return f"the album {common.quote(album.title)}" if album else "the album"
    playlist = (
        ctx.db.get(Playlist, as_uuid(config.get("playlist_id")))
        if as_uuid(config.get("playlist_id"))
        else None
    )
    if playlist is not None and playlists.can_view(ctx.db, playlist, user):
        return f"the playlist {common.quote(playlist.name)}"
    return "the playlist"


@node
class StartPlayback(_PlaybackAction):
    type = "action.playback.start"
    label = "Start playback"
    description = "Replaces your queue with a track, a list of tracks, an album or a playlist and starts it on one " \
                  "of your devices."  # fmt: skip
    icon = "play"
    fields = (
        Field("source", "Play", "select", default="track", options=SOURCES, expressions=False),
        Field("track_id", "Track", "track", default="{{trigger.track.id}}", show_if={"field": "source", "equals": "track"}),
        Field("track_ids", "Tracks", "template", help="A list of tracks from an earlier step.",
              show_if={"field": "source", "equals": "tracks"}),
        Field("album_id", "Album", "album", show_if={"field": "source", "equals": "album"}),
        Field("playlist_id", "Playlist", "playlist", show_if={"field": "source", "equals": "playlist"}),
        Field("shuffle", "Shuffle", "boolean", default=False, expressions=False),
        DEVICE,
        common.AS_USER,
    )  # fmt: skip
    produces = (Produced("device_id", "text", "Device"), Produced("device", "text", "Device name"),
                Produced("tracks", "number", "Tracks queued"))  # fmt: skip
    emits = ("playback.started",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = self.user(ctx, config)
        shuffle = " shuffled" if config.get("shuffle") else ""
        return f"Play {_source_phrase(ctx, user, config)}{shuffle} on {_device_label(ctx, user, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import playback

        user = self.user(ctx, config)
        device = _device(ctx, user, config)
        assert device is not None
        track_ids, context_type, context_id = _source_tracks(ctx, user, config)
        if not track_ids:
            raise StepError("not_found", "There's nothing to play there.", retry=False)
        with common.service_errors():
            current = playback.get_queue(ctx.db, user).queue
            state = playback.replace_queue(ctx.db, user, track_ids=track_ids[: playback.MAX_QUEUE], current_index=0,
                                           position_ms=0, shuffle=bool(config.get("shuffle")),
                                           repeat_mode=current.repeat_mode, context_type=context_type,
                                           context_id=context_id, expected_version=None)  # fmt: skip
        if not state.tracks:
            raise StepError("not_found", "None of those tracks can be played.", retry=False)
        _send_transfer(ctx, user, device, play=True, state=None)
        return NodeResult(
            output={"device_id": str(device.id), "device": device.name, "tracks": len(state.tracks)}
        )


class _Enqueue(_PlaybackAction):
    """Add tracks to the remembered queue (at the end, or right after the current track)."""

    next: bool
    fields = (TRACKS, DEVICE, common.AS_USER)
    produces = (Produced("added", "number", "Tracks added"), Produced("queue_length", "number", "Queue length"),
                Produced("notified", "boolean", "A connected device reloaded the queue"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = self.user(ctx, config)
        try:
            count = len(common.ids(config.get("track_id"), what="tracks"))
        except StepError:
            count = 0
        what = common.quote(common.title(ctx, config.get("track_id"))) if count == 1 else f"{count} tracks"
        where = "right after the current track" if self.next else "at the end of the queue"
        return f"Put {what} {where} (your queue), and tell {_device_label(ctx, user, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import connect, playback

        user = self.user(ctx, config)
        track_ids = visible_track_ids(ctx, user, config.get("track_id"))
        device = _device(ctx, user, config, online=False)
        with common.service_errors():
            current = playback.get_queue(ctx.db, user)
            queue = current.queue
            ids = [t.id for t in current.tracks]
            index = min(queue.current_index, len(ids) - 1) if ids else 0
            after = index + 1 if self.next and ids else len(ids)
            ids = ids[:after] + track_ids + ids[after:]
            if len(ids) > playback.MAX_QUEUE:
                raise StepError("limit_reached:queue", f"The queue can hold at most {playback.MAX_QUEUE} tracks.",
                                retry=False)  # fmt: skip
            state = playback.replace_queue(ctx.db, user, track_ids=ids, current_index=index,
                                           position_ms=queue.position_ms, shuffle=queue.shuffle,
                                           repeat_mode=queue.repeat_mode, context_type=queue.context_type,
                                           context_id=queue.context_id, expected_version=None)  # fmt: skip
        notified = False
        if device is not None:
            live = connect.get_state(user.id)
            same = live is not None and live.get("device_id") == str(device.id)
            _send_transfer(ctx, user, device, play=bool(same and live and live.get("playing")),
                           state=live if same else None)  # fmt: skip
            notified = True
        return NodeResult(
            output={"added": len(track_ids), "queue_length": len(state.tracks), "notified": notified}
        )


@node
class AddToQueue(_Enqueue):
    type = "action.playback.add_to_queue"
    label = "Add to queue"
    description = (
        "Adds the track (or tracks) to the end of your queue; a connected device picks the change up."
    )
    icon = "list-end"
    next = False


@node
class PlayNext(_Enqueue):
    type = "action.playback.play_next"
    label = "Play next"
    description = "Puts the track (or tracks) right after the current one in your queue."
    icon = "list-start"
    next = True


# --- commands -------------------------------------------------------------------------------------------------


@node
class PausePlayback(_Command):
    type = "action.playback.pause"
    label = "Pause playback"
    description = "Pauses one of your devices (default: the one playing now)."
    icon = "pause"
    fields = (DEVICE, common.AS_USER)
    produces = (Produced("device", "text", "Device"),)
    action, verb = "pause", "Pause playback"
    emits = ("playback.paused",)


@node
class ResumePlayback(_Command):
    type = "action.playback.resume"
    label = "Resume playback"
    description = "Resumes playback on one of your devices (default: the active one)."
    icon = "play"
    fields = (DEVICE, common.AS_USER)
    produces = (Produced("device", "text", "Device"),)
    action, verb = "play", "Resume playback"
    emits = ("playback.started",)


@node
class ChangeVolume(_Command):
    type = "action.playback.volume"
    label = "Change volume"
    description = "Sets a device's volume (0-100 %)."
    icon = "volume-2"
    fields = (Field("volume", "Volume (%)", "number", required=True, default=50, min=0, max=100), DEVICE,
              common.AS_USER)  # fmt: skip
    produces = (Produced("device", "text", "Device"), Produced("value", "number", "Volume (0-1)"))
    action = "volume"

    def value(self, config: dict[str, Any]) -> Any:
        return round(float(config.get("volume") or 0) / 100, 3)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = self.user(ctx, config)
        return f"Set the volume of {_device_label(ctx, user, config)} to {round(float(config.get('volume') or 0))} %"


@node
class Shuffle(_Command):
    type = "action.playback.shuffle"
    label = "Shuffle"
    description = "Turns shuffle on or off on a device."
    icon = "shuffle"
    fields = (Field("enabled", "Shuffle", "boolean", default=True, expressions=False), DEVICE, common.AS_USER)
    produces = (Produced("device", "text", "Device"), Produced("value", "boolean", "Shuffle"))
    action = "shuffle"

    def value(self, config: dict[str, Any]) -> Any:
        return config.get("enabled") is not False

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = self.user(ctx, config)
        return f"Turn shuffle {'on' if self.value(config) else 'off'} on {_device_label(ctx, user, config)}"


@node
class RepeatMode(_Command):
    type = "action.playback.repeat"
    label = "Repeat mode"
    description = "Sets a device's repeat mode: off, the queue or the track."
    icon = "repeat"
    fields = (Field("mode", "Repeat", "select", default="all", options=REPEAT, expressions=False), DEVICE,
              common.AS_USER)  # fmt: skip
    produces = (Produced("device", "text", "Device"), Produced("value", "text", "Repeat mode"))
    action = "repeat"

    def value(self, config: dict[str, Any]) -> Any:
        return str(config.get("mode") or "all")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        user = self.user(ctx, config)
        labels = {o.value: o.label.lower() for o in REPEAT}
        return f"Set repeat to {labels.get(self.value(config), self.value(config))} on " \
               f"{_device_label(ctx, user, config)}"  # fmt: skip


@node
class TransferPlayback(_PlaybackAction):
    type = "action.playback.transfer"
    label = "Transfer playback"
    description = "Moves playback to another of your connected devices; it continues where the other one was."
    icon = "cast"
    fields = (
        Field("device_id", "To the device", "device", required=True),
        Field("play", "Start playing", "boolean", default=True, expressions=False),
        common.AS_USER,
    )
    produces = (Produced("device_id", "text", "Device"), Produced("device", "text", "Device name"))
    emits = ("playback.started", "playback.device_changed")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Move playback to {_device_label(ctx, self.user(ctx, config), config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import connect

        user = self.user(ctx, config)
        device = _device(ctx, user, config, required=True)
        assert device is not None
        _send_transfer(
            ctx, user, device, play=config.get("play") is not False, state=connect.get_state(user.id)
        )
        return NodeResult(output={"device_id": str(device.id), "device": device.name})
