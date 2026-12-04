"""FastAPI REST and webhook routers."""

from app.api.admin import admin_router
from app.api.auth import router as auth_router
from app.api.dashboard import router as dashboard_router
from app.api.growth import router as growth_router
from app.api.oauth_google import router as google_oauth_router

__all__ = [
    "admin_router",
    "auth_router",
    "dashboard_router",
    "google_oauth_router",
    "growth_router",
]
