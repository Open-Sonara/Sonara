"""Sonara Visualizer (Phase 44), packages: what somebody installed for the Visualizer from the registry (``POST
/registry/templates/{id}/apply``) or from the same file without it, and taking it away again. Updates belong to what was
installed (``POST /visualizer/presets/{ref}/update``, ``/visualizer/collections/{id}/update``). Never by an API key.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Path, Response

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizReader,
    VizUser,
    body_limit,
    limit_imports,
    limit_reads,
    limit_writes,
    refuse_demo,
    visualizer_router,
)
from sonara.schemas.visualizer_files import (
    VisualizerInstalledList,
    VisualizerInstalledOut,
    VisualizerTemplateCheck,
    VisualizerTemplateIn,
    VisualizerTemplateInstalled,
)
from sonara.services.visualizer import packages, registry

router = visualizer_router()


@router.get("/packages")
def visualizer_packages(db: DB, user: VizReader) -> VisualizerInstalledList:
    """What you installed, and which newer versions there are."""
    known, found = packages.latest(), packages.installed(db, user)
    return VisualizerInstalledList(items=[VisualizerInstalledOut(
        package=i.package, version=i.version, update=packages.newer(i.package, i.version, known), kind=i.kind, name=i.name,
        ids=dict(i.ids), changed=i.changed,
    ) for i in found])  # fmt: skip


@router.post("/packages/check")
@body_limit(registry.BODY_IMPORT)
def visualizer_package_check(
    body: VisualizerTemplateIn, db: DB, user: VizUser, limiter: Limiter
) -> VisualizerTemplateCheck:
    """What a template file is and does, before you install it. 422 names what is wrong with it."""
    limit_reads(limiter, user)
    return VisualizerTemplateCheck.model_validate(packages.check_file(db, user, body.template))


@router.post("/packages/install", status_code=201)
@body_limit(registry.BODY_IMPORT)
def visualizer_package_install(
    body: VisualizerTemplateIn, db: DB, user: VizEditor, limiter: Limiter
) -> VisualizerTemplateInstalled:
    """Install a template file for yourself, as if it came from the registry. One you have already is brought to this
    version; what you changed stays."""
    refuse_demo(user, "uploads")
    limit_imports(limiter, user)
    done = packages.install_file(db, user, body.template, name=body.name)
    return VisualizerTemplateInstalled.model_validate(
        {k: v for k, v in done.items() if k in VisualizerTemplateInstalled.model_fields}
    )


@router.delete("/packages/{package_id}", status_code=204)
def visualizer_package_remove(
    package_id: Annotated[str, Path(max_length=64)], db: DB, user: VizEditor, limiter: Limiter
) -> Response:
    """Take away what a package installed for you, with what you changed on it. It goes to the recycle bin."""
    limit_writes(limiter, user)
    packages.remove(db, user, package_id)
    return Response(status_code=204)
