"""Notification actions: Discord and generic webhooks (through the stored webhooks), administrator alerts and
manual review requests. In-app notifications are ``action.notify.in_app`` (``actions.py``).

* Webhooks are referenced by id, never by address. Personal and shared workflows use their owner's webhooks;
  system workflows use webhooks that belong to someone holding ``flow.manage``. A message is sent right away
  through :func:`sonara.services.webhooks.send` (its outbound-address checks, signing and Discord formatting),
  so a failure can follow the node's ``error`` port. The message is shaped like a notification of the ``flow``
  category, but no notification row is created. The webhook's category filter doesn't apply: the workflow chose
  it. A delivery's result is recorded on the webhook as usual (five failures in a row turn it off and tell its
  owner).
* Email: Sonara has no email sending, so there is no email action (a module can provide one).
* Alerts and review requests are in-app notifications (category ``flow``). Repeated ones merge into one unread
  entry with a count (per workflow, or per track for reviews), so a workflow can't flood people.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sonara.core.timeutil import utcnow
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes._common import quote, service_errors, title, track

if TYPE_CHECKING:
    from sonara.models import Webhook
    from sonara.services.flow.runtime import RunContext


def _texts(config: dict[str, Any], *, title_key: str = "title", body_key: str = "body") -> tuple[str, str]:
    heading = expr.to_text(config.get(title_key)).strip()[:200]
    if not heading:
        raise StepError("config_invalid", "The message needs a title.", retry=False)
    return heading, expr.to_text(config.get(body_key)).strip()[:2000]


def _payload(ctx: RunContext, heading: str, body: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """A message in the shape of :func:`sonara.services.notifications.out` (category ``flow``)."""
    now = utcnow().isoformat()
    extra = {str(k)[:100]: expr.to_json(v) for k, v in (data or {}).items()}
    return {"id": str(uuid.uuid4()), "category": "flow", "title": heading, "body": body,
            "data": {**extra, "kind": "flow", "workflow_id": str(ctx.workflow.id),
                     "execution_id": str(ctx.execution.id)},
            "count": 1, "read": False, "created_at": now, "updated_at": now}  # fmt: skip


class _WebhookAction(NodeType):
    """Shared by the Discord and generic webhook actions."""

    category = "action"
    group = "Notifications"
    kind = "generic"
    idempotent = False  # an HTTP request: after a crash it fails as interrupted instead of sending twice
    lease_s = 120

    def _hook(self, ctx: RunContext, config: dict[str, Any]) -> Webhook:
        from sonara.models import User, Webhook
        from sonara.services import demo, webhooks

        hook_id = as_uuid(config.get("webhook_id"))
        if hook_id is None:
            raise StepError("config_invalid", "Choose a webhook.", retry=False)
        with service_errors():
            demo.refuse(ctx.owner, "outbound")
            if ctx.owner is not None:
                hook = webhooks.get_own(ctx.db, ctx.owner, hook_id)
            else:
                found = ctx.db.get(Webhook, hook_id)
                holder = ctx.db.get(User, found.user_id) if found is not None else None
                if (
                    found is None
                    or holder is None
                    or not holder.is_active
                    or not holder.has_permission("flow.manage")
                ):
                    raise StepError("not_found", "System workflows can use webhooks of people who manage "
                                    "automations (flow.manage) only.", retry=False)  # fmt: skip
                hook = found
        if hook.kind != self.kind:
            label = "a Discord" if self.kind == "discord" else "a generic"
            raise StepError("config_invalid", f"“{hook.name}” isn't {label} webhook.", retry=False)
        return hook

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        heading, _ = _texts(config)
        try:
            name = quote(self._hook(ctx, config).name)
        except StepError:
            name = "the webhook"
        return f"Send {quote(heading)} to {name}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.db.session import session_scope
        from sonara.models import Webhook
        from sonara.services import webhooks

        hook = self._hook(ctx, config)
        if not webhooks.config(ctx.db).webhooks_enabled:
            raise StepError("webhooks_disabled", "Webhooks are turned off on this server.", retry=False)
        if not hook.enabled:
            raise StepError("webhook_disabled", f"The webhook “{hook.name}” is turned off.", retry=False)
        heading, body = _texts(config)
        data = config.get("data") if isinstance(config.get("data"), dict) else None
        outcome = webhooks.send(ctx.db, hook, _payload(ctx, heading, body, data))
        if outcome.ok:
            webhooks.record(ctx.db, hook, outcome, final=True)
            return NodeResult(output={"sent": True, "status": outcome.status_code, "webhook": hook.name})
        # the step's transaction is rolled back on failure: record the failed delivery on its own
        with session_scope() as db:
            row = db.get(Webhook, hook.id)
            if row is not None:
                webhooks.record(db, row, outcome, final=True)
        raise StepError("webhook_failed", f"The webhook “{hook.name}” failed: {outcome.error or 'no answer'}",
                        retry=outcome.retry_after is not None)  # fmt: skip


@node
class SendDiscord(_WebhookAction):
    type = "action.notify.discord"
    label = "Send Discord message"
    description = "Posts a message through one of your stored Discord webhooks (chosen by name; the address " \
                  "stays in Sonara)."  # fmt: skip
    icon = "message-circle"
    kind = "discord"
    fields = (
        Field("webhook_id", "Discord webhook", "notification_webhook", required=True, expressions=False,
              help="A Discord webhook from Settings → Notifications."),
        Field("title", "Title", "template", required=True, placeholder="Synced {{trigger.playlist.name}}"),
        Field("body", "Message", "textarea", placeholder="{{trigger.added}} new tracks."),
    )  # fmt: skip
    produces = (Produced("sent", "boolean", "Sent"), Produced("status", "number", "HTTP status"),
                Produced("webhook", "text", "Webhook name"))  # fmt: skip


@node
class SendWebhook(_WebhookAction):
    type = "action.notify.webhook"
    label = "Send webhook"
    description = "Sends a signed JSON message through one of your stored generic webhooks (chosen by name; the " \
                  "address and secret stay in Sonara)."  # fmt: skip
    icon = "webhook"
    kind = "generic"
    fields = (
        Field("webhook_id", "Webhook", "notification_webhook", required=True, expressions=False,
              help="A generic webhook from Settings → Notifications."),
        Field("title", "Title", "template", required=True),
        Field("body", "Message", "textarea"),
        Field("data", "Extra data", "key_value", help="Added to the message's data object."),
    )  # fmt: skip
    produces = SendDiscord.produces


SEVERITIES = (Option("info", "Information"), Option("warning", "Warning"), Option("critical", "Critical"))
ALERT_PERMISSIONS = (
    Option("system.manage", "Administrators (system.manage)"),
    Option("flow.manage", "Automation managers (flow.manage)"),
    Option("acquisition.manage", "Acquisition managers (acquisition.manage)"),
    Option("library.manage", "Library managers (library.manage)"),
)


@node
class AdminAlert(NodeType):
    type = "action.notify.admin_alert"
    category = "action"
    group = "Notifications"
    label = "Alert administrators"
    description = "Sends an in-app alert to the server's administrators. Repeated alerts from one workflow merge " \
                  "into one unread entry."  # fmt: skip
    icon = "siren"
    fields = (
        Field("title", "Title", "template", required=True, placeholder="Disk space is low"),
        Field("body", "Message", "textarea", placeholder="{{system.free_bytes}} bytes left."),
        Field("severity", "Severity", "select", default="warning", options=SEVERITIES, expressions=False),
        Field("permission", "Who", "select", default="system.manage", options=ALERT_PERMISSIONS, expressions=False,
              help="Personal and shared workflows always alert administrators (system.manage)."),
    )  # fmt: skip
    produces = (Produced("sent", "number", "People alerted"), Produced("title", "text", "Title"))
    idempotent = True  # the notifications are written in the step's own transaction
    emits = ("notification.created",)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        if scope != "system" and config.get("permission") not in (None, "", "system.manage"):
            return [("permission", "Only system workflows choose who is alerted.")]
        return []

    def _heading(self, config: dict[str, Any]) -> tuple[str, str]:
        heading, body = _texts(config)
        prefix = {"critical": "Critical: ", "warning": "Warning: "}.get(str(config.get("severity")), "")
        return f"{prefix}{heading}"[:200], body

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        heading, _ = self._heading(config)
        return f"Alert everyone with {self._permission(ctx, config)}: {quote(heading)}"

    def _permission(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return str(config.get("permission") or "system.manage") if ctx.is_system else "system.manage"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import notifications

        heading, body = self._heading(config)
        data = {"kind": "flow", "alert": str(config.get("severity") or "warning"), "workflow_id": str(ctx.workflow.id),
                "execution_id": str(ctx.execution.id)}  # fmt: skip
        sent = notifications.notify_permission(ctx.db, self._permission(ctx, config), "flow", heading, body,
                                               data=data, group_key=f"flow-alert:{ctx.workflow.id}")  # fmt: skip
        return NodeResult(output={"sent": sent, "title": heading})


REVIEWERS = (
    Option("metadata.edit", "Metadata editors (metadata.edit)"),
    Option("library.manage", "Library managers (library.manage)"),
    Option("system.manage", "Administrators (system.manage)"),
)


@node
class RequestReview(NodeType):
    type = "action.notify.request_review"
    category = "action"
    group = "Notifications"
    label = "Request manual review"
    description = "Asks the people who review the library to look at a track (an in-app notification that links " \
                  "to it). To put the track in the metadata review queue too, add “Flag recording for review”."  # fmt: skip
    icon = "eye"
    fields = (
        Field("track_id", "Track", "track", default="{{trigger.track.id}}",
              help="Optional: the track to look at."),
        Field("reason", "What to check", "template", required=True, placeholder="Skipped {{trigger.count}} times"),
        Field("reviewers", "Reviewers", "select", default="metadata.edit", options=REVIEWERS, expressions=False),
    )  # fmt: skip
    produces = (Produced("sent", "number", "People asked"), Produced("track_id", "text", "Track"))
    permission = "library.view"
    idempotent = True  # the notifications are written in the step's own transaction
    emits = ("notification.created",)

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        reason = expr.to_text(config.get("reason")).strip()
        what = (
            f" about {quote(title(ctx, config.get('track_id')))}" if as_uuid(config.get("track_id")) else ""
        )
        return f"Ask everyone with {config.get('reviewers') or 'metadata.edit'} for a review{what}: {quote(reason)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services import notifications

        reason = expr.to_text(config.get("reason")).strip()[:2000]
        if not reason:
            raise StepError("config_invalid", "Say what to check.", retry=False)
        data: dict[str, Any] = {"kind": "flow", "review": True, "workflow_id": str(ctx.workflow.id),
                                "execution_id": str(ctx.execution.id)}  # fmt: skip
        heading, group = "Review requested", f"flow-review:{ctx.workflow.id}"
        track_id = None
        if as_uuid(config.get("track_id")) is not None:
            found = track(ctx, config.get("track_id"))
            seen = ctx.entity("track", found.id) or {}
            track_id = str(found.id)
            data["track_id"] = track_id
            heading = f"Review “{found.title}”" + (f" by {seen['artist']}" if seen.get("artist") else "")
            group = f"flow-review:{found.id}"
        sent = notifications.notify_permission(ctx.db, str(config.get("reviewers") or "metadata.edit"), "flow",
                                               heading[:200], reason, data=data, group_key=group)  # fmt: skip
        return NodeResult(output={"sent": sent, "track_id": track_id})
