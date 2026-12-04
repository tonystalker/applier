"""FastAPI webhook router aggregation."""

from fastapi import APIRouter

from app.api.webhooks.billing import router as billing_webhook_router
from app.api.webhooks.exa import router as exa_router
from app.api.webhooks.rcs import router as rcs_router
from app.api.webhooks.sendblue import router as sendblue_router
from app.api.webhooks.slack import router as slack_router
from app.api.webhooks.telegram import router as telegram_router
from app.api.webhooks.whatsapp import router as whatsapp_router

webhooks_router = APIRouter()
webhooks_router.include_router(slack_router)
webhooks_router.include_router(telegram_router)
webhooks_router.include_router(sendblue_router)
webhooks_router.include_router(whatsapp_router)
webhooks_router.include_router(rcs_router)
webhooks_router.include_router(billing_webhook_router)
webhooks_router.include_router(exa_router)

__all__ = ["webhooks_router"]
