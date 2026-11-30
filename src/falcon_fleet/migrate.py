"""Application des migrations SQL, au démarrage du service.

Se connecte avec le compte propriétaire de la base (ADMIN_DATABASE_URL), applique une seule fois
chaque fichier de db/migrations, puis fixe le mot de passe du rôle applicatif falcon_app.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger("falcon_fleet")


def migrations_dir() -> Path:
    return Path(os.environ.get("MIGRATIONS_DIR", "db/migrations"))


def apply_migrations(admin_dsn: str, app_password: str | None = None,
                     tenants: list[tuple[str, str]] = (), directory: Path | None = None) -> list[str]:
    """Applique les migrations manquantes et renvoie leurs noms. Idempotent."""
    import psycopg
    from psycopg import sql

    directory = directory or migrations_dir()
    files = sorted(directory.glob("*.sql"))
    if not files:
        raise RuntimeError(f"Aucune migration trouvée dans {directory}")
    applied_now: list[str] = []
    with psycopg.connect(admin_dsn) as conn:
        conn.execute("SET client_encoding TO 'UTF8'")
        conn.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                            name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())""")
        # Un seul démarrage à la fois applique les migrations.
        conn.execute("SELECT pg_advisory_xact_lock(7243001)")
        done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
        for f in files:
            if f.name in done:
                continue
            conn.execute(f.read_text())
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
            applied_now.append(f.name)
        if app_password:
            conn.execute(sql.SQL("ALTER ROLE falcon_app PASSWORD {}").format(sql.Literal(app_password)))
        for slug, name in tenants:
            conn.execute("INSERT INTO tenants (slug, name) VALUES (%s, %s) ON CONFLICT (slug) DO NOTHING",
                         (slug, name))
    for name in applied_now:
        log.info("Migration appliquée : %s", name)
    return applied_now
