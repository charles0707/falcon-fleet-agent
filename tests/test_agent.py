import re
from datetime import date, datetime, timezone

import pytest

from falcon_fleet.agent import Agent
from falcon_fleet.extraction import Extraction
from falcon_fleet.jobs import run_daily_alerts
from falcon_fleet.models import MaintenancePlan, estimated_liters
from falcon_fleet.store import MemoryStore
from falcon_fleet.telegram import IncomingMessage


class FakeTelegram:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))
        return {}

    def download_file(self, file_id):
        return b"img-" + file_id.encode(), "photos/file_1.jpg"

    def texts(self, chat_id):
        return [t for c, t in self.sent if c == chat_id]


class FakeReader:
    def __init__(self, **fields):
        base = dict(kind="recu_carburant", confidence=0.95, summary="Plein", date=date(2026, 11, 28),
                    amount_fcfa=25000, liters=32.5, plate_seen="4868 LL 01")
        base.update(fields)
        self.result = Extraction(**base)

    def extract(self, image, media_type, context=""):
        return self.result


class FakeFiles:
    def save(self, tenant_slug, content, media_type):
        return f"{tenant_slug}/piece.jpg"


REFERENT = 900
DRIVER_CHAT = 42


@pytest.fixture
def world():
    store = MemoryStore()
    tenant = store.add_tenant("falcon", "FALCON", {"referent_telegram_chat_ids": [REFERENT],
                                                   "direction_telegram_chat_ids": [901]})
    vehicle = store.add_vehicle(tenant, "4868 LL 01 · DOKKER", plate="4868 LL 01", odometer_km=168_307)
    driver = store.add_driver(tenant, "KOUAKOU BRUNO", vehicle_id=vehicle.id, link_code="abc123")
    return store, tenant, vehicle, driver


def msg(message_id=1, text=None, photo=None, user=DRIVER_CHAT):
    return IncomingMessage(update_id=message_id, message_id=message_id, chat_id=user, user_id=user,
                           first_name="Bruno", username=None, sent_at=datetime(2026, 11, 30, tzinfo=timezone.utc),
                           text=text, photo_file_id=photo, document_file_id=None, document_mime=None)


def make_agent(store, reader=None):
    tg = FakeTelegram()
    return Agent(store=store, messenger=tg, reader=reader or FakeReader(), files=FakeFiles()), tg


def test_unknown_driver_is_asked_to_activate(world):
    store, tenant, *_ = world
    agent, tg = make_agent(store)
    agent.handle(tenant, msg(text="bonjour"))
    assert "lien d'activation" in tg.texts(DRIVER_CHAT)[0]


def test_activation_links_driver_once(world):
    store, tenant, vehicle, driver = world
    agent, tg = make_agent(store)
    agent.handle(tenant, msg(1, text="/start abc123"))
    assert driver.telegram_user_id == DRIVER_CHAT and driver.link_code is None
    assert "Bienvenue KOUAKOU BRUNO" in tg.texts(DRIVER_CHAT)[0]
    assert "activé l'assistant" in tg.texts(REFERENT)[0]
    agent.handle(tenant, msg(2, text="/start abc123"))
    assert "déjà inscrit" in tg.texts(DRIVER_CHAT)[-1]


def test_wrong_code_is_rejected(world):
    store, tenant, *_ = world
    agent, tg = make_agent(store)
    agent.handle(tenant, msg(text="/start mauvais"))
    assert "pas valable" in tg.texts(DRIVER_CHAT)[0]


def test_lien_dalertes_dun_utilisateur_de_lespace(world):
    """Un référent ouvre le lien créé dans l'espace client : plus d'identifiant Telegram à recopier."""
    store, tenant, *_ = world
    store.contact_codes[(tenant.id, "acode1")] = {"full_name": "Awa Koné", "role": "gestion"}
    agent, tg = make_agent(store)
    agent.handle(tenant, msg(1, text="/start acode1", user=555))
    assert 555 in tenant.referent_chat_ids
    assert "Bonjour Awa Koné" in tg.texts(555)[0] and "Donner une avance" in tg.texts(555)[0]
    agent.handle(tenant, msg(2, text="/start acode1", user=556))  # lien à usage unique
    assert "pas valable" in tg.texts(556)[0]


def activated(world, reader=None):
    store, tenant, vehicle, driver = world
    driver.telegram_user_id = driver.telegram_chat_id = DRIVER_CHAT
    return make_agent(store, reader)


def test_clear_fuel_receipt_is_recorded_and_confirmed(world):
    store, tenant, vehicle, driver = world
    agent, tg = activated(world)
    agent.handle(tenant, msg(photo="f1"))
    [(tid, _, expense)] = store.expenses
    assert tid == tenant.id and expense.status == "enregistre" and expense.vehicle_id == vehicle.id
    assert expense.amount_fcfa == 25000 and expense.receipt_file_key == "falcon/piece.jpg"
    reply = tg.texts(DRIVER_CHAT)[0]
    assert "25 000 FCFA" in reply and "32,5 L" in reply and "28/11/2026" in reply


def test_doubtful_receipt_asks_for_better_photo(world):
    store, tenant, *_ = world
    agent, tg = activated(world, FakeReader(confidence=0.6, liters=None, unreadable_fields=["liters"]))
    agent.handle(tenant, msg(photo="f1"))
    assert store.expenses[0][2].status == "a_verifier"
    assert "les litres" in tg.texts(DRIVER_CHAT)[0]
    assert "lecture incertaine" in tg.texts(REFERENT)[0]


def test_recu_complet_mais_incertain_part_au_referent(world):
    # Reçu manuscrit bien lu mais sous le seuil de confiance : on ne redemande pas une photo
    # qui ne sera pas meilleure, le référent tranche.
    store, tenant, *_ = world
    agent, tg = activated(world, FakeReader(confidence=0.8))
    agent.handle(tenant, msg(photo="f1"))
    assert store.expenses[0][2].status == "a_verifier"
    assert "transmis au référent" in tg.texts(DRIVER_CHAT)[0]
    assert "plus nette" not in tg.texts(DRIVER_CHAT)[0]
    referent = tg.texts(REFERENT)[0]
    assert "confiance 80 %" in referent and "/valider" in referent


def test_receipt_for_another_vehicle_goes_to_referent(world):
    store, tenant, *_ = world
    agent, tg = activated(world, FakeReader(plate_seen="AA-193 VB-01"))
    agent.handle(tenant, msg(photo="f1"))
    assert store.expenses[0][2].status == "a_verifier"
    assert "AA-193 VB-01" in tg.texts(REFERENT)[0]


def test_dashboard_updates_odometer_and_flags_warning_lights(world):
    store, tenant, vehicle, _ = world
    agent, tg = activated(world, FakeReader(kind="tableau_de_bord", odometer_km=170_264.0,
                                            warning_lights=["huile moteur"], amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    assert vehicle.odometer_km == 170_264.0
    assert store.incidents[0][2].kind == "panne"
    assert "170 264 km" in tg.texts(DRIVER_CHAT)[0] and "huile moteur" in tg.texts(REFERENT)[0]
    [r] = store.readings
    assert r["recorded"] and r["odometer_km"] == 170_264.0 and r["fuel_level_pct"] is None


def test_voyants_moteur_a_l_arret_ne_sont_pas_signales(world):
    # Contact mis, moteur à l'arrêt : test des ampoules, pas de panne.
    store, tenant, vehicle, _ = world
    agent, tg = activated(world, FakeReader(kind="tableau_de_bord", odometer_km=170_264.0, engine_running=False,
                                            warning_lights=["huile moteur", "batterie"], amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    assert vehicle.odometer_km == 170_264.0 and not store.incidents
    reply = tg.texts(DRIVER_CHAT)[0]
    assert "Voyants allumés au contact : huile moteur, batterie" in reply and not tg.texts(REFERENT)


def test_beaucoup_de_voyants_sans_compte_tours_lisible_est_le_test_des_ampoules(world):
    store, tenant, *_ = world
    lights = ["huile", "batterie", "ABS", "airbag", "moteur", "frein à main"]
    agent, tg = activated(world, FakeReader(kind="tableau_de_bord", odometer_km=170_264.0, warning_lights=lights,
                                            amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    assert not store.incidents and not tg.texts(REFERENT)


def test_voyant_moteur_en_marche_reste_signale(world):
    store, tenant, *_ = world
    agent, tg = activated(world, FakeReader(kind="tableau_de_bord", odometer_km=170_264.0, engine_running=True,
                                            warning_lights=["huile moteur"], amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    assert store.incidents[0][2].kind == "panne" and "huile moteur" in tg.texts(REFERENT)[0]


def test_releve_du_niveau_de_carburant_et_de_la_date(world):
    store, tenant, vehicle, _ = world
    vehicle.tank_capacity_l = 50
    agent, tg = activated(world, FakeReader(kind="tableau_de_bord", odometer_km=170_264.0, fuel_level_pct=25,
                                            amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    reply = tg.texts(DRIVER_CHAT)[0]
    assert "carburant 25 % (environ 12 L sur 50 L)" in reply and re.search(r"Relevé du \d\d/\d\d/\d{4} à \d\d:\d\d", reply)
    [r] = store.readings
    assert r["fuel_level_pct"] == 25 and r["vehicle_id"] == vehicle.id and r["file_key"] is None and r["recorded"]


def test_niveau_de_carburant_lu_dans_la_reponse_du_modele():
    ex = Extraction.from_json({"kind": "tableau_de_bord", "confidence": 0.9, "summary": "", "fuel_level_pct": 137})
    assert ex.fuel_level_pct == 100


def test_moteur_en_marche_lu_dans_la_reponse_du_modele():
    base = {"kind": "tableau_de_bord", "confidence": 0.9, "summary": ""}
    assert Extraction.from_json({**base, "engine_running": False}).engine_running is False
    assert Extraction.from_json({**base, "engine_running": "oui"}).engine_running is None
    assert estimated_liters(25, 60) == 15 and estimated_liters(25, None) is None and estimated_liters(None, 60) is None
    assert Extraction.from_json({"kind": "tableau_de_bord", "confidence": 0.9, "summary": "",
                                 "fuel_level_pct": "n/a"}).fuel_level_pct is None


def test_new_document_replaces_previous_one(world):
    store, tenant, vehicle, _ = world
    store.add_document(tenant.id, vehicle.id, doc_type="assurance", number="A1",
                       expires_on=date(2026, 12, 10), file_key=None)
    agent, tg = activated(world, FakeReader(kind="document_vehicule", doc_type="assurance",
                                            expires_on=date(2027, 12, 9), amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    [current] = store.current_documents(tenant.id)
    assert current.expires_on == date(2027, 12, 9)
    assert "09/12/2027" in tg.texts(DRIVER_CHAT)[0]


def test_document_incertain_est_enregistre_et_verifie(world):
    store, tenant, *_ = world
    agent, tg = activated(world, FakeReader(kind="document_vehicule", doc_type="visite_technique", confidence=0.7,
                                            expires_on=date(2027, 5, 3), amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    [current] = store.current_documents(tenant.id)
    assert current.doc_type == "visite_technique" and current.expires_on == date(2027, 5, 3)
    assert "Le référent va vérifier" in tg.texts(DRIVER_CHAT)[0]
    assert "confiance 70 %" in tg.texts(REFERENT)[0]


def test_carte_de_stationnement_est_suivie(world):
    store, tenant, *_ = world
    agent, tg = activated(world, FakeReader(kind="document_vehicule", doc_type="carte_stationnement",
                                            expires_on=date(2027, 1, 31), amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    agent.handle(tenant, msg(2, text="/echeances"), today=date(2026, 12, 2))
    assert "Carte de stationnement enregistrée" in tg.texts(DRIVER_CHAT)[0]
    assert "Carte de stationnement : 31/01/2027" in tg.texts(DRIVER_CHAT)[-1]


def test_carte_grise_sans_echeance_est_enregistree(world):
    store, tenant, *_ = world
    agent, tg = activated(world, FakeReader(kind="document_vehicule", doc_type="carte_grise",
                                            amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    [current] = store.current_documents(tenant.id)
    assert current.doc_type == "carte_grise" and current.expires_on is None
    assert "sans date d'échéance" in tg.texts(DRIVER_CHAT)[0]


def test_document_sans_date_lisible_est_redemande(world):
    store, tenant, *_ = world
    agent, tg = activated(world, FakeReader(kind="document_vehicule", doc_type="assurance",
                                            amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    assert store.current_documents(tenant.id) == []
    assert "date d'échéance" in tg.texts(DRIVER_CHAT)[0] and "illisible" in tg.texts(REFERENT)[0]


def test_incident_keyword_opens_incident(world):
    store, tenant, *_ = world
    agent, tg = activated(world)
    agent.handle(tenant, msg(text="Panne de batterie à Yopougon"))
    assert store.incidents[0][2].kind == "panne"
    assert tg.texts(REFERENT)[0].startswith("🚨 Panne signalée par KOUAKOU BRUNO")


def test_duplicate_update_is_processed_once(world):
    store, tenant, *_ = world
    agent, tg = activated(world)
    agent.handle(tenant, msg(5, photo="f1"))
    agent.handle(tenant, msg(5, photo="f1"))
    assert len(store.expenses) == 1


def test_tenants_are_isolated(world):
    store, tenant, vehicle, driver = world
    other = store.add_tenant("autre-client", "Autre")
    agent, tg = activated(world)
    agent.handle(other, msg(text="bonjour"))  # même compte Telegram, autre client
    assert "lien d'activation" in tg.texts(DRIVER_CHAT)[0]
    assert store.current_documents(other.id) == []


def test_daily_alerts_escalate_and_are_not_repeated(world):
    store, tenant, vehicle, driver = world
    driver.telegram_chat_id = DRIVER_CHAT
    store.add_document(tenant.id, vehicle.id, doc_type="visite_technique", number=None,
                       expires_on=date(2026, 12, 6), file_key=None)
    tg = FakeTelegram()
    report = run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1))
    assert [(a.kind, a.stage) for a in report] == [("document", "J-7")]
    assert {c for c, _ in tg.sent} == {REFERENT, 901, DRIVER_CHAT}
    assert run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1)) == []


def test_maintenance_alert_goes_to_referent_only(world):
    store, tenant, vehicle, _ = world
    store.plans.append((tenant.id, MaintenancePlan(
        id=vehicle.id, vehicle_id=vehicle.id, vehicle_label=vehicle.label, category="VL",
        operation="Vidange", interval_km=10_000, interval_months=6, last_done_km=159_000,
        last_done_on=date(2026, 10, 1), current_km=168_307)))
    tg = FakeTelegram()
    report = run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1))
    assert [(a.kind, a.stage) for a in report] == [("maintenance", "a_planifier:159000|2026-10-01")]
    assert [c for c, _ in tg.sent] == [REFERENT]
    assert "Vidange à planifier (693 km restants" in tg.sent[0][1]


def _plan(store, tenant, vehicle, **kw):
    base = dict(id=vehicle.id, vehicle_id=vehicle.id, vehicle_label=vehicle.label, category="VL",
                operation="Vidange", interval_km=10_000, interval_months=6, last_done_km=159_000,
                last_done_on=date(2026, 10, 1), current_km=168_307)
    base.update(kw)
    store.plans.append((tenant.id, MaintenancePlan(**base)))
    return store.plans[-1][1]


def test_echeances_montre_documents_et_entretiens(world):
    store, tenant, vehicle, _ = world
    agent, tg = activated(world)
    agent.handle(tenant, msg(2, text="/echeances"), today=date(2026, 12, 1))
    assert "Aucune échéance" in tg.texts(DRIVER_CHAT)[-1]
    _plan(store, tenant, vehicle)
    store.add_document(tenant.id, vehicle.id, doc_type="assurance", number=None,
                       expires_on=date(2027, 6, 30), file_key=None)
    agent.handle(tenant, msg(3, text="/echeances"), today=date(2026, 12, 1))
    reply = tg.texts(DRIVER_CHAT)[-1]
    assert "Assurance : 30/06/2027" in reply
    assert "Vidange : à 169 000 km (dans 693 km) ou le 01/04/2027 (À PLANIFIER)" in reply


def test_new_maintenance_cycle_alerts_again(world):
    store, tenant, vehicle, _ = world
    plan = _plan(store, tenant, vehicle)
    tg = FakeTelegram()
    assert len(run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1))) == 1
    assert run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 2)) == []
    # Vidange faite puis nouveau cycle arrivant à échéance : nouvelle alerte.
    plan.last_done_km, plan.last_done_on, plan.current_km = 168_500, date(2026, 12, 3), 177_900
    assert len(run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 10))) == 1


def test_overdue_reminders_follow_configured_cadence(world):
    store, tenant, vehicle, _ = world
    _plan(store, tenant, vehicle, current_km=170_000)  # 1 000 km de dépassement
    tg = FakeTelegram()
    sent_on = [d for d in range(1, 12)
               if run_daily_alerts(store, {"falcon": tg}, date(2026, 12, d))]
    # Mardi 1er, puis tous les 2 jours ouvrés, jamais le week-end (5-6 décembre).
    assert sent_on == [1, 3, 7, 9, 11]


def test_alert_without_recipient_is_kept_for_later(world):
    store, tenant, vehicle, _ = world
    tenant.settings["referent_telegram_chat_ids"] = []
    tenant.settings["direction_telegram_chat_ids"] = []
    store.add_document(tenant.id, vehicle.id, doc_type="assurance", number=None,
                       expires_on=date(2026, 12, 25), file_key=None)
    tg = FakeTelegram()
    assert run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1)) == []
    tenant.settings["referent_telegram_chat_ids"] = [REFERENT]
    assert len(run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1))) == 1


def test_failing_alert_does_not_block_others(world):
    store, tenant, vehicle, _ = world
    store.add_document(tenant.id, vehicle.id, doc_type="assurance", number=None,
                       expires_on=date(2026, 12, 25), file_key=None)
    other = store.add_tenant("autre", "Autre", {"referent_telegram_chat_ids": [77]})
    v2 = store.add_vehicle(other, "VL 2", plate="X")
    store.add_document(other.id, v2.id, doc_type="assurance", number=None,
                       expires_on=date(2026, 12, 25), file_key=None)

    class Broken:
        def send_message(self, chat_id, text):
            raise RuntimeError("Telegram indisponible")

    tg = FakeTelegram()
    report = run_daily_alerts(store, {"falcon": Broken(), "autre": tg}, date(2026, 12, 1))
    assert [a.tenant for a in report] == ["autre"]


def test_dashboard_lower_odometer_is_not_recorded(world):
    store, tenant, vehicle, _ = world
    agent, tg = activated(world, FakeReader(kind="tableau_de_bord", odometer_km=150_000.0,
                                            amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    assert vehicle.odometer_km == 168_307
    assert "inférieur au dernier connu" in tg.texts(REFERENT)[0]
    assert store.readings[0]["recorded"] is False          # gardé pour l'historique, non retenu


def test_document_for_another_vehicle_is_not_recorded(world):
    store, tenant, vehicle, _ = world
    agent, tg = activated(world, FakeReader(kind="document_vehicule", doc_type="assurance", plate_seen="AA-193 VB-01",
                                            expires_on=date(2027, 12, 9), amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    assert store.current_documents(tenant.id) == []
    assert "AA-193 VB-01" in tg.texts(REFERENT)[0]


def test_older_document_does_not_replace_newer(world):
    store, tenant, vehicle, _ = world
    store.add_document(tenant.id, vehicle.id, doc_type="assurance", number="A2",
                       expires_on=date(2027, 12, 9), file_key=None)
    agent, tg = activated(world, FakeReader(kind="document_vehicule", doc_type="assurance",
                                            expires_on=date(2026, 12, 10), amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    [current] = store.current_documents(tenant.id)
    assert current.expires_on == date(2027, 12, 9)
    assert "garde la plus récente" in tg.texts(DRIVER_CHAT)[0]


def test_processing_failure_asks_driver_to_resend(world):
    store, tenant, *_ = world

    class Exploding(FakeReader):
        def extract(self, image, media_type, context=""):
            raise RuntimeError("API indisponible")

    agent, tg = activated(world, Exploding())
    with pytest.raises(RuntimeError):
        agent.handle(tenant, msg(photo="f1"))
    assert "renvoyer dans quelques minutes" in tg.texts(DRIVER_CHAT)[0]


def test_incoming_message_is_attributed_to_driver(world):
    store, tenant, vehicle, driver = world
    agent, tg = activated(world)
    agent.handle(tenant, msg(text="/aide"))
    incoming = [m for m in store.messages if m["direction"] == "in"]
    assert incoming[0]["driver_id"] == driver.id


def test_consommation_claude_enregistree_et_quota_du_client(world):
    """Chaque lecture est comptée pour le client ; à 80 % puis 100 % du quota, les référents sont prévenus
    une seule fois, et le bot continue de lire au-delà."""
    from falcon_fleet.extraction import Usage
    store, tenant, *_ = world
    tenant.settings["ai_quota_readings"] = 5
    reader = FakeReader()
    reader.result.usage = Usage("claude-opus-5-5", 4000, 2000)
    agent, tg = activated(world, reader)
    for i in range(1, 8):
        agent.handle(tenant, msg(i, photo=f"f{i}"))
    assert len(store.ai_usage) == 7 and all(u["ok"] and u["purpose"] == "recu_carburant" for u in store.ai_usage)
    alerts = [t for t in tg.texts(REFERENT) if "quota" in t.lower()]
    assert len(alerts) == 2
    assert alerts[0].startswith("80 %") and "4 sur 5" in alerts[0]
    assert "atteint : 5 sur 5" in alerts[1] and "continue" in alerts[1]
    assert len([t for t in tg.texts(DRIVER_CHAT) if "Reçu" in t or "reçu" in t]) >= 7   # lectures non bloquées


def test_lecture_en_echec_comptee(world):
    from falcon_fleet.extraction import ExtractionRefused, Usage

    class Refusing:
        def extract(self, image, media_type, context=""):
            raise ExtractionRefused("Lecture refusée par le modèle", Usage("claude-opus-5-5", 3000, 100))
    store, tenant, *_ = world
    agent, tg = activated(world, Refusing())
    agent.handle(tenant, msg(photo="f1"))
    assert [u["ok"] for u in store.ai_usage] == [False]


def test_recu_classe_sur_le_vehicule_de_la_plaque_lue(world):
    """Véhicule partagé : le chauffeur fait le plein d'un autre véhicule du client, le reçu va sur celui-ci."""
    store, tenant, vehicle, driver = world
    other = store.add_vehicle(tenant, "5120 KM 01 · HILUX", plate="5120 KM 01", odometer_km=90_000)
    agent, tg = activated(world, FakeReader(plate_seen="5120-KM-01"))
    agent.handle(tenant, msg(photo="f1"))
    expense = store.expenses[0][2]
    assert expense.vehicle_id == other.id and expense.status == "enregistre"
    assert "HILUX" in tg.texts(DRIVER_CHAT)[0]
    assert any(a["action"] == "vehicule_par_plaque" and a["entity_id"] == other.id for a in store.audit_log)


def test_plaque_illisible_garde_le_vehicule_affecte(world):
    store, tenant, vehicle, _ = world
    store.add_vehicle(tenant, "5120 KM 01 · HILUX", plate="5120 KM 01")
    agent, tg = activated(world, FakeReader(plate_seen="51"))
    agent.handle(tenant, msg(photo="f1"))
    assert store.expenses[0][2].vehicle_id == vehicle.id


def test_jauge_non_lue_ne_bloque_pas_le_kilometrage(world):
    store, tenant, vehicle, _ = world
    agent, tg = activated(world, FakeReader(kind="tableau_de_bord", odometer_km=170_264.0, fuel_level_pct=None,
                                            unreadable_fields=["niveau de carburant"], amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    reply = tg.texts(DRIVER_CHAT)[0]
    assert vehicle.odometer_km == 170_264.0 and "170 264 km" in reply and "non lu" in reply


def test_releve_incertain_ne_redemande_pas_la_jauge(world):
    store, tenant, vehicle, _ = world
    agent, tg = activated(world, FakeReader(kind="tableau_de_bord", odometer_km=None, confidence=0.5,
                                            unreadable_fields=["odometer_km", "niveau de carburant"],
                                            amount_fcfa=None, liters=None))
    agent.handle(tenant, msg(photo="f1"))
    reply = tg.texts(DRIVER_CHAT)[0]
    assert "le kilométrage" in reply and "carburant" not in reply


def test_consigne_de_lecture_de_la_jauge():
    from falcon_fleet.extraction import SYSTEM
    assert "E et F" in SYSTEM and "compteur de vitesse" in SYSTEM and "confidence porte sur le kilométrage" in SYSTEM
    assert "bout fin" in SYSTEM and "graduation du milieu" in SYSTEM
