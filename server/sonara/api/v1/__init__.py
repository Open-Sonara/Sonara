from fastapi import APIRouter

from sonara.api.v1 import auth, catalog, library, me, playlists, settings, setup, system, users

router = APIRouter(prefix="/api/v1")
for module in (system, setup, auth, me, users, settings, library, catalog, playlists):
    router.include_router(module.router)
