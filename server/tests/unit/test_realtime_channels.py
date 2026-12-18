"""Which real-time channels a connection may subscribe to, and which scopes Collections routes need."""

import pytest

from sonara.api.events_api import CHANNEL_PERMISSIONS, _channels
from sonara.models.developer import API_SCOPES
from sonara.services.api_keys import needed_scope
from sonara.services.events import CHANNEL_SCOPES


def test_every_channel_has_a_permission_and_a_scope() -> None:
    assert set(CHANNEL_PERMISSIONS) == set(CHANNEL_SCOPES)


def test_collection_channel_follows_collections_use() -> None:
    assert "collection" in _channels({"collections.use"}, None)
    assert "collection" not in _channels({"library.view"}, None)
    # an API key needs the channel's scope too
    assert "collection" in _channels({"collections.use"}, ["library:read"])
    assert "collection" not in _channels({"collections.use"}, ["playback:read"])


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/collections/overview",
        "/api/v1/collection-jobs/abc",
        "/api/v1/collection-profiles",
        "/api/v1/releases/upcoming",
        "/api/v1/me/monitored-artists",
        "/api/v1/me/monitored-releases",
        "/api/v1/me/collection-preferences",
        "/api/v1/library/missing-recordings",
        "/api/v1/recording-matches",
    ],
)
def test_collections_routes_take_library_scopes(path: str) -> None:
    assert needed_scope("GET", path) == "library:read"
    assert needed_scope("POST", path) == "library:write"


def test_other_me_routes_stay_out_of_reach() -> None:
    assert needed_scope("GET", "/api/v1/me/api-keys") is None
    assert needed_scope("GET", "/api/v1/me/monitored-artists-export") is None


def test_migration_channel_is_for_signed_in_sessions_only() -> None:
    """Phase 38: the migration channel follows migration.use and is never offered to an API key, whatever its
    scopes; the /migration routes are out of reach of API keys."""
    assert "migration" in _channels({"migration.use"}, None)
    assert "migration" not in _channels({"library.view"}, None)
    assert "migration" not in _channels({"migration.use", "migration.manage"}, list(API_SCOPES))


@pytest.mark.parametrize("path", ["/api/v1/migration", "/api/v1/migration/jobs", "/api/v1/migration/uploads",
                                  "/api/v1/migration/sources/abc/test"])  # fmt: skip
def test_migration_routes_take_no_api_key_scope(path: str) -> None:
    assert needed_scope("GET", path) is None
    assert needed_scope("POST", path) is None


def test_blend_channel_is_for_signed_in_people_only() -> None:
    """Phase 42: the Blend channel follows library.stream (people without blend.use join Blends too) and is never offered
    to an API key."""
    assert "blend" in _channels({"library.stream"}, None)
    assert "blend" not in _channels({"library.view"}, None)
    assert "blend" not in _channels({"library.stream", "blend.use"}, list(API_SCOPES))


def test_blends_are_read_only_for_api_keys_and_people_are_out_of_reach() -> None:
    blend = "/api/v1/blends/0190a0b0-0000-7000-8000-000000000001"
    for path in ("/api/v1/blends", "/api/v1/blends/options", blend, f"{blend}/tracks", f"{blend}/snapshots"):
        assert needed_scope("GET", path) == "playlists:read" and needed_scope("POST", path) is None
    for path in (
        "taste",
        "people",
        "invitations",
        "invitations/abc",
        "preferences",
        "extensions",
        "administration",
    ):
        assert needed_scope("GET", f"/api/v1/blends/{path}") is None
    for path in ("members", "consent", "privacy", "votes", "statistics", "influence", "history", "recaps", "jobs",
                 "discoveries", "collections", "artwork", "something-new"):  # fmt: skip
        assert needed_scope("GET", f"{blend}/{path}") is None


def test_insights_answers_api_keys_about_their_owner_only() -> None:
    """Phase 43: questions are POSTs a read key may send; nothing about the server, about sharing or that changes
    something."""
    for path in ("query", "compare", "items"):
        assert needed_scope("POST", f"/api/v1/insights/{path}") == "statistics:read"
    for path in ("status", "datasets", "methodology", "filters", "history"):
        assert needed_scope("GET", f"/api/v1/insights/{path}") == "statistics:read"
        assert needed_scope("POST", f"/api/v1/insights/{path}") is None
    for path in ("query/export", "dashboards", "reports/abc/run"):
        assert needed_scope("POST", f"/api/v1/insights/{path}") is None
    for path in ("storage", "storage/forecast", "bandwidth", "costs", "acquisition", "automation", "server", "exports",
                 "shares", "shared-with-me", "links", "profile", "embeds", "preferences", "extensions", "jobs/abc/result",
                 "reports/abc/recipients", "recount", "validation", "retention", "history/delete", "data"):  # fmt: skip
        assert needed_scope("GET", f"/api/v1/insights/{path}") is None, path
