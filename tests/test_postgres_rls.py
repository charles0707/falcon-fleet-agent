"""Test d'intégration : cloisonnement des clients par PostgreSQL (Row Level Security).

Démarre une instance PostgreSQL jetable si les binaires sont présents (initdb, pg_ctl),
sinon le test est ignoré. Aucune donnée réelle n'est utilisée.
"""

from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path

import pytest

psycopg = pytest.importorskip("psycopg")

from falcon_fleet.files import PostgresFileStore  # noqa: E402
from falcon_fleet.migrate import apply_migrations  # noqa: E402
from falcon_fleet.models import Expense  # noqa: E402
from falcon_fleet.store import PostgresStore  # noqa: E402

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"


def _seed(admin_dsn):
    ids = {}
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        for slug in ("falcon", "autre-client"):
            c.execute("INSERT INTO tenants (slug, name) VALUES (%s, %s) ON CONFLICT (slug) DO NOTHING",
                      (slug, slug.title()))
            tid = c.execute("SELECT id FROM tenants WHERE slug = %s", (slug,)).fetchone()[0]
            vid = c.execute("INSERT INTO vehicles (tenant_id, label) VALUES (%s, %s) RETURNING id",
                            (tid, f"VL {slug}")).fetchone()[0]
            c.execute("INSERT INTO drivers (tenant_id, full_name, link_code) VALUES (%s, %s, 'CODE1')",
                      (tid, f"Chauffeur {slug}"))
            ids[slug] = (tid, vid)
    return ids


def test_rls_isole_les_clients(pg):
    admin_dsn, app_dsn = pg
    ids = _seed(admin_dsn)
    store = PostgresStore(app_dsn)
    falcon, autre = ids["falcon"], ids["autre-client"]

    # Un client ne voit pas les véhicules d'un autre, même en connaissant l'identifiant.
    assert store.get_vehicle(falcon[0], falcon[1]) is not None
    assert store.get_vehicle(falcon[0], autre[1]) is None

    # Le même code d'activation existe chez les deux clients : seul celui du client courant est lié.
    d = store.link_driver(falcon[0], "CODE1", user_id=111, chat_id=111)
    assert d is not None and d.full_name == "Chauffeur falcon"
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT telegram_user_id FROM drivers WHERE tenant_id = %s",
                         (autre[0],)).fetchone()[0] is None

    # Rattacher une dépense au véhicule d'un autre client est refusé par la base.
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        store.add_expense(falcon[0], Expense(category="carburant", vehicle_id=autre[1], driver_id=None,
                                             spent_on=date(2026, 11, 28), amount_fcfa=1000))
    # Sans client courant, aucune donnée métier n'est visible.
    with psycopg.connect(app_dsn) as c:
        assert c.execute("SELECT count(*) FROM vehicles").fetchone()[0] == 0


def test_rls_alertes_par_client(pg):
    admin_dsn, app_dsn = pg
    store = PostgresStore(app_dsn)
    with psycopg.connect(admin_dsn) as c:
        tid = c.execute("SELECT id FROM tenants WHERE slug = 'falcon'").fetchone()[0]
        other = c.execute("SELECT id FROM tenants WHERE slug = 'autre-client'").fetchone()[0]
    ref = uuid.uuid4()
    store.mark_alert_sent(tid, "document", ref, "J-30")
    assert store.alerts_sent(tid, "document", ref) == {"J-30"}
    assert store.alerts_sent(other, "document", ref) == set()


def test_pieces_stockees_par_client(pg):
    admin_dsn, app_dsn = pg
    files = PostgresFileStore(app_dsn)
    key = files.save("falcon", b"\xff\xd8photo", "image/jpeg")
    assert key.startswith("falcon/") and key.endswith((".jpg", ".jpeg"))
    with psycopg.connect(app_dsn) as c:  # sans client courant : rien de visible
        assert c.execute("SELECT count(*) FROM stored_files").fetchone()[0] == 0
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT content FROM stored_files WHERE key = %s", (key,)).fetchone()[0] == b"\xff\xd8photo"
    assert files.load("falcon", key) == (b"\xff\xd8photo", "image/jpeg")   # photo jointe aux alertes
    assert files.load("inconnu", key) is None
    assert files.load("autre-client", key) is None                     # cloisonné par client


def test_un_seul_document_en_vigueur(pg):
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn) as c:
        tid, vid = c.execute("SELECT tenant_id, id FROM vehicles WHERE label = 'VL falcon'").fetchone()
        c.execute("INSERT INTO vehicle_documents (tenant_id, vehicle_id, doc_type) VALUES (%s, %s, 'vignette')", (tid, vid))
    with pytest.raises(psycopg.errors.UniqueViolation), psycopg.connect(admin_dsn) as c:
        c.execute("INSERT INTO vehicle_documents (tenant_id, vehicle_id, doc_type) VALUES (%s, %s, 'vignette')", (tid, vid))


def test_carte_de_stationnement_acceptee(pg):
    admin_dsn, _ = pg
    with psycopg.connect(admin_dsn) as c:
        tid, vid = c.execute("SELECT tenant_id, id FROM vehicles WHERE label = 'VL falcon'").fetchone()
        c.execute("INSERT INTO vehicle_documents (tenant_id, vehicle_id, doc_type) "
                  "VALUES (%s, %s, 'carte_stationnement')", (tid, vid))
    with pytest.raises(psycopg.errors.CheckViolation), psycopg.connect(admin_dsn) as c:
        c.execute("INSERT INTO vehicle_documents (tenant_id, vehicle_id, doc_type) VALUES (%s, %s, 'inconnu')", (tid, vid))


def test_role_applicatif_dangereux_refuse(pg):
    admin_dsn, _ = pg
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute("ALTER ROLE falcon_app BYPASSRLS")
    try:
        with pytest.raises(RuntimeError, match="BYPASSRLS"):
            apply_migrations(admin_dsn, directory=MIGRATIONS)
    finally:
        with psycopg.connect(admin_dsn, autocommit=True) as c:
            c.execute("ALTER ROLE falcon_app NOBYPASSRLS")


def test_parametrage_par_variables(pg, monkeypatch):
    from falcon_fleet.setup_tenant import configure_tenants
    admin_dsn, app_dsn = pg
    monkeypatch.setenv("REFERENT_TELEGRAM_IDS__FALCON", "111, 222")
    monkeypatch.setenv("TEST_DRIVER_CODE__FALCON", "essai-42")
    configure_tenants(admin_dsn)
    configure_tenants(admin_dsn)  # idempotent
    store = PostgresStore(app_dsn)
    tenant = store.get_tenant("falcon")
    assert tenant.referent_chat_ids == [111, 222]
    # Valeur de départ seulement : une liste déjà enregistrée (espace admin) n'est pas écrasée.
    monkeypatch.setenv("REFERENT_TELEGRAM_IDS__FALCON", "333")
    configure_tenants(admin_dsn)
    assert store.get_tenant("falcon").referent_chat_ids == [111, 222]
    driver = store.link_driver(tenant.id, "essai-42", user_id=5, chat_id=5)
    assert driver is not None and driver.full_name == "Chauffeur d'essai"


def test_avances_et_controles_carburant(pg):
    admin_dsn, app_dsn = pg
    from datetime import time
    store = PostgresStore(app_dsn)
    with psycopg.connect(admin_dsn) as c:
        # Données propres au test : il ne dépend pas de l'ordre d'exécution des autres.
        c.execute("INSERT INTO tenants (slug, name) VALUES ('avances-a', 'A'), ('avances-b', 'B') "
                  "ON CONFLICT (slug) DO NOTHING")
        tid = c.execute("SELECT id FROM tenants WHERE slug = 'avances-a'").fetchone()[0]
        other = c.execute("SELECT id FROM tenants WHERE slug = 'avances-b'").fetchone()[0]
        vid = c.execute("INSERT INTO vehicles (tenant_id, label) VALUES (%s, 'VL avances') RETURNING id",
                        (tid,)).fetchone()[0]
        did = c.execute("INSERT INTO drivers (tenant_id, full_name, vehicle_id) VALUES (%s, 'Avance', %s) "
                        "RETURNING id", (tid, vid)).fetchone()[0]
        c.execute("UPDATE vehicles SET fuel_type = 'gasoil', tank_capacity_l = 60, wialon_unit_id = 1, "
                  "fuel_control = 'km_heure', fuel_reference_l_h = 1.2 WHERE id = %s", (vid,))
    v = store.get_vehicle(tid, vid)
    assert (v.fuel_type, v.tank_capacity_l, v.wialon_unit_id, v.fuel_control) == ("gasoil", 60.0, 1, "km_heure")

    aid = store.add_advance(tid, did, 50_000, date(2026, 11, 27), "mobile_money", 900)
    store.set_advance_status(tid, aid, "confirmee")
    assert [(a.amount_fcfa, a.status) for a in store.advances(tid, did)] == [(50_000, "confirmee")]
    assert store.advances(other) == []
    # Une avance ne peut pas viser le chauffeur d'un autre client.
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        store.add_advance(other, did, 1_000, date(2026, 11, 27), "especes", None)

    eid = store.add_expense(tid, Expense(category="carburant", vehicle_id=vid, driver_id=did,
                                         spent_on=date(2026, 11, 28), amount_fcfa=28_600, liters=40,
                                         status="a_verifier", receipt_number="T-9", receipt_time=time(14, 12),
                                         file_sha256="abc", anomalies=[{"code": "sonde", "texte": "x"}]))
    assert store.justified_fuel_fcfa(tid, did, date(2026, 11, 27)) == 0
    found = store.find_expense(tid, str(eid)[:6])
    assert found and found[0] == eid and found[1].anomalies[0]["code"] == "sonde"
    assert store.find_expense(other, str(eid)[:6]) is None
    assert store.set_expense_status(tid, eid, "valide") is True
    assert store.set_expense_status(tid, eid, "rejete") is False  # déjà tranché
    assert store.justified_fuel_fcfa(tid, did, date(2026, 11, 27)) == 28_600
    assert store.declared_fuel_liters(tid, vid, date(2026, 11, 1), date(2026, 11, 30)) == 40
    assert store.find_duplicate_expense(tid, file_sha256="abc", receipt_number=None, vendor=None,
                                        spent_on=None) == date(2026, 11, 28)
    assert store.find_duplicate_expense(other, file_sha256="abc", receipt_number=None, vendor=None,
                                        spent_on=None) is None
    store.mark_alert_sent(tid, "avance", aid, "rappel:0")
    assert store.alerts_sent(tid, "avance", aid) == {"rappel:0"}
    assert store.get_tenant("falcon").timezone == "Africa/Abidjan"
    # Deux envois simultanés de la même photo : la base refuse la seconde empreinte.
    from falcon_fleet.store import DuplicateReceipt
    with pytest.raises(DuplicateReceipt):
        store.add_expense(tid, Expense(category="carburant", vehicle_id=vid, driver_id=did, spent_on=None,
                                       amount_fcfa=1, file_sha256="abc"))
    # Un chauffeur désactivé garde son avance dans les soldes.
    with psycopg.connect(admin_dsn) as c:
        c.execute("UPDATE drivers SET active = false WHERE id = %s", (did,))
    assert did not in [d.id for d in store.list_drivers(tid)]
    assert did in [d.id for d in store.list_drivers(tid, with_inactive=True)]


def test_releves_du_tableau_de_bord(pg):
    from datetime import datetime, timedelta, timezone
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn) as c:
        tid, vid = c.execute("SELECT tenant_id, id FROM vehicles WHERE label = 'VL falcon'").fetchone()
    store = PostgresStore(app_dsn)
    now = datetime(2026, 12, 3, 10, 7, tzinfo=timezone.utc)
    base = {"vehicle_id": vid, "driver_id": None, "odometer_km": 1000, "warning_lights": ["huile"],
            "file_key": "falcon/tdb.jpg"}
    store.add_dashboard_reading(tid, {**base, "read_at": now, "fuel_level_pct": 40, "recorded": True})
    store.add_dashboard_reading(tid, {**base, "read_at": now - timedelta(days=1), "fuel_level_pct": 90, "recorded": True})
    store.add_dashboard_reading(tid, {**base, "read_at": now + timedelta(hours=1), "fuel_level_pct": 5, "recorded": False})
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT fuel_level_pct, fuel_level_at FROM vehicles WHERE id = %s", (vid,)).fetchone() == (40, now)
        assert c.execute("SELECT count(*) FROM dashboard_readings WHERE vehicle_id = %s", (vid,)).fetchone()[0] == 3
        c.execute("DELETE FROM dashboard_readings WHERE vehicle_id = %s", (vid,))


def test_controles_des_releves_en_base(pg):
    from datetime import datetime, time, timedelta, timezone
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn) as c:
        tid, vid = c.execute("SELECT tenant_id, id FROM vehicles WHERE label = 'VL falcon'").fetchone()
    store = PostgresStore(app_dsn)
    t0 = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)
    store.add_dashboard_reading(tid, {"vehicle_id": vid, "driver_id": None, "read_at": t0, "odometer_km": 1000,
                                      "fuel_level_pct": 20, "warning_lights": [], "file_key": None,
                                      "recorded": True, "file_sha256": "abc", "anomalies": [{"code": "x"}]})
    assert store.find_duplicate_reading(tid, "abc") == t0 and store.find_duplicate_reading(tid, "zzz") is None
    [r] = store.dashboard_readings(tid, vid, t0 - timedelta(hours=1), t0 + timedelta(hours=1))
    assert r["odometer_km"] == 1000 and r["fuel_level_pct"] == 20
    eid = store.add_expense(tid, Expense(category="carburant", vehicle_id=vid, driver_id=None,
                                         spent_on=date(2026, 12, 3), amount_fcfa=35000, liters=40,
                                         receipt_time=time(8, 30), receipt_number="R-jauge"))
    [f] = store.fuel_expenses_between(tid, vid, t0, t0 + timedelta(hours=1))
    assert f["id"] == eid and f["liters"] == 40 and f["at"] == t0 + timedelta(minutes=30)   # Abidjan = UTC
    assert f["odometer_km"] is None and f["full_tank"] is None
    store.complete_fill(tid, eid, odometer_km=1010, full_tank=True)     # photo d'après le plein
    store.complete_fill(tid, eid, odometer_km=1050)                     # relevé suivant : km déjà connu
    [f] = store.fuel_expenses_between(tid, vid, t0, t0 + timedelta(hours=1))
    assert f["odometer_km"] == 1010 and f["full_tank"] is True
    store.complete_fill(tid, eid, full_tank=False)                      # le chauffeur dit « appoint »
    [f] = store.fuel_fills(tid, date(2026, 12, 3), date(2026, 12, 3))
    assert f["full_tank"] is False
    assert store.flag_expense(tid, eid, {"code": "jauge", "texte": "écart"}) == "a_verifier"
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT anomalies FROM expenses WHERE id = %s", (eid,)).fetchone()[0][-1]["code"] == "jauge"
        c.execute("DELETE FROM expenses WHERE id = %s", (eid,))
        c.execute("DELETE FROM dashboard_readings WHERE vehicle_id = %s", (vid,))


def test_changement_de_vehicule_et_compteur_bloque_en_base(pg):
    import uuid
    from datetime import datetime, timedelta, timezone
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn) as c:
        tid, vid = c.execute("SELECT tenant_id, id FROM vehicles WHERE label = 'VL falcon'").fetchone()
        other = c.execute("""INSERT INTO vehicles (tenant_id, label, odometer_km) VALUES (%s, 'Autre falcon', 500)
                             RETURNING id""", (tid,)).fetchone()[0]
        did = c.execute("""INSERT INTO drivers (tenant_id, full_name, vehicle_id) VALUES (%s, 'Change', %s)
                           RETURNING id""", (tid, vid)).fetchone()[0]
    store = PostgresStore(app_dsn)
    t0 = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)
    rid = store.add_dashboard_reading(tid, {"vehicle_id": vid, "driver_id": did, "read_at": t0, "odometer_km": 520,
                                            "fuel_level_pct": None, "warning_lights": [], "file_key": None,
                                            "recorded": False, "proposed_vehicle_id": other, "change_status": "question"})
    p = store.pending_vehicle_change(tid, did, t0 - timedelta(hours=1))
    assert p["id"] == rid and p["proposed_label"] == "Autre falcon" and p["vehicle_label"] == "VL falcon"
    assert store.set_vehicle_change(tid, rid, "a_confirmer", "question")
    assert not store.set_vehicle_change(tid, rid, "a_confirmer", "question")
    assert store.pending_vehicle_change(tid, did, t0 - timedelta(hours=1)) is None
    assert [r["odometer_km"] for r in store.recent_readings(tid, vid, t0 - timedelta(days=1))] == [520]
    store.update_odometer(tid, other, 600, "gps")
    assert store.get_vehicle(tid, other).odometer_source == "gps"
    ref = uuid.uuid4()
    store.mark_alert_sent(tid, "compteur_bloque", ref, "signale")
    store.mark_alert_sent(tid, "quota_claude", ref, "80")
    assert store.alerts_sent(tid, "compteur_bloque", ref) == {"signale"}
    with psycopg.connect(admin_dsn) as c:
        c.execute("DELETE FROM alerts_sent WHERE ref_id = %s", (ref,))
        c.execute("DELETE FROM dashboard_readings WHERE id = %s", (rid,))
        c.execute("DELETE FROM driver_assignments WHERE driver_id = %s", (did,))
        c.execute("DELETE FROM drivers WHERE id = %s", (did,))
        c.execute("DELETE FROM vehicles WHERE id = %s", (other,))


def test_options_carburant_en_base(pg):
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn) as c:
        tid, vid = c.execute("SELECT tenant_id, id FROM vehicles WHERE label = 'VL falcon'").fetchone()
        c.execute("UPDATE vehicles SET model = 'Dokker' WHERE id = %s", (vid,))
    store = PostgresStore(app_dsn)
    assert store.get_vehicle(tid, vid).model == "Dokker"
    only = store.add_expense(tid, Expense(category="carburant", vehicle_id=vid, driver_id=None,
                                          spent_on=date(2026, 11, 5), amount_fcfa=17500, liters=20, odometer_km=900,
                                          status="a_verifier", receipt_number="R-seul", anomalies=[
                                              {"code": "jauge_apres_attendue", "texte": "x", "seul": True}]))
    other = store.add_expense(tid, Expense(category="carburant", vehicle_id=vid, driver_id=None,
                                           spent_on=date(2026, 11, 6), amount_fcfa=17500, liters=20,
                                           status="a_verifier", receipt_number="R-deux", anomalies=[
                                               {"code": "jauge_apres_attendue", "texte": "x"},
                                               {"code": "prix", "texte": "y"}]))
    assert store.clear_expense_anomaly(tid, only, "jauge_apres_attendue") == "enregistre"
    assert store.clear_expense_anomaly(tid, only, "jauge_apres_attendue") is None
    assert store.clear_expense_anomaly(tid, other, "jauge_apres_attendue") == "a_verifier"
    assert [f["id"] for f in store.fuel_fills(tid, date(2026, 11, 1), date(2026, 11, 30))] == [only]
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT anomalies FROM expenses WHERE id = %s", (other,)).fetchone()[0] == [
            {"code": "prix", "texte": "y"}]
        c.execute("DELETE FROM expenses WHERE id IN (%s, %s)", (only, other))
        c.execute("UPDATE vehicles SET model = NULL WHERE id = %s", (vid,))


def test_etat_de_conversation_et_recus_a_verifier(pg):
    import uuid
    from datetime import datetime, timedelta, timezone
    from falcon_fleet.models import Expense
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn) as c:
        tid, vid = c.execute("SELECT tenant_id, id FROM vehicles WHERE label = 'VL falcon'").fetchone()
        other = c.execute("SELECT id FROM tenants WHERE slug = 'autre-client'").fetchone()[0]
    store = PostgresStore(app_dsn)
    now = datetime.now(timezone.utc)
    store.set_chat_state(tid, 900, {"etape": "avance_montant", "chauffeur": "ab"})
    assert store.chat_state(tid, 900, now - timedelta(minutes=15)) == {"etape": "avance_montant", "chauffeur": "ab"}
    assert store.chat_state(tid, 900, now + timedelta(minutes=1)) is None          # trop ancien
    assert store.chat_state(other, 900, now - timedelta(minutes=15)) is None        # cloisonné par client
    store.set_chat_state(tid, 900, {"etape": "autre"})
    assert store.chat_state(tid, 900, now - timedelta(minutes=15)) == {"etape": "autre"}
    store.set_chat_state(tid, 900, None)
    assert store.chat_state(tid, 900, now - timedelta(minutes=15)) is None
    before, total = store.expenses_to_review(tid)
    eid = store.add_expense(tid, Expense("carburant", vid, None, None, 15_000, liters=20, status="a_verifier",
                                         receipt_file_key="falcon/x.jpg", vendor=f"S{uuid.uuid4().hex[:4]}"))
    rows, total2 = store.expenses_to_review(tid, limit=50)
    assert total2 == total + 1 and eid in [r[0] for r in rows]
    e = dict(rows)[eid]
    assert (e.amount_fcfa, e.liters, e.receipt_file_key) == (15_000, 20, "falcon/x.jpg")
    assert store.expenses_to_review(other)[1] == 0
