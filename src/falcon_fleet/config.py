"""Lecture de la configuration. Les secrets viennent de l'environnement, jamais du code ni de la base."""

from __future__ import annotations

import hashlib
import os
import re
from urllib.parse import quote, urlsplit, urlunsplit


def env_key(slug: str) -> str:
    return slug.upper().replace("-", "_")


def telegram_token(slug: str) -> str | None:
    return os.environ.get(f"TELEGRAM_BOT_TOKEN__{env_key(slug)}")


def telegram_webhook_secret(slug: str) -> str | None:
    """Secret du webhook. Telegram n'accepte que A-Z, a-z, 0-9, _ et - (256 caractères au plus) :
    une valeur générée hors de ce jeu (ex. par l'hébergeur) est remplacée par son empreinte SHA-256."""
    raw = os.environ.get(f"TELEGRAM_WEBHOOK_SECRET__{env_key(slug)}")
    if not raw:
        return None
    if re.fullmatch(r"[A-Za-z0-9_-]{1,256}", raw):
        return raw
    return hashlib.sha256(raw.encode()).hexdigest()


def wialon_token(slug: str) -> str | None:
    """Jeton Wialon en lecture seule du client (facultatif : sans lui, contrôles GPS et sonde sautés)."""
    return os.environ.get(f"WIALON_TOKEN__{env_key(slug)}") or None


def wialon_host() -> str:
    return os.environ.get("WIALON_HOST", "https://hst-api.wialon.com")


def admin_database_url() -> str | None:
    return os.environ.get("ADMIN_DATABASE_URL")


def app_password() -> str | None:
    return os.environ.get("FALCON_APP_PASSWORD")


def database_url() -> str:
    """Connexion de l'application, toujours avec le rôle falcon_app (soumis au cloisonnement).

    DATABASE_URL si elle est fournie ; sinon dérivée d'ADMIN_DATABASE_URL en remplaçant
    l'utilisateur par falcon_app et le mot de passe par FALCON_APP_PASSWORD.
    """
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    admin, password = admin_database_url(), app_password()
    if not admin or not password:
        raise RuntimeError("Définir DATABASE_URL, ou ADMIN_DATABASE_URL et FALCON_APP_PASSWORD")
    return app_url_from_admin(admin, password)


def app_url_from_admin(admin_url: str, password: str) -> str:
    parts = urlsplit(admin_url)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = f"falcon_app:{quote(password, safe='')}@{host}" + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def public_url() -> str | None:
    """Adresse publique du service (fournie automatiquement par Render)."""
    return os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL")


def jobs_secret() -> str | None:
    return os.environ.get("JOBS_SECRET")


def tenants_to_seed() -> list[tuple[str, str]]:
    """SEED_TENANTS="falcon:FALCON,autre:Autre client" : clients créés au démarrage s'ils manquent."""
    out = []
    for item in os.environ.get("SEED_TENANTS", "").split(","):
        if ":" in item:
            slug, name = item.split(":", 1)
            out.append((slug.strip(), name.strip()))
    return out


def files_backend() -> str:
    """« disk » (défaut, FILES_ROOT) ou « postgres » (hébergement sans disque persistant)."""
    return os.environ.get("FILES_BACKEND", "disk")


def files_root() -> str:
    return os.environ.get("FILES_ROOT", "./data/pieces")
