"""Test d'intégration : cloisonnement des clients par PostgreSQL (Row Level Security).

Démarre une instance PostgreSQL jetable si les binaires sont présents (initdb, pg_ctl),
sinon le test est ignoré. Aucune donnée réelle n'est utilisée.
"""

from __future__ import annotations

import glob
import os
import shutil
import socket
import subprocess
import tempfile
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


def _pg_bin() -> str | None:
    if shutil.which("initdb"):
        return str(Path(shutil.which("initdb")).parent)
    found = sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"))
    return str(Path(found[-1]).parent) if found else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def pg():
    bindir = _pg_bin()
    if bindir is None:
        pytest.skip("PostgreSQL non installé")
    # Dossier hors de l'arborescence pytest (souvent en 0700) pour rester lisible par postgres.
    data = Path(tempfile.mkdtemp(prefix="falcon-pg-"))
    port = _free_port()
    prefix: list[str] = []
    if os.geteuid() == 0:  # initdb refuse root : on passe par le compte système postgres s'il existe
        try:
            import pwd
            pw = pwd.getpwnam("postgres")
        except KeyError:
            pytest.skip("initdb refuse de tourner en root et aucun compte postgres n'existe")
        os.chown(data, pw.pw_uid, pw.pw_gid)
        prefix = ["runuser", "-u", "postgres", "--"]
    subprocess.run(prefix + [f"{bindir}/initdb", "-D", str(data), "-U", "postgres", "-A", "trust"],
                   check=True, capture_output=True)
    subprocess.run(prefix + [f"{bindir}/pg_ctl", "-D", str(data), "-l", str(data / "log"), "-o",
                    f"-p {port} -k {data} -c listen_addresses=127.0.0.1", "-w", "start"],
                   check=True, capture_output=True)
    try:
        admin = f"postgresql://postgres@127.0.0.1:{port}/postgres"
        applied = apply_migrations(admin, app_password="secret-test", tenants=[("falcon", "Falcon")],
                                   directory=MIGRATIONS)
        assert applied == sorted(p.name for p in MIGRATIONS.glob("*.sql"))
        # Un second démarrage n'applique rien de nouveau.
        assert apply_migrations(admin, app_password="secret-test", directory=MIGRATIONS) == []
        yield admin, f"postgresql://falcon_app@127.0.0.1:{port}/postgres"
    finally:
        subprocess.run(prefix + [f"{bindir}/pg_ctl", "-D", str(data), "-m", "fast", "stop"], capture_output=True)
        shutil.rmtree(data, ignore_errors=True)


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


def test_un_seul_document_en_vigueur(pg):
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn) as c:
        tid, vid = c.execute("SELECT tenant_id, id FROM vehicles WHERE label = 'VL falcon'").fetchone()
        c.execute("INSERT INTO vehicle_documents (tenant_id, vehicle_id, doc_type) VALUES (%s, %s, 'vignette')", (tid, vid))
    with pytest.raises(psycopg.errors.UniqueViolation), psycopg.connect(admin_dsn) as c:
        c.execute("INSERT INTO vehicle_documents (tenant_id, vehicle_id, doc_type) VALUES (%s, %s, 'vignette')", (tid, vid))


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
