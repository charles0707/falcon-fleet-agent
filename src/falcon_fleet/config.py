"""Lecture de la configuration. Les secrets viennent de l'environnement, jamais du code ni de la base."""

from __future__ import annotations

import os


def env_key(slug: str) -> str:
    return slug.upper().replace("-", "_")


def telegram_token(slug: str) -> str | None:
    return os.environ.get(f"TELEGRAM_BOT_TOKEN__{env_key(slug)}")


def telegram_webhook_secret(slug: str) -> str | None:
    return os.environ.get(f"TELEGRAM_WEBHOOK_SECRET__{env_key(slug)}")


def database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL n'est pas défini")
    return url


def files_root() -> str:
    return os.environ.get("FILES_ROOT", "./data/pieces")
