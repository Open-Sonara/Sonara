"""What modules add to a Blend's statistics (decisions §12.3; builder BI): cards with a fact each, in plain text.

Modules can't be asked in a request, so the daily ``influence`` job asks the ``statistics`` extensions the Blend uses
(:func:`refresh`) and keeps the answer, replaced each time, in one ledger row of the kind :data:`KIND`::

    {"as_of": "…", "answers": [{"module_id": "…", "key": "…", "warning": None, "about": {"<member id>": {…}},
                                "cards": [{"label": "…", "value": "…", "detail": None, "member": "<member id>"}]}]}

``about`` is who the module was told about (``told``). A card about one person counts while that person still allows what
they allowed then, a card about nobody in particular while everyone in ``about`` does: it may rest on all of them. That's
checked whenever the cards are read (:func:`listing`), and what doesn't count anymore is deleted when somebody changes their
choices, leaves or deletes their history (:func:`settle`).
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import Blend, BlendMember
from sonara.services.blend import extensions, jobs, ledger, naming, told
from sonara.services.blend.naming import People

__all__ = ["KIND", "about", "listing", "refresh", "settle", "warnings"]

KIND = "module_statistics"
FAILED = "This extension didn't answer when it was last asked."


def refresh(ctx: jobs.JobContext) -> None:
    """Ask the Blend's extensions and keep what they say (from a job, right after a checkpoint: nothing may be open while
    modules answer). Someone may have withdrawn or left in the meantime: what was about them isn't kept."""
    db = ctx.db
    answers = extensions.run(db, ctx.blend, "statistics", {})
    if not answers and not ledger.seen(db, ctx.blend.id, KIND):
        return
    blend = ctx.lock_blend()
    if answers:
        ledger.put(
            db, blend.id, KIND, data={"as_of": utc_iso(utcnow()), "answers": [_stored(a) for a in answers]}
        )
        settle(db, blend)
    else:  # none is chosen anymore, or nobody allows extensions
        ledger.forget(db, blend.id, KIND)
    ctx.checkpoint()


def _stored(answer: extensions.Answer) -> dict[str, Any]:
    return {
        "module_id": answer.module_id, "key": answer.key, "warning": answer.warning, "about": answer.about,
        "cards": [
            {"label": card["label"], "value": card["value"], "detail": card["detail"],
             "member": str(card["member_id"]) if card["member_id"] else None}
            for card in answer.data or ()
        ],
    }  # fmt: skip


def _counting(answer: Mapping[str, Any], allowing: Collection[str]) -> list[dict[str, Any]]:
    """The cards that count when only these people of ``about`` still allow what they did."""
    everyone = set(answer["about"]).issubset(allowing)
    return [c for c in answer["cards"] if (c["member"] in allowing if c["member"] else everyone)]


def settle(db: Session, blend: Blend, *, without: uuid.UUID | None = None) -> None:
    """Delete the cards that rest on what somebody doesn't allow anymore (``without``: or on this person, whatever they
    allow: they deleted their history)."""
    data = ledger.read(db, blend.id, KIND)
    if data is None:
        return
    members = list(db.scalars(select(BlendMember).where(BlendMember.blend_id == blend.id)))
    answers = []
    for answer in data["answers"]:
        allowing = told.kept(answer["about"], [m for m in members if m.id != without])
        # whoever is taken out of ``about`` here doesn't come back when they change their mind again
        about = {i: was for i, was in answer["about"].items() if i in allowing}
        answers.append({**answer, "cards": _counting(answer, allowing), "about": about})
    if answers != data["answers"]:
        ledger.put(db, blend.id, KIND, data={**data, "answers": answers})


def warnings(db: Session, blend: Blend) -> set[str]:
    """The warning codes of the extensions that didn't answer when they were last asked."""
    data = ledger.read(db, blend.id, KIND)
    return {a["warning"] for a in data["answers"] if a["warning"]} if data is not None else set()


def about(db: Session, blend: Blend, member_id: uuid.UUID, people: People) -> list[dict[str, Any]]:
    """The cards about one person that count now, by extension (their own export): what modules said about them, and
    nothing about anybody else."""
    data = ledger.read(db, blend.id, KIND)
    if data is None:
        return []
    out = []
    for answer in data["answers"]:
        cards = [
            {"label": card["label"], "value": card["value"], "detail": card["detail"]}
            for card in _counting(answer, told.now(answer["about"], people))
            if card["member"] == str(member_id)
        ]
        if cards:
            out.append(
                {
                    "module_id": answer["module_id"],
                    "key": answer["key"],
                    "as_of": data["as_of"],
                    "cards": cards,
                }
            )
    return out


def listing(db: Session, blend: Blend, people: People) -> list[dict[str, Any]]:
    """The cards for one viewer, by extension, with the module they come from: of the extensions the Blend uses now. A card
    about somebody is only there for those who see that person named (as ``numbers.by_person`` does it)."""
    data = ledger.read(db, blend.id, KIND)
    if data is None:
        return []
    used: Sequence[extensions.Extension] = [
        e for _, e, problem in extensions.chosen(db, blend) if e is not None and problem is None
    ]
    by_key = {(e.module_id, e.key): e for e in used}
    out = []
    for answer in data["answers"]:
        extension = by_key.get((answer["module_id"], answer["key"]))
        if extension is None:
            continue
        cards = []
        for card in _counting(answer, told.now(answer["about"], people)):
            person = None
            if card["member"]:
                about = people.named([uuid.UUID(card["member"])])
                if not about or (people.guarded and not about[0].you):
                    continue
                person = naming.attribution(people, about[0].member_id)
            cards.append(
                {"label": card["label"], "value": card["value"], "detail": card["detail"], "person": person}
            )
        warning = {"code": answer["warning"], "message": FAILED} if answer["warning"] else None
        if cards or warning:
            out.append({
                "module_id": extension.module_id, "module_name": extension.module_name, "key": extension.key,
                "label": extension.label, "as_of": data["as_of"], "warning": warning, "cards": cards,
            })  # fmt: skip
    return out
