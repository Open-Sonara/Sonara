"""Recording version actions (Phase 33): link recordings, assign a version type, and send automatic results back
to the versions review queue.

They call the versions service the way its API routes do (``api/v1/versions.py``). What a person decides is
recorded as theirs: a confirmed link or a version type is made by the workflow's owner (``metadata.edit``), or in a
system workflow by the person it acts for (``as_user``). Suggestions need no person: they wait in Metadata →
Versions → Review (the versions review queue, not the MusicBrainz review), with the workflow and run recorded as
their evidence. Detection never undoes a confirmed link, and a link someone rejected is never suggested again.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from sonara.models import Composition, RecordingRelationship, RecordingVersionAssignment, Track
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, node
from sonara.services.flow.nodes import _common as common

if TYPE_CHECKING:
    from sonara.models import User
    from sonara.services.flow.runtime import RunContext

GROUP = "Versions"
KINDS = (
    Option("derived_from", "Made from another recording (nightcore, remix, edit…)"),
    Option("recording_of", "Performs the same song (cover, live…)"),
)
STATUSES = (
    Option("suggested", "Suggest it (a person reviews it)"),
    Option("confirmed", "Confirm it (needs metadata.edit)"),
)
REVIEW_WHAT = (
    Option("both", "Relationships and version types"),
    Option("relationships", "Relationships"),
    Option("types", "Version types"),
)
EMITS = (
    "track.relationship_established",
    "track.relationship_review_requested",
    "track.alternative_discovered",
)
PERSON = Field(
    "as_user", "Decided by (system workflows)", "user",
    help="System workflows choose the person whose decision this is (they need metadata.edit). Personal and shared "
         "workflows decide as their owner; leave it empty there.",
)  # fmt: skip


def _decider(ctx: RunContext, config: dict[str, Any]) -> User:
    return common.person(ctx, config, permission="metadata.edit")


def _evidence(ctx: RunContext) -> dict[str, Any]:
    return {"workflow_id": str(ctx.workflow.id), "execution_id": str(ctx.execution.id)}


def _audit(ctx: RunContext, action: str, track_id: uuid.UUID, details: dict[str, Any]) -> None:
    from sonara.services import audit

    audit.record(ctx.db, action, actor=ctx.owner, target_type="track", target_id=track_id,
                 details={**details, **_evidence(ctx)})  # fmt: skip


# --- link recordings ---------------------------------------------------------------------------------------------


@node
class LinkRecordings(NodeType):
    type = "action.versions.link"
    category = "action"
    group = GROUP
    label = "Link recordings"
    description = "Links a recording to the one it was made from (a nightcore edit to its original) or to the song " \
                  "another recording performs (a cover). As a suggestion a person reviews it in the versions " \
                  "review queue; confirmed, it's a decision of the workflow's owner. Derivation loops are refused, " \
                  "and links someone rejected or decided on are left as they are."  # fmt: skip
    icon = "link"
    fields = (
        common.TRACK,
        Field("kind", "Relationship", "select", required=True, default="derived_from", options=KINDS,
              expressions=False),
        Field("related_track_id", "Other recording", "track",
              help="Made from: the recording it was made from. Same song: a recording of that song (its song is "
                   "used)."),
        Field("composition_id", "Or the song (composition id)", "text",
              show_if={"field": "kind", "equals": "recording_of"},
              help="Optional, instead of another recording: the composition's id."),
        Field("status", "As", "select", default="suggested", options=STATUSES, expressions=False),
        Field("confidence", "Confidence of the suggestion (%)", "number", default=50, min=1, max=99,
              show_if={"field": "status", "equals": "suggested"}),
        PERSON,
    )  # fmt: skip
    produces = (
        Produced("relationship_id", "text", "Relationship"),
        Produced("status", "text", "Status (suggested, confirmed or rejected)"),
        Produced("created", "boolean", "New link"),
        Produced("unchanged", "boolean", "Left as it was (someone decided on it)"),
    )
    permission = "library.view"
    idempotent = True
    emits = EMITS

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        if config.get("status") == "confirmed":
            return common.check_person(config, scope)
        if scope != "system" and config.get("as_user") not in (None, ""):
            return [("as_user", "Only system workflows choose a person: this workflow acts for its owner.")]
        return []

    def _target(self, ctx: RunContext, config: dict[str, Any], track: Track) -> tuple[str, uuid.UUID]:
        from sonara.services.versions import service

        kind = config.get("kind") or "derived_from"
        if kind not in ("derived_from", "recording_of"):
            raise StepError("config_invalid", "Choose derived_from or recording_of.", retry=False)
        if kind == "recording_of" and config.get("composition_id") not in (None, ""):
            composition_id = as_uuid(config.get("composition_id"))
            if composition_id is None or ctx.db.get(Composition, composition_id) is None:
                raise StepError("not_found", "That song (composition) doesn't exist.", retry=False)
            return kind, composition_id
        other = common.track(ctx, config.get("related_track_id"))
        if other.id == track.id:
            raise StepError("config_invalid", "A recording can't be linked to itself.", retry=False)
        if kind == "derived_from":
            if service.creates_cycle(ctx.db, track.id, other.id):
                raise StepError("config_invalid", "That recording is already made from this one: the link would "
                                "make a loop.", retry=False)  # fmt: skip
            return kind, other.id
        found = service.primary_compositions(ctx.db, [other.id]).get(other.id)
        if found is None:
            raise StepError("not_found", "The other recording isn't linked to a song yet: link it first, or give "
                            "the song's id.", retry=False)  # fmt: skip
        return kind, found

    def _existing(
        self, ctx: RunContext, track: Track, kind: str, target: uuid.UUID
    ) -> RecordingRelationship | None:
        column = (
            RecordingRelationship.composition_id
            if kind == "recording_of"
            else RecordingRelationship.related_track_id
        )
        return ctx.db.scalar(select(RecordingRelationship).where(
            RecordingRelationship.track_id == track.id, RecordingRelationship.kind == kind, column == target))  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        track = common.track(ctx, config.get("track_id"))
        kind, target = self._target(ctx, config, track)
        what = "made from" if kind == "derived_from" else "a recording of the song of"
        other = common.title(ctx, target) if kind == "derived_from" else (
            getattr(ctx.db.get(Composition, target), "title", "the song"))  # fmt: skip
        verb = "Confirm" if config.get("status") == "confirmed" else "Suggest"
        return f"{verb} that {common.quote(track.title)} is {what} {common.quote(other)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.versions import service

        track = common.track(ctx, config.get("track_id"))
        kind, target = self._target(ctx, config, track)
        row = self._existing(ctx, track, kind, target)
        if config.get("status") == "confirmed":
            if (
                row is not None and row.status == "rejected"
            ):  # someone rejected it: a workflow doesn't overrule
                return NodeResult(output={"relationship_id": str(row.id), "status": row.status, "created": False,
                                          "unchanged": True})  # fmt: skip
            person = _decider(ctx, config)
            with common.service_errors():
                made = service.add_relationship(
                    ctx.db, person, track, kind=kind, composition_id=target if kind == "recording_of" else None,
                    related_track_id=target if kind == "derived_from" else None)  # fmt: skip
            _audit(ctx, "versions.link", track.id, {"kind": kind, "status": "confirmed"})
            return NodeResult(output={"relationship_id": str(made.id), "status": made.status, "created": row is None,
                                      "unchanged": False})  # fmt: skip
        if row is not None:  # a suggestion never changes an existing link
            return NodeResult(output={"relationship_id": str(row.id), "status": row.status, "created": False,
                                      "unchanged": True})  # fmt: skip
        confidence = max(1, min(99, int(config.get("confidence") or 50))) / 100
        row = RecordingRelationship(track_id=track.id, kind=kind, status="suggested", origin="flow", method="flow",
                                    composition_id=target if kind == "recording_of" else None,
                                    related_track_id=target if kind == "derived_from" else None,
                                    confidence=confidence, evidence=_evidence(ctx))  # fmt: skip
        ctx.db.add(row)
        ctx.db.flush()
        service._announce_relationship(ctx.db, row)
        _audit(ctx, "versions.link", track.id, {"kind": kind, "status": "suggested"})
        return NodeResult(output={"relationship_id": str(row.id), "status": row.status, "created": True,
                                  "unchanged": False})  # fmt: skip


# --- assign a version type ---------------------------------------------------------------------------------------


@node
class AssignVersionType(NodeType):
    type = "action.versions.assign_type"
    category = "action"
    group = GROUP
    label = "Assign recording version"
    description = "Gives a recording a version type (Nightcore, Cover, Live…), confirmed, as a decision of the " \
                  "workflow's owner (as setting it on the track page is). Add keeps its other confirmed types; " \
                  "Replace makes this its only one."  # fmt: skip
    icon = "tag"
    fields = (
        common.TRACK,
        Field("version_type", "Version type", "version_type", required=True),
        Field("mode", "How", "select", default="add", expressions=False,
              options=(Option("add", "Add to its version types"), Option("replace", "Make it its only type"))),
        PERSON,
    )  # fmt: skip
    produces = (
        Produced("version_types", "list", "Its version types now"),
        Produced("changed", "boolean", "Changed"),
    )
    permission = "metadata.edit"
    idempotent = True
    emits = ("track.original_missing",)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return common.check_person(config, scope)

    def _plan(self, ctx: RunContext, config: dict[str, Any]) -> tuple[Track, list[str], list[str]]:
        from sonara.services.versions import service

        track = common.track(ctx, config.get("track_id"))
        slug = str(config.get("version_type") or "").strip()
        if slug not in service.types_map(ctx.db):
            raise StepError("config_invalid", f"Unknown version type “{slug[:40]}”.", retry=False)
        current = list(ctx.db.scalars(select(RecordingVersionAssignment.version_slug).where(
            RecordingVersionAssignment.track_id == track.id, RecordingVersionAssignment.status == "confirmed")
            .order_by(RecordingVersionAssignment.version_slug)))  # fmt: skip
        wanted = [slug] if config.get("mode") == "replace" else list(dict.fromkeys([*current, slug]))
        return track, current, wanted

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        track, current, wanted = self._plan(ctx, config)
        if sorted(current) == sorted(wanted):
            return f"Leave {common.quote(track.title)} as it is: its version types are already {', '.join(wanted)}"
        return f"Make the version types of {common.quote(track.title)}: {', '.join(wanted)}"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.versions import service

        track, current, wanted = self._plan(ctx, config)
        if sorted(current) == sorted(wanted):
            return NodeResult(output={"version_types": wanted, "changed": False})
        person = _decider(ctx, config)
        with common.service_errors():
            result = service.set_types(ctx.db, person, track, wanted)
        _audit(ctx, "versions.assign_type", track.id, {"types": result})
        return NodeResult(output={"version_types": result, "changed": True})


# --- send automatic results back for review ---------------------------------------------------------------------


@node
class CreateRelationshipReview(NodeType):
    type = "action.versions.create_review"
    category = "action"
    group = GROUP
    label = "Create relationship review"
    description = "Sends a recording's automatic relationships and version types back to the versions review queue " \
                  "(Metadata → Versions → Review), so a person checks them: confirmed automatic links and types " \
                  "become suggestions again. What a person decided is never touched. To propose a new link for " \
                  "review, use Link recordings with Suggest."  # fmt: skip
    icon = "list-checks"
    fields = (
        common.TRACK,
        Field("what", "What", "select", default="both", options=REVIEW_WHAT, expressions=False),
        Field("below", "Only below this confidence (%)", "number", min=1, max=100,
              help="Optional: only automatic results less confident than this. Empty: all automatic results."),
    )  # fmt: skip
    produces = (
        Produced("queued", "number", "Sent for review now"),
        Produced("waiting", "number", "Waiting for review in all (this recording)"),
        Produced("relationship_ids", "list", "Relationships sent for review"),
        Produced("version_types", "list", "Version types sent for review"),
    )
    permission = "metadata.edit"
    idempotent = True
    emits = ("track.relationship_review_requested",)

    def _plan(self, ctx: RunContext, config: dict[str, Any]) -> tuple[Track, list[RecordingRelationship],
                                                                       list[RecordingVersionAssignment], int]:  # fmt: skip
        track = common.track(ctx, config.get("track_id"))
        what = config.get("what") or "both"
        below = config.get("below")
        ceiling = float(below) / 100 if below not in (None, "") else None
        links: list[RecordingRelationship] = []
        kinds: list[RecordingVersionAssignment] = []
        if what in ("both", "relationships"):
            links = [r for r in ctx.db.scalars(select(RecordingRelationship).where(
                RecordingRelationship.track_id == track.id, RecordingRelationship.status == "confirmed",
                RecordingRelationship.origin != "user", RecordingRelationship.reviewed_by_id.is_(None),
                RecordingRelationship.method != "defines"))
                if ceiling is None or r.confidence < ceiling]  # fmt: skip
        if what in ("both", "types"):
            kinds = [a for a in ctx.db.scalars(select(RecordingVersionAssignment).where(
                RecordingVersionAssignment.track_id == track.id, RecordingVersionAssignment.status == "confirmed",
                RecordingVersionAssignment.origin.notin_(("user", "module"))))
                if ceiling is None or a.confidence < ceiling]  # fmt: skip
        waiting = int(
            ctx.db.scalar(
                select(func.count())
                .select_from(RecordingRelationship)
                .where(
                    RecordingRelationship.track_id == track.id, RecordingRelationship.status == "suggested"
                )
            )
            or 0
        )
        waiting += int(
            ctx.db.scalar(
                select(func.count())
                .select_from(RecordingVersionAssignment)
                .where(
                    RecordingVersionAssignment.track_id == track.id,
                    RecordingVersionAssignment.status == "suggested",
                )
            )
            or 0
        )
        return track, links, kinds, waiting

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        track, links, kinds, _ = self._plan(ctx, config)
        if not links and not kinds:
            return f"Nothing automatic to send for review on {common.quote(track.title)}"
        parts = [f"{len(links)} relationship{'s' if len(links) != 1 else ''}"] if links else []
        parts += [f"{len(kinds)} version type{'s' if len(kinds) != 1 else ''}"] if kinds else []
        return f"Send {' and '.join(parts)} of {common.quote(track.title)} back for review"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.discovery.smart import mark_dirty
        from sonara.services.versions import events

        track, links, kinds, waiting = self._plan(ctx, config)
        for link in links:
            link.status = "suggested"
        for kind in kinds:
            kind.status = "suggested"
        ctx.db.flush()
        for link in links:
            events.review_requested(ctx.db, track.id, "relationship", row=link)
        for kind in kinds:
            events.review_requested(ctx.db, track.id, "version_type", version_type=kind.version_slug)
        if links or kinds:
            mark_dirty(ctx.db)  # smart playlists and statistics count confirmed links only
            _audit(ctx, "versions.review_requested", track.id,
                   {"relationships": len(links), "types": [k.version_slug for k in kinds]})  # fmt: skip
        return NodeResult(output={"queued": len(links) + len(kinds), "waiting": waiting + len(links) + len(kinds),
                                  "relationship_ids": [str(link.id) for link in links],
                                  "version_types": [k.version_slug for k in kinds]})  # fmt: skip
