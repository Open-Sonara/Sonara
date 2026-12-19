"""Phase 43: files made from Insights. What each kind has in it, in every format; text that would run in a spreadsheet; other
people's names; who may fetch a file, and until when; how many at once; what modules write. The history itself:
``test_insights_history_file.py``."""

from __future__ import annotations

import csv
import io
import json
import os
import shutil
import sys
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from defusedxml import ElementTree
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, InsightsExport, InsightsJob, Notification, User
from sonara.services.insights import dashboards, exports, jobs, outside, report_runs, reports
from sonara.services.insights.export_files import PAGE_COLUMNS, Page, Part
from sonara.services.insights.exports import Ask
from sonara.services.insights.query import Context, Dimension, context, datasets, refs
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.insights_helpers import NOW, Fact

pytestmark = pytest.mark.integration

URL = "/api/v1/insights"
D = date(2026, 3, 10)
PLAYS = {"dataset": "test_facts", "metrics": ["plays"], "period": {"preset": "month"}}
COLORS = {**PLAYS, "metrics": ["plays", "time"], "dimensions": ["color"]}
# February: 5 red. March until the 18th: 3 red and 2 blue, a second each
FACTS = (Fact(D, "red", 3), Fact(D, "blue", 2), Fact(date(2026, 2, 10), "red", 5))
CONFIG = {
    "widgets": [
        {"id": "a", "type": "stat", "query": {"dataset": "test_facts", "metrics": ["plays"]}},
        {"id": "b", "type": "bar", "title": "By color", "query": {"dataset": "test_facts", "metrics": ["plays"], "dimensions": ["color"]}},
        {"id": "t", "type": "text", "options": {"text": "# Hello\n\nA *note* about [this](https://example.com)."}},
    ],
    "period": {"preset": "month"}, "compare": "previous",
}  # fmt: skip


def ctx_of(db: Session, user: User, **more: Any) -> Context:
    return context(db, user, now=NOW, **more)


def made(db: Session, user: User, at_once: bool = True, **wanted: Any) -> InsightsExport:
    row = exports.create(ctx_of(db, user), Ask.model_validate(wanted), at_once=at_once, actor_id=user.id)
    db.commit()
    return row


def content(db: Session, user: User, row: InsightsExport) -> bytes:
    assert row.status == "ready", row.error
    path, name, _ = exports.download(db, user, row.id)
    assert name == path.name
    return path.read_bytes()


def table(raw: bytes) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(raw.decode(), newline="")))


def lines(raw: bytes) -> list[dict[str, Any]]:
    return [json.loads(line) for line in raw.decode().splitlines()]


def finish(db: Session, dispatched: Any, row: InsightsExport) -> InsightsExport:
    h.run_jobs_inline(dispatched)
    db.expire_all()
    return db.get_one(InsightsExport, row.id)


@pytest.fixture
def ana(db: Session) -> User:
    return h.make_user(db, "ana")


@pytest.fixture
def ben(db: Session) -> User:
    return h.make_user(db, "ben")


@pytest.fixture
def some_facts() -> Iterator[Any]:
    with h.facts(*FACTS) as ds:
        yield ds


@pytest.fixture
def run(db: Session, ana: User, some_facts: Any, dispatched: Any) -> Any:
    """A report of Ana's, made once."""
    row = reports.create(ctx_of(db, ana), name="My month", config=CONFIG)
    started = report_runs.start(db, ana, row, as_of=NOW)
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    assert started.run.status == "ready"
    return started.run


# --- an answer --------------------------------------------------------------------------------------------------------------


def test_an_answer_as_text(db: Session, ana: User, some_facts: Any) -> None:
    row = made(db, ana, kind="query", format="csv", query={**COLORS, "compare": "previous"})
    assert (row.kind, row.status, row.permissions) == ("query", "ready", [])
    assert exports.out(db, row)["title"] == "Plays by color" and row.filename == f"sonara-plays-by-color-{utcnow():%Y-%m-%d}.csv"  # fmt: skip
    raw = content(db, ana, row)
    assert row.size_bytes == len(raw) and len(row.sha256 or "") == 64
    found = table(raw)
    # 1 to 18 March against 1 to 18 February
    assert found[0] == {
        "rank": "1", "color": "red", "color_id": "red", "plays": "3", "plays_before": "5", "plays_change": "-2",
        "plays_percent": "", "time": "3000", "time_before": "5000", "time_change": "-2000", "time_percent": "",
    }  # fmt: skip
    assert (found[1]["color"], found[1]["plays"], found[1]["plays_before"]) == ("blue", "2", "0")

    by_line = lines(content(db, ana, made(db, ana, kind="query", format="jsonl", query=COLORS)))
    assert by_line == [{"rank": 1, "color": "red", "color_id": "red", "plays": 3, "time": 3000},
                       {"rank": 2, "color": "blue", "color_id": "blue", "plays": 2, "time": 2000}]  # fmt: skip
    whole = json.loads(
        content(db, ana, made(db, ana, kind="query", format="json", query=COLORS, title=" My  colors "))
    )
    assert (whole["format"], whole["version"], whole["title"]) == ("sonara-insights-answer", 1, "My colors")
    assert whole["totals"]["plays"]["value"] == 5 and whole["query"]["dataset"] == "test_facts"
    assert [r["values"]["plays"]["value"] for r in whole["rows"]] == [3, 2] and "cached" not in whole
    total = made(db, ana, kind="query", format="csv", query=PLAYS)
    assert content(db, ana, total).decode() == "plays\r\n5\r\n"


def test_what_isnt_known_is_empty(db: Session, ana: User) -> None:
    with h.facts(Fact(D, None, 2, ms=None)):
        found = table(content(db, ana, made(db, ana, kind="query", format="csv", query=COLORS)))
    assert [(r["color_id"], r["plays"], r["time"]) for r in found] == [("", "2", "")]


def test_an_answer_as_a_picture_and_a_page(db: Session, ana: User, some_facts: Any, dispatched: Any) -> None:
    png = made(db, ana, kind="query", format="png", query=COLORS, chart={"type": "bar", "dark": True})
    assert content(db, ana, png).startswith(b"\x89PNG")
    svg = content(db, ana, made(db, ana, kind="query", format="svg", query=COLORS, chart={"type": "donut"}))
    assert ElementTree.fromstring(svg).tag.endswith("svg") and b"red" in svg
    tree = made(db, ana, kind="query", format="svg", query=COLORS, chart={"type": "treemap"})
    assert exports.out(db, tree)["notes"] == ["The treemap is shown as a donut in this file."]
    page = made(db, ana, kind="query", format="pdf", query=COLORS)
    assert page.status == "queued"  # every PDF is made in a job
    assert content(db, ana, finish(db, dispatched, page)).startswith(b"%PDF-")
    with pytest.raises(ValidationFailed) as cannot:  # with a sentence about why
        made(db, ana, kind="query", format="png", query=PLAYS, chart={"type": "line"})
    db.rollback()
    assert "chart" in str(cannot.value.details)
    assert db.scalar(select(func.count()).select_from(InsightsExport)) == 4  # nothing is left of it


# --- pages ------------------------------------------------------------------------------------------------------------------


def test_a_report_in_every_format(db: Session, ana: User, run: Any, dispatched: Any) -> None:
    row = made(db, ana, kind="report", format="csv", run_id=str(run.id))
    assert (row.kind, exports.out(db, row)["title"], exports.out(db, row)["run_id"]) == (
        "report",
        "My month",
        str(run.id),
    )
    found = table(content(db, ana, row))
    assert tuple(found[0]) == PAGE_COLUMNS
    assert [(r["part"], r["title"], r["group_1"], r["value_1"], r["measure"], r["unit"], r["value"], r["before"]) for r in found] == [
        ("1", "Plays", "", "", "plays", "count", "5", "5"),
        ("2", "By color", "color", "red", "plays", "count", "3", "5"),
        ("2", "By color", "color", "blue", "plays", "count", "2", "0"),
    ]  # fmt: skip
    assert len(lines(content(db, ana, made(db, ana, kind="report", format="jsonl", run_id=str(run.id))))) == 3
    whole = json.loads(content(db, ana, made(db, ana, kind="report", format="json", run_id=str(run.id))))
    assert whole["format"] == "sonara-insights-report" and whole["period"]["label"] == "This month"
    assert [(p["id"], p["type"]) for p in whole["parts"]] == [("a", "stat"), ("b", "bar"), ("t", "text")]
    assert whole["parts"][2]["text"].startswith("# Hello")
    paper = finish(db, dispatched, made(db, ana, kind="report", format="pdf", run_id=str(run.id)))
    assert content(db, ana, paper).startswith(b"%PDF-")

    one = table(content(db, ana, made(db, ana, kind="report", format="csv", run_id=str(run.id), widget="b")))
    assert [(r["color"], r["plays"]) for r in one] == [("red", "3"), ("blue", "2")]
    chart = made(db, ana, kind="report", format="svg", run_id=str(run.id), widget="b")
    assert b"By color" in content(db, ana, chart) and (chart.filename or "").startswith("sonara-by-color-")
    for wrong in ({"format": "png"}, {"format": "png", "widget": "nope"}, {"format": "csv", "widget": "t"}):
        with pytest.raises(ValidationFailed):
            made(db, ana, kind="report", run_id=str(run.id), **wrong)
        db.rollback()


def test_a_dashboard_as_it_is_now(db: Session, ana: User, some_facts: Any, dispatched: Any) -> None:
    page = dashboards.create(ctx_of(db, ana), name="Mine", config={
        "sections": [{"title": "Colors", "widgets": CONFIG["widgets"][1:2]}],
        "period": {"from": "2026-03-01", "to": "2026-03-18"}, "compare": None})  # fmt: skip
    db.commit()
    row = made(db, ana, kind="report", format="csv", dashboard_id=str(page.id))
    assert row.status == "queued" and exports.out(db, row)["dashboard_id"] == str(page.id)
    found = table(content(db, ana, finish(db, dispatched, row)))
    assert [(r["section"], r["value_1"], r["value"], r["before"]) for r in found] == [
        ("Colors", "red", "3", ""), ("Colors", "blue", "2", ""),
    ]  # fmt: skip


def test_a_comparison(db: Session, ana: User) -> None:
    h.days(db, ana, {D: 3, date(2026, 2, 10): 5})
    h.rebuild_now(db, ana, now=NOW)
    asked = {"period": {"preset": "month"}, "to": "previous"}
    row = made(db, ana, kind="comparison", format="csv", compare={**asked, "sections": ["listening"]})
    plays = [(r["value"], r["before"]) for r in table(content(db, ana, row)) if r["measure"] == "plays"]
    assert plays == [("3", "5")]
    whole = json.loads(content(db, ana, made(db, ana, kind="comparison", format="json", compare=asked)))
    assert whole["format"] == "sonara-insights-comparison" and whole["to"]["label"] == "February 2026"
    with pytest.raises(ValidationFailed):
        made(db, ana, kind="comparison", format="csv", compare={**asked, "sections": ["nope"]})


def test_a_comparison_of_three_periods(db: Session, ana: User) -> None:
    """Every further period has its own numbers in the file, and says which it is."""
    h.days(db, ana, {D: 3, date(2026, 2, 10): 5, date(2026, 1, 10): 2})
    asked = {"period": {"preset": "month"}, "more": [{"spec": "month:2026-01"}], "sections": ["listening"]}
    found = table(content(db, ana, made(db, ana, kind="comparison", format="csv", compare=asked)))
    plays = [(r["title"], r["value"], r["before"]) for r in found if r["measure"] == "plays"]
    assert [p[1:] for p in plays] == [("3", "5"), ("3", "2")] and "against January 2026" in plays[1][0]
    whole = json.loads(content(db, ana, made(db, ana, kind="comparison", format="json", compare=asked)))
    assert [m["period"]["label"] for m in whole["more"]] == ["January 2026"]


def test_a_taste_profile_is_whatever_its_area_says(
    db: Session, ana: User, some_facts: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs.load_modules()  # the real one registers itself while its module is imported
    monkeypatch.setattr(exports, "_contents", {})
    with pytest.raises(Conflict) as none:
        made(db, ana, kind="taste", format="csv")
    assert "no taste profile" in str(none.value)
    db.rollback()

    @exports.content("taste")
    def taste(ctx: Context, ask: Ask) -> Page:
        return Page("Taste profile", "taste", [("", [Part(title="Moods", type="text", data={"calm": 0.5})])])

    row = made(db, ana, kind="taste", format="json")
    assert json.loads(content(db, ana, row))["parts"][0]["data"] == {"calm": 0.5} and row.kind == "taste"
    assert exports.out(db, made(db, ana, kind="taste", format="csv"))["notes"] == [
        "What isn't a list of numbers is only in JSON files."
    ]


# --- what must not be in a file ---------------------------------------------------------------------------------------------


def test_no_text_runs_in_a_spreadsheet(db: Session, ana: User, dispatched: Any) -> None:
    """Names, titles of widgets and sections, and groupings can all hold a formula."""
    bad = "=cmd|' /C calc'!A0"
    config = {
        "sections": [{"title": "@SUM(1)", "widgets": [{"id": "b", "type": "table", "title": "+1+1", "query": {
            "dataset": "test_facts", "metrics": ["plays"], "dimensions": ["color", "tag"]}}]}],
        "period": {"from": "2026-03-01", "to": "2026-03-18"},
    }  # fmt: skip
    with h.facts(Fact(D, bad, 3, tags=("-2+3",))):
        page = dashboards.create(ctx_of(db, ana), name=bad, config=config)
        db.commit()
        files = [
            finish(db, dispatched, made(db, ana, kind="report", format="csv", dashboard_id=str(page.id))),
            made(db, ana, kind="query", format="csv", query={**PLAYS, "dimensions": ["color", "tag"]}),
        ]
        cells = [
            (name, cell)
            for row in files
            for line in table(content(db, ana, row))
            for name, cell in line.items()
        ]
    for name, cell in cells:
        assert not cell.startswith(("=", "+", "-", "@")), (name, cell)
    assert {cell for _, cell in cells} >= {f"'{bad}", "'@SUM(1)", "'+1+1", "'-2+3"}


def test_other_people_are_numbers_unless_asked_for(db: Session, ben: User) -> None:
    boss, cara = h.make_user(db, "boss", role="admin"), h.make_user(db, "cara")

    @refs.register("test_person", "Person")
    def found(session: Session, user: User, ids: Any) -> dict[str, refs.Label]:
        people = session.execute(select(User.id, User.username).where(User.id.in_(ids)))
        return {str(i): refs.Label(name, detail=f"{name}'s") for i, name in people}

    class People(h.AdminFacts):
        dimensions = (
            *(d for d in h.Facts.dimensions if d.key == "color"),
            Dimension("listener", "Person", "entity", entity="test_person", subject="person"),
        )

    datasets.load()
    ds = People([Fact(D, n=3, who=str(ben.id)), Fact(D, n=2, who=str(cara.id))])
    datasets.register(ds)
    try:
        asked = {"dataset": "test_admin", "metrics": ["plays"], "dimensions": ["listener"], "period": {"preset": "month"},
                 "filters": {"all": [{"field": "listener", "op": "in", "value": [str(ben.id), str(cara.id)]}]}}  # fmt: skip
        row = made(db, boss, kind="query", format="json", query=asked)
        raw = content(db, boss, row)
        for secret in ("ben", "cara", str(ben.id), str(cara.id)):
            assert secret not in raw.decode()
        assert [r["keys"]["listener"]["label"] for r in json.loads(raw)["rows"]] == ["Person 1", "Person 2"]
        assert exports.out(db, row)["notes"] == [
            "People are called Person 1, Person 2 and so on in this file."
        ]
        assert row.kind == "administrative" and row.permissions == ["storage.manage"]
        audited = db.scalars(select(AuditLog).where(AuditLog.action == "insights.export_requested")).one()
        assert audited.details == {"kind": "query", "format": "json"}
        named = content(db, boss, made(db, boss, kind="query", format="csv", query=asked, names=True))
        assert [r["listener"] for r in table(named)] == ["ben", "cara"]
    finally:
        datasets.unregister(ds.key)
        refs._entities.pop("test_person")


# --- who may fetch one, and until when --------------------------------------------------------------------------------------


def test_only_who_made_it_and_only_while_it_is_there(
    db: Session, ana: User, ben: User, some_facts: Any
) -> None:
    row = made(db, ana, kind="query", format="csv", query=PLAYS)
    for theirs in (
        lambda: exports.get(db, ben, row.id),
        lambda: exports.download(db, ben, row.id),
        lambda: exports.delete(db, ben, row.id),
    ):
        with pytest.raises(NotFound):
            theirs()
    assert exports.listing(db, ben) == [] and [r.id for r in exports.listing(db, ana)] == [row.id]
    assert row.expires_at is not None and timedelta(days=6) < row.expires_at - utcnow() <= timedelta(days=7)
    where = exports.folder(row.id)
    row.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    with pytest.raises(NotFound):  # over, though nobody has tidied up yet
        exports.download(db, ana, row.id)
    assert exports.out(db, row)["status"] == "expired" and where.is_dir()
    exports._tidy(db, utcnow())
    db.commit()
    assert row.status == "expired" and not where.exists()
    exports._tidy(db, utcnow() + timedelta(days=31))
    assert exports.listing(db, ana) == []

    gone = made(db, ana, kind="query", format="csv", query=PLAYS)
    shutil.rmtree(exports.folder(gone.id))
    with pytest.raises(NotFound):
        exports.download(db, ana, gone.id)


def test_rights_are_looked_at_again(db: Session, ana: User, ben: User) -> None:
    boss = h.make_user(db, "boss", role="admin")
    with h.facts(*FACTS):
        secret = made(db, boss, kind="query", format="csv", query={**PLAYS, "metrics": ["secret"]})
        assert secret.kind == "administrative" and content(db, boss, secret)
        mine = made(db, ana, kind="query", format="csv", query=PLAYS)
        with pytest.raises(Forbidden):
            made(db, ana, kind="query", format="csv", query={**PLAYS, "metrics": ["secret"]})
        db.rollback()
        ask = Ask.model_validate(
            {"kind": "query", "format": "csv", "query": {**PLAYS, "metrics": ["secret"]}}
        )
        with pytest.raises(Forbidden):  # an API key never gets there, whoever's it is
            exports.create(ctx_of(db, boss, via_key=True), ask)
        db.rollback()
    boss.roles[:] = ben.roles
    db.commit()
    db.expire_all()
    with pytest.raises(Forbidden) as lacking:
        exports.download(db, boss, secret.id)
    assert lacking.value.details == {"missing": ["storage.manage"]}
    ana.restrictions = {"hide_explicit": True}  # what they may see of the library isn't what it was
    db.commit()
    with pytest.raises(Conflict) as changed:
        exports.download(db, ana, mine.id)
    assert changed.value.details == {"reason": "changed"}


def test_a_report_taken_back_takes_its_files_along(
    db: Session, ana: User, ben: User, some_facts: Any, dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        outside, "DATASETS", frozenset({*outside.DATASETS, "test_facts"})
    )  # as if others may see it
    report = reports.create(ctx_of(db, ana), name="Ours", config=CONFIG)
    reports.add_recipient(ctx_of(db, ana), report.id, ben.id)
    db.commit()
    run = report_runs.start(db, ana, report, as_of=NOW, deliver=True).run
    db.commit()
    h.run_jobs_inline(dispatched)
    db.expire_all()
    row = made(db, ben, kind="report", format="csv", run_id=str(run.id))
    assert len(table(content(db, ben, row))) == 3  # of Ana's listening, what Ben may read
    reports.remove_recipient(ctx_of(db, ana), report.id, ben.id)
    db.commit()
    with pytest.raises(NotFound):
        exports.download(db, ben, row.id)
    with pytest.raises(NotFound):
        made(db, ben, kind="report", format="csv", run_id=str(run.id))


# --- in a job -----------------------------------------------------------------------------------------------------------------


def test_three_at_once_and_one_can_be_stopped(
    db: Session, ana: User, some_facts: Any, dispatched: Any
) -> None:
    rows = [made(db, ana, kind="query", format="pdf", query=PLAYS) for _ in range(3)]
    with pytest.raises(Conflict) as full:
        made(db, ana, kind="query", format="csv", query=PLAYS)
    assert full.value.details == {"limit": 3}
    db.rollback()
    first = jobs.active(db, f"export:{rows[0].id}")
    assert first is not None
    jobs.cancel(db, first)
    db.commit()
    db.expire_all()
    assert (rows[0].status, (rows[0].error or {})["code"]) == ("cancelled", "cancelled")
    exports.delete(db, ana, rows[1].id)
    db.commit()
    assert (
        db.scalar(select(InsightsJob.status).where(InsightsJob.job_key == f"export:{rows[1].id}"))
        == "cancelled"
    )
    with h.recorded_signals() as seen:
        h.run_jobs_inline(dispatched)
    assert [s.export_id for s in seen.of("export_finished")] == [rows[2].id]
    db.expire_all()
    assert rows[2].status == "ready" and exports.active(db, ana.id) == 0


def test_one_is_told_when_it_is_ready_or_failed(
    db: Session, ana: User, some_facts: Any, dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = Ask.model_validate({"kind": "query", "format": "pdf", "query": PLAYS})
    good = exports.create(ctx_of(db, ana), ask, notify=True)
    db.commit()
    assert finish(db, dispatched, good).status == "ready"
    monkeypatch.setattr(exports, "_made", lambda *a, **k: 1 / 0)
    bad = exports.create(ctx_of(db, ana), ask, notify=True)
    db.commit()
    for _ in range(5):
        h.run_jobs_inline(dispatched)
        db.expire_all()
        if (job := jobs.active(db, f"export:{bad.id}")) is None:
            break
        job.next_attempt_at = datetime(2020, 1, 1, tzinfo=UTC)
        db.commit()
        jobs.reconcile(db)
        db.commit()
    assert (bad.status, bad.error) == ("failed", {"code": "internal_error", "message": exports.NOT_MADE})
    told = db.scalars(
        select(Notification).where(Notification.user_id == ana.id).order_by(Notification.created_at)
    )
    assert [n.title for n in told] == ["Your file is ready", "Your file couldn't be made"]
    with pytest.raises(NotFound):
        exports.download(db, ana, bad.id)
    assert not exports.folder(bad.id).exists()


def test_rights_lost_before_the_job_ran(db: Session, dispatched: Any, ben: User) -> None:
    boss = h.make_user(db, "boss", role="admin")
    with h.facts(*FACTS):
        row = made(db, boss, kind="query", format="pdf", query={**PLAYS, "metrics": ["secret"]})
        boss.roles[:] = ben.roles
        db.commit()
        db.expire_all()
        row = finish(db, dispatched, row)
    assert (row.status, (row.error or {})["code"]) == ("failed", "forbidden")


def test_lost_jobs_and_folders_nobody_knows(db: Session, ana: User, some_facts: Any) -> None:
    row = made(db, ana, kind="query", format="pdf", query=PLAYS)
    job = jobs.active(db, f"export:{row.id}")
    db.delete(job)
    stray = exports.folder(uuid.uuid4())
    stray.mkdir(parents=True)
    (stray / "x.csv").write_text("x", encoding="utf-8")
    other = stray.parent / "readme"
    other.mkdir()
    old = (utcnow() - timedelta(hours=2)).timestamp()
    for folder in (stray, other):
        os.utime(folder, (old, old))
    db.commit()
    exports._tidy(db, utcnow())
    assert not stray.exists() and other.exists()  # no folder of a file: it stays
    assert row.status == "queued"
    exports._tidy(db, utcnow() + timedelta(hours=1))
    assert row.status == "failed"


# --- what modules write -------------------------------------------------------------------------------------------------------


def test_a_format_of_a_module(
    db: Session, ana: User, some_facts: Any, dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    class ExtensionFailed(Exception):
        pass

    offered = [
        {
            "module_id": "sheets",
            "module_name": "Sheets",
            "key": "ods",
            "label": "Spreadsheet",
            "allowed": True,
        }
    ]
    asked: list[Any] = []

    def make_file(session: Session, user: User, module_id: str, key: str, result: Any, *, title: str) -> Any:
        assert not session.new
        assert not session.dirty
        asked.append((user.username, module_id, key, title, result["totals"]["plays"]["value"]))
        if key == "bad":
            raise ExtensionFailed("The module didn't answer.")
        return SimpleNamespace(content=b"=1", extension="../O.DS", media_type="application/x-ods")

    fake = SimpleNamespace(
        export_formats=lambda session, user: offered, make_file=make_file, ExtensionFailed=ExtensionFailed
    )
    monkeypatch.setitem(sys.modules, "sonara.services.insights.extensions", fake)
    assert exports.formats(db, ana) == offered
    march = {**PLAYS, "period": {"from": "2026-03-01", "to": "2026-03-18"}}
    wanted = {"kind": "query", "format": "module", "query": march, "title": "Sheet"}
    row = made(db, ana, **wanted, module={"module_id": "sheets", "key": "ods"})
    assert row.status == "queued"
    row = finish(db, dispatched, row)
    assert content(db, ana, row) == b"=1" and (row.filename or "").endswith(".ods")
    assert exports.download(db, ana, row.id)[2] == "application/x-ods"
    assert asked == [("ana", "sheets", "ods", "Sheet", 5)]
    failed = finish(db, dispatched, made(db, ana, **wanted, module={"module_id": "sheets", "key": "bad"}))
    assert failed.error == {"code": "module_failed", "message": "The module didn't answer."}
    monkeypatch.setitem(sys.modules, "sonara.services.insights.extensions", None)  # not installed
    assert exports.formats(db, ana) == []
    with pytest.raises(ValidationFailed):
        made(db, ana, kind="query", format="module", query=PLAYS)


# --- the API --------------------------------------------------------------------------------------------------------------------


def test_the_routes(client: TestClient, app: Any, db: Session, dispatched: Any, some_facts: Any) -> None:
    complete_setup(client)
    ana = h.make_user(db, "ana")
    h.make_user(db, "kid", role="restricted")
    h.days(db, ana, {utcnow().date() - timedelta(days=2): 2})
    api, kid = (login(TestClient(app), name, h.PASSWORD) for name in ("ana", "kid"))
    asked = {"kind": "history", "format": "csv"}
    answer = api.post(f"{URL}/exports", json=asked)
    assert answer.status_code == 201, answer.text
    body = answer.json()
    assert (body["kind"], body["status"], body["job_id"], body["error"]) == ("history", "ready", None, None)
    file = api.get(f"{URL}/exports/{body['id']}/file")
    assert file.status_code == 200 and len(table(file.content)) == 2
    assert file.headers["content-disposition"] == f'attachment; filename="{body["filename"]}"'
    assert (
        file.headers["cache-control"] == "private, no-store"
        and file.headers["x-content-type-options"] == "nosniff"
    )
    assert "sandbox" in file.headers["content-security-policy"]

    slow = api.post(f"{URL}/exports", json={"kind": "query", "format": "pdf", "query": PLAYS})
    assert slow.status_code == 202 and slow.json()["job_id"]
    waiting = api.get(f"{URL}/exports/{slow.json()['id']}/file")
    assert waiting.status_code == 409 and waiting.json()["error"]["details"] == {"status": "queued"}
    listed = api.get(f"{URL}/exports", params={"limit": 1}).json()
    assert (listed["kept_days"], listed["limit"], len(listed["items"])) == (7, 3, 1) and listed["next_cursor"]
    rest = api.get(f"{URL}/exports", params={"limit": 1, "cursor": listed["next_cursor"]}).json()
    assert [i["id"] for i in rest["items"]] == [body["id"]]
    assert api.get(f"{URL}/exports/formats").json() == {"items": []}
    assert api.delete(f"{URL}/exports/{body['id']}").status_code == 204
    assert api.get(f"{URL}/exports/{body['id']}").status_code == 404

    # no insights.use: nothing is made, and nobody else's file is there
    refused = kid.post(f"{URL}/exports", json=asked)
    assert refused.status_code == 403 and kid.get(f"{URL}/exports/{slow.json()['id']}").status_code == 404
    wrong = api.post(f"{URL}/exports", json={**asked, "query": PLAYS, "format": "png"})
    assert wrong.status_code == 422 and wrong.json()["error"]["details"]["fields"].keys() == {
        "query",
        "format",
    }
    token = api.post("/api/v1/me/api-keys", json={"name": "k", "scopes": ["statistics:read"]}).json()["token"]
    bare = ApiClient(TestClient(app)).client
    for method, path in (
        ("GET", "exports"),
        ("POST", "exports"),
        ("GET", f"exports/{slow.json()['id']}/file"),
    ):
        by_key = bare.request(
            method, f"{URL}/{path}", json=asked, headers={"Authorization": f"Bearer {token}"}
        )
        assert by_key.status_code == 403, f"{method} {path}: {by_key.text}"
