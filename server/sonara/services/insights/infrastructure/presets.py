"""Ready-made widgets about storage, traffic, costs, downloads, automation, the server and one's own devices.

Who may use one follows from the permission of what it asks. Keys are stored in dashboards and reports: never rename one."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sonara.services.insights.widgets import preset


def _add(key: str, title: str, type: str, dataset: str, metrics: Sequence[str], dimensions: Sequence[str], description: str, *,
            size: tuple[int, int] = (2, 1), group: str = "server", **query: Any) -> None:  # fmt: skip
    asked = {"dataset": dataset, "metrics": list(metrics), "dimensions": list(dimensions), **query}
    preset(key, title, type, asked, group=group, description=description, size=size)


# --- storage ---
_add("storage_size", "Storage used", "stat", "storage", ["bytes", "library_bytes", "files"], [],
        "Everything Sonara stores, the library's part of it, and how many files that is.")  # fmt: skip
_add("storage_by_kind", "Storage by kind", "donut", "storage", ["bytes"], ["category"],
        "What takes up space: music, videos, copies, backups and the rest.")  # fmt: skip
_add("storage_by_place", "Storage by place", "bar", "storage", ["bytes"], ["location"],
        "How much is stored in each storage location.", limit=10)  # fmt: skip
_add("storage_over_time", "Storage over time", "area", "storage_days", ["bytes"], ["week"],
        "How much was stored at the end of each week.")  # fmt: skip
_add("storage_growth", "Storage growth", "bar", "storage_days", ["growth_bytes"], ["category"],
        "How much each kind of data grew or shrank.")  # fmt: skip

# --- traffic ---
_add("traffic_total", "Data sent", "stat", "traffic", ["bytes", "estimated_bytes", "remote_share"], [],
        "What was sent to players, the estimated part of it, and how much of it left the home network.")  # fmt: skip
_add("traffic_over_time", "Data sent per day", "line", "traffic", ["counted_bytes", "estimated_bytes"], ["day"],
        "Counted and estimated bytes sent to players on each day.", size=(4, 1))  # fmt: skip
_add("traffic_by_way", "How data was sent", "donut", "traffic", ["bytes"], ["delivery"],
        "From this server's folders, its cache, converted, or straight from a storage provider.")  # fmt: skip
_add("traffic_by_network", "Home and remote", "donut", "traffic", ["bytes"], ["network"],
        "What stayed in the home network and what left it, as far as that is known.")  # fmt: skip
_add("traffic_by_person", "Data sent by person", "bar", "traffic", ["bytes"], ["person"],
        "How much data each person's players received. Never what they played.", limit=10)  # fmt: skip

# --- costs ---
_add("costs_total", "Estimated costs", "stat", "costs", ["cost"], [],
        "What storage providers are estimated to charge, by the prices you set. Never a provider's bill.", size=(1, 1))  # fmt: skip
_add("costs_over_time", "Estimated costs per week", "bar", "costs", ["cost"], ["week"],
        "The estimated costs of each week, by the prices you set.")  # fmt: skip
_add("costs_by_kind", "What costs are for", "donut", "costs", ["cost"], ["category"],
        "Estimated costs for storage, downloads, requests and the rest.")  # fmt: skip
_add("cache_hit_rate", "Remote files found in the cache", "stat", "costs", ["cache_hit_rate", "cache_hits", "cache_misses"], [],
        "How often a remote file was on this server already when somebody played it.")  # fmt: skip

# --- downloads and automation ---
_add("downloads_total", "Downloads", "stat", "acquisition", ["completed", "failed", "success_rate"], [],
        "Downloads that arrived, those that failed, and the part that arrived.")  # fmt: skip
_add("downloads_over_time", "Downloads per week", "bar", "acquisition", ["completed", "failed"], ["week"],
        "Downloads that arrived and that failed in each week.")  # fmt: skip
_add("downloads_by_provider", "Downloads by provider", "table", "acquisition", ["completed", "failed", "success_rate", "average_time"],
        ["provider"], "How each provider did: what arrived, what failed and how long it took.", limit=10)  # fmt: skip
_add("flow_total", "Runs of workflows", "stat", "flow", ["runs", "failures", "success_rate"], [],
        "How often workflows ran, how often they failed, and the part that worked.")  # fmt: skip
_add("flow_by_workflow", "Workflows", "table", "flow", ["runs", "failures", "success_rate", "average_time"], ["workflow"],
        "The workflows that ran the most, how often they failed and how long they took.", limit=10)  # fmt: skip
_add("flow_failing_steps", "Steps that fail", "bar", "flow_steps", ["failed_steps"], ["node"],
        "The steps of workflows that failed the most.", limit=10)  # fmt: skip

# --- the server ---
_add("server_streams", "Streams at the same time", "line", "server", ["streams_peak"], ["day"],
        "The most streams that ran at the same time on each day.", size=(4, 1))  # fmt: skip
_add("server_tasks", "Background tasks", "stat", "server", ["tasks", "task_failures", "task_success_rate"], [],
        "Background tasks that ended, those that failed, and the part that worked.")  # fmt: skip
_add("server_failing_tasks", "Tasks that fail", "bar", "server", ["task_failures"], ["task"],
        "The background tasks that failed the most.", limit=10)  # fmt: skip
_add("server_conversions", "Conversions", "stat", "server", ["transcodes", "transcode_hit_rate", "transcode_time"], [],
        "Songs that were converted, how often a converted copy was there already, and how long one takes.")  # fmt: skip
_add("playback_quality", "How well playback works", "table", "server", ["starts", "start_time", "stalls_per_100", "errors_per_100"],
        ["client"], "How fast songs start and how often they stop or fail, by kind of player.")  # fmt: skip

_add("server_visualizer", "The Visualizer's failures", "table", "server", ["visualizer_starts", "visualizer_errors", "visualizer_stops",
        "visualizer_problems_per_100"], ["client"], "How often pictures of the Visualizer failed or were too slow, by kind of player.")  # fmt: skip

# --- one's own devices ---
_add("devices_listening", "Listening by device", "bar", "devices", ["listened_ms"], ["device"],
        "How long you listened on each of your devices and apps.", group="listening", limit=10)  # fmt: skip
_add("devices_quality", "Quality you heard", "donut", "devices", ["plays"], ["quality"],
        "How many of your plays were lossless, compressed or converted by the server.", group="listening")  # fmt: skip
_add("devices_sources", "What started your plays", "bar", "devices", ["plays"], ["source"],
        "Mixes, radio, search and whatever else your plays were started from.", group="listening", limit=10)  # fmt: skip
_add("devices_traffic", "Data sent to your devices", "bar", "device_traffic", ["bytes"], ["device"],
        "How much data each of your devices and apps received.", group="listening", limit=10)  # fmt: skip
