"""Stockage des pièces (reçus, photos, documents). Une clé par fichier, rangée par client."""

from __future__ import annotations

import mimetypes
import uuid
from datetime import date
from pathlib import Path
from typing import Protocol


# Photos rangées : côté le plus long ramené à 1600 px et JPEG qualité 72. Un reçu ou une carte
# grise reste lisible (zoom compris) et pèse en général 150 à 350 Ko au lieu de 2 à 5 Mo.
MAX_SIDE = 1600
JPEG_QUALITY = 72
COMPRESSIBLE = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif", "image/bmp", "image/tiff"}


def compress_image(content: bytes, media_type: str) -> tuple[bytes, str]:
    """Allège une photo avant de la ranger. Rend le fichier d'origine si ce n'est pas une image
    lisible, si c'est un PDF, ou si la version compressée ne serait pas plus légère."""
    if media_type not in COMPRESSIBLE:
        return content, media_type
    try:
        from io import BytesIO

        from PIL import Image, ImageOps

        with Image.open(BytesIO(content)) as img:
            img = ImageOps.exif_transpose(img)          # photo prise de travers : remise droite
            if img.mode not in ("RGB", "L"):
                background = Image.new("RGB", img.size, (255, 255, 255))
                rgba = img.convert("RGBA")
                background.paste(rgba, mask=rgba.split()[3])
                img = background
            img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
            out = BytesIO()
            img.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
    except Exception:
        return content, media_type
    small = out.getvalue()
    if len(small) >= len(content) and media_type == "image/jpeg":
        return content, media_type
    return small, "image/jpeg"


class FileStore(Protocol):
    def save(self, tenant_slug: str, content: bytes, media_type: str) -> str: ...
    def load(self, tenant_slug: str, key: str) -> tuple[bytes, str] | None: ...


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

    def load(self, tenant_slug: str, key: str) -> tuple[bytes, str] | None:
        """Pièce rangée (contenu, type), ou None. Une clé d'un autre client n'est jamais lue."""
        if not key.startswith(f"{tenant_slug}/") or ".." in key:
            return None
        path = self.root / key
        if not path.is_file():
            return None
        return path.read_bytes(), mimetypes.guess_type(key)[0] or "application/octet-stream"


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

    def load(self, tenant_slug: str, key: str) -> tuple[bytes, str] | None:
        """Pièce rangée (contenu, type), ou None ; lecture cloisonnée au client."""
        import psycopg

        with psycopg.connect(self._dsn, connect_timeout=10) as conn, conn.transaction():
            row = conn.execute("SELECT id FROM tenants WHERE slug = %s", (tenant_slug,)).fetchone()
            if row is None:
                return None
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(row[0]),))
            found = conn.execute("SELECT content, media_type FROM stored_files WHERE key = %s", (key,)).fetchone()
        return (bytes(found[0]), found[1]) if found else None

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


def compress_stored(dsn: str, apply: bool = False) -> tuple[int, int, int]:
    """Allège les photos déjà rangées dans PostgreSQL (connexion administrateur : le rôle de
    l'application n'a pas le droit de modifier une pièce). Sans `apply`, mesure seulement le gain.
    Rend (photos allégées, octets avant, octets après)."""
    import psycopg

    count = before = after = 0
    with psycopg.connect(dsn, connect_timeout=10) as conn:
        tenants = conn.execute("SELECT id FROM tenants").fetchall()
        for (tenant_id,) in tenants:
            with conn.transaction():
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
                rows = conn.execute("SELECT key, media_type, content FROM stored_files WHERE media_type LIKE 'image/%%'"
                                    ).fetchall()
                for key, media_type, content in rows:
                    small, new_type = compress_image(bytes(content), media_type)
                    if len(small) >= len(content):
                        continue
                    count, before, after = count + 1, before + len(content), after + len(small)
                    if apply:
                        conn.execute("UPDATE stored_files SET content=%s, size_bytes=%s, media_type=%s "
                                     "WHERE tenant_id=%s AND key=%s", (small, len(small), new_type, tenant_id, key))
    return count, before, after
