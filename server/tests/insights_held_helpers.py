"""Phase 43, IP: one of each thing that Sonara makes from a person's plays or keeps about them in Insights, for the tests of
deleting, exporting and restoring it."""

from __future__ import annotations

import secrets
import uuid
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, inspect, select
from sqlalchemy.orm import Session

from sonara.models import (
    InsightsAchievement,
    InsightsAchievementState,
    InsightsCard,
    InsightsCardDesign,
    InsightsCheck,
    InsightsDashboard,
    InsightsExport,
    InsightsFilter,
    InsightsJob,
    InsightsLedgerEntry,
    InsightsLink,
    InsightsProfile,
    InsightsReport,
    InsightsReportRun,
    InsightsShare,
    MusicVideo,
    PreferenceChange,
    RewindQuiz,
    ScrobbleAccount,
    ScrobbleItem,
    TimeMachineShare,
    Track,
    TrackVideoLink,
    User,
    VideoPlay,
    WidgetToken,
)
from sonara.services.insights import exports

FROM_PLAYS: dict[str, Any] = {
    "report_runs": InsightsReportRun,
    "exports": InsightsExport,
    "shares": InsightsShare,
    "links": InsightsLink,
    "quizzes": RewindQuiz,
    "timemachine_shares": TimeMachineShare,
    "cards": InsightsCard,
    "achievements": InsightsAchievement,
    "ledger": InsightsLedgerEntry,
    "video_plays": VideoPlay,
    "preference_changes": PreferenceChange,
    "scrobbles": ScrobbleItem,
}
BUILT = (InsightsDashboard, InsightsReport, InsightsFilter, InsightsCardDesign)


def made_from_plays(db: Session, user: User, other: User, song: Track, at: datetime) -> dict[str, uuid.UUID]:
    """One of each thing in :data:`FROM_PLAYS`, made at ``at`` about plays of ``song``. ``other`` is who was shared with."""
    when = {"created_at": at}
    first, last = (at - timedelta(days=15)).date().isoformat(), at.date().isoformat()
    counted = {"first": first, "last": last, "plays": 1}
    answer = {"id": "a", "type": "stat", "title": "Plays", "state": "ready", "query": {"dataset": "history_days"},
              "result": {"period": {"from": first, "to": last}, "comparison": None, "totals": {"plays": 1}},
              "module": None, "error": None}  # fmt: skip
    export = InsightsExport(
        user_id=user.id, kind="query", format="csv", status="ready", filename="a.csv", **when
    )
    account = ScrobbleAccount(user_id=user.id, service="listenbrainz", external_user=uuid.uuid4().hex,
                              credentials_encrypted=b"x", plays_from=at - timedelta(days=400))  # fmt: skip
    video = MusicVideo(title="Alpha, the video", source_kind="youtube", source_ref=uuid.uuid4().hex[:11])
    db.add_all([export, account, video])
    db.flush()
    made: dict[str, Any] = {
        "report_runs": InsightsReportRun(user_id=user.id, title="May", status="ready", calculation_version=1,
                                         data={"answers": [answer]}, **when),
        "exports": export,
        "shares": InsightsShare(user_id=user.id, kind="report", title="May", data=counted, role="member", **when),
        "links": InsightsLink(user_id=user.id, kind="report", token_hash=secrets.token_bytes(32), snapshot=counted,
                              **when),
        "quizzes": RewindQuiz(user_id=user.id, difficulty="easy", questions=[{"q": "Which of these?"}], **when),
        "timemachine_shares": TimeMachineShare(user_id=user.id, subject_kind="comparison", recipient_user_id=other.id,
                                               snapshot={"plays": 1}, title="May", **when),
        "cards": InsightsCard(user_id=user.id, kind="top_artists", title="May", data={"content": counted},
                              first_day=date.fromisoformat(first), last_day=date.fromisoformat(last), **when),
        "achievements": InsightsAchievement(user_id=user.id, key="favorite_again", subject_key=str(song.id),
                                            reached_on=(at - timedelta(days=5)).date(), **when),
        "ledger": InsightsLedgerEntry(user_id=user.id, kind="achievement", subject_key=f"favorite_again:{song.id}", **when),
        "preference_changes": PreferenceChange(user_id=user.id, kind="liked", entity_type="track", entity_id=song.id,
                                               track_id=song.id, occurred_at=at),
        "scrobbles": ScrobbleItem(account_id=account.id, kind="play", event_id=uuid.uuid4().hex, track_id=song.id,
                                  started_at=at, expires_at=at + timedelta(days=14), payload={}),
    }  # fmt: skip
    db.add_all(made.values())
    db.add(TrackVideoLink(track_id=song.id, video_id=video.id, status="confirmed"))
    db.add(VideoPlay(video_id=video.id, user_id=user.id, plays=2, last_at=at))
    db.flush()
    folder = exports.folder(export.id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.csv").write_text("day,plays\n2026-05-01,1\n", encoding="utf-8")
    return {name: row.id for name, row in made.items()}


def built(db: Session, user: User) -> None:
    """What the person set up: a dashboard, a report with a schedule, a filter, the public page."""
    db.add_all([
        InsightsDashboard(user_id=user.id, name="Mine"),
        InsightsReport(user_id=user.id, name="Every month"),
        InsightsFilter(user_id=user.id, name="Only jazz", dataset="history", tree={"all": []}),
        InsightsCardDesign(user_id=user.id, name="Dark"),
        InsightsAchievementState(user_id=user.id, data={"favorite_artist": "x"}),
        WidgetToken(user_id=user.id, kind="insights_card", name="Blog", prefix="ins_1", token_hash=secrets.token_bytes(32)),
        WidgetToken(user_id=user.id, kind="now_playing", name="Blog", prefix="np_1", token_hash=secrets.token_bytes(32)),
        InsightsProfile(user_id=user.id, visibility="public", config={"top_artists": True}),
        InsightsCheck(user_id=user.id, check_key="sums", found=1),
        InsightsJob(user_id=user.id, kind="query", status="completed", result={"rows": 3}),
    ])  # fmt: skip
    db.flush()


def count(db: Session, model: Any, user: User) -> int:
    return db.scalar(select(func.count()).select_from(model).where(model.user_id == user.id)) or 0


def left(db: Session, user: User) -> set[str]:
    """The things of :data:`FROM_PLAYS` that are still there with what they said: a share that ended, or a quiz without
    its questions, isn't."""
    db.expire_all()
    out: set[str] = set()
    for name, model in FROM_PLAYS.items():
        if name == "scrobbles":
            mine = model.account_id.in_(select(ScrobbleAccount.id).where(ScrobbleAccount.user_id == user.id))
        else:
            mine = model.user_id == user.id
        for row in db.scalars(select(model).where(mine)):
            if getattr(row, "revoked_at", None) is not None:
                assert not (getattr(row, "data", None) or getattr(row, "snapshot", None)), (
                    f"{name}: numbers stayed"
                )
                continue
            out.add(name)
    return out


def table_names() -> set[str]:
    return {inspect(model).local_table.name for model in (*FROM_PLAYS.values(), *BUILT)}
