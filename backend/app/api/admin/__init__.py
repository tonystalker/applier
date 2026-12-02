"""Isolated Admin Control Plane FastAPI router (/admin-api/*)."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.admin.auth import router as admin_auth_router
from app.api.admin.governance import router as admin_governance_router

admin_router = APIRouter(prefix="/admin-api")
admin_router.include_router(admin_auth_router)
admin_router.include_router(admin_governance_router)

__all__ = ["admin_router"]
