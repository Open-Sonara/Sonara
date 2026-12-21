"""Sonara Visualizer (Phase 44), what is connected now (``/visualizer/sessions``) and pages for streaming software
(``/visualizer/overlays``). Builder S3. Who may call, limits and sizes: ``api/visualizer_common.py``.
"""

from __future__ import annotations

from sonara.api.visualizer_common import visualizer_router

router = visualizer_router()
