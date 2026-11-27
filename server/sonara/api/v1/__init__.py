from fastapi import APIRouter

from sonara.api.v1 import (
    acquisition,
    auth,
    catalog,
    categories,
    duplicates,
    enrichment,
    imports,
    integrations,
    library,
    me,
    metadata,
    playlists,
    settings,
    setup,
    smart,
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
    duplicates,
    catalog,
    metadata,
    enrichment,
    categories,
    playlists,
    smart,
    imports,
    acquisition,
    subscriptions,
    integrations,
):
    router.include_router(module.router)
