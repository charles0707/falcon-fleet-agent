"""Contrôle du carburant : reçus, sonde, GPS, consommation par km et par heure, avances."""

import json
from datetime import date, datetime, time, timedelta, timezone

import httpx
import pytest

from falcon_fleet.agent import Agent
from falcon_fleet.controls import (Advance, Sample, Usage, advance_balance, advance_reminder_stage,
                                   check_consumption, check_receipt, check_telemetry, fuel_price, usage)
from falcon_fleet.extraction import Extraction
from falcon_fleet.jobs import run_daily_alerts
from falcon_fleet.rules import Rules
from falcon_fleet.store import MemoryStore
from falcon_fleet.telegram import IncomingMessage
from falcon_fleet.wialon import WialonClient

UTC = timezone.utc
R = Rules()
PRICES = {"fuel_prices": {"super": 875, "gasoil": 715}}


# -- contrôles d'un reçu --------------------------------------------------------------------------

def test_prix_au_litre_hors_bareme():
    ok = check_receipt(liters=40, amount_fcfa=35_000, spent_on=date(2026, 11, 28), tank_capacity_l=60,
                       fuel_type="super", settings=PRICES, rules=R)
    assert ok == []
    gonfle = check_receipt(liters=40, amount_fcfa=40_000, spent_on=date(2026, 11, 28), tank_capacity_l=60,
                           fuel_type="super", settings=PRICES, rules=R)
    assert [a.code for a in gonfle] == ["prix"] and "1 000 FCFA le litre" in gonfle[0].text


def test_bareme_par_mois_et_absence_de_bareme():
    s = {"fuel_prices": {"2026-11": {"gasoil": 715}, "2026-12": {"gasoil": 700}}}
    assert fuel_price(s, "gasoil", date(2026, 12, 3)) == 700
    assert fuel_price({}, "gasoil", date(2026, 12, 3)) is None
    # Sans barème ni type de carburant, le contrôle est sauté, jamais deviné.
    assert check_receipt(liters=40, amount_fcfa=99_000, spent_on=None, tank_capacity_l=None,
                         fuel_type=None, settings={}, rules=R) == []


def test_capacite_du_reservoir_et_doublon():
    out = check_receipt(liters=75, amount_fcfa=None, spent_on=None, tank_capacity_l=60, fuel_type=None,
                        settings={}, rules=R, duplicate_of="première réception le 28/11/2026")
    assert {a.code for a in out} == {"capacite", "doublon"}


# -- télémétrie -------------------------------------------------------------------------------------

AT = datetime(2026, 11, 28, 14, 12, tzinfo=UTC)


def series(speeds, fuels=None, start=AT - timedelta(minutes=40), step=5):
    fuels = fuels or [None] * len(speeds)
    return [Sample(start + timedelta(minutes=i * step), 5.3, -4.0, s, f) for i, (s, f) in enumerate(zip(speeds, fuels))]


def test_vehicule_a_l_arret_a_la_station_et_sonde_coherente():
    s = series([40, 30, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 30, 40],
               [12, 11.8, 11.6, 11.6, 11.6, 11.6, 11.6, 11.6, 11.6, 40, 40, 40, 40, 40, 40, 39.9, 39.8])
    assert check_telemetry(s, AT, 28.5, R) == []


def test_reçu_gonfle_par_rapport_a_la_sonde():
    s = series([0] * 17, [12] * 8 + [40] * 9)
    out = check_telemetry(s, AT, 45, R)
    assert [a.code for a in out] == ["sonde"] and "28 L mesurés" in out[0].text


def test_vehicule_en_route_a_l_heure_du_reçu():
    out = check_telemetry(series([60] * 19), AT, 30, R)
    assert [a.code for a in out] == ["position"]


def test_pas_de_donnees_pas_d_alerte():
    assert check_telemetry([], AT, 30, R) == []


def test_usage_km_heures_moteur_et_ralenti():
    t0 = datetime(2026, 11, 23, 8, tzinfo=UTC)
    pts = [Sample(t0 + timedelta(minutes=10 * i), speed_kmh=sp, engine_on=on, mileage_km=1000 + km, fuel_l=f)
           for i, (sp, on, km, f) in enumerate([(0, True, 0, 40), (50, True, 0, 39), (50, True, 8, 38),
                                                (0, True, 16, 37), (0, True, 16, 36.5), (0, False, 16, 36.5)])]
    u = usage(pts)
    assert u.distance_km == 16
    assert u.engine_hours == pytest.approx(50 / 60)
    assert u.idle_hours == pytest.approx(30 / 60)
    assert (u.fuel_start_l, u.fuel_end_l) == (40, 36.5)


def test_consommation_par_km_par_heure_et_mixte():
    u = Usage(distance_km=1000, engine_hours=40, idle_hours=10, fuel_start_l=None, fuel_end_l=None)
    # 8 L/100 km sur 1 000 km : 80 L attendus ; 100 L déclarés = +25 %.
    km = check_consumption(u, 100, mode="km", l_100km=8, l_h=None, rules=R)
    assert km and km.expected_l == 80 and km.ratio == pytest.approx(0.25)
    # Avec 10 h de ralenti à 1,5 L/h, l'attendu passe à 95 L : l'écart (5 %) n'est plus anormal.
    assert check_consumption(u, 100, mode="km_heure", l_100km=8, l_h=1.5, rules=R) is None
    # Engin : 40 h moteur à 2 L/h = 80 L attendus.
    h = check_consumption(u, 100, mode="heure", l_100km=None, l_h=2, rules=R)
    assert h and h.expected_l == 80 and "40,0 h moteur" in h.basis
    # La sonde corrige : le réservoir a 20 L de plus en fin de période, donc 80 L réellement brûlés.
    filled = Usage(1000, None, None, fuel_start_l=10, fuel_end_l=30)
    assert check_consumption(filled, 100, mode="km", l_100km=8, l_h=None, rules=R) is None


# -- avances ---------------------------------------------------------------------------------------

def test_rapprochement_des_avances_plus_ancienne_d_abord():
    a1 = Advance("a1", "d", 50_000, date(2026, 11, 2))
    a2 = Advance("a2", "d", 30_000, date(2026, 11, 9), status="confirmee")
    contestee = Advance("a3", "d", 99_000, date(2026, 11, 10), status="contestee")
    b = advance_balance([a2, contestee, a1], justified_fcfa=60_000)
    assert b.advanced == 80_000 and b.remaining == 20_000
    assert [(a.id, left) for a, left in b.open_items] == [("a2", 20_000)]


def test_relance_a_j7_puis_tous_les_3_jours():
    a = Advance("a", "d", 50_000, date(2026, 11, 2))
    assert advance_reminder_stage(a, date(2026, 11, 8), R) is None
    assert advance_reminder_stage(a, date(2026, 11, 9), R) == "rappel:0"
    assert advance_reminder_stage(a, date(2026, 11, 11), R) == "rappel:0"
    assert advance_reminder_stage(a, date(2026, 11, 12), R) == "rappel:1"


# -- de bout en bout, avec l'agent ---------------------------------------------------------------

REFERENT, DRIVER = 900, 42


class FakeTelegram:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))
        return {}

    def download_file(self, file_id):
        return f"img-{file_id}".encode(), "photos/file.jpg"

    def texts(self, chat_id):
        return [t for c, t in self.sent if c == chat_id]


class FakeReader:
    def __init__(self, **fields):
        base = dict(kind="recu_carburant", confidence=0.95, summary="Plein", date=date(2026, 11, 28),
                    amount_fcfa=35_000, liters=40, plate_seen="4868 LL 01", receipt_time=time(14, 12),
                    receipt_number="T-0001", vendor="PETROCI Marcory")
        base.update(fields)
        self.result = Extraction(**base)

    def extract(self, image, media_type, context=""):
        return self.result


class FakeFiles:
    def save(self, tenant_slug, content, media_type):
        return f"{tenant_slug}/piece.jpg"


class FakeTelemetry:
    def __init__(self, samples):
        self._samples = samples
        self.calls = []

    def samples(self, unit_id, start, end):
        self.calls.append((unit_id, start, end))
        return self._samples


@pytest.fixture
def world():
    store = MemoryStore()
    tenant = store.add_tenant("falcon", "FALCON", {"referent_telegram_chat_ids": [REFERENT], **PRICES})
    vehicle = store.add_vehicle(tenant, "4868 LL 01 · DOKKER", plate="4868 LL 01", odometer_km=168_307,
                                fuel_type="super", tank_capacity_l=60, wialon_unit_id=601341078,
                                fuel_reference_l_100km=7.2, fuel_reference_l_h=1.2, fuel_control="km_heure")
    driver = store.add_driver(tenant, "KOUAKOU BRUNO", vehicle_id=vehicle.id,
                              telegram_user_id=DRIVER, telegram_chat_id=DRIVER)
    return store, tenant, vehicle, driver


def m(i, text=None, photo=None, chat=DRIVER):
    return IncomingMessage(update_id=i, message_id=i, chat_id=chat, user_id=chat, first_name="x", username=None,
                           sent_at=datetime(2026, 11, 28, 15, tzinfo=UTC), text=text, photo_file_id=photo,
                           document_file_id=None, document_mime=None)


def agent_for(store, reader=None, telemetry=None):
    tg = FakeTelegram()
    return Agent(store=store, messenger=tg, reader=reader or FakeReader(), files=FakeFiles(),
                 telemetry=telemetry), tg


def test_avance_confirmee_puis_justifiee_par_un_reçu(world):
    store, tenant, vehicle, driver = world
    agent, tg = agent_for(store)
    agent.handle(tenant, m(1, "/avance kouakou 50 000 wave", chat=REFERENT), today=date(2026, 11, 27))
    assert "50 000 FCFA par Mobile Money enregistrée pour KOUAKOU BRUNO" in tg.texts(REFERENT)[-1]
    assert "Répondez OUI ou NON" in tg.texts(DRIVER)[-1]

    agent.handle(tenant, m(2, "Oui"))
    assert store.advances(tenant.id)[0].status == "confirmee"

    agent.handle(tenant, m(3, photo="p1"))
    assert "Reste à justifier sur vos avances : 15 000 FCFA" in tg.texts(DRIVER)[-1]

    agent.handle(tenant, m(4, "/solde", chat=REFERENT))
    assert "KOUAKOU BRUNO : 50 000 FCFA avancés, 15 000 FCFA à justifier" in tg.texts(REFERENT)[-1]


def test_avance_contestee_par_le_chauffeur(world):
    store, tenant, *_ = world
    agent, tg = agent_for(store)
    agent.handle(tenant, m(1, "/avance BRUNO 20000", chat=REFERENT), today=date(2026, 11, 27))
    agent.handle(tenant, m(2, "non"))
    assert store.advances(tenant.id)[0].status == "contestee"
    assert "dit ne pas avoir reçu" in tg.texts(REFERENT)[-1]


def test_avance_nom_ambigu_ou_inconnu(world):
    store, tenant, *_ = world
    store.add_driver(tenant, "KOUAKOU ARMAND")
    agent, tg = agent_for(store)
    agent.handle(tenant, m(1, "/avance kouakou 20000", chat=REFERENT))
    assert "Plusieurs chauffeurs" in tg.texts(REFERENT)[-1]
    agent.handle(tenant, m(2, "/avance Zadi 20000", chat=REFERENT))
    assert "Aucun chauffeur" in tg.texts(REFERENT)[-1]
    assert store.advances(tenant.id) == []


def test_un_chauffeur_ne_peut_pas_saisir_d_avance(world):
    store, tenant, *_ = world
    agent, tg = agent_for(store)
    agent.handle(tenant, m(1, "/avance BRUNO 900000"))
    assert store.advances(tenant.id) == []


def test_reçu_contredit_par_la_sonde_mis_a_verifier_puis_valide(world):
    store, tenant, vehicle, driver = world
    sonde = FakeTelemetry(series([0] * 17, [12] * 8 + [40] * 9))
    agent, tg = agent_for(store, FakeReader(liters=45, amount_fcfa=39_375), sonde)
    agent.handle(tenant, m(1, "/avance BRUNO 50000", chat=REFERENT), today=date(2026, 11, 27))
    agent.handle(tenant, m(2, photo="p1"))

    _, expense_id, e = store.expenses[0]
    assert e.status == "a_verifier" and [a["code"] for a in e.anomalies] == ["sonde"]
    assert "transmis au référent pour vérification" in tg.texts(DRIVER)[-1]
    alert = tg.texts(REFERENT)[-1]
    assert "Sonde carburant : 45 L sur le reçu, 28 L mesurés" in alert and "/valider" in alert
    # La fenêtre de lecture Wialon est centrée sur l'heure du reçu, à l'heure d'Abidjan.
    assert sonde.calls[0][0] == 601341078 and sonde.calls[0][1] == datetime(2026, 11, 28, 13, 27, tzinfo=UTC)

    # Tant qu'il n'est pas validé, le reçu ne justifie pas l'avance.
    agent.handle(tenant, m(3, "/solde"))
    assert "50 000 FCFA restant à justifier" in tg.texts(DRIVER)[-1]
    ref = str(expense_id)[:8]
    agent.handle(tenant, m(4, f"/valider {ref}", chat=REFERENT))
    assert e.status == "valide"
    agent.handle(tenant, m(5, "/solde"))
    assert "10 625 FCFA restant à justifier" in tg.texts(DRIVER)[-1]


def test_meme_photo_envoyee_deux_fois(world):
    store, tenant, *_ = world
    agent, tg = agent_for(store)
    agent.handle(tenant, m(1, photo="p1"))
    agent.handle(tenant, m(2, photo="p1"))
    assert [e.status for _, _, e in store.expenses] == ["enregistre", "a_verifier"]
    assert "Doublon : reçu déjà envoyé (première réception le 28/11/2026)" in tg.texts(REFERENT)[-1]


def test_rejet_previent_le_chauffeur(world):
    store, tenant, *_ = world
    agent, tg = agent_for(store, FakeReader(amount_fcfa=50_000))  # 1 250 FCFA le litre
    agent.handle(tenant, m(1, photo="p1"))
    _, expense_id, e = store.expenses[0]
    assert e.status == "a_verifier"
    agent.handle(tenant, m(2, f"/rejeter {str(expense_id)[:8]}", chat=REFERENT))
    assert e.status == "rejete" and "n'a pas été accepté" in tg.texts(DRIVER)[-1]


def test_wialon_injoignable_n_empeche_pas_l_enregistrement(world):
    store, tenant, *_ = world

    class Down:
        def samples(self, *a):
            raise httpx.ConnectError("hors ligne")

    agent, tg = agent_for(store, telemetry=Down())
    agent.handle(tenant, m(1, photo="p1"))
    assert store.expenses[0][2].status == "enregistre"


def test_relances_des_avances_et_bilan_du_lundi(world):
    store, tenant, vehicle, driver = world
    agent, tg = agent_for(store)
    agent.handle(tenant, m(1, "/avance BRUNO 100000", chat=REFERENT), today=date(2026, 11, 23))
    # 14 jours : 300 km et 6 h de ralenti, 75 L déclarés pour ~29 L attendus.
    agent.handle(tenant, m(2, photo="p1"))
    from falcon_fleet.models import Expense
    store.add_expense(tenant.id, Expense("carburant", vehicle.id, driver.id, date(2026, 11, 25), 30_625, 35))
    t0 = datetime(2026, 11, 20, 8, tzinfo=UTC)
    pts = [Sample(t0 + timedelta(minutes=5 * i), speed_kmh=0 if i < 72 else 40, engine_on=True,
                  mileage_km=1000 + max(0, i - 72) * 3.3) for i in range(163)]
    sent = run_daily_alerts(store, {"falcon": tg}, date(2026, 11, 30), telemetry={"falcon": FakeTelemetry(pts)})
    kinds = {a.kind for a in sent}
    assert kinds == {"avance", "carburant"}
    assert "34 375 FCFA non justifiés sur l'avance du 23/11/2026 (7 jours)" in " ".join(tg.texts(REFERENT))
    assert any("⛽ 4868 LL 01 · DOKKER" in t and "6,0 h de ralenti" in t for t in tg.texts(REFERENT))
    # Le lendemain, rien de neuf : ni relance ni bilan (bilan le lundi seulement).
    assert run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1), telemetry={"falcon": FakeTelemetry(pts)}) == []


# -- client Wialon -------------------------------------------------------------------------------

def test_client_wialon_lit_position_sonde_et_contact():
    calls = []

    def handler(request: httpx.Request):
        form = dict(httpx.QueryParams(request.content.decode()))
        svc = form["svc"]
        assert isinstance(json.loads(form["params"]), dict)
        calls.append(svc)
        if svc == "token/login":
            return httpx.Response(200, json={"eid": "sid-1"})
        assert form["sid"] == "sid-1"
        if svc == "messages/load_interval":
            return httpx.Response(200, json={"messages": [
                {"t": 1795356720, "pos": {"x": -3.99, "y": 5.30, "s": 0}},
                {"t": 1795357020, "pos": {"x": -3.99, "y": 5.30, "s": 0}}]})
        if svc == "core/search_item":
            return httpx.Response(200, json={"item": {"sens": {
                "1": {"t": "fuel level"}, "5": {"t": "engine operation"}, "6": {"t": "mileage"}}}})
        if svc == "unit/calc_sensors":
            return httpx.Response(200, json=[{"1": 12.0, "5": 1, "6": 170000.5},
                                             {"1": -348201.3876, "5": 0, "6": 170000.5}])
        raise AssertionError(svc)

    client = WialonClient("jeton", http=httpx.Client(transport=httpx.MockTransport(handler)))
    out = client.samples(601341078, datetime(2026, 11, 22, tzinfo=UTC), datetime(2026, 11, 23, tzinfo=UTC))
    assert [(s.fuel_l, s.engine_on, s.speed_kmh) for s in out] == [(12.0, True, 0), (None, False, 0)]
    assert out[0].lat == 5.30 and calls[0] == "token/login"


# -- suites de la revue ---------------------------------------------------------------------------

def test_plusieurs_avances_en_attente_demandent_le_montant(world):
    store, tenant, *_ = world
    agent, tg = agent_for(store)
    agent.handle(tenant, m(1, "/avance BRUNO 20000", chat=REFERENT), today=date(2026, 11, 26))
    agent.handle(tenant, m(2, "/avance BRUNO 30000", chat=REFERENT), today=date(2026, 11, 27))
    agent.handle(tenant, m(3, "oui"))
    assert "Plusieurs avances attendent votre réponse" in tg.texts(DRIVER)[-1]
    assert {a.status for a in store.advances(tenant.id)} == {"en_attente"}
    agent.handle(tenant, m(4, "OUI 20 000"))
    assert [(a.amount_fcfa, a.status) for a in store.advances(tenant.id)] == [
        (20_000, "confirmee"), (30_000, "en_attente")]


def test_un_reçu_deja_tranche_ne_change_plus(world):
    store, tenant, *_ = world
    agent, tg = agent_for(store, FakeReader(amount_fcfa=50_000))
    agent.handle(tenant, m(1, photo="p1"))
    _, expense_id, e = store.expenses[0]
    ref = str(expense_id)[:8]
    agent.handle(tenant, m(2, f"/valider {ref}", chat=REFERENT))
    agent.handle(tenant, m(3, f"/rejeter {ref}", chat=REFERENT))
    assert e.status == "valide" and "déjà validé" in tg.texts(REFERENT)[-1]


def test_plaque_differente_et_anomalie_donnent_une_reference(world):
    store, tenant, *_ = world
    agent, tg = agent_for(store, FakeReader(plate_seen="0000 AA 01", amount_fcfa=50_000))
    agent.handle(tenant, m(1, photo="p1"))
    alert = tg.texts(REFERENT)[-1]
    assert "au nom de 0000 AA 01" in alert and "Prix au litre" in alert and "/valider" in alert


def test_avance_enregistree_meme_si_le_chauffeur_n_est_pas_joignable(world):
    store, tenant, *_ = world
    agent, tg = agent_for(store)
    real = tg.send_message

    def flaky(chat_id, text):
        if chat_id == DRIVER:
            raise httpx.ConnectError("Telegram hors ligne")
        return real(chat_id, text)
    tg.send_message = flaky
    agent.handle(tenant, m(1, "/avance BRUNO 20000", chat=REFERENT))
    assert len(store.advances(tenant.id)) == 1
    assert "ne la ressaisissez pas" in tg.texts(REFERENT)[-1]


def test_regles_saisies_en_texte_et_fuseau_invalide():
    rules = Rules.from_settings({"rules": {"tank_tolerance_ratio": "0.10", "advance_justify_days": "5",
                                           "sensor_gap_min_l": "beaucoup"}})
    assert rules.tank_tolerance_ratio == 0.10 and rules.advance_justify_days == 5
    assert rules.sensor_gap_min_l == Rules().sensor_gap_min_l
    from falcon_fleet.models import Tenant
    assert str(Tenant("x", "x", "x", timezone="Abidjan/Inconnu").tz) == "Africa/Abidjan"


def test_relance_non_marquee_sans_destinataire(world):
    store, tenant, vehicle, driver = world
    tenant.settings["referent_telegram_chat_ids"] = []
    driver.telegram_chat_id = None
    store.add_advance(tenant.id, driver.id, 10_000, date(2026, 11, 20), "especes", None)
    tg = FakeTelegram()
    assert run_daily_alerts(store, {"falcon": tg}, date(2026, 11, 30)) == []
    tenant.settings["referent_telegram_chat_ids"] = [REFERENT]
    assert [a.kind for a in run_daily_alerts(store, {"falcon": tg}, date(2026, 11, 30))] == ["avance"]


def test_bilan_retente_le_lendemain_si_wialon_tombe_le_lundi(world):
    store, tenant, vehicle, driver = world

    class Down:
        def samples(self, *a):
            raise httpx.ConnectError("hors ligne")
    tg = FakeTelegram()
    assert run_daily_alerts(store, {"falcon": tg}, date(2026, 11, 30), telemetry={"falcon": Down()}) == []
    ok = FakeTelemetry([])
    run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1), telemetry={"falcon": ok})
    assert len(ok.calls) == 1 and ok.calls[0][2] == datetime(2026, 11, 30, tzinfo=UTC)
    run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 2), telemetry={"falcon": ok})
    assert len(ok.calls) == 1  # bilan de la semaine fait une seule fois


def test_mode_mixte_sans_capteur_de_contact_le_signale():
    u = Usage(1000, None, None, None, None)
    r = check_consumption(u, 100, mode="km_heure", l_100km=8, l_h=1.2, rules=R)
    assert r and r.basis == "1 000 km, ralenti non mesuré"


def test_un_referent_sans_compte_chauffeur_est_reconnu(world):
    store, tenant, *_ = world
    agent, tg = agent_for(store)
    agent.handle(tenant, m(1, "bonjour", chat=REFERENT))
    reply = tg.texts(REFERENT)[-1]
    assert "référent flotte" in reply and "Donner une avance" in reply and "ne vous reconnais pas" not in reply
