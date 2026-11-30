"""Client minimal de l'API Bot de Telegram et lecture des mises à jour entrantes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

API = "https://api.telegram.org"


@dataclass(frozen=True)
class IncomingMessage:
    update_id: int
    message_id: int
    chat_id: int
    user_id: int
    first_name: str
    username: str | None
    sent_at: datetime
    text: str | None
    photo_file_id: str | None
    document_file_id: str | None
    document_mime: str | None


def parse_update(update: dict) -> IncomingMessage | None:
    """Extrait un message privé exploitable ; ignore le reste (groupes, éditions, statuts)."""
    msg = update.get("message")
    if not msg or msg.get("chat", {}).get("type") != "private":
        return None
    sender = msg.get("from") or {}
    photos = msg.get("photo") or []
    largest = max(photos, key=lambda p: p.get("file_size", 0) or p.get("width", 0)) if photos else None
    doc = msg.get("document") or {}
    is_image_doc = (doc.get("mime_type") or "").startswith("image/") or doc.get("mime_type") == "application/pdf"
    return IncomingMessage(
        update_id=update["update_id"],
        message_id=msg["message_id"],
        chat_id=msg["chat"]["id"],
        user_id=sender.get("id", msg["chat"]["id"]),
        first_name=sender.get("first_name", ""),
        username=sender.get("username"),
        sent_at=datetime.fromtimestamp(msg.get("date", 0), tz=timezone.utc),
        text=msg.get("text") or msg.get("caption"),
        photo_file_id=largest["file_id"] if largest else None,
        document_file_id=doc.get("file_id") if is_image_doc else None,
        document_mime=doc.get("mime_type") if is_image_doc else None,
    )


class TelegramError(RuntimeError):
    pass


class TelegramClient:
    def __init__(self, token: str, http: httpx.Client | None = None):
        if not token:
            raise ValueError("Jeton Telegram manquant")
        self._token = token
        self._http = http or httpx.Client(timeout=30)

    def _call(self, method: str, **params) -> dict:
        resp = self._http.post(f"{API}/bot{self._token}/{method}", json=params)
        data = resp.json()
        if not data.get("ok"):
            # Le jeton fait partie de l'URL : on ne remonte jamais l'URL dans l'erreur.
            raise TelegramError(f"{method}: {data.get('description', resp.status_code)}")
        return data["result"]

    def get_me(self) -> dict:
        return self._call("getMe")

    def send_message(self, chat_id: int, text: str) -> dict:
        return self._call("sendMessage", chat_id=chat_id, text=text)

    def download_file(self, file_id: str) -> tuple[bytes, str]:
        """Télécharge un fichier envoyé par un chauffeur. Renvoie (contenu, chemin Telegram)."""
        info = self._call("getFile", file_id=file_id)
        path = info["file_path"]
        resp = self._http.get(f"{API}/file/bot{self._token}/{path}")
        resp.raise_for_status()
        return resp.content, path

    def set_webhook(self, url: str, secret_token: str) -> dict:
        return self._call(
            "setWebhook", url=url, secret_token=secret_token,
            allowed_updates=["message"], drop_pending_updates=False,
        )

    def delete_webhook(self) -> dict:
        return self._call("deleteWebhook")

    def get_updates(self, offset: int | None = None, timeout: int = 25) -> list[dict]:
        params = {"timeout": timeout, "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        return self._call("getUpdates", **params)
