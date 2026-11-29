"""Marking REST endpoints deprecated (see "Versioning and compatibility" in Sonara-Docs SDK.md).

A deprecated endpoint keeps working for the documented period and tells clients so in every successful answer::

    @router.get("/old-thing", deprecated=True,
                dependencies=[Depends(deprecated(since=date(2027, 1, 15), sunset=date(2027, 7, 15),
                                                 link="https://github.com/Open-Sonara/Sonara/blob/main/CHANGELOG.md"))])

Answers then carry ``Deprecation: @<unix time>`` (RFC 9745; ``@`` and the time it was deprecated), ``Sunset:
<HTTP date>`` (RFC 8594) when the removal date is known, and ``Link: <…>; rel="deprecation"`` pointing at the
announcement. ``deprecated=True`` on the route marks it in the OpenAPI document too. Nothing is deprecated today.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime, time
from email.utils import format_datetime

from fastapi import Response


def _moment(value: date | datetime) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return datetime.combine(value, time.min, tzinfo=UTC)


def headers(
    *, since: date | datetime, sunset: date | datetime | None = None, link: str | None = None
) -> dict[str, str]:
    """The headers of a deprecated endpoint's answers."""
    out = {"Deprecation": f"@{int(_moment(since).timestamp())}"}
    if sunset is not None:
        out["Sunset"] = format_datetime(_moment(sunset).astimezone(UTC), usegmt=True)
    if link:
        out["Link"] = f'<{link}>; rel="deprecation"; type="text/html"'
    return out


def deprecated(
    *, since: date | datetime, sunset: date | datetime | None = None, link: str | None = None
) -> Callable[[Response], None]:
    """A route dependency that adds the deprecation headers to the route's answers."""
    values = headers(since=since, sunset=sunset, link=link)
    if sunset is not None and _moment(sunset) <= _moment(since):
        raise ValueError("an endpoint is removed (sunset) after it is deprecated")

    def mark(response: Response) -> None:
        response.headers.update(values)

    mark.__name__ = "deprecated_endpoint"
    return mark
