"""Sonara Quality (Phase 36), QC: routes for the Collections, Flow, notification and Rewind integration, if any are
needed (most of QC's work extends existing routers: collections, flow, notifications, rewind). Registered by the
foundation so QC never edits ``api/v1/__init__.py``; empty until QC adds routes (``tags=["quality"]``, permission
dependencies as in the other Quality routers).
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["quality"])
