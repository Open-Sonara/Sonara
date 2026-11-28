"""Write the small, generated music library the end-to-end tests expect.

    uv run python -m tests.make_e2e_library ../music/E2ELib

Two artists, two albums, five tracks of silence with real tags and artwork: enough for browsing, playback,
playlists, search and the player. Everything is generated, so there are no licensing questions.
"""

from __future__ import annotations

import sys
from pathlib import Path

from tests.audio import make_mp3, png_bytes

ALBUMS = [
    ("Aurora Fields", "Lanterns", 2021, (40, 90, 160), ["Paper Boats", "Glasshouse", "Northbound"]),
    ("Cinder & Vale", "Low Light", 2019, (170, 70, 40), ["Ember Line", "Hollow Hours"]),
]


def main(target: str) -> int:
    root = Path(target)
    for artist, album, year, color, titles in ALBUMS:
        cover = png_bytes(color)
        for number, title in enumerate(titles, 1):
            path = root / artist / album / f"{number:02d} {title}.mp3"
            make_mp3(path, title=title, artist=artist, album=album, track=f"{number}/{len(titles)}", year=str(year),
                     genre="Ambient" if artist == "Aurora Fields" else "Rock", seconds=45 + number * 5, picture=cover)  # fmt: skip
    print(f"Wrote {sum(len(a[4]) for a in ALBUMS)} tracks to {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1] if len(sys.argv) > 1 else "music/E2ELib"))
