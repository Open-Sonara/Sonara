"""Ready-made widgets about listening (``services/insights/widgets.py``). Keys are stored in dashboards: never rename one."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sonara.services.insights.widgets import preset

__all__: list[str] = []

HALF, WIDE, TALL, SMALL = (2, 1), (4, 1), (2, 2), (1, 1)


def _listening(key: str, title: str, type: str, metrics: list[str], dimensions: list[str] | None = None, *, group: str,
               description: str, size: tuple[int, int] = HALF, dataset: str = "listening",
               options: Mapping[str, Any] | None = None, **query: Any) -> None:  # fmt: skip
    asked = {"dataset": dataset, "metrics": metrics, "dimensions": dimensions or [], **query}
    preset(key, title, type, asked, group=group, description=description, size=size, options=options)


# --- how much -----------------------------------------------------------------------------------------------------------

_listening("listening_time", "Listening time", "stat", ["listened_ms"], group="listening", size=SMALL,
           description="How long you listened.")  # fmt: skip
_listening("listening_plays", "Plays", "stat", ["plays"], group="listening", size=SMALL,
           description="How many tracks you played, without the ones you skipped early.")  # fmt: skip
_listening("listening_average_day", "Average per day", "stat", ["average_per_day"], group="listening", size=SMALL,
           description="Listening time divided by the days of the period, silent days included.")  # fmt: skip
_listening("listening_over_time", "Listening over time", "area", ["listened_ms"], ["day"], group="listening", size=WIDE,
           description="How long you listened, day by day.")  # fmt: skip
_listening("listening_per_month", "Listening per month", "bar", ["listened_ms"], ["month"], group="listening",
           description="How long you listened, month by month.")  # fmt: skip
_listening("listening_completion", "Completion rate", "progress", ["completion_rate"], group="listening", size=SMALL,
           description="Of the plays whose end is known, how many reached it.")  # fmt: skip
_listening("listening_skip_rate", "Skip rate", "progress", ["skip_rate"], group="listening", size=SMALL,
           description="Of everything you started, how much you skipped early.")  # fmt: skip
_listening("listening_endings", "How plays ended", "donut", ["starts"], ["outcome"], group="listening",
           description="Heard to the end, in part, skipped, or continued on another device.")  # fmt: skip
_listening("listening_started_by", "What started the music", "bar", ["plays"], ["source_kind"], group="listening", limit=10,
           description="A mix, radio, search, your library… Recorded since Sonara 1.15.")  # fmt: skip
_listening("listening_devices", "Where you listened", "donut", ["listened_ms"], ["client"], group="listening", limit=6, other=True,
           description="Listening time by device or app.")  # fmt: skip

# --- when ---------------------------------------------------------------------------------------------------------------

_listening("listening_week", "Your week", "heatmap", ["listened_ms"], ["weekday", "hour"], group="time", size=WIDE,
           description="Listening time by weekday and hour.")  # fmt: skip
_listening("listening_hours", "Hours of the day", "bar", ["listened_ms"], ["hour"], group="time",
           description="When in the day you listen.")  # fmt: skip
_listening("listening_months_of_year", "Months of the year", "radar", ["listened_ms"], ["month_of_year"], group="time",
           description="All Januaries together, all Februaries, and so on.")  # fmt: skip
_listening("listening_years", "Months and years", "heatmap", ["listened_ms"], ["year", "month_of_year"], group="time", size=WIDE,
           description="Every month of every year. Choose a long period.")  # fmt: skip
_listening("listening_active_days", "Active days", "stat", ["active_days"], group="time", size=SMALL,
           description="Days with at least one play.")  # fmt: skip
_listening("sessions_count", "Sessions", "stat", ["sessions"], dataset="sessions", group="time", size=SMALL,
           description="How often you sat down to listen.")  # fmt: skip
_listening("sessions_average", "Average session", "stat", ["average_length_ms"], dataset="sessions", group="time", size=SMALL,
           description="How long a session takes, with its pauses.")  # fmt: skip
_listening("sessions_per_week", "Sessions per week", "bar", ["sessions"], ["week"], dataset="sessions", group="time",
           description="How many listening sessions you had, week by week.")  # fmt: skip
_listening("sessions_length", "How long sessions are", "bar", ["sessions"], ["length"], dataset="sessions", group="time",
           description="Sessions by their length.")  # fmt: skip

# --- what ---------------------------------------------------------------------------------------------------------------

_listening("top_tracks", "Top tracks", "table", ["plays", "listened_ms"], ["track"], group="taste", size=TALL, limit=10,
           description="The tracks you played most.")  # fmt: skip
_listening("top_artists", "Top artists", "bar", ["plays"], ["artist"], group="taste", size=TALL, limit=10,
           description="The artists you played most. A play counts for everybody who is credited.")  # fmt: skip
_listening("top_albums", "Top albums", "table", ["plays", "unique_tracks", "completion_rate"], ["album"], group="taste", size=TALL,
           limit=10, description="The albums you played most, with how many of their tracks and how often to the end.")  # fmt: skip
_listening("top_genres", "Top genres", "bar", ["plays"], ["genre"], group="taste", limit=10,
           description="The genres you played most. A play can count for several.")  # fmt: skip
_listening("genres_over_time", "Genres over time", "line", ["plays"], ["month", "genre"], group="taste", size=WIDE, limit=200,
           description="How your genres went up and down, month by month.")  # fmt: skip
_listening("top_playlists", "Top playlists", "bar", ["plays"], ["playlist"], group="taste", limit=10,
           description="Plays you started from a playlist, of tracks that are in it.")  # fmt: skip
_listening("top_decades", "Decades", "bar", ["plays"], ["decade"], group="taste",
           description="Plays by the decade the music first came out in.")  # fmt: skip
_listening("top_languages", "Languages", "bar", ["plays"], ["language"], group="taste", limit=10,
           description="Plays by the language that is sung, where it is known.")  # fmt: skip
_listening("top_versions", "Recording versions", "bar", ["plays"], ["version_type"], group="taste", limit=10,
           description="Covers, remixes, live recordings, nightcore and so on.")  # fmt: skip
_listening("top_producers", "Top producers", "table", ["plays", "unique_tracks"], ["producer"], group="taste", size=TALL, limit=10,
           description="The producers you heard most, where the credits name them.")  # fmt: skip
_listening("listening_moods", "Moods", "radar", ["plays"], ["mood"], group="taste", limit=8,
           description="What the music you played sounds like, estimated from its sound.")  # fmt: skip
_listening("listening_tempo", "Tempo", "histogram", ["plays"], ["bpm"], group="taste",
           description="How fast the music was that you played, in beats per minute.")  # fmt: skip
_listening("listening_different_tracks", "Different tracks", "stat", ["unique_tracks"], group="taste", size=SMALL,
           description="How many different tracks you played.")  # fmt: skip
_listening("listening_replay_rate", "Replay rate", "progress", ["replay_rate"], group="taste", size=SMALL,
           description="How many of the plays were of a track you had already played in the period.")  # fmt: skip
_listening("skipped_tracks", "Skipped most", "table", ["skips", "starts", "skip_rate"], ["track"], group="listening", size=TALL,
           limit=10, sort=[{"by": "skips", "direction": "desc"}],
           description="The tracks you skipped most often.")  # fmt: skip

# --- beside the period before -------------------------------------------------------------------------------------------

_listening("compare_habits", "Your habits", "table", ["plays", "listened_ms", "active_days", "unique_tracks", "completion_rate",
                                                      "replay_rate"], group="comparing", size=HALF,
           description="Six numbers of the period. With a comparison, each shows how it changed.")  # fmt: skip
_listening("compare_years", "Year by year", "bar", ["listened_ms"], ["year"], group="comparing",
           description="Listening time of every year. Choose “All time”.")  # fmt: skip
_listening("compare_weekdays", "Weekdays over the months", "heatmap", ["listened_ms"], ["month", "weekday"], group="comparing", size=WIDE,
           description="Whether your week changed in the course of the months.")  # fmt: skip
