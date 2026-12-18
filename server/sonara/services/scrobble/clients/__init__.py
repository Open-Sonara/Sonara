"""The services' protocols. :func:`for_account` gives the client of an account."""

from __future__ import annotations

from sonara.models import ScrobbleAccount
from sonara.services.scrobble import registry
from sonara.services.scrobble.clients.base import Client, NotSent
from sonara.services.scrobble.clients.lastfm import LastfmClient
from sonara.services.scrobble.clients.listenbrainz import ListenBrainzClient
from sonara.services.settings import ScrobblingSettings

__all__ = ["for_account"]


def for_account(account: ScrobbleAccount, secret: str, cfg: ScrobblingSettings) -> Client:
    """The client that sends for ``account`` with its decrypted token or session key."""
    if account.service == registry.LASTFM:
        pair = LastfmClient.server_keys()
        if pair is None:
            raise NotSent("no_server_key")
        return LastfmClient(*pair, session_key=secret, user=account.external_user)
    return ListenBrainzClient(secret, base_url=account.base_url, allow_private=cfg.allow_private_networks)
