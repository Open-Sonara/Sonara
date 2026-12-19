"""Phase 43: what Sonara keeps about a person (``services/insights/held.py``). The first test reads every table there is: when it
fails, somebody added one with a person in it, and the message says which and what is missing. The others check that the
personal export has everything, says what it is, and gives nobody's keys or somebody else's data away."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import LargeBinary, func, inspect, select
from sqlalchemy.orm import Session

import sonara.models
from sonara.core.timeutil import utcnow
from sonara.db.base import Base
from sonara.models import (
    InsightsExport,
    InsightsReport,
    Notification,
    ScheduledTask,
    TransferUsageRecord,
    User,
)
from sonara.services import accounts, privacy
from sonara.services.insights import exports, held, jobs, report_schedule
from sonara.services.insights import privacy as insights_privacy
from tests import insights_helpers as h
from tests.helpers import complete_setup, login
from tests.insights_held_helpers import built, made_from_plays

pytestmark = pytest.mark.integration

NOW = datetime(2026, 6, 10, 12, tzinfo=UTC)


def about_people() -> dict[str, list[str]]:
    """Every table with a person in it → the columns that say who. One that only notes who did something (``created_by_id``,
    set to null when the account goes) isn't about that person."""
    found: dict[str, list[str]] = {}
    for table in Base.metadata.sorted_tables:
        columns = [c.name for c in table.c if c.name in ("user_id", "owner_id", "requester_id") or any(
            fk.column.table.name == "users" and fk.ondelete == "CASCADE" for fk in c.foreign_keys)]  # fmt: skip
        if columns and table.name not in held.NOT_A_PERSON:
            found[table.name] = columns
    return found


def test_every_table_about_a_person_is_covered() -> None:
    missing = sorted(set(about_people()) - set(held.TABLES))
    assert not missing, (
        f"These tables are about a person and have no line in services/insights/held.py TABLES: {', '.join(missing)}. Say there "
        "what deleting listening history does with each, where it is in GET /me/export (or why it isn't), and, when it is "
        "Insights', what “Delete all my analytics” does with it."
    )
    gone = sorted(set(held.TABLES) - set(Base.metadata.tables))
    assert not gone, f"held.py names tables that don't exist: {', '.join(gone)}"


def test_every_table_goes_with_the_account() -> None:
    """The foreign key deletes the rows, or takes the person out of them; the few without one say who does it."""
    for name, columns in about_people().items():
        table = Base.metadata.tables[name]
        for column in (table.c[c] for c in columns):
            rules = {
                fk.ondelete
                for fk in column.foreign_keys
                if fk.column.table.name == "users" or fk.column.table.name in held.TABLES
            }
            if not rules:
                assert name in held.BY_HAND or column.name != held.TABLES[name].person, (
                    f"{name}.{column.name} has no foreign key to users: deleting an account leaves its rows (held.BY_HAND)"
                )
                continue
            assert rules <= {"CASCADE", "SET NULL"}, f"{name}.{column.name}: {rules}"
            if rules == {"SET NULL"} and column.name == held.TABLES[name].person:
                assert name in LOSES_THE_PERSON, (
                    f"{name} keeps its rows when the account goes: is that meant?"
                )


LOSES_THE_PERSON = {
    "acquisition_log": "the server's downloads, without who asked",
    "blend_members": "a former participant, without their name",
    "lyrics_contributions": "sent to LRCLIB under nobody's name",
    "migration_jobs": "the server's imports",
    "migration_user_mappings": "which account of another server it was",
    "recording_relationship_reviews": "a decision about the library",
    "vault_recycle_bin": "emptied by deletions.user_deleted",
    "vault_revisions": "state without its owner, deleted by the Vault's retention",
}


def test_what_deleting_history_does_is_what_the_list_says() -> None:
    followed = {t for f in insights_privacy.followers().values() for t in f.tables} | set(
        insights_privacy.CORE
    )
    said = {name for name, line in held.TABLES.items() if line.history == held.GOES}
    people = set(about_people())
    assert said - followed == set(), "held.py says these go with the history, but nothing deletes them"
    assert (followed & people) - said == set(), "deleting history changes these, but held.py says they stay"
    assert all(line.history for line in held.TABLES.values())


def test_what_delete_all_my_analytics_does_is_what_the_list_says() -> None:
    followed = {t for _, tables, _, _ in insights_privacy.analytics_followers().values() for t in tables}
    ticked = {inspect(m).local_table.name for m in insights_privacy.SETUP}
    said = {name: line.analytics for name, line in held.TABLES.items() if line.analytics}
    assert {n for n, a in said.items() if a == held.GOES} == followed & set(held.TABLES)
    assert {n for n, a in said.items() if a == "ticked"} == ticked
    ours = {t for t in about_people() if t.startswith("insights_")}
    assert ours <= set(said), "an Insights table that “Delete all my analytics” doesn't know"


def test_the_export_says_where_everything_is(db: Session) -> None:
    for name, line in held.TABLES.items():
        if line.export is None:
            assert line.without, f"{name} isn't in the export: say why"
            continue
        assert line.export.split(".")[0] in held.SECTIONS, (
            f"{name}: describe {line.export!r} in held.SECTIONS"
        )
    places = [line.export for line in held.TABLES.values() if line.export and "." in line.export]
    assert len(places) == len(set(places))
    user = h.make_user(db, "ana")
    data = json.loads("".join(privacy.export(db, user.id)))
    sections = set(data) - {"format", "version", "exported_at", "readme"}
    assert sections == set(held.SECTIONS) == set(data["readme"]["sections"])
    for place in places:
        group, name = place.split(".")
        assert data[group][name] == [] or name == "data_checks", place


def test_nothing_that_signs_somebody_in_is_exported() -> None:
    """Also for a table that is added tomorrow: what it is called or kept as decides."""
    for line in held.TABLES.values():
        for column in held.columns(line):
            assert not isinstance(column.type, LargeBinary), f"{line.table}.{column.name}"
            assert not re.search("token|secret|password|hash|encrypted|csrf", column.name), (
                f"{line.table}.{column.name}"
            )
            assert column.name != line.person
        unknown = set(line.leave) - set(Base.metadata.tables[line.table].c.keys())
        assert not unknown, f"{line.table} has no {unknown}"
    settings = {"url": "https://me:pw@host/x", "api_token": "x", "nested": [{"Password": "y", "name": "z"}]}
    assert held._without_secrets(settings) == {"url": None, "nested": [{"name": "z"}]}


def fill(db: Session, user: User, other: User) -> dict[str, Any]:
    library = h.small_library(db)
    song = library["Alpha 1"]
    h.listen(db, user, h.Listen(song, NOW - timedelta(days=3)), h.Listen(song, NOW - timedelta(days=2)))
    made_from_plays(db, user, other, song, NOW)
    built(db, user)
    db.add(Notification(user_id=user.id, category="system", title="Hello", body="", data={}))
    db.commit()
    return {"song": song}


def test_the_export_has_it_all_and_nobody_elses(db: Session, app: Any, client: Any) -> None:
    complete_setup(client)
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    fill(db, ana, ben)
    keys = [bytes(v).hex() for v in db.scalars(select(sonara.models.InsightsLink.token_hash))]
    answer = login(TestClient(app), "ana", h.PASSWORD).get("/api/v1/me/export")
    assert answer.status_code == 200
    data = json.loads(answer.text)

    insights = data["insights"]
    assert {name: len(rows) for name, rows in insights.items()} == {
        "dashboards": 1, "reports": 1, "filters": 1, "card_designs": 1, "finished_reports": 1, "cards": 1, "files": 1,
        "shares": 1, "links": 1, "public_page": 1, "achievements": 1, "data_checks": 1,
    }  # fmt: skip
    assert insights["dashboards"][0]["name"] == "Mine" and insights["filters"][0]["tree"] == {"all": []}
    assert insights["finished_reports"][0]["data"]["answers"][0]["result"]["totals"] == {"plays": 1}
    assert insights["public_page"][0]["config"] == {"top_artists": True}
    # copies that were shared are named, their content is in the history they were counted from
    assert "data" not in insights["shares"][0] and "snapshot" not in insights["links"][0]
    assert [w["name"] for w in data["access"]["widgets"]] == ["Blog", "Blog"]
    assert len(data["access"]["sign_ins"]) == 1 and "csrf_token" not in data["access"]["sign_ins"][0]
    assert data["rewind"]["quizzes"][0]["questions"] == [{"q": "Which of these?"}]
    assert [n["title"] for n in data["notifications"]["received"]] == ["Hello"]
    assert len(data["listening_history"]) == 2 and data["preference_changes"]
    assert not any(key in answer.text for key in keys) and "token_hash" not in answer.text
    assert str(ana.id) not in json.dumps(insights)  # whose it is is said once, at the top

    nobody = json.loads(login(TestClient(app), "ben", h.PASSWORD).get("/api/v1/me/export").text)
    assert all(rows == [] for rows in nobody["insights"].values())
    assert "Alpha" not in json.dumps(nobody) and "Mine" not in json.dumps(nobody)


def test_a_workflows_keys_stay_here(db: Session) -> None:
    from sonara.models import FlowWorkflow

    ana = h.make_user(db, "ana")
    draft = {
        "nodes": [
            {
                "id": "a",
                "type": "http.request",
                "config": {"url": "https://example.org", "auth_token": "s3cret"},
            }
        ]
    }
    db.add(FlowWorkflow(owner_id=ana.id, scope="personal", name="Call home", draft=draft))
    db.commit()
    text = "".join(privacy.export(db, ana.id))
    [workflow] = json.loads(text)["automations"]["workflows"]
    assert workflow["name"] == "Call home" and workflow["draft"]["nodes"][0]["config"] == {
        "url": "https://example.org"
    }
    assert "s3cret" not in text


def test_somebody_with_a_limited_library_gets_no_names_of_the_rest(db: Session) -> None:
    from sonara.models import SubsonicBookmark
    from sonara.services import restrictions

    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    song = fill(db, ana, ben)["song"]
    hidden = h.song(db, "Rude song", artist="Gamma", explicit=True)
    db.add_all([SubsonicBookmark(user_id=ana.id, track_id=t.id, position_ms=1000) for t in (song, hidden)])
    ana.restrictions = {"hide_explicit": True}
    db.commit()
    restrictions.apply(db, ana)
    data = json.loads("".join(privacy.export(db, ana.id)))
    assert [b["recording"]["title"] for b in data["queue"]["bookmarks"]] == ["Alpha 1"]
    # stored results may name what they can't see now: the plays they were counted from are in the file
    assert (
        data["insights"]["cards"] == data["insights"]["finished_reports"] == data["rewind"]["quizzes"] == []
    )
    assert data["insights"]["dashboards"] and "Rude song" not in json.dumps(data)
    assert data["account"]["restrictions"] == {"hide_explicit": True}


def test_months_that_were_summarized_are_in_the_export(db: Session) -> None:
    """Their single plays are gone, so this is the only place that still has them."""
    from sonara.services.timemachine import sealing

    ana = h.make_user(db, "ana")
    library = h.small_library(db)
    h.listen(
        db, ana, *(h.Listen(library["Alpha 1"], datetime(2026, 1, day, 12, tzinfo=UTC)) for day in (3, 3, 9))
    )
    h.rebuild_now(db, ana, now=NOW)
    before = json.loads("".join(privacy.export(db, ana.id)))
    assert before["summarized_listening"] == {"months": [], "days": [], "hours": [], "sessions": []}
    sealing.seal(db, ana, date(2026, 1, 1))
    db.commit()
    data = json.loads("".join(privacy.export(db, ana.id)))
    assert data["listening_history"] == []
    [month] = data["summarized_listening"]["months"]
    assert (month["month"], month["plays"], month["recording"]["title"]) == ("2026-01-01", 3, "Alpha 1")
    assert [(d["day"], d["plays"]) for d in data["summarized_listening"]["days"]] == [
        ("2026-01-03", 2),
        ("2026-01-09", 1),
    ]
    assert sum(x["plays"] for x in data["summarized_listening"]["hours"]) == 3


def test_a_large_export_is_written_piece_by_piece(db: Session) -> None:
    ana = h.make_user(db, "ana")
    db.add_all(
        Notification(user_id=ana.id, category="system", title=f"Number {n}", body="x" * 200, data={})
        for n in range(2500)
    )
    db.commit()
    pieces = list(privacy.export(db, ana.id))
    assert max(len(p) for p in pieces) < 20_000  # the readme is the largest
    data = json.loads("".join(pieces))
    assert len({n["title"] for n in data["notifications"]["received"]}) == 2500


def test_deleting_an_account_takes_what_no_row_reaches(db: Session) -> None:
    """Files, schedules, and every row: nothing with the person's id is left in any table."""
    admin, ana, ben = h.make_user(db, "root", role="admin"), h.make_user(db, "ana"), h.make_user(db, "ben")
    fill(db, ana, ben)
    db.execute(InsightsReport.__table__.update().values(schedule={"mode": "daily", "time": "06:00"}))
    db.commit()
    report = db.scalars(select(InsightsReport)).one()
    report_schedule.sync(db, report)
    db.add(TransferUsageRecord(day=date(2026, 6, 1), user_id=ana.id, media_type="audio", traffic_class="interactive",
                               delivery="local", network="local", exact_bytes=10, estimated_bytes=0, requests=1, presigns=0))  # fmt: skip
    db.commit()
    folder = exports.folder(db.scalars(select(InsightsExport.id)).one())
    assert folder.is_dir() and db.scalar(select(func.count()).select_from(ScheduledTask).where(
        ScheduledTask.task_name == report_schedule.TASK)) == 1  # fmt: skip
    user_id = ana.id
    accounts.delete_user(db, ana, actor=admin)
    db.commit()
    assert not folder.exists()
    assert not db.scalars(select(ScheduledTask).where(ScheduledTask.task_name == report_schedule.TASK)).all()
    left = []
    for table in Base.metadata.sorted_tables:
        for column in table.c:
            if "UUID" in str(column.type).upper() and "ARRAY" not in str(column.type).upper() and db.scalar(
                select(func.count()).select_from(table).where(column == user_id)
            ):  # fmt: skip
                left.append(f"{table.name}.{column.name}")
    assert left == []
    assert jobs.active(db, f"recount:{uuid.uuid4()}") is None and utcnow()
