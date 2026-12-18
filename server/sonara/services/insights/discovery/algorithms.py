"""What recommends music in Sonara, where its lists are, and how a play tells which list it was started from.

A **surface** is the place (``mix``, ``radio``, ``discover``…), the same word a play carries as ``source_kind``. An
**algorithm** is what chose the recordings (``daily_mix``, ``track_radio``, a section of Discover). Raise an algorithm's
``version`` when it starts choosing differently: what became of its offers is counted per version.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["ALGORITHMS", "NO_LIST", "SURFACES", "Algorithm", "algorithm_of", "key", "label", "set_of"]

SURFACES: dict[str, str] = {
    "mix": "Mixes",
    "radio": "Radio",
    "autoplay": "Autoplay",
    "related": "Related music",
    "discover": "Discover",
    "watch": "Release Radar",
    "blend": "Blend",
    "time_machine": "Time Machine",
}
# Songs go from these straight into the queue: there is no list that could have been on a screen.
NO_LIST = frozenset({"radio", "autoplay"})


@dataclass(frozen=True)
class Algorithm:
    surface: str
    label: str
    version: int = 1


ALGORITHMS: dict[str, Algorithm] = {
    "daily_mix": Algorithm("mix", "Daily Mixes"),
    "discover_mix": Algorithm("mix", "Discover Mix"),
    "daypart": Algorithm("mix", "Time of day mix"),
    "on_repeat": Algorithm("mix", "On Repeat"),
    "repeat_rewind": Algorithm("mix", "Repeat Rewind"),
    "new_in_library": Algorithm("mix", "New in Your Library"),
    "mood_mix": Algorithm("mix", "Mood mixes"),
    "track_radio": Algorithm("radio", "Radio of a track"),
    "artist_radio": Algorithm("radio", "Radio of an artist"),
    "autoplay": Algorithm("autoplay", "Autoplay"),
    "related_artists": Algorithm("related", "Related artists"),
    "related_tracks": Algorithm("related", "Related tracks"),
    "release_radar": Algorithm("watch", "Release Radar"),
    "release_radar_outside": Algorithm("watch", "Release Radar suggestions"),
    "blend_discovery": Algorithm("blend", "Blend discoveries"),
    "historical_library": Algorithm("time_machine", "Historical library"),
    "era_discovery": Algorithm("time_machine", "Era discovery"),
    "then_and_now": Algorithm("time_machine", "Then and now"),
    "extended": Algorithm("time_machine", "Extended memories"),
    # the sections of Discover (``external_discovery.engine.SECTIONS``)
    "new_for_you": Algorithm("discover", "New music for you"),
    "artists_like": Algorithm("discover", "Artists you might like"),
    "because": Algorithm("discover", "Because you listen to an artist"),
    "new_releases": Algorithm("discover", "New releases from artists you follow"),
    "this_week": Algorithm("discover", "New music this week"),
    "similar_songs": Algorithm("discover", "Similar to your favorite songs"),
    "unheard_albums": Algorithm("discover", "Albums you haven't heard"),
    "explore_genre": Algorithm("discover", "Explore a new genre"),
    "hidden_gems": Algorithm("discover", "Hidden gems"),
    "favorite_era": Algorithm("discover", "Your favorite era"),
    "languages": Algorithm("discover", "Music in a language"),
    "trending_genres": Algorithm("discover", "Trending in a genre"),
    "discovery_mix": Algorithm("discover", "Discovery mix"),
    "original_recordings": Algorithm("discover", "Original recordings"),
    "alternative_versions": Algorithm("discover", "Other versions"),
}
_MIXES = {"discover": "discover_mix", "on-repeat": "on_repeat", "repeat-rewind": "repeat_rewind", "new": "new_in_library"}  # fmt: skip
_MIX_FAMILIES = (("daily-", "daily_mix"), ("daypart-", "daypart"), ("mood-", "mood_mix"))
_ONLY = {"autoplay": "autoplay", "blend": "blend_discovery"}


def key(kind: str) -> str:
    """The algorithm of a home mix's ``kind`` (``discovery.recommend.Mix``)."""
    return "discover_mix" if kind == "discover" else kind


def label(algorithm: str) -> str:
    found = ALGORITHMS.get(algorithm)
    return found.label if found is not None else algorithm.replace("_", " ").capitalize()


def algorithm_of(source_kind: str | None, source_ref: str | None) -> str | None:
    """Which algorithm's list a play was started from; None: no recommendation, or the play doesn't say which."""
    ref = source_ref or ""
    if source_kind == "mix":
        return _MIXES.get(ref) or next((name for head, name in _MIX_FAMILIES if ref.startswith(head)), None)
    if source_kind == "radio":
        return {"track": "track_radio", "artist": "artist_radio"}.get(ref.partition(":")[0])
    if source_kind == "related":
        return "related_tracks" if ref.startswith("track:") else "related_artists"
    if source_kind == "watch":
        return "release_radar" if ref == "radar" else None
    if source_kind in ("discover", "time_machine"):
        found = ALGORITHMS.get(ref.partition(":")[0])
        return ref.partition(":")[0] if found is not None and found.surface == source_kind else None
    return _ONLY.get(source_kind or "")


def set_of(surface: str, name: str) -> str:
    """The name of a list as offers keep it. A section of Discover is named after an artist or a genre the person
    plays (``because:Nena``): only what tells two of them apart is kept of that."""
    import hashlib

    head, colon, seed = name.partition(":")
    if surface != "discover" or not colon:
        return name[:96]
    return f"{head}:{hashlib.sha256(seed.encode()).hexdigest()[:12]}"
