"""Bandwidth and cost actions and checks (Phase 34, spec §50.21.13).

* **Generate optimized audio variant** asks the streaming variants service (``services/storage/variants.py``) to make
  reusable streaming copies of tracks (the original is never changed).
* **Change preferred streaming quality** sets a person's streaming quality, or one of their devices' (the same
  preferences as Settings → Playback).
* **Change playback routing policy** sets how a storage location delivers playback: through Sonara (proxied),
  direct links, automatic, or a managed gateway when this server has one.
* **Switch storage provider** makes the copies on a location the ones streamed first (``preferred_for_streaming``),
  for chosen tracks or for every file with a copy there, or stops preferring them.
* **Pause** and **resume background transfers** use the background transfer manager (``services/storage/background``):
  replication, migration, scans, analysis… wait until a time, the next billing period or until resumed.
* **Disable prefetching** turns the cache's scheduled prefetching off (or on again).
* **Suspend** and **resume cloud playback** and **apply user bandwidth restrictions** call the playback allowance
  service (``services/storage/quota.py``); on a server without it they're unavailable.
* **Storage location enforces strictly** (``logic.storage.strict_enforcement``) branches on whether playback from a
  location can be held to a strict transfer limit (through Sonara or a managed gateway) or only estimated (direct
  links: they can't be revoked once issued).

The seams to the routing, metering and enforcement services are in ``services/storage/automation.py``. Every action
needs ``storage.manage`` and runs in system workflows only (``_StorageAction``); test runs simulate them. Recursion
limits, permissions and dry runs come from the engine; ``emits`` lists the events an action can cause.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sonara.core.timeutil import utcnow
from sonara.models import Device, MediaAssetLocation, StorageLocation, User, UserPreferences
from sonara.models.storage import STREAMING_MODES
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Port, Produced, StepError, node
from sonara.services.flow.nodes._common import quote, service_errors
from sonara.services.flow.nodes.actions_storage import (
    LOCATION,
    STORAGE,
    TRACKS,
    _location,
    _location_name,
    _StorageAction,
    _tracks,
    _tracks_sentence,
)

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.services.flow.runtime import RunContext

logger = logging.getLogger("sonara.flow.storage")
GB = 1024**3
QUALITIES = (Option("original", "Original"), Option("high", "High"), Option("standard", "Standard"),
             Option("data_saver", "Data saver"))  # fmt: skip
_MODE_LABELS = {"proxied": "Through Sonara (proxied)", "direct": "Direct links", "auto": "Automatic",
                "gateway": "Managed gateway"}  # fmt: skip
MODES = tuple(Option(m, _MODE_LABELS.get(m, m.capitalize())) for m in STREAMING_MODES)
PERSON = Field("user_id", "Person", "user", required=True, default="{{trigger.user_id}}",
               help="Whose preference this changes (in runs started by playback, the person playing).")  # fmt: skip


def _unavailable(module: str, name: str, what: str) -> tuple[bool, str | None]:
    from sonara.services.storage import automation

    if automation.service_function(module, name) is None:
        return False, f"{what} isn't available on this server."
    return True, None


def _person(ctx: RunContext, value: Any) -> User:
    user_id = as_uuid(value)
    user = ctx.db.get(User, user_id) if user_id else None
    if user is None or user.kind != "person":
        raise StepError("not_found", "That person doesn't exist.", retry=False)
    return user


def _person_name(ctx: RunContext, value: Any) -> str:
    user_id = as_uuid(value)
    user = ctx.db.get(User, user_id) if user_id else None
    return quote(user.display_name or user.username) if user is not None else "the person"


# --- variants and quality -----------------------------------------------------------------------------------------


@node
class GenerateVariant(_StorageAction):
    type = "action.storage.generate_variant"
    label = "Generate optimized audio variant"
    description = "Queues streaming-optimized copies of the tracks in a quality profile (for example Opus 128 kbps " \
                  "for remote playback). Copies are reused instead of transcoding every play; the original is never " \
                  "changed, and a lossy original never becomes a lossless copy."  # fmt: skip
    icon = "audio-lines"
    fields = (TRACKS, Field("profile", "Profile", "text", required=True, expressions=False, placeholder="remote_opus_128",
                            help="The key of a streaming variant profile (Settings → Storage)."))  # fmt: skip
    produces = (Produced("queued", "number", "Variants queued"), Produced("profile", "text", "Profile"))
    emits = ("storage.variant_generated",)

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        ok, reason = super().availability(db, user)
        return (ok, reason) if not ok else _unavailable("variants", "request", "Streaming variants")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Generate the {quote(config.get('profile') or '')} variant of {_tracks_sentence(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation

        request = automation.require_function("variants", "request", "Streaming variants")
        profile = str(config.get("profile") or "").strip()
        profiles = automation.service_function("variants", "profiles")
        if profiles is not None and profile not in {getattr(p, "key", None) for p in profiles(ctx.db)}:
            raise StepError(
                "config_invalid", f"There's no streaming variant profile {quote(profile)}.", retry=False
            )
        tracks = _tracks(ctx, config)
        audio_ids = [t.primary_audio_file_id for t in tracks if t.primary_audio_file_id is not None]
        with service_errors():
            queued = int(request(ctx.db, audio_ids, profile, origin="flow") or 0)
        return NodeResult(output={"queued": queued, "profile": profile})


@node
class SetStreamingQuality(_StorageAction):
    type = "action.storage.set_streaming_quality"
    label = "Change preferred streaming quality"
    description = "Sets the streaming quality a person gets (or one of their devices), the same preference as " \
                  "Settings → Playback. Standard and data saver are transcoded with the server's codec (Opus by " \
                  "default)."  # fmt: skip
    icon = "gauge"
    fields = (
        PERSON,
        Field("device_id", "Device", "device", help="Optional: only this device of theirs (its own setting wins over "
              "the person's)."),
        Field("quality", "Quality", "select", required=True, default="standard", options=QUALITIES, expressions=False),
    )  # fmt: skip
    produces = (Produced("previous", "text", "Previous quality"), Produced("quality", "text", "Quality"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        where = " on one of their devices" if config.get("device_id") else ""
        return f"Set {_person_name(ctx, config.get('user_id'))}'s streaming quality{where} to {config.get('quality')}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        user = _person(ctx, config.get("user_id"))
        quality = str(config.get("quality") or "")
        if quality not in {o.value for o in QUALITIES}:
            raise StepError("config_invalid", "Choose a streaming quality.", retry=False)
        device_id = as_uuid(config.get("device_id"))
        if device_id is not None:
            device = ctx.db.get(Device, device_id)
            if device is None or device.user_id != user.id:
                raise StepError("not_found", "That device isn't one of theirs.", retry=False)
            previous = device.quality_override
            device.quality_override = quality
        else:
            prefs = ctx.db.get(UserPreferences, user.id)
            if prefs is None:
                prefs = UserPreferences(user_id=user.id)
                ctx.db.add(prefs)
            previous = prefs.streaming_quality
            prefs.streaming_quality = quality
            if quality != "custom":
                prefs.custom_bitrate_kbps = None
        ctx.db.flush()
        return NodeResult(output={"previous": previous, "quality": quality})


# --- routing ------------------------------------------------------------------------------------------------------


@node
class SetDelivery(_StorageAction):
    type = "action.storage.set_delivery"
    label = "Change playback routing policy"
    description = "Sets how a storage location delivers playback: through Sonara (strict limits, uses the server's " \
                  "bandwidth), direct links (estimated limits, no server bandwidth), automatic, or a managed gateway " \
                  "when one is set up."  # fmt: skip
    icon = "route"
    fields = (LOCATION, Field("mode", "Delivery", "select", required=True, default="proxied", options=MODES,
                              expressions=False))  # fmt: skip
    produces = (Produced("previous", "text", "Previous delivery"), Produced("mode", "text", "Delivery"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        mode = _MODE_LABELS.get(str(config.get("mode")), str(config.get("mode")))
        return f"Deliver playback from {_location_name(ctx, config.get('location_id'))}: {mode.lower()}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import locations

        location = _location(ctx, config.get("location_id"), enabled=False)
        mode = str(config.get("mode") or "")
        if mode not in STREAMING_MODES:
            raise StepError("config_invalid", "Choose how the location delivers playback.", retry=False)
        if mode == "gateway" and not (getattr(location, "options", None) or {}).get("gateway"):
            raise StepError("config_invalid", "This location has no managed gateway set up.", retry=False)
        previous = location.streaming_mode
        actor = ctx.db.get(User, ctx.workflow.created_by_id) if ctx.workflow.created_by_id else None
        if actor is None:
            raise StepError("not_found", "The workflow's creator no longer exists.", retry=False)
        with service_errors():
            locations.update_location(ctx.db, location, {"streaming_mode": mode}, actor=actor)
        return NodeResult(output={"previous": previous, "mode": mode})


@node
class PreferLocation(_StorageAction):
    type = "action.storage.prefer_location"
    label = "Switch storage provider"
    description = "Makes the copies on a storage location the ones streamed first (for chosen tracks, or every file " \
                  "with a copy there), or stops preferring them. Files without a copy there aren't changed; the " \
                  "primary copies stay where they are."  # fmt: skip
    icon = "arrow-left-right"
    fields = (
        Field("what", "Files", "select", default="track", expressions=False,
              options=(Option("track", "Tracks"), Option("all", "Every file with a copy there"))),
        Field("track_id", "Tracks", "track", required=True, default="{{trigger.track.id}}",
              show_if={"field": "what", "equals": "track"}),
        LOCATION,
        Field("stop", "Stop preferring them instead", "boolean", default=False, expressions=False),
    )  # fmt: skip
    produces = (
        Produced("changed", "number", "Copies changed"),
        Produced("without_copy", "number", "Without a copy"),
    )

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        files = "every file" if config.get("what") == "all" else _tracks_sentence(ctx, config)
        verb = "Stop streaming" if config.get("stop") else "Stream"
        return f"{verb} {files} from {_location_name(ctx, config.get('location_id'))} first"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sqlalchemy import select, update

        location = _location(ctx, config.get("location_id"))
        stop = bool(config.get("stop"))
        db = ctx.db
        if config.get("what") == "all":
            rows = list(db.scalars(select(MediaAssetLocation).where(
                MediaAssetLocation.location_id == location.id, MediaAssetLocation.state == "present",
                MediaAssetLocation.asset_type == "audio")))  # fmt: skip
            missing = 0
        else:
            tracks = _tracks(ctx, config)
            audio_ids = [t.primary_audio_file_id for t in tracks if t.primary_audio_file_id is not None]
            rows = list(db.scalars(select(MediaAssetLocation).where(
                MediaAssetLocation.location_id == location.id, MediaAssetLocation.state == "present",
                MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id.in_(audio_ids))))  # fmt: skip
            missing = len(tracks) - len(rows)
        changed = 0
        for start in range(0, len(rows), 1000):
            batch = rows[start : start + 1000]
            assets = [r.asset_id for r in batch]
            if not stop:
                db.execute(update(MediaAssetLocation).where(
                    MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id.in_(assets),
                    MediaAssetLocation.location_id != location.id).values(preferred_for_streaming=False))  # fmt: skip
            for row in batch:
                if row.preferred_for_streaming != (not stop):
                    row.preferred_for_streaming = not stop
                    changed += 1
        db.flush()
        from sonara.services import audit

        audit.record(db, "storage.copy.update", actor=None, target_type="storage_location", target_id=location.id,
                     details={"preferred_for_streaming": not stop, "copies": changed, "by": "flow",
                              "workflow_id": str(ctx.workflow.id)})  # fmt: skip
        return NodeResult(output={"changed": changed, "without_copy": max(0, missing)})


# --- background transfers -----------------------------------------------------------------------------------------


def _kind_options() -> tuple[Option, ...]:
    from sonara.services.storage import background

    return tuple(Option(k, background.KIND_LABELS[k]) for k in background.KINDS)


UNTIL = (Option("resumed", "Until resumed"), Option("hours", "For a number of hours"),
         Option("billing_period", "Until the next billing period"))  # fmt: skip


@node
class PauseBackground(_StorageAction):
    type = "action.storage.pause_background"
    label = "Pause background transfers"
    description = "Pauses background work on remote storage (replication, migration, scans, analysis downloads, " \
                  "cache warming…): running jobs stop after the file in progress and continue by themselves when " \
                  "the pause ends. Playback is never paused."  # fmt: skip
    icon = "pause"
    fields = (
        Field("kinds", "Kinds", "multiselect", options=_kind_options(), expressions=False,
              help="Empty: every kind."),
        Field("until", "Until", "select", default="resumed", options=UNTIL, expressions=False),
        Field("hours", "Hours", "number", default=6, min=1, max=24 * 31, expressions=False,
              show_if={"field": "until", "equals": "hours"}),
        Field("reason", "Reason", "text", default="", help="Shown with the paused jobs."),
    )  # fmt: skip
    produces = (Produced("until", "date", "Paused until"), Produced("kinds", "list", "Kinds"))

    def _until(self, ctx: RunContext, config: dict[str, Any]) -> Any:
        from sonara.services.storage import background

        if config.get("until") == "hours":
            return utcnow() + timedelta(hours=float(config.get("hours") or 1))
        if config.get("until") == "billing_period":
            return background.next_period_start(ctx.db)
        return None

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        kinds = config.get("kinds") or []
        what = "all background transfers" if not kinds else f"{len(kinds)} kind(s) of background transfer"
        tail = {
            "hours": f" for {config.get('hours')} hours",
            "billing_period": " until the next billing period",
        }
        return f"Pause {what}{tail.get(str(config.get('until')), ' until resumed')}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import background

        kinds = [k for k in (config.get("kinds") or []) if k in background.KINDS]
        until = self._until(ctx, config)
        reason = str(config.get("reason") or "").strip() or f"workflow “{ctx.workflow.name}”"
        with service_errors():
            background.pause(ctx.db, kinds or None, until=until, reason=reason[:300])
        return NodeResult(output={"until": until.isoformat() if until else None, "kinds": kinds or ["all"]})


@node
class ResumeBackground(_StorageAction):
    type = "action.storage.resume_background"
    label = "Resume background transfers"
    description = "Ends pauses of background transfers; jobs that waited only for the pause continue."
    icon = "play"
    fields = (Field("kinds", "Kinds", "multiselect", options=_kind_options(), expressions=False,
                    help="Empty: every pause."),)  # fmt: skip
    produces = (Produced("resumed", "number", "Jobs resumed"),)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Resume background transfers"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import background

        kinds = [k for k in (config.get("kinds") or []) if k in background.KINDS]
        with service_errors():
            resumed = background.resume(ctx.db, kinds or None)
        return NodeResult(output={"resumed": resumed})


@node
class DisablePrefetching(_StorageAction):
    type = "action.storage.disable_prefetching"
    label = "Disable prefetching"
    description = "Turns the cache's scheduled prefetching off (cache policies stop downloading ahead), or on again. " \
                  "Files already cached stay."  # fmt: skip
    icon = "circle-slash"
    fields = (Field("enable", "Turn it on again instead", "boolean", default=False, expressions=False),)
    produces = (Produced("prefetch", "boolean", "Prefetching on"), Produced("changed", "boolean", "Changed"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Turn cache prefetching on" if config.get("enable") else "Turn cache prefetching off"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import audit
        from sonara.services.settings import StorageCacheSettings, get_group, put_group
        from sonara.services.storage import cache

        wanted = bool(config.get("enable"))
        current = get_group(ctx.db, "storage_cache", StorageCacheSettings)
        changed = current.prefetch != wanted
        if changed:
            put_group(ctx.db, "storage_cache", current.model_copy(update={"prefetch": wanted}))
            cache.invalidate_settings()
            audit.record(ctx.db, "settings.update", actor=None, target_type="settings", target_id="storage_cache",
                         details={"changed": ["prefetch"], "by": "flow", "workflow_id": str(ctx.workflow.id)})  # fmt: skip
        return NodeResult(output={"prefetch": wanted, "changed": changed})


# --- playback allowances (enforcement) ----------------------------------------------------------------------------


@node
class SuspendCloudPlayback(_StorageAction):
    type = "action.storage.suspend_cloud_playback"
    label = "Suspend cloud playback"
    description = "Stops streaming from cloud storage (one location, or all of them) for everyone: playback uses " \
                  "local copies and the cache instead, and files stay in the library (nothing is marked missing). " \
                  "It shows under Usage protection, where an administrator can lift it."  # fmt: skip
    icon = "cloud-off"
    fields = (
        Field("location_id", "Storage location", "storage_location", help="Empty: every remote location."),
        Field("hours", "For (hours)", "number", default=0, min=0, max=24 * 30, expressions=False,
              help="0: 30 days, the longest a suspension lasts (resuming ends it sooner)."),
        Field("reason", "Reason", "text", default=""),
    )  # fmt: skip
    produces = (Produced("until", "date", "Suspended until"),)

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        ok, reason = super().availability(db, user)
        return (
            (ok, reason)
            if not ok
            else _unavailable("protection", "suspend_cloud_playback", "Usage protection")
        )

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        where = (
            _location_name(ctx, config.get("location_id")) if config.get("location_id") else "cloud storage"
        )
        return f"Suspend playback from {where}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation

        suspend = automation.require_function("protection", "suspend_cloud_playback", "Usage protection")
        location = (
            _location(ctx, config.get("location_id"), enabled=False) if config.get("location_id") else None
        )
        hours = float(config.get("hours") or 0)
        minutes = min(43_200, max(1, round(hours * 60))) if hours else 43_200
        until = utcnow() + timedelta(minutes=minutes)
        reason = str(config.get("reason") or f"workflow “{ctx.workflow.name}”")[:300]
        with service_errors():
            suspend(ctx.db, minutes=minutes, reason=reason, actor=None, source="flow",
                    location_id=location.id if location else None)  # fmt: skip
        return NodeResult(output={"until": until.isoformat()})


@node
class ResumeCloudPlayback(_StorageAction):
    type = "action.storage.resume_cloud_playback"
    label = "Resume cloud playback"
    description = "Ends suspensions of cloud playback for everyone (one location's, or all of them), whoever made " \
                  "them. The budget's emergency suspension stays until the budget allows playback again."  # fmt: skip
    icon = "cloud"
    fields = (Field("location_id", "Storage location", "storage_location", help="Empty: every location."),)
    produces = (Produced("resumed", "boolean", "Resumed"),)

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        ok, reason = super().availability(db, user)
        return (
            (ok, reason)
            if not ok
            else _unavailable("protection", "resume_cloud_playback", "Usage protection")
        )

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        where = (
            _location_name(ctx, config.get("location_id")) if config.get("location_id") else "cloud storage"
        )
        return f"Resume playback from {where}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation

        resume = automation.require_function("protection", "resume_cloud_playback", "Usage protection")
        location = (
            _location(ctx, config.get("location_id"), enabled=False) if config.get("location_id") else None
        )
        with service_errors():
            lifted = resume(ctx.db, actor=None, location_id=location.id if location else None)
        return NodeResult(output={"resumed": bool(lifted)})


@node
class UserBandwidth(_StorageAction):
    type = "action.storage.user_bandwidth"
    label = "Apply user bandwidth restrictions"
    description = "Sets a person's transfer allowance for cloud playback (per day, week or month); 0 removes it. " \
                  "What happens when it runs out follows the allowance settings (local copies, lower quality…)."  # fmt: skip
    icon = "user-cog"
    fields = (
        PERSON,
        Field("period", "Per", "select", default="month", expressions=False,
              options=(Option("day", "Day"), Option("week", "Week"), Option("month", "Month"))),
        Field("limit_gb", "Allowance (GB)", "number", required=True, default=10, min=0, max=1_000_000),
    )  # fmt: skip
    produces = (Produced("limit_bytes", "bytes", "Allowance"),)

    def availability(self, db: Session, user: User | None) -> tuple[bool, str | None]:
        ok, reason = super().availability(db, user)
        return (
            (ok, reason)
            if not ok
            else _unavailable("allowances", "set_user_allowance", "Playback allowances")
        )

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        amount = float(config.get("limit_gb") or 0)
        what = (
            "remove the transfer allowance of"
            if not amount
            else f"allow {amount:g} GB per {config.get('period')} to"
        )
        return f"{what[0].upper()}{what[1:]} {_person_name(ctx, config.get('user_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.storage import automation

        apply = automation.require_function("allowances", "set_user_allowance", "Playback allowances")
        user = _person(ctx, config.get("user_id"))
        period = str(config.get("period") or "month")
        if period not in ("day", "week", "month"):
            raise StepError("config_invalid", "Choose a day, a week or a month.", retry=False)
        limit = int(float(config.get("limit_gb") or 0) * GB) or None
        with service_errors():
            apply(ctx.db, user_id=user.id, period=period, limit_bytes=limit, actor=None)
        return NodeResult(output={"limit_bytes": limit})


# --- a check ------------------------------------------------------------------------------------------------------


def delivery_of(location: StorageLocation) -> str:
    """The delivery a location's playback normally uses (``auto`` counts as direct: it can be)."""
    return {"direct": "direct", "auto": "direct", "gateway": "gateway"}.get(
        location.streaming_mode, "proxied"
    )


def enforcement_of(db: Session, location: StorageLocation) -> str:
    """``strict`` or ``estimated`` for a location's delivery: metering's capabilities when this server has them;
    otherwise proxied playback is strict and direct links are estimated (they can't be revoked once issued)."""
    from sonara.services.storage import automation

    delivery = delivery_of(location)
    capabilities = automation.service_function("metering", "capabilities")
    if capabilities is not None:
        try:
            found = capabilities(db, location) or {}
            entry = found.get(delivery)
            if isinstance(entry, dict) and entry.get("enforcement") in ("strict", "estimated"):
                return str(entry["enforcement"])
        except Exception:
            logger.debug("enforcement capabilities unknown", exc_info=True)
    return "strict" if delivery == "proxied" else "estimated"


@node
class StrictEnforcement(NodeType):
    type = "logic.storage.strict_enforcement"
    category = "logic"
    group = STORAGE
    label = "Storage location enforces strictly"
    description = "Continues on “Strict” when playback from the location can be held to a strict transfer limit " \
                  "(through Sonara, or a managed gateway), on “Estimated” when it can only be estimated (direct " \
                  "links can't be revoked once issued)."  # fmt: skip
    icon = "shield"
    outputs = (Port("strict", "Strict"), Port("estimated", "Estimated"))
    fields = (LOCATION,)
    produces = (Produced("enforcement", "text", "Enforcement"), Produced("delivery", "text", "Delivery"),
                Produced("location.name", "text", "Location"))  # fmt: skip
    permission = "storage.manage"
    idempotent = True
    dry_run = "safe"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        location = _location(ctx, config.get("location_id"), enabled=False)
        enforcement = enforcement_of(ctx.db, location)
        return NodeResult(port=enforcement, output={"enforcement": enforcement, "delivery": delivery_of(location),
                                                    "location": {"id": str(location.id), "name": location.name}})  # fmt: skip


__all__ = ["delivery_of", "enforcement_of"]
