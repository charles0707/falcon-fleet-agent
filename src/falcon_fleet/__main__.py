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

from . import config
from .agent import Agent
from .extraction import Extractor
from .files import LocalFileStore, PostgresFileStore
from .jobs import run_daily_alerts
from .runtime import Runtime
from .vault import Vault
from .store import PostgresStore
from .telegram import TelegramClient, parse_callback, parse_update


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


def _runtime(store) -> Runtime:
    return Runtime(store, Vault.from_env())


_ASSISTANT = None


def _assistant():
    """Un seul assistant direction par processus : il garde le fil des questions de chaque contact."""
    global _ASSISTANT
    if _ASSISTANT is None:
        from .assistant import FleetAssistant
        from .espace_store import EspaceStore
        _ASSISTANT = FleetAssistant(EspaceStore(config.database_url()))
    return _ASSISTANT


def _agent(runtime: Runtime, tenant, extractor: Extractor) -> Agent:
    try:
        telemetry = runtime.telemetry(tenant)
    except Exception:
        # Base indisponible avant toute lecture du jeton Wialon : l'agent part sans Wialon, pour pouvoir
        # au moins prévenir le chauffeur.
        logging.exception("Jeton Wialon illisible pour %s", tenant.slug)
        telemetry = None
    return Agent(store=runtime.store, messenger=runtime.telegram(tenant), reader=extractor, files=_files(),
                 telemetry=telemetry, assistant=_assistant())


def _notify(runtime: Runtime, tenant, chat_id: int, text: str) -> None:
    """Message de l'espace client à un chauffeur (reçu rejeté), journalisé comme ceux de l'agent."""
    runtime.telegram(tenant).send_message(chat_id, text)
    runtime.store.record_message(tenant.id, channel="telegram", direction="out", chat_id=chat_id,
                                 external_id=None, body=text)


def _migrate() -> None:
    from .migrate import apply_migrations, bootstrap_admin
    admin = config.admin_database_url()
    if not admin:
        sys.exit("Variable ADMIN_DATABASE_URL absente")
    apply_migrations(admin, config.app_password(), config.tenants_to_seed())
    bootstrap_admin(admin, os.environ.get("ADMIN_EMAIL"), os.environ.get("ADMIN_INITIAL_PASSWORD"))
    from .setup_tenant import configure_tenants
    configure_tenants(admin)


def _register_webhooks(runtime: Runtime) -> None:
    """Au démarrage, rattache chaque bot configuré à l'adresse publique du service."""
    base = config.public_url()
    if not base:
        return
    for t in runtime.store.list_tenants():
        try:
            url = runtime.register_webhook(t, base)
            if url:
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
    c = sub.add_parser("compress-files", help="alléger les photos déjà rangées (mesure seule sans --apply)")
    c.add_argument("--apply", action="store_true")
    args = p.parse_args(argv)

    if args.cmd == "compress-files":
        from .files import compress_stored
        admin = config.admin_database_url()
        if not admin:
            sys.exit("Variable ADMIN_DATABASE_URL absente")
        n, before, after = compress_stored(admin, apply=args.apply)
        verb = "allégées" if args.apply else "à alléger (rien de modifié, ajoutez --apply)"
        print(f"{n} photos {verb} : {before / 1e6:.1f} Mo -> {after / 1e6:.1f} Mo")
        return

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
    runtime = _runtime(store)

    if args.cmd == "daily":
        for a in run_daily_alerts(store, runtime.senders(), None, runtime.telemetries(), once="commande"):
            logging.info("Alerte %s %s %s %s (%d destinataires)", a.tenant, a.kind, a.ref, a.stage, a.recipients)
        return

    if args.cmd == "poll":
        tenant = store.get_tenant(args.slug)
        if tenant is None:
            sys.exit(f"Client inconnu : {args.slug}")
        tg = runtime.telegram(tenant)
        tg.delete_webhook()
        agent = _agent(runtime, tenant, Extractor())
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
                cb = parse_callback(update)
                if cb:
                    try:
                        agent.handle_callback(tenant, cb)
                    except Exception:
                        logging.exception("Échec du traitement d'un bouton")
                    continue
                msg = parse_update(update)
                if msg:
                    try:
                        agent.handle(tenant, msg)
                    except Exception:
                        logging.exception("Échec du traitement du message %s", msg.message_id)

    if args.cmd == "serve":
        import uvicorn
        from .app import create_app
        from .admin import AdminDeps
        from .admin_store import AdminStore
        extractor = Extractor()
        from .espace import EspaceDeps
        from .espace_store import EspaceStore
        admin = espace = None
        if runtime.vault is not None:
            admin = AdminDeps(store=AdminStore(config.database_url()), vault=runtime.vault, runtime=runtime,
                              public_url=config.public_url())
            espace = EspaceDeps(store=EspaceStore(config.database_url()), vault=runtime.vault,
                                notify=lambda t, chat_id, text: _notify(runtime, t, chat_id, text),
                                files_root=None if config.files_backend() == "postgres" else str(config.files_root()),
                                telemetry=runtime.telemetry, public_url=config.public_url())
        else:
            logging.warning("SECRETS_KEY absente : espaces d'administration et client désactivés")
        app = create_app(store, lambda tenant: _agent(runtime, tenant, extractor),
                         senders=runtime.senders, telemetry=runtime.telemetries,
                         webhook_secret=lambda t: runtime.secret(t, "telegram_webhook_secret"), admin=admin,
                         espace=espace)
        _register_webhooks(runtime)
        from . import keepalive
        keepalive.start(config.public_url())
        uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
