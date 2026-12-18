"""Phase 43, IP: what was made from deleted plays goes with them, and "Delete all my analytics" takes what Insights keeps
about a person and leaves the history and what they built."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    DiscoveryCandidate,
    ExternalRecording,
    InsightsAchievementState,
    InsightsCheck,
    InsightsDashboard,
    InsightsFilter,
    InsightsJob,
    InsightsProfile,
    InsightsReport,
    ListeningEvent,
    Notification,
    TimeMachineLedger,
    User,
    UserPreferences,
    VaultDeletionRecord,
    WidgetToken,
)
from sonara.services.insights import exports, jobs, preferences, privacy
from sonara.services.insights.selection import Selection
from sonara.services.vault import deletions
from tests import insights_held_helpers as held
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.insights_helpers import Listen

pytestmark = pytest.mark.integration
DATA = "/api/v1/insights/data"
EVERYTHING = set(held.FROM_PLAYS)


@pytest.fixture
def two(db: Session) -> dict[str, Any]:
    """Ana and Ben each played Alpha ten days ago and Beta two days ago; everything was made five days ago."""
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    alpha, beta = h.song(db, "Alpha", artist="One"), h.song(db, "Beta", artist="Two")
    now = utcnow().replace(microsecond=0)
    for user in (ana, ben):
        h.listen(db, user, Listen(alpha, now - timedelta(days=10)), Listen(beta, now - timedelta(days=2)))
    ids = held.made_from_plays(db, ana, ben, alpha, now - timedelta(days=5))
    held.made_from_plays(db, ben, ana, alpha, now - timedelta(days=5))
    db.commit()
    return {"ana": ana, "ben": ben, "alpha": alpha, "beta": beta, "now": now, "ids": ids}


# --- with the plays -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("chosen", "stays"), [
    ("everything", set()),
    ("ten days", set()),
    # Beta was played after everything was made: nothing can know of it
    ("last days", EVERYTHING),
    ("beta", EVERYTHING),
    # likes, videos and plays to be sent that aren't about the song stay; here all of them are
    ("alpha", set()),
    # nobody played it: nothing made from plays changes
    ("unplayed", EVERYTHING),
])  # fmt: skip
def test_what_was_made_from_deleted_plays_goes(
    db: Session, two: dict[str, Any], chosen: str, stays: set[str]
) -> None:
    ana, now = two["ana"], two["now"]
    selection = {
        "everything": Selection(),
        "ten days": Selection(since=now - timedelta(days=11)),
        "last days": Selection(since=now - timedelta(days=3)),
        "alpha": Selection(tracks=(two["alpha"].id,)),
        "beta": Selection(tracks=(two["beta"].id,)),
        "unplayed": Selection(tracks=(h.song(db, "Gamma", artist="Three").id,)),
    }[chosen]
    file = exports.folder(two["ids"]["exports"]) / "a.csv"

    shown = privacy.preview(db, ana, selection)
    db.commit()
    assert held.left(db, ana) == EVERYTHING and file.exists()  # a preview takes nothing
    counts = {a["code"]: a["count"] for a in shown.also}
    for name in EVERYTHING - {"ledger"}:
        assert counts[name] == (0 if name in stays else 1), name

    done = privacy.delete(db, ana, selection)
    db.commit()
    assert {a["code"]: a["count"] for a in done.also} == counts  # it was as the preview said
    assert held.left(db, ana) == stays
    assert file.exists() == ("exports" in stays)
    assert held.left(db, two["ben"]) == EVERYTHING


def _answer(name: str, dataset: str, days: tuple[int, int], earlier: tuple[int, int] | None, now: Any) -> dict[str, Any]:  # fmt: skip
    """What a report keeps of one widget: counted from ``days`` ago to ``days`` ago, compared with ``earlier``."""

    def span(ago: tuple[int, int]) -> dict[str, str]:
        return {"from": (now - timedelta(days=ago[0])).date().isoformat(),
                "to": (now - timedelta(days=ago[1])).date().isoformat()}  # fmt: skip

    compared = {"period": span(earlier), "enough_data": True, "same_part": False} if earlier else None
    return {"id": name, "type": "stat", "title": name, "state": "ready", "query": {"dataset": dataset}, "module": None,
            "result": {"period": span(days), "comparison": compared, "rows": []}, "error": None}  # fmt: skip


def test_a_finished_report_loses_what_it_counted_from_deleted_plays(db: Session, two: dict[str, Any]) -> None:
    """Alpha was played ten days ago. What was counted from that day goes, also as the time that is compared with, and what
    a module said. Other days, the library and texts stay, and so does a report without anything of that day."""
    ana, now = two["ana"], two["now"]
    db.execute(delete(held.InsightsReportRun))
    module = {
        **_answer("module", "", (3, 1), None, now),
        "result": None,
        "module": {"text": "You like Alpha"},
    }
    text = {**_answer("text", "", (3, 1), None, now), "result": None, "query": None}
    answers = [_answer("that day", "history_days", (12, 8), None, now), _answer("compared", "history_days", (4, 1), (12, 8), now),
               _answer("later", "history_days", (4, 1), (7, 5), now), _answer("library", "growth", (12, 8), None, now),
               module, text]  # fmt: skip
    for title, kept, keep in (("May", answers, True), ("Later", [answers[2], text], False),
                              ("Only that day", [answers[0], text], True)):  # fmt: skip
        db.add(held.InsightsReportRun(user_id=ana.id, title=title, status="ready", calculation_version=1, keep=keep,
                                      scope="administrative", data={"answers": kept, "config": {}}))  # fmt: skip
    db.commit()
    done = privacy.delete(db, ana, Selection(tracks=(two["alpha"].id,)))
    db.commit()
    assert [a["count"] for a in done.also if a["code"] == "report_runs"] == [2]
    runs = {
        r.title: r
        for r in db.scalars(select(held.InsightsReportRun).where(held.InsightsReportRun.user_id == ana.id))
    }
    assert set(runs) == {"May", "Later"}  # nothing was left of the third
    states = {a["id"]: (a["state"], (a["error"] or {}).get("code")) for a in runs["May"].data["answers"]}
    gone = ("failed", "history_deleted")
    assert states == {"that day": gone, "compared": gone, "later": ("ready", None), "library": ("ready", None),
                      "module": gone, "text": ("ready", None)}  # fmt: skip
    assert "Alpha" not in str(runs["May"].data) and runs["May"].data["config"] == {}
    assert [w["widget"] for w in runs["May"].warnings] == ["that day", "compared", "module"]
    assert runs["Later"].data["answers"] == [answers[2], text] and runs["Later"].warnings == []


def test_a_finished_quiz_keeps_its_result_without_the_questions(db: Session, two: dict[str, Any]) -> None:
    ana = two["ana"]
    quiz = db.scalars(select(held.RewindQuiz).where(held.RewindQuiz.user_id == ana.id)).one()
    quiz.finished_at, quiz.score = two["now"] - timedelta(days=5), 300
    db.commit()
    privacy.delete(db, ana, Selection())
    db.commit()
    db.refresh(quiz)
    assert (quiz.score, quiz.questions) == (300, [{"gone": True}])
    assert privacy.preview(db, ana, Selection()).also[0]["count"] >= 0
    assert "quizzes" not in {a["code"] for a in privacy.preview(db, ana, Selection()).also if a["count"]}


def _said(db: Session, user: User, at: Any) -> None:
    """Discover's suggestions, Time Machine's notifications and the checks of the data, all made at ``at``."""
    wanted = ExternalRecording(title="Wanted", artists=["Band"], title_key="wanted", artist_key=user.username)
    db.add(wanted)
    db.flush()
    db.add_all([
        DiscoveryCandidate(user_id=user.id, recording_id=wanted.id, section="recommended_tracks", generated_at=at,
                           reasons=[{"code": "artist_you_play"}]),
        DiscoveryCandidate(user_id=user.id, recording_id=wanted.id, section=privacy.DECIDED[0], generated_at=at),
        Notification(user_id=user.id, category="timemachine", title="On this day", data={"event": "memories_today"}, created_at=at),
        Notification(user_id=user.id, category="timemachine", title="Ready", data={"event": "import_done"}, created_at=at),
        TimeMachineLedger(user_id=user.id, kind="memories_today", subject_key="2026-05-01", period_key="2026-05-01", due_at=at, notification={"title": "x"}),
        InsightsCheck(user_id=user.id, check_key="sums", found=1),
    ])  # fmt: skip
    db.commit()


def _still(db: Session, user: User) -> tuple[list[str], list[str], int, int]:
    db.expire_all()
    sections = list(
        db.scalars(select(DiscoveryCandidate.section).where(DiscoveryCandidate.user_id == user.id))
    )
    notices = [
        n.data["event"] for n in db.scalars(select(Notification).where(Notification.user_id == user.id))
    ]
    held_back = db.scalars(select(TimeMachineLedger).where(TimeMachineLedger.user_id == user.id)).all()
    return sorted(sections), sorted(notices), sum(row.notification is not None for row in held_back), held.count(db, InsightsCheck, user)  # fmt: skip


def test_suggestions_notices_and_checks_go_too(db: Session, two: dict[str, Any]) -> None:
    """Suggestions name what somebody plays, so they go with any deletion; a notification only when it was sent since the
    first deleted play. What says nothing about plays stays, and so does another person's."""
    ana, ben, now = two["ana"], two["ben"], two["now"]
    for user in (ana, ben):
        _said(db, user, now - timedelta(days=5))
    before = _still(db, ana)
    assert before == (["original_recordings", "recommended_tracks"], ["import_done", "memories_today"], 1, 1)

    nobody = Selection(tracks=(h.song(db, "Gamma", artist="Three").id,))
    privacy.delete(db, ana, nobody)
    db.commit()
    assert _still(db, ana) == before

    beta = Selection(tracks=(two["beta"].id,))  # played after the notification was sent
    counts = {a["code"]: a["count"] for a in privacy.preview(db, ana, beta).also}
    assert (counts["suggestions"], counts["notices"]) == (1, 0)
    privacy.delete(db, ana, beta)
    db.commit()
    assert _still(db, ana) == (["original_recordings"], ["import_done", "memories_today"], 0, 0)

    counts = {a["code"]: a["count"] for a in privacy.preview(db, ana, Selection()).also}
    assert (counts["suggestions"], counts["notices"]) == (0, 1)
    privacy.delete(db, ana, Selection())
    db.commit()
    assert _still(db, ana) == (["original_recordings"], ["import_done"], 0, 0)
    assert _still(db, ben) == before


def test_a_like_of_another_song_stays(db: Session, two: dict[str, Any]) -> None:
    ana, beta = two["ana"], two["beta"]
    db.add(held.PreferenceChange(user_id=ana.id, kind="liked", entity_type="track", entity_id=beta.id,
                                 track_id=beta.id, occurred_at=two["now"] - timedelta(days=9)))  # fmt: skip
    db.commit()
    privacy.delete(db, ana, Selection(tracks=(two["alpha"].id,)))
    db.commit()
    left = db.scalars(
        select(held.PreferenceChange.track_id).where(held.PreferenceChange.user_id == ana.id)
    ).all()
    assert left == [beta.id]


# --- "Delete all my analytics" ----------------------------------------------------------------------------------------------

ANALYTICS = {"report_runs", "exports", "shares", "links", "cards", "achievements", "ledger"}


def _plays(db: Session, user: User) -> int:
    return held.count(db, ListeningEvent, user)


@pytest.mark.parametrize("dashboards", [False, True])
def test_all_analytics_go_and_the_history_stays(db: Session, two: dict[str, Any], dashboards: bool) -> None:
    ana, ben = two["ana"], two["ben"]
    for user in (ana, ben):
        held.built(db, user)
    h.set_preferences(db, ana, default_period="year", diversity_score=True, record_outcomes=False,
                      achievements=False)  # fmt: skip
    db.commit()
    jobs.create_or_get(db, "query", user_id=ana.id, job_key=f"query:{ana.id}:x", params={})
    db.commit()

    shown = privacy.preview_analytics(db, ana, dashboards=dashboards)
    db.commit()
    assert held.left(db, ana) == EVERYTHING
    counts = {a["code"]: a["count"] for a in shown.also}
    assert {k: v for k, v in counts.items() if v} == {
        "report_runs": 1, "exports": 1, "shares": 1, "links": 1, "profile": 1, "cards": 1, "embeds": 1,
        "achievements": 1, **({"dashboards": 4} if dashboards else {})}  # fmt: skip
    notes = {n["code"]: n["count"] for n in shown.notes}
    assert notes == ({"history_stays": None} if dashboards else {"history_stays": None, "dashboards_stay": 4})

    done = privacy.delete_analytics(db, ana, dashboards=dashboards)
    db.commit()
    assert {a["code"]: a["count"] for a in done.also} == counts
    assert held.left(db, ana) == EVERYTHING - ANALYTICS
    assert not exports.folder(two["ids"]["exports"]).exists()
    assert _plays(db, ana) == 2
    for model in held.BUILT:
        assert held.count(db, model, ana) == (0 if dashboards else 1)
    for model in (InsightsProfile, InsightsCheck, InsightsAchievementState):
        assert held.count(db, model, ana) == 0
    assert db.scalars(select(WidgetToken.kind).where(WidgetToken.user_id == ana.id)).all() == ["now_playing"]
    assert held.count(db, InsightsJob, ana) == 0  # or a waiting one would store its answer after this

    # what may be recorded stays as they chose; the rest is as on the first day
    wanted = preferences.get(db, ana)
    assert (wanted.default_period, wanted.diversity_score) == ("last_30", False)
    assert (wanted.record_outcomes, wanted.achievements) == (False, False)

    assert held.left(db, ben) == EVERYTHING
    for model in (*held.BUILT, InsightsProfile, InsightsCheck):
        assert held.count(db, model, ben) == 1
    record = db.scalars(select(VaultDeletionRecord)).one()
    assert record.kind == "insights_data"
    assert set(record.subject) == {"user_id", "before", "dashboards"}


@pytest.mark.parametrize("replaced", [True, False])
def test_after_a_restore_they_go_again(db: Session, two: dict[str, Any], replaced: bool) -> None:
    """The backup's rows are there again; what was made after the deletion isn't touched."""
    ana, ben = two["ana"], two["ben"]
    started = utcnow() - timedelta(minutes=1)
    privacy.delete_analytics(db, ana, dashboards=False)
    db.commit()
    held.made_from_plays(db, ana, ben, two["alpha"], two["now"] - timedelta(days=5))
    held.built(db, ana)
    db.add(held.InsightsReportRun(user_id=ana.id, title="Later", status="ready", calculation_version=1,
                                  created_at=utcnow() + timedelta(minutes=1)))  # fmt: skip
    h.set_preferences(db, ana, default_period="year")
    db.commit()

    deletions.reapply(db, since=started, replaced=replaced)
    db.commit()
    db.expire_all()
    titles = db.scalars(
        select(held.InsightsReportRun.title).where(held.InsightsReportRun.user_id == ana.id)
    ).all()
    assert titles == ["Later"]
    assert held.left(db, ana) - {"report_runs"} == EVERYTHING - ANALYTICS
    assert held.count(db, InsightsDashboard, ana) == held.count(db, InsightsFilter, ana) == 1
    assert preferences.get(db, ana).default_period == ("last_30" if replaced else "year")
    assert _plays(db, ana) == 2 and held.left(db, ben) == EVERYTHING


# --- the routes --------------------------------------------------------------------------------------------------------------


@pytest.fixture
def api(client: TestClient, app: Any, db: Session) -> ApiClient:
    complete_setup(client)
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    song = h.song(db, "Alpha", artist="One")
    h.listen(db, ana, Listen(song, utcnow() - timedelta(days=10)))
    held.made_from_plays(db, ana, ben, song, utcnow() - timedelta(days=5))
    held.built(db, ana)
    db.commit()
    return login(TestClient(app), "ana", h.PASSWORD)


@pytest.mark.parametrize("on", [True, False])
def test_the_routes_also_while_insights_is_off(api: ApiClient, db: Session, on: bool) -> None:
    h.set_settings(db, enabled=on)
    db.commit()
    answer = api.get(f"{DATA}/deletion")
    assert answer.status_code == 200, answer.text
    shown = answer.json()
    assert shown["preview"] and not shown["dashboards"]
    assert {"code": "report_runs", "count": 1, "text": "1 finished report"} in shown["also"]
    assert "dashboards_stay" in [n["code"] for n in shown["stays"]]
    assert "downloaded" in shown["downloaded_files"]
    assert held.count(db, InsightsReport, db.scalars(select(User).where(User.username == "ana")).one()) == 1

    gone = api.delete(DATA, params={"dashboards": "true"})
    assert gone.status_code == 200, gone.text
    assert not gone.json()["preview"] and gone.json()["dashboards"]
    again = api.get(f"{DATA}/deletion", params={"dashboards": "true"}).json()
    assert all(a["count"] == 0 for a in again["also"])


def test_nobody_without_an_account(client: TestClient) -> None:
    assert client.get(f"{DATA}/deletion").status_code == 401
    assert client.delete(DATA).status_code in (401, 403)


def test_someone_who_never_used_it(db: Session) -> None:
    ana = h.make_user(db, "ana")
    found = privacy.delete_analytics(db, ana, dashboards=True)
    db.commit()
    assert all(a["count"] == 0 for a in found.also)
    assert (
        db.get(UserPreferences, ana.id) is None
        or preferences.get(db, ana) == preferences.InsightsPreferences()
    )
    assert db.scalar(select(InsightsJob.id).where(InsightsJob.user_id == ana.id)) is None
