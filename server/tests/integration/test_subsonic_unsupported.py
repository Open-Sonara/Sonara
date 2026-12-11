"""Phase 39 (Subsonic apps), B3: the methods Sonara doesn't support answer clearly (HTTP 200) — empty lists where the
protocol lists things, code 50 for sharing and jukebox, code 0 with a plain message for the rest — in JSON and XML,
and only to signed-in people."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.api.subsonic import unsupported
from sonara.api.subsonic.registry import lookup
from tests.integration.subsonic_helpers import Subsonic, find, make_account

pytestmark = pytest.mark.integration

EMPTY = {
    "getPodcasts": ("podcasts", "channel"),
    "getNewestPodcasts": ("newestPodcasts", "episode"),
    "getInternetRadioStations": ("internetRadioStations", "internetRadioStation"),
    "getShares": ("shares", "share"),
    "getChatMessages": ("chatMessages", "chatMessage"),
    "getVideos": ("videos", "video"),
}
CODE_50 = ("createShare", "updateShare", "deleteShare", "jukeboxControl")
CODE_0 = {
    "createUser": "Manage accounts on Sonara's website.",
    "updateUser": "Manage accounts on Sonara's website.",
    "deleteUser": "Manage accounts on Sonara's website.",
    "changePassword": "Manage accounts on Sonara's website.",
    "createPodcastChannel": "Sonara doesn't have podcasts.",
    "deletePodcastChannel": "Sonara doesn't have podcasts.",
    "deletePodcastEpisode": "Sonara doesn't have podcasts.",
    "refreshPodcasts": "Sonara doesn't have podcasts.",
    "downloadPodcastEpisode": "Sonara doesn't have podcasts.",
    "getPodcastEpisode": "Sonara doesn't have podcasts.",
    "createInternetRadioStation": "Sonara doesn't have internet radio stations.",
    "updateInternetRadioStation": "Sonara doesn't have internet radio stations.",
    "deleteInternetRadioStation": "Sonara doesn't have internet radio stations.",
    "addChatMessage": "Sonara doesn't have chat.",
    "getVideoInfo": "Sonara doesn't serve videos to Subsonic apps.",
    "hls": "Sonara doesn't serve videos to Subsonic apps.",
    "getCaptions": "Sonara doesn't serve videos to Subsonic apps.",
    "getSonicSimilarTracks": "Sonara doesn't support sonic similarity.",
    "findSonicPath": "Sonara doesn't support sonic similarity.",
    "getTranscodeDecision": unsupported.TRANSCODING,
    "getTranscodeStream": unsupported.TRANSCODING,
}


def test_every_unsupported_method_is_registered() -> None:
    names = set(EMPTY) | set(CODE_50) | set(CODE_0)
    assert names == set(unsupported.EMPTY_LISTS) | set(unsupported.NOT_AUTHORIZED) | set(unsupported.GENERIC)
    for name in names:
        found = lookup(name)
        assert found is not None and found.name == name and not found.public, name


def test_empty_lists(client: TestClient, db: Session) -> None:
    s = Subsonic(client, make_account(db, "fan"))
    for name, (key, items) in EMPTY.items():
        doc, root = s.both(name)
        assert doc[key] == {items: []}, name
        element = find(root, key)
        assert element is not None and list(element) == [] and not element.attrib, name
        assert s.request(name + ".view").status_code == 200


def test_refusals(client: TestClient, db: Session) -> None:
    s = Subsonic(client, make_account(db, "fan"))
    for name in CODE_50:
        code, message = s.error(name, {"id": "anything", "action": "status"})
        assert code == 50 and message, name
    assert s.error("jukeboxControl", {"action": "get"})[1].startswith("Sonara doesn't have a jukebox mode.")
    assert s.error("createShare", {"id": "x"})[1] == "Sonara doesn't make share links for Subsonic apps."
    for name, message in CODE_0.items():
        assert s.error(name) == (0, message), name
        response = s.request(name, http="POST", form=True)
        assert response.status_code == 200, name  # known methods: HTTP 200, unlike unknown ones (404)
    assert s.request("getSomethingElse").status_code == 404


def test_unsupported_methods_need_a_sign_in(client: TestClient, db: Session) -> None:
    anonymous = Subsonic(client)
    assert anonymous.error("getPodcasts", signed=False)[0] == 10
    assert anonymous.error("createUser", signed=False)[0] == 10
    restricted = Subsonic(client, make_account(db, "kid", roles=("restricted",)))
    assert restricted.error("getShares")[0] == 50  # no subsonic.use
