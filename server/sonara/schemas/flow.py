"""Request bodies of the Sonara Flow API (``/api/v1/flow``)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RetryOptions(_In):
    attempts: int = Field(default=0, ge=0, le=5)
    backoff_s: float = Field(default=30, ge=1, le=3600)


class FlowOptionsIn(_In):
    """Per-workflow options (contract §2); ``None`` means "the server's default"."""

    cooldown_s: int | None = Field(default=None, ge=0, le=7 * 86400)
    max_runs_per_hour: int | None = Field(default=None, ge=1, le=10000)
    chain_events: bool | None = None
    timeout_minutes: int | None = Field(default=None, ge=1, le=1440)
    max_actions: int | None = Field(default=None, ge=1, le=10000)
    daily_acquisitions: int | None = Field(default=None, ge=0, le=1000)
    daily_insights: int | None = Field(default=None, ge=0, le=1000)
    concurrency: int | None = Field(default=None, ge=1, le=10)
    retry: RetryOptions | None = None
    on_failure: Literal["stop", "continue"] | None = None


class WorkflowCreate(_In):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    scope: Literal["personal", "shared", "system"] = "personal"
    graph: dict[str, Any] | None = None
    options: FlowOptionsIn | None = None


class WorkflowUpdate(_In):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    options: FlowOptionsIn | None = None
    enabled: bool | None = None


class DraftIn(_In):
    graph: dict[str, Any]
    revision: int = Field(ge=0)


class GraphIn(_In):
    graph: dict[str, Any]


class ShareIn(_In):
    user_id: uuid.UUID | None = None
    role: str | None = Field(default=None, max_length=32)
    access: Literal["view", "run", "edit"]
    name: str | None = Field(default=None, max_length=200)  # ignored (the server fills it in responses)


ManualEntity = Literal["track", "album", "artist", "playlist"]


class RunIn(_In):
    entity_type: ManualEntity | None = None
    entity_id: uuid.UUID | None = None
    input: dict[str, Any] = Field(default_factory=dict)

    @field_validator("input")
    @classmethod
    def _small(cls, value: dict[str, Any]) -> dict[str, Any]:
        import json

        if len(json.dumps(value, default=str)) > 64 * 1024:
            raise ValueError("at most 64 KB")
        return value


class SampleIn(_In):
    entity_type: str | None = Field(default=None, max_length=32)
    entity_id: uuid.UUID | None = None
    payload: dict[str, Any] | None = None
    trigger_node_id: str | None = Field(default=None, max_length=64)


class TestIn(_In):
    graph: dict[str, Any] | None = None
    sample: SampleIn | None = None
    approvals: Literal["approved", "rejected"] | None = None


class DecisionIn(_In):
    decision: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=2000)


class ImportIn(_In):
    file: dict[str, Any]  # a portable workflow file (services/flow/portable.py)
    name: str | None = Field(default=None, min_length=1, max_length=200)  # instead of the file's name


class TemplateUseIn(_In):
    version: str | None = Field(default=None, max_length=32)  # default: the latest release that runs here
    name: str | None = Field(default=None, min_length=1, max_length=200)
