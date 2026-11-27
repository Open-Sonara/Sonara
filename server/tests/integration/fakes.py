"""Fake acquisition provider and helpers shared by acquisition and subscription tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import DownloadJob
from sonara.providers.acquisition import youtube
from sonara.providers.acquisition.base import (
    AcquisitionError,
    CollectionInfo,
    MediaInfo,
    Progress,
    ProgressSink,
    SourceRef,
)
from sonara.services import acquisition
from tests.audio import make_mp3
from tests.helpers import ApiClient

V1, V2, V3 = "aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"
CHANNEL = "UC" + "x" * 22
PLAYLIST = "PLtestplaylist123"


class FakeProvider:
    id = "youtube"
    name = "Fake YouTube"

    def __init__(self) -> None:
        self.media: dict[str, MediaInfo] = {}
        self.errors: dict[str, AcquisitionError] = {}
        self.collection: CollectionInfo | None = None
        self.on_acquire: Any = None
        self.acquired: list[str] = []
        self.search_results: dict[str, list[str]] = {}
        self.searches: list[str] = []

    def add(self, video_id: str, title: str, uploader: str = "Fake Channel", **kw: Any) -> None:
        self.media[video_id] = MediaInfo(ref=youtube.video(video_id), title=title, uploader=uploader,
                                         channel_id=kw.pop("channel_id", CHANNEL), duration_s=kw.pop("duration_s", 200), **kw)  # fmt: skip

    def parse(self, url: str) -> SourceRef:
        return youtube.parse_source(url)

    def describe(self, ref: SourceRef) -> MediaInfo:
        if ref.id in self.errors:
            raise self.errors[ref.id]
        return self.media[ref.id]

    def enumerate(self, ref: SourceRef, *, limit: int) -> CollectionInfo:
        assert self.collection is not None
        return self.collection

    def search(self, query: str, *, limit: int) -> list[MediaInfo]:
        self.searches.append(query)
        return [self.media[i] for i in self.search_results.get(query.lower(), [])][:limit]

    def acquire(self, ref: SourceRef, workdir: Path, progress: ProgressSink, *, max_bytes: int) -> Path:
        self.acquired.append(ref.id)
        if self.on_acquire:
            self.on_acquire(ref, progress)
        if not progress(Progress(downloaded_bytes=10, total_bytes=100, speed_bps=50.0, eta_s=2)):
            raise AcquisitionError("Cancelled.", "cancelled")
        info = self.media[ref.id]
        return make_mp3(workdir / f"{ref.id}.mp3", title=None, artist=None, album=None, track=None, year=None,
                        seconds=info.duration_s or 60)  # fmt: skip

    def health(self) -> dict[str, object]:
        return {"provider": "youtube", "status": "ok", "yt_dlp_version": "fake"}


def grant(api: ApiClient, scope: str, url: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"scope_type": scope, "url": url, "label": scope}
    if scope == "provider":
        body["confirm_all"] = True
    r = api.post("/api/v1/acquisition/sources", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def run_jobs(db: Session) -> list[str]:
    db.expire_all()
    ids = list(
        db.scalars(
            select(DownloadJob.id).where(DownloadJob.state == "queued").order_by(DownloadJob.created_at)
        )
    )
    return [acquisition.run(i, "test") for i in ids]
