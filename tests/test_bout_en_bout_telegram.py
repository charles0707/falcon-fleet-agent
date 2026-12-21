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
    """API Telegram simulée : garde chaque appel (méthode, paramètres), numérote les messages envoyés et refuse
    toute modification d'un message qu'elle n'a pas envoyé."""

    def __init__(self):
        self.calls = []
        self.messages = {}          # message_id → paramètres d'envoi

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        params = json.loads(request.content or b"{}")
        self.calls.append((method, params))
        if method == "editMessageReplyMarkup":
            sent = self.messages.get(params["message_id"])
            assert sent is not None and sent["chat_id"] == params["chat_id"], "boutons retirés d'un message inconnu"
        if method == "sendMessage":
            mid = len(self.messages) + 100
            self.messages[mid] = params
            return httpx.Response(200, json={"ok": True, "result": {"message_id": mid}})
        return httpx.Response(200, json={"ok": True, "result": True})

    def sent(self, chat):
        return [p for m, p in self.calls if m == "sendMessage" and p["chat_id"] == chat]

    def last_id(self, chat):
        return max(mid for mid, p in self.messages.items() if p["chat_id"] == chat)

    def inline(self, chat):
        """Boutons sous le dernier message envoyé à `chat` : {libellé: code}."""
        markup = self.sent(chat)[-1]["reply_markup"]
        return {b["text"]: b["callback_data"] for row in markup["inline_keyboard"] for b in row}

    def menu(self, chat):
        """Libellés du menu permanent du dernier message qui en porte un."""
        for p in reversed(self.sent(chat)):
            markup = p.get("reply_markup") or {}
            if "keyboard" in markup:
                assert markup["is_persistent"] and markup["resize_keyboard"]
                return [b["text"] for row in markup["keyboard"] for b in row]
        return []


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


def press(c, api, n, chat, label):
    """Appui sur le bouton `label` du dernier message : réponse à l'appui et retrait des boutons de ce message."""
    message_id, code = api.last_id(chat), api.inline(chat)[label]
    assert len(code.encode()) <= 64                                       # limite Telegram de callback_data
    post(c, press_update(n, chat, code, message_id))
    assert ("answerCallbackQuery", {"callback_query_id": f"cb{n}", "text": ""}) in api.calls, label
    assert ("editMessageReplyMarkup", {"chat_id": chat, "message_id": message_id,
                                       "reply_markup": {"inline_keyboard": []}}) in api.calls, label


REFERENT_LABELS = {"💰 Donner une avance", "📊 Soldes des avances", "🧾 Reçus à vérifier", "⛽ Pleins du jour",
                   "🚨 Déclarer un accident", "❓ Aide"}
DRIVER_LABELS = {"🔑 Je prends le véhicule", "🔑 Je remets le véhicule", "📅 Mes échéances", "💰 Mon solde", "❓ Aide"}


def test_avance_du_referent_de_bout_en_bout(world):
    c, api, store, tenant = client(world)
    post(c, text_update(1, REFERENT, "💰 Donner une avance"))
    assert api.sent(REFERENT)[-1]["text"] == "À quel chauffeur remettez-vous l'avance carburant ?"
    press(c, api, 2, REFERENT, "KOUAKOU BRUNO")
    press(c, api, 3, REFERENT, "20 000 FCFA")
    press(c, api, 4, REFERENT, "📱 Par Mobile Money")
    [a] = store.advances(tenant.id)
    assert (a.amount_fcfa, a.method) == (20_000, "mobile_money")
    assert "enregistrée pour KOUAKOU BRUNO" in api.sent(REFERENT)[-1]["text"]
    assert any("20 000 FCFA" in p["text"] for p in api.sent(DRIVER_CHAT))     # le chauffeur est prévenu
    assert set(api.menu(REFERENT)) == REFERENT_LABELS                        # le menu complet revient


def test_avance_rejouable_si_l_enregistrement_echoue(world, monkeypatch):
    """Panne au moment d'enregistrer : le même appui, renvoyé par Telegram, enregistre l'avance."""
    c, api, store, tenant = client(world)
    post(c, text_update(1, REFERENT, "💰 Donner une avance"))
    press(c, api, 2, REFERENT, "KOUAKOU BRUNO")
    press(c, api, 3, REFERENT, "20 000 FCFA")
    message_id, code = api.last_id(REFERENT), api.inline(REFERENT)["💵 En espèces"]
    real = store.add_advance
    monkeypatch.setattr(store, "add_advance", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("base")))
    c.raise_server_exceptions = False
    c.post("/telegram/falcon/webhook", json=press_update(4, REFERENT, code, message_id),
           headers={"X-Telegram-Bot-Api-Secret-Token": "wh"})
    assert store.advances(tenant.id) == []
    monkeypatch.setattr(store, "add_advance", real)
    post(c, press_update(4, REFERENT, code, message_id))
    [a] = store.advances(tenant.id)
    assert (a.amount_fcfa, a.method) == (20_000, "especes")
    post(c, press_update(5, REFERENT, code, message_id))                    # double appui : une seule avance
    assert len(store.advances(tenant.id)) == 1


# Libellé du menu → début de la réponse attendue (prouve que l'action prévue a tourné, pas une réponse générique).
REFERENT_REPLIES = {"📊 Soldes des avances": "Aucune avance carburant en cours.",
                    "🧾 Reçus à vérifier": "Aucun reçu à vérifier.",
                    "⛽ Pleins du jour": "Aucun plein reçu aujourd'hui.",
                    "❓ Aide": "Utilisez les boutons en bas de l'écran",
                    "🚨 Déclarer un accident": "Déclaration d'un accident à la place du chauffeur.",
                    "💰 Donner une avance": "À quel chauffeur remettez-vous l'avance carburant ?"}
DRIVER_REPLIES = {"📅 Mes échéances": "Aucune échéance n'est encore enregistrée",
                  "💰 Mon solde": "Aucune avance carburant n'est enregistrée à votre nom.",
                  "❓ Aide": "Je suis l'assistant flotte.",
                  "🔑 Je prends le véhicule": "Envoyez maintenant la photo du tableau de bord",
                  "🔑 Je remets le véhicule": "Aucune prise de véhicule n'est enregistrée à votre nom."}


def test_menus_de_bout_en_bout(world):
    """Chaque libellé du menu réellement affiché déclenche sa propre action."""
    c, api, store, tenant = client(world)
    n = 1
    for chat, labels, replies in ((REFERENT, REFERENT_LABELS, REFERENT_REPLIES),
                                  (DRIVER_CHAT, DRIVER_LABELS, DRIVER_REPLIES)):
        post(c, text_update(n, chat, "❓ Aide"))
        shown = api.menu(chat)
        assert set(shown) == labels and len(shown) == len(labels)
        for label in shown:
            n += 1
            before = len(api.sent(chat))
            post(c, text_update(n, chat, label))
            assert len(api.sent(chat)) == before + 1, label
            assert api.sent(chat)[-1]["text"].startswith(replies[label]), label
        n += 1


def test_trace_d_appui_retiree_en_base(pg):
    import psycopg
    from falcon_fleet.store import PostgresStore
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        tid = c.execute("""INSERT INTO tenants (slug, name) VALUES ('rejeu', 'Rejeu') ON CONFLICT (slug)
                           DO UPDATE SET name = 'Rejeu' RETURNING id""").fetchone()[0]
    store = PostgresStore(app_dsn)
    args = dict(channel="telegram", direction="in", chat_id=900, external_id="avance:12", body="avance 20000")
    marker = store.record_message(tid, **args)
    assert marker is not None and store.record_message(tid, **args) is None
    store.forget_message(tid, marker)
    assert store.record_message(tid, **args) is not None
