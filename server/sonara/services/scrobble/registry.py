"""What Sonara knows about the services it can send plays to: their own rules, how many plays fit in one request, how
long a play may wait, and the sentences people read instead of error codes.

Checked on 2026-12-18 against:

* ListenBrainz, https://listenbrainz.readthedocs.io/en/latest/users/api/ (``core``, ``json``, ``recordings``) and its
  server's source: ``listen_type`` ``single``/``import``/``playing_now``, at most 1,000 listens and 10,240,000 bytes a
  request (10,240 per listen), ``listened_at`` whole UNIX seconds when the track *started*, left out of
  ``playing_now``; to be sent once half the track or 4 minutes were heard, whichever is less; at most one request per
  second and client, ``X-RateLimit-*`` headers, 429; a User-Agent with a contact; ``score`` 1 and 0 for
  ``feedback/recording-feedback`` with a ``recording_mbid`` or ``recording_msid``.
* Last.fm, https://www.last.fm/api/scrobbling, ``track.scrobble``, ``track.updateNowPlaying``, ``track.love`` (the site
  refuses automated readers, so the rules come from search excerpts of those pages and from pylast): longer than 30
  seconds and half of it or 4 minutes heard, whichever is earlier; at most 50 scrobbles a request; ``ignoredMessage``
  codes 1 artist, 2 track, 3 too old, 4 too new, 5 daily limit; errors 11 and 16 mean try again later, 29 rate limit, 9
  a session key that isn't valid anymore, 10 and 26 the API key.
* Last.fm's "API keys will require Pro from 1st December" (https://support.last.fm/t/121030): without Pro an API key
  may only use ``track.scrobble``, ``track.updateNowPlaying``, ``auth.getToken`` and ``auth.getSession``; everything
  else, ``track.love`` and ``user.getRecentTracks`` included, answers error 33. Making a new key needs Pro; a key made
  earlier keeps sending plays without it (Last.fm's update of 26 November 2026).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

LASTFM = "lastfm"
LISTENBRAINZ = "listenbrainz"

MAX_ACCOUNTS = 10  # per person
KEEP_WAITING = timedelta(days=14)
FOUR_MINUTES_MS = 240_000


@dataclass(frozen=True, slots=True)
class Service:
    id: str
    name: str
    batch: int  # plays per request
    longer_than_ms: int  # a track must be longer than this (0: any length)
    oldest: timedelta | None  # older plays are refused by the service


SERVICES: dict[str, Service] = {
    s.id: s
    for s in (
        Service(LASTFM, "Last.fm", 50, 30_000, timedelta(days=14)),
        # ListenBrainz takes 1,000; 100 keeps a request short and a refused one cheap to take apart
        Service(LISTENBRAINZ, "ListenBrainz", 100, 0, None),
    )
}


def long_enough(service: Service, played_ms: int, duration_ms: int | None) -> bool:
    """The service's own rule for a play (on top of Sonara's). A track whose length isn't known needs 4 minutes."""
    if not duration_ms:
        return played_ms >= FOUR_MINUTES_MS
    if duration_ms <= service.longer_than_ms:
        return False
    return played_ms >= min(duration_ms / 2, FOUR_MINUTES_MS)


# Codes kept on accounts and queued plays, with what the person reads. ``{service}`` is the service's name (for a
# compatible server, its host).
REASONS: dict[str, str] = {
    # an account
    "sign_in_refused": "{service} no longer accepts this sign-in: it was revoked there, or the token was changed. "
    "Connect the account again. Plays keep waiting for up to 14 days.",
    "sign_in_unreadable": "The saved sign-in can't be read anymore because Sonara's secret key changed. Connect the "
    "account again.",
    "account_refused": "{service} accepts the sign-in but takes no plays for this account right now. Look at the "
    "account there: its email address may have to be confirmed. Sonara tries again by itself.",
    "server_key": "{service} refuses this server's API key or shared secret. An administrator has to check them under "
    "Settings → Integrations → API keys. Plays keep waiting for up to 14 days.",
    "no_server_key": "An administrator has to add {service}'s API key and shared secret under Settings → Integrations "
    "→ API keys.",
    "unreachable": "{service} can't be reached. Sonara tries again by itself.",
    "address_not_allowed": "This server may not contact that address. An administrator decides about addresses on "
    "private networks.",
    "certificate": "The server's TLS certificate isn't trusted.",
    "busy": "{service} is busy or down. Sonara tries again by itself.",
    "rate_limited": "{service} asked Sonara to slow down. The rest is sent shortly.",
    "daily_limit": "{service}'s limit of plays per day is reached. Sonara goes on when it lets it.",
    "unclear": "The connection ended before {service} answered. Sonara checks and tries again by itself.",
    # one play or loved track
    "too_old": "Not sent: {service} doesn't take plays that are this old.",
    "expired": "Not sent: {service} couldn't be reached for 14 days.",
    "too_new": "{service} says the play lies in the future. The clock of the device or the server was wrong.",
    "artist_ignored": "{service} doesn't accept this artist name.",
    "track_ignored": "{service} doesn't accept this track name.",
    "no_artist": "The track has no artist, and {service} needs one.",
    "not_valid": "{service} refused this play as not valid.",
    "ignored": "{service} left this play out without a reason Sonara knows.",
    "no_musicbrainz_id": "{service} knows loved tracks by their MusicBrainz ID, and this track has none.",
    "pro_required": "Last.fm only takes loved tracks when the owner of this server's API key has Last.fm Pro (since 1 "
    "December 2026). Plays don't need it.",
    "not_supported": "{service} doesn't offer loved tracks.",
    "not_found": "{service} doesn't know this track.",
}


def sentence(code: str | None, service_name: str) -> str | None:
    """What a person reads for a code."""
    if code is None:
        return None
    return REASONS.get(code, REASONS["busy"]).format(service=service_name)
