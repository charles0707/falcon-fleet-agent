"""Base de données indisponible (quota de l'hébergeur épuisé, stockage plein) : le bot ne reste pas muet."""

import pytest
from fastapi.testclient import TestClient

from falcon_fleet import agent as agent_mod
from falcon_fleet.app import create_app
from falcon_fleet.runtime import Runtime
from falcon_fleet.store import MemoryStore
from test_agent import DRIVER_CHAT, make_agent, msg, world  # noqa: F401


class Coupure(Exception):
    pass


def _couper(store, *names):
    def boom(*a, **k):
        raise Coupure("compute time quota exceeded")
    for n in names:
        setattr(store, n, boom)


@pytest.mark.parametrize("coupees", [("find_driver_by_telegram",), ("record_message",)])
def test_chauffeur_prevenu_une_fois_quand_la_base_ne_repond_plus(world, monkeypatch, coupees):
    store, tenant, *_ = world
    monkeypatch.setattr(agent_mod, "_UNAVAILABLE_WARNED", {})
    agent, tg = make_agent(store)
    _couper(store, *coupees)
    for i in (1, 2):
        with pytest.raises(Coupure):
            agent.handle(tenant, msg(i, text="bonjour"))
    assert tg.texts(DRIVER_CHAT) == [agent_mod.UNAVAILABLE_TEXT]   # une seule fois par demi-heure


def test_avertissement_non_remis_retente_au_message_suivant(world, monkeypatch):
    store, tenant, *_ = world
    monkeypatch.setattr(agent_mod, "_UNAVAILABLE_WARNED", {})
    agent, tg = make_agent(store)
    _couper(store, "record_message")
    real = tg.send_message
    tg.send_message = lambda *a: (_ for _ in ()).throw(RuntimeError("Telegram injoignable"))
    with pytest.raises(Coupure):
        agent.handle(tenant, msg(1, text="bonjour"))
    tg.send_message = real
    with pytest.raises(Coupure):
        agent.handle(tenant, msg(2, text="bonjour"))
    assert tg.texts(DRIVER_CHAT) == [agent_mod.UNAVAILABLE_TEXT]


def test_bouton_pendant_la_coupure(world, monkeypatch):
    from falcon_fleet.telegram import IncomingCallback
    store, tenant, *_ = world
    monkeypatch.setattr(agent_mod, "_UNAVAILABLE_WARNED", {})
    agent, tg = make_agent(store)
    answers = []
    tg.answer_callback = lambda cid, text: answers.append(text)
    _couper(store, "find_driver_by_telegram")
    cb = IncomingCallback(update_id=1, callback_id="c1", chat_id=DRIVER_CHAT, user_id=DRIVER_CHAT,
                          message_id=None, data="km:o:1")
    with pytest.raises(Coupure):
        agent.handle_callback(tenant, cb)
    assert "indisponible" in answers[0] and tg.texts(DRIVER_CHAT) == [agent_mod.UNAVAILABLE_TEXT]


class Vault:
    def decrypt(self, c):
        return c.removeprefix("ct:")


def test_jeton_garde_en_memoire_si_la_base_tombe():
    store = MemoryStore()
    t = store.add_tenant("falcon", "FALCON")
    store.get_secret = lambda tid, kind: "ct:jeton"
    rt = Runtime(store, Vault())
    assert rt.secret(t, "telegram_bot_token") == "jeton"
    _couper(store, "get_secret")
    assert rt.secret(t, "telegram_bot_token") == "jeton"
    with pytest.raises(Coupure):
        rt.secret(t, "wialon_token")   # jamais lu : pas de valeur à reprendre


def test_webhook_accepte_le_message_d_un_client_deja_vu():
    store = MemoryStore()
    store.add_tenant("falcon", "FALCON")
    handled = []

    class A:
        def handle(self, tenant, m):
            handled.append(tenant.slug)

    app = create_app(store, agent_for=lambda t: A(), webhook_secret=lambda t: "s")
    c = TestClient(app, raise_server_exceptions=False)
    update = {"update_id": 1, "message": {"message_id": 1, "date": 1765000000, "text": "bonjour",
                                          "chat": {"id": 42, "type": "private"}, "from": {"id": 42, "first_name": "B"}}}
    h = {"X-Telegram-Bot-Api-Secret-Token": "s"}
    assert c.post("/telegram/falcon/webhook", json=update, headers=h).status_code == 200
    _couper(store, "get_tenant")
    assert c.post("/telegram/falcon/webhook", json=update, headers=h).status_code == 200
    assert handled == ["falcon", "falcon"]
    assert c.post("/telegram/autre/webhook", json=update, headers=h).status_code == 403
