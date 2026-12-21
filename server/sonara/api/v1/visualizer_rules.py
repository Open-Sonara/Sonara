"""Sonara Visualizer (Phase 44), rules (``/visualizer/rules``) and what is chosen for a moment (``POST /visualizer/pick``).
Never by an API key: rules say when and where somebody listens.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import Query, Response

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizReader,
    VizUser,
    limit_reads,
    limit_writes,
    visualizer_router,
)
from sonara.api.visualizer_out import brief_out
from sonara.core.errors import ValidationFailed
from sonara.models import User
from sonara.schemas.visualizer_rules import (
    VisualizerConditionTried,
    VisualizerMoment,
    VisualizerPick,
    VisualizerPickCollection,
    VisualizerPickPalette,
    VisualizerPickRule,
    VisualizerPickSkipped,
    VisualizerRuleCreate,
    VisualizerRuleField,
    VisualizerRuleFields,
    VisualizerRuleList,
    VisualizerRuleOrder,
    VisualizerRuleOut,
    VisualizerRulesTried,
    VisualizerRuleTestIn,
    VisualizerRuleTried,
    VisualizerRuleUpdate,
)
from sonara.services.visualizer import picking, rules

router = visualizer_router()


def _out(db: DB, user: User, found: list[rules.Read]) -> list[VisualizerRuleOut]:
    return [VisualizerRuleOut(
        **{k: getattr(s.rule.row, k) for k in ("id", "name", "enabled", "position", "conditions", "action", "created_at",
                                               "updated_at")},
        when=s.when, then=s.then, names=s.names, preset=brief_out(s.preset) if s.preset is not None else None,
        collection=s.collection, problem=s.problem,
    ) for s in rules.look(db, user, found)]  # fmt: skip


def _one(db: DB, user: User, rule_id: uuid.UUID) -> VisualizerRuleOut:
    return _out(db, user, [rules.read(rules.get(db, user, rule_id))])[0]


# --- rules ----------------------------------------------------------------------------------------------------------------


@router.get("/rules")
def visualizer_rules_list(
    db: DB,
    user: VizReader,
    field: Annotated[str | None, Query(max_length=40, description="With ``id``: only rules that ask for this thing")] = None,
    id: Annotated[uuid.UUID | None, Query()] = None,
) -> VisualizerRuleList:  # fmt: skip
    """Your rules, in the order they are asked. ``?field=playlist&id=…`` gives those that are about one playlist."""
    if (field is None) != (id is None):
        raise ValidationFailed(
            {"id" if id is None else "field": ["goes with the other one: field=playlist&id=…"]}
        )
    about = (field, id) if field is not None and id is not None else None
    return VisualizerRuleList(items=_out(db, user, rules.listing(db, user, about=about)))


@router.get("/rules/fields")
def visualizer_rule_fields(db: DB, user: VizReader) -> VisualizerRuleFields:
    """What a condition can ask for, and how."""
    return VisualizerRuleFields(
        fields=[VisualizerRuleField.model_validate(f) for f in rules.vocabulary(db)],
        limits={"rules": rules.MAX, "conditions": rules.MAX_CONDITIONS, "depth": rules.MAX_DEPTH, "values": rules.MAX_VALUES},
    )  # fmt: skip


@router.post("/rules", status_code=201)
def visualizer_rule_create(
    body: VisualizerRuleCreate, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerRuleOut:
    """A new rule, behind the others or (``first``) before them."""
    limit_writes(limiter, user)
    row = rules.create(db, user, conditions=body.conditions, action=body.action, name=body.name, enabled=body.enabled,
                       first=body.first)  # fmt: skip
    return _one(db, user, row.id)


@router.put("/rules/order")
def visualizer_rules_order(
    body: VisualizerRuleOrder, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerRuleList:
    """Put your rules in this order. Those you don't name come behind, in the order they had."""
    limit_writes(limiter, user)
    rules.order(db, user, body.ids)
    return VisualizerRuleList(items=_out(db, user, rules.listing(db, user)))


@router.post("/rules/test")
def visualizer_rules_test(
    body: VisualizerRuleTestIn, db: DB, user: VizUser, limiter: Limiter
) -> VisualizerRulesTried:
    """Which of your rules would fit a moment, condition by condition; nothing is changed. With ``rule``: only that one,
    which needn't be saved."""
    limit_reads(limiter, user)
    draft = rules.draft(db, user, body.rule.conditions, body.rule.action) if body.rule is not None else None
    return VisualizerRulesTried(items=[VisualizerRuleTried(
        id=t.rule.row.id if draft is None else None, name=t.rule.row.name, enabled=t.rule.row.enabled, fits=t.fits,
        wins=t.wins, skipped=t.skipped,
        conditions=[VisualizerConditionTried(says=says, fits=fits, known=known) for says, fits, known in t.conditions],
    ) for t in picking.try_out(db, user, _moment(body), draft)])  # fmt: skip


@router.get("/rules/{rule_id}")
def visualizer_rule(rule_id: uuid.UUID, db: DB, user: VizReader) -> VisualizerRuleOut:
    """One of your rules."""
    return _one(db, user, rule_id)


@router.patch("/rules/{rule_id}")
def visualizer_rule_update(
    rule_id: uuid.UUID, body: VisualizerRuleUpdate, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerRuleOut:
    """Change one: what it asks, what it does, its name, or whether it's on."""
    limit_writes(limiter, user)
    rules.update(
        db,
        user,
        rule_id,
        conditions=body.conditions,
        action=body.action,
        name=body.name,
        enabled=body.enabled,
    )
    return _one(db, user, rule_id)


@router.delete("/rules/{rule_id}", status_code=204)
def visualizer_rule_delete(rule_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter) -> Response:
    """Delete one."""
    limit_writes(limiter, user)
    rules.delete(db, user, rule_id)
    return Response(status_code=204)


# --- what shows now -------------------------------------------------------------------------------------------------------


def _moment(body: VisualizerMoment) -> picking.Moment:
    context = (body.context.type, body.context.id) if body.context is not None and body.context.id else None
    return picking.Moment(
        track_id=body.track_id, context=context, device_id=body.device_id, device_type=body.device_type, theme=body.theme,
        screen=body.screen, timezone=body.timezone, at=body.time, weekday=body.weekday,
    )  # fmt: skip


@router.post("/pick")
def visualizer_pick(body: VisualizerMoment, db: DB, user: VizUser, limiter: Limiter) -> VisualizerPick:
    """What to show now, and why: your first rule that fits, else what you chose for this place, else what you start with. Ask
    once when a song starts; keep showing what is there when there's no answer."""
    limit_reads(limiter, user)
    found = picking.pick(db, user, _moment(body))
    seen = found.collection
    said: dict[str, Any] = {k: getattr(found, k) for k in ("by", "reason", "palette_from", "intensity", "brightness", "mode",
                                                           "transition")}  # fmt: skip
    return VisualizerPick(
        **said, preset=brief_out(found.preset) if found.preset is not None else None,
        collection=VisualizerPickCollection(id=seen.row.id, name=seen.row.name, version=seen.row.version) if seen else None,
        rule=VisualizerPickRule(id=found.rule.id, name=found.rule.name) if found.rule is not None else None,
        palette=VisualizerPickPalette.model_validate(found.palette) if found.palette is not None else None,
        skipped=[VisualizerPickSkipped.model_validate(s, from_attributes=True) for s in found.skipped],
    )  # fmt: skip
