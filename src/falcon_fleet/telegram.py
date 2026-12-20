"""Client minimal de l'API Bot de Telegram et lecture des mises à jour entrantes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

API = "https://api.telegram.org"
ALLOWED_UPDATES = ["message", "callback_query"]   # messages et boutons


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


@dataclass(frozen=True)
class IncomingCallback:
    """Appui sur un bouton placé sous un message du bot (« Valider », « Ignorer »…)."""
    update_id: int
    callback_id: str
    chat_id: int
    user_id: int
    message_id: int | None
    data: str


def parse_callback(update: dict) -> IncomingCallback | None:
    """Extrait l'appui sur un bouton dans une conversation privée ; ignore le reste."""
    cb = update.get("callback_query")
    if not cb or not cb.get("data"):
        return None
    msg = cb.get("message") or {}
    chat = msg.get("chat") or {}
    if chat.get("type") != "private":
        return None
    return IncomingCallback(update_id=update["update_id"], callback_id=str(cb["id"]), chat_id=chat["id"],
                            user_id=(cb.get("from") or {}).get("id", chat["id"]), message_id=msg.get("message_id"),
                            data=cb["data"])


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

    def webhook_info(self) -> dict:
        """Où Telegram envoie les messages du bot, messages en attente et dernière erreur de remise."""
        return self._call("getWebhookInfo")

    def send_message(self, chat_id: int, text: str) -> dict:
        return self._call("sendMessage", chat_id=chat_id, text=text)

    @staticmethod
    def _keyboard(buttons: list) -> dict:
        """Boutons sous le message : une ligne de (libellé, code), ou plusieurs lignes."""
        rows = buttons if buttons and isinstance(buttons[0], list) else [buttons]
        return {"inline_keyboard": [[{"text": label, "callback_data": data} for label, data in row] for row in rows]}

    @staticmethod
    def _menu(rows: list[list[str]]) -> dict:
        """Menu permanent en bas de la conversation : un appui envoie le libellé comme message."""
        return {"keyboard": [[{"text": label} for label in row] for row in rows], "resize_keyboard": True,
                "is_persistent": True}

    def send_alert(self, chat_id: int, text: str, buttons: list | None = None,
                   photo: tuple[bytes, str] | None = None, menu: list[list[str]] | None = None) -> dict:
        """Message avec, au choix, des boutons sous le message (prioritaires) ou le menu permanent, et la
        photo jointe. Légende de photo limitée à 1 024 caractères : au-delà, la photo part seule puis le texte."""
        markup = self._keyboard(buttons) if buttons else self._menu(menu) if menu else None
        if photo is not None:
            content, media_type = photo
            ext = "pdf" if media_type == "application/pdf" else "jpg"
            method, field = ("sendDocument", "document") if media_type == "application/pdf" else ("sendPhoto", "photo")
            data = {"chat_id": str(chat_id)}
            fits = len(text) <= 1024
            if fits:
                data["caption"] = text
                if markup:
                    data["reply_markup"] = json.dumps(markup)
            result = self._upload(method, data, field, f"piece.{ext}", content, media_type)
            if fits:
                return result
        params = {"chat_id": chat_id, "text": text}
        if markup:
            params["reply_markup"] = markup
        return self._call("sendMessage", **params)

    def _upload(self, method: str, data: dict, field: str, name: str, content: bytes, media_type: str) -> dict:
        resp = self._http.post(f"{API}/bot{self._token}/{method}", data=data,
                               files={field: (name, content, media_type)})
        result = resp.json()
        if not result.get("ok"):
            raise TelegramError(f"{method}: {result.get('description', resp.status_code)}")
        return result["result"]

    def answer_callback(self, callback_id: str, text: str = "") -> dict:
        return self._call("answerCallbackQuery", callback_query_id=callback_id, text=text[:200])

    def clear_buttons(self, chat_id: int, message_id: int) -> dict:
        """Retire les boutons d'un message déjà traité."""
        return self._call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                          reply_markup={"inline_keyboard": []})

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
            allowed_updates=ALLOWED_UPDATES, drop_pending_updates=False,
        )

    def delete_webhook(self) -> dict:
        return self._call("deleteWebhook")

    def get_updates(self, offset: int | None = None, timeout: int = 25) -> list[dict]:
        params = {"timeout": timeout, "allowed_updates": ALLOWED_UPDATES}
        if offset is not None:
            params["offset"] = offset
        return self._call("getUpdates", **params)
