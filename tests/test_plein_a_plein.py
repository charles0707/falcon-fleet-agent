"""Suivi plein à plein : le plein complet sert de point de départ au calcul de consommation.

Kilométrage du plein repris de la photo du tableau de bord (ou de Wialon) quand le reçu ne le porte pas,
plein complet ou appoint (jauge pleine sur la photo, ou boutons du chauffeur), intervalle qui enjambe
deux mois, et reçu demandé quand la jauge monte sans reçu."""

from datetime import date, time, timedelta

from falcon_fleet.controls import Sample
from falcon_fleet.dashboard import consumption_by_driver, consumption_of, fill_intervals

from test_agent import DRIVER_CHAT, FakeReader, activated, world  # noqa: F401
from test_boutons_telegram import buttons_agent, press
from test_releves import T0, at, reader, reading


def fill(day, km, liters, full=None, driver="a"):
    return {"spent_on": date(2026, 12, day), "odometer_km": km, "liters": liters, "full_tank": full,
            "driver_id": driver}


def test_appoint_compte_dans_l_intervalle_jusqu_au_plein_complet_suivant():
    fills = [fill(1, 10_000, 60, True), fill(4, None, 20, False), fill(8, 10_800, 50, True)]
    assert consumption_of(fills) == (800, 70)
    # un appoint n'est jamais un départ ni une arrivée
    assert consumption_of([fill(1, 10_000, 60, True), fill(4, 10_300, 20, False)]) == (None, 0.0)


def test_plein_complet_sans_compteur_coupe_la_chaine():
    fills = [fill(1, 10_000, 60, True), fill(4, None, 55, True), fill(8, 10_800, 50, True)]
    assert consumption_of(fills) == (None, 0.0)


def test_le_plein_du_mois_precedent_sert_de_depart():
    before = [{**fill(1, 9_000, 60, True), "spent_on": date(2026, 11, 20)},
              {**fill(1, 9_500, 58, True), "spent_on": date(2026, 11, 28)}]
    december = [fill(5, 10_000, 62, True)]
    assert consumption_of(december) == (None, 0.0)          # seul, le plein de décembre ne mesure rien
    assert consumption_of(december, before) == (500, 62)     # 28/11 → 05/12 compté en décembre
    [(km, liters, closing)] = fill_intervals(december, before)
    assert closing is december[0]


def test_consommation_par_chauffeur_avec_appoint():
    fills = [fill(1, 10_000, 60, True, "a"), fill(3, None, 10, False, "b"), fill(5, 10_500, 40, True, "b")]
    [(name, km, liters, l100)] = consumption_by_driver(fills, {"a": "A", "b": "B"})
    assert (name, km, liters) == ("B", 500, 50)


def test_photo_apres_le_plein_donne_le_compteur_et_le_plein_complet(world):
    store, tenant, vehicle, driver = world
    vehicle.tank_capacity_l = 75
    agent, tg = activated(world, FakeReader(date=date(2026, 12, 3), receipt_time=time(7, 55)))   # sans km
    agent.handle(tenant, at(1, T0))
    [(_, eid, e)] = store.expenses
    assert e.odometer_km is None and e.full_tank is None
    agent.reader = reader(odometer_km=168_450.0, fuel_level_pct=100.0)
    agent.handle(tenant, at(2, T0 + timedelta(minutes=10)))
    assert e.odometer_km == 168_450 and e.full_tank is True
    assert "point de départ du suivi de consommation" in tg.texts(DRIVER_CHAT)[-1]


def test_recu_envoye_apres_les_photos(world):
    store, tenant, vehicle, driver = world
    vehicle.tank_capacity_l = 75
    reading(store, tenant, vehicle, T0 - timedelta(minutes=20), 168_440, 20)
    reading(store, tenant, vehicle, T0 + timedelta(minutes=5), 168_441, 95)
    agent, tg = activated(world, FakeReader())
    agent.handle(tenant, at(1, T0 + timedelta(minutes=8)))
    [(_, _, e)] = store.expenses
    assert e.odometer_km == 168_441 and e.full_tank is True
    assert "Plein complet du 4868 LL 01 · DOKKER enregistré à 168 441 km" in tg.texts(DRIVER_CHAT)[-1]


def test_chauffeur_repond_plein_complet_ou_appoint_par_bouton(world):
    store, tenant, vehicle, driver = world
    agent, tg = buttons_agent(world, FakeReader(odometer_km=168_500.0))
    agent.handle(tenant, at(1, T0))
    [(chat, text, buttons, _)] = [a for a in tg.alerts if a[0] == DRIVER_CHAT]
    assert text == "Avez-vous fait le plein complet du réservoir ?"
    assert [label for label, _ in buttons] == ["⛽ Plein complet", "Appoint seulement"]
    [(_, _, e)] = store.expenses
    agent.handle_callback(tenant, press(buttons[1][1], chat=DRIVER_CHAT))
    assert e.full_tank is False and "appoint" in tg.answers[-1]
    agent.handle_callback(tenant, press(buttons[0][1], chat=DRIVER_CHAT))
    assert e.full_tank is True and "168 500 km" in tg.answers[-1]


def test_bouton_d_un_autre_chauffeur_refuse(world):
    store, tenant, vehicle, driver = world
    other = store.add_driver(tenant, "AUTRE", vehicle_id=vehicle.id, link_code="zzz999")
    other.telegram_user_id = other.telegram_chat_id = 77
    agent, tg = buttons_agent(world, FakeReader(odometer_km=168_500.0))
    agent.handle(tenant, at(1, T0))
    [(_, _, buttons, _)] = [a for a in tg.alerts if a[0] == DRIVER_CHAT]
    agent.handle_callback(tenant, press(buttons[0][1], chat=77))
    [(_, _, e)] = store.expenses
    assert e.full_tank is None and "pas adressée" in tg.answers[-1]


class Odometer:
    def samples(self, unit_id, start, end):
        return [Sample(at=start, mileage_km=121_530.0), Sample(at=end, mileage_km=121_541.0)]


def test_compteur_wialon_quand_aucune_photo(world):
    store, tenant, vehicle, driver = world
    vehicle.wialon_unit_id = 601372516
    agent, tg = activated(world, FakeReader())
    agent.telemetry = Odometer()
    agent.handle(tenant, at(1, T0))
    [(_, _, e)] = store.expenses
    assert e.odometer_km in (121_530, 121_541)


def test_jauge_qui_monte_sans_recu_demande_le_recu(world):
    store, tenant, vehicle, driver = world
    vehicle.tank_capacity_l = 75
    reading(store, tenant, vehicle, T0 - timedelta(days=1), 168_300, 25)
    agent, tg = activated(world, reader(odometer_km=168_450.0, fuel_level_pct=100.0))
    agent.handle(tenant, at(1, T0))
    assert "envoyez la photo du reçu de carburant" in tg.texts(DRIVER_CHAT)[-1]
    assert "de 25 % à 100 %" in tg.texts(DRIVER_CHAT)[-1]
