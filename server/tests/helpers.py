from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

ADMIN = {"username": "admin", "password": "correct-horse-battery", "display_name": "Admin"}


class ApiClient:
    """Wraps a TestClient session and sends the CSRF header automatically after login."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.csrf: str | None = None

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = dict(extra or {})
        if self.csrf:
            headers.setdefault("X-CSRF-Token", self.csrf)
        return headers

    def remember(self, response: Any) -> Any:
        if response.status_code in (200, 201) and "csrf_token" in response.json():
            self.csrf = response.json()["csrf_token"]
        return response

    def get(self, url: str, **kw: Any) -> Any:
        return self.client.get(url, headers=self._headers(kw.pop("headers", None)), **kw)

    def post(self, url: str, **kw: Any) -> Any:
        return self.remember(self.client.post(url, headers=self._headers(kw.pop("headers", None)), **kw))

    def put(self, url: str, **kw: Any) -> Any:
        return self.client.put(url, headers=self._headers(kw.pop("headers", None)), **kw)

    def patch(self, url: str, **kw: Any) -> Any:
        return self.client.patch(url, headers=self._headers(kw.pop("headers", None)), **kw)

    def delete(self, url: str, **kw: Any) -> Any:
        return self.client.delete(url, headers=self._headers(kw.pop("headers", None)), **kw)


def create_admin(client: TestClient, **overrides: Any) -> ApiClient:
    api = ApiClient(client)
    response = api.post("/api/v1/setup/admin", json={**ADMIN, **overrides})
    assert response.status_code == 201, response.text
    return api


def complete_setup(client: TestClient) -> ApiClient:
    api = create_admin(client)
    response = api.post("/api/v1/setup/complete")
    assert response.status_code == 200, response.text
    return api


def login(client: TestClient, username: str, password: str) -> ApiClient:
    api = ApiClient(client)
    response = api.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return api
