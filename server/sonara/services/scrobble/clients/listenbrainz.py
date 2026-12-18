"""ListenBrainz and servers that speak its protocol (Maloja, a self-hosted ListenBrainz, Koito, multi-scrobbler…).

The rules are in :mod:`sonara.services.scrobble.registry`. A listen sent twice is stored once: ListenBrainz keeps one
listen per person, second and recording, so plays whose answer got lost are simply sent again, exactly the same.
Compatible servers do the same or answer 409 (Maloja: "a scrobble with the same timestamp already exists").
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlsplit

import httpx

from sonara import __version__
from sonara.core.redis import get_redis
from sonara.services.scrobble.clients.base import (
    CLIENT_NAME,
    SENT,
    Http,
    NotSent,
    Outcome,
    Rejected,
    SignInRefused,
    Unclear,
    body,
)

ROOT = "https://api.listenbrainz.org"
MIN_INTERVAL_MS = 1000  # one request per second and client, whoever it's for (tests set 0)
MAX_WAIT_S = 15.0  # waited inside a run; longer gives the run back
_PACE = "scrobble:pace:"
_PAUSE = "scrobble:pause:"

sleep = time.sleep  # tests replace it


def _compact(values: dict[str, Any]) -> dict[str, Any]:
    """Without what isn't known: the protocol wants unknown fields left out."""
    return {k: v for k, v in values.items() if v not in (None, "", [])}


def metadata(play: dict[str, Any]) -> dict[str, Any]:
    """``track_metadata`` of a play."""
    info = _compact({
        "media_player": CLIENT_NAME, "submission_client": CLIENT_NAME, "submission_client_version": __version__,
        "duration_ms": play.get("duration_ms"), "tracknumber": play.get("track_number"), "isrc": play.get("isrc"),
        "recording_mbid": play.get("recording_mbid"), "release_mbid": play.get("release_mbid"),
        "artist_mbids": play.get("artist_mbids"),
    })  # fmt: skip
    return _compact({"artist_name": play.get("artist"), "track_name": play.get("title"),
                     "release_name": play.get("album"), "additional_info": info})  # fmt: skip


class ListenBrainzClient:
    def __init__(self, token: str, *, base_url: str | None = None, allow_private: bool = False) -> None:
        self.root = (base_url or ROOT).rstrip("/")
        self.custom = base_url is not None
        self.host = urlsplit(self.root).netloc
        self._headers = {"Authorization": f"Token {token}"}
        self._http = Http([token], allow_private=self.custom and allow_private)

    # -- pace --

    def _pace(self) -> None:
        """One request per second for this server from the whole installation, and none while it asked for a pause."""
        client = get_redis()
        waited = 0.0
        try:
            while (pause := client.pttl(_PAUSE + self.host)) and pause > 0:
                if waited + pause / 1000 > MAX_WAIT_S:
                    raise NotSent("rate_limited", after=pause / 1000)
                sleep(pause / 1000)
                waited += pause / 1000
            while MIN_INTERVAL_MS > 0 and not client.set(_PACE + self.host, "1", nx=True, px=MIN_INTERVAL_MS):
                if waited > MAX_WAIT_S:
                    raise NotSent("rate_limited", after=5)
                sleep(0.1)
                waited += 0.1
        except NotSent:
            raise
        except Exception:  # Redis is down: keep the pace alone
            sleep(MIN_INTERVAL_MS / 1000)

    def _note_limits(self, response: httpx.Response) -> float:
        """Remember how long the server wants to be left alone; the seconds (0: not at all)."""
        try:
            remaining = int(response.headers.get("x-ratelimit-remaining", "1"))
            reset = float(
                response.headers.get("x-ratelimit-reset-in") or response.headers.get("retry-after") or 0
            )
        except ValueError:
            return 0.0
        if remaining > 0 and response.status_code != 429:
            return 0.0
        reset = min(max(reset, 1.0), 3600.0)
        try:
            get_redis().set(_PAUSE + self.host, "1", px=int(reset * 1000))
        except Exception:
            return reset
        return reset

    def _call(self, method: str, path: str, payload: Any = None) -> Any:
        """The answer's JSON. Raises what went wrong; :class:`Rejected` for a request the server read and refused."""
        self._pace()
        content = json.dumps(payload, ensure_ascii=False).encode() if payload is not None else None
        headers = {**self._headers, **({"Content-Type": "application/json"} if content else {})}
        response = self._http.send(method, f"{self.root}/1/{path}", content=content, headers=headers)
        pause = self._note_limits(response)
        status = response.status_code
        if status == 429:
            raise NotSent("rate_limited", after=pause or 60)
        if status in (401, 403):
            raise SignInRefused()
        if status in (404, 405, 501):
            raise Rejected("not_supported")
        if status == 409:
            raise Rejected("already_there")
        if 400 <= status < 500:
            raise Rejected("not_valid")
        if status >= 500:
            raise NotSent("busy")
        answer = body(response)
        if not isinstance(answer, dict):
            raise Unclear()
        if answer.get("error") and answer.get("status") != "ok":  # Maloja says 200 to what it doesn't know
            raise Rejected("not_supported")
        return answer

    # -- the protocol --

    def check(self) -> str:
        answer = self._call("GET", "validate-token")
        if answer.get("valid") is False:
            raise SignInRefused()
        name = str(answer.get("user_name") or "").strip()
        if not name:
            raise Rejected("not_supported")
        return name[:200]

    def submit(self, plays: Sequence[dict[str, Any]]) -> list[Outcome]:
        listens = [{"listened_at": p["started"], "track_metadata": metadata(p)} for p in plays]
        try:
            self._call("POST", "submit-listens",
                       {"listen_type": "single" if len(listens) == 1 else "import", "payload": listens})  # fmt: skip
        except SignInRefused:
            # also said to people whose e-mail address isn't confirmed, or whose account is on hold
            try:
                self.check()
            except Rejected:
                raise SignInRefused() from None
            raise NotSent("account_refused", after=6 * 3600) from None
        except Rejected as exc:
            if exc.code == "not_supported":  # the address answers, but not there: moved, or being set up
                raise NotSent("unreachable") from None
            if len(plays) > 1:
                raise
            return [SENT if exc.code == "already_there" else Outcome("refused", "not_valid")]
        return [SENT] * len(plays)

    def now_playing(self, play: dict[str, Any]) -> None:
        self._call("POST", "submit-listens",
                   {"listen_type": "playing_now", "payload": [{"track_metadata": metadata(play)}]})  # fmt: skip

    def love(self, track: dict[str, Any], loved: bool) -> Outcome:
        if not track.get("recording_mbid"):
            return Outcome("refused", "no_musicbrainz_id")
        try:
            self._call("POST", "feedback/recording-feedback",
                       {"recording_mbid": track["recording_mbid"], "score": 1 if loved else 0})  # fmt: skip
        except Rejected as exc:
            return Outcome("refused", exc.code if exc.code == "not_supported" else "not_found")
        return SENT

    def arrived(self, plays: Sequence[dict[str, Any]]) -> set[int] | None:
        """Not needed: the same listen again is the same listen."""
        return None
