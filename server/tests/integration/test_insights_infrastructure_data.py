"""Phase 43, Insights about storage, traffic, costs, downloads, automation and the server: the datasets. Expected numbers
are worked out by hand beside each test. Nothing contacts the internet."""

from __future__ import annotations

import json
import uuid
from datetime import date
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import StorageProvider, User
from sonara.services.insights.infrastructure.names import OWN
from sonara.services.insights.query import datasets
from tests.infrastructure_helpers import (
    GIB,
    MB,
    SECRET,
    D,
    day,
    location,
    metric,
    provider,
    sent,
    size,
    step,
    usage,
    workflow,
)
from tests.insights_helpers import ask, make_device, make_user, rows, totals

pytestmark = pytest.mark.integration
WEEK = (day(6), D)  # 12 to 18 March


@pytest.fixture
def admin(db: Session) -> User:
    return make_user(db, "boss", role="admin")


def label(answer: dict[str, Any], dimension: str) -> dict[str | None, str]:
    return {r["keys"][dimension]["id"]: r["keys"][dimension]["label"] for r in answer["rows"]}


def coverage(answer: dict[str, Any]) -> dict[str, tuple[int, int, str]]:
    return {c["key"]: (c["known"], c["total"], c["of"]) for c in answer["coverage"]}


def one(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v["value"] for k, v in row["values"].items()}


def every(db: Session, user: User, metrics: list[str], **query: Any) -> dict[str, Any]:
    """The totals of more numbers than one question may ask for."""
    found: dict[str, Any] = {}
    for at in range(0, len(metrics), 6):
        found |= totals(ask(db, user, metrics[at : at + 6], **query))
    return found


# --- traffic ----------------------------------------------------------------------------------------------------------


def test_traffic_by_way_network_and_place(db: Session, admin: User) -> None:
    cloud = location(db, provider(db))
    sent(db, day(6), delivery="local", network="local", exact=4 * MB, requests=2)  # this server's own folders
    sent(db, day(5), at=cloud, delivery="cached", exact=1 * MB, requests=3)
    sent(db, day(5), at=cloud, delivery="direct", estimated=3 * MB, links=1)
    sent(db, D, at=cloud, delivery="transcoded", network=None, exact=2 * MB, requests=1)
    wanted = ["bytes", "counted_bytes", "estimated_bytes", "requests", "links", "cached_share", "direct_share",
              "converted_share", "remote_share"]  # fmt: skip
    assert every(db, admin, wanted, dataset="traffic", period=WEEK) == {
        "bytes": 10 * MB, "counted_bytes": 7 * MB, "estimated_bytes": 3 * MB, "requests": 6, "links": 1,
        "cached_share": 10.0, "direct_share": 30.0, "converted_share": 20.0,
        "remote_share": 50.0,  # 4 of the 8 MB whose network is known
    }  # fmt: skip
    answer = ask(db, admin, ["bytes", "remote_share"], dataset="traffic", period=WEEK)
    assert coverage(answer) == {"bytes": (7 * MB, 10 * MB, "bytes"), "network": (8 * MB, 10 * MB, "bytes")}
    assert answer["basis"] == "incomplete"

    by_way = ask(db, admin, ["bytes"], ["delivery"], dataset="traffic", period=WEEK)
    assert rows(by_way, "bytes") == {
        "local": 4 * MB,
        "direct": 3 * MB,
        "transcoded": 2 * MB,
        "cached": 1 * MB,
    }
    by_place = ask(db, admin, ["bytes"], ["location"], dataset="traffic", period=WEEK)
    assert rows(by_place, "bytes") == {str(cloud.id): 6 * MB, OWN: 4 * MB}
    assert label(by_place, "location") == {str(cloud.id): "Music bucket", OWN: "This server's own folders"}
    by_network = ask(db, admin, ["bytes"], ["network"], dataset="traffic", period=WEEK)
    assert rows(by_network, "bytes") == {"local": 4 * MB, "remote": 4 * MB, None: 2 * MB}

    # the filter a row leads to gives that row's number again
    drill = next(r["drill"] for r in by_place["rows"] if r["keys"]["location"]["id"] == str(cloud.id))
    assert totals(ask(db, admin, ["bytes"], dataset="traffic", period=WEEK, filters=drill)) == {
        "bytes": 6 * MB
    }


def test_days_without_traffic_are_0_only_after_the_first_one(db: Session, admin: User) -> None:
    sent(db, day(3), exact=5 * MB)
    sent(db, day(1), exact=7 * MB)
    answer = ask(db, admin, ["bytes"], ["day"], dataset="traffic", period=WEEK)
    assert rows(answer, "bytes") == {str(day(3)): 5 * MB, str(day(2)): 0, str(day(1)): 7 * MB, str(D): 0}
    assert coverage(answer) == {"day": (4, 7, "days")}
    assert [w["code"] for w in answer["warnings"]] == ["before_recording"]
    # a period before anything was recorded isn't 0
    before = ask(db, admin, ["bytes", "cached_share"], dataset="traffic", period=(day(30), day(20)))
    assert totals(before) == {"bytes": None, "cached_share": None}


def test_comparison_with_a_time_before_recording_says_nothing(db: Session, admin: User) -> None:
    sent(db, day(6), exact=1 * MB)
    sent(db, D, exact=1 * MB)
    answer = ask(db, admin, ["bytes"], ["media"], dataset="traffic", period=WEEK, compare="previous")
    nothing = {"value": 2 * MB, "previous": None, "change": None, "percent": None, "new": False}
    assert answer["totals"]["bytes"] == nothing and answer["rows"][0]["values"]["bytes"] == nothing
    assert "comparison_before_recording" in [w["code"] for w in answer["warnings"]]
    sent(db, day(10), exact=1 * MB)  # now half of the earlier week is known: no percentage from that either
    partly = ask(db, admin, ["bytes"], dataset="traffic", period=WEEK, compare="previous")["totals"]["bytes"]
    assert partly == {"value": 2 * MB, "previous": MB, "change": MB, "percent": None, "new": False}
    sent(db, day(13), exact=1 * MB)
    whole = ask(db, admin, ["bytes"], dataset="traffic", period=WEEK, compare="previous")
    assert whole["totals"]["bytes"]["percent"] == 0.0


def test_traffic_by_person_and_device_names_no_device(db: Session, admin: User) -> None:
    ana = make_user(db, "ana")
    phone = make_device(db, ana, f"{SECRET} phone", "mobile")
    sent(db, D, user=ana, device=phone.id, exact=3 * MB)
    sent(db, D, user=ana, device=uuid.uuid4(), exact=2 * MB)  # a device that was deleted
    sent(db, D, exact=1 * MB)  # a shared link
    people = ask(db, admin, ["bytes"], ["person"], dataset="traffic", period=WEEK)
    assert label(people, "person") == {str(ana.id): "ana", None: "Not known"}
    devices = ask(db, admin, ["bytes"], ["device"], dataset="traffic", period=WEEK)
    shown = [
        (r["keys"]["device"]["label"], r["keys"]["device"]["detail"], one(r)["bytes"])
        for r in devices["rows"]
    ]
    assert shown == [("Phone", "ana", 3 * MB), ("Deleted device", None, 2 * MB), ("Not known", None, MB)]
    assert SECRET not in json.dumps([people, devices])


def test_today_counts_before_it_is_written(db: Session, admin: User) -> None:
    from sonara.services.storage import metering

    metering.record_transfer(location_id=None, user_id=admin.id, device_id=None, media_type="audio",
                             traffic_class="interactive", delivery="local", exact_bytes=900, requests=1,
                             network="local")  # fmt: skip
    answer = ask(db, admin, ["bytes", "requests"], dataset="traffic", period="today", now=utcnow())
    assert totals(answer) == {"bytes": 900, "requests": 1}


# --- storage ----------------------------------------------------------------------------------------------------------


def test_storage_now_by_kind_or_by_place(db: Session, admin: User) -> None:
    cloud = location(db, provider(db, "Attic", flavor="r2"))
    size(db, day(1), "audio", 999)  # yesterday's numbers are history
    size(db, D, "audio", 100, files=10)
    size(db, D, "video", 40, files=2)
    size(db, D, "replica", 100, at=cloud, files=10)
    size(db, D, "media_cache", 25, files=3)
    size(db, D, "database", 7, files=None)
    answer = ask(db, admin, ["bytes", "library_bytes", "files"], dataset="storage")
    assert totals(answer) == {"bytes": 272, "library_bytes": 140, "files": 25}
    by_kind = ask(db, admin, ["bytes"], ["category"], dataset="storage")
    assert rows(by_kind, "bytes") == {
        "audio": 100,
        "replica": 100,
        "video": 40,
        "media_cache": 25,
        "database": 7,
    }
    by_backend = ask(db, admin, ["bytes"], ["backend"], dataset="storage")
    assert label(by_backend, "backend") == {"disk": "This server's disk", "r2": "Cloudflare R2"}
    assert rows(by_backend, "bytes") == {"disk": 172, "r2": 100}
    assert SECRET not in json.dumps([answer, by_kind, by_backend])


def test_a_folder_that_could_not_be_measured_keeps_its_last_size(db: Session, admin: User) -> None:
    size(db, day(3), "transcode_cache", 50)
    size(db, day(3), "audio", 100)
    size(db, D, "transcode_cache", None)
    size(db, D, "staging", None)  # never measured
    size(db, D, "audio", 130)
    answer = ask(db, admin, ["bytes"], ["category"], dataset="storage")
    assert rows(answer, "bytes") == {"audio": 130, "transcode_cache": 50, "staging": None}
    assert coverage(answer) == {"bytes": (2, 3, "kinds of data")}


def test_storage_over_time_is_the_size_at_the_end_of_each_step(db: Session, admin: User) -> None:
    # 26 and 27 February, 2, 16 and 18 March: the weeks from Monday 23 February, 2 March and 16 March
    for back, audio, cache in ((20, 100, 10), (19, 110, 10), (16, 120, 40), (2, 150, 0), (0, 160, 5)):
        size(db, day(back), "audio", audio)
        size(db, day(back), "transcode_cache", cache)
    answer = ask(db, admin, ["bytes", "library_bytes", "growth_bytes"], ["week"], dataset="storage_days",
                 period=(day(20), D))  # fmt: skip
    assert rows(answer, "bytes") == {
        "2026-02-23": 120,
        "2026-03-02": 160,
        "2026-03-09": None,
        "2026-03-16": 165,
    }
    assert rows(answer, "library_bytes")["2026-03-16"] == 160
    # the first step grows from its own first day (110 to 120), the next ones from what was there before them
    assert rows(answer, "growth_bytes") == {
        "2026-02-23": 10, "2026-03-02": 40, "2026-03-09": None, "2026-03-16": 5}  # fmt: skip
    whole = ask(db, admin, ["bytes", "growth_bytes"], dataset="storage_days", period=(day(20), D))
    assert totals(whole) == {"bytes": 165, "growth_bytes": 55}


def test_something_measured_for_the_first_time_has_not_grown(db: Session, admin: User) -> None:
    size(db, day(2), "audio", 100)
    size(db, day(2), "backup", None)
    size(db, D, "audio", 110)
    size(db, D, "backup", 5000)
    answer = ask(db, admin, ["growth_bytes"], dataset="storage_days", period=WEEK)
    assert totals(answer) == {"growth_bytes": 10}


def test_the_built_in_provider_is_this_server(db: Session, admin: User) -> None:
    size(db, D, "backup", 12)
    own = db.scalar(select(StorageProvider).where(StorageProvider.builtin.is_(True)))
    answer = ask(db, admin, ["bytes"], ["provider"], dataset="storage")
    assert rows(answer, "bytes") == {str(own.id) if own else None: 12}


# --- costs ------------------------------------------------------------------------------------------------------------


def test_costs_per_day_and_by_what_is_charged(db: Session, admin: User) -> None:
    """0.031 per GiB and month of March: 0.001 a day for each stored GiB; 0.10 per GiB read."""
    at = provider(db, pricing={"currency": "EUR", "per_gb_month": 0.031, "per_gb_egress": 0.1})
    place = location(db, at)
    usage(db, day(2), place, stored_bytes=100 * GIB)
    usage(db, day(1), place, stored_bytes=200 * GIB, downloaded_bytes=2 * GIB, requests_class_b=30)
    usage(db, D, place, stored_bytes=200 * GIB, requests_class_a=12, requests_list=5)
    answer = ask(db, admin, ["cost", "downloaded_bytes", "read_requests", "write_requests", "list_requests"],
                 ["day"], dataset="costs", period=(day(2), D))  # fmt: skip
    assert rows(answer, "cost") == {str(day(2)): pytest.approx(0.1), str(day(1)): pytest.approx(0.4),
                                    str(D): pytest.approx(0.2)}  # fmt: skip
    assert rows(answer, "write_requests")[str(D)] == 7 and rows(answer, "list_requests")[str(D)] == 5
    assert answer["currency"] == "EUR" and answer["basis"] == "estimated"
    parts = ask(db, admin, ["cost"], ["category"], dataset="costs", period=(day(2), D))
    assert rows(parts, "cost") == {"storage": pytest.approx(0.5), "egress": pytest.approx(0.2)}
    with pytest.raises(ValidationFailed):
        ask(db, admin, ["cost", "read_requests"], ["category"], dataset="costs", period=WEEK)


def test_costs_and_traffic_agree_with_the_usage_page(db: Session, admin: User) -> None:
    from sonara.services.storage import costs

    at = provider(db, pricing={"currency": "EUR", "per_gb_month": 0.02, "per_gb_egress": 0.09, "free_egress_gb": 1,
                               "fixed_monthly": 5})  # fmt: skip
    place = location(db, at)
    usage(db, day(3), place, stored_bytes=50 * GIB, downloaded_bytes=4 * GIB)
    usage(db, day(1), place, downloaded_bytes=3 * GIB)
    sent(db, day(2), at=place, delivery="direct", estimated=2 * GIB, links=4)
    sent(db, day(2), at=place, delivery="gateway", exact=1 * GIB, requests=9)
    report = costs.usage_report(db, period="custom", start=day(3), end=D)
    period = (day(3), D)
    shown = totals(ask(db, admin, ["cost", "downloaded_bytes"], dataset="costs", period=period))
    assert shown["downloaded_bytes"] == report["locations"][0]["totals"]["downloaded_bytes"] == 7 * GIB
    assert shown["cost"] == pytest.approx(report["locations"][0]["totals"]["estimated_cost"], abs=1e-5)
    assert shown["cost"] > 0
    traffic = totals(
        ask(db, admin, ["counted_bytes", "estimated_bytes", "links"], dataset="traffic", period=period)
    )
    both = report["transfer"]["totals"]
    assert traffic == {"counted_bytes": both["exact_bytes"], "estimated_bytes": both["estimated_bytes"],
                       "links": both["presigns"]}  # fmt: skip


def test_days_without_prices_have_no_cost(db: Session, admin: User) -> None:
    at = provider(db, pricing={"currency": "EUR", "per_gb_month": 0.031, "valid_from": str(D)})
    place = location(db, at)
    for back in (1, 0):
        usage(db, day(back), place, stored_bytes=100 * GIB)
    answer = ask(db, admin, ["cost"], ["day"], dataset="costs", period=(day(1), D))
    assert rows(answer, "cost") == {str(day(1)): None, str(D): pytest.approx(0.1)}
    assert coverage(answer) == {"cost": (1, 2, "days")}


def test_costs_in_two_currencies_ask_for_one(db: Session, admin: User) -> None:
    euro = location(
        db, provider(db, "Euro", pricing={"currency": "EUR", "per_gb_month": 0.031}), "Euro bucket"
    )
    other = provider(db, "Dollar", pricing={"currency": "USD", "per_gb_month": 0.062})
    dollar = location(db, other, "Dollar bucket")
    for place in (euro, dollar):
        usage(db, D, place, stored_bytes=100 * GIB)
    with pytest.raises(ValidationFailed) as refused:
        ask(db, admin, ["cost"], ["location"], dataset="costs", period=(D, D))
    assert "EUR and USD" in json.dumps(refused.value.details)
    by = {"field": "currency", "op": "eq", "value": "USD"}
    answer = ask(db, admin, ["cost"], ["location"], dataset="costs", period=(D, D), filters=by)
    assert answer["currency"] == "USD" and rows(answer, "cost") == {str(dollar.id): pytest.approx(0.2)}
    at_euro = {"all": [{"field": "location", "op": "eq", "value": str(euro.id)},
                       {"field": "month", "op": "eq", "value": "2026-03"}]}  # fmt: skip
    assert ask(db, admin, ["cost"], dataset="costs", period=(D, D), filters=at_euro)["currency"] == "EUR"
    # bytes have no currency
    assert totals(ask(db, admin, ["uploaded_bytes"], dataset="costs", period=(D, D))) == {"uploaded_bytes": 0}


# --- downloads --------------------------------------------------------------------------------------------------------


def test_downloads_count_what_was_recorded(db: Session, admin: User) -> None:
    ana = make_user(db, "ana")
    step(
        db, day(9), "completed", basis="backfilled", bytes=1
    )  # put together from what was left: not in any rate
    step(db, day(4), "requested", user=ana)
    step(
        db,
        day(4),
        "completed",
        user=ana,
        bytes=8 * MB,
        seconds=20,
        quality={"codec": "opus", "lossless": False},
    )
    step(db, day(3), "completed", user=ana, bytes=30 * MB, seconds=40, provider="jamendo",
         quality={"codec": "flac", "lossless": True}, origin_kind="quality_upgrade")  # fmt: skip
    step(db, day(3), "retried", user=ana, failure_kind="transient")
    step(db, day(3), "failed", failure_kind="unavailable")
    step(db, day(2), "skipped")
    wanted = ["requested", "completed", "failed", "skipped", "retries", "success_rate", "average_time",
              "received_bytes"]  # fmt: skip
    assert every(db, admin, wanted, dataset="acquisition", period=WEEK) == {"requested": 1, "completed": 2, "failed": 1, "skipped": 1, "retries": 1,
                              "success_rate": 66.7, "average_time": 30_000, "received_bytes": 38 * MB}  # fmt: skip
    assert coverage(ask(db, admin, ["failed"], dataset="acquisition", period=WEEK)) == {"day": (5, 7, "days")}
    reasons = ask(db, admin, ["failed", "retries"], ["failure"], dataset="acquisition", period=WEEK)
    assert rows(reasons, "failed") == {"unavailable": 1, "transient": 0}
    by_source = ask(
        db, admin, ["completed", "success_rate"], ["provider"], dataset="acquisition", period=WEEK
    )
    assert rows(by_source, "success_rate") == {"youtube": 50.0, "jamendo": 100.0}
    assert label(by_source, "provider")["jamendo"] == "Jamendo"
    quality = ask(db, admin, ["completed"], ["quality"], dataset="acquisition", period=WEEK)
    assert rows(quality, "completed") == {"lossless": 1, "lossy": 1}
    with pytest.raises(ValidationFailed):  # what failed never had a quality, so every one would be at 100 %
        ask(db, admin, ["success_rate"], ["quality"], dataset="acquisition", period=WEEK)


def test_one_sees_only_ones_own_downloads(db: Session) -> None:
    ana, ben = make_user(db, "ana", role="library_manager"), make_user(db, "ben")
    assert ana.has_permission("acquisition.request") and not ana.has_permission("acquisition.manage")
    step(db, day(1), "completed", user=ana, bytes=5)
    step(db, day(1), "failed", user=ben, failure_kind="internal")
    step(db, day(1), "failed", failure_kind="internal")
    answer = ask(db, ana, ["completed", "failed"], dataset="acquisition", period=WEEK)
    assert totals(answer) == {"completed": 1, "failed": 0}
    with pytest.raises(Forbidden):
        ask(db, ana, ["completed"], ["person"], dataset="acquisition", period=WEEK)
    about_ben = {"field": "person", "op": "eq", "value": str(ben.id)}
    with pytest.raises(Forbidden):
        ask(db, ana, ["completed"], dataset="acquisition", period=WEEK, filters=about_ben)


# --- automation -------------------------------------------------------------------------------------------------------


def test_runs_of_ones_own_workflows(db: Session, admin: User) -> None:
    ana, ben = make_user(db, "ana"), make_user(db, "ben")
    mine, theirs = workflow(db, ana, "Weekly mix"), workflow(db, ben, f"{SECRET} plan")
    metric(db, day(2), "flow_run", str(mine.id), "schedule", "completed", n=3, ms=6000, top=3000)
    metric(db, day(2), "flow_run", str(mine.id), "schedule", "skipped", n=40)
    metric(db, day(1), "flow_run", str(mine.id), "manual", "failed", ms=1000, top=1000)
    metric(db, day(1), "flow_run", str(mine.id), "event", "timed_out", ms=9000, top=9000)
    metric(db, day(1), "flow_run", str(theirs.id), "event", "completed", n=7, ms=700, top=100)
    metric(db, day(1), "flow_run", str(uuid.uuid4()), "event", "completed", n=2, ms=200, top=100)
    wanted = ["runs", "completed", "failures", "skipped", "success_rate", "average_time", "longest_time"]
    assert every(db, ana, wanted, dataset="flow", period=WEEK) == {"runs": 5, "completed": 3, "failures": 2, "skipped": 40, "success_rate": 60.0,
                              "average_time": 3200, "longest_time": 9000}  # fmt: skip
    named = ask(db, ana, ["runs"], ["workflow"], dataset="flow", period=WEEK)
    assert label(named, "workflow") == {str(mine.id): "Weekly mix"} and SECRET not in json.dumps(named)
    everybody = ask(db, admin, ["runs"], ["workflow"], dataset="flow", period=WEEK)
    assert set(label(everybody, "workflow").values()) == {"Deleted workflow", "Weekly mix", f"{SECRET} plan"}
    # asking for somebody else's workflow by its id finds nothing
    other = {"field": "workflow", "op": "eq", "value": str(theirs.id)}
    assert totals(ask(db, ana, ["runs"], dataset="flow", period=WEEK, filters=other)) == {"runs": 0}
    with pytest.raises(Forbidden):
        ask(db, ana, ["steps"], dataset="flow_steps", period=WEEK)


def test_failing_steps(db: Session, admin: User) -> None:
    metric(db, day(1), "flow_node", "action.download", "", "completed", n=6, ms=600)
    metric(db, day(1), "flow_node", "action.download", "timeout", "failed", n=2, ms=1000)
    metric(db, day(1), "flow_node", "logic.if", "", "completed", n=8, ms=80)
    metric(db, day(1), "flow_node", "logic.if", "", "skipped", n=5)
    metric(db, day(1), "flow_retry", "action.download", n=4)
    answer = ask(db, admin, ["steps", "failed_steps", "failure_rate", "step_time", "retries"], ["node"],
                 dataset="flow_steps", period=WEEK, sort=[{"by": "failed_steps"}])  # fmt: skip
    assert [r["keys"]["node"]["id"] for r in answer["rows"]] == ["action.download", "logic.if"]
    assert one(answer["rows"][0]) == {"steps": 8, "failed_steps": 2, "failure_rate": 25.0, "step_time": 200,
                                      "retries": 4}  # fmt: skip
    errors = ask(db, admin, ["failed_steps"], ["error"], dataset="flow_steps", period=WEEK)
    assert rows(errors, "failed_steps") == {"timeout": 2} and label(errors, "error") == {"timeout": "Timeout"}
    with pytest.raises(ValidationFailed):
        ask(db, admin, ["retries"], ["error"], dataset="flow_steps", period=WEEK)


# --- the server -------------------------------------------------------------------------------------------------------


def test_the_servers_numbers(db: Session, admin: User) -> None:
    metric(
        db, day(40), "flow_run", str(uuid.uuid4()), "event", "completed"
    )  # older, but not one of these counters
    metric(db, day(2), "streams", "all", n=1440, ms=720, top=4)
    metric(db, day(1), "streams", "all", n=1440, ms=2160, top=7)
    metric(db, day(1), "streams", "remote", n=1440, ms=1440, top=3)
    metric(db, day(1), "transcode", "opus", "hit", "cache", n=30)
    metric(db, day(1), "transcode", "opus", "made", "cache", n=8, ms=16_000)
    metric(db, day(1), "transcode", "mp3", "made", "live", n=1, ms=2_000)
    metric(db, day(1), "transcode", "mp3", "busy", "live", n=1)
    metric(db, day(1), "playback_start", "web", "stream", "remote", n=50, ms=20_000)
    metric(db, day(1), "playback_stall", "web", "stream", "remote", n=5, ms=10_000)
    metric(db, day(1), "playback_error", "web", "stream", "decode", n=1)
    wanted = ["streams_average", "streams_peak", "transcodes", "transcode_failures", "transcode_hit_rate",
              "transcode_success_rate", "transcode_time", "start_time", "stalls_per_100", "errors_per_100",
              "stall_time", "tasks"]  # fmt: skip
    assert every(db, admin, wanted, dataset="server", period=WEEK) == {
        "streams_average": 1.0, "streams_peak": 7, "transcodes": 10, "transcode_failures": 1,
        "transcode_hit_rate": 76.9, "transcode_success_rate": 90.0, "transcode_time": 2000, "start_time": 400,
        "stalls_per_100": 10.0, "errors_per_100": 2.0, "stall_time": 10_000, "tasks": 0,
    }  # fmt: skip
    daily = ask(db, admin, ["streams_peak", "streams_average"], ["day"], dataset="server", period=(day(3), D))
    assert rows(daily, "streams_peak") == {
        str(day(2)): 4,
        str(day(1)): 7,
        str(D): None,
    }  # no sample isn't no stream
    scopes = ask(db, admin, ["streams_average"], ["scope"], dataset="server", period=(day(1), D))
    assert rows(scopes, "streams_average") == {"all": 1.5, "remote": 1.0}
    with pytest.raises(ValidationFailed) as refused:
        ask(db, admin, ["tasks"], ["codec"], dataset="server", period=WEEK)
    assert "Background task" in json.dumps(refused.value.details)


def test_background_tasks_and_queues(db: Session, admin: User) -> None:
    metric(db, D, "task", "storage.usage_flush", "succeeded", n=9, ms=900)
    metric(db, D, "task", "storage.usage_flush", "failed", n=1, ms=50)
    metric(db, D, "task", "storage.usage_flush", "retried", n=3, ms=30)
    metric(db, D, "queue_depth", "default", n=100, ms=50, top=6)
    metric(db, D, "queue_depth", "downloads", n=100, ms=0, top=0)
    wanted = ["tasks", "task_failures", "task_retries", "task_success_rate", "task_time"]
    answer = ask(db, admin, wanted, ["task"], dataset="server", period=(D, D))
    assert one(answer["rows"][0]) == {"tasks": 10, "task_failures": 1, "task_retries": 3, "task_success_rate": 90.0,
                                      "task_time": 100}  # fmt: skip
    assert answer["rows"][0]["keys"]["task"]["label"] == "Storage · usage flush"
    queues = ask(db, admin, ["queue_average", "queue_peak"], ["queue"], dataset="server", period=(D, D))
    assert rows(queues, "queue_average") == {"default": 0.5, "downloads": 0.0}


# --- who may ask, and what never appears ------------------------------------------------------------------------------

INFRASTRUCTURE = (
    "storage",
    "storage_days",
    "traffic",
    "costs",
    "acquisition",
    "flow",
    "flow_steps",
    "server",
)
MUSIC = {"track", "artist", "album", "genre", "work", "playlist", "collection"}


def test_permissions(db: Session, admin: User) -> None:
    """Somebody who may only listen asks none of it, and neither does an API key of an administrator."""
    guest = make_user(db, "guest", role="restricted")
    for key in INFRASTRUCTURE:
        ds = datasets.get(key)
        assert ds is not None and ds.scope == "administrative", key
        for who, via_key in ((guest, False), (admin, True)):
            with pytest.raises(Forbidden):
                ask(db, who, [ds.metrics[0].key], dataset=key, period="last_7", via_key=via_key)


def test_people_and_music_are_never_combined(db: Session, admin: User) -> None:
    """Every dimension and field that says something about a person, with every one about music."""
    for key in INFRASTRUCTURE:
        ds = datasets.get(key)
        assert ds is not None
        parts = [*ds.dimensions, *ds.fields]
        people = {p.key for p in parts if p.entity in ("account", "listener_device")}
        assert people == {p.key for p in parts if p.subject == "person"}, key
        assert {p.key for p in parts if p.entity in MUSIC} == {
            p.key for p in parts if p.subject == "music"
        }, key
    track = {"field": "track", "op": "eq", "value": str(uuid.uuid4())}
    queries: tuple[dict[str, Any], ...] = (
        {"dimensions": ["person"], "filters": track},
        {"filters": {"all": [track, {"field": "person", "op": "empty"}]}},
    )
    for query in queries:
        with pytest.raises(ValidationFailed) as refused:
            ask(db, admin, ["completed"], dataset="acquisition", period=WEEK, **query)
        assert "private" in json.dumps(refused.value.details)


def test_no_answer_names_a_path_a_bucket_an_address_or_a_device(db: Session, admin: User) -> None:
    """Every metric by every dimension of every dataset, over a server where all of those are called the same."""
    ana = make_user(db, "ana")
    cloud = location(db, provider(db, pricing={"currency": "EUR", "per_gb_month": 0.02}))
    disk = location(db, provider(db, "Disk", kind="local", flavor="disk"), "Disk folder")
    for place in (cloud, disk):
        size(db, D, "audio", 10, at=place)
        usage(db, D, place, stored_bytes=10, downloaded_bytes=3)
        sent(db, D, at=place, user=ana, device=make_device(db, ana, f"{SECRET} box").id, exact=10, requests=1)
    step(db, D, "failed", user=ana, failure_kind="internal")
    mix = workflow(db, ana, "Mix", description=SECRET, options={"note": SECRET})
    metric(db, D, "flow_run", str(mix.id), "event", "failed")
    metric(db, D, "flow_node", "action.download", "timeout", "failed")
    metric(db, D, "task", "storage.usage_flush", "failed")
    asked = 0
    for key in INFRASTRUCTURE:
        ds = datasets.get(key)
        assert ds is not None
        for dimension in [None, *(d.key for d in ds.dimensions)]:
            for m in ds.metrics:
                try:
                    answer = ask(
                        db, admin, [m.key], [dimension] if dimension else [], dataset=key, period=(D, D)
                    )
                except ValidationFailed:
                    continue  # a number that isn't known by this
                asked += 1
                assert SECRET not in json.dumps(answer), f"{key}.{m.key} by {dimension}"
    assert asked > 250


def test_many_rows_are_added_up_in_the_database(db: Session, admin: User) -> None:
    """A year of 60 people with two devices each: 43,800 rows become 13 months within the time limit."""
    db.execute(
        text("""
        INSERT INTO transfer_usage_records
            (id, day, user_id, device_id, media_type, traffic_class, delivery, network, exact_bytes, requests)
        SELECT gen_random_uuid(), DATE '2025-03-19' + d, md5('p' || p)::uuid, md5('p' || p || 'd' || v)::uuid, 'audio',
               'interactive', 'local', 'local', 1000, 2
        FROM generate_series(0, 364) d, generate_series(1, 60) p, generate_series(1, 2) v
    """)
    )
    db.commit()
    year = (date(2025, 3, 19), D)
    answer = ask(db, admin, ["bytes", "requests"], ["month"], dataset="traffic", period=year)
    assert totals(answer) == {"bytes": 43_800_000, "requests": 87_600}
    assert rows(answer, "bytes")["2025-04"] == 30 * 120 * 1000 and len(answer["rows"]) == 13
    people = ask(db, admin, ["bytes"], ["person"], dataset="traffic", period=year, limit=5, other=True)
    assert people["total_rows"] == 60 and people["other"][0]["values"]["bytes"]["value"] == 55 * 730_000
