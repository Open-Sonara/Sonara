"""Sonara Visualizer (Phase 44), rules (``/visualizer/rules``) and what is chosen for a song (``POST
/visualizer/pick``). Builder S1. Who may call, limits and sizes: ``api/visualizer_common.py``.
"""

from __future__ import annotations

from sonara.api.visualizer_common import visualizer_router

router = visualizer_router()
