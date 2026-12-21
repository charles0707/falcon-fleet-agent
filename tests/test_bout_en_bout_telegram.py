"""Bout en bout : mise à jour Telegram reçue par le webhook → agent → appels réels à l'API Telegram (simulée).

Vérifie le chemin complet des boutons, y compris le format JSON envoyé à Telegram (menu permanent, boutons sous
le message, réponse à l'appui, retrait des boutons) : avance donnée par le référent, puis menu du chauffeur."""

import json

import httpx
from fastapi.testclient import TestClient

from falcon_fleet.agent import Agent
from falcon_fleet.app import create_app
from falcon_fleet.telegram import TelegramClient
from test_agent import DRIVER_CHAT, REFERENT, FakeFiles, FakeReader, world  # noqa: F401


class FakeApi:
    """API Telegram simulée : garde chaque appel (méthode, paramètres) et répond « ok »."""

    def __init__(self):
        self.calls = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        self.calls.append((method, json.loads(request.content or b"{}")))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(self.calls)}})

    def sent(self, chat):
        return [p for m, p in self.calls if m == "sendMessage" and p["chat_id"] == chat]

    def inline(self, chat):
        """Boutons sous le dernier message envoyé à `chat` : {libellé: code}."""
        markup = self.sent(chat)[-1]["reply_markup"]
        return {b["text"]: b["callback_data"] for row in markup["inline_keyboard"] for b in row}


def client(world):
    store, tenant, vehicle, driver = world
    driver.telegram_user_id = driver.telegram_chat_id = DRIVER_CHAT
    api = FakeApi()
    tg = TelegramClient("123:abc", httpx.Client(transport=httpx.MockTransport(api)))
    agent = Agent(store=store, messenger=tg, reader=FakeReader(), files=FakeFiles())
    app = create_app(store, agent_for=lambda t: agent, webhook_secret=lambda t: "wh")
    return TestClient(app), api, store, tenant


def post(c, update):
    r = c.post("/telegram/falcon/webhook", json=update, headers={"X-Telegram-Bot-Api-Secret-Token": "wh"})
    assert r.status_code == 200


def text_update(n, chat, text):
    return {"update_id": n, "message": {"message_id": n, "date": 1766300000, "text": text,
                                        "chat": {"id": chat, "type": "private"}, "from": {"id": chat}}}


def press_update(n, chat, data, message_id):
    return {"update_id": n, "callback_query": {"id": f"cb{n}", "data": data, "from": {"id": chat},
                                               "message": {"message_id": message_id,
                                                           "chat": {"id": chat, "type": "private"}}}}


def test_avance_du_referent_de_bout_en_bout(world):
    c, api, store, tenant = client(world)
    post(c, text_update(1, REFERENT, "💰 Donner une avance"))
    assert api.sent(REFERENT)[-1]["text"] == "À quel chauffeur remettez-vous l'avance carburant ?"
    buttons = api.inline(REFERENT)
    assert all(len(code.encode()) <= 64 for code in buttons.values())     # limite Telegram de callback_data
    post(c, press_update(2, REFERENT, buttons["KOUAKOU BRUNO"], 10))
    assert ("answerCallbackQuery", {"callback_query_id": "cb2", "text": ""}) in api.calls
    assert any(m == "editMessageReplyMarkup" and p["message_id"] == 10 for m, p in api.calls)
    post(c, press_update(3, REFERENT, api.inline(REFERENT)["20 000 FCFA"], 11))
    post(c, press_update(4, REFERENT, api.inline(REFERENT)["📱 Par Mobile Money"], 12))
    [a] = store.advances(tenant.id)
    assert (a.amount_fcfa, a.method) == (20_000, "mobile_money")
    assert "enregistrée pour KOUAKOU BRUNO" in api.sent(REFERENT)[-1]["text"]
    assert any("20 000 FCFA" in p["text"] for p in api.sent(DRIVER_CHAT))     # le chauffeur est prévenu
    assert "keyboard" in api.sent(REFERENT)[-1]["reply_markup"]               # le menu revient


def test_menus_de_bout_en_bout(world):
    c, api, store, tenant = client(world)
    for n, label in enumerate(["📊 Soldes des avances", "🧾 Reçus à vérifier", "⛽ Pleins du jour", "❓ Aide",
                               "🚨 Déclarer un accident"], 1):
        post(c, text_update(n, REFERENT, label))
        assert len(api.sent(REFERENT)) == n, label                           # chaque bouton reçoit une réponse
    for n, label in enumerate(["📅 Mes échéances", "💰 Mon solde", "❓ Aide", "🔑 Je prends le véhicule",
                               "🔑 Je remets le véhicule"], 10):
        before = len(api.sent(DRIVER_CHAT))
        post(c, text_update(n, DRIVER_CHAT, label))
        assert len(api.sent(DRIVER_CHAT)) > before, label
