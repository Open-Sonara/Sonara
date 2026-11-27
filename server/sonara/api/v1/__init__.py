from fastapi import APIRouter

from sonara.api.v1 import (
    acquisition,
    auth,
    catalog,
    imports,
    integrations,
    library,
    me,
    playlists,
    settings,
    setup,
    subscriptions,
    system,
    users,
)

router = APIRouter(prefix="/api/v1")
for module in (
    system,
    setup,
    auth,
    me,
    users,
    settings,
    library,
    catalog,
    playlists,
    imports,
    acquisition,
    subscriptions,
    integrations,
):
    router.include_router(module.router)
