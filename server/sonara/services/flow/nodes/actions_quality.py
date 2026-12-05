"""Sonara Quality actions (Phase 36, spec §52.34): analyse and verify audio, look for and ask for better assets,
decide on candidates and fallbacks, choose profiles and preferred assets, protect and restore replaced assets, and
report on quality.

Every action calls the Quality service its API route calls, with the same checks (``services/quality``); nothing here
judges quality itself. Rules on top of the routes':

* **Shared assets** (QD18): a recording's files, preferred asset, profile assignments, fallback decisions, upgrade
  candidates and backups belong to everyone, and personal workflows receive Quality's system events. Actions that
  change them need ``quality.manage`` and run in **system** workflows only. Actions that only ask for something
  (analysis, verification, an upgrade search or request, monitoring, a report) need ``quality.use`` and run anywhere.
* **Searches spend Quality's own budget** (QD17): "Search for an upgrade" fails with
  ``limit_reached:quality_searches`` when ``monitor.budget`` has no searches left today; Flow's
  ``daily_acquisitions`` only meters downloads.
* **Recursion** (QD15, QD16): jobs, watchlist entries and searches started by a step keep the step's origin, so what
  they cause later (``quality.upgrade_completed``, never ``track.imported``) stays inside Flow's chain and depth
  limits. Runs without an origin are bounded by Quality's own rules (the minimum improvement, rejected candidates,
  attempt caps), not by Flow.
* **Test runs simulate** every action; nothing is queued, searched, approved or restored.

Parts of Quality that aren't on the server yet make the step fail with ``not_supported`` and say which part.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sonara.models import QualityJob, User
from sonara.models.library import INTEGRITY_LEVELS
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, Wait, node
from sonara.services.flow.nodes._common import (
    AS_USER,
    TRACK,
    check_person,
    person,
    quote,
    service_errors,
    title,
)
from sonara.services.flow.nodes._common import track as track_of

if TYPE_CHECKING:
    from sonara.services.flow.nodes.base import DryRun, Scope
    from sonara.services.flow.runtime import RunContext

GROUP = "Quality"
MAX_WAIT_S = 86_400
CHECK_EVERY_S = 60
LEVELS = tuple(level for level in INTEGRITY_LEVELS if level != "metadata")
LEVEL_LABELS = {"container": "Container (fast: headers and structure)", "partial_decode": "Partial decode",
                "full_decode": "Full decode", "checksum": "Checksum (against the stored audio checksum)",
                "comprehensive": "Comprehensive (full decode and checksum)"}  # fmt: skip
DONE_STATES = {"completed", "ready"}
FAILED_STATES = {"failed", "cancelled"}

WAIT = Field("wait", "Wait until it finishes", "boolean", default=False, expressions=False,
             help="Off: continue at once with the job's id. On: this step waits for the job (without holding a "
                  "worker) and continues with its result.")  # fmt: skip
WAIT_FOR = Field("wait_timeout", "Give up waiting after", "duration", default=3600, min=60, max=MAX_WAIT_S,
                 expressions=False, show_if={"field": "wait", "equals": True})  # fmt: skip
CANDIDATE = Field("candidate_id", "Upgrade candidate", "text", required=True, default="{{trigger.candidate_id}}",
                  help="The trigger's candidate (quality.upgrade_available, quality.approval_required …).")  # fmt: skip
BACKUP = Field("backup_id", "Backup", "text", required=True, default="{{trigger.backup_id}}",
               help="The trigger's backup (quality.backup_created, quality.backup_expiring …).")  # fmt: skip
JOB_PRODUCES = (Produced("quality_job_id", "text", "Quality job id"), Produced("state", "text", "Job state"),
                Produced("kind", "text", "Job kind"), Produced("result", "object", "Result (when waited for)"))  # fmt: skip
# What an action can cause, for ``emits`` (Flow's loop warnings): a re-assessment of the recording (its files,
# analysis, integrity or profile changed), what a search finds, and what an upgrade Quality starts causes (a search, a
# watchlist entry or monitoring can start one where automatic upgrades are allowed)
ASSESSED = ("quality.profile_violation", "quality.target_achieved")
FOUND = ("quality.upgrade_available", "quality.fallback_available", "quality.approval_required")
UPGRADED = ("quality.upgrade_started", "quality.upgrade_completed", "quality.upgrade_failed",
            "quality.preferred_changed", "quality.backup_created", "quality.backup_failed",
            "quality.backup_quota_reached", *ASSESSED)  # fmt: skip


# --- helpers ------------------------------------------------------------------------------------------------------


@contextmanager
def errors() -> Iterator[None]:
    """Service errors as step errors; a Quality conflict's ``details.reason`` is the step's code
    (``accepted_permanently``, ``track_busy``, ``no_backup_location`` …)."""
    from sonara.services.quality.base import QualityConflict

    try:
        with service_errors():
            yield
    except StepError as exc:
        cause = exc.__cause__
        reason = (cause.details or {}).get("reason") if isinstance(cause, QualityConflict) else None
        if isinstance(cause, QualityConflict) and reason:
            raise StepError(str(reason), cause.message, retry=False) from cause
        raise


def acting(ctx: RunContext, config: dict[str, Any], permission: str) -> User | None:
    """The owner, the person a system workflow names in "For whom", or nobody (Sonara itself, in system workflows)."""
    if not ctx.is_system or config.get("as_user"):
        return person(ctx, config, permission=permission)
    return None


def acting_person(ctx: RunContext, config: dict[str, Any], permission: str) -> User:
    user = acting(ctx, config, permission)
    if user is None:
        raise StepError("config_invalid", "Choose the person this acts for (“For whom”).", retry=False)
    return user


def origin() -> dict[str, Any] | None:
    from sonara.services.collections.jobs import flow_origin

    return flow_origin()


def _job_out(job: QualityJob) -> dict[str, Any]:
    return {"quality_job_id": str(job.id), "state": job.state, "kind": job.kind}


def _candidate(ctx: RunContext, user: User | None, value: Any) -> Any:
    from sonara.models import QualityUpgradeCandidate
    from sonara.services.quality import candidates

    candidate_id = as_uuid(value)
    if candidate_id is None:
        raise StepError("config_invalid", "Give an upgrade candidate's id.", retry=False)
    if user is not None:
        with errors():
            return candidates.get(ctx.db, user, candidate_id)
    found = ctx.db.get(QualityUpgradeCandidate, candidate_id)
    if found is None:
        raise StepError("not_found", "That upgrade candidate doesn't exist any more.", retry=False)
    return found


def _backup(ctx: RunContext, user: User | None, value: Any) -> Any:
    from sonara.models import AudioBackup
    from sonara.services.quality import backups

    backup_id = as_uuid(value)
    if backup_id is None:
        raise StepError("config_invalid", "Give a backup's id.", retry=False)
    if user is not None:
        with errors():
            return backups.get(ctx.db, user, backup_id)
    found = ctx.db.get(AudioBackup, backup_id)
    if found is None:
        raise StepError("not_found", "That backup doesn't exist any more.", retry=False)
    return found


def _downloads(ctx: RunContext, candidate: Any) -> bool:
    """Whether approving ``candidate`` starts a download (a source's file, no upgrade of it on its way yet). Such an
    approval counts toward the workflow's downloads per day (``daily_acquisitions``, as ``quota = "acquisition"``
    does for the acquisition actions; rejections and files already here don't count): refused with
    ``limit_reached:daily_acquisitions`` when none are left today."""
    from sonara.services.flow import engine
    from sonara.services.quality import jobs
    from sonara.services.quality.base import track_key

    if candidate.source not in ("provider", "module") or jobs.active(ctx.db, track_key(candidate.track_id)):
        return False
    if not ctx.test and engine.quota_reached(ctx.db, ctx.workflow, ctx.settings, "acquisition", ctx.now):
        raise StepError("limit_reached:daily_acquisitions",
                        "The workflow reached its daily limit of acquisition actions.", retry=False)  # fmt: skip
    return True


class _Action(NodeType):
    category = "action"
    group = GROUP
    permission = "quality.use"
    idempotent = True  # jobs are deduplicated by their keys; rows are written in the step's transaction
    dry_run: DryRun = "simulated"
    icon = "gem"
    person_required = False  # the service needs a person (system workflows must name one in "For whom")

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        if self.person_required:
            return check_person(config, scope)
        if scope != "system" and config.get("as_user") not in (None, ""):
            return [("as_user", "Only system workflows choose a person: this workflow acts for its owner.")]
        return []


class _Shared(_Action):
    """Changes a shared asset or decision (QD18): ``quality.manage``, system workflows only."""

    permission = "quality.manage"
    scopes: tuple[Scope, ...] = ("system",)


class _JobAction(_Action):
    """Starts a quality job: returns its id at once, or waits for it with "Wait until it finishes"."""

    lease_s = 900

    def finish(self, ctx: RunContext, config: dict[str, Any], job: QualityJob, **extra: Any) -> NodeResult:
        ref = _job_out(job)
        if not config.get("wait"):
            return NodeResult(output={**ref, "result": None, **extra})
        timeout = int(float(config.get("wait_timeout") or 3600))
        deadline = ctx.now + timedelta(seconds=max(60, min(timeout, MAX_WAIT_S)))
        return self._check(ctx, {"job": ref, "extra": extra, "deadline": deadline.isoformat()})

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return self._check(ctx, data)

    def _check(self, ctx: RunContext, data: dict[str, Any]) -> NodeResult:
        ref = dict(data.get("job") or {})
        job_id = as_uuid(ref.get("quality_job_id"))
        job = ctx.db.get(QualityJob, job_id) if job_id else None
        if job is None:
            raise StepError("not_found", "The quality job is gone.", retry=False)
        if job.state in DONE_STATES:
            return NodeResult(output={**ref, "state": job.state, "result": dict(job.result or {}),
                                      **(data.get("extra") or {})})  # fmt: skip
        if job.state in FAILED_STATES:
            raise StepError("job_failed", f"The quality job ended {job.state}" + (f": {job.error}" if job.error else "."),
                            retry=False)  # fmt: skip
        deadline = expr.parse_date(data.get("deadline")) or ctx.now
        if ctx.now >= deadline:
            raise StepError(
                "timeout", f"The quality job was still {job.state} when the wait ended.", retry=False
            )
        return NodeResult(wait=Wait(min(ctx.now + timedelta(seconds=CHECK_EVERY_S), deadline), data))


# --- asking (quality.use, every scope) ----------------------------------------------------------------------------


@node
class AnalyzeQuality(_JobAction):
    type = "action.quality.analyze"
    label = "Analyze audio quality"
    description = "Queues Sonara Quality's technical analysis of a track's preferred file (or all of its files): " \
                  "measured codec facts, effective bit depth, loudness, peaks, spectrum and the authenticity " \
                  "verdict. Nothing is changed or deleted because of it."  # fmt: skip
    icon = "activity"
    fields = (TRACK, Field("all_files", "Every file of the track", "boolean", default=False, expressions=False,
                           help="Off: only the file that plays (the preferred present one)."), WAIT, WAIT_FOR,
              AS_USER)  # fmt: skip
    produces = JOB_PRODUCES
    emits = ("quality.analysis_completed", "quality.analysis_failed", "quality.suspected_transcode", *ASSESSED)  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Analyze the audio quality of {quote(title(ctx, config.get('track_id')))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sqlalchemy import select

        from sonara.models import AudioFile
        from sonara.services.quality import analysis

        user = acting(ctx, config, "quality.use")
        found = track_of(ctx, config.get("track_id"))
        if config.get("all_files"):
            files = list(ctx.db.scalars(select(AudioFile.id).where(AudioFile.track_id == found.id,
                                                                   AudioFile.status == "present")))  # fmt: skip
        else:
            files = [found.primary_audio_file_id] if found.primary_audio_file_id else []
        if not files:
            raise StepError("not_found", "The track has no present audio file to analyze.", retry=False)
        with errors():
            job = analysis.request(ctx.db, user, files, track_id=found.id, origin=origin())
        return self.finish(ctx, config, job, track_id=str(found.id))


@node
class VerifyQuality(_JobAction):
    type = "action.quality.verify"
    label = "Verify audio integrity (Quality)"
    description = "Queues an integrity check of a track's preferred file at the level you choose. A file that " \
                  "can't be read because its storage is unavailable is never reported as damaged."  # fmt: skip
    icon = "shield-check"
    fields = (TRACK, Field("level", "Depth", "select", default="full_decode", expressions=False,
                           options=tuple(Option(level, LEVEL_LABELS[level]) for level in LEVELS)),
              WAIT, WAIT_FOR, AS_USER)  # fmt: skip
    produces = JOB_PRODUCES
    emits = ("quality.integrity_failed", *ASSESSED)
    lease_s = 1800

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = super().check(config, scope)
        if config.get("level") not in (None, "", *LEVELS):
            problems.append(("level", "Choose a depth."))
        return problems

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        level = LEVEL_LABELS.get(str(config.get("level") or "full_decode"), "").split(" (")[0].lower()
        return f"Verify {quote(title(ctx, config.get('track_id')))} ({level})"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import integrity

        user = acting(ctx, config, "quality.use")
        found = track_of(ctx, config.get("track_id"))
        level = str(config.get("level") or "full_decode")
        if level not in LEVELS:
            raise StepError("config_invalid", "Choose a depth.", retry=False)
        if found.primary_audio_file_id is None:
            raise StepError("not_found", "The track has no audio file to verify.", retry=False)
        with errors():
            job = integrity.request(ctx.db, user, [found.primary_audio_file_id], level=level,  # type: ignore[arg-type]
                                    track_id=found.id, origin=origin())  # fmt: skip
        return self.finish(ctx, config, job, track_id=str(found.id), level=level)


@node
class SearchUpgrade(_JobAction):
    type = "action.quality.search_upgrade"
    label = "Search for a quality upgrade"
    description = "Looks for a better asset of a track among the authorized sources, the Inbox and the library. " \
                  "Each search spends Sonara Quality's own daily search budget (not the workflow's acquisitions); " \
                  "nothing is downloaded by searching."  # fmt: skip
    icon = "search"
    fields = (TRACK, WAIT, WAIT_FOR, AS_USER)
    produces = (*JOB_PRODUCES, Produced("searches_left", "number", "Searches left today"))
    emits = (*FOUND, *UPGRADED)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Search for a better asset of {quote(title(ctx, config.get('track_id')))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import candidates
        from sonara.services.quality import flow as quality_flow

        user = acting(ctx, config, "quality.use")
        found = track_of(ctx, config.get("track_id"))
        left = quality_flow.searches_left(ctx.db)
        if left is not None and left <= 0:
            raise StepError("limit_reached:quality_searches", "Sonara Quality's search budget for today is used up.",
                            retry=False)  # fmt: skip
        with errors():
            job = candidates.request_search(ctx.db, user, found.id, origin=origin())
        return self.finish(ctx, config, job, track_id=str(found.id),
                           searches_left=None if left is None else max(0, left - 1))  # fmt: skip


@node
class RequestUpgrade(_Action):
    type = "action.quality.request_upgrade"
    label = "Request a quality upgrade"
    description = "Puts a track on Sonara Quality's upgrade watchlist (the one queue of recordings it looks for " \
                  "better assets of). Without acquisition.request it stays a request a person can act on; " \
                  "automatic upgrades only happen where the server allows them, within the shared acquisition " \
                  "limits. Refused when someone accepted the current asset permanently."  # fmt: skip
    icon = "arrow-up-circle"
    fields = (TRACK, Field("profile_id", "Towards the profile", "quality_profile",
                           help="Optional: a quality profile to aim for (removed when the workflow is exported)."),
              AS_USER)  # fmt: skip
    produces = (Produced("watch_id", "text", "Watchlist entry"), Produced("status", "text", "Entry status"),
                Produced("request_only", "boolean", "Only a request (no downloads)"))  # fmt: skip
    emits = (*FOUND, *UPGRADED)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Request a better asset of {quote(title(ctx, config.get('track_id')))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import watch

        user = acting(ctx, config, "quality.use")
        found = track_of(ctx, config.get("track_id"))
        profile_id = as_uuid(config.get("profile_id")) if config.get("profile_id") not in (None, "") else None
        with errors():
            entry = watch.request(
                ctx.db, user, found.id, reason="flow", profile_id=profile_id, origin=origin()
            )
        return NodeResult(output={"watch_id": str(entry.id), "status": entry.status,
                                  "request_only": bool(entry.request_only), "track_id": str(found.id)})  # fmt: skip


@node
class SetQualityMonitoring(_Action):
    type = "action.quality.monitor"
    label = "Turn quality monitoring on or off"
    description = "Turns Sonara Quality's upgrade monitoring on or off for a track. Monitoring searches within " \
                  "Quality's own budget, with backoff, and only while monitoring is enabled on the server."  # fmt: skip
    icon = "radar"
    person_required = True
    fields = (TRACK, Field("enabled", "Monitoring", "boolean", default=True, expressions=False), AS_USER)
    produces = (Produced("track_id", "text", "Track"), Produced("monitoring", "text", "Monitoring"))
    emits = (*FOUND, *UPGRADED)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        verb = "Monitor" if config.get("enabled", True) else "Stop monitoring"
        return f"{verb} {quote(title(ctx, config.get('track_id')))} for quality upgrades"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import watch

        user = acting_person(ctx, config, "quality.use")
        found = track_of(ctx, config.get("track_id"))
        with errors():
            if config.get("enabled", True):
                watch.enable_monitoring(ctx.db, user, found.id, mode="manual", origin=origin())
                state = "manual"
            else:
                watch.disable_monitoring(ctx.db, user, found.id)
                state = "off"
        return NodeResult(output={"track_id": str(found.id), "monitoring": state})


@node
class QualityReport(_Action):
    type = "action.quality.report"
    label = "Generate quality report"
    description = "Summarizes quality over the last day, week or month from Sonara Quality's history: upgrades " \
                  "completed, fallbacks, analysis and integrity results, backups and what waits for review. With " \
                  "“Send it” the person it acts for (or, in system workflows, the quality managers) gets it as a " \
                  "notification."  # fmt: skip
    icon = "file-bar-chart"
    fields = (Field("period", "Period", "select", default="week", expressions=False,
                    options=(Option("day", "The last day"), Option("week", "The last week"),
                             Option("month", "The last 30 days"))),
              Field("send", "Send it", "boolean", default=False, expressions=False), AS_USER)  # fmt: skip
    produces = (Produced("report", "object", "Report"), Produced("sent", "number", "Notifications sent"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Summarize quality over the last {config.get('period') or 'week'}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import restrictions
        from sonara.services.quality import digest

        user = acting(ctx, config, "quality.use")
        period = str(config.get("period") or "week")
        if period not in digest.PERIODS:
            raise StepError("config_invalid", "Choose a period.", retry=False)
        # counted as the person it acts for sees the library (a system workflow acting as Sonara: the whole library)
        scope = restrictions.scoped(ctx.db, user) if user is not None else nullcontext()
        with errors():
            with scope:
                report = digest.report(ctx.db, period=period, now=ctx.now)
            sent = digest.send_report(ctx.db, report, user=user) if config.get("send") else 0
        return NodeResult(output={"report": report, "sent": sent})


# --- deciding on shared assets (quality.manage, system workflows) -------------------------------------------------


@node
class AssignQualityProfile(_Shared):
    type = "action.quality.assign_profile"
    label = "Set quality profile"
    description = "Assigns a quality profile to a track, album, artist, library folder or the whole server " \
                  "(a shared level, so it can drive replacements). Recordings are re-assessed afterwards."  # fmt: skip
    icon = "sliders-horizontal"
    person_required = True
    fields = (
        Field("profile_id", "Quality profile", "quality_profile", required=True,
              help="Removed when the workflow is exported."),
        Field("target", "For", "select", default="track", expressions=False,
              options=(Option("track", "A track"), Option("album", "An album"), Option("artist", "An artist"),
                       Option("library_root", "A library folder"), Option("server", "The whole server"))),
        Field("track_id", "Track", "track", default="{{trigger.track.id}}", show_if={"field": "target", "equals": "track"}),
        Field("album_id", "Album", "album", default="{{trigger.track.album_id}}",
              show_if={"field": "target", "equals": "album"}),
        Field("artist_id", "Artist", "artist", show_if={"field": "target", "equals": "artist"}),
        Field("library_root_id", "Library folder", "library_root", show_if={"field": "target", "equals": "library_root"}),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("assignment_id", "text", "Assignment"), Produced("target", "text", "Target"))
    emits = ASSESSED

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Set the quality profile of the {str(config.get('target') or 'track').replace('_', ' ')}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import assign

        user = acting_person(ctx, config, "quality.manage")
        profile_id = as_uuid(config.get("profile_id"))
        if profile_id is None:
            raise StepError("config_invalid", "Choose a quality profile.", retry=False)
        target = str(config.get("target") or "track")
        if target not in ("track", "album", "artist", "library_root", "server"):
            raise StepError("config_invalid", "Choose what the profile is for.", retry=False)
        target_id = None
        if target == "track":
            target_id = track_of(ctx, config.get("track_id")).id
        elif target != "server":
            target_id = as_uuid(config.get(f"{target}_id"))
            if target_id is None:
                raise StepError("config_invalid", f"Choose the {target.replace('_', ' ')}.", retry=False)
        with errors():
            assignment = assign.assign(ctx.db, user, profile_id, target, target_id)
        return NodeResult(output={"assignment_id": str(assignment.id) if assignment else None, "target": target,
                                  "target_id": str(target_id) if target_id else None})  # fmt: skip


@node
class AcceptFallback(_Shared):
    type = "action.quality.accept_fallback"
    label = "Accept quality fallback"
    description = "Accepts a track's lower-quality asset: permanently (Sonara stops looking for better and refuses " \
                  "new upgrade requests) or as a temporary fallback that monitoring keeps improving."  # fmt: skip
    icon = "check-circle"
    person_required = True
    fields = (TRACK, Field("permanent", "Permanently", "boolean", default=False, expressions=False,
                           help="Off: keep it as a temporary fallback while monitoring continues."), AS_USER)  # fmt: skip
    produces = (Produced("track_id", "text", "Track"), Produced("permanent", "boolean", "Permanently"))
    emits = ("quality.fallback_accepted",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        how = "permanently" if config.get("permanent") else "as a temporary fallback"
        return f"Accept the current asset of {quote(title(ctx, config.get('track_id')))} {how}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import status

        user = acting_person(ctx, config, "quality.manage")
        found = track_of(ctx, config.get("track_id"))
        with errors():
            if config.get("permanent"):
                status.accept_permanently(ctx.db, user, found.id, accepted=True)
            else:
                status.approve_temporary(ctx.db, user, found.id)
        return NodeResult(output={"track_id": str(found.id), "permanent": bool(config.get("permanent"))})


@node
class DecideCandidate(_Shared):
    type = "action.quality.decide_candidate"
    label = "Approve or reject an upgrade candidate"
    description = "Approves a candidate (Sonara verifies the file, checks it is the same recording and mastering, " \
                  "backs up the current asset and only then replaces it) or rejects it (permanently: never offered " \
                  "again). Cross-mastering replacements are never automatic: they wait for a person. Approving a " \
                  "candidate that downloads counts toward the workflow's downloads per day, and the download is " \
                  "automatic: only from authorized sources, within the shared automatic acquisition limits."  # fmt: skip
    icon = "git-pull-request"
    person_required = True
    fields = (
        CANDIDATE,
        Field("decision", "Decision", "select", default="approve", expressions=False,
              options=(Option("approve", "Approve"), Option("reject", "Reject"))),
        Field("permanently", "Never offer it again", "boolean", default=False, expressions=False,
              show_if={"field": "decision", "equals": "reject"}),
        Field("reason", "Reason", "template", show_if={"field": "decision", "equals": "reject"}),
        AS_USER,
    )  # fmt: skip
    produces = (Produced("candidate_id", "text", "Candidate"), Produced("decision", "text", "Decision"),
                Produced("quality_job_id", "text", "Upgrade job (approved)"))  # fmt: skip
    emits = (*UPGRADED, "quality.approval_required")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"{'Approve' if config.get('decision', 'approve') == 'approve' else 'Reject'} the upgrade candidate"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import candidates

        user = acting_person(ctx, config, "quality.manage")
        candidate = _candidate(ctx, user, config.get("candidate_id"))
        track_of(ctx, candidate.track_id)
        decision = str(config.get("decision") or "approve")
        job_id = None
        with errors():
            if decision == "approve":
                downloads = _downloads(ctx, candidate)
                job = candidates.approve(ctx.db, user, candidate)
                job_id = str(job.id)
                if downloads:  # counted once the step completes, like the acquisition actions
                    ctx.step.quota = "acquisition"
                    ctx.db.flush()
            elif decision == "reject":
                candidates.reject(ctx.db, user, candidate, permanently=bool(config.get("permanently")),
                                  reason=expr.to_text(config.get("reason")).strip()[:500] or None)  # fmt: skip
            else:
                raise StepError("config_invalid", "Choose approve or reject.", retry=False)
        return NodeResult(
            output={"candidate_id": str(candidate.id), "decision": decision, "quality_job_id": job_id}
        )


@node
class SetPreferredAsset(_Shared):
    type = "action.quality.set_preferred"
    label = "Set preferred audio file"
    description = "Chooses which of a track's present files plays (or clears the choice so Sonara ranks them " \
                  "again). Never deletes or moves a file."  # fmt: skip
    icon = "star"
    person_required = True
    fields = (TRACK, Field("audio_file_id", "Audio file", "text",
                           help="One of the track's present files; empty: let Sonara choose again."), AS_USER)  # fmt: skip
    produces = (Produced("track_id", "text", "Track"), Produced("audio_file_id", "text", "Preferred file"))
    emits = ("quality.preferred_changed", *ASSESSED)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Change the preferred file of {quote(title(ctx, config.get('track_id')))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import assets

        user = acting_person(ctx, config, "quality.manage")
        found = track_of(ctx, config.get("track_id"))
        audio_id = (
            as_uuid(config.get("audio_file_id")) if config.get("audio_file_id") not in (None, "") else None
        )
        with errors():
            changed = assets.set_preferred(ctx.db, user, found.id, audio_id)
        preferred = changed.preferred_audio_file_id
        return NodeResult(
            output={"track_id": str(found.id), "audio_file_id": str(preferred) if preferred else None}
        )


@node
class BackupAsset(_JobAction, _Shared):
    type = "action.quality.backup"
    label = "Back up audio file"
    description = "Queues a protected, checksum-verified copy of a track's preferred file where Sonara Storage " \
                  "routes audio backups; a worker copies and verifies it. Fails at once when no backup location " \
                  "is set up; while the location is full, can't be reached or the transfer budget is reached, the " \
                  "backup waits."  # fmt: skip
    icon = "archive"
    fields = (TRACK, WAIT, WAIT_FOR, AS_USER)
    produces = (*JOB_PRODUCES, Produced("backup_id", "text", "Backup (when waited for)"))
    emits = ("quality.backup_created", "quality.backup_failed", "quality.backup_quota_reached")

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Back up the file of {quote(title(ctx, config.get('track_id')))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.models import AudioFile
        from sonara.services.quality import backups

        user = acting(ctx, config, "quality.manage")
        found = track_of(ctx, config.get("track_id"))
        audio = ctx.db.get(AudioFile, found.primary_audio_file_id) if found.primary_audio_file_id else None
        if audio is None or audio.status != "present":
            raise StepError("not_found", "The track has no present audio file to back up.", retry=False)
        with errors():
            job = backups.request_backup(ctx.db, user, audio, origin=origin())
        return self.finish(ctx, config, job, track_id=str(found.id), backup_id=None)

    def _check(self, ctx: RunContext, data: dict[str, Any]) -> NodeResult:
        result = super()._check(ctx, data)
        if result.wait is None and isinstance(result.output, dict):
            result.output["backup_id"] = (result.output.get("result") or {}).get("backup_id")
        return result


@node
class VerifyBackup(_Shared):
    type = "action.quality.verify_backup"
    label = "Verify audio backup"
    description = "Queues a checksum verification of a backup of a replaced asset."
    icon = "shield-check"
    person_required = True
    fields = (BACKUP, AS_USER)
    produces = (Produced("quality_job_id", "text", "Quality job id"), Produced("state", "text", "Job state"))
    emits = ("quality.backup_failed",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Verify the audio backup"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import backups

        user = acting_person(ctx, config, "quality.manage")
        backup = _backup(ctx, user, config.get("backup_id"))
        with errors():
            job = backups.request_verify(ctx.db, user, backup)
        return NodeResult(
            output={"quality_job_id": str(job.id), "state": job.state, "backup_id": str(backup.id)}
        )


@node
class RestoreAsset(_JobAction, _Shared):
    type = "action.quality.restore"
    label = "Restore previous audio file"
    description = "Brings a track's previous asset back from its verified backup and makes it preferred again " \
                  "(after verifying the copy). The current file stays, unless you choose to retire it (retired " \
                  "files are kept, never deleted). With “Wait until it finishes”, a restore that fails fails the " \
                  "step."  # fmt: skip
    icon = "history"
    fields = (TRACK, Field("backup_id", "Backup", "text", default="{{trigger.backup_id}}",
                           help="Empty: the track's most recent verified backup."),
              Field("retire_current", "Retire the current file", "boolean", default=False, expressions=False),
              WAIT, WAIT_FOR, AS_USER)  # fmt: skip
    produces = JOB_PRODUCES
    emits = ("quality.rollback_completed", "quality.preferred_changed", "quality.backup_created",
             "quality.backup_failed", "quality.backup_quota_reached", *ASSESSED)  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Restore the previous file of {quote(title(ctx, config.get('track_id')))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.quality import rollback

        user = acting(ctx, config, "quality.manage")
        found = track_of(ctx, config.get("track_id"))
        backup_id = as_uuid(config.get("backup_id")) if config.get("backup_id") not in (None, "") else None
        with errors():
            job = rollback.start(ctx.db, user, track_id=found.id, backup_id=backup_id,
                                 retire_current=bool(config.get("retire_current")), origin=origin())  # fmt: skip
        return self.finish(ctx, config, job, track_id=str(found.id))


__all__ = ["GROUP", "LEVELS"]
