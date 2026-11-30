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
    """Stockage sur disque, pour le pilote. Un stockage objet prendra le relais à l'hébergement."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def save(self, tenant_slug: str, content: bytes, media_type: str) -> str:
        ext = mimetypes.guess_extension(media_type) or ".bin"
        key = f"{tenant_slug}/{date.today():%Y/%m}/{uuid.uuid4().hex}{ext}"
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return key


def media_type_for(telegram_path: str, declared: str | None = None) -> str:
    if declared:
        return declared
    guessed, _ = mimetypes.guess_type(telegram_path)
    return guessed or "image/jpeg"
