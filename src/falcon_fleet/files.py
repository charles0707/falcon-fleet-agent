"""Stockage des pièces (reçus, photos, documents). Une clé par fichier, rangée par client."""

from __future__ import annotations

import mimetypes
import uuid
from datetime import date
from pathlib import Path
from typing import Protocol


class FileStore(Protocol):
    def save(self, tenant_slug: str, content: bytes, media_type: str) -> str: ...


class LocalFileStore:
    """Stockage sur disque, pour le pilote. Le disque doit être persistant."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def save(self, tenant_slug: str, content: bytes, media_type: str) -> str:
        key = _new_key(tenant_slug, media_type)
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return key


class PostgresFileStore:
    """Stockage dans PostgreSQL (table stored_files, cloisonnée par client)."""

    def __init__(self, dsn: str):
        self._dsn = dsn

    def save(self, tenant_slug: str, content: bytes, media_type: str) -> str:
        import psycopg

        key = _new_key(tenant_slug, media_type)
        with psycopg.connect(self._dsn, connect_timeout=10) as conn:
            conn.execute("SET client_encoding TO 'UTF8'")
            self._insert(conn, tenant_slug, key, content, media_type)
        return key

    @staticmethod
    def _insert(conn, tenant_slug: str, key: str, content: bytes, media_type: str) -> None:
        with conn.transaction():
            row = conn.execute("SELECT id FROM tenants WHERE slug = %s", (tenant_slug,)).fetchone()
            if row is None:
                raise ValueError(f"Client inconnu : {tenant_slug}")
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(row[0]),))
            conn.execute("""INSERT INTO stored_files (tenant_id, key, media_type, size_bytes, content)
                            VALUES (%s, %s, %s, %s, %s)""",
                         (row[0], key, media_type, len(content), content))


def _new_key(tenant_slug: str, media_type: str) -> str:
    ext = mimetypes.guess_extension(media_type) or ".bin"
    return f"{tenant_slug}/{date.today():%Y/%m}/{uuid.uuid4().hex}{ext}"


def media_type_for(telegram_path: str, declared: str | None = None) -> str:
    if declared:
        return declared
    guessed, _ = mimetypes.guess_type(telegram_path)
    return guessed or "image/jpeg"
