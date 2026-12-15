"""Récapitulatif des pleins pour les référents : chaque matin pour la veille, et bouton « Pleins du jour »."""

from dataclasses import replace
from datetime import date, datetime, time, timezone

from falcon_fleet.jobs import run_daily_alerts
from falcon_fleet.models import Expense

from test_agent import REFERENT, FakeTelegram, activated, msg, world  # noqa: F401


def _fill(store, tenant, vehicle, driver, day, liters, amount, at, status="enregistre", full=True):
    return store.add_expense(tenant.id, Expense(category="carburant", vehicle_id=vehicle.id, driver_id=driver.id,
                                                spent_on=day, amount_fcfa=amount, liters=liters, status=status,
                                                receipt_time=at, full_tank=full, station_brand="Afriq'Oil"))


def test_recap_des_pleins_de_la_veille_envoye_une_fois(world):
    store, tenant, vehicle, driver = world
    _fill(store, tenant, vehicle, driver, date(2026, 12, 14), 40, 34_000, time(8, 20))
    _fill(store, tenant, vehicle, driver, date(2026, 12, 14), 10, 8_500, time(16, 5), status="a_verifier", full=None)
    _fill(store, tenant, vehicle, driver, date(2026, 12, 14), 30, 25_000, time(9), status="rejete")
    _fill(store, tenant, vehicle, driver, date(2026, 12, 15), 35, 30_000, time(7))      # aujourd'hui : demain
    tg = FakeTelegram()
    run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 15))
    [recap] = [t for t in tg.texts(REFERENT) if t.startswith("⛽")]
    assert recap.startswith("⛽ Pleins d'hier (lundi 14/12) : 2 pleins, 50 L, 42 500 FCFA.")
    assert "4868 LL 01 · DOKKER · 40 L · 34 000 FCFA · 08:20 · KOUAKOU BRUNO · Afriq'Oil (plein complet)" in recap
    assert "16:05" in recap and "(⚠️ à vérifier)" in recap
    assert "1 reçu à vérifier" in recap and "25 000" not in recap
    run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 15))                         # pas de doublon
    assert len([t for t in tg.texts(REFERENT) if t.startswith("⛽")]) == 1


def test_long_recap_tient_dans_un_message(world):
    store, tenant, vehicle, driver = world
    for i in range(60):
        _fill(store, tenant, vehicle, driver, date(2026, 12, 14), 40, 34_000, time(6, i % 60))
    tg = FakeTelegram()
    run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 15))
    [recap] = [t for t in tg.texts(REFERENT) if t.startswith("⛽")]
    assert len(recap) < 4096 and "60 pleins" in recap and "… et 20 autres" in recap


def test_pas_de_recap_sans_plein(world):
    store, tenant, vehicle, driver = world
    tg = FakeTelegram()
    run_daily_alerts(store, {"falcon": tg}, date(2026, 12, 15))
    assert not [t for t in tg.texts(REFERENT) if t.startswith("⛽")]


def test_bouton_pleins_du_jour(world):
    store, tenant, vehicle, driver = world
    agent, tg = activated(world)
    now = datetime(2026, 12, 15, 11, 50, tzinfo=timezone.utc)
    agent.handle(tenant, replace(msg(text="⛽ Pleins du jour", user=REFERENT), sent_at=now))
    assert tg.texts(REFERENT)[-1] == "Aucun plein reçu aujourd'hui."
    _fill(store, tenant, vehicle, driver, date(2026, 12, 15), 40, 34_000, time(8, 20))
    agent.handle(tenant, replace(msg(2, text="⛽ Pleins du jour", user=REFERENT), sent_at=now))
    assert tg.texts(REFERENT)[-1].startswith("⛽ Pleins du jour (mardi 15/12) : 1 plein, 40 L, 34 000 FCFA.")
    assert "Tous les reçus sont en règle." in tg.texts(REFERENT)[-1]


def test_pleins_du_jour_en_base(pg):
    import psycopg
    from falcon_fleet.store import PostgresStore
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        tid = c.execute("""INSERT INTO tenants (slug, name) VALUES ('recap', 'Recap') ON CONFLICT (slug)
                           DO UPDATE SET name = 'Recap' RETURNING id""").fetchone()[0]
        vid = c.execute("INSERT INTO vehicles (tenant_id, label) VALUES (%s, 'DOKKER') RETURNING id",
                        (tid,)).fetchone()[0]
    store = PostgresStore(app_dsn)
    for at, status in ((time(16), "a_verifier"), (time(8, 20), "enregistre"), (time(9), "rejete")):
        store.add_expense(tid, Expense(category="carburant", vehicle_id=vid, driver_id=None,
                                       spent_on=date(2026, 12, 14), amount_fcfa=34_000, liters=40,
                                       status=status, receipt_time=at, full_tank=True, station_brand="Afriq'Oil"))
    rows = store.fuel_receipts_of_day(tid, date(2026, 12, 14))
    assert [e.receipt_time for _, e, _ in rows] == [time(8, 20), time(16)]
    assert rows[0][1].station_brand == "Afriq'Oil" and rows[0][1].full_tank is True and rows[0][2] == "DOKKER"
