"""Service web : réception des messages Telegram, un webhook par client."""

from __future__ import annotations

import hmac
import logging
from typing import Callable

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request

from . import config
from .agent import Agent
from .models import Tenant
from .store import Store
from .telegram import parse_update

log = logging.getLogger("falcon_fleet")


def create_app(store: Store, agent_for: Callable[[Tenant], Agent]) -> FastAPI:
    app = FastAPI(title="Falcon Fleet Agent", docs_url=None, redoc_url=None)

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.post("/telegram/{slug}/webhook")
    async def telegram_webhook(
        slug: str,
        request: Request,
        background: BackgroundTasks,
        x_telegram_bot_api_secret_token: str | None = Header(default=None),
    ) -> dict:
        expected = config.telegram_webhook_secret(slug)
        if not expected or not x_telegram_bot_api_secret_token or not hmac.compare_digest(
            expected, x_telegram_bot_api_secret_token
        ):
            raise HTTPException(status_code=403)
        tenant = store.get_tenant(slug)
        if tenant is None:
            raise HTTPException(status_code=404)
        msg = parse_update(await request.json())
        if msg is not None:
            # Réponse immédiate à Telegram ; la lecture de la photo peut prendre quelques secondes.
            background.add_task(_safe_handle, agent_for(tenant), tenant, msg)
        return {"ok": True}

    return app


def _safe_handle(agent: Agent, tenant: Tenant, msg) -> None:
    try:
        agent.handle(tenant, msg)
    except Exception:  # un message en échec ne doit pas bloquer les suivants
        log.exception("Échec du traitement d'un message (client %s)", tenant.slug)
