"""Options anti-fraude carburant activées par client : photos de la jauge avant / après le plein
obligatoires, bilan mensuel de la consommation."""

from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone

from test_agent import DRIVER_CHAT, REFERENT, FakeReader, activated, msg, world  # noqa: F401

T0 = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)   # Abidjan = UTC


def at(m, when, photo=None):
    return replace(msg(m, photo=photo or f"f{m}"), sent_at=when)


def gauge_photo(store, tenant, vehicle, when, pct, km=168_400):
    store.add_dashboard_reading(tenant.id, {"vehicle_id": vehicle.id, "driver_id": None, "read_at": when,
                                            "odometer_km": km, "fuel_level_pct": pct, "warning_lights": [],
                                            "file_key": None, "recorded": True})


def receipt(**kw):
    return FakeReader(**{"date": date(2026, 12, 3), "receipt_time": time(8, 30), "liters": 20.0,
                         "amount_fcfa": 17_500, **kw})


def option(tenant):
    tenant.settings["rules"] = {"fuel_gauge_photos_required": True}


def test_option_desactivee_par_defaut(world):
    store, tenant, vehicle, _ = world
    agent, tg = activated(world, receipt())
    agent.handle(tenant, at(1, T0 + timedelta(hours=1)))
    assert store.expenses[-1][2].status == "enregistre"


def test_recu_sans_photo_avant_le_plein_n_est_pas_compte(world):
    store, tenant, vehicle, _ = world
    option(tenant)
    agent, tg = activated(world, receipt())
    agent.handle(tenant, at(1, T0 + timedelta(hours=1)))
    e = store.expenses[-1][2]
    assert e.status == "a_verifier" and e.anomalies[0]["code"] == "jauge_avant_manquante"
    assert "avant chaque plein" in tg.texts(DRIVER_CHAT)[-1] and "Photo de la jauge avant le plein" in tg.texts(REFERENT)[-1]


def test_recu_compte_a_la_reception_de_la_photo_d_apres(world):
    store, tenant, vehicle, _ = world
    option(tenant)
    vehicle.tank_capacity_l = 50
    gauge_photo(store, tenant, vehicle, T0, 20)                                    # avant le plein, 8 h
    agent, tg = activated(world, receipt())
    agent.handle(tenant, at(1, T0 + timedelta(minutes=35)))                        # reçu de 8 h 30
    e = store.expenses[-1][2]
    assert e.status == "a_verifier" and e.anomalies == [{"code": "jauge_apres_attendue", "seul": True,
                                                         "texte": "photo de la jauge après le plein pas encore reçue"}]
    assert "Envoyez maintenant la photo du tableau de bord après le plein" in tg.texts(DRIVER_CHAT)[-1]
    assert not tg.texts(REFERENT)
    after, _ = activated(world, FakeReader(kind="tableau_de_bord", amount_fcfa=None, liters=None,
                                           odometer_km=168_410.0, fuel_level_pct=60))
    after.handle(tenant, at(2, T0 + timedelta(minutes=45)))                        # +40 % = 20 L : cohérent
    assert e.status == "enregistre" and e.anomalies == []
    assert "Votre reçu de carburant est maintenant comptabilisé" in after.messenger.texts(DRIVER_CHAT)[-1]


def test_photo_d_apres_incoherente_garde_le_recu_a_verifier(world):
    store, tenant, vehicle, _ = world
    option(tenant)
    vehicle.tank_capacity_l = 50
    gauge_photo(store, tenant, vehicle, T0, 20)
    agent, _ = activated(world, receipt(liters=40.0, amount_fcfa=35_000))
    agent.handle(tenant, at(1, T0 + timedelta(minutes=35)))
    after, _ = activated(world, FakeReader(kind="tableau_de_bord", amount_fcfa=None, liters=None,
                                           odometer_km=168_410.0, fuel_level_pct=40))  # +20 % = 10 L pour 40 L
    after.handle(tenant, at(2, T0 + timedelta(minutes=45)))
    e = store.expenses[-1][2]
    assert e.status == "a_verifier" and [a["code"] for a in e.anomalies] == ["jauge"]


def test_recu_envoye_apres_les_deux_photos(world):
    store, tenant, vehicle, _ = world
    option(tenant)
    gauge_photo(store, tenant, vehicle, T0, 20)
    gauge_photo(store, tenant, vehicle, T0 + timedelta(minutes=40), 60)
    agent, _ = activated(world, receipt())
    agent.handle(tenant, at(1, T0 + timedelta(hours=1)))
    assert store.expenses[-1][2].status == "enregistre"


from falcon_fleet.bilan_conso import alert_text, review, vehicle_model  # noqa: E402
from falcon_fleet.jobs import run_daily_alerts  # noqa: E402
from falcon_fleet.models import Expense  # noqa: E402
from falcon_fleet.rules import Rules  # noqa: E402


def test_modele_deduit_du_libelle():
    assert vehicle_model("4868 LL 01 · DOKKER") == "DOKKER"
    assert vehicle_model("AA-193 VB-01/ RB 659578 / GREAT WALL..") == "GREAT WALL"
    assert vehicle_model("SUZUKI") == "SUZUKI" and vehicle_model("4868 LL 01") is None
    assert vehicle_model("4868 LL 01", "Dokker") == "DOKKER"


def test_bilan_compare_a_la_reference_et_au_modele():
    vehicles = [{"id": i, "label": f"V{i} · DOKKER", "model": None, "fuel_reference_l_100km": 8} for i in (1, 2, 3)]
    vehicles.append({"id": 4, "label": "SUZUKI", "model": None, "fuel_reference_l_100km": None})
    used = {1: (1000, 80), 2: (1000, 82), 3: (1000, 104), 4: (500, 40)}
    rows = {r.vehicle_id: r for r in review(vehicles, used, Rules())}
    assert rows[3].l_100km == 10.4 and round(rows[3].model_avg, 1) == 8.1 and rows[3].model_gap > 0.2
    assert len(rows[3].reasons) == 2 and not rows[1].reasons and rows[4].model_avg is None
    text = alert_text("novembre 2026", list(rows.values()))
    assert "1 véhicule consomme plus que la normale" in text and "au-dessus des autres DOKKER" in text
    assert alert_text("novembre 2026", [rows[1]]) is None


def fill(store, tenant, vehicle, day, km, liters):
    store.add_expense(tenant.id, Expense(category="carburant", vehicle_id=vehicle.id, driver_id=None,
                                         spent_on=day, amount_fcfa=liters * 875, liters=liters, odometer_km=km))


def test_bilan_mensuel_envoye_une_fois_si_l_option_est_active(world):
    store, tenant, vehicle, _ = world
    other = store.add_vehicle(tenant, "1234 AB 01 · DOKKER", odometer_km=50_000)
    for v, liters in ((vehicle, 60), (other, 40)):
        fill(store, tenant, v, date(2026, 11, 3), 10_000, 40)
        fill(store, tenant, v, date(2026, 11, 20), 10_500, liters)
    tg = activated(world)[1]
    assert run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1)) == [] and not tg.texts(REFERENT)
    tenant.settings["rules"] = {"monthly_consumption_review": True}
    report = run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 1))
    assert [a.ref for a in report] == ["bilan mensuel"]
    [text] = tg.texts(REFERENT)
    assert "Bilan carburant de novembre 2026" in text and "4868 LL 01 · DOKKER : 12,0 L/100 km" in text
    assert "50 % au-dessus des autres DOKKER" in text
    run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 2))
    assert len(tg.texts(REFERENT)) == 1                                           # une seule fois
