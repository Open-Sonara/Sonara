from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from pydantic import AfterValidator, BaseModel, ConfigDict, PlainSerializer, model_validator

from sonara.core.text import storable


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


UTCDateTime = Annotated[datetime, PlainSerializer(_iso, return_type=str, when_used="json")]


class Schema(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


# a word of an address or a body that is compared with what is stored
Storable = Annotated[str, AfterValidator(storable)]


class Written(Schema):
    """A body that is kept, or read through by hand: text that can't be stored and lists in lists without end are
    refused before anything else looks at them."""

    @model_validator(mode="before")
    @classmethod
    def _storable(cls, value: Any) -> Any:
        return storable(value)


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None = None


class Items[T](BaseModel):
    items: list[T]
