"""API keys for other services, set in Settings → Integrations instead of environment variables."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import AuditLog, SystemSetting
from sonara.providers.catalog import jamendo, soundcloud, tidal
from sonara.services import service_keys
from sonara.services.recognition.remote import ACRCloudProvider, AudDProvider
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
URL = "/api/v1/settings/service-keys"


def _service(listing: dict[str, Any], service_id: str) -> dict[str, Any]:
    return next(s for s in listing["services"] if s["id"] == service_id)


def _field(listing: dict[str, Any], name: str) -> dict[str, Any]:
    return next(f for s in listing["services"] for f in s["fields"] if f["name"] == name)


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def test_keys_saved_on_the_page_are_used_and_secrets_never_shown(admin: ApiClient, db: Session) -> None:
    listing = admin.get(URL).json()
    assert [s["id"] for s in listing["services"]] == ["lastfm", "acoustid", "audd", "acrcloud", "jamendo", "tidal",
                                                      "soundcloud", "musicbrainz", "oidc"]  # fmt: skip
    assert not any(s["configured"] for s in listing["services"])
    assert _field(listing, "lastfm_api_key") == {
        "name": "lastfm_api_key", "label": "API key", "secret": True, "required": True, "env": "SONARA_LASTFM_API_KEY",
        "source": None, "value": None, "hint": None, "placeholder": None, "max_length": 64, "error": None,
    }  # fmt: skip
    assert jamendo.client_id() is None and AudDProvider().configured() is False

    r = admin.put(URL, json={"values": {"audd_api_token": "  audd-secret-token  ", "jamendo_client_id": "jam123",
                                        "tidal_country": "gb"}})  # fmt: skip
    assert r.status_code == 200, r.text
    listing = r.json()
    assert _field(listing, "audd_api_token")["source"] == "settings"
    assert _field(listing, "audd_api_token")["value"] is None  # a secret is never sent back
    assert _field(listing, "jamendo_client_id")["value"] == "jam123"
    assert _field(listing, "tidal_country")["value"] == "GB"
    assert _service(listing, "audd")["configured"] and _service(listing, "jamendo")["configured"]
    assert not _service(listing, "tidal")["configured"]  # the country alone isn't enough
    assert "audd-secret-token" not in r.text

    # The rest of the server reads them, the secret trimmed; stored encrypted.
    assert service_keys.get("audd_api_token") == "audd-secret-token"
    assert jamendo.client_id() == "jam123" and tidal.country() == "GB"
    assert AudDProvider().configured() is True
    stored = db.get(SystemSetting, "service_keys")
    assert stored is not None
    assert stored.value["values"] == {"jamendo_client_id": "jam123", "tidal_country": "GB"}
    assert "audd-secret-token" not in str(stored.value) and set(stored.value["secrets"]) == {"audd_api_token"}
    assert (
        admin.get("/api/v1/settings/service_keys").status_code == 404
    )  # the store itself isn't a public group

    # The audit log names what changed, never a value.
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "settings.service_keys")).one()
    assert sorted(entry.details["changed"]) == ["audd_api_token", "jamendo_client_id", "tidal_country"]
    assert "audd-secret-token" not in str(entry.details)

    # Saving the same value again changes nothing; null or empty removes.
    admin.put(URL, json={"values": {"jamendo_client_id": "jam123"}})
    assert db.scalars(select(AuditLog).where(AuditLog.action == "settings.service_keys")).all() == [entry]
    listing = admin.put(URL, json={"values": {"audd_api_token": None, "jamendo_client_id": ""}}).json()
    assert (
        _field(listing, "audd_api_token")["source"] is None
        and _field(listing, "jamendo_client_id")["value"] is None
    )
    assert service_keys.get("audd_api_token") is None and jamendo.client_id() is None
    assert _field(listing, "tidal_country")["value"] == "GB"  # not listed, kept


def test_validation_and_permissions(admin: ApiClient, client: TestClient) -> None:
    r = admin.put(URL, json={"values": {"acrcloud_host": "evil.example.com", "nope": "x", "tidal_country": "GBR",
                                        "acoustid_api_key": "has spaces"}})  # fmt: skip
    assert r.status_code == 422
    fields = r.json()["error"]["details"]["fields"]
    assert fields["values.acrcloud_host"] == ["a host name like identify-eu-west-1.acrcloud.com"]
    assert fields["values.nope"] == ["not a key Sonara knows"]
    assert fields["values.tidal_country"] == ["at most 2 characters"]
    assert fields["values.acoustid_api_key"] == ["can't contain spaces"]
    assert admin.get(URL).json()["services"][3]["fields"][0]["value"] is None  # nothing was saved

    listing = admin.put(URL, json={"values": {"acrcloud_host": "Identify-EU-West-1.ACRCloud.com",
                                              "acrcloud_access_key": "key", "acrcloud_access_secret": "secret"}}).json()  # fmt: skip
    assert _field(listing, "acrcloud_host")["value"] == "identify-eu-west-1.acrcloud.com"
    assert ACRCloudProvider().configured() is True

    r = admin.post("/api/v1/users", json={"username": "bob", "password": "bob-password-1", "roles": ["user"]})
    assert r.status_code == 201, r.text
    bob = login(client, "bob", "bob-password-1")
    assert bob.get(URL).status_code == 403
    assert bob.put(URL, json={"values": {"lastfm_api_key": "x"}}).status_code == 403


def test_environment_variables_win_and_cant_be_changed_here(
    admin: ApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin.put(URL, json={"values": {"lastfm_api_key": "saved-key", "tidal_client_id": "saved-id"}})
    monkeypatch.setattr(get_settings(), "lastfm_api_key", "environment-key")
    monkeypatch.setattr(get_settings(), "tidal_client_id", "env-id")
    monkeypatch.setattr(get_settings(), "tidal_client_secret", SecretStr("env-secret"))

    listing = admin.get(URL).json()
    assert _field(listing, "lastfm_api_key")["source"] == "environment"
    assert _field(listing, "tidal_client_id")["value"] == "env-id"
    assert _field(listing, "tidal_client_secret")["source"] == "environment"
    assert _field(listing, "tidal_client_secret")["value"] is None
    assert _service(listing, "tidal")["configured"]
    assert service_keys.get("lastfm_api_key") == "environment-key"
    assert tidal.credentials() == ("env-id", "env-secret")

    r = admin.put(URL, json={"values": {"lastfm_api_key": "other"}})
    assert r.status_code == 422
    assert r.json()["error"]["details"]["fields"]["values.lastfm_api_key"] == [
        "set by SONARA_LASTFM_API_KEY in the server's environment; change or remove it there"
    ]

    # An empty environment variable counts as unset: the saved key is used again.
    monkeypatch.setattr(get_settings(), "lastfm_api_key", "")
    assert service_keys.get("lastfm_api_key") == "saved-key"
    assert _field(admin.get(URL).json(), "lastfm_api_key")["source"] == "settings"


def test_a_secret_that_cant_be_decrypted_asks_to_be_entered_again(admin: ApiClient, db: Session) -> None:
    admin.put(URL, json={"values": {"acoustid_api_key": "acoustid-key"}})
    stored = db.get(SystemSetting, "service_keys")
    assert stored is not None
    stored.value = {"values": {}, "secrets": {"acoustid_api_key": "gAAAAA-not-a-token"}}
    db.commit()
    service_keys.invalidate()

    listing = admin.get(URL).json()
    field = _field(listing, "acoustid_api_key")
    assert field["source"] is None and "secret key changed" in (field["error"] or "")
    assert service_keys.get("acoustid_api_key") is None
    listing = admin.put(URL, json={"values": {"acoustid_api_key": "new-key"}}).json()
    assert _field(listing, "acoustid_api_key")["error"] is None
    assert service_keys.get("acoustid_api_key") == "new-key"


def test_new_app_credentials_drop_the_old_apps_tokens(admin: ApiClient) -> None:
    tidal._token = (time.monotonic() + 3600, "old-tidal-token")
    soundcloud._token = (time.monotonic() + 3600, "old-soundcloud-token")
    admin.put(URL, json={"values": {"tidal_client_id": "new-id", "tidal_client_secret": "new-secret"}})
    assert tidal._token is None
    assert soundcloud._token is not None  # another service's token stays
    admin.put(URL, json={"values": {"soundcloud_client_id": "sc"}})
    assert soundcloud._token is None
    assert tidal.credentials() == ("new-id", "new-secret")
    assert soundcloud.credentials() is None  # the secret is still missing


def test_services_without_required_keys_count_as_set_up_once_one_is_saved(admin: ApiClient) -> None:
    listing = admin.get(URL).json()
    assert not _service(listing, "musicbrainz")["configured"] and not _service(listing, "oidc")["configured"]
    listing = admin.put(URL, json={"values": {"musicbrainz_contact": "ops@example.com",
                                              "oidc_client_secret": "sso-secret"}}).json()  # fmt: skip
    assert _service(listing, "musicbrainz")["configured"] and _service(listing, "oidc")["configured"]
    assert service_keys.get("musicbrainz_contact") == "ops@example.com"
    assert service_keys.get("oidc_client_secret") == "sso-secret"


def test_providers_list_shows_a_service_set_up_on_the_page(admin: ApiClient) -> None:
    items = {p["id"]: p for p in admin.get("/api/v1/integrations/providers").json()["items"]}
    assert items["jamendo"]["available"] is False
    admin.put(URL, json={"values": {"jamendo_client_id": "jam123"}})
    items = {p["id"]: p for p in admin.get("/api/v1/integrations/providers").json()["items"]}
    assert items["jamendo"]["available"] is True
