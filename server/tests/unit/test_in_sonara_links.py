"""The playlist id in the link an import was made from, whatever shape the link was pasted in."""

from __future__ import annotations

import pytest

from sonara.services.imports.in_sonara import remote_playlist_id

SPOTIFY_ID = "37i9dQZF1DXcBWIGoYBM5M"
TIDAL_ID = "4c2f1a7e-9b1d-4e2a-8f3c-0d9e8b7a6c5d"


@pytest.mark.parametrize(
    "link",
    [
        f"https://open.spotify.com/playlist/{SPOTIFY_ID}",  # what POST /imports/spotify stores
        f"https://open.spotify.com/playlist/{SPOTIFY_ID}?si=4f2b1c9d8e7a6b5c",
        f"https://open.spotify.com/intl-de/playlist/{SPOTIFY_ID}",
        f"https://open.spotify.com/intl-pt-br/playlist/{SPOTIFY_ID}",
        f"http://open.spotify.com/playlist/{SPOTIFY_ID}/",
        f"HTTPS://OPEN.SPOTIFY.COM/PLAYLIST/{SPOTIFY_ID}",
        f"spotify:playlist:{SPOTIFY_ID}",
        f"  https://open.spotify.com/playlist/{SPOTIFY_ID}#top  ",
    ],
)
def test_spotify_playlist_links(link: str) -> None:
    assert remote_playlist_id("spotify", link) == SPOTIFY_ID


@pytest.mark.parametrize(
    "link",
    [
        f"https://tidal.com/browse/playlist/{TIDAL_ID}",  # what the TIDAL list links to
        f"https://listen.tidal.com/playlist/{TIDAL_ID}",
        f"https://www.tidal.com/playlist/{TIDAL_ID}?u",
        f"http://tidal.com/browse/playlist/{TIDAL_ID}/",
    ],
)
def test_tidal_playlist_links(link: str) -> None:
    assert remote_playlist_id("tidal", link) == TIDAL_ID


@pytest.mark.parametrize(
    ("provider", "link"),
    [
        ("spotify", None),
        ("spotify", ""),
        ("spotify", "Playlist1.json"),  # a Spotify data export: no playlist id
        ("spotify", f"https://open.spotify.com/album/{SPOTIFY_ID}"),
        ("spotify", f"https://open.spotify.com/track/{SPOTIFY_ID}"),
        ("spotify", f"https://example.com/playlist/{SPOTIFY_ID}"),
        ("tidal", "https://tidal.com/browse/album/12345"),
        ("tidal", f"https://open.spotify.com/playlist/{SPOTIFY_ID}"),
    ],
)
def test_links_without_a_playlist_id(provider: str, link: str | None) -> None:
    assert remote_playlist_id(provider, link) is None
