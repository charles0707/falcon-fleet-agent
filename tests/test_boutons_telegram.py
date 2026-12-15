"""Boutons « Valider » / « Ignorer » sous les alertes Telegram du référent, avec la photo jointe."""

from datetime import timedelta

import httpx

from falcon_fleet.telegram import IncomingCallback, TelegramClient, parse_callback
from test_agent import DRIVER_CHAT, REFERENT, FakeReader, activated, msg, world  # noqa: F401
from test_releves import T0, WialonCounter, answer, at, reader


class ButtonTelegram:
    def __init__(self):
        self.sent, self.alerts, self.answers, self.cleared, self.menus = [], [], [], [], []

    def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))
        return {}

    def send_alert(self, chat_id, text, buttons=None, photo=None, menu=None):
        if buttons or photo:
            self.alerts.append((chat_id, text, buttons, photo))
        else:
            self.menus.append((chat_id, menu))
        self.sent.append((chat_id, text))
        return {}

    def answer_callback(self, callback_id, text=""):
        self.answers.append(text)

    def clear_buttons(self, chat_id, message_id):
        self.cleared.append((chat_id, message_id))

    def download_file(self, file_id):
        return b"img-" + file_id.encode(), "photos/file_1.jpg"

    def texts(self, chat_id):
        return [t for c, t in self.sent if c == chat_id]


class Files:
    def save(self, tenant_slug, content, media_type):
        return f"{tenant_slug}/piece.jpg"

    def load(self, tenant_slug, key):
        return b"jpeg", "image/jpeg"


def buttons_agent(world, rd=None):
    agent, _ = activated(world, rd)
    agent.messenger, agent.files = ButtonTelegram(), Files()
    return agent, agent.messenger


def press(data, chat=REFERENT, message_id=77):
    return IncomingCallback(update_id=1, callback_id="cb1", chat_id=chat, user_id=chat, message_id=message_id,
                            data=data)


def test_recu_a_verifier_valide_par_bouton(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world, FakeReader(confidence=0.6))
    agent.handle(tenant, msg(1, photo="r1"))
    [(chat, text, buttons, photo)] = [a for a in tg.alerts if a[0] == REFERENT]
    assert chat == REFERENT and photo == (b"jpeg", "image/jpeg")
    assert [label for label, _ in buttons] == ["✅ Valider", "❌ Rejeter"]
    agent.handle_callback(tenant, press(buttons[0][1]))
    [(_, eid, e)] = store.expenses
    assert e.status == "valide" and tg.answers == ["Reçu 25 000 FCFA du 28/11/2026 validé."]
    assert tg.cleared == [(REFERENT, 77)] and tg.texts(REFERENT)[-1].endswith("validé.")
    agent.handle_callback(tenant, press(buttons[1][1], message_id=78))    # second appui, autre référent
    assert e.status == "valide" and "déjà validé" in tg.answers[-1]


def test_recu_rejete_par_bouton_previent_le_chauffeur(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world, FakeReader(confidence=0.6))
    agent.handle(tenant, msg(1, photo="r1"))
    agent.handle_callback(tenant, press(tg.alerts[0][2][1][1]))
    assert store.expenses[0][2].status == "rejete"
    assert "n'a pas été accepté" in tg.texts(DRIVER_CHAT)[-1]


def test_seul_un_referent_peut_appuyer(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world, FakeReader(confidence=0.6))
    agent.handle(tenant, msg(1, photo="r1"))
    agent.handle_callback(tenant, press(tg.alerts[0][2][0][1], chat=DRIVER_CHAT))
    agent.handle_callback(tenant, press(tg.alerts[0][2][0][1], chat=901))     # direction : pas référent
    assert store.expenses[0][2].status == "a_verifier"
    assert tg.answers == ["Seul un référent flotte de ce client peut traiter cette alerte."] * 2
    assert tg.cleared == []


def test_compteur_wialon_valide_ou_ignore_par_bouton(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id = 1001
    agent, tg = buttons_agent(world, reader(odometer_km=168_476.0))
    agent.telemetry = wialon = WialonCounter(166_000)
    agent.handle(tenant, at(1, T0))
    [(_, text, buttons, photo)] = tg.alerts
    assert "écart de 2 476 km" in text and photo is None   # photo du tableau de bord non gardée
    assert [label for label, _ in buttons] == ["✅ Mettre à jour Wialon", "Ignorer"]
    agent.handle_callback(tenant, press(buttons[0][1]))
    assert wialon.writes == [(1001, 168_476.0)] and store.readings[-1]["wialon_status"] == "fait"
    assert tg.answers == ["Compteur Wialon mis à jour avec le kilométrage de la photo."]
    agent.handle_callback(tenant, press(buttons[1][1]))                   # déjà traité
    assert store.readings[-1]["wialon_status"] == "fait" and tg.answers[-1].startswith("Ce compteur a déjà")

    agent.handle(tenant, at(2, T0 + timedelta(hours=2), "f2"))           # nouvel écart, ignoré cette fois
    wialon.counter = 100_000
    agent.handle(tenant, at(3, T0 + timedelta(hours=3), "f3"))
    agent.handle_callback(tenant, press(tg.alerts[-1][2][1][1]))
    assert store.readings[-1]["wialon_status"] == "ignore" and tg.answers[-1] == "Compteur Wialon laissé tel quel."


def test_changement_de_vehicule_confirme_par_bouton(world):
    store, tenant, vehicle, driver = world
    gwm = store.add_vehicle(tenant, "AA-193 VB-01 · GREAT WALL", plate="AA-193 VB-01", odometer_km=23_400)
    agent, tg = buttons_agent(world, reader(odometer_km=23_476.0, plate_seen=None, fuel_level_pct=40))
    agent.handle(tenant, at(1, T0))
    agent.handle(tenant, answer(2, "Oui"))
    [(_, text, buttons, photo)] = [a for a in tg.alerts if a[0] == REFERENT]
    assert "DOKKER → AA-193" in text and photo is None   # photo du tableau de bord non gardée
    agent.handle_callback(tenant, press(buttons[0][1]))
    assert driver.vehicle_id == gwm.id and gwm.odometer_km == 23_476
    assert tg.answers[-1].startswith("Changement de véhicule confirmé")
    assert "maintenant affecté à AA-193" in tg.texts(DRIVER_CHAT)[-1]


def test_changement_de_vehicule_refuse_par_bouton(world):
    store, tenant, vehicle, driver = world
    store.add_vehicle(tenant, "AA-193 VB-01 · GREAT WALL", plate="AA-193 VB-01", odometer_km=23_400)
    agent, tg = buttons_agent(world, reader(odometer_km=23_476.0, plate_seen=None, fuel_level_pct=40))
    agent.handle(tenant, at(1, T0))
    agent.handle(tenant, answer(2, "Oui"))
    agent.handle_callback(tenant, press(tg.alerts[-1][2][1][1]))
    assert driver.vehicle_id == vehicle.id and store.readings[-1]["change_status"] == "refuse"
    assert "n'a pas confirmé votre passage" in tg.texts(DRIVER_CHAT)[-1]


def test_bouton_inconnu_ne_casse_rien(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world)
    agent.handle_callback(tenant, press("xx:y:zz"))
    assert tg.answers[-1].startswith("Je n'ai pas pu") and tg.cleared == []


def test_lecture_du_bouton_et_envoi_avec_photo():
    update = {"update_id": 5, "callback_query": {"id": "99", "from": {"id": 900}, "data": "cw:v:ab",
                                                 "message": {"message_id": 7, "chat": {"id": 900, "type": "private"}}}}
    assert parse_callback(update) == IncomingCallback(5, "99", 900, 900, 7, "cw:v:ab")
    assert parse_callback({"update_id": 6, "message": {}}) is None
    group = {"update_id": 7, "callback_query": {"id": "1", "data": "x", "message": {"chat": {"type": "group"}}}}
    assert parse_callback(group) is None

    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True, "result": {}})

    tg = TelegramClient("t0k", httpx.Client(transport=httpx.MockTransport(handler)))
    tg.send_alert(900, "Alerte", [("Valider", "dep:v:1")], (b"jpeg", "image/jpeg"))
    assert calls[-1].url.path.endswith("/sendPhoto") and b"inline_keyboard" in calls[-1].content
    tg.send_alert(900, "x" * 1100, [("Valider", "dep:v:1")], (b"jpeg", "image/jpeg"))   # légende trop longue
    assert [c.url.path.rsplit("/", 1)[1] for c in calls[-2:]] == ["sendPhoto", "sendMessage"]
    assert b"inline_keyboard" in calls[-1].content and b"inline_keyboard" not in calls[-2].content
