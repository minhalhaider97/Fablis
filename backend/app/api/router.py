from fastapi import APIRouter

from app.api.routes.config import router as config_router
from app.platform.api import router as workflow_router
from app.platform.datasets.results import router as results_router
from app.platform.generation.gpu import router as gpu_router
from app.platform.identity.auth import router as auth_router
from app.platform.identity.oauth import router as oauth_router
from app.platform.management.admin import router as admin_router

api_router = APIRouter()
api_router.include_router(config_router)
api_router.include_router(workflow_router)
api_router.include_router(auth_router)
api_router.include_router(oauth_router)
api_router.include_router(results_router)
api_router.include_router(admin_router)
api_router.include_router(gpu_router)
