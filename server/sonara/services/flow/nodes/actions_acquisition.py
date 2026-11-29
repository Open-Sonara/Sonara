"""Acquisition actions: queue an authorized acquisition, ask for its approval, retry, cancel, pause and resume the
queue, synchronize a subscription now and change a download's priority.

Rules (enforced here and in ``services/acquisition.py``, never only in the editor):

* A workflow isn't a person asking. Every download a workflow requests or re-queues is **automatic**
  (``acquisition.request(automatic=True)`` / ``retry(automatic=True)``): the authorized sources always apply, even
  when the workflow's owner is an administrator who may skip them for their own requests.
* Nodes that create or re-queue a download declare ``quota = "acquisition"``, so the engine enforces the
  workflow's ``daily_acquisitions``. Every existing rule still applies on top: acquisition on/off and paused, the
  approval policy, durations and sizes, free space, and for wishlist entries the storage quota of automatic
  discovery acquisitions. Demo guests can't acquire.
* Personal and shared workflows request as their owner; system workflows request as the system, or for the
  person chosen in ``as_user``.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sonara.models import DownloadJob, ExternalRecording, User
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes._common import AS_USER, person, quote, service_errors

if TYPE_CHECKING:
    from sonara.services.flow.runtime import RunContext

MODES = (
    Option("url", "A link (YouTube video, SoundCloud track …)"),
    Option("search", "Search authorized sources for a recording"),
    Option("wishlist", "A wishlist entry"),
)
MEDIA = (Option("audio", "Audio"), Option("video", "Music video"))
JOB = Field("job_id", "Download", "text", required=True, default="{{trigger.job_id}}",
            placeholder="{{nodes.queue.job_id}}")  # fmt: skip
JOB_PRODUCES = (Produced("job_id", "text", "Download"), Produced("state", "text", "Its state"),
                Produced("title", "text", "Title"))  # fmt: skip
# what a requested download can cause: the request, its approval, the worker starting it, failing or finishing, and
# the import of what it brought (with a new album or artist)
DOWNLOAD_EVENTS = ("download.requested", "acquisition.approval_requested", "download.started", "download.failed",
                   "download.completed", "track.imported", "album.added", "artist.added")  # fmt: skip


def _optional_person(config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
    if scope != "system" and config.get("as_user") not in (None, ""):
        return [("as_user", "Only system workflows choose a person: this workflow acts for its owner.")]
    return []


def requester(ctx: RunContext, config: dict[str, Any], permission: str) -> User | None:
    """Who asks: the owner, the person chosen in a system workflow, or nobody (the system). Demo guests can't."""
    from sonara.services import demo

    user = person(ctx, config, permission=permission) if not ctx.is_system or config.get("as_user") else None
    with service_errors():
        demo.refuse(user, "acquisition")
    return user


def job_of(ctx: RunContext, config: dict[str, Any]) -> DownloadJob:
    job_id = as_uuid(config.get("job_id"))
    if job_id is None:
        raise StepError("config_invalid", "Choose a download (its job id).", retry=False)
    job = ctx.db.get(DownloadJob, job_id)
    if job is None:
        raise StepError("not_found", "That download doesn't exist (any more).", retry=False)
    return job


def job_output(job: DownloadJob, **extra: Any) -> dict[str, Any]:
    return {"job_id": str(job.id), "state": job.state, "title": job.title, "url": job.source_url,
            "priority": job.priority, **extra}  # fmt: skip


def _label(job: DownloadJob) -> str:
    return quote(job.title or job.source_url)


def request_fields(modes: tuple[Option, ...]) -> tuple[Field, ...]:
    url, search, wish = ({"field": "mode", "equals": m} for m in ("url", "search", "wishlist"))
    out = [
        Field("mode", "What", "select", default="url", options=modes, expressions=False),
        Field("url", "Link", "template", required=True, show_if=url, placeholder="{{nodes.videos.items[0].url}}"),
        Field("media", "Get", "select", default="audio", options=MEDIA, expressions=False, show_if=url),
        Field("recording_id", "Recording (from discovery)", "text", show_if=search,
              placeholder="{{item.recording_id}}", help="Or give a title and an artist."),
        Field("title", "Title", "template", show_if=search, placeholder="{{nodes.original.title}}"),
        Field("artist", "Artist", "template", show_if=search, placeholder="{{nodes.original.artist}}"),
    ]  # fmt: skip
    if any(m.value == "wishlist" for m in modes):
        out.append(Field("wishlist_item_id", "Wishlist entry", "text", required=True, show_if=wish,
                         placeholder="{{nodes.wish.item_id}}"))  # fmt: skip
    out += [
        Field(
            "playlist_id",
            "Then add it to playlist",
            "playlist",
            show_if=url,
            help="A playlist the requester may add to; it receives the track once it's in the library.",
        ),
        Field(
            "priority",
            "Priority",
            "number",
            default=0,
            min=-10,
            max=10,
            help="Higher downloads first (-10 to 10).",
        ),
        AS_USER,
    ]
    return tuple(out)


# --- requests ------------------------------------------------------------------------------------------------------


class _Request(NodeType):
    category = "action"
    group = "Acquisition"
    icon = "download"
    permission = "acquisition.request"
    quota = "acquisition"
    idempotent = True  # the job is written in the step's transaction; requests for the same source are merged
    emits = DOWNLOAD_EVENTS
    lease_s = 900
    force_approval = False
    fields = request_fields(MODES)
    produces = (*JOB_PRODUCES, Produced("created", "boolean", "Newly requested"),
                Produced("url", "text", "Source link"), Produced("wishlist_item_id", "text", "Wishlist entry"))  # fmt: skip

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = _optional_person(config, scope)
        mode = config.get("mode") or "url"
        if (
            mode == "search"
            and not config.get("recording_id")
            and not (config.get("title") and config.get("artist"))
        ):
            problems.append(("recording_id", "Give a recording id, or a title and an artist."))
        if mode == "wishlist" and scope == "system" and not config.get("as_user"):
            problems.append(("as_user", "A wishlist belongs to someone: choose the person."))
        return problems

    def _wanted(
        self, ctx: RunContext, config: dict[str, Any]
    ) -> tuple[str, list[str], str | None, int | None]:
        recording_id = as_uuid(config.get("recording_id"))
        if config.get("recording_id") not in (None, "") and recording_id is None:
            raise StepError("config_invalid", "The recording id isn't valid.", retry=False)
        if recording_id is not None:
            rec = ctx.db.get(ExternalRecording, recording_id)
            if rec is None:
                raise StepError("not_found", "That recording isn't known (it comes from discovery results).",
                                retry=False)  # fmt: skip
            return rec.title, list(rec.artists or []), rec.album, rec.duration_ms
        name = expr.to_text(config.get("title")).strip()
        artist = expr.to_text(config.get("artist")).strip()
        if not name or not artist:
            raise StepError("config_invalid", "Give a recording id, or a title and an artist.", retry=False)
        return name, [artist], None, None

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        verb = "Ask for approval to acquire" if self.force_approval else "Request"
        mode = config.get("mode") or "url"
        if mode == "wishlist":
            return f"{verb} the wishlist entry from an authorized source"
        if mode == "search":
            name, artists, _, _ = self._wanted(ctx, config)
            return f"{verb} {quote(name)} by {', '.join(artists)} from the best authorized source"
        kind = "the music video" if config.get("media") == "video" else ""
        return f"{verb} {kind + ' at ' if kind else ''}{quote(config.get('url'), 120)} from its authorized source"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import acquisition

        user = requester(ctx, config, self.permission or "acquisition.request")
        mode = config.get("mode") or "url"
        priority = int(expr.to_number(config.get("priority")) or 0)
        if mode == "wishlist":
            return self._wishlist(ctx, config, user, priority)
        title_hint = artist_hint = None
        media = "audio"
        if mode == "search":
            url, title_hint, artist_hint = self._search(ctx, config)
        else:
            url = expr.to_text(config.get("url")).strip()
            media = "video" if config.get("media") == "video" else "audio"
            if not url:
                raise StepError("config_invalid", "Give a link to acquire.", retry=False)
        playlist_id = self._playlist(ctx, config, user) if mode == "url" else None
        with service_errors():
            result = acquisition.request(ctx.db, user, url, target_playlist_id=playlist_id, priority=priority,
                                         title_hint=title_hint, artist_hint=artist_hint, media=media,
                                         force_approval=self.force_approval, automatic=True)  # fmt: skip
        return NodeResult(output=job_output(result.job, created=result.created, wishlist_item_id=None))

    def _search(self, ctx: RunContext, config: dict[str, Any]) -> tuple[str, str, str | None]:
        from sonara.services.external_discovery import finding

        name, artists, album, duration = self._wanted(ctx, config)
        with service_errors():
            found, problems = finding.find(ctx.db, title=name, artists=artists, album=album, duration_ms=duration,
                                           any_source=False)  # fmt: skip
            best = finding.best_authorized(found)
        if best is None:
            detail = f" ({'; '.join(problems)})" if problems else ""
            raise StepError(
                "no_authorized_source", f"No authorized source has {quote(name)}{detail}.", retry=False
            )
        return str(best["url"]), name, artists[0] if artists else None

    def _playlist(self, ctx: RunContext, config: dict[str, Any], user: User | None) -> uuid.UUID | None:
        """The target playlist must be one the requester may add to (system workflows: the chosen person)."""
        from sonara.services import playlists

        playlist_id = as_uuid(config.get("playlist_id"))
        if config.get("playlist_id") in (None, ""):
            return None
        if playlist_id is None or user is None:
            raise StepError(
                "config_invalid", "A target playlist needs a valid playlist and a person.", retry=False
            )
        with service_errors():
            playlists.get_for_entries(ctx.db, playlist_id, user, "add")
        return playlist_id

    def _wishlist(
        self, ctx: RunContext, config: dict[str, Any], user: User | None, priority: int
    ) -> NodeResult:
        from sonara.services import acquisition
        from sonara.services.external_discovery import wishlist

        if user is None:
            raise StepError(
                "config_invalid", "A wishlist belongs to someone: choose the person.", retry=False
            )
        item_id = as_uuid(config.get("wishlist_item_id"))
        if item_id is None:
            raise StepError("config_invalid", "Choose a wishlist entry.", retry=False)
        with service_errors():
            item = wishlist.acquire(ctx.db, user, wishlist.get(ctx.db, user, item_id), automatic=True,
                                    strict_sources=True)  # fmt: skip
            job = ctx.db.get(DownloadJob, item.download_job_id) if item.download_job_id else None
            if job is None:
                raise StepError("no_authorized_source", item.message or "No authorized source was found.",
                                retry=False)  # fmt: skip
            if priority:
                acquisition.set_priority(ctx.db, job, priority)
        return NodeResult(output=job_output(job, created=True, wishlist_item_id=str(item.id)))


@node
class QueueAcquisition(_Request):
    type = "action.acquisition.queue"
    label = "Queue authorized acquisition"
    description = "Requests a download from an authorized source: a link, the best authorized source for a " \
                  "recording, or a wishlist entry. Never skips the authorized sources, whoever owns the " \
                  "workflow; the approval policy, limits and the workflow's daily acquisitions apply."  # fmt: skip


@node
class RequestAcquisitionApproval(_Request):
    type = "action.acquisition.request_approval"
    label = "Request acquisition approval"
    description = "Like Queue authorized acquisition, but the download always waits for someone with " \
                  "acquisition.approve to approve it (they're notified)."  # fmt: skip
    icon = "shield-question"
    force_approval = True
    fields = request_fields(MODES[:2])


# --- the queue -----------------------------------------------------------------------------------------------------


@node
class RetryAcquisition(NodeType):
    type = "action.acquisition.retry"
    category = "action"
    group = "Acquisition"
    label = "Retry failed acquisition"
    description = "Queues a failed or cancelled download again. From then on it never skips the authorized " \
                  "sources, whoever requested it first."  # fmt: skip
    icon = "rotate-ccw"
    fields = (JOB,)
    produces = JOB_PRODUCES
    permission = "acquisition.request"
    quota = "acquisition"
    idempotent = True
    emits = DOWNLOAD_EVENTS

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Retry the download {_label(job_of(ctx, config))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import acquisition

        requester(ctx, {}, "acquisition.request")
        job = job_of(ctx, config)
        with service_errors():
            acquisition.retry(ctx.db, job, automatic=True)
        return NodeResult(output=job_output(job))


@node
class CancelAcquisition(NodeType):
    type = "action.acquisition.cancel"
    category = "action"
    group = "Acquisition"
    label = "Cancel acquisition"
    description = "Cancels a queued, waiting or running download (it can be retried; nothing is deleted)."
    icon = "x-circle"
    fields = (JOB,)
    produces = (*JOB_PRODUCES, Produced("cancelled", "boolean", "Was cancelled now"))
    permission = "acquisition.request"
    idempotent = True

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Cancel the download {_label(job_of(ctx, config))}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.models.acquisition import ACTIVE_JOB_STATES
        from sonara.services import acquisition

        job = job_of(ctx, config)
        active = job.state in ACTIVE_JOB_STATES
        with service_errors():
            acquisition.cancel(ctx.db, job)
        return NodeResult(output=job_output(job, cancelled=active))


@node
class ChangeAcquisitionPriority(NodeType):
    type = "action.acquisition.set_priority"
    category = "action"
    group = "Acquisition"
    label = "Change job priority"
    description = "Moves a download up or down the queue: higher priorities start first (-10 to 10)."
    icon = "arrow-up-down"
    fields = (JOB, Field("priority", "Priority", "number", required=True, default=5, min=-10, max=10))
    produces = JOB_PRODUCES
    permission = "acquisition.request"
    idempotent = True

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Set the priority of {_label(job_of(ctx, config))} to {int(expr.to_number(config.get('priority')) or 0)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import acquisition

        job = job_of(ctx, config)
        with service_errors():
            acquisition.set_priority(ctx.db, job, int(expr.to_number(config.get("priority")) or 0))
        return NodeResult(output=job_output(job))


class _Pause(NodeType):
    category = "action"
    group = "Acquisition"
    permission = "acquisition.manage"
    scopes = ("system",)
    idempotent = True
    paused = True
    produces = (Produced("paused", "boolean", "Paused"), Produced("changed", "boolean", "Changed now"))

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Pause the acquisition queue" if self.paused else "Resume the acquisition queue"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import acquisition

        before = acquisition.settings(ctx.db).paused
        with service_errors():
            acquisition.set_paused(ctx.db, None, self.paused)
        return NodeResult(output={"paused": self.paused, "changed": before != self.paused})


@node
class PauseAcquisitionQueue(_Pause):
    type = "action.acquisition.pause_queue"
    label = "Pause acquisition queue"
    description = "Stops starting downloads (running ones finish) until the queue is resumed, as the Downloads " \
                  "page's Pause does. For example when free disk space runs low."  # fmt: skip
    icon = "pause-circle"


@node
class ResumeAcquisitionQueue(_Pause):
    type = "action.acquisition.resume_queue"
    label = "Resume acquisition queue"
    description = "Starts downloading again after a pause; queued downloads are sent to the workers."
    icon = "play-circle"
    paused = False


# --- subscriptions -------------------------------------------------------------------------------------------------


@node
class SyncSubscription(NodeType):
    type = "action.acquisition.sync_subscription"
    category = "action"
    group = "Acquisition"
    label = "Synchronize external playlist"
    description = "Synchronizes a playlist subscription now, as its Sync now button does (in the background; " \
                  "the subscription's own settings decide what it acquires). Its Playlist synchronization " \
                  "completed event follows."  # fmt: skip
    icon = "refresh-cw"
    fields = (
        Field(
            "subscription_id",
            "Subscription",
            "subscription",
            required=True,
            help="One of the subscriptions under Imports → Subscriptions. In a system workflow it must belong to the "
            "person chosen in “For whom”: your own subscriptions are listed, another person's can be given as a value "
            "from the workflow (its id).",
        ),
        AS_USER,
    )
    produces = (Produced("run_id", "text", "Synchronization run"), Produced("created", "boolean", "Started now"),
                Produced("state", "text", "Its state"), Produced("name", "text", "Subscription"))  # fmt: skip
    permission = "imports.create"
    idempotent = True  # the run is written in the step's transaction (an active run is reused)
    emits = ("playlist.sync_completed", "playlist.updated", "subscription.entry_added", "download.requested")

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        from sonara.services.flow.nodes._common import check_person

        return check_person(config, scope)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return "Synchronize the playlist subscription now"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import demo, subscriptions

        user = person(ctx, config, permission=self.permission)
        sub_id = as_uuid(config.get("subscription_id"))
        if sub_id is None:
            raise StepError("config_invalid", "Choose a subscription.", retry=False)
        with service_errors():
            demo.refuse(user, "outbound")
            sub = subscriptions.get(ctx.db, user, sub_id)
            run, created = subscriptions.request_sync(ctx.db, sub, trigger="manual")
        return NodeResult(
            output={"run_id": str(run.id), "created": created, "state": run.state, "name": sub.name}
        )
