"""Contrôles des relevés du tableau de bord : photo ancienne ou renvoyée, plein contrôlé par la jauge,
consommation entre deux relevés, sonde Wialon, niveau bas."""

from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone

from falcon_fleet.controls import Sample
from falcon_fleet.models import Expense
from falcon_fleet.releves import clock_gap_minutes, consumption_gap, fill_gap, gps_gap, sensor_gap
from falcon_fleet.rules import Rules

from test_agent import DRIVER_CHAT, REFERENT, FakeReader, activated, msg, world  # noqa: F401

T0 = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)   # Abidjan = UTC
R = Rules()


def at(m, when, photo=None):
    return replace(msg(m, photo=photo or f"f{m}"), sent_at=when)


def reader(**kw):
    return FakeReader(kind="tableau_de_bord", amount_fcfa=None, liters=None, **kw)


def reading(store, tenant, vehicle, when, km, pct):
    store.add_dashboard_reading(tenant.id, {"vehicle_id": vehicle.id, "driver_id": None, "read_at": when,
                                            "odometer_km": km, "fuel_level_pct": pct, "warning_lights": [],
                                            "file_key": None, "recorded": True})


def test_fonctions_de_controle():
    assert clock_gap_minutes(time(23, 55), datetime(2026, 12, 3, 0, 5)) == 10
    assert clock_gap_minutes(None, T0) is None
    assert gps_gap(1010, 1000, 300, T0, R).code == "photo_ancienne"
    assert gps_gap(1290, 1000, 300, T0, R) is None                     # 10 km d'écart : toléré
    assert fill_gap(20, 40, 50, 40, R).code == "jauge"                  # 10 L ajoutés, 40 L facturés
    assert fill_gap(20, 95, 50, 40, R) is None                          # 37 L ajoutés : cohérent
    assert fill_gap(20, 40, None, 40, R) is None                        # capacité inconnue : pas de contrôle
    per_100, a = consumption_gap(km=200, before_pct=80, after_pct=20, purchased_l=0, capacity_l=50,
                                 reference_l_100km=7, rules=R)
    assert per_100 == 15 and a.code == "consommation_jauge"
    assert consumption_gap(km=200, before_pct=80, after_pct=60, purchased_l=0, capacity_l=50,
                           reference_l_100km=7, rules=R)[1] is None
    assert sensor_gap(50, 10, 50, R).code == "sonde_jauge" and sensor_gap(50, 24, 50, R) is None


def test_photo_deja_envoyee_n_est_pas_retenue(world):
    store, tenant, vehicle, _ = world
    agent, tg = activated(world, reader(odometer_km=168_400.0))
    agent.handle(tenant, at(1, T0, "f1"))
    agent.handle(tenant, at(2, T0 + timedelta(days=1), "f1"))           # même photo, renvoyée le lendemain
    assert [r["recorded"] for r in store.readings] == [True, False]
    assert "photo déjà envoyée le 03/12/2026 à 08:00" in tg.texts(REFERENT)[-1]
    assert "transmets au référent" in tg.texts(DRIVER_CHAT)[-1]


class Gps:
    def __init__(self, km):
        self.km = km

    def samples(self, unit_id, start, end):
        return [Sample(at=start, mileage_km=5000.0, fuel_l=30.0), Sample(at=end, mileage_km=5000.0 + self.km, fuel_l=30.0)]


def test_photo_ancienne_detectee_par_le_gps(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id = 1001
    reading(store, tenant, vehicle, T0 - timedelta(days=1), 168_307, None)
    agent, tg = activated(world, reader(odometer_km=168_320.0))
    agent.telemetry = Gps(250)                                          # 250 km roulés, 13 km sur la photo
    agent.handle(tenant, at(1, T0))
    assert vehicle.odometer_km == 168_307 and store.readings[-1]["recorded"] is False
    assert "le GPS compte 250 km" in tg.texts(REFERENT)[-1]
    agent.telemetry = Gps(20)
    agent.handle(tenant, at(2, T0 + timedelta(hours=1)))                # autre photo, cohérente avec le GPS
    assert vehicle.odometer_km == 168_320


def test_sonde_et_heure_affichee_en_remarque(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id, vehicle.tank_capacity_l = 1001, 50
    agent, tg = activated(world, reader(odometer_km=168_400.0, fuel_level_pct=85, display_time=time(6, 0)))
    agent.telemetry = Gps(0)                                            # sonde : 30 L = 60 %
    agent.handle(tenant, at(1, T0))
    assert vehicle.odometer_km == 168_400                               # retenu
    alert = tg.texts(REFERENT)[-1]
    assert "affiche 06:00, photo envoyée à 08:00" in alert and "sonde Wialon à 60 %" in alert


def test_plein_controle_par_la_jauge(world):
    store, tenant, vehicle, driver = world
    vehicle.tank_capacity_l = 50
    reading(store, tenant, vehicle, T0, 168_307, 20)                    # photo avant le plein
    fill = store.add_expense(tenant.id, Expense(category="carburant", vehicle_id=vehicle.id, driver_id=driver.id,
                                                spent_on=date(2026, 12, 3), amount_fcfa=35_000, liters=40,
                                                receipt_time=time(8, 30)))
    agent, tg = activated(world, reader(odometer_km=168_310.0, fuel_level_pct=40))
    agent.handle(tenant, at(1, T0 + timedelta(hours=1)))                # photo après : +20 % = 10 L
    expense = next(e for _, eid, e in store.expenses if eid == fill)
    assert expense.status == "a_verifier" and expense.anomalies[0]["code"] == "jauge"
    alert = tg.texts(REFERENT)[-1]
    assert "40 L sur le reçu" in alert and "de 20 % à 40 %" in alert and "/rejeter" in alert


def test_plein_controle_quand_le_recu_arrive_en_dernier(world):
    store, tenant, vehicle, _ = world
    vehicle.tank_capacity_l = 50
    reading(store, tenant, vehicle, T0, 168_307, 20)
    reading(store, tenant, vehicle, T0 + timedelta(hours=1), 168_310, 40)
    agent, tg = activated(world, FakeReader(date=date(2026, 12, 3), receipt_time=time(8, 30), liters=40.0,
                                            amount_fcfa=34_000))
    agent.handle(tenant, msg(1, photo="r1"))
    [(_, _, e)] = store.expenses
    assert e.status == "a_verifier" and any(a["code"] == "jauge" for a in e.anomalies)


def test_consommation_entre_deux_releves_et_niveau_bas(world):
    store, tenant, vehicle, _ = world
    vehicle.tank_capacity_l, vehicle.fuel_reference_l_100km = 50, 7
    reading(store, tenant, vehicle, T0 - timedelta(days=1), 168_307, 80)
    agent, tg = activated(world, reader(odometer_km=168_507.0, fuel_level_pct=10))
    agent.handle(tenant, at(1, T0))                                     # 35 L pour 200 km, sans achat
    alert = tg.texts(REFERENT)[-1]
    assert "35 L disparus pour 200 km" in alert and "17.5 L/100 km" in alert and "niveau de carburant bas" in alert
    assert vehicle.odometer_km == 168_507                               # le relevé reste enregistré


class WialonCounter(Gps):
    """GPS plus compteur kilométrique Wialon lisible et modifiable."""

    def __init__(self, counter, km=0, fail=False):
        super().__init__(km)
        self.counter, self.fail, self.writes = counter, fail, []

    def mileage_counter(self, unit_id):
        return self.counter

    def set_mileage_counter(self, unit_id, km):
        if self.fail:
            raise RuntimeError("droits insuffisants")
        self.writes.append((unit_id, km))
        self.counter = km
        return km


def test_compteur_wialon_recale_sur_la_photo(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id = 1001
    agent, tg = activated(world, reader(odometer_km=168_476.0))
    agent.telemetry = wialon = WialonCounter(168_300)
    agent.handle(tenant, at(1, T0))
    assert wialon.writes == [(1001, 168_476.0)]
    r = store.readings[-1]
    assert r["wialon_status"] == "fait" and r["wialon_previous_km"] == 168_300
    assert not tg.texts(REFERENT)                                       # écart faible : pas de message


def test_compteur_wialon_ecart_important_a_valider(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id = 1001
    agent, tg = activated(world, reader(odometer_km=168_476.0))
    agent.telemetry = wialon = WialonCounter(166_000)
    agent.handle(tenant, at(1, T0))
    assert wialon.writes == [] and store.readings[-1]["wialon_status"] == "a_valider"
    assert "écart de 2 476 km avec Wialon (166 000 km)" in tg.texts(REFERENT)[-1]
    assert [r["id"] for r in store.wialon_readings(tenant.id, T0)] == [store.readings[-1]["id"]]


def test_compteur_wialon_ecart_negligeable_ou_refus(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id = 1001
    agent, tg = activated(world, reader(odometer_km=168_476.0))
    agent.telemetry = wialon = WialonCounter(168_475.5)
    agent.handle(tenant, at(1, T0))
    assert wialon.writes == [] and store.readings[-1].get("wialon_status") is None
    agent.telemetry = WialonCounter(168_300, fail=True)
    agent.handle(tenant, at(2, T0 + timedelta(hours=1)))
    assert store.readings[-1]["wialon_status"] == "erreur" and "Wialon a refusé" in tg.texts(REFERENT)[-1]


def test_compteur_wialon_pas_touche_si_releve_non_retenu_ou_desactive(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id = 1001
    reading(store, tenant, vehicle, T0 - timedelta(days=1), 168_307, None)
    agent, tg = activated(world, reader(odometer_km=168_320.0))
    agent.telemetry = wialon = WialonCounter(168_300, km=250)            # photo ancienne d'après le GPS
    agent.handle(tenant, at(1, T0))
    assert store.readings[-1]["recorded"] is False and wialon.writes == []
    tenant.settings["rules"] = {"wialon_odometer_sync": False}
    agent2, _ = activated(world, reader(odometer_km=168_476.0))
    agent2.telemetry = wialon = WialonCounter(168_300)
    agent2.handle(tenant, at(2, T0 + timedelta(hours=1)))
    assert wialon.writes == []


def answer(m, text, when=T0 + timedelta(minutes=5)):
    return replace(msg(m, text=text), sent_at=when)


def test_changement_de_vehicule_propose_puis_confirme_par_le_chauffeur(world):
    store, tenant, vehicle, driver = world
    gwm = store.add_vehicle(tenant, "AA-193 VB-01 · GREAT WALL", plate="AA-193 VB-01", odometer_km=23_400)
    agent, tg = activated(world, reader(odometer_km=23_476.0, plate_seen=None, fuel_level_pct=40))
    agent.handle(tenant, at(1, T0))
    assert "ne correspond pas à 4868 LL 01 · DOKKER (168 307 km), mais à AA-193 VB-01 · GREAT WALL (23 400 km)" \
        in tg.texts(DRIVER_CHAT)[-1]
    r = store.readings[-1]
    assert r["recorded"] is False and r["proposed_vehicle_id"] == gwm.id and r["change_status"] == "question"
    assert vehicle.odometer_km == 168_307 and gwm.odometer_km == 23_400 and not tg.texts(REFERENT)
    agent.handle(tenant, answer(2, "Oui"))
    assert r["change_status"] == "a_confirmer" and "va confirmer votre affectation à AA-193" in tg.texts(DRIVER_CHAT)[-1]
    assert "DOKKER → AA-193 VB-01 · GREAT WALL" in tg.texts(REFERENT)[-1]
    [c] = store.vehicle_changes(tenant.id)
    assert store.confirm_vehicle_change(tenant.id, c["id"])["proposed_label"] == gwm.label
    assert driver.vehicle_id == gwm.id and gwm.odometer_km == 23_476 and r["recorded"] and r["vehicle_id"] == gwm.id
    assert store.confirm_vehicle_change(tenant.id, c["id"]) is None              # déjà traité


def test_changement_de_vehicule_dementi_par_le_chauffeur(world):
    store, tenant, vehicle, _ = world
    store.add_vehicle(tenant, "GREAT WALL", plate="AA-193 VB-01", odometer_km=23_400)
    agent, tg = activated(world, reader(odometer_km=23_476.0, plate_seen=None))
    agent.handle(tenant, at(1, T0))
    agent.handle(tenant, answer(2, "non"))
    assert store.readings[-1]["change_status"] == "non" and "le chauffeur dit ne pas avoir changé" in tg.texts(REFERENT)[-1]
    agent.handle(tenant, answer(3, "oui", T0 + timedelta(minutes=6)))           # plus de question en attente
    assert store.readings[-1]["change_status"] == "non"


def test_saut_de_compteur_sans_autre_vehicule_correspondant(world):
    store, tenant, vehicle, _ = world
    vehicle.odometer_at = T0 - timedelta(days=1)
    agent, tg = activated(world, reader(odometer_km=190_000.0, plate_seen=None))
    agent.handle(tenant, at(1, T0))
    assert vehicle.odometer_km == 168_307 and store.readings[-1]["recorded"] is False
    assert "aucun véhicule du parc ne correspond" in tg.texts(REFERENT)[-1]
    agent.handle(tenant, at(2, T0 + timedelta(hours=1), "f2"))                  # 190 000 km reste refusé
    agent2, _ = activated(world, reader(odometer_km=168_700.0, plate_seen=None))
    agent2.handle(tenant, at(3, T0 + timedelta(hours=2)))                       # 393 km en un jour : normal
    assert vehicle.odometer_km == 168_700


def test_compteur_wialon_reconnait_le_vehicule(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id = 1001
    other = store.add_vehicle(tenant, "GREAT WALL", plate="AA-193 VB-01", odometer_km=None, wialon_unit_id=1002)

    class Counters(WialonCounter):
        def mileage_counter(self, unit_id):
            return {1001: 168_310.0, 1002: 23_450.0}[unit_id]

    agent, tg = activated(world, reader(odometer_km=23_476.0, plate_seen=None))
    agent.telemetry = Counters(0)
    agent.handle(tenant, at(1, T0))
    assert store.readings[-1]["proposed_vehicle_id"] == other.id and "(23 450 km)" in tg.texts(DRIVER_CHAT)[-1]


def test_compteur_bloque_alors_que_le_gps_roule(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id = 1001
    reading(store, tenant, vehicle, T0 - timedelta(days=2), 168_307, None)
    agent, tg = activated(world, reader(odometer_km=168_307.0, plate_seen=None))
    agent.telemetry = Gps(120)
    agent.handle(tenant, at(1, T0 - timedelta(days=1), "f1"))           # 2e photo figée : photo ancienne ?
    assert "le GPS compte 120 km" in tg.texts(REFERENT)[-1] and not store.incidents
    agent.handle(tenant, at(2, T0, "f2"))                                # 3e photo figée : compteur en panne
    [(_, _, incident)] = store.incidents
    assert incident.kind == "panne" and "bloqué à 168 307 km" in incident.description
    assert "probablement en panne" in tg.texts(REFERENT)[-1] and "semble bloqué" in tg.texts(DRIVER_CHAT)[-1]
    assert vehicle.odometer_km == 168_427 and vehicle.odometer_source == "gps"     # suivi au GPS
    agent.handle(tenant, at(3, T0 + timedelta(hours=2), "f3"))           # même panne : pas de nouvel incident
    assert len(store.incidents) == 1
    agent2, _ = activated(world, reader(odometer_km=168_350.0, plate_seen=None))
    agent2.telemetry = Gps(400)
    agent2.handle(tenant, at(4, T0 + timedelta(days=1), "f4"))           # compteur réparé : la photo reprend la main
    assert vehicle.odometer_km == 168_350 and vehicle.odometer_source == "photo"


def test_compteur_bloque_sans_gps_repere_par_les_pleins(world):
    store, tenant, vehicle, driver = world
    for d in (3, 2):
        reading(store, tenant, vehicle, T0 - timedelta(days=d), 168_307, None)
    store.add_expense(tenant.id, Expense(category="carburant", vehicle_id=vehicle.id, driver_id=driver.id,
                                         spent_on=date(2026, 12, 2), amount_fcfa=35_000, liters=40, receipt_time=time(9, 0)))
    agent, tg = activated(world, reader(odometer_km=168_307.0, plate_seen=None))
    agent.handle(tenant, at(1, T0))
    assert store.incidents and "pas de GPS" in tg.texts(REFERENT)[-1]
    assert vehicle.odometer_km == 168_307                                # rien à suivre sans GPS


def test_vehicule_a_l_arret_n_est_pas_un_compteur_bloque(world):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id = 1001
    for d in (2, 1):
        reading(store, tenant, vehicle, T0 - timedelta(days=d), 168_307, None)
    agent, tg = activated(world, reader(odometer_km=168_307.0, plate_seen=None))
    agent.telemetry = Gps(0)
    agent.handle(tenant, at(1, T0))
    assert not store.incidents and store.readings[-1]["recorded"]
