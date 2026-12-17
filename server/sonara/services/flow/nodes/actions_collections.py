"""Sonara Collections actions (Phase 35, spec §51.42): create and change collections, their requirements and
monitoring, find what's missing, request it through the acquisition engine, preview and complete a collection,
replicate it with Sonara Storage, and report on it.

Every action calls the Collections service its API route calls, with the same checks (``services/collections``):
access to the collection (``view``, ``edit``, ``manage`` as the route asks), ``collections.use``, and for acquisition
the acquisition engine's own rules — authorized sources, approvals, quotas, the Collections limiter, and the
workflow's ``daily_acquisitions`` (``quota="acquisition"``). Workflows never get more than their owner: personal and
shared workflows act for their owner; system workflows act for the person chosen in "For whom", or as the system
where the action allows it (replication, reports, playback preference, variants).

Long work is asynchronous: scans, catalog refreshes, previews, completions and replications create jobs and return
their id at once; with "Wait until it finishes" the step waits for the job (checking every minute, without holding a
worker) and continues with its result. Jobs and downloads keep the step's origin, so what they cause later
(``collection.*`` events, ``download.completed``, ``track.imported``) stays within Flow's chain and depth limits.
Test runs simulate every action that changes something; the listing actions really run (read-only). Parts of
Collections that aren't on the server yet make the step fail with ``not_supported`` and say which part.

Spec actions met by existing nodes: "Notify user" (``action.notify.in_app``), "Create manual review"
(``action.notify.request_review``), "Find missing originals" of one track (``action.discover.find_original``),
"Find missing music videos" of one track (``action.discover.find_videos``), "Request authorized acquisition" of a
link (``action.acquisition.queue``) and "Generate streaming variants" of tracks (``action.storage.generate_variant``).
Sonara Storage's move, copy, replicate and verify actions also take a collection (``what`` = collection).
"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError
from sqlalchemy import func, select

from sonara.models import Collection, CollectionJob, MissingRecording, StorageReplicationJob, User
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, Wait, node
from sonara.services.flow.nodes._common import AS_USER, check_person, ids, person, quote, service_errors
from sonara.services.flow.nodes.actions_acquisition import DOWNLOAD_EVENTS

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.services.flow.nodes.base import DryRun
    from sonara.services.flow.runtime import RunContext

GROUP = "Collections"
MAX_WAIT_S = 86_400
CHECK_EVERY_S = 60
MAX_LIST = 500


def _options(pairs: dict[str, str], *, blank: str | None = None) -> tuple[Option, ...]:
    out = [Option("", blank)] if blank is not None else []
    return tuple(out + [Option(k, v) for k, v in pairs.items()])


def _kinds() -> dict[str, str]:
    from sonara.services.collections.flow import KIND_LABELS

    return KIND_LABELS


def _modes() -> dict[str, str]:
    from sonara.services.flow.fields import MONITORING_LABELS

    return MONITORING_LABELS


def _acquisition() -> dict[str, str]:
    from sonara.services.flow.fields import ACQUISITION_LABELS

    return ACQUISITION_LABELS


COLLECTION = Field("collection_id", "Collection", "collection", required=True, default="{{trigger.collection_id}}",
                   help="The trigger's collection, or one you choose (removed when the workflow is exported).")  # fmt: skip
WAIT = Field("wait", "Wait until it finishes", "boolean", default=False, expressions=False,
             help="Off: continue at once with the job's id. On: this step waits for the job (without holding a "
                  "worker) and continues with its result.")  # fmt: skip
WAIT_FOR = Field("wait_timeout", "Give up waiting after", "duration", default=3600, min=60, max=MAX_WAIT_S,
                 expressions=False, show_if={"field": "wait", "equals": True})  # fmt: skip
PROFILE = Field("profile_id", "Collection profile", "collection_profile",
                help="A profile you can use (yours or the server's). Removed when the workflow is exported.")  # fmt: skip
MODE = Field("mode", "Monitoring", "select", default="", expressions=False,
             options=_options({k: v for k, v in _modes().items() if k != "disabled"},
                              blank="From the profile, or the default"))  # fmt: skip
ACQUISITION = Field("acquisition_mode", "When something is missing", "select", default="", expressions=False,
                    options=_options(_acquisition(), blank="From the profile, or the default"),
                    help="Automatic acquisition only happens where the server allows it and you may request "
                         "downloads; otherwise missing recordings are suggested or wishlisted.")  # fmt: skip
LIMIT = Field("limit", "At most", "number", default=50, min=1, max=MAX_LIST, expressions=False)
JOB_PRODUCES = (Produced("job_id", "text", "Job id"), Produced("state", "text", "Job state"),
                Produced("kind", "text", "Job kind"), Produced("result", "object", "Result (when waited for)"))  # fmt: skip
ITEMS_PRODUCES = (Produced("items", "list", "Items"), Produced("count", "number", "How many"),
                  Produced("total", "number", "How many in all"))  # fmt: skip
# when a waited-for job is done: collection jobs (a preview is done when it's ready to confirm) and storage jobs
DONE_STATES = {"collection": {"completed", "ready"}, "storage": {"completed", "completed_with_errors"}}
FAILED_STATES = {"failed", "cancelled", "rolled_back"}


# --- helpers ------------------------------------------------------------------------------------------------------


def acting(ctx: RunContext, config: dict[str, Any], permission: str | None = None) -> User | None:
    """Who the action acts for: the owner, the person a system workflow names, or nobody (the system)."""
    if not ctx.is_system or config.get("as_user"):
        return person(ctx, config, permission=permission)
    return None


def acting_person(ctx: RunContext, config: dict[str, Any], permission: str | None = None) -> User:
    user = acting(ctx, config, permission)
    if user is None:
        raise StepError("config_invalid", "System workflows choose the person this acts for (“For whom”).",
                        retry=False)  # fmt: skip
    return user


def collection_of(ctx: RunContext, config: dict[str, Any], user: User | None, need: str = "view",
                  key: str = "collection_id") -> tuple[Collection, str]:  # fmt: skip
    """The collection the step names, as ``user`` may use it (``need``: view, edit or manage). The system (``user``
    None) may use every collection."""
    from sonara.services.collections import access

    collection_id = as_uuid(config.get(key))
    if collection_id is None:
        raise StepError("config_invalid", "Choose a collection.", retry=False)
    if user is None:
        found = ctx.db.get(Collection, collection_id)
        if found is None:
            raise StepError("not_found", "That collection doesn't exist any more.", retry=False)
        return found, "manage"
    with service_errors():
        return access.get_collection(ctx.db, user, collection_id, need)  # type: ignore[arg-type]


def collection_name(ctx: RunContext, value: Any) -> str:
    found = ctx.entity("collection", value) if value else None
    return quote(found.get("name")) if found else "the collection"


def _uuid(value: Any, what: str) -> uuid.UUID:
    found = as_uuid(value)
    if found is None:
        raise StepError("config_invalid", f"Give a valid {what}.", retry=False)
    return found


def _optional_uuid(config: dict[str, Any], key: str, what: str) -> uuid.UUID | None:
    value = config.get(key)
    if value in (None, ""):
        return None
    return _uuid(value, what)


def _limit(config: dict[str, Any], default: int = 50) -> int:
    return max(1, min(MAX_LIST, int(expr.to_number(config.get("limit")) or default)))


def _job_ref(job: Any, kind: str) -> dict[str, Any]:
    return {"job_id": str(job.id), "state": job.state, "kind": kind}


def _job_state(db: Session, ref: dict[str, Any]) -> tuple[str | None, dict[str, Any], str | None]:
    """(state, result, error) of a collection job or a storage replication job."""
    job_id = as_uuid(ref.get("job_id"))
    if ref.get("kind") == "storage_replication":
        storage_job = db.get(StorageReplicationJob, job_id) if job_id else None
        if storage_job is None:
            return None, {}, None
        result = {"items_done": storage_job.items_done, "items_failed": storage_job.items_failed,
                  "items_skipped": storage_job.items_skipped, "bytes_done": storage_job.bytes_done,
                  "estimate": storage_job.estimate or {}}  # fmt: skip
        return storage_job.state, result, storage_job.error
    job = db.get(CollectionJob, job_id) if job_id else None
    if job is None:
        return None, {}, None
    return job.state, dict(job.result or {}), job.error


class _Action(NodeType):
    category = "action"
    group = GROUP
    permission = "collections.use"
    idempotent = True  # everything is written in the step's transaction (jobs, rows); jobs are deduplicated
    dry_run: DryRun = "simulated"

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        if scope != "system" and config.get("as_user") not in (None, ""):
            return [("as_user", "Only system workflows choose a person: this workflow acts for its owner.")]
        return []


class _PersonAction(_Action):
    """An action that needs a person (the services act for someone): system workflows must name one."""

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return check_person(config, scope)


class _JobAction(_PersonAction):
    """An action that starts a job: returns its id at once, or waits for it with "Wait until it finishes"."""

    lease_s = 900

    def finish(
        self, ctx: RunContext, config: dict[str, Any], ref: dict[str, Any], **extra: Any
    ) -> NodeResult:
        if not config.get("wait"):
            return NodeResult(output={**ref, "result": None, **extra})
        timeout = int(float(config.get("wait_timeout") or 3600))
        deadline = ctx.now + timedelta(seconds=max(60, min(timeout, MAX_WAIT_S)))
        return self._check(ctx, {"job": ref, "extra": extra, "deadline": deadline.isoformat()})

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return self._check(ctx, data)

    def _check(self, ctx: RunContext, data: dict[str, Any]) -> NodeResult:
        ref = dict(data.get("job") or {})
        state, result, error = _job_state(ctx.db, ref)
        if state is None:
            raise StepError("not_found", "The job is gone.", retry=False)
        family = "storage" if ref.get("kind") == "storage_replication" else "collection"
        if state in DONE_STATES[family]:
            return NodeResult(output={**ref, "state": state, "result": result, **(data.get("extra") or {})})
        if state in FAILED_STATES:
            raise StepError("job_failed", f"The job ended {state.replace('_', ' ')}"
                            + (f": {error}" if error else "."), retry=False)  # fmt: skip
        deadline = expr.parse_date(data.get("deadline")) or ctx.now
        if ctx.now >= deadline:
            raise StepError("timeout", f"The job was still {state.replace('_', ' ')} when the wait ended.",
                            retry=False)  # fmt: skip
        return NodeResult(wait=Wait(min(ctx.now + timedelta(seconds=CHECK_EVERY_S), deadline), data))


# --- collections --------------------------------------------------------------------------------------------------


@node
class CreateCollection(_PersonAction):
    type = "action.collection.create"
    label = "Create collection"
    description = "Creates a collection (an artist's discography, an album, a set of recordings…), or uses the one " \
                  "with this name and kind that's already there. It never copies, moves or downloads music; " \
                  "monitoring and acquisition stay off unless you choose them (and the server allows them)."  # fmt: skip
    icon = "library-big"
    fields = (
        Field("kind", "Kind", "select", default="recording_set", expressions=False, options=_options(_kinds())),
        Field("name", "Name", "template", required=True, placeholder="{{trigger.artist.name}}"),
        Field("description", "Description", "template"),
        Field("artist_id", "Artist", "artist", required=True, default="{{trigger.artist_id}}",
              show_if={"field": "kind", "equals": "artist"}),
        Field("album_id", "Album", "album", required=True, default="{{trigger.album_id}}",
              show_if={"field": "kind", "equals": "release"}),
        Field("definition", "Definition (JSON)", "textarea", expressions=False,
              help="Advanced, for the other kinds: the collection's definition as the API takes it (see the API "
                   "reference, Sonara Collections)."),
        Field("scope", "For", "select", default="personal", expressions=False,
              options=(Option("personal", "The person it acts for"),
                       Option("system", "Everyone on this server (needs collections.manage)"))),
        Field("monitoring", "Monitoring", "select", default="disabled", expressions=False,
              options=_options(_modes())),
        Field("acquisition_mode", "When something is missing", "select", default="disabled", expressions=False,
              options=_options(_acquisition())),
        PROFILE,
        Field("reuse", "Use an existing collection with this name", "boolean", default=True, expressions=False),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("collection_id", "text", "Collection"), Produced("name", "text", "Name"),
                Produced("created", "boolean", "Newly created"), Produced("kind", "text", "Kind"))  # fmt: skip
    emits = ("collection.created", "collection.requirement_discovered", "collection.completed")

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = super().check(config, scope)
        raw = config.get("definition")
        if isinstance(raw, str) and raw.strip():
            try:
                if not isinstance(json.loads(raw), dict):
                    problems.append(("definition", "The definition must be a JSON object."))
            except ValueError:
                problems.append(("definition", "The definition isn't valid JSON."))
        return problems

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        kind = _kinds().get(str(config.get("kind") or "recording_set"), "")
        return f"Create the collection {quote(expr.to_text(config.get('name')))} ({kind.lower()})"

    def _definition(self, config: dict[str, Any]) -> dict[str, Any]:
        kind = str(config.get("kind") or "recording_set")
        raw = config.get("definition")
        definition: dict[str, Any] = {}
        if isinstance(raw, dict):
            definition = dict(raw)
        elif isinstance(raw, str) and raw.strip():
            try:
                parsed = json.loads(raw)
            except ValueError:
                raise StepError("config_invalid", "The definition isn't valid JSON.", retry=False) from None
            if not isinstance(parsed, dict):
                raise StepError("config_invalid", "The definition must be a JSON object.", retry=False)
            definition = parsed
        if kind == "artist":
            definition.setdefault("artist_id", str(_uuid(config.get("artist_id"), "artist")))
        if kind == "release":
            definition.setdefault("album_id", str(_uuid(config.get("album_id"), "album")))
        return definition

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import service

        user = acting_person(ctx, config, "collections.use")
        kind = str(config.get("kind") or "recording_set")
        if kind not in _kinds():
            raise StepError("config_invalid", "Choose a kind of collection.", retry=False)
        name = expr.to_text(config.get("name")).strip()[:200]
        if not name:
            raise StepError("config_invalid", "Give the collection a name.", retry=False)
        scope = "system" if config.get("scope") == "system" else "personal"
        if config.get("reuse", True):
            owner = Collection.owner_id.is_(None) if scope == "system" else Collection.owner_id == user.id
            found = ctx.db.scalar(select(Collection).where(owner, Collection.kind == kind,
                                                           func.lower(Collection.name) == name.lower(),
                                                           Collection.state != "archived").limit(1))  # fmt: skip
            if found is not None:
                return NodeResult(output={"collection_id": str(found.id), "name": found.name, "created": False,
                                          "kind": found.kind})  # fmt: skip
        with service_errors():
            created = service.create(
                ctx.db, user, kind=kind, name=name, description=expr.to_text(config.get("description")) or None,
                scope=scope, definition=self._definition(config),
                profile_id=_optional_uuid(config, "profile_id", "profile"),
                monitoring=str(config.get("monitoring") or "disabled"),
                acquisition_mode=str(config.get("acquisition_mode") or "disabled"), origin="flow",
            )  # fmt: skip
        return NodeResult(output={"collection_id": str(created.id), "name": created.name, "created": True,
                                  "kind": created.kind})  # fmt: skip


@node
class UpdateCollection(_PersonAction):
    type = "action.collection.update"
    label = "Update collection"
    description = "Changes a collection's name, description, monitoring, acquisition mode or profile (only what you " \
                  "fill in). Monitoring, acquisition and the profile need the collection's owner or a manager."  # fmt: skip
    icon = "pencil"
    fields = (
        COLLECTION,
        Field("name", "New name", "template"),
        Field("description", "New description", "template"),
        Field("monitoring", "Monitoring", "select", default="", expressions=False,
              options=_options(_modes(), blank="Unchanged")),
        Field("acquisition_mode", "When something is missing", "select", default="", expressions=False,
              options=_options(_acquisition(), blank="Unchanged")),
        PROFILE,
        Field("clear_profile", "Remove its profile", "boolean", default=False, expressions=False),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("collection_id", "text", "Collection"), Produced("changed", "list", "Changed"))
    emits = ("collection.updated", "collection.requirement_discovered")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Change {collection_name(ctx, config.get('collection_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import service

        user = acting_person(ctx, config, "collections.use")
        collection, level = collection_of(ctx, config, user, "edit")
        fields: dict[str, Any] = {}
        for key in ("name", "description"):
            text = expr.to_text(config.get(key)).strip()
            if text:
                fields[key] = text
        for key in ("monitoring", "acquisition_mode"):
            if config.get(key):
                fields[key] = str(config[key])
        if config.get("clear_profile"):
            fields["profile_id"] = None
        elif config.get("profile_id") not in (None, ""):
            fields["profile_id"] = _uuid(config.get("profile_id"), "profile")
        before = {k: getattr(collection, k) for k in ("name", "description", "monitoring", "acquisition_mode",
                                                      "profile_id")}  # fmt: skip
        with service_errors():
            service.update(ctx.db, user, collection, level, fields)
        changed = [k for k, v in before.items() if getattr(collection, k) != v]
        return NodeResult(output={"collection_id": str(collection.id), "changed": changed})


class _State(_PersonAction):
    verb = "pause"
    icon = "pause"
    fields = (COLLECTION, AS_USER)
    produces = (Produced("collection_id", "text", "Collection"), Produced("state", "text", "State"),
                Produced("changed", "boolean", "Changed now"))  # fmt: skip
    emits = ("collection.updated",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"{self.verb.capitalize()} {collection_name(ctx, config.get('collection_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import service

        user = acting_person(ctx, config, "collections.use")
        collection, _ = collection_of(ctx, config, user, "manage")
        before = collection.state
        with service_errors():
            getattr(service, self.verb)(ctx.db, user, collection)
        return NodeResult(output={"collection_id": str(collection.id), "state": collection.state,
                                  "changed": collection.state != before})  # fmt: skip


@node
class PauseCollection(_State):
    type = "action.collection.pause"
    label = "Pause monitoring"
    description = "Pauses a collection: nothing is refreshed or acquired for it until it's resumed. Its requirements " \
                  "and recordings stay."  # fmt: skip


@node
class ResumeCollection(_State):
    type = "action.collection.resume"
    label = "Resume monitoring"
    description = "Resumes a paused collection: monitoring and acquisition continue as the collection is set."
    icon = "play"
    verb = "resume"


# --- requirements -------------------------------------------------------------------------------------------------

WHAT = (Option("track", "A track in the library"), Option("recording", "A recording from discovery"),
        Option("musicbrainz", "A MusicBrainz recording id"), Option("isrc", "An ISRC"))  # fmt: skip


@node
class AddRequirement(_PersonAction):
    type = "action.collection.add_requirement"
    label = "Add recording requirement"
    description = "Adds a recording a collection should have: a library track, a recording found by discovery, a " \
                  "MusicBrainz recording or an ISRC. Requirements already there are left as they are."  # fmt: skip
    icon = "list-plus"
    fields = (
        COLLECTION,
        Field("what", "Recording", "select", default="track", expressions=False, options=WHAT),
        Field("track_id", "Track", "track", required=True, default="{{trigger.track.id}}",
              show_if={"field": "what", "equals": "track"}),
        Field("external_recording_id", "Recording (from discovery)", "text", required=True,
              placeholder="{{item.recording_id}}", show_if={"field": "what", "equals": "recording"}),
        Field("musicbrainz_recording_id", "MusicBrainz recording id", "text", required=True,
              show_if={"field": "what", "equals": "musicbrainz"}),
        Field("isrc", "ISRC", "text", required=True, show_if={"field": "what", "equals": "isrc"}),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("added", "number", "Added"), Produced("requirement_ids", "list", "Requirements"))
    emits = ("collection.requirement_discovered", "collection.incomplete", "collection.requirement_satisfied")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Add a recording requirement to {collection_name(ctx, config.get('collection_id'))}"

    def _item(self, ctx: RunContext, config: dict[str, Any]) -> dict[str, Any]:
        from sonara.schemas.collections import RequirementItemIn

        what = str(config.get("what") or "track")
        raw: dict[str, Any]
        if what == "track":
            from sonara.services.flow.nodes._common import track

            raw = {"track_id": track(ctx, config.get("track_id")).id}
        elif what == "recording":
            raw = {"external_recording_id": _uuid(config.get("external_recording_id"), "recording id")}
        elif what == "musicbrainz":
            raw = {"musicbrainz_recording_id": _uuid(config.get("musicbrainz_recording_id"),
                                                     "MusicBrainz recording id")}  # fmt: skip
        elif what == "isrc":
            raw = {"isrc": expr.to_text(config.get("isrc")).strip()}
        else:
            raise StepError("config_invalid", "Choose what to add.", retry=False)
        try:
            return RequirementItemIn.model_validate(raw).model_dump()
        except ValidationError as exc:
            raise StepError("config_invalid", f"That recording can't be added: {exc.errors()[0]['msg']}",
                            retry=False) from None  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import requirements

        user = acting_person(ctx, config, "collections.use")
        collection, _ = collection_of(ctx, config, user, "edit")
        item = self._item(ctx, config)
        with service_errors():
            added = requirements.add(ctx.db, user, collection, [item], source="flow")
        return NodeResult(output={"added": len(added), "requirement_ids": [str(r.id) for r in added]})


@node
class RemoveRequirement(_PersonAction):
    type = "action.collection.remove_requirement"
    label = "Remove recording requirement"
    description = "Removes a requirement that was added by hand, by an import or by a workflow (catalog requirements " \
                  "are ignored instead, so the next refresh doesn't bring them back). No music is removed."  # fmt: skip
    icon = "list-minus"
    fields = (COLLECTION, Field("requirement_id", "Requirement", "text", required=True,
                                default="{{trigger.requirement_id}}"), AS_USER)  # fmt: skip
    produces = (Produced("removed", "boolean", "Removed"),)
    emits = ("collection.updated", "collection.completed")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Remove a requirement from {collection_name(ctx, config.get('collection_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import requirements

        user = acting_person(ctx, config, "collections.use")
        collection, _ = collection_of(ctx, config, user, "edit")
        with service_errors():
            requirements.remove(ctx.db, user, collection, _uuid(config.get("requirement_id"), "requirement"))
        return NodeResult(output={"removed": True})


class _Exclusion(_PersonAction):
    action = "ignore"
    fields: tuple[Field, ...] = (
        COLLECTION,
        Field("requirement_ids", "Requirements", "template", required=True, default="{{trigger.requirement_id}}",
              help="A requirement id, or a list of them from an earlier step (at most 500)."),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("items", "list", "Per requirement"), Produced("changed", "number", "Changed"))
    emits = ("collection.completed", "collection.incomplete", "collection.updated")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        value = config.get("requirement_ids")
        n = len(value) if isinstance(value, list) else 1
        what = "a requirement" if n == 1 else f"{n} requirements"
        return f"{self.action.capitalize()} {what} of {collection_name(ctx, config.get('collection_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import exclusions

        user = acting_person(ctx, config, "collections.use")
        collection, _ = collection_of(ctx, config, user, "edit")
        wanted = ids(config.get("requirement_ids"), limit=MAX_LIST, what="requirements")
        if not wanted:
            raise StepError("config_invalid", "Choose at least one requirement.", retry=False)
        reason = expr.to_text(config.get("reason")).strip()[:64] or None
        with service_errors():
            result = exclusions.apply(ctx.db, user, collection, wanted, self.action, reason=reason)
        items = list(result.get("items") or [])
        return NodeResult(output={"items": items, "changed": sum(1 for i in items if i.get("ok"))})


@node
class IgnoreRequirement(_Exclusion):
    type = "action.collection.ignore_requirement"
    label = "Ignore requirement"
    description = "Ignores requirements: they leave the collection's completeness and nothing is acquired for them. " \
                  "They can be restored."  # fmt: skip
    icon = "eye-off"
    fields = (*_Exclusion.fields[:2], Field("reason", "Reason", "text", default="flow",
                                            help="Kept with the requirement (at most 64 characters)."), AS_USER)  # fmt: skip


@node
class RestoreRequirement(_Exclusion):
    type = "action.collection.restore_requirement"
    label = "Restore requirement"
    description = "Brings ignored or excluded requirements back into the collection's completeness."
    icon = "eye"
    action = "restore"


@node
class ScanCollection(_JobAction):
    type = "action.collection.scan"
    label = "Scan collection"
    description = "Rebuilds a collection's requirements from the stored catalog and checks again what in the library " \
                  "satisfies them, in the background (one scan per collection at a time)."  # fmt: skip
    icon = "scan-search"
    fields = (COLLECTION, WAIT, WAIT_FOR, AS_USER)
    produces = JOB_PRODUCES
    emits = ("collection.requirement_discovered", "collection.completed", "collection.incomplete",
             "collection.threshold_reached", "collection.review_required", "collection.requirement_satisfied")  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Scan {collection_name(ctx, config.get('collection_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import requirements

        user = acting_person(ctx, config, "collections.use")
        collection, _ = collection_of(ctx, config, user, "edit")
        with service_errors():
            job = requirements.scan(ctx.db, user, collection)
        return self.finish(ctx, config, _job_ref(job, "scan"))


# --- catalog and monitoring -----------------------------------------------------------------------------------------

ARTIST = Field("artist_id", "Artist", "artist", required=True, default="{{trigger.artist_id}}")


@node
class RefreshArtist(_JobAction):
    type = "action.collection.refresh_artist"
    label = "Refresh artist discography"
    description = "Refreshes an artist's catalog (releases, editions, tracklists) soon, within the server's catalog " \
                  "request budget; MusicBrainz is asked at most once a second, after people's own lookups."  # fmt: skip
    icon = "refresh-cw"
    fields = (ARTIST, WAIT, WAIT_FOR, AS_USER)
    produces = JOB_PRODUCES
    emits = ("artist.discography_updated", "release.discovered", "release.edition_discovered")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = ctx.entity("artist", config.get("artist_id"))
        return f"Refresh the discography of {quote(found.get('name')) if found else 'the artist'}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import refresh

        user = acting_person(ctx, config, "collections.use")
        artist_id = _uuid(config.get("artist_id"), "artist")
        if ctx.entity("artist", artist_id) is None:
            raise StepError("not_found", "That artist doesn't exist any more.", retry=False)
        with service_errors():
            found = refresh.refresh_artist(ctx.db, user, artist_id)
        if isinstance(found, CollectionJob):
            return self.finish(ctx, config, _job_ref(found, "refresh"))
        return NodeResult(output={"job_id": None, "state": "requested", "kind": "refresh", "result": found})


@node
class RefreshRelease(_JobAction):
    type = "action.collection.refresh_release"
    label = "Refresh release metadata"
    description = "Refreshes the catalog of a release a collection follows (its editions and tracklists) now, " \
                  "within the catalog request budget."  # fmt: skip
    icon = "disc-3"
    fields = (COLLECTION, WAIT, WAIT_FOR, AS_USER)
    produces = JOB_PRODUCES
    emits = ("release.edition_discovered", "collection.requirement_discovered")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Refresh the release metadata of {collection_name(ctx, config.get('collection_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import base, jobs
        from sonara.services.collections import flow as collections_flow

        user = acting_person(ctx, config, "collections.use")
        collection, _ = collection_of(ctx, config, user, "edit")
        if collection.kind not in ("release", "release_group"):
            raise StepError("config_invalid", "Choose an album or release collection (artists: Refresh artist "
                            "discography).", retry=False)  # fmt: skip
        with service_errors():
            base.require_enabled(ctx.db)
            if not collections_flow.handled("refresh"):
                base.not_built("Refreshing release metadata")
            job, _created = jobs.create(ctx.db, "refresh", collection=collection, user=user,
                                        job_key=f"refresh:{collection.id}")  # fmt: skip
        return self.finish(ctx, config, _job_ref(job, "refresh"))


def _monitor_settings(config: dict[str, Any], schema: Any, *, defaults: dict[str, Any]) -> dict[str, Any]:
    raw = dict(defaults)
    if config.get("mode"):
        raw["mode"] = str(config["mode"])
    if config.get("acquisition_mode"):
        raw["acquisition_mode"] = str(config["acquisition_mode"])
    profile = _optional_uuid(config, "profile_id", "profile")
    if profile is not None:
        raw["profile_id"] = profile
    edition = _optional_uuid(config, "preferred_edition_id", "edition")
    if edition is not None:
        raw["preferred_edition_id"] = edition
    try:
        settings: dict[str, Any] = schema.model_validate(raw).model_dump(exclude_none=True)
    except ValidationError as exc:
        raise StepError(
            "config_invalid", f"Monitoring settings: {exc.errors()[0]['msg']}", retry=False
        ) from None
    if not config.get("mode") and profile is not None:
        settings.pop("mode", None)  # the profile decides
    return settings


@node
class MonitorArtist(_PersonAction):
    type = "action.collection.monitor_artist"
    label = "Monitor artist"
    description = "Follows and monitors an artist with a monitoring mode or a profile: new and existing releases " \
                  "become requirements; what happens to missing ones follows the acquisition mode, the server's " \
                  "switches and your permissions. Needs monitoring turned on for the server."  # fmt: skip
    icon = "radar"
    fields = (ARTIST, MODE, PROFILE, ACQUISITION, AS_USER)
    produces = (Produced("artist_id", "text", "Artist"), Produced("mode", "text", "Monitoring mode"),
                Produced("result", "object", "Monitoring"))  # fmt: skip
    emits = ("artist.monitoring_enabled", "artist.followed", "collection.created")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = ctx.entity("artist", config.get("artist_id"))
        mode = _modes().get(str(config.get("mode") or ""), "the profile's mode")
        return f"Monitor {quote(found.get('name')) if found else 'the artist'} ({mode.lower()})"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.schemas.collections import MonitorIn
        from sonara.services.collections import monitoring

        user = acting_person(ctx, config, "collections.use")
        artist_id = _uuid(config.get("artist_id"), "artist")
        if ctx.entity("artist", artist_id) is None:
            raise StepError("not_found", "That artist doesn't exist any more.", retry=False)
        settings = _monitor_settings(config, MonitorIn, defaults={})
        with service_errors():
            result = monitoring.monitor_artist(ctx.db, user, artist_id, settings)
        return NodeResult(output={"artist_id": str(artist_id), "mode": (result or {}).get("mode", settings.get("mode")),
                                  "result": result})  # fmt: skip


@node
class UnmonitorArtist(_PersonAction):
    type = "action.collection.unmonitor_artist"
    label = "Stop monitoring artist"
    description = "Stops monitoring an artist (the follow stays). Nothing that was acquired is removed."
    icon = "radar"
    fields = (ARTIST, AS_USER)
    produces = (Produced("artist_id", "text", "Artist"),)
    emits = ("artist.monitoring_disabled",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = ctx.entity("artist", config.get("artist_id"))
        return f"Stop monitoring {quote(found.get('name')) if found else 'the artist'}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import monitoring

        user = acting_person(ctx, config, "collections.use")
        artist_id = _uuid(config.get("artist_id"), "artist")
        with service_errors():
            monitoring.unmonitor_artist(ctx.db, user, artist_id)
        return NodeResult(output={"artist_id": str(artist_id)})


@node
class MonitorRelease(_PersonAction):
    type = "action.collection.monitor_release"
    label = "Monitor release"
    description = "Monitors an album's release (with the edition you prefer): its tracklist becomes a collection " \
                  "whose missing recordings follow the acquisition mode."  # fmt: skip
    icon = "disc-3"
    fields = (
        Field("album_id", "Album", "album", required=True, default="{{trigger.album_id}}"),
        Field("preferred_edition_id", "Preferred edition (id)", "text",
              help="Optional: an edition of the album's release (from the album's editions)."),
        MODE, PROFILE, ACQUISITION, AS_USER,
    )  # fmt: skip
    produces = (Produced("collection_id", "text", "Collection"), Produced("name", "text", "Name"))
    emits = ("collection.created", "collection.requirement_discovered")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = ctx.entity("album", config.get("album_id"))
        return f"Monitor the release {quote(found.get('title')) if found else 'of the album'}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.schemas.collections import ReleaseMonitorIn
        from sonara.services.collections import monitoring

        user = acting_person(ctx, config, "collections.use")
        album_id = _uuid(config.get("album_id"), "album")
        if ctx.entity("album", album_id) is None:
            raise StepError("not_found", "That album doesn't exist, or you can't see it.", retry=False)
        settings = _monitor_settings(config, ReleaseMonitorIn, defaults={})
        with service_errors():
            collection = monitoring.monitor_release(ctx.db, user, album_id, settings)
        return NodeResult(output={"collection_id": str(collection.id), "name": collection.name})


@node
class SetProfile(_PersonAction):
    type = "action.collection.set_profile"
    label = "Change monitoring profile"
    description = "Gives a collection or a monitored artist another profile (or none): its monitoring, exclusions " \
                  "and acquisition settings follow the profile where they aren't set on their own."  # fmt: skip
    icon = "sliders-horizontal"
    fields = (
        Field("what", "Of", "select", default="collection", expressions=False,
              options=(Option("collection", "A collection"), Option("artist", "A monitored artist"))),
        Field("collection_id", "Collection", "collection", required=True, default="{{trigger.collection_id}}",
              show_if={"field": "what", "equals": "collection"}),
        Field("artist_id", "Artist", "artist", required=True, default="{{trigger.artist_id}}",
              show_if={"field": "what", "equals": "artist"}),
        Field("profile_id", "Profile", "collection_profile", help="Empty: no profile."),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("profile_id", "text", "Profile"),)
    emits = ("collection.updated", "artist.monitoring_enabled")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        what = "the artist's monitoring" if config.get("what") == "artist" else \
            collection_name(ctx, config.get("collection_id"))  # fmt: skip
        return f"Change the profile of {what}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import monitoring, service

        user = acting_person(ctx, config, "collections.use")
        profile_id = _optional_uuid(config, "profile_id", "profile")
        with service_errors():
            if config.get("what") == "artist":
                monitoring.update_artist(ctx.db, user, _uuid(config.get("artist_id"), "artist"),
                                         {"profile_id": profile_id})  # fmt: skip
            else:
                collection, level = collection_of(ctx, config, user, "manage")
                service.update(ctx.db, user, collection, level, {"profile_id": profile_id})
        return NodeResult(output={"profile_id": str(profile_id) if profile_id else None})


# --- what's missing ------------------------------------------------------------------------------------------------


def _missing_item(row: MissingRecording) -> dict[str, Any]:
    return {"id": str(row.id), "missing_recording_id": str(row.id), "title": row.title, "artist": row.artist_name,
            "release": row.release_title, "status": row.status,
            "priority": row.priority_override if row.priority_override is not None else row.priority_score}  # fmt: skip


@node
class FindMissing(_Action):
    type = "action.collection.find_missing"
    label = "Find missing recordings"
    description = "Lists the recordings a collection needs that aren't in the library (one shared record per " \
                  "recording, however many collections want it), most important first. Nothing is downloaded."  # fmt: skip
    icon = "search-x"
    fields = (COLLECTION, LIMIT, AS_USER)
    produces = ITEMS_PRODUCES
    emits = ()

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"List the missing recordings of {collection_name(ctx, config.get('collection_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.models import CollectionRequirement
        from sonara.services.collections import missing

        user = acting(ctx, config, "collections.use")
        collection, _ = collection_of(ctx, config, user, "view")
        with service_errors():
            missing.for_collection(ctx.db, collection)
        wanted = select(CollectionRequirement.missing_recording_id).where(
            CollectionRequirement.collection_id == collection.id, CollectionRequirement.state == "eligible",
            CollectionRequirement.satisfaction == "missing")  # fmt: skip
        query = select(MissingRecording).where(MissingRecording.id.in_(wanted))
        from sonara.models.collections import MISSING_OPEN

        query = query.where(MissingRecording.status.in_(MISSING_OPEN))
        total = int(ctx.db.scalar(select(func.count()).select_from(query.subquery())) or 0)
        rows = ctx.db.scalars(query.order_by(MissingRecording.priority_score.desc(), MissingRecording.title)
                              .limit(_limit(config)))  # fmt: skip
        items = [_missing_item(r) for r in rows]
        return NodeResult(output={"items": items, "count": len(items), "total": total})


class _List(_Action):
    what = "owned"
    dry_run = "safe"  # read-only: test runs really list
    fields = (COLLECTION, LIMIT, AS_USER)
    produces = ITEMS_PRODUCES

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import flow as collections_flow

        user = acting(ctx, config, "collections.use")
        collection, _ = collection_of(ctx, config, user, "view")
        # the step's session applies the owner's content restrictions to this query
        items, total = collections_flow.collection_tracks(ctx.db, collection, self.what, limit=_limit(config))
        for item in items:
            item["id"] = item["track_id"]
        return NodeResult(output={"items": items, "count": len(items), "total": total})


@node
class ListRecordings(_List):
    type = "action.collection.recordings"
    label = "List collection recordings"
    description = "The library tracks that satisfy a collection's requirements (for a For Each step)."
    icon = "list-music"


@node
class FindMissingOriginals(_List):
    type = "action.collection.find_missing_originals"
    label = "Find missing originals"
    description = "The collection's recordings that are covers, remixes, nightcore or other versions whose original " \
                  "isn't in the library (follow with “Find the original recording” for each)."  # fmt: skip
    icon = "git-fork"
    what = "missing_originals"


@node
class FindMissingVideos(_List):
    type = "action.collection.find_missing_videos"
    label = "Find missing music videos"
    description = "The collection's recordings without a confirmed music video (follow with “Find music videos” for " \
                  "each; video downloads count against their own limits)."  # fmt: skip
    icon = "clapperboard"
    what = "missing_videos"


# --- acquisition ----------------------------------------------------------------------------------------------------

MISSING = Field("missing_recording_id", "Missing recording", "text", required=True,
                default="{{trigger.missing_recording_id}}", placeholder="{{item.id}}")  # fmt: skip


def _missing(ctx: RunContext, config: dict[str, Any], user: User | None) -> MissingRecording:
    from sonara.services.collections import flow as collections_flow

    found = collections_flow.visible_missing(ctx.db, user, _uuid(config.get("missing_recording_id"),
                                                                 "missing recording"))  # fmt: skip
    if found is None:
        raise StepError(
            "not_found", "That missing recording doesn't exist, or you can't see it.", retry=False
        )
    return found


def _refuse_demo(user: User | None) -> None:
    from sonara.services import demo

    with service_errors():
        demo.refuse(user, "acquisition")


@node
class AcquireMissing(_PersonAction):
    type = "action.collection.acquire"
    label = "Request authorized acquisition"
    description = "Requests a missing recording through the acquisition engine: a download from an authorized " \
                  "source when you may request downloads (after approval where the server asks for it), otherwise a " \
                  "wishlist entry. Collection limits, quotas and the workflow's daily acquisitions apply."  # fmt: skip
    icon = "download"
    fields = (MISSING, Field("collection_id", "For the collection", "collection", default="{{trigger.collection_id}}",
                             help="Optional: its acquisition mode and limits apply. Without one, the request is made "
                                  "as the person the workflow acts for."), AS_USER)  # fmt: skip
    produces = (Produced("status", "text", "Status"), Produced("job_id", "text", "Download"),
                Produced("message", "text", "What happened"), Produced("result", "object", "Result"))  # fmt: skip
    quota = "acquisition"
    lease_s = 900
    emits = (*DOWNLOAD_EVENTS, "collection.requirement_satisfied", "collection.quota_reached")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = ctx.entity("missing_recording", config.get("missing_recording_id"))
        return f"Request {quote(found.get('title')) if found else 'the missing recording'} from an authorized source"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import acquire

        user = acting_person(ctx, config, "collections.use")
        _refuse_demo(user)
        found = _missing(ctx, config, user)
        collection = None
        if config.get("collection_id") not in (None, ""):
            collection, _ = collection_of(ctx, config, user, "view")
        with service_errors():
            if collection is not None:
                result = acquire.request(ctx.db, user, found, automatic=True, collection=collection)
            elif found.status in ("ignored", "excluded"):  # only a person brings back what a person set aside
                result = {"id": str(found.id), "status": found.status, "message": "Ignored.", "outcome": "skipped",
                          "job_id": None}  # fmt: skip
            else:  # no collection to set a mode: the person's own permissions decide, as if they had asked
                result = acquire.request(ctx.db, user, found)
        return NodeResult(output={"status": result.get("status"), "job_id": result.get("job_id"),
                                  "message": result.get("message"), "result": result})  # fmt: skip


@node
class WishlistMissing(_PersonAction):
    type = "action.collection.wishlist"
    label = "Add requirement to wishlist"
    description = "Puts a missing recording on the wishlist of the person it acts for (followed until it arrives; " \
                  "the wishlist's own acquisition settings apply)."  # fmt: skip
    icon = "heart-plus"
    permission = "library.stream"
    fields = (MISSING, AS_USER)
    produces = (Produced("status", "text", "Status"), Produced("message", "text", "What happened"))
    emits = ("collection.requirement_satisfied",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        found = ctx.entity("missing_recording", config.get("missing_recording_id"))
        return f"Add {quote(found.get('title')) if found else 'the missing recording'} to the wishlist"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import missing

        user = acting_person(ctx, config, "library.stream")
        if not user.has_permission("collections.use"):
            raise StepError("permission_missing", "The person doesn't have the permission collections.use.",
                            retry=False)  # fmt: skip
        found = _missing(ctx, config, user)
        with service_errors():
            result = missing.act(ctx.db, user, found.id, "wishlist")
        return NodeResult(output={"status": result.get("status"), "message": result.get("message")})


@node
class PreviewCompletion(_JobAction):
    type = "action.collection.preview"
    label = "Preview collection completion"
    description = "Estimates what completing a collection would mean — what's missing, what's owned already, " \
                  "estimated storage, bandwidth and cost (estimates, not provider guarantees), limits — in the " \
                  "background. Use the job id with Complete selected collection."  # fmt: skip
    icon = "calculator"
    fields = (COLLECTION, Field("include_replication", "Include cloud replication", "boolean", default=True,
                                expressions=False), WAIT, WAIT_FOR, AS_USER)  # fmt: skip
    produces = JOB_PRODUCES

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Preview completing {collection_name(ctx, config.get('collection_id'))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import preview

        user = acting_person(ctx, config, "collections.use")
        collection, _ = collection_of(ctx, config, user, "manage")
        options = {
            "requirement_ids": None,
            "include_replication": bool(config.get("include_replication", True)),
        }
        with service_errors():
            job = preview.create(ctx.db, user, collection, options)
        return self.finish(ctx, config, _job_ref(job, "preview"))


@node
class CompleteCollection(_JobAction):
    type = "action.collection.complete"
    label = "Complete selected collection"
    description = "Requests a collection's missing recordings (or chosen requirements) through its acquisition mode: " \
                  "suggestions, wishlist entries, approval requests or authorized downloads. Above the server's " \
                  "confirmation thresholds it needs a preview job that was confirmed."  # fmt: skip
    icon = "circle-check-big"
    fields = (
        COLLECTION,
        Field("preview_job_id", "Preview job", "text", placeholder="{{nodes.preview.job_id}}",
              help="Optional: a preview someone confirmed (needed for large completions)."),
        Field("requirement_ids", "Only these requirements", "template",
              help="Optional: a requirement id or a list of them. Empty: everything missing."),
        WAIT, WAIT_FOR, AS_USER,
    )  # fmt: skip
    produces = JOB_PRODUCES
    quota = "acquisition"
    emits = (*DOWNLOAD_EVENTS, "collection.requirement_satisfied", "collection.quota_reached",
             "collection.review_required", "collection.completed")  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Request what {collection_name(ctx, config.get('collection_id'))} is missing"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import acquire

        user = acting_person(ctx, config, "collections.use")
        _refuse_demo(user)
        collection, _ = collection_of(ctx, config, user, "manage")
        requirement_ids = ids(config.get("requirement_ids"), limit=10_000, what="requirements") or None
        with service_errors():
            job = acquire.complete(ctx.db, user, collection,
                                   preview_job_id=_optional_uuid(config, "preview_job_id", "preview job id"),
                                   requirement_ids=requirement_ids)  # fmt: skip
        return self.finish(ctx, config, _job_ref(job, "complete"))


# --- storage ---------------------------------------------------------------------------------------------------------


def _location(ctx: RunContext, value: Any) -> Any:
    from sonara.services.flow.nodes.actions_storage import _location as location

    return location(ctx, value)


@node
class ReplicateCollection(_JobAction):
    type = "action.collection.replicate"
    label = "Request collection replication"
    description = "Copies a collection's owned recordings to a storage location with Sonara Storage (a replication " \
                  "job: estimated, verified, within quotas, budgets and transfer windows; files already there aren't " \
                  "copied again). Replicas never change what the collection owns."  # fmt: skip
    icon = "layers"
    permission = "storage.manage"
    fields = (
        COLLECTION,
        Field("location_id", "Storage location", "storage_location", required=True,
              help="Removed when the workflow is exported (it's this server's)."),
        Field("role", "Copy kind", "select", default="replica", expressions=False,
              options=(Option("replica", "Read replica"), Option("backup", "Backup only"),
                       Option("secondary", "Secondary copy"))),
        Field("media", "Files", "select", default="audio", expressions=False,
              options=(Option("audio", "Audio files"), Option("video", "Music videos"),
                       Option("both", "Audio files and music videos"))),
        Field("variants", "Streaming variants too", "boolean", default=False, expressions=False),
        Field("defer", "Start", "select", default="now", expressions=False,
              options=(Option("now", "When it's estimated"), Option("billing_period", "At the next billing period"))),
        WAIT, WAIT_FOR, AS_USER,
    )  # fmt: skip
    produces = (*JOB_PRODUCES, Produced("estimate", "object", "Estimate"))
    emits = ("storage.replication_completed", "collection.threshold_reached")

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return _Action.check(self, config, scope)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        from sonara.services.flow.nodes.actions_storage import _location_name

        return f"Replicate {collection_name(ctx, config.get('collection_id'))} to " \
               f"{_location_name(ctx, config.get('location_id'))}"  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import storage

        user = acting(ctx, config, "storage.manage")
        collection, _ = collection_of(ctx, config, user, "manage")
        location = _location(ctx, config.get("location_id"))
        options = {k: config.get(k) for k in ("role", "media", "variants", "defer")}
        with service_errors():
            job = storage.start_replication(ctx.db, user, collection, location_id=location.id, options=options,
                                            trigger="flow")  # fmt: skip
        ref = {"job_id": job["job_id"], "state": job["state"], "kind": "storage_replication"}
        return self.finish(ctx, config, ref, estimate=job.get("estimate"))


class _SystemStorage(_Action):
    permission = "storage.manage"
    scopes = ("system",)


@node
class PreferCollectionLocation(_SystemStorage):
    type = "action.collection.prefer_location"
    label = "Prefer a storage location for a collection"
    description = "Makes the copies of a collection's recordings on a storage location the ones streamed first (or " \
                  "stops preferring them). Recordings without a copy there are left as they are; network-aware " \
                  "routing and failover keep working as usual."  # fmt: skip
    icon = "arrow-left-right"
    fields = (COLLECTION, Field("location_id", "Storage location", "storage_location", required=True),
              Field("stop", "Stop preferring them instead", "boolean", default=False, expressions=False))  # fmt: skip
    produces = (
        Produced("changed", "number", "Copies changed"),
        Produced("without_copy", "number", "Without a copy"),
    )

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        from sonara.services.flow.nodes.actions_storage import _location_name

        verb = "Stop streaming" if config.get("stop") else "Stream"
        return f"{verb} {collection_name(ctx, config.get('collection_id'))} from " \
               f"{_location_name(ctx, config.get('location_id'))} first"  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import storage

        collection, _ = collection_of(ctx, config, None)
        location = _location(ctx, config.get("location_id"))
        with service_errors():
            result = storage.prefer_location(ctx.db, collection, location, stop=bool(config.get("stop")))
        return NodeResult(output=result)


@node
class CollectionVariants(_SystemStorage):
    type = "action.collection.generate_variants"
    label = "Generate streaming variants for a collection"
    description = "Queues streaming-optimized copies (for example Opus for remote playback) of a collection's " \
                  "recordings in a variant profile. The originals are never changed; both stay one recording."  # fmt: skip
    icon = "audio-lines"
    fields = (COLLECTION, Field("profile", "Profile", "text", required=True, expressions=False, placeholder="remote_opus_128",
                                help="The key of a streaming variant profile (Settings → Storage)."))  # fmt: skip
    produces = (
        Produced("queued", "number", "Variants queued"),
        Produced("recordings", "number", "Recordings"),
    )
    emits = ("storage.variant_generated",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Generate the {quote(config.get('profile') or '')} variant of " \
               f"{collection_name(ctx, config.get('collection_id'))}"  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections.storage import member_audio
        from sonara.services.storage import automation

        collection, _ = collection_of(ctx, config, None)
        with service_errors():
            request = automation.require_function("variants", "request", "Streaming variants")
            audio = list(ctx.db.scalars(member_audio(collection.id).limit(20_000)))
            queued = int(request(ctx.db, audio, str(config.get("profile") or "").strip(), origin="flow") or 0)
        return NodeResult(output={"queued": queued, "recordings": len(audio)})


# --- reports ---------------------------------------------------------------------------------------------------------


@node
class CollectionReport(_Action):
    type = "action.collection.report"
    label = "Generate collection report"
    description = "Sums up the last days of your collections (or one collection): releases discovered, collections " \
                  "completed, recordings acquired and failed, what's still missing and what's closest to complete. " \
                  "In system workflows without a person: every collection on the server."  # fmt: skip
    icon = "file-bar-chart"
    dry_run = "safe"  # read-only; test runs don't send the notification
    fields = (
        Field("collection_id", "Collection", "collection", help="Empty: all your collections."),
        Field("days", "Days", "number", default=7, min=1, max=366, expressions=False),
        Field("notify", "Send it", "select", default="none", expressions=False,
              options=(Option("none", "Don't notify"), Option("me", "As a notification"))),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("text", "text", "Summary"), Produced("collections", "number", "Collections"),
                Produced("missing", "number", "Missing recordings"),
                Produced("releases_discovered", "number", "Releases discovered"),
                Produced("completed", "number", "Collections completed"), Produced("acquired", "number", "Acquired"),
                Produced("failed", "number", "Failed downloads"), Produced("nearly_complete", "list", "Closest to complete"),
                Produced("sent", "number", "Notified"))  # fmt: skip

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.collections import flow as collections_flow

        user = acting(ctx, config, "collections.use")
        collection = None
        if config.get("collection_id") not in (None, ""):
            collection, _ = collection_of(ctx, config, user, "view")
        days = int(expr.to_number(config.get("days")) or 7)
        report = collections_flow.summary(ctx.db, user, days=days, collection=collection)
        sent = 0
        if config.get("notify") == "me" and not ctx.test:
            from sonara.services import notifications

            title = f"Collections: the last {days} days" if collection is None else f"“{collection.name}”: the last " \
                                                                                    f"{days} days"  # fmt: skip
            data = {"kind": "flow", "workflow_id": str(ctx.workflow.id), "execution_id": str(ctx.execution.id),
                    **({"collection_id": str(collection.id)} if collection is not None else {})}  # fmt: skip
            if user is not None:
                sent = 1 if notifications.notify(ctx.db, user.id, "collections", title, report["text"], data=data,
                                                 group_key=f"flow-collections-report:{ctx.workflow.id}",
                                                 instant=True) else 0  # fmt: skip
            else:
                sent = notifications.notify_permission(ctx.db, "collections.manage", "collections", title,
                                                       report["text"], data=data,
                                                       group_key=f"flow-collections-report:{ctx.workflow.id}",
                                                       instant=True)  # fmt: skip
        return NodeResult(output={**report, "sent": sent})


__all__ = ["acting", "acting_person", "collection_of"]
