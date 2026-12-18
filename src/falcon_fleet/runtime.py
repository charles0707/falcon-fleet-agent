"""Jetons et clients externes (Telegram, Wialon) de chaque client, au moment de l'exécution.

Ordre de lecture d'un jeton : variable d'environnement (compatibilité avec la mise en ligne
initiale), puis jeton chiffré saisi dans l'espace d'administration.
"""

from __future__ import annotations

import logging

from . import config
from .models import Tenant
from .telegram import TelegramClient
from .vault import Vault

log = logging.getLogger("falcon_fleet")

ENV = {
    "telegram_bot_token": config.telegram_token,
    "telegram_webhook_secret": config.telegram_webhook_secret,
    "wialon_token": config.wialon_token,
}


class Runtime:
    def __init__(self, store, vault: Vault | None):
        self.store = store
        self.vault = vault
        self._last_known: dict[tuple, str | None] = {}

    def secret(self, tenant: Tenant, kind: str) -> str | None:
        value = ENV[kind](tenant.slug)
        if value:
            return value
        if self.vault is None:
            return None
        key = (tenant.id, kind)
        try:
            cipher = self.store.get_secret(tenant.id, kind)
        except Exception:
            # Base indisponible : le dernier jeton lu permet encore de prévenir les chauffeurs.
            if key in self._last_known:
                log.warning("Base indisponible : jeton %s de %s repris de la mémoire", kind, tenant.slug)
                return self._last_known[key]
            raise
        value = self.vault.decrypt(cipher) if cipher else None
        self._last_known[key] = value
        return value

    def telegram(self, tenant: Tenant) -> TelegramClient:
        token = self.secret(tenant, "telegram_bot_token")
        if not token:
            raise RuntimeError(f"Aucun jeton Telegram pour le client {tenant.slug}")
        return TelegramClient(token)

    def telemetry(self, tenant: Tenant):
        token = self.secret(tenant, "wialon_token")
        if not token:
            return None
        from .wialon import WialonClient
        return WialonClient(token, config.wialon_host())

    def senders(self) -> dict:
        out = {}
        for t in self.store.list_tenants():
            try:
                if self.secret(t, "telegram_bot_token"):
                    out[t.slug] = self.telegram(t)
            except Exception:
                log.exception("Jeton Telegram illisible pour %s", t.slug)
        return out

    def telemetries(self) -> dict:
        out = {}
        for t in self.store.list_tenants():
            try:
                client = self.telemetry(t)
            except Exception:
                log.exception("Jeton Wialon illisible pour %s", t.slug)
                continue
            if client is not None:
                out[t.slug] = client
        return out

    def register_webhook(self, tenant: Tenant, base_url: str) -> str | None:
        """Rattache le bot du client à l'adresse publique du service. Renvoie l'URL, ou None."""
        secret = self.secret(tenant, "telegram_webhook_secret")
        if not secret or not self.secret(tenant, "telegram_bot_token"):
            return None
        url = f"{base_url.rstrip('/')}/telegram/{tenant.slug}/webhook"
        self.telegram(tenant).set_webhook(url, secret)
        return url
