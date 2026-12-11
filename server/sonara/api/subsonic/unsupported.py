"""Methods Sonara doesn't support (B3), registered so apps get a clear answer (HTTP 200) instead of "Unknown method":

- an empty list where the protocol lists things Sonara doesn't have: ``getPodcasts``, ``getNewestPodcasts``,
  ``getInternetRadioStations``, ``getShares``, ``getChatMessages``, ``getVideos``;
- code 50 for sharing and jukebox (``getUser`` says ``shareRole`` and ``jukeboxRole`` are false): ``createShare``,
  ``updateShare``, ``deleteShare``, ``jukeboxControl``;
- code 0 with a message for everything else: account management (done on Sonara's website), podcast, radio and
  chat changes, video methods, sonic similarity and the transcoding extension.

They still need a signed-in person (like every method but ``getOpenSubsonicExtensions``).
"""

from __future__ import annotations

from collections.abc import Callable

from sonara.api.subsonic.registry import Payload, method
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import generic, not_authorized

# method → (response key, list key): an empty list
EMPTY_LISTS: dict[str, tuple[str, str]] = {
    "getPodcasts": ("podcasts", "channel"),
    "getNewestPodcasts": ("newestPodcasts", "episode"),
    "getInternetRadioStations": ("internetRadioStations", "internetRadioStation"),
    "getShares": ("shares", "share"),
    "getChatMessages": ("chatMessages", "chatMessage"),
    "getVideos": ("videos", "video"),
}

SHARES = "Sonara doesn't make share links for Subsonic apps."
NOT_AUTHORIZED: dict[str, str] = {
    "createShare": SHARES,
    "updateShare": SHARES,
    "deleteShare": SHARES,
    "jukeboxControl": "Sonara doesn't have a jukebox mode. Use Sonara Connect on the website to play on another device.",
}

ACCOUNTS = "Manage accounts on Sonara's website."
PODCASTS = "Sonara doesn't have podcasts."
RADIO = "Sonara doesn't have internet radio stations."
VIDEOS = "Sonara doesn't serve videos to Subsonic apps."
SONIC = "Sonara doesn't support sonic similarity."
TRANSCODING = "Sonara doesn't support the transcoding extension: use stream with format and maxBitRate."
GENERIC: dict[str, str] = {
    "createUser": ACCOUNTS,
    "updateUser": ACCOUNTS,
    "deleteUser": ACCOUNTS,
    "changePassword": ACCOUNTS,
    "createPodcastChannel": PODCASTS,
    "deletePodcastChannel": PODCASTS,
    "deletePodcastEpisode": PODCASTS,
    "refreshPodcasts": PODCASTS,
    "downloadPodcastEpisode": PODCASTS,
    "getPodcastEpisode": PODCASTS,
    "createInternetRadioStation": RADIO,
    "updateInternetRadioStation": RADIO,
    "deleteInternetRadioStation": RADIO,
    "addChatMessage": "Sonara doesn't have chat.",
    "getVideoInfo": VIDEOS,
    "hls": VIDEOS,
    "getCaptions": VIDEOS,
    "getSonicSimilarTracks": SONIC,
    "findSonicPath": SONIC,
    "getTranscodeDecision": TRANSCODING,
    "getTranscodeStream": TRANSCODING,
}


def _empty_list(key: str, items: str) -> Callable[[Ctx], Payload]:
    def handler(ctx: Ctx) -> Payload:
        del ctx
        return {key: {items: []}}

    return handler


def _refuse(message: str, *, code_50: bool) -> Callable[[Ctx], Payload]:
    def handler(ctx: Ctx) -> Payload:
        del ctx
        raise not_authorized(message) if code_50 else generic(message)

    return handler


for _name, (_key, _items) in EMPTY_LISTS.items():
    method(_name)(_empty_list(_key, _items))
for _name, _message in NOT_AUTHORIZED.items():
    method(_name)(_refuse(_message, code_50=True))
for _name, _message in GENERIC.items():
    method(_name)(_refuse(_message, code_50=False))
