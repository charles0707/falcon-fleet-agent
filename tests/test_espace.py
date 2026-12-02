"""Espace client : connexion par client, tableau de bord, cloisonnement, validation des reçus, export."""

import re
from datetime import date, datetime, timedelta, timezone

import pytest

psycopg = pytest.importorskip("psycopg")
from fastapi.testclient import TestClient  # noqa: E402

from falcon_fleet.admin import AdminDeps  # noqa: E402
from falcon_fleet.admin_store import AdminStore  # noqa: E402
from falcon_fleet.app import create_app  # noqa: E402
from falcon_fleet.dashboard import Month, consumption_of  # noqa: E402
from falcon_fleet.espace import EspaceDeps, _cell  # noqa: E402
from falcon_fleet.espace_store import EspaceStore  # noqa: E402
from falcon_fleet.migrate import bootstrap_admin  # noqa: E402
from falcon_fleet.runtime import Runtime  # noqa: E402
from falcon_fleet.store import PostgresStore  # noqa: E402
from falcon_fleet.vault import Vault, hash_password  # noqa: E402

PROVISOIRE, PERSO = "provisoire-1234", "mon-mot-de-passe-perso"
TODAY = datetime.now(timezone.utc).date()  # fuseau Africa/Abidjan = UTC


def test_mois_et_consommation():
    today = date(2026, 12, 2)
    m = Month.parse("2026-11", today)
    assert (m.start, m.end, m.label) == (date(2026, 11, 1), date(2026, 11, 30), "novembre 2026")
    assert m.previous.key == "2026-10" and m.next.key == "2026-12"
    assert Month.parse("2027-01", today).key == "2026-12"      # mois futur : mois en cours
    assert Month.parse("n'importe quoi", today).key == "2026-12"
    fills = [{"odometer_km": 1000, "liters": 40, "spent_on": date(2026, 11, 1)},
             {"odometer_km": 1500, "liters": 38, "spent_on": date(2026, 11, 10)},
             {"odometer_km": None, "liters": 20, "spent_on": date(2026, 11, 12)},
             {"odometer_km": 2000, "liters": 42, "spent_on": date(2026, 11, 20)}]
    km, liters = consumption_of(fills)
    assert km == 1000 and liters == 80  # le premier plein a été consommé avant
    assert consumption_of(fills[:1]) == (None, 0.0)
    assert _cell("=HYPERLINK(1)") == "'=HYPERLINK(1)" and _cell("Total") == "Total"


def _seed(admin_dsn):
    """Deux clients ; le premier a un parc complet. Renvoie leurs identifiants."""
    ids = {}
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        for slug in ("espace-a", "espace-b"):
            c.execute("INSERT INTO tenants (slug, name) VALUES (%s, %s) ON CONFLICT (slug) DO NOTHING",
                      (slug, f"Transports {slug[-1].upper()}"))
            ids[slug] = c.execute("SELECT id FROM tenants WHERE slug = %s", (slug,)).fetchone()[0]
        a = ids["espace-a"]
        v1 = c.execute("""INSERT INTO vehicles (tenant_id, label, plate, odometer_km, odometer_source,
                          fuel_reference_l_100km) VALUES (%s, '4868 LL 01 · DOKKER', '4868 LL 01', 168307, 'wialon', 7)
                          RETURNING id""", (a,)).fetchone()[0]
        v2 = c.execute("INSERT INTO vehicles (tenant_id, label, odometer_km) VALUES (%s, 'SUZUKI', 72225) RETURNING id",
                       (a,)).fetchone()[0]
        d1 = c.execute("""INSERT INTO drivers (tenant_id, full_name, vehicle_id, telegram_user_id, telegram_chat_id)
                          VALUES (%s, 'KOUAKOU BRUNO', %s, 501, 501) RETURNING id""", (a, v1)).fetchone()[0]
        c.execute("""INSERT INTO vehicle_documents (tenant_id, vehicle_id, doc_type, expires_on)
                     VALUES (%s, %s, 'visite_technique', %s)""", (a, v1, TODAY + timedelta(days=5)))
        c.execute("""INSERT INTO maintenance_plans (tenant_id, vehicle_id, operation, interval_km, last_done_km)
                     VALUES (%s, %s, 'Vidange', 10000, 61900)""", (a, v2))
        start = TODAY.replace(day=1)
        for km, liters, amount in ((168000, 40, 35000), (168500, 43, 37600)):
            c.execute("""INSERT INTO expenses (tenant_id, vehicle_id, driver_id, category, spent_on, amount_fcfa,
                         liters, odometer_km, status, receipt_file_key) VALUES (%s,%s,%s,'carburant',%s,%s,%s,%s,
                         'enregistre', 'espace-a/recu.jpg')""", (a, v1, d1, start, amount, liters, km))
        c.execute("""INSERT INTO stored_files (tenant_id, key, media_type, size_bytes, content)
                     VALUES (%s, 'espace-a/recu.jpg', 'image/jpeg', 4, '\\xffd8ffe0')""", (a,))
        pending = c.execute(
            """INSERT INTO expenses (tenant_id, vehicle_id, driver_id, category, spent_on, amount_fcfa, liters,
               status, anomalies, vendor, receipt_file_key) VALUES (%s,%s,%s,'carburant',%s,30000,90,'a_verifier',
               '[{"code": "capacite", "texte": "90 L pour un réservoir de 50 L"}]', '=cmd', 'espace-a/recu.jpg')
               RETURNING id""", (a, v1, d1, start)).fetchone()[0]
        c.execute("""INSERT INTO fuel_advances (tenant_id, driver_id, amount_fcfa, given_on, status)
                     VALUES (%s, %s, 100000, %s, 'confirmee')""", (a, d1, TODAY - timedelta(days=20)))
        c.execute("""INSERT INTO incidents (tenant_id, vehicle_id, kind, description)
                     VALUES (%s, %s, 'panne', 'Batterie à plat')""", (a, v2))
    ids["pending"] = pending
    return ids


@pytest.fixture
def espace(pg):
    admin_dsn, app_dsn = pg
    ids = _seed(admin_dsn)
    vault = Vault("cle-maitresse-de-test-0123456789")
    store = EspaceStore(app_dsn)
    sent = []
    for slug, email, role in (("espace-a", "direction@a.example", "lecture"),
                              ("espace-a", "referent@a.example", "gestion"),
                              ("espace-b", "direction@b.example", "gestion")):
        store.add_user(ids[slug], email=email, full_name=email.split("@")[0].title(), role=role,
                       password_hash=hash_password(PROVISOIRE))
    deps = EspaceDeps(store=store, vault=vault, notify=lambda t, chat, text: sent.append((t.slug, chat, text)),
                      secure_cookie=False)
    app = create_app(PostgresStore(app_dsn), lambda t: None, espace=deps)
    yield app, ids, sent
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        for slug in ("espace-a", "espace-b"):
            tid = ids[slug]
            for table in ("client_users", "audit_log", "fuel_advances", "incidents", "expenses", "stored_files",
                          "maintenance_plans", "vehicle_documents", "messages", "drivers", "vehicles"):
                c.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (tid,))
            c.execute("DELETE FROM tenants WHERE id = %s", (tid,))


def connect(app, slug, email, password=PROVISOIRE, change_to=PERSO):
    client = TestClient(app)
    page = client.get(f"/espace/{slug}/connexion")
    assert page.status_code == 200
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
    r = client.post(f"/espace/{slug}/connexion", data={"email": email, "password": password, "csrf": csrf},
                    follow_redirects=False)
    assert r.status_code == 303, r.text
    if r.headers["location"].endswith("err=provisoire") and change_to:
        # Mot de passe provisoire : le tableau de bord reste fermé tant qu'il n'est pas changé.
        assert client.get(f"/espace/{slug}", follow_redirects=False).headers["location"].endswith("err=provisoire")
        csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', client.get(f"/espace/{slug}/compte").text)[1]
        r = client.post(f"/espace/{slug}/compte", data={"csrf": csrf, "current": password, "new": change_to},
                        follow_redirects=False)
        assert r.headers["location"] == f"/espace/{slug}?ok=mot_de_passe"
    return client


def csrf_of(client, slug):
    return re.search(r'name="csrf" value="([0-9a-f]+)"', client.get(f"/espace/{slug}").text)[1]


def test_connexion_et_tableau_de_bord(espace):
    app, ids, _ = espace
    anon = TestClient(app)
    assert anon.get("/espace/espace-a", follow_redirects=False).headers["location"] == "/espace/espace-a/connexion"
    assert anon.get("/espace/inconnu/connexion").status_code == 404

    # Mauvais mot de passe, puis e-mail d'un autre client : refusés de la même façon.
    bad = TestClient(app)
    csrf = re.search(r'name="csrf" value="([^"]+)"', bad.get("/espace/espace-a/connexion").text)[1]
    for email, pw in (("direction@a.example", "faux"), ("direction@b.example", PROVISOIRE)):
        r = bad.post("/espace/espace-a/connexion", data={"email": email, "password": pw, "csrf": csrf},
                     follow_redirects=False)
        assert r.headers["location"].endswith("err=connexion")

    client = connect(app, "espace-a", "direction@a.example")
    html = client.get("/espace/espace-a").text
    assert "Transports A" in html and "4868 LL 01 · DOKKER" in html
    assert "visite technique expire dans 5 jours" in html          # échéance J-7
    assert "SUZUKI : vidange en retard" in html                      # 72 225 km > 71 900 km
    assert "Capacité du réservoir : 90 L pour un réservoir de 50 L" in html   # reçu à vérifier
    assert "Batterie à plat" in html                                # incident ouvert
    assert "KOUAKOU BRUNO : 27 400 F d&#39;avance carburant à justifier" in html  # 100 000 − 72 600
    assert "8,6" in html and "+23 %" in html                          # 43 L / 500 km contre 7 L/100 km
    assert "72 600 F" in html                                    # total compté (sans le reçu à vérifier)
    # Consultation seule : pas de bouton de validation.
    assert "/valider" not in html
    assert client.get("/espace/espace-a/depenses").status_code == 200

    # Le cookie d'un client n'ouvre pas l'espace d'un autre.
    cookie = client.cookies.get("falcon_espace")
    other = TestClient(app, cookies={"falcon_espace": cookie})
    assert other.get("/espace/espace-b", follow_redirects=False).headers["location"] == "/espace/espace-b/connexion"


def test_cloisonnement_des_pieces(espace):
    app, ids, _ = espace
    a = connect(app, "espace-a", "direction@a.example")
    r = a.get(f"/espace/espace-a/pieces/{ids['pending']}")
    assert r.status_code == 200 and r.content == b"\xff\xd8\xff\xe0" and r.headers["content-type"] == "image/jpeg"
    b = connect(app, "espace-b", "direction@b.example")
    assert b.get(f"/espace/espace-b/pieces/{ids['pending']}").status_code == 404
    csrf = csrf_of(b, "espace-b")
    r = b.post(f"/espace/espace-b/depenses/{ids['pending']}/valider", data={"csrf": csrf}, follow_redirects=False)
    assert r.headers["location"].endswith("err=deja_traite")  # invisible pour le client B


def test_validation_des_recus(espace, pg):
    app, ids, sent = espace
    lecteur = connect(app, "espace-a", "direction@a.example")
    r = lecteur.post(f"/espace/espace-a/depenses/{ids['pending']}/rejeter",
                     data={"csrf": csrf_of(lecteur, "espace-a")})
    assert r.status_code == 403

    gestion = connect(app, "espace-a", "referent@a.example")
    csrf = csrf_of(gestion, "espace-a")
    assert gestion.post(f"/espace/espace-a/depenses/{ids['pending']}/rejeter", data={"csrf": "faux"}).status_code == 403
    r = gestion.post(f"/espace/espace-a/depenses/{ids['pending']}/rejeter", data={"csrf": csrf},
                     follow_redirects=False)
    assert r.headers["location"] == "/espace/espace-a?ok=rejete"
    assert sent and sent[0][1] == 501 and "30 000 FCFA" in sent[0][2].replace(" ", " ")
    r = gestion.post(f"/espace/espace-a/depenses/{ids['pending']}/valider", data={"csrf": csrf},
                     follow_redirects=False)
    assert r.headers["location"].endswith("err=deja_traite")
    with psycopg.connect(pg[0]) as c:
        assert c.execute("SELECT status FROM expenses WHERE id = %s", (ids["pending"],)).fetchone()[0] == "rejete"
        assert c.execute("SELECT count(*) FROM audit_log WHERE action = 'depense_rejete' AND actor = %s",
                         ("client:referent@a.example",)).fetchone()[0] == 1


def test_export_csv(espace):
    app, _, _ = espace
    client = connect(app, "espace-a", "direction@a.example")
    r = client.get(f"/espace/espace-a/depenses.csv?mois={TODAY:%Y-%m}")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    lines = r.text.lstrip("﻿").splitlines()
    assert lines[0].startswith("Date;Véhicule;Chauffeur;Catégorie;Montant (FCFA)")
    assert len(lines) == 4
    assert any(";'=cmd;" in line and ";À vérifier;non;" in line for line in lines)  # formule neutralisée


def test_acces_crees_par_ladmin(espace, pg):
    app_espace, ids, _ = espace
    admin_dsn, app_dsn = pg
    bootstrap_admin(admin_dsn, "admin@falcon.example", "un-mot-de-passe-solide")
    vault = Vault("cle-maitresse-de-test-0123456789")
    store = PostgresStore(app_dsn)
    deps = AdminDeps(store=AdminStore(app_dsn), vault=vault, runtime=Runtime(store, vault),
                     public_url="https://flotte.example", secure_cookie=False)
    admin = TestClient(create_app(store, lambda t: None, admin=deps))
    csrf = re.search(r'name="csrf" value="([^"]+)"', admin.get("/admin/login").text)[1]
    admin.post("/admin/login", data={"email": "admin@falcon.example", "password": "un-mot-de-passe-solide",
                                     "csrf": csrf})
    page = admin.get("/admin/clients/espace-b").text
    assert "https://flotte.example/espace/espace-b" in page
    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', page)[1]
    r = admin.post("/admin/clients/espace-b/acces", data={"csrf": csrf, "full_name": "Awa Koné",
                                                          "email": "Awa@B.example", "role": "lecture",
                                                          "password": "court"}, follow_redirects=False)
    assert "err=acces" in r.headers["location"]
    r = admin.post("/admin/clients/espace-b/acces", data={"csrf": csrf, "full_name": "Awa Koné",
                                                          "email": "Awa@B.example", "role": "lecture",
                                                          "password": PROVISOIRE}, follow_redirects=False)
    assert "ok=acces" in r.headers["location"]
    assert "awa@b.example" in admin.get("/admin/clients/espace-b").text
    client = connect(app_espace, "espace-b", "awa@b.example")
    assert client.get("/espace/espace-b").status_code == 200

    # Réinitialisation par l'admin : la session ouverte est fermée, nouveau mot de passe provisoire.
    uid = next(u["id"] for u in deps.store.users(ids["espace-b"]) if u["email"] == "awa@b.example")
    admin.post(f"/admin/clients/espace-b/acces/{uid}", data={"csrf": csrf, "role": "gestion", "active": "1",
                                                            "password": "nouveau-provisoire"})
    assert client.get("/espace/espace-b", follow_redirects=False).headers["location"] == "/espace/espace-b/connexion"
    connect(app_espace, "espace-b", "awa@b.example", password="nouveau-provisoire", change_to="encore-un-autre-mdp")
    # Désactivé : plus de connexion possible.
    admin.post(f"/admin/clients/espace-b/acces/{uid}", data={"csrf": csrf, "role": "gestion", "password": ""})
    anon = TestClient(app_espace)
    csrf = re.search(r'name="csrf" value="([^"]+)"', anon.get("/espace/espace-b/connexion").text)[1]
    r = anon.post("/espace/espace-b/connexion", data={"email": "awa@b.example", "password": "encore-un-autre-mdp",
                                                     "csrf": csrf}, follow_redirects=False)
    assert r.headers["location"].endswith("err=connexion")
