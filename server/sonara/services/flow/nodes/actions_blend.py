"""Sonara Blend actions (Phase 42, decisions §12.1): make or refresh a Blend's playlist, add and remove tracks, keep a copy of
the playlist, put a track into a collection, request a discovery that isn't in the library, tell the participants
something, make a Rewind, change how the playlist is made, archive the Blend.

Rules on top of the developer guide (``sonara/services/flow/__init__.py``):

* **Personal workflows only** (``scopes``): a Blend exists only for the people in it, and Flow's managers can open every
  workflow's runs. Outputs carry ids, codes and counts, never who likes or plays something, no names and no titles.
* **The owner's permission** ``blend.use`` **and their role in the Blend, when the step runs.** A workflow can never do
  what its owner couldn't do on the Blend's page: someone who left, lost their role or may no longer use Blend gets an
  error (``not_found``, ``forbidden``, ``permission_missing``), an archived Blend ``blend_archived``, and while Blend is off
  ``blends_disabled``.
* **Every change goes through the Blend service its route uses**, under the Blend's lock.
* **Jobs** keep the step's origin, so what they cause (``blend.refreshed`` …) stays inside Flow's chain limits: a workflow
  that refreshes a Blend whenever it was refreshed doesn't start itself again.
* **Asking too often** (``manual_cooldown_minutes``) waits for the moment it's allowed, without holding a worker.
* **Acquisition** is a request as the workflow's owner, with their permission, limits and approvals, and counts against the
  workflow's ``daily_acquisitions``.
* **Conditions** are the fields of the group "Blend" (``services/flow/fields.py``) for "If", "Wait until" and filters.
* **Test runs simulate** every action.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from sonara.core.errors import BlendArchived, BlendRefreshTooSoon, Conflict
from sonara.models import Blend, BlendCollection, BlendDiscovery, BlendJob, User
from sonara.services.blend import registry
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import (
    Field,
    NodeResult,
    NodeType,
    Option,
    Produced,
    StepError,
    Wait,
    node,
)
from sonara.services.flow.nodes._common import person, quote, service_errors

if TYPE_CHECKING:
    from sonara.services.blend.access import Access
    from sonara.services.flow.nodes.base import Category, DryRun, Scope
    from sonara.services.flow.runtime import RunContext

GROUP = "Blend"
PERMISSION = "blend.use"
SCOPES: tuple[Scope, ...] = ("personal",)
MAX_WAIT_S = 86_400
CHECK_EVERY_S = 60
COOLDOWN_WAIT = timedelta(hours=1)  # asking too soon waits at most this long
COOLDOWN_TRIES = 5
JOB_DONE = frozenset({"completed"})
JOB_FAILED = frozenset({"failed", "cancelled"})

BLEND = Field("blend_id", "Blend", "blend", required=True, default="{{trigger.blend_id}}",
              help="The Blend from the trigger, or one you choose.")  # fmt: skip
RECORDING = Field("recording", "Track", "text", required=True, default="{{trigger.recording_key}}",
                  help="A recording key from a Blend (t:…, x:…) or a track's id.")  # fmt: skip
WAIT = Field("wait", "Wait until it finishes", "boolean", default=False, expressions=False,
             help="Off: continue at once, with the job's id. On: this step waits for the job (without holding a "
                  "worker) and continues with its result.")  # fmt: skip
WAIT_FOR = Field("wait_timeout", "Give up waiting after", "duration", default=3600, min=60, max=MAX_WAIT_S,
                 expressions=False, show_if={"field": "wait", "equals": True})  # fmt: skip
AS_IS = Option("", "Leave as it is")
PLAYLIST_PRODUCES = (
    Produced("status", "text", "Status (up_to_date, queued, running, completed …)"),
    Produced("job_id", "text", "Blend job"),
    Produced("snapshot_id", "text", "Playlist (when it waited)"),
)


def _options(labels: dict[str, registry.Label]) -> tuple[Option, ...]:
    return tuple(Option(code, label.label) for code, label in labels.items())


# --- helpers --------------------------------------------------------------------------------------------------------


@contextmanager
def _errors() -> Iterator[None]:
    """Blend's refusals with their own codes, everything else as for the other actions."""
    with service_errors():
        try:
            yield
        except BlendArchived as exc:
            raise StepError("blend_archived", exc.message, retry=False) from exc
        except BlendRefreshTooSoon as exc:
            raise StepError("blend_refresh_too_soon", exc.message, retry=False) from exc
        except Conflict as exc:
            reason = (exc.details or {}).get("reason")
            raise StepError(str(reason) if reason else "conflict", exc.message, retry=False) from exc


def _blend(ctx: RunContext, value: Any, need: str, *, lock: bool = True) -> tuple[User, Blend, Access]:
    """The workflow's owner, the Blend and what they may do in it now."""
    from sonara.services.blend import access, config

    user = person(ctx, {}, permission=PERMISSION)
    if not config.enabled(ctx.db):
        raise StepError("blends_disabled", "Sonara Blend is turned off on this server.", retry=False)
    blend_id = as_uuid(value)
    if blend_id is None:
        raise StepError("config_invalid", "Choose a Blend.", retry=False)
    with _errors():
        blend, granted = access.get_blend(ctx.db, user, blend_id, need, lock=lock)
    return user, blend, granted


def _name(ctx: RunContext, config: dict[str, Any]) -> str:
    """The Blend's name for test runs."""
    found = ctx.entity("blend", config.get("blend_id"))
    return quote(found.get("name")) if found else "the Blend"


def _recording(config: dict[str, Any]) -> str:
    from sonara.services.blend import flow

    key = flow.named_key(config.get("recording"))
    if key is None:
        raise StepError("config_invalid", "Give a recording key (t:… or x:…) or a track's id.", retry=False)
    return key


def _choice(config: dict[str, Any], key: str, allowed: tuple[str, ...], what: str) -> str:
    value = expr.to_text(config.get(key)).strip()
    if value and value not in allowed:
        raise StepError("config_invalid", f"Choose {what}.", retry=False)
    return value


def _whole(config: dict[str, Any], key: str, what: str) -> int | None:
    value = config.get(key)
    if value in (None, ""):
        return None
    number = expr.to_number(value)
    if number is None:
        raise StepError("config_invalid", f"{what} must be a number.", retry=False)
    return int(number)


def _audit(ctx: RunContext, action: str, user: User, blend: Blend, **details: Any) -> None:
    from sonara.services import audit

    audit.record(ctx.db, action, actor=user, target_type="blend", target_id=blend.id,
                 details={**details, "workflow_id": str(ctx.workflow.id)})  # fmt: skip


# --- bases ----------------------------------------------------------------------------------------------------------


class _Action(NodeType):
    category: Category = "action"
    group = GROUP
    permission = PERMISSION
    scopes = SCOPES
    idempotent = True  # everything a step does is in its own transaction
    dry_run: DryRun = "simulated"
    icon = "blend"


class _JobAction(_Action):
    """An action that starts a Blend job: continues at once, or waits for it."""

    lease_s = 900
    need = "view"

    def finish(self, ctx: RunContext, config: dict[str, Any], job: BlendJob, **more: Any) -> NodeResult:
        if not config.get("wait"):
            return NodeResult(output={"status": job.status, "job_id": str(job.id), **more})
        from sonara.services.flow import conditions

        seconds = conditions.parse_duration(config.get("wait_timeout")) or 3600
        deadline = ctx.now + timedelta(seconds=max(60, min(int(seconds), MAX_WAIT_S)))
        return self._check(ctx, {"job_id": str(job.id), "deadline": deadline.isoformat(), "more": more})

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return self._check(ctx, data)

    def _check(self, ctx: RunContext, data: dict[str, Any]) -> NodeResult:
        """Look at the job again, as someone who may still see the Blend."""
        job = ctx.db.get(BlendJob, as_uuid(data.get("job_id")))
        if job is None or job.blend_id is None:
            raise StepError("not_found", "The Blend job is gone.", retry=False)
        _, blend, _ = _blend(ctx, job.blend_id, "view", lock=False)
        if job.status == "superseded":  # a newer request took over: its result is what was asked for
            job = self._successor(ctx, job)
        if job.status in JOB_DONE:
            return NodeResult(output={"status": job.status, "job_id": str(job.id), **(data.get("more") or {}),
                                      **self.result(ctx, blend, job)})  # fmt: skip
        if job.status in JOB_FAILED:
            raise StepError("job_failed", job.error or f"The Blend job ended {job.status}.", retry=False)
        deadline = expr.parse_date(data.get("deadline")) or ctx.now
        if ctx.now >= deadline:
            raise StepError("timeout", "The Blend job wasn't finished when the wait ended.", retry=False)
        return NodeResult(wait=Wait(min(ctx.now + timedelta(seconds=CHECK_EVERY_S), deadline),
                                    {**data, "job_id": str(job.id)}))  # fmt: skip

    def _successor(self, ctx: RunContext, job: BlendJob) -> BlendJob:
        newest = ctx.db.scalar(
            select(BlendJob)
            .where(BlendJob.blend_id == job.blend_id, BlendJob.kind == job.kind, BlendJob.id != job.id,
                   BlendJob.created_at >= job.created_at)
            .order_by(BlendJob.created_at.desc())
            .limit(1)
        )  # fmt: skip
        if newest is None or newest.status == "superseded":
            raise StepError(
                "job_failed", "The Blend job was replaced and nothing took its place.", retry=False
            )
        return newest

    def result(self, ctx: RunContext, blend: Blend, job: BlendJob) -> dict[str, Any]:
        """Ids and codes of what the job made."""
        return {}


# --- the playlist ---------------------------------------------------------------------------------------------------


class _Playlist(_JobAction):
    """Asks for a new playlist the way the Blend's page does (``jobs.request_refresh``)."""

    produces = PLAYLIST_PRODUCES
    emits = ("blend.refreshed", "blend.generation_failed")

    def wanted(self, config: dict[str, Any], blend: Blend) -> bool:
        return True

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        return self._ask(ctx, config, 1)

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        if "asked" in data:
            return self._ask(ctx, config, int(data["asked"]) + 1)
        return self._check(ctx, data)

    def _ask(self, ctx: RunContext, config: dict[str, Any], tries: int) -> NodeResult:
        from sonara.services.blend import jobs

        user, blend, _ = _blend(ctx, config.get("blend_id"), "generate")
        if not self.wanted(config, blend):
            return NodeResult(
                output={"status": "up_to_date", "job_id": None, "snapshot_id": self._current(blend)}
            )
        with _errors():
            try:
                job = jobs.request_refresh(ctx.db, blend, "flow", actor=user, now=ctx.now)
            except BlendRefreshTooSoon as exc:
                again = expr.parse_date((exc.details or {}).get("retry_at"))
                if again is None or again - ctx.now > COOLDOWN_WAIT or tries >= COOLDOWN_TRIES:
                    raise
                return NodeResult(wait=Wait(max(again, ctx.now + timedelta(seconds=1)), {"asked": tries}))
        if job is None:  # pragma: no cover - a request of a workflow starts or raises
            raise StepError("blends_disabled", "Sonara Blend is turned off on this server.", retry=False)
        return self.finish(ctx, config, job)

    @staticmethod
    def _current(blend: Blend) -> str | None:
        return str(blend.current_snapshot_id) if blend.current_snapshot_id else None

    def result(self, ctx: RunContext, blend: Blend, job: BlendJob) -> dict[str, Any]:
        made = as_uuid((job.result or {}).get("snapshot_id"))
        return {"snapshot_id": str(made) if made else self._current(blend)}


@node
class GenerateBlend(_Playlist):
    type = "action.blend.generate"
    label = "Generate Blend"
    description = "Makes a new playlist for a Blend, whether the last one is out of date or not. The last playlist " \
                  "stays until the new one is complete. Shortly after a playlist was made it waits until the server " \
                  "allows another."  # fmt: skip
    fields = (BLEND, WAIT, WAIT_FOR)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Make a new playlist for {_name(ctx, config)}"


@node
class RefreshBlend(_Playlist):
    type = "action.blend.refresh"
    label = "Refresh Blend playlist"
    description = "Makes a new playlist for a Blend when something changed since the last one: people who joined or " \
                  "left, new taste, rules or votes. Otherwise it does nothing (“up_to_date”)."  # fmt: skip
    icon = "refresh-cw"
    fields = (BLEND, WAIT, WAIT_FOR)

    def wanted(self, config: dict[str, Any], blend: Blend) -> bool:
        from sonara.services.blend import flow

        return flow.outdated(blend)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Refresh the playlist of {_name(ctx, config)} if it's out of date"


@node
class AddTrack(_Action):
    type = "action.blend.add_track"
    label = "Add track to Blend"
    description = "Adds a track to the part of a Blend's playlist people choose, at once. The Blend's rules, vetoes " \
                  "and exclusions apply (“track_blocked”). You need a role that may add tracks."  # fmt: skip
    icon = "list-plus"
    fields = (BLEND, RECORDING,
              Field("hide_name", "Don't show that I added it", "boolean", default=False, expressions=False))  # fmt: skip
    produces = (Produced("status", "text", "Status (added, already)"),
                Produced("recording_key", "text", "Recording key"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Add a track to {_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.blend import flow

        key = _recording(config)
        user, blend, granted = _blend(ctx, config.get("blend_id"), "curate")
        with _errors():
            status = flow.add_track(ctx.db, blend, granted.member_id, user, key,
                                    hide_name=bool(config.get("hide_name")))  # fmt: skip
        return NodeResult(output={"status": status, "recording_key": key})


@node
class RemoveTrack(_Action):
    type = "action.blend.remove_track"
    label = "Remove track from Blend"
    description = "Takes a track out of a Blend's playlist, at once: one people added or pinned, or a generated one. " \
                  "A later playlist may choose a generated track again; a veto or an exclusion keeps it out. You need " \
                  "a role that may add tracks."  # fmt: skip
    icon = "list-minus"
    fields = (BLEND, RECORDING)
    produces = (Produced("removed", "boolean", "Removed"), Produced("recording_key", "text", "Recording key"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Remove a track from {_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.blend import flow

        key = _recording(config)
        _, blend, _ = _blend(ctx, config.get("blend_id"), "curate")
        with _errors():
            removed = flow.remove_track(ctx.db, blend, key)
        return NodeResult(output={"removed": removed, "recording_key": key})


@node
class CreateSnapshot(_Action):
    type = "action.blend.create_snapshot"
    label = "Create playlist snapshot"
    description = "Keeps a copy of a Blend's playlist as it is now, in the Blend's history. A playlist that didn't " \
                  "change since the last copy isn't copied again. You need a role that may add tracks."  # fmt: skip
    icon = "camera"
    fields = (BLEND, Field("title", "Title", "template", placeholder="Before the party"))
    produces = (Produced("snapshot_id", "text", "Snapshot"), Produced("created", "boolean", "It's new"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Keep a copy of the playlist of {_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.blend import flow

        user, blend, _ = _blend(ctx, config.get("blend_id"), "curate")
        with _errors():
            snapshot, created = flow.save_snapshot(
                ctx.db, blend, title=expr.to_text(config.get("title")), actor=user
            )
        return NodeResult(output={"snapshot_id": str(snapshot.id), "created": created})


# --- the library ----------------------------------------------------------------------------------------------------

INTO = (Option("linked", "A collection of the Blend"), Option("collection", "Another collection"))
COLLECTION_USES = (
    Option("shared_favorites", "Shared favorites"),
    Option("discoveries", "Discoveries"),
    Option("watchlist", "Watchlist (Sonara Watch looks for what's missing)"),
    Option("curated", "Chosen by hand"),
    Option("archive", "Archive"),
    Option("albums", "Albums"),
    Option("artists", "Artists"),
    Option("genre", "Genre"),
)


@node
class AddToCollection(_Action):
    type = "action.blend.add_to_collection"
    label = "Add Blend track to collection"
    description = "Adds a track of a Blend to one of the Blend's collections, or to another one you may edit. A track " \
                  "that isn't in the library yet becomes a missing recording there; what happens with it is up to the " \
                  "collection."  # fmt: skip
    icon = "library"
    fields = (
        BLEND,
        RECORDING,
        Field("into", "Collection", "select", default="linked", expressions=False, options=INTO),
        Field("role", "Collection of the Blend", "select", default="shared_favorites", expressions=False,
              options=COLLECTION_USES, show_if={"field": "into", "equals": "linked"}),
        Field("collection_id", "Other collection", "collection", required=True,
              show_if={"field": "into", "equals": "collection"}),
    )  # fmt: skip
    produces = (Produced("added", "number", "Added"), Produced("collection_id", "text", "Collection"),
                Produced("requirement_ids", "list", "Requirements"))  # fmt: skip
    emits = ("collection.requirement_discovered", "collection.incomplete", "collection.requirement_satisfied")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Add a track of {_name(ctx, config)} to a collection"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.blend import flow
        from sonara.services.collections import access as collections_access
        from sonara.services.collections import requirements

        key = _recording(config)
        user, blend, _ = _blend(ctx, config.get("blend_id"), "view", lock=False)
        ctx.require("collections.use")
        if expr.to_text(config.get("into")) == "collection":
            collection_id = as_uuid(config.get("collection_id"))
            if collection_id is None:
                raise StepError("config_invalid", "Choose a collection.", retry=False)
        else:
            role = _choice(config, "role", registry.COLLECTION_ROLES, "a collection of the Blend")
            collection_id = ctx.db.scalar(
                select(BlendCollection.collection_id)
                .where(BlendCollection.blend_id == blend.id, BlendCollection.role == (role or "shared_favorites"))
                .order_by(BlendCollection.created_at)
                .limit(1)
            )  # fmt: skip
            if collection_id is None:
                raise StepError("not_found", "This Blend has no such collection yet. Create it on the Blend's "
                                "Collections page.", retry=False)  # fmt: skip
        with _errors():
            collection, _ = collections_access.get_collection(ctx.db, user, collection_id, "edit")
            item = flow.collection_item(ctx.db, user, blend, key)
            added = requirements.add(ctx.db, user, collection, [item], source="flow")
        return NodeResult(output={"added": len(added), "collection_id": str(collection.id),
                                  "requirement_ids": [str(r.id) for r in added]})  # fmt: skip


@node
class RequestAcquisition(_Action):
    type = "action.blend.request_acquisition"
    label = "Request authorized acquisition (Blend)"
    description = "Requests a discovery of a Blend that isn't in the library, as you: a download from an authorized " \
                  "source when you may request downloads (after approval where the server asks for it), otherwise a " \
                  "wishlist entry. Your limits and the workflow's daily acquisitions apply."  # fmt: skip
    icon = "download"
    fields = (Field("discovery_id", "Discovery", "text", required=True, default="{{trigger.discovery_id}}",
                    help="A discovery's id (from the trigger, or {{trigger.blend_track.discovery_id}})."),)  # fmt: skip
    produces = (Produced("status", "text", "Status (requested, already_requested, wishlist, in_library)"),
                Produced("request_id", "text", "Request, wishlist entry or track"),
                Produced("discovery_id", "text", "Discovery"))  # fmt: skip
    quota = "acquisition"
    lease_s = 900
    emits = ("download.queued", "download.completed", "download.failed", "blend.track_available")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = ctx.entity("blend_track", config.get("discovery_id"))
        return f"Request {quote(found.get('title')) if found else 'the discovery'} from an authorized source"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import demo
        from sonara.services.blend import acquire

        discovery = ctx.db.get(BlendDiscovery, as_uuid(config.get("discovery_id")))
        gone = StepError("not_found", "This discovery doesn't exist or you can't see it.", retry=False)
        if discovery is None:
            raise gone
        user, blend, _ = _blend(ctx, discovery.blend_id, "suggest")
        if ctx.entity("blend_track", discovery.id) is None:
            raise gone
        with _errors():
            demo.refuse(user, "acquisition")
            made = acquire.request(ctx.db, blend, discovery, user)
        return NodeResult(output={"status": made.state, "request_id": str(made.id) if made.id else None,
                                  "discovery_id": str(discovery.id)})  # fmt: skip


# --- people ---------------------------------------------------------------------------------------------------------

ONCE_PER = (
    Option("ever", "Once"),
    Option("day", "Once a day"),
    Option("week", "Once a week"),
    Option("month", "Once a month"),
)


def _period(blend: Blend, once_per: str, now: datetime) -> str:
    from sonara.services.blend import config as blend_config

    zone = blend.timezone if blend_config.valid_zone(blend.timezone) else "UTC"
    today = now.astimezone(ZoneInfo(zone)).date()
    if once_per == "day":
        return today.isoformat()
    if once_per == "week":
        year, week, _ = today.isocalendar()
        return f"{year}-W{week:02d}"
    return today.strftime("%Y-%m") if once_per == "month" else ""


@node
class NotifyParticipants(_Action):
    type = "action.blend.notify"
    label = "Notify participants"
    description = "Sends everyone in a Blend a message (category Blend; each person may turn it off). Messages with the " \
                  "same key are sent once, also when several participants have the same workflow, and at most 10 a day " \
                  "reach one Blend. Your name is shown only if you let the Blend show it."  # fmt: skip
    icon = "bell"
    fields = (
        BLEND,
        Field("message", "Message", "template", required=True, placeholder="Everyone likes it: now in our favorites.",
              help="Everyone gets these words. Leave the track's name out and choose it below: people who may not see it "
                   "then aren't told."),
        Field("recording", "About the track", "text", placeholder="{{trigger.recording_key}}",
              help="Optional: its name is added, and only people who may see it get the message."),
        Field("key", "Key", "template", default="{{trigger.occurrence_id}}",
              help="What the message is about. The default is what happened in the Blend, which is the same for every "
                   "participant's workflow. Empty: this run."),
        Field("once_per", "Send", "select", default="ever", expressions=False, options=ONCE_PER),
    )  # fmt: skip
    produces = (Produced("status", "text", "Status (sent, duplicate, limited)"),
                Produced("notified", "number", "People notified"))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Tell everyone in {_name(ctx, config)}: {quote(expr.to_text(config.get('message')))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.blend import flow, notify

        text = expr.to_text(config.get("message")).strip()
        if not text:
            raise StepError("config_invalid", "Write a message.", retry=False)
        user, blend, granted = _blend(ctx, config.get("blend_id"), "suggest")
        data: dict[str, Any] = {"text": text, "sender_id": granted.member_id}
        if expr.to_text(config.get("recording")).strip():
            key = _recording(config)
            with _errors():
                data |= {"recording_key": key, "track_id": flow.visible_track(ctx.db, user, blend, key)}
        # hashed: what people put into a key may be a title, and the ledger holds no names
        about = expr.to_text(config.get("key")).strip() or f"run:{ctx.execution.id}"
        subject = hashlib.sha256(about.encode("utf-8")).hexdigest()[:40]
        period = _period(blend, expr.to_text(config.get("once_per")), ctx.now)
        if flow.said(ctx.db, blend, subject, period):
            return NodeResult(output={"status": "duplicate", "notified": 0})
        if not flow.may_send(ctx.db, blend, now=ctx.now):
            return NodeResult(output={"status": "limited", "notified": 0})
        reached = notify.send(ctx.db, blend, "message", subject=subject, period=period, data=data)
        return NodeResult(output={"status": "sent", "notified": reached})


# --- the Blend itself -----------------------------------------------------------------------------------------------


@node
class MakeRecap(_JobAction):
    type = "action.blend.recap"
    label = "Generate Blend Rewind"
    description = "Makes the recap of a month, a year or everything a Blend has been listening to together. One that is " \
                  "there and final isn't made again."  # fmt: skip
    icon = "rewind"
    fields = (
        BLEND,
        Field("kind", "Rewind of", "select", default="month", expressions=False,
              options=(Option("month", "A month"), Option("year", "A year"), Option("lifetime", "Everything"))),
        Field("period", "Month or year", "text", placeholder="2027-01",
              help="Like 2027-01 or 2027. Empty: the last month or year that is over, where the Blend is."),
        WAIT,
        WAIT_FOR,
    )  # fmt: skip
    produces = (Produced("status", "text", "Status (ready, queued, completed …)"),
                Produced("recap_id", "text", "Rewind (when it's there)"), Produced("job_id", "text", "Blend job"),
                Produced("kind", "text", "Kind"), Produced("period_key", "text", "Period"))  # fmt: skip
    emits = ("blend.recap_ready",)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        from sonara.core.errors import ValidationFailed
        from sonara.services.blend import flow

        value = config.get("period")
        if not isinstance(value, str) or not value.strip() or "{{" in value:
            return []
        try:
            flow.recap_period(Blend(timezone="UTC"), str(config.get("kind") or "month"), value)
        except ValidationFailed as exc:
            fields = (exc.details or {}).get("fields") or {}
            return [(name, messages[0]) for name, messages in fields.items() if messages]
        return []

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Make a Rewind of {_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.blend import flow, jobs

        user, blend, _ = _blend(ctx, config.get("blend_id"), "view")
        kind = _choice(config, "kind", registry.RECAP_KINDS, "a month, a year or everything") or "month"
        with _errors():
            period = flow.recap_period(blend, kind, expr.to_text(config.get("period")), now=ctx.now)
            found = flow.recap_of(ctx.db, blend, kind, period)
            about = {"kind": kind, "period_key": period}
            if found is not None and found.finalized:
                return NodeResult(
                    output={"status": "ready", "recap_id": str(found.id), "job_id": None, **about}
                )
            job, _ = jobs.create_or_get(
                ctx.db, "recap", blend_id=blend.id, job_key=f"recap:{blend.id}:{kind}:{period}", params=about,
                origin="flow", actor_id=user.id,
            )  # fmt: skip
        return self.finish(ctx, config, job, recap_id=str(found.id) if found else None, **about)

    def result(self, ctx: RunContext, blend: Blend, job: BlendJob) -> dict[str, Any]:
        from sonara.services.blend import flow

        params = job.params or {}
        found = flow.recap_of(ctx.db, blend, str(params.get("kind")), str(params.get("period_key")))
        return {"recap_id": str(found.id) if found else None}


@node
class UpdateSettings(_Action):
    type = "action.blend.update_settings"
    label = "Update Blend settings"
    description = "Changes how a Blend's playlist is made and when. Fields left empty stay as they are. Roles, privacy, " \
                  "voting, guests and modules can't be changed by a workflow. You need a role that may change the " \
                  "Blend's settings."  # fmt: skip
    icon = "sliders-horizontal"
    fields = (
        BLEND,
        Field("mode", "Mode", "select", default="", expressions=False, options=(AS_IS, *_options(registry.MODES))),
        Field("weighting", "Weighting", "select", default="", expressions=False,
              options=(AS_IS, *_options(registry.WEIGHTINGS))),
        Field("length", "Tracks in the playlist", "number", min=10, max=500),
        Field("familiarity", "Familiar music (%)", "number", min=0, max=100,
              help="100: only music someone knows. 0: only music nobody knows."),
        Field("artist_max", "Tracks per artist at most", "number", min=1, max=100),
        Field("order", "Order", "select", default="", expressions=False,
              options=(AS_IS, *_options(registry.ORDERS))),
        Field("cadence", "Refresh by itself", "select", default="", expressions=False,
              options=(AS_IS, *_options(registry.CADENCES))),
        Field("paused", "Automatic refreshes", "select", default="", expressions=False,
              options=(AS_IS, Option("pause", "Pause them"), Option("resume", "Go on with them"))),
    )  # fmt: skip
    produces = (Produced("changed", "list", "Settings that changed"),)
    emits = ("blend.refreshed",)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        from sonara.services.blend import flow

        if all(config.get(key) in (None, "") for key in flow.SETTINGS):
            return [(None, "Choose at least one setting to change.")]
        return []

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        from sonara.services.blend import flow

        labels = {f.key: f.label.lower() for f in self.fields}
        named = [labels[key] for key in flow.SETTINGS if config.get(key) not in (None, "")]
        return f"Change {', '.join(named) or 'nothing'} of {_name(ctx, config)}"

    def _changes(self, config: dict[str, Any]) -> dict[str, Any]:
        rules: dict[str, Any] = {}
        changes: dict[str, Any] = {}
        for key, codes, what in (("mode", registry.MODES, "a mode"),
                                 ("weighting", registry.WEIGHTINGS, "a weighting")):  # fmt: skip
            if value := _choice(config, key, tuple(codes), what):
                changes[key] = value
        if (length := _whole(config, "length", "The number of tracks")) is not None:
            rules["length"] = {"unit": "tracks", "value": length}
        if (familiar := _whole(config, "familiarity", "Familiar music")) is not None:
            rules["familiarity"] = familiar
        if (per_artist := _whole(config, "artist_max", "Tracks per artist")) is not None:
            rules["artist_max"] = per_artist
        if order := _choice(config, "order", tuple(registry.ORDERS), "an order"):
            rules["order"] = order
        if rules:
            changes["rules"] = rules
        if cadence := _choice(config, "cadence", tuple(registry.CADENCES), "how often"):
            changes["refresh"] = {"cadence": cadence}
        if paused := _choice(config, "paused", ("pause", "resume"), "whether to pause"):
            changes["paused"] = paused == "pause"
        return changes

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.blend import service

        changes = self._changes(config)
        if not changes:
            raise StepError("config_invalid", "Choose at least one setting to change.", retry=False)
        user, blend, granted = _blend(ctx, config.get("blend_id"), "configure")
        with _errors():
            changed = service.update_settings(
                ctx.db, blend, changes, actor=user, granted=granted, now=ctx.now
            )
        if changed:
            _audit(ctx, "blend.update", user, blend, fields=changed)
        return NodeResult(output={"changed": changed})


@node
class ArchiveBlend(_Action):
    type = "action.blend.archive"
    label = "Archive Blend"
    description = "Archives a Blend you own: its playlist and history stay, nothing refreshes and nobody changes " \
                  "anything until you restore it."  # fmt: skip
    icon = "archive"
    fields = (BLEND,)
    produces = (
        Produced("status", "text", "Status (archived, already)"),
        Produced("blend_id", "text", "Blend"),
    )

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Archive {_name(ctx, config)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.blend import service

        user, blend, _ = _blend(ctx, config.get("blend_id"), "delete")
        if blend.status in service.CLOSED:
            return NodeResult(output={"status": "already", "blend_id": str(blend.id)})
        with _errors():
            service.archive(ctx.db, blend, actor=user, now=ctx.now)
        _audit(ctx, "blend.archive", user, blend)
        return NodeResult(output={"status": "archived", "blend_id": str(blend.id)})


ACTIONS: tuple[type[NodeType], ...] = (
    GenerateBlend, RefreshBlend, AddTrack, RemoveTrack, CreateSnapshot, AddToCollection, RequestAcquisition,
    NotifyParticipants, MakeRecap, UpdateSettings, ArchiveBlend,
)  # fmt: skip
assert len(ACTIONS) == 11
