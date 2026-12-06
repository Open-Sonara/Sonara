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
