from fastapi import APIRouter

from app.presentation.api.v1.endpoints.admin import router as admin_router
from app.presentation.api.v1.endpoints.auth import router as auth_router
from app.presentation.api.v1.endpoints.documents import router as documents_router
from app.presentation.api.v1.endpoints.er import router as er_router
from app.presentation.api.v1.endpoints.health import router as health_router
from app.presentation.api.v1.endpoints.prosopography import router as prosopography_router
from app.presentation.api.v1.endpoints.workspaces import presets_router, workspaces_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(workspaces_router)
api_router.include_router(presets_router)
api_router.include_router(admin_router)
api_router.include_router(documents_router)
api_router.include_router(er_router)
api_router.include_router(prosopography_router)
