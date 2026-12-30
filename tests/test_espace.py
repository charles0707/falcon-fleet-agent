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
        c.execute("UPDATE vehicles SET fuel_level_pct = 22, fuel_level_at = now(), tank_capacity_l = 50 WHERE id = %s", (v1,))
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
                     VALUES (%s, %s, 100000, %s, 'confirmee')""",
                  (a, d1, min(start, TODAY - timedelta(days=20))))   # avant les reçus, quel que soit le jour du mois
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
            for table in ("ai_usage", "alerts_sent", "client_users", "audit_log", "fuel_advances", "vehicle_pieces",
                          "vehicle_custody", "garage_checks", "garage_stays", "claims", "incidents", "expenses", "stored_files",
                          "maintenance_plans", "dashboard_readings", "vehicle_documents", "messages",
                          "driver_badge_sessions", "driver_assignments", "vehicle_days", "daily_runs", "drivers", "vehicles"):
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


def by_invite(app, slug, tid, email, app_dsn, password=PERSO):
    """Ouvre le lien d'invitation reçu et choisit son mot de passe ; renvoie le client connecté."""
    code = next(u for u in EspaceStore(app_dsn).users(tid) if u["email"] == email)["invite_code"]
    client = TestClient(app)
    page = client.get(f"/espace/{slug}/invitation/{code}")
    assert "choisissez votre mot de passe" in page.text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)[1]
    r = client.post(f"/espace/{slug}/invitation/{code}", data={"csrf": csrf, "new": password, "confirm": password},
                    follow_redirects=False)
    assert r.headers["location"] == f"/espace/{slug}/bienvenue", r.headers["location"]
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
    # Le tableau de bord ne garde que la synthèse ; le détail est dans les sous-rubriques.
    assert "Transports A" in html and "72 600 F" in html             # total compté (sans le reçu à vérifier)
    assert "Alertes prioritaires" in html and "/espace/espace-a/alertes" in html
    assert "Saisir le nouveau document" not in html
    alertes = client.get("/espace/espace-a/alertes").text
    assert "visite technique expire dans 5 jours" in alertes        # échéance J-7
    assert "SUZUKI : vidange en retard" in alertes                    # 72 225 km > 71 900 km
    assert "Capacité du réservoir : 90 L pour un réservoir de 50 L" in alertes  # reçu à vérifier
    assert "Batterie à plat" in alertes                              # incident ouvert
    assert "KOUAKOU BRUNO : 27 400 F d&#39;avance carburant à justifier" in alertes  # 100 000 − 72 600
    assert "4868 LL 01 · DOKKER" in client.get("/espace/espace-a/parc").text
    parc = client.get("/espace/espace-a/parc").text
    assert "chip warning\">22 % · ≈ 11 L" in parc and "photo, " in parc     # dernier niveau de carburant relevé
    conso = client.get("/espace/espace-a/consommation").text
    assert "8,6" in conso and "+23 %" in conso                        # 43 L / 500 km contre 7 L/100 km
    for view in ("echeances", "avances", "rapport"):
        assert client.get(f"/espace/espace-a/{view}").status_code == 200
    # Chaque sous-rubrique ouvre sur sa rangée d'indicateurs.
    for view, label in (("alertes", "Reçus à vérifier"), ("parc", "Véhicules actifs"), ("consommation", "Moyenne de la flotte"),
                        ("echeances", "Urgentes"), ("avances", "Reste à justifier")):
        page = client.get(f"/espace/espace-a/{view}").text
        assert 'class="kpis compact stats"' in page and label in page, view
    assert '<span class="label">Reçus à vérifier</span><span class="value">1</span>' in alertes
    # Consultation seule : pas de bouton de validation.
    assert "/valider" not in html and "/valider" not in alertes
    dep = client.get("/espace/espace-a/depenses").text
    assert "Total compté" in dep and "À vérifier" in dep
    assert dep.rindex("30\u202f000 F") < dep.index("35\u202f000 F")   # le reçu le plus récent en haut
    a_verifier = client.get("/espace/espace-a/depenses?filtre=a_verifier").text
    assert 'warning on" href="/espace/espace-a/depenses?mois=' in a_verifier   # filtre actif mis en avant
    assert "1 pièce · à vérifier" in a_verifier and "Capacité du réservoir" in a_verifier
    assert "Capacité du réservoir" not in client.get("/espace/espace-a/depenses?filtre=rejete").text
    assert "Profil" in client.get("/espace/espace-a/compte").text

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
    assert r.headers["location"] == "/espace/espace-a/alertes?ok=rejete"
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
                                                          "email": "pas-un-email", "role": "lecture"},
                   follow_redirects=False)
    assert "err=acces" in r.headers["location"]
    # Invitation : nom, e-mail, rôle ; un message prêt à envoyer par WhatsApp, sans mot de passe à transmettre.
    r = admin.post("/admin/clients/espace-b/acces", data={"csrf": csrf, "full_name": "Awa Koné",
                                                          "email": "Awa@B.example", "role": "gestion"},
                   follow_redirects=False)
    assert "ok=acces&invite=" in r.headers["location"]
    page = admin.get(r.headers["location"].split("#")[0]).text
    awa = next(u for u in deps.store.users(ids["espace-b"]) if u["email"] == "awa@b.example")
    assert f"https://flotte.example/espace/espace-b/invitation/{awa['invite_code']}" in page
    assert "https://wa.me/?text=Bonjour%20Awa" in page and "invitation envoyée" in page
    # Le mot de passe inconnu n'ouvre rien : seule l'invitation donne l'accès.
    anon = TestClient(app_espace)
    login_csrf = re.search(r'name="csrf" value="([^"]+)"', anon.get("/espace/espace-b/connexion").text)[1]
    assert anon.post("/espace/espace-b/connexion", data={"email": "awa@b.example", "password": PROVISOIRE,
                     "csrf": login_csrf}, follow_redirects=False).headers["location"].endswith("err=connexion")
    # Mots de passe différents : refusé, le lien reste valable.
    code = awa["invite_code"]
    form = anon.get(f"/espace/espace-b/invitation/{code}").text
    inv_csrf = re.search(r'name="csrf" value="([^"]+)"', form)[1]
    r = anon.post(f"/espace/espace-b/invitation/{code}", data={"csrf": inv_csrf, "new": PERSO, "confirm": "autre-chose-12"},
                  follow_redirects=False)
    assert r.headers["location"].endswith("err=invitation")
    # 7 caractères : trop court ; 8 suffisent pour un utilisateur de l'espace client.
    r = anon.post(f"/espace/espace-b/invitation/{code}", data={"csrf": inv_csrf, "new": "Awa2026", "confirm": "Awa2026"},
                  follow_redirects=False)
    assert r.headers["location"].endswith("err=invitation")
    client = by_invite(app_espace, "espace-b", ids["espace-b"], "awa@b.example", app_dsn, password="Awa2026!")
    assert "Bienvenue Awa Koné" in client.get("/espace/espace-b/bienvenue").text
    assert client.get("/espace/espace-b").status_code == 200
    # Lien à usage unique.
    assert "n'est plus valable" in TestClient(app_espace).get(f"/espace/espace-b/invitation/{code}").text

    # Mot de passe oublié : nouveau lien d'accès ; la session ouverte reste jusqu'au nouveau mot de passe.
    uid = awa["id"]
    r = admin.post(f"/admin/clients/espace-b/acces/{uid}/invitation", data={"csrf": csrf}, follow_redirects=False)
    assert "ok=invitation&invite=" in r.headers["location"]
    r = admin.post(f"/admin/clients/espace-b/acces/{uid}/invitation", data={"csrf": csrf}, follow_redirects=False)
    assert "ok=invitation_en_cours" in r.headers["location"]  # le lien en cours est remontré, pas remplacé
    by_invite(app_espace, "espace-b", ids["espace-b"], "awa@b.example", app_dsn, password="encore-un-autre-mdp")
    assert client.get("/espace/espace-b", follow_redirects=False).headers["location"] == "/espace/espace-b/connexion"
    # Désactivé : plus de connexion possible.
    admin.post(f"/admin/clients/espace-b/acces/{uid}", data={"csrf": csrf, "role": "gestion", "password": ""})
    csrf = re.search(r'name="csrf" value="([^"]+)"', anon.get("/espace/espace-b/connexion").text)[1]
    r = anon.post("/espace/espace-b/connexion", data={"email": "awa@b.example", "password": "encore-un-autre-mdp",
                                                     "csrf": csrf}, follow_redirects=False)
    assert r.headers["location"].endswith("err=connexion")


# -- page Gestion -------------------------------------------------------------------------------------

def gestion_csrf(client, slug="espace-a"):
    page = client.get(f"/espace/{slug}/gestion")
    assert page.status_code == 200
    return page, re.search(r'name="csrf" value="([0-9a-f]+)"', page.text)[1]


def test_gestion_reservee_au_role_gestion(espace):
    app, _, _ = espace
    lecteur = connect(app, "espace-a", "direction@a.example")
    assert lecteur.get("/espace/espace-a/gestion").status_code == 403
    assert 'href="/espace/espace-a/gestion"' not in lecteur.get("/espace/espace-a").text
    csrf = csrf_of(lecteur, "espace-a")
    assert lecteur.post("/espace/espace-a/gestion/chauffeurs", data={"csrf": csrf, "full_name": "X"}).status_code == 403


def test_gestion_du_parc_par_le_client(espace, pg):
    app, ids, sent = espace
    admin_dsn = pg[0]
    a = ids["espace-a"]
    with psycopg.connect(admin_dsn) as c:
        v1 = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s AND label LIKE '4868%%'", (a,)).fetchone()[0]
        plan = c.execute("SELECT id FROM maintenance_plans WHERE tenant_id = %s", (a,)).fetchone()[0]
        incident = c.execute("SELECT id FROM incidents WHERE tenant_id = %s", (a,)).fetchone()[0]
        d1 = c.execute("SELECT id FROM drivers WHERE tenant_id = %s", (a,)).fetchone()[0]
    g = connect(app, "espace-a", "referent@a.example")
    home = g.get("/espace/espace-a/alertes").text
    assert "Fait aujourd'hui" in home and "Saisir le nouveau document" in home and ">Clore<" in home
    page, csrf = gestion_csrf(g)
    assert "Rubriques de gestion" in page.text and 'href="/espace/espace-a/gestion/documents"' in page.text
    assert "KOUAKOU BRUNO" in g.get("/espace/espace-a/gestion/chauffeurs").text
    assert "Batterie à plat" in g.get("/espace/espace-a/gestion/incidents").text
    assert g.get("/espace/espace-a/gestion/inconnue").status_code == 404

    # Nouveau document : remplace l'ancien, l'alerte J-7 disparaît.
    nouvelle = TODAY + timedelta(days=365)
    r = g.post("/espace/espace-a/gestion/documents", data={"csrf": csrf, "vehicle_id": str(v1),
                                                         "doc_type": "visite_technique", "expires_on": nouvelle.isoformat()},
               follow_redirects=False)
    assert "ok=document" in r.headers["location"]
    assert "visite technique expire dans 5 jours" not in g.get("/espace/espace-a/alertes").text

    # Entretien fait depuis la page Alertes : retour sur cette page, plus en retard.
    r = g.post(f"/espace/espace-a/gestion/entretiens/{plan}/fait", data={"csrf": csrf, "retour": "accueil"},
               follow_redirects=False)
    assert r.headers["location"] == "/espace/espace-a/alertes?ok=entretien_fait"
    assert "SUZUKI : vidange en retard" not in g.get("/espace/espace-a/alertes").text

    # Incident clos avec son coût.
    g.post(f"/espace/espace-a/gestion/incidents/{incident}/clore", data={"csrf": csrf, "cost": "45 000"})
    assert "Batterie à plat" not in g.get("/espace/espace-a/alertes").text

    # Avance : le chauffeur est invité à confirmer, comme avec /avance.
    r = g.post("/espace/espace-a/gestion/avances", data={"csrf": csrf, "driver_id": str(d1), "amount": "50 000",
                                                       "method": "mobile_money", "given_on": TODAY.isoformat()},
               follow_redirects=False)
    assert "ok=avance_prevenu" in r.headers["location"]
    assert sent[-1][1] == 501 and "50 000 FCFA par Mobile Money" in sent[-1][2] and "OUI ou NON" in sent[-1][2]

    # Chauffeur ajouté, avec son lien d'activation.
    g.post("/espace/espace-a/gestion/chauffeurs", data={"csrf": csrf, "full_name": "Yao Serge", "vehicle_id": str(v1)})
    with psycopg.connect(admin_dsn) as c:
        code, cost, adv = c.execute(
            """SELECT (SELECT link_code FROM drivers WHERE tenant_id = %(a)s AND full_name = 'Yao Serge'),
                      (SELECT cost_fcfa FROM incidents WHERE tenant_id = %(a)s),
                      (SELECT count(*) FROM fuel_advances WHERE tenant_id = %(a)s)""", {"a": a}).fetchone()
    assert code and cost == 45000 and adv == 2
    # Bot non configuré pour ce client : le code est indiqué sans lien t.me.
    assert "bot non configuré" in g.get("/espace/espace-a/gestion/chauffeurs").text

    # Véhicule d'un autre client : refusé.
    with psycopg.connect(admin_dsn) as c:
        vb = c.execute("INSERT INTO vehicles (tenant_id, label) VALUES (%s, 'B-1') RETURNING id",
                       (ids["espace-b"],)).fetchone()[0]
    r = g.post("/espace/espace-a/gestion/documents", data={"csrf": csrf, "vehicle_id": str(vb),
                                                         "doc_type": "assurance", "expires_on": nouvelle.isoformat()})
    assert r.status_code == 404


def test_equipe_et_alertes_telegram(espace, pg):
    app, ids, _ = espace
    admin_dsn, app_dsn = pg
    a = ids["espace-a"]
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute("UPDATE tenants SET telegram_bot_username = 'a_flotte_bot' WHERE id = %s", (a,))
    g = connect(app, "espace-a", "referent@a.example")
    _, csrf = gestion_csrf(g)
    # Le référent ne peut pas se retirer lui-même le rôle Gestion.
    me = next(u for u in EspaceStore(app_dsn).users(a) if u["email"] == "referent@a.example")
    r = g.post(f"/espace/espace-a/gestion/equipe/{me['id']}", data={"csrf": csrf, "role": "lecture", "active": "1"},
               follow_redirects=False)
    assert "err=soi_meme" in r.headers["location"]
    # Invitation d'un collègue.
    r = g.post("/espace/espace-a/gestion/equipe", data={"csrf": csrf, "full_name": "Comptable", "role": "lecture",
                                                      "email": "compta@a.example"},
               follow_redirects=False)
    assert "ok=acces&invite=" in r.headers["location"]
    assert "Envoyer par WhatsApp" in g.get(r.headers["location"].split("#")[0]).text
    compta_client = by_invite(app, "espace-a", a, "compta@a.example", app_dsn)
    # Page de bienvenue : son lien Telegram personnel est prêt.
    assert re.search(r"https://t\.me/a_flotte_bot\?start=a[\w-]+", compta_client.get("/espace/espace-a/bienvenue").text)

    # Lien d'alertes : ouvert dans Telegram, il range le compte parmi les référents.
    r = g.post("/espace/espace-a/gestion/equipe/telegram", data={"csrf": csrf}, follow_redirects=False)
    page = g.get(r.headers["location"].split("#")[0]).text
    link = re.search(r"https://t\.me/a_flotte_bot\?start=([\w-]+)", page)
    assert link
    store = PostgresStore(app_dsn)
    assert store.link_contact(a, link[1], 7001)["role"] == "gestion"
    assert store.link_contact(a, link[1], 7002) is None  # usage unique
    assert 7001 in store.get_tenant("espace-a").referent_chat_ids
    assert "Vous les recevez déjà" in g.get("/espace/espace-a/gestion/equipe").text
    # Arrêt : retiré des destinataires.
    g.post("/espace/espace-a/gestion/equipe/telegram/arret", data={"csrf": csrf})
    assert 7001 not in store.get_tenant("espace-a").referent_chat_ids

    # Un collègue en Consultation reçoit les alertes de la direction ; désactivé, il ne les reçoit plus.
    compta = next(u for u in EspaceStore(app_dsn).users(a) if u["email"] == "compta@a.example")
    g.post(f"/espace/espace-a/gestion/equipe/{compta['id']}/telegram", data={"csrf": csrf})
    code = next(u for u in EspaceStore(app_dsn).users(a) if u["email"] == "compta@a.example")["telegram_link_code"]
    store.link_contact(a, code, 7003)
    t = store.get_tenant("espace-a")
    assert 7003 in t.direction_chat_ids and 7003 not in t.referent_chat_ids
    g.post(f"/espace/espace-a/gestion/equipe/{compta['id']}", data={"csrf": csrf, "role": "lecture"})
    assert 7003 not in store.get_tenant("espace-a").direction_chat_ids

    # Nom corrigé dans le tableau, puis accès supprimé : rangé dans les désactivés avant, puis retiré.
    page = g.get("/espace/espace-a/gestion/equipe").text
    assert "1 accès désactivé" in page
    g.post(f"/espace/espace-a/gestion/equipe/{compta['id']}", data={"csrf": csrf, "role": "lecture", "active": "1",
                                                                  "full_name": "  Awa   KONÉ "})
    assert next(u for u in EspaceStore(app_dsn).users(a) if u["id"] == compta["id"])["full_name"] == "Awa KONÉ"
    r = g.post(f"/espace/espace-a/gestion/equipe/{me['id']}/supprimer", data={"csrf": csrf}, follow_redirects=False)
    assert "err=soi_meme" in r.headers["location"]
    r = g.post(f"/espace/espace-a/gestion/equipe/{compta['id']}/supprimer", data={"csrf": csrf},
               follow_redirects=False)
    assert "ok=acces_supprime" in r.headers["location"]
    assert all(u["id"] != compta["id"] for u in EspaceStore(app_dsn).users(a))
    assert compta_client.get("/espace/espace-a").status_code in (302, 303, 307, 401, 403) or \
        "Connexion" in compta_client.get("/espace/espace-a").text


# -- compte FALCON unique ------------------------------------------------------------------------------

def test_compte_falcon_ouvre_tous_les_clients(espace, pg):
    _, ids, sent = espace
    admin_dsn, app_dsn = pg
    bootstrap_admin(admin_dsn, "admin@falcon.example", "un-mot-de-passe-solide")
    vault = Vault("cle-maitresse-de-test-0123456789")
    store = PostgresStore(app_dsn)
    admin_deps = AdminDeps(store=AdminStore(app_dsn), vault=vault, runtime=Runtime(store, vault),
                           public_url="https://flotte.example", secure_cookie=False)
    espace_deps = EspaceDeps(store=EspaceStore(app_dsn), vault=vault, secure_cookie=False)
    app = create_app(store, lambda t: None, admin=admin_deps, espace=espace_deps)

    anon = TestClient(app)
    assert anon.get("/admin/clients/espace-a/espace", follow_redirects=False).headers["location"] == "/admin/login"
    # Un cookie d'espace forgé sans signature valide ne donne rien.
    forged = TestClient(app, cookies={"falcon_espace": "eyJhaWQiOiAiMSJ9.faux"})
    assert forged.get("/espace/espace-a", follow_redirects=False).status_code == 303

    falcon = TestClient(app)
    csrf = re.search(r'name="csrf" value="([^"]+)"', falcon.get("/admin/login").text)[1]
    falcon.post("/admin/login", data={"email": "admin@falcon.example", "password": "un-mot-de-passe-solide",
                                      "csrf": csrf})
    home = falcon.get("/admin").text
    assert "Tableaux de bord" in home and "Transports A" in home and "/admin/clients/espace-a/espace" in home

    page = falcon.get("/admin/clients/espace-a/espace")  # suit la redirection vers /espace/espace-a
    assert page.status_code == 200 and "Administrateur FALCON" in page.text and "Transports A" in page.text
    assert falcon.get("/espace/espace-a/gestion").status_code == 200
    # Droits Gestion : validation d'un reçu, tracée au nom de l'administrateur.
    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', page.text)[1]
    r = falcon.post(f"/espace/espace-a/depenses/{ids['pending']}/valider", data={"csrf": csrf},
                    follow_redirects=False)
    assert r.headers["location"].endswith("ok=valide")
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT count(*) FROM audit_log WHERE action = 'depense_valide' AND actor = %s",
                         ("admin:admin@falcon.example",)).fetchone()[0] == 1
    # Pas de mot de passe client ni de lien d'alertes pour le compte FALCON.
    assert falcon.post("/espace/espace-a/compte", data={"csrf": csrf, "current": "x", "new": "y" * 12}).status_code == 403

    # Passage à un autre client depuis le sélecteur.
    other = falcon.get("/admin/espace?client=espace-b")
    assert other.status_code == 200 and "Transports B" in other.text
    # Le cookie ouvert pour A ne vaut pas pour B, et inversement.
    cookie_a = falcon.cookies.get("falcon_espace", path="/espace/espace-a")
    assert TestClient(app, cookies={"falcon_espace": cookie_a}).get(
        "/espace/espace-b", follow_redirects=False).status_code == 303

    # Changement du mot de passe FALCON : les espaces ouverts se ferment.
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute("UPDATE admin_users SET password_hash = %s WHERE email = 'admin@falcon.example'",
                  (hash_password("un-autre-mot-de-passe"),))
    assert falcon.get("/espace/espace-a", follow_redirects=False).headers["location"] == "/admin/login"
    with psycopg.connect(admin_dsn, autocommit=True) as c:  # remis en état pour les autres tests
        c.execute("UPDATE admin_users SET password_hash = %s WHERE email = 'admin@falcon.example'",
                  (hash_password("un-mot-de-passe-solide"),))


def test_evolution_des_depenses_par_rapport_au_mois_precedent():
    from falcon_fleet.dashboard import Month, _delta
    m = Month.of(date(2026, 12, 2))
    assert _delta(1150, 1000, m) == ("▲ +15 % vs nov.", "warning")
    assert _delta(800, 1000, m) == ("▼ -20 % vs nov.", "good")
    assert _delta(1000, 1000, m) == ("= nov.", "muted")
    assert _delta(500, None, m) == (None, "muted")
    assert _delta(500, 0, m) == ("aucune dépense en nov.", "muted")


def test_graphiques_svg_et_historique_sur_six_mois():
    import xml.etree.ElementTree as ET
    from uuid import uuid4

    from falcon_fleet import charts
    from falcon_fleet.dashboard import GROUPS, trend_of

    group_of = {cat: key for key, _, cats in GROUPS for cat in cats}
    v = uuid4()

    def ex(day, cat, amount, liters=None, km=None, status="enregistre"):
        return {"spent_on": day, "created_at": datetime(2026, 1, 1), "category": cat, "amount_fcfa": amount,
                "liters": liters, "odometer_km": km, "status": status, "vehicle_id": v}

    history = [ex(date(2026, 11, 3), "carburant", 50000, 60, 10000), ex(date(2026, 11, 20), "carburant", 40000, 50, 10500),
               ex(date(2026, 12, 2), "reparation", 30000), ex(date(2026, 12, 5), "peage", 5000, status="rejete"),
               ex(date(2026, 6, 30), "carburant", 99999)]  # hors période
    t = trend_of(history, Month.of(date(2026, 12, 2)), 6, group_of)
    assert [p.label for p in t] == ["juil.", "août", "sept.", "oct.", "nov.", "déc."]
    assert t[4].total == 90000 and t[4].l_100km == 10.0      # 50 L consommés sur 500 km
    assert t[5].groups == {"carburant": 0.0, "entretien": 30000.0, "autres": 0.0} and t[5].l_100km is None
    assert t[0].total == 0

    for svg in (charts.columns([(p.label, p.groups) for p in t], [(k, n) for k, n, _ in GROUPS], label="a<b"),
                charts.line([(p.label, p.l_100km) for p in t], label="Conso", reference=9.5),
                charts.donut([("carburant", "Carburant", 3), ("entretien", "Entretien", 1)], label="R", center="4",
                             caption="F"),
                charts.hbars([("Véhicule & co", 9.0, 7.2, True), ("Sans mesure", None, 8.0, False)], label="H")):
        root = ET.fromstring(str(svg))                       # SVG bien formé, libellés échappés
        assert root.tag == "svg" and root.get("role") == "img"
    assert charts.short(711600) == "712 k" and charts.short(1250000) == "1,25 M"


# -- carte en direct -----------------------------------------------------------------------------------

class FakeTelemetry:
    def __init__(self, positions):
        self.positions_by_id, self.asked = positions, []

    def positions(self, unit_ids):
        self.asked.append(sorted(unit_ids))
        return {u: p for u, p in self.positions_by_id.items() if u in unit_ids}


def test_carte_en_direct(espace, pg):
    from falcon_fleet.wialon import Position
    admin_dsn, app_dsn = pg
    _, ids, _ = espace
    a, b = ids["espace-a"], ids["espace-b"]
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute("UPDATE vehicles SET wialon_unit_id = 1001, tank_capacity_l = 50 WHERE tenant_id = %s "
                  "AND label LIKE '4868%%'", (a,))
        c.execute("UPDATE vehicles SET wialon_unit_id = 1002 WHERE tenant_id = %s AND label = 'SUZUKI'", (a,))
        c.execute("INSERT INTO vehicles (tenant_id, label, wialon_unit_id) VALUES (%s, 'B-1', 2001)", (b,))
    now = datetime.now(timezone.utc)
    fake = FakeTelemetry({1001: Position(5.33, -4.02, 42.0, 90, now - timedelta(minutes=2), 168_476.4, 32.0),
                          1002: Position(5.36, -4.00, 0.0, 0, now - timedelta(hours=3)),
                          2001: Position(6.0, -5.0, 10.0, 0, now)})
    store = EspaceStore(app_dsn)
    store.add_user(a, email="carte@a.example", full_name="Carte", role="lecture", password_hash=hash_password(PROVISOIRE))
    deps = EspaceDeps(store=store, vault=Vault("cle-maitresse-de-test-0123456789"), secure_cookie=False,
                      telemetry=lambda t: fake if t.slug == "espace-a" else None)
    app = create_app(PostgresStore(app_dsn), lambda t: None, espace=deps)
    client = connect(app, "espace-a", "carte@a.example")
    page = client.get("/espace/espace-a/carte")
    assert page.status_code == 200 and "Carte en direct" in page.text
    assert "En route · 42 km/h" in page.text and "Sans signal" in page.text and "KOUAKOU BRUNO" in page.text
    assert "B-1" not in page.text
    assert "168 476 km · carburant 32 L (64 %)" in page.text           # kilométrage et réservoir (capteur)
    csp = page.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "https://tile.openstreetmap.org" in csp and "unsafe-eval" not in csp
    assert page.headers["referrer-policy"] == "strict-origin-when-cross-origin"   # exigé par OpenStreetMap
    assert client.get("/espace/espace-a").headers["referrer-policy"] == "no-referrer"
    assert "https://server.arcgisonline.com" in csp and 'data-satellite="https://server.arcgisonline.com' in page.text
    # Seules les unités du client sont demandées à Wialon ; les positions sont gardées 20 s.
    data = client.get("/espace/espace-a/carte.json").json()
    assert fake.asked == [[1001, 1002]]
    assert {v["label"]: v["state"] for v in data["vehicles"]} == {"4868 LL 01 · DOKKER": "route", "SUZUKI": "signal"}
    assert data["counts"] == {"route": 1, "arret": 0, "signal": 1}
    dokker = next(v for v in data["vehicles"] if v["state"] == "route")
    assert (dokker["km"], dokker["fuel"]) == ("168 476 km", "32 L (64 %)")
    assert next(v for v in data["vehicles"] if v["label"] == "SUZUKI")["meta"] == ""   # sans compteur ni capteur
    assert client.get("/espace/espace-a/assets/leaflet.js").status_code == 200
    js = client.get("/espace/espace-a/assets/carte.js")
    assert js.headers["content-type"].startswith("text/javascript")
    assert "requestFullscreen" in js.text and "Plein écran" in js.text      # bouton plein écran (repli iPhone)
    assert client.get("/espace/espace-a/assets/..%2Fespace.py").status_code == 404
    # Sans connexion : pas de positions.
    assert TestClient(app).get("/espace/espace-a/carte.json", follow_redirects=False).status_code in (303, 401, 403)


def test_periodes_jour_semaine_mois():
    today = date(2026, 12, 2)  # mercredi
    m = Month.parse(None, today)
    assert (m.kind, m.key, m.start, m.end) == ("mois", "2026-12", date(2026, 12, 1), date(2026, 12, 31))
    w = Month.parse("2026-S49", today)
    assert (w.kind, w.start, w.end, w.key) == ("semaine", date(2026, 11, 30), date(2026, 12, 6), "2026-S49")
    assert w.label == "semaine du 30 nov. au 6 déc. 2026" and w.previous.key == "2026-S48" and w.short == "S49"
    d = Month.parse("2026-12-01", today)
    assert (d.kind, d.label, d.next.key, d.noun) == ("jour", "mardi 1 décembre 2026", "2026-12-02", "du jour")
    assert m.switch("semaine", today) == "2026-S49" and m.switch("jour", today) == "2026-12-02"
    assert Month.parse("2026-11", today).switch("jour", today) == "2026-11-30"
    for bad in ("2026-12-03", "2026-S50", "2026-13", "2026-02-30", "2026-S99", "x"):
        assert Month.parse(bad, today).key == "2026-12"   # futur ou illisible : mois en cours


def test_tableau_de_bord_par_semaine_et_par_jour(espace):
    app, _, _ = espace
    client = connect(app, "espace-a", "direction@a.example")
    week = Month.of(TODAY, "semaine")
    html = client.get(f"/espace/espace-a?mois={week.key}").text
    assert "Dépenses de la semaine" in html and week.label.capitalize() in html
    assert 'class="on">Semaine</a>' in html and "dernières semaines" in html
    day = client.get(f"/espace/espace-a/rapport?mois={TODAY:%Y-%m-%d}").text
    assert "Rapport des coûts" in day and 'class="on">Jour</a>' in day
    assert 'class="on">Jour</a>' in client.get(f"/espace/espace-a/depenses?mois={TODAY:%Y-%m-%d}").text


def test_quota_de_lectures_visible_dans_l_espace(espace, pg):
    app, ids, _ = espace
    client = connect(app, "espace-a", "direction@a.example")
    assert "Lectures de photos" not in client.get("/espace/espace-a").text     # pas de quota : rien à afficher
    home = client.get("/espace/espace-a").text
    assert 'action="/espace/espace-a/deconnexion" class="logout"' in home and "Se déconnecter</button>" in home
    assert 'class="stepper"' in home
    with psycopg.connect(pg[0], autocommit=True) as c:
        c.execute("""UPDATE tenants SET settings = settings || '{"ai_quota_readings": 4}'::jsonb WHERE id = %s""",
                  (ids["espace-a"],))
        for _ in range(3):
            c.execute("INSERT INTO ai_usage (tenant_id, model, purpose, ok, cost_usd) VALUES (%s, 'claude-opus-5-5', "
                      "'recu_carburant', true, 0.05)", (ids["espace-a"],))
    page = client.get("/espace/espace-a").text
    assert "Lectures de photos par l'assistant" in page and "75 %" in page and "sur 4" in page
    assert "reste <strong>1</strong>" in page
    other = connect(app, "espace-b", "direction@b.example")
    assert "Lectures de photos" not in other.get("/espace/espace-b").text


def test_validation_corrige_le_vehicule(espace, pg):
    app, ids, _ = espace
    a, b = ids["espace-a"], ids["espace-b"]
    with psycopg.connect(pg[0]) as c:
        v2 = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s AND label = 'SUZUKI'", (a,)).fetchone()[0]
        vb = c.execute("INSERT INTO vehicles (tenant_id, label) VALUES (%s, 'B-1') RETURNING id", (b,)).fetchone()[0]
    g = connect(app, "espace-a", "referent@a.example")
    csrf = csrf_of(g, "espace-a")
    page = g.get("/espace/espace-a/depenses").text
    assert 'class="validate"' in page and 'name="vehicule"' in page and "SUZUKI" in page
    # un véhicule d'un autre client est refusé, la dépense reste à vérifier
    r = g.post(f"/espace/espace-a/depenses/{ids['pending']}/valider", data={"csrf": csrf, "vehicule": str(vb)},
               follow_redirects=False)
    assert r.headers["location"].endswith("err=deja_traite")
    g.post(f"/espace/espace-a/depenses/{ids['pending']}/valider", data={"csrf": csrf, "vehicule": "pas-un-id"})
    with psycopg.connect(pg[0]) as c:
        assert c.execute("SELECT status FROM expenses WHERE id = %s", (ids["pending"],)).fetchone()[0] == "a_verifier"
    g.post(f"/espace/espace-a/depenses/{ids['pending']}/valider", data={"csrf": csrf, "vehicule": str(v2)})
    with psycopg.connect(pg[0]) as c:
        assert c.execute("SELECT vehicle_id, status FROM expenses WHERE id = %s",
                         (ids["pending"],)).fetchone() == (v2, "valide")
        assert c.execute("SELECT count(*) FROM audit_log WHERE action = 'depense_vehicule'").fetchone()[0] == 1


def test_consommation_par_chauffeur():
    from uuid import uuid4

    from falcon_fleet.dashboard import consumption_by_driver

    d1, d2 = uuid4(), uuid4()

    def fill(day, km, liters, driver):
        return {"spent_on": date(2026, 12, day), "created_at": datetime(2026, 12, day), "odometer_km": km,
                "liters": liters, "driver_id": driver}

    names = {d1: "Bruno", d2: "Serge"}
    fills = [fill(1, 10000, 40, d1), fill(5, 10500, 40, d2), fill(9, 11000, 60, d1), fill(12, 11400, 32, d2)]
    rows = consumption_by_driver(fills, names)
    assert rows == [("Bruno", 500.0, 60.0, 12.0), ("Serge", 900.0, 72.0, 8.0)]
    assert consumption_by_driver([fill(1, 10000, 40, d1), fill(5, 10500, 40, d1)], names) == []


def test_outils_de_l_assistant_sur_la_vraie_base(espace, pg):
    """Les outils de l'assistant direction lisent les vraies tables, dans le cloisonnement du client."""
    from falcon_fleet.assistant import FleetTools
    from falcon_fleet.espace_store import EspaceStore

    st = EspaceStore(pg[1])
    tools = FleetTools(st, st.get_tenant("espace-a"), TODAY)
    start = TODAY.replace(day=1)
    assert len(tools.run("flotte", {})["vehicules"]) == 2
    d = tools.run("depenses", {"debut": f"{start}", "fin": f"{TODAY}"})
    assert d["nombre_de_recus"] == 3 and d["recus_a_verifier"] == 1
    assert tools.run("consommation", {"debut": f"{start}", "fin": f"{TODAY}"})["vehicules"][0]["km_plein_a_plein"] == 500
    e = tools.run("echeances", {"jours": 30})
    assert e["documents"] and e["entretiens"]
    assert tools.run("avances", {})["chauffeurs"][0]["avance_fcfa"] == 100000
    assert tools.run("incidents", {})["incidents"][0]["description"] == "Batterie à plat"
    other = FleetTools(st, st.get_tenant("espace-b"), TODAY)
    assert other.run("flotte", {})["vehicules"] == []


def _png() -> bytes:
    from io import BytesIO

    from PIL import Image
    out = BytesIO()
    Image.effect_noise((1200, 900), 40).convert("RGB").resize((2400, 1800)).save(out, "PNG")  # ~6 Mo
    return out.getvalue()


def test_dossier_administratif(espace, pg):
    app, ids, _ = espace
    a = ids["espace-a"]
    with psycopg.connect(pg[0]) as c:
        dokker = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s AND label LIKE '4868%%'", (a,)).fetchone()[0]
    base = "/espace/espace-a/administratif"

    lecteur = connect(app, "espace-a", "direction@a.example")
    page = lecteur.get(base)
    assert page.status_code == 200 and "Dossiers complets" in page.text and "0/2" in page.text
    assert "carte grise, assurance, vignette" in page.text          # la visite technique est déjà là
    assert "Ranger la pièce" not in lecteur.get(f"{base}/{dokker}").text
    csrf = csrf_of(lecteur, "espace-a")
    r = lecteur.post(f"{base}/{dokker}", data={"csrf": csrf, "type": "piece:autre", "title": "x"},
                     files={"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")}, follow_redirects=False)
    assert r.status_code == 403

    ref = connect(app, "espace-a", "referent@a.example")
    csrf = csrf_of(ref, "espace-a")

    def send(kind, content, **fields):
        return ref.post(f"{base}/{dokker}", data={"csrf": csrf, "type": kind, **fields},
                        files={"file": ("piece", content, "application/octet-stream")},
                        follow_redirects=False).headers["location"]

    png = _png()
    assert send("piece:facture_achat", png).endswith("err=intitule")
    assert send("doc:assurance", b"%PDF-1.4 x").endswith("err=echeance")
    assert send("piece:autre", b"MZ pas une image", title="Virus").endswith("err=fichier")
    assert send("piece:facture_achat", png, title="Facture CFAO", doc_date="2024-03-12",
                note="Achat neuf").endswith("ok=piece")
    assert send("doc:assurance", b"%PDF-1.4 ancienne", expires_on="2026-12-31").endswith("ok=papier")
    assert send("doc:assurance", b"%PDF-1.4 nouvelle", expires_on="2027-12-31", number="AX-77").endswith("ok=papier")
    assert send("doc:carte_grise", png).endswith("ok=papier")      # sans échéance

    folder = ref.get(f"{base}/{dokker}").text
    assert "Facture CFAO" in folder and "Achat neuf" in folder and "31/12/2027" in folder and "AX-77" in folder
    assert "1 précédent" in folder and "EN VIGUEUR" in folder
    piece_id = re.search(r"fichier/piece/([0-9a-f-]+)", folder)[1]
    assert f'href="#voir-{piece_id}"' in folder and 'class="viewer"' in folder     # photo ouverte sur la page
    assert re.search(r'fichier/doc/[0-9a-f-]+" target="_blank"', folder)              # PDF : nouvel onglet
    doc_ids = re.findall(r"fichier/doc/([0-9a-f-]+)", folder)
    photo = ref.get(f"{base}/fichier/piece/{piece_id}")
    assert photo.status_code == 200 and photo.headers["content-type"] == "image/jpeg"
    assert len(photo.content) < len(png) / 3 and "sandbox" in photo.headers["content-security-policy"]
    pdfs = {lecteur.get(f"{base}/fichier/doc/{d}").content for d in doc_ids}
    assert {b"%PDF-1.4 ancienne", b"%PDF-1.4 nouvelle"} <= pdfs     # l'historique reste consultable
    binder = lecteur.get(base).text                                 # DOKKER : il ne manque plus que la vignette
    assert ">3/4<" in binder and "<td class=\"wrap-text\">vignette</td>" in binder and ">2/3<" in binder

    r = ref.post(f"{base}/pieces/{piece_id}/archiver", data={"csrf": csrf}, follow_redirects=False)
    assert r.headers["location"].endswith("ok=archive")
    assert "Pièces archivées (1)" in ref.get(f"{base}/{dokker}").text
    ref.post(f"{base}/pieces/{piece_id}/restaurer", data={"csrf": csrf})
    assert "Pièces archivées" not in ref.get(f"{base}/{dokker}").text

    b = connect(app, "espace-b", "direction@b.example")
    assert b.get(f"/espace/espace-b/administratif/{dokker}").status_code == 404
    assert b.get(f"/espace/espace-b/administratif/fichier/piece/{piece_id}").status_code == 404
    assert b.get(f"/espace/espace-b/administratif/fichier/doc/{doc_ids[0]}").status_code == 404
    with psycopg.connect(pg[0]) as c:
        actions = {r[0] for r in c.execute("SELECT action FROM audit_log WHERE tenant_id = %s", (a,))}
    assert {"dossier_piece", "dossier_papier", "dossier_archive", "dossier_restaure"} <= actions


def _plain(html):
    return re.sub(r"[\u00a0\u202f]", " ", html)


class FakeWialonCounter:
    def __init__(self, counter):
        self.counter, self.writes = counter, []

    def mileage_counter(self, unit_id):
        return self.counter

    def set_mileage_counter(self, unit_id, km):
        self.writes.append((unit_id, km))
        self.counter = km
        return km


def test_compteur_wialon_valide_puis_annule_par_le_referent(espace, pg):
    app, ids, _ = espace
    admin_dsn, app_dsn = pg
    a = ids["espace-a"]
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        v1 = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s ORDER BY label LIMIT 1", (a,)).fetchone()[0]
        c.execute("UPDATE vehicles SET wialon_unit_id = 1001 WHERE id = %s", (v1,))
        rid = c.execute("""INSERT INTO dashboard_readings (tenant_id, vehicle_id, read_at, odometer_km, recorded,
                           file_key, wialon_status, wialon_previous_km) VALUES (%s,%s,now(),168900,true,
                           'espace-a/recu.jpg','a_valider',166000) RETURNING id""", (a, v1)).fetchone()[0]
    wialon = FakeWialonCounter(166_100)
    deps = EspaceDeps(store=EspaceStore(app_dsn), vault=Vault("cle-maitresse-de-test-0123456789"),
                      telemetry=lambda t: wialon, secure_cookie=False)
    app = create_app(PostgresStore(app_dsn), lambda t: None, espace=deps)

    lecture = connect(app, "espace-a", "direction@a.example")
    page = _plain(lecture.get("/espace/espace-a/alertes").text)
    assert "compteur photographié à 168 900 km, Wialon à 166 000 km" in page and "Mettre à jour Wialon" not in page
    assert lecture.get(f"/espace/espace-a/releves/{rid}/photo").status_code == 200
    r = lecture.post(f"/espace/espace-a/releves/{rid}/wialon", data={"csrf": csrf_of(lecture, "espace-a")})
    assert r.status_code == 403 and wialon.writes == []

    g = connect(app, "espace-a", "referent@a.example")
    csrf = csrf_of(g, "espace-a")
    assert "Mettre à jour Wialon" in g.get("/espace/espace-a/alertes").text
    r = g.post(f"/espace/espace-a/releves/{rid}/wialon", data={"csrf": csrf}, follow_redirects=False)
    assert r.headers["location"].endswith("ok=compteur_wialon#compteurs-wialon")
    assert wialon.writes == [(1001, 168_900.0)]
    page = _plain(g.get("/espace/espace-a/alertes").text)
    assert "Compteurs Wialon recalés" in page and "166 100" in page and "Recalé" in page
    r = g.post(f"/espace/espace-a/releves/{rid}/wialon", data={"csrf": csrf}, follow_redirects=False)
    assert "err=compteur_traite" in r.headers["location"]                  # déjà traité
    g.post(f"/espace/espace-a/releves/{rid}/wialon/annuler", data={"csrf": csrf})
    assert wialon.writes[-1] == (1001, 166_100.0)
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT wialon_status FROM dashboard_readings WHERE id = %s", (rid,)).fetchone()[0] == "annule"

    b = connect(app, "espace-b", "direction@b.example")                    # autre client : rien
    r = b.post(f"/espace/espace-b/releves/{rid}/wialon/annuler", data={"csrf": csrf_of(b, "espace-b")})
    assert r.status_code == 404


def test_changement_de_vehicule_confirme_par_le_referent(espace, pg):
    app, ids, sent = espace
    admin_dsn, _ = pg
    a = ids["espace-a"]
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        v1, d1 = c.execute("""SELECT v.id, d.id FROM drivers d JOIN vehicles v ON v.id = d.vehicle_id
                              WHERE d.tenant_id = %s LIMIT 1""", (a,)).fetchone()
        c.execute("UPDATE drivers SET telegram_chat_id = 555 WHERE id = %s", (d1,))
        gwm = c.execute("""INSERT INTO vehicles (tenant_id, label, plate, odometer_km) VALUES
                           (%s, 'GREAT WALL', 'AA-193 VB-01', 23400) RETURNING id""", (a,)).fetchone()[0]
        rid, rid2 = [c.execute("""INSERT INTO dashboard_readings (tenant_id, vehicle_id, driver_id, read_at, odometer_km,
                                  fuel_level_pct, recorded, file_key, proposed_vehicle_id, change_status)
                                  VALUES (%s,%s,%s,now(),%s,40,false,'espace-a/recu.jpg',%s,'a_confirmer')
                                  RETURNING id""", (a, v1, d1, km, gwm)).fetchone()[0] for km in (23476, 23480)]
    g = connect(app, "espace-a", "referent@a.example")
    csrf = csrf_of(g, "espace-a")
    page = _plain(g.get("/espace/espace-a/alertes").text)
    assert "est passé de 4868 LL 01 · DOKKER à GREAT WALL" in page and "Compteur photographié à 23 476 km" in page
    r = g.post(f"/espace/espace-a/releves/{rid}/vehicule/confirmer", data={"csrf": csrf}, follow_redirects=False)
    assert r.headers["location"].endswith("ok=vehicule_confirme")
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT vehicle_id FROM drivers WHERE id = %s", (d1,)).fetchone()[0] == gwm
        assert c.execute("SELECT odometer_km, fuel_level_pct FROM vehicles WHERE id = %s", (gwm,)).fetchone() == (23476, 40)
        assert c.execute("SELECT vehicle_id, recorded FROM dashboard_readings WHERE id = %s", (rid,)).fetchone() == (gwm, True)
    assert sent[-1][1] == 555 and "vous êtes maintenant affecté à GREAT WALL" in sent[-1][2]
    r = g.post(f"/espace/espace-a/releves/{rid}/vehicule/confirmer", data={"csrf": csrf}, follow_redirects=False)
    assert r.headers["location"].endswith("err=vehicule_traite")
    g.post(f"/espace/espace-a/releves/{rid2}/vehicule/refuser", data={"csrf": csrf})
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT change_status FROM dashboard_readings WHERE id = %s", (rid2,)).fetchone()[0] == "refuse"
    assert "n'a pas confirmé votre passage sur GREAT WALL" in sent[-1][2]


def test_chauffeurs_nombreux_recherche_et_desactives_replies(espace, pg):
    app, ids, _ = espace
    g = connect(app, "espace-a", "referent@a.example")
    _, csrf = gestion_csrf(g)
    for i in range(9):
        g.post("/espace/espace-a/gestion/chauffeurs", data={"csrf": csrf, "full_name": f"Essai Chauffeur {i}"})
    g.post("/espace/espace-a/gestion/chauffeurs", data={"csrf": csrf, "full_name": "Koné Éric"})
    page = g.get("/espace/espace-a/gestion/chauffeurs").text
    assert 'name="q"' in page                                         # recherche dès que la liste s'allonge
    found = _plain(g.get("/espace/espace-a/gestion/chauffeurs?q=kone eric").text)
    assert "Koné Éric" in found and "Essai Chauffeur 3" not in found and "Tout afficher" in found
    # Désactivé : replié sous la liste, toujours modifiable.
    from falcon_fleet.espace_store import EspaceStore
    row = next(d for d in EspaceStore(pg[1]).driver_rows(ids["espace-a"]) if d["full_name"] == "Essai Chauffeur 0")
    g.post(f"/espace/espace-a/gestion/chauffeurs/{row['id']}", data={"csrf": csrf, "full_name": "Essai Chauffeur 0"})
    assert "1 chauffeur désactivé" in _plain(g.get("/espace/espace-a/gestion/chauffeurs").text)
