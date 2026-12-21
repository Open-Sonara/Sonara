"""Sonara Visualizer (Phase 44), what modules add: importers for files of other programs, and module visualizers. The presets a
module brings along are in ``GET /visualizer/presets`` like all others (``origin=module``). Builder S5. Who may call, limits
and sizes: ``api/visualizer_common.py``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Path

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizUser,
    body_limit,
    limit_imports,
    refuse_demo,
    visualizer_router,
)
from sonara.schemas.visualizer import VisualizerNoteOut
from sonara.schemas.visualizer_modules import (
    VisualizerImporterOut,
    VisualizerModuleImportIn,
    VisualizerModuleImportOut,
    VisualizerModulesOut,
    VisualizerModuleStageOut,
)
from sonara.services.visualizer import extensions, registry

router = visualizer_router()


@router.get("/modules")
def visualizer_modules(db: DB, user: VizUser) -> VisualizerModulesOut:
    """What enabled modules add: files they can import (only for people who may make presets), and visualizers of their
    own."""
    can_import = user.has_permission(registry.USE)
    return VisualizerModulesOut(
        importers=[
            VisualizerImporterOut(module_id=i.module_id, module_name=i.module_name, key=i.key, label=i.label,
                                  description=i.description, suffixes=list(i.suffixes), healthy=i.healthy)
            for i in (extensions.importers(db) if can_import else [])
        ],
        visualizers=[VisualizerModuleStageOut(**v) for v in extensions.visualizers(db, user)],
    )  # fmt: skip


@router.post("/modules/{module_id}/{key}/import")
@body_limit(registry.BODY_IMPORT)
def visualizer_module_import(
    module_id: Annotated[str, Path(max_length=64)],
    key: Annotated[str, Path(max_length=32)],
    body: VisualizerModuleImportIn,
    db: DB,
    user: VizEditor,
    limiter: Limiter,
) -> VisualizerModuleImportOut:
    """Let a module read a file of another program. The module gets the file's name and text, not who you are. What comes
    back is checked and shown to you; save it with ``POST /visualizer/presets/import`` when you want to keep it. 424
    ``module_unavailable`` when the module doesn't answer or its answer isn't a preset, 422 when it doesn't take the file."""
    refuse_demo(user, "uploads")
    limit_imports(limiter, user)
    read = extensions.read_file(db, module_id, key, name=body.name, text=body.text)
    checked, meta = read.checked, read.checked.meta
    return VisualizerModuleImportOut(
        module_id=read.importer.module_id, module_name=read.importer.module_name, document=checked.document,
        name=meta["name"], category=meta["category"], flashing=checked.flashing, motion=checked.motion,
        requirements=checked.requirements, said=read.said,
        notes=[VisualizerNoteOut(path=n.path, code=n.code, message=n.message) for n in checked.notes],
    )  # fmt: skip
