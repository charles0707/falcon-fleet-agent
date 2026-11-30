"""Commandes d'exploitation.

    python -m falcon_fleet check-bot falcon            # vérifie le jeton du bot
    python -m falcon_fleet poll falcon                 # mode développement, sans webhook
    python -m falcon_fleet set-webhook falcon https://mon-domaine
    python -m falcon_fleet migrate                     # applique les migrations (ADMIN_DATABASE_URL)
    python -m falcon_fleet serve                       # service web (webhooks)
    python -m falcon_fleet daily                       # alertes du jour (à planifier à 8 h)
"""

from __future__ import annotations

import argparse
import logging
import os
import time
import sys
from datetime import date

from . import config
from .agent import Agent
from .extraction import Extractor
from .files import LocalFileStore, PostgresFileStore
from .jobs import run_daily_alerts
from .store import PostgresStore
from .telegram import TelegramClient, parse_update


def _client(slug: str) -> TelegramClient:
    token = config.telegram_token(slug)
    if not token:
        # Exception et non sys.exit : appelée aussi depuis le service web, qui ne doit pas s'arrêter.
        raise RuntimeError(f"Variable TELEGRAM_BOT_TOKEN__{config.env_key(slug)} absente")
    return TelegramClient(token)


def _files():
    if config.files_backend() == "postgres":
        return PostgresFileStore(config.database_url())
    return LocalFileStore(config.files_root())


def _telemetry(slug: str):
    token = config.wialon_token(slug)
    if not token:
        return None
    from .wialon import WialonClient
    return WialonClient(token, config.wialon_host())


def _telemetries(store) -> dict:
    return {t.slug: c for t in store.list_tenants() if (c := _telemetry(t.slug)) is not None}


def _agent(store, slug: str, extractor: Extractor) -> Agent:
    return Agent(store=store, messenger=_client(slug), reader=extractor, files=_files(),
                 telemetry=_telemetry(slug))


def _senders(store) -> dict:
    return {t.slug: _client(t.slug) for t in store.list_tenants() if config.telegram_token(t.slug)}


def _migrate() -> None:
    from .migrate import apply_migrations
    admin = config.admin_database_url()
    if not admin:
        sys.exit("Variable ADMIN_DATABASE_URL absente")
    apply_migrations(admin, config.app_password(), config.tenants_to_seed())
    from .setup_tenant import configure_tenants
    configure_tenants(admin)


def _register_webhooks(store) -> None:
    """Au démarrage, rattache chaque bot configuré à l'adresse publique du service."""
    base = config.public_url()
    if not base:
        return
    for t in store.list_tenants():
        secret = config.telegram_webhook_secret(t.slug)
        if not (config.telegram_token(t.slug) and secret):
            continue
        url = f"{base.rstrip('/')}/telegram/{t.slug}/webhook"
        try:
            _client(t.slug).set_webhook(url, secret)
            logging.info("Webhook enregistré pour %s : %s", t.slug, url)
        except Exception:
            logging.exception("Webhook non enregistré pour %s", t.slug)


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="falcon_fleet")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-bot").add_argument("slug")
    sub.add_parser("poll").add_argument("slug")
    w = sub.add_parser("set-webhook")
    w.add_argument("slug")
    w.add_argument("base_url")
    s = sub.add_parser("serve")
    s.add_argument("--host", default="0.0.0.0")
    s.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    s.add_argument("--migrate", action="store_true", help="appliquer les migrations avant de démarrer")
    sub.add_parser("daily")
    sub.add_parser("migrate")
    args = p.parse_args(argv)

    if args.cmd == "check-bot":
        me = _client(args.slug).get_me()
        print(f"Bot joignable : @{me['username']} ({me['first_name']})")
        return

    if args.cmd == "set-webhook":
        secret = config.telegram_webhook_secret(args.slug)
        if not secret:
            sys.exit(f"Variable TELEGRAM_WEBHOOK_SECRET__{config.env_key(args.slug)} absente")
        url = f"{args.base_url.rstrip('/')}/telegram/{args.slug}/webhook"
        _client(args.slug).set_webhook(url, secret)
        print(f"Webhook enregistré : {url}")
        return

    if args.cmd == "migrate":
        _migrate()
        return

    if args.cmd == "serve" and args.migrate:
        _migrate()

    store = PostgresStore(config.database_url())

    if args.cmd == "daily":
        for a in run_daily_alerts(store, _senders(store), date.today(), _telemetries(store)):
            logging.info("Alerte %s %s %s %s (%d destinataires)", a.tenant, a.kind, a.ref, a.stage, a.recipients)
        return

    if args.cmd == "poll":
        tenant = store.get_tenant(args.slug)
        if tenant is None:
            sys.exit(f"Client inconnu : {args.slug}")
        tg = _client(args.slug)
        tg.delete_webhook()
        agent = _agent(store, args.slug, Extractor())
        offset = None
        logging.info("Écoute de @%s (Ctrl+C pour arrêter)", tg.get_me()["username"])
        delay = 1
        while True:
            try:
                updates = tg.get_updates(offset)
                delay = 1
            except Exception:
                logging.exception("Lecture des messages Telegram en échec, nouvel essai dans %d s", delay)
                time.sleep(delay)
                delay = min(delay * 2, 60)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                msg = parse_update(update)
                if msg:
                    try:
                        agent.handle(tenant, msg)
                    except Exception:
                        logging.exception("Échec du traitement du message %s", msg.message_id)

    if args.cmd == "serve":
        import uvicorn
        from .app import create_app
        extractor = Extractor()
        app = create_app(store, lambda tenant: _agent(store, tenant.slug, extractor),
                         senders=lambda: _senders(store), telemetry=lambda: _telemetries(store))
        _register_webhooks(store)
        uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
