"""Phase 43: the ``insights`` settings group and a person's Insights preferences."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import User, UserPreferences
from sonara.services.insights import config, preferences
from tests.helpers import complete_setup


def test_the_group_is_saved_and_the_cached_copy_follows(client: TestClient, db: Session) -> None:
    api = complete_setup(client)
    assert config.settings(db).play_min_seconds == 30 and config.enabled(db)
    body = api.get("/api/v1/settings").json()["insights"]
    body["play_min_seconds"] = 20
    body["retention"]["raw_plays"] = 800
    assert api.put("/api/v1/settings/insights", json=body).status_code == 200
    db.expire_all()
    assert config.settings(db).play_min_seconds == 20 and config.settings(db).retention.raw_plays == 800
    body["retention"]["raw_plays"] = (
        10  # a year and a month is the least: Rewind and comparisons need single plays
    )
    assert api.put("/api/v1/settings/insights", json=body).status_code == 422


def test_preferences_survive_the_general_preferences_route(client: TestClient, db: Session) -> None:
    api = complete_setup(client)
    user = db.scalars(select(User)).one()
    assert preferences.get(db, user).default_period == "last_30"
    stored = preferences.update(db, user, {"default_period": "year", "diversity_score": True})
    assert stored.diversity_score and preferences.get(db, user).default_period == "year"
    db.commit()
    general = api.get("/api/v1/me/preferences").json()
    general["preferences"] = {"insights": {"default_period": "week"}, "density": "compact"}
    general = {
        k: v for k, v in general.items() if k in {"theme", "accent_color", "streaming_quality", "preferences"}
    }
    assert api.put("/api/v1/me/preferences", json=general).status_code == 200
    db.expire_all()
    assert preferences.get(db, user).default_period == "year"
    with pytest.raises(ValidationFailed):
        preferences.update(db, user, {"default_period": "eternity"})
    row = db.get(UserPreferences, user.id)
    assert row is not None
    row.preferences = {"insights": {"default_period": "eternity", "achievements": False}}
    db.flush()
    read = preferences.get(db, user)  # a value that no longer validates falls back alone
    assert read.default_period == "last_30" and read.achievements is False


def test_insights_is_a_key_of_its_own_route() -> None:
    from sonara.api.v1.me import SERVER_MANAGED

    assert preferences.KEY in SERVER_MANAGED
