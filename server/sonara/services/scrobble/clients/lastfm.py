"""Last.fm: ``track.scrobble``, ``track.updateNowPlaying``, ``track.love`` and the web sign-in.

The API key and shared secret belong to the server (Settings → Integrations → API keys), the session key to the person;
it doesn't expire until they revoke it at Last.fm. Every call is signed (``api_sig``: MD5 over the sorted parameters and
the secret). The rules and their sources are in :mod:`sonara.services.scrobble.registry`.

Last.fm doesn't say that it stores a scrobble it gets twice only once. So after a lost answer Sonara looks into the
person's recent tracks first (:meth:`LastfmClient.arrived`). Only keys whose owner has Last.fm Pro may ask that; with
others the same scrobble, same second and same names, is sent again.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlencode

from sonara.providers.metadata import lastfm as lastfm_api
from sonara.services.scrobble.clients.base import (
    SENT,
    Http,
    NotSent,
    Outcome,
    Rejected,
    ServerKeyRefused,
    SignInRefused,
    Unclear,
    body,
)

API = lastfm_api.API
AUTHORIZE = "https://www.last.fm/api/auth/"
DAILY_LIMIT_PAUSE_S = 3 * 3600
RECENT_PAGES = 3  # of 200: looking for lost answers never reads a whole history

# codes of a scrobble's ``ignoredMessage``
IGNORED = {1: "artist_ignored", 2: "track_ignored", 3: "too_old", 4: "too_new"}


def signature(params: dict[str, str], secret: str) -> str:
    """``api_sig``: the parameters in the order of their names (``artist[10]`` before ``artist[1]``: byte order), name
    and value run together, then the secret."""
    text = "".join(f"{name}{params[name]}" for name in sorted(params)) + secret
    return hashlib.md5(text.encode("utf-8"), usedforsecurity=False).hexdigest()


def _int(value: Any) -> int | None:
    try:
        return int(str(value))
    except ValueError:
        return None


def _track(play: dict[str, Any], *, index: int | None = None) -> dict[str, str]:
    """A play's parameters; ``index``: its place in a batch (``artist[0]``…). Unknown values are left out."""
    mark = "" if index is None else f"[{index}]"
    duration = play.get("duration_ms")
    values = {
        "artist": play.get("artist"), "track": play.get("title"), "album": play.get("album"),
        "albumArtist": play.get("album_artist") if play.get("album_artist") != play.get("artist") else None,
        "trackNumber": play.get("track_number"), "mbid": play.get("recording_mbid"),
        "duration": round(duration / 1000) if duration else None,
    }  # fmt: skip
    return {name + mark: str(value) for name, value in values.items() if value not in (None, "")}


class LastfmClient:
    def __init__(
        self, key: str, secret: str, *, session_key: str | None = None, user: str | None = None
    ) -> None:
        self.key, self.secret, self.session_key, self.user = key, secret, session_key, user
        self._http = Http([s for s in (key, secret, session_key) if s])

    @staticmethod
    def server_keys() -> tuple[str, str] | None:
        """The server's API key and shared secret; None while one is missing."""
        from sonara.services import service_keys

        key, secret = service_keys.get("lastfm_api_key"), service_keys.get("lastfm_api_secret")
        return (key, secret) if key and secret else None

    def _call(
        self, method: str, params: dict[str, str] | None = None, *, signed: bool = True
    ) -> dict[str, Any]:
        """One call; ``signed`` ones are POSTed with the session key. Raises what went wrong, :class:`Rejected` with
        the error's number for what Last.fm won't take."""
        values = {**(params or {}), "method": method, "api_key": self.key}
        try:
            lastfm_api._throttle()  # shared with tags and Migration: five requests a second for the whole server
        except lastfm_api.Unavailable:
            raise NotSent("busy") from None
        if signed:
            if self.session_key:
                values["sk"] = self.session_key
            values["api_sig"] = signature(values, self.secret)
            values["format"] = "json"  # not part of the signature
            response = self._http.send("POST", API, content=urlencode(values).encode("ascii"),
                                       headers={"Content-Type": "application/x-www-form-urlencoded"})  # fmt: skip
        else:
            response = self._http.send("GET", API, params={**values, "format": "json"})
        answer = body(response)
        error = lastfm_api.error_code(answer)
        if error in (8, 11, 16):
            raise NotSent("busy")
        if error == 29 or response.status_code == 429:
            raise NotSent("rate_limited", after=300)
        if error in (4, 9):
            raise SignInRefused()
        if error in (10, 13, 26):
            raise ServerKeyRefused()
        if error is not None:
            raise Rejected(str(error))
        if not 200 <= response.status_code < 300 or not isinstance(answer, dict):
            raise Unclear()
        return answer

    # -- signing in --

    def session(self, token: str) -> tuple[str, str]:
        """The person's name and session key for the token Last.fm sent back with the browser."""
        answer = self._call("auth.getSession", {"token": token}).get("session")
        name = str(answer.get("name") or "").strip() if isinstance(answer, dict) else ""
        key = str(answer.get("key") or "").strip() if isinstance(answer, dict) else ""
        if not name or not key:
            raise Unclear()
        return name[:200], key

    def check(self) -> str:
        """Last.fm offers no way to check a session key without Pro: the first play does."""
        return self.user or ""

    # -- plays --

    def submit(self, plays: Sequence[dict[str, Any]]) -> list[Outcome]:
        params: dict[str, str] = {}
        for index, play in enumerate(plays):
            params |= _track(play, index=index)
            params[f"timestamp[{index}]"] = str(play["started"])
        try:
            answer = self._call("track.scrobble", params)
        except Rejected as exc:
            if exc.code == "33":  # never for scrobbles; should that change, the key's owner has to act
                raise ServerKeyRefused() from None
            if len(plays) > 1:
                raise
            return [Outcome("refused", "not_valid")]
        return self._outcomes(answer, len(plays))

    @staticmethod
    def _outcomes(answer: dict[str, Any], count: int) -> list[Outcome]:
        block = answer.get("scrobbles")
        items = block.get("scrobble") if isinstance(block, dict) else None
        items = [items] if isinstance(items, dict) else items
        if not isinstance(items, list) or len(items) != count:
            counts = block.get("@attr") if isinstance(block, dict) else None
            if isinstance(counts, dict) and _int(counts.get("accepted")) == count:
                return [SENT] * count
            raise Unclear()
        out = []
        for item in items:
            ignored = item.get("ignoredMessage") if isinstance(item, dict) else None
            code = _int(ignored.get("code")) if isinstance(ignored, dict) else 0
            if not code:
                out.append(SENT)
            elif code == 5:
                out.append(Outcome("waiting", "daily_limit"))
            else:
                out.append(Outcome("refused", IGNORED.get(code, "ignored")))
        return out

    def now_playing(self, play: dict[str, Any]) -> None:
        self._call("track.updateNowPlaying", _track(play))

    def love(self, track: dict[str, Any], loved: bool) -> Outcome:
        if lastfm_api.pro_required():  # asked within the last day: the key's owner has no Pro
            return Outcome("refused", "pro_required")
        try:
            self._call("track.love" if loved else "track.unlove",
                       {"artist": str(track["artist"]), "track": str(track["title"])})  # fmt: skip
        except Rejected as exc:
            if exc.code == "33":
                lastfm_api.mark_pro_required()
                return Outcome("refused", "pro_required")
            return Outcome("refused", "not_found")
        return SENT

    def arrived(self, plays: Sequence[dict[str, Any]]) -> set[int] | None:
        if not plays or not self.user or lastfm_api.pro_required():
            return None
        wanted = {int(p["started"]): i for i, p in enumerate(plays)}
        found: set[int] = set()
        for page in range(1, RECENT_PAGES + 1):
            params = {"user": self.user, "from": str(min(wanted) - 1), "to": str(max(wanted) + 1), "limit": "200",
                      "page": str(page)}  # fmt: skip
            try:
                answer = self._call("user.getRecentTracks", params, signed=False)
            except Rejected as exc:
                if exc.code == "33":
                    lastfm_api.mark_pro_required()
                return None
            block = answer.get("recenttracks")
            if not isinstance(block, dict):
                return None
            items = block.get("track") or []
            for item in [items] if isinstance(items, dict) else items:
                date = item.get("date") if isinstance(item, dict) else None
                stamp = _int(date.get("uts")) if isinstance(date, dict) else None
                if stamp in wanted:
                    found.add(wanted[stamp])
            attr = block.get("@attr")
            pages = _int(attr.get("totalPages")) if isinstance(attr, dict) else 1
            if len(found) == len(wanted) or page >= (pages or 1):
                break
        return found
