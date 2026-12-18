"""Ready-made widgets about the library (``services/insights/widgets.py``). Keys are stored in dashboards: never rename one."""

from __future__ import annotations

from typing import Any

from sonara.services.insights.widgets import preset

__all__: list[str] = []


def _is(field: str, value: str) -> dict[str, Any]:
    return {"field": field, "op": "eq", "value": value}


preset("library_tracks", "Tracks in the library", "stat", {"dataset": "library", "metrics": ["tracks"]}, group="library",
       description="How many tracks can be played.", size=(1, 1))  # fmt: skip
preset("library_length", "Length of the library", "stat", {"dataset": "library", "metrics": ["duration_ms"]}, group="library",
       description="How long it would take to play everything once.", size=(1, 1))  # fmt: skip
preset("library_growth", "Library over time", "line",
       {"dataset": "growth", "metrics": ["still_here"], "dimensions": ["month"]}, group="library",
       description="Today's tracks by the month they were added. Removed ones aren't in it.", size=(3, 1))  # fmt: skip
preset("library_added", "Added per month", "bar", {"dataset": "growth", "metrics": ["added"], "dimensions": ["month"]},
       group="library", description="How many tracks were added each month, as far as they are still here.")  # fmt: skip
preset("library_size_over_time", "Size over time", "area",
       {"dataset": "growth", "metrics": ["size"], "dimensions": ["day"]}, group="library",
       description="How much space the library's files took on each day that was counted.", size=(3, 1))  # fmt: skip
preset("library_genres", "Genres of the library", "bar",
       {"dataset": "library", "metrics": ["tracks"], "dimensions": ["genre"], "limit": 12}, group="library",
       description="The genres with the most tracks.")  # fmt: skip
preset("library_decades", "Decades of the library", "bar",
       {"dataset": "library", "metrics": ["tracks"], "dimensions": ["decade"]}, group="library",
       description="Tracks by the decade of their original release.")  # fmt: skip
preset("library_artists", "Artists with the most tracks", "table",
       {"dataset": "library", "metrics": ["tracks", "duration_ms"], "dimensions": ["artist"], "limit": 10}, group="library",
       description="Whose music the library has the most of.", size=(2, 2))  # fmt: skip
preset("library_used", "How much of it you play", "progress", {"dataset": "usage", "metrics": ["played_share"]},
       group="library", description="The share of the library's tracks you played at least once.", size=(1, 1))  # fmt: skip
preset("library_played_times", "How often you play it", "donut",
       {"dataset": "usage", "metrics": ["tracks"], "dimensions": ["played_times"]}, group="library",
       description="The library's tracks by how often you played them.")  # fmt: skip
preset("library_unplayed_genres", "Genres you haven't explored", "table",
       {"dataset": "usage", "metrics": ["never_played", "tracks"], "dimensions": ["genre"], "limit": 10}, group="library",
       description="The genres with the most tracks you never played.", size=(2, 2))  # fmt: skip
preset("library_completeness", "Metadata completeness", "progress", {"dataset": "metadata", "metrics": ["score"]},
       group="library", description="How much of what tracks should have is there, of 100 points.", size=(1, 1))  # fmt: skip
preset("library_missing_metadata", "What is missing", "bar",
       {"dataset": "metadata", "metrics": ["found"], "dimensions": ["check"],
        "filters": {"field": "check", "op": "in", "value": ["artist", "album", "artwork", "date", "genre", "identifier",
                                                           "lyrics"]}},
       group="library", description="Tracks without an artist, album, cover, year, genre, number or lyrics.")  # fmt: skip
preset("library_completeness_over_time", "Completeness over time", "line",
       {"dataset": "growth", "metrics": ["score"], "dimensions": ["day"]}, group="library",
       description="The completeness score of each day the library was counted.", size=(3, 1))  # fmt: skip
preset("library_codecs", "Codecs", "donut", {"dataset": "files", "metrics": ["files"], "dimensions": ["codec"]},
       group="library", description="The library's files by codec.")  # fmt: skip
preset("library_lossless", "Lossless and lossy formats", "donut",
       {"dataset": "files", "metrics": ["size"], "dimensions": ["lossless"]}, group="library",
       description="How much space files in lossless and in lossy formats take. A lossless format alone doesn't make a file "
                   "lossless.")  # fmt: skip
preset("library_below_quality", "Below the wanted quality", "stat",
       {"dataset": "library", "metrics": ["tracks"], "filters": _is("quality_check", "below_quality")}, group="library",
       description="Tracks whose file is below what their quality profile asks for.", size=(1, 1))  # fmt: skip
