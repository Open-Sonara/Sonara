"""Phase 40 (Sonara Vault), the recycle bin's retention as delete dialogs show it: ``GET /vault/recycle-bin/retention``
answers anyone with ``vault.use`` how many days entries are kept and whether expiring library items lose their held
files; it follows the ``vault`` settings group; people without ``vault.use`` are refused."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from sonara.services.vault import config
from tests.helpers import complete_setup
from tests.integration.recycle_helpers import API, BIN, as_user, person

pytestmark = pytest.mark.integration

RETENTION = f"{BIN}/retention"


def test_retention_defaults_follow_the_settings_and_need_vault_use(client: TestClient) -> None:
    config.invalidate()
    admin = complete_setup(client)
    r = admin.get(RETENTION)
    assert r.status_code == 200, r.text
    assert r.json() == {"days": 30, "purge_files": False}

    saved = admin.put(f"{API}/vault/settings", json={"recycle_bin_days": 7, "recycle_bin_purge_files": True})
    assert saved.status_code == 200, saved.text
    assert admin.get(RETENTION).json() == {"days": 7, "purge_files": True}

    # an ordinary user (vault.use) may read it; it isn't mistaken for an entry id
    person(admin, "listener", "user")
    listener = as_user(client.app, "listener")
    r = listener.get(RETENTION)
    assert r.status_code == 200, r.text
    assert r.json()["days"] == 7

    # without vault.use: refused
    person(admin, "outsider", "restricted")
    outsider = as_user(client.app, "outsider")
    assert outsider.get(RETENTION).status_code == 403
    config.invalidate()
