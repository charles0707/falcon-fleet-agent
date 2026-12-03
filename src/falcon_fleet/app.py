"""Service web : réception des messages Telegram, un webhook par client."""

from __future__ import annotations

import hmac
import logging
from datetime import date
from pathlib import Path
from typing import Callable

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request, Response

from . import config
from .agent import Agent
from .jobs import Sender, run_daily_alerts
from .models import Tenant
from .store import Store
from .telegram import parse_callback, parse_update

log = logging.getLogger("falcon_fleet")
FONTS_DIR = Path(__file__).parent / "static" / "fonts"
FONTS = {"plex-sans-400.woff2", "plex-sans-500.woff2", "plex-sans-600.woff2"}
MARQUE_DIR = Path(__file__).parent / "static" / "marque"
MARQUE = {"logo.png", "logo-blanc.png"}


def create_app(store: Store, agent_for: Callable[[Tenant], Agent],
               senders: Callable[[], dict[str, Sender]] | None = None,
               telemetry: Callable[[], dict] | None = None,
               webhook_secret: Callable[[Tenant], str | None] | None = None,
               admin=None, espace=None) -> FastAPI:
    app = FastAPI(title="Falcon Fleet Agent", docs_url=None, redoc_url=None)
    secret_for = webhook_secret or (lambda t: config.telegram_webhook_secret(t.slug))
    if admin is not None:
        from .admin import build_router
        app.include_router(build_router(admin))
    if espace is not None:
        from .espace import build_router as espace_router
        app.include_router(espace_router(espace))

    @app.get("/fonts/{name}")
    def font(name: str) -> Response:
        """Police de l'interface (IBM Plex Sans, licence OFL), servie par le service lui-même."""
        if name not in FONTS:
            raise HTTPException(status_code=404)
        return Response((FONTS_DIR / name).read_bytes(), media_type="font/woff2",
                        headers={"Cache-Control": "public, max-age=31536000, immutable",
                                 "X-Content-Type-Options": "nosniff"})

    @app.get("/marque/{name}")
    def marque(name: str) -> Response:
        """Logo FALCON (version pétrole pour fond clair, version blanche pour la bande du haut)."""
        if name not in MARQUE:
            raise HTTPException(status_code=404)
        return Response((MARQUE_DIR / name).read_bytes(), media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})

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
        tenant = store.get_tenant(slug)
        expected = secret_for(tenant) if tenant else None
        # Client inconnu et secret faux donnent la même réponse : rien n'est révélé.
        if not expected or not x_telegram_bot_api_secret_token or not hmac.compare_digest(
            expected, x_telegram_bot_api_secret_token
        ):
            raise HTTPException(status_code=403)
        update = await request.json()
        cb = parse_callback(update)
        if cb is not None:
            background.add_task(_safe_callback, agent_for(tenant), tenant, cb)
            return {"ok": True}
        msg = parse_update(update)
        if msg is not None:
            # Réponse immédiate à Telegram ; la lecture de la photo peut prendre quelques secondes.
            background.add_task(_safe_handle, agent_for(tenant), tenant, msg)
        return {"ok": True}

    @app.post("/jobs/daily")
    def daily_alerts(background: BackgroundTasks, authorization: str | None = Header(default=None)) -> dict:
        """Alertes du jour, déclenchées chaque matin par un planificateur externe."""
        expected = config.jobs_secret()
        given = (authorization or "").removeprefix("Bearer ").strip()
        if senders is None or not expected or not given or not hmac.compare_digest(expected, given):
            raise HTTPException(status_code=403)
        background.add_task(_safe_daily, store, senders, None, telemetry)
        return {"ok": True}

    return app


def _safe_daily(store: Store, senders: Callable[[], dict[str, Sender]], today: date | None,
                telemetry: Callable[[], dict] | None = None) -> None:
    try:
        for a in run_daily_alerts(store, senders(), today, telemetry() if telemetry else None):
            log.info("Alerte %s %s %s %s (%d destinataires)", a.tenant, a.kind, a.ref, a.stage, a.recipients)
    except Exception:
        log.exception("Échec des alertes du jour")


def _safe_callback(agent: Agent, tenant: Tenant, cb) -> None:
    try:
        agent.handle_callback(tenant, cb)
    except Exception:
        log.exception("Échec du traitement d'un bouton (client %s)", tenant.slug)


def _safe_handle(agent: Agent, tenant: Tenant, msg) -> None:
    try:
        agent.handle(tenant, msg)
    except Exception:  # un message en échec ne doit pas bloquer les suivants
        log.exception("Échec du traitement d'un message (client %s)", tenant.slug)
