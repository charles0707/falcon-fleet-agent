"""Espace d'administration : connexion, création d'un client, jetons chiffrés, véhicules, chauffeurs."""

import re

import pytest

psycopg = pytest.importorskip("psycopg")
from fastapi.testclient import TestClient  # noqa: E402

from falcon_fleet.admin import AdminDeps  # noqa: E402
from falcon_fleet.admin_store import AdminStore  # noqa: E402
from falcon_fleet.app import create_app  # noqa: E402
from falcon_fleet.migrate import bootstrap_admin  # noqa: E402
from falcon_fleet.runtime import Runtime  # noqa: E402
from falcon_fleet.store import PostgresStore  # noqa: E402
from falcon_fleet.vault import Vault, check_password, hash_password  # noqa: E402

EMAIL, PASSWORD = "admin@falcon.example", "un-mot-de-passe-solide"
TOKEN = "123456:ABCdef_ghiJKL"


class FakeBot:
    instances = []

    def __init__(self, token):
        if token != TOKEN:
            raise RuntimeError("Unauthorized")
        self.webhooks = []
        FakeBot.instances.append(self)

    def get_me(self):
        return {"username": "kouassi_flotte_bot"}

    def set_webhook(self, url, secret):
        self.webhooks.append((url, secret))


class FakeWialon:
    def __init__(self, token):
        assert token == "jeton-wialon"

    def group_units(self, name):
        assert name == "KOUASSI"
        return [(601341078, "4868 LL 01 /  RENAULT DOKKER"), (601364454, "SUZUKI")]


@pytest.fixture
def admin_app(pg):
    admin_dsn, app_dsn = pg
    bootstrap_admin(admin_dsn, EMAIL, PASSWORD)
    vault = Vault("cle-maitresse-de-test-0123456789")
    store = PostgresStore(app_dsn)
    deps = AdminDeps(store=AdminStore(app_dsn), vault=vault, runtime=Runtime(store, vault),
                     public_url="https://flotte.example", telegram_factory=FakeBot,
                     wialon_factory=FakeWialon, secure_cookie=False)
    app = create_app(store, lambda t: None, webhook_secret=lambda t: deps.runtime.secret(t, "telegram_webhook_secret"),
                     admin=deps)
    return TestClient(app), deps, admin_dsn


def login_csrf(client):
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/admin/login").text)[1]


def login(client, password=PASSWORD):
    r = client.post("/admin/login", data={"email": EMAIL, "password": password, "csrf": login_csrf(client)},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    return re.search(r'name="csrf" value="([0-9a-f]+)"', client.get("/admin").text)[1]


def test_mots_de_passe_et_chiffrement():
    h = hash_password("abcdefghijkl")
    assert check_password("abcdefghijkl", h) and not check_password("autre", h)
    v = Vault("cle-maitresse-de-test-0123456789")
    c = v.encrypt(TOKEN)
    assert TOKEN not in c and v.decrypt(c) == TOKEN
    assert v.unsign(v.sign({"a": 1}, 60))["a"] == 1
    assert v.unsign(v.sign({"a": 1}, 60) + "x") is None


def test_acces_refuse_sans_connexion(admin_app):
    client, *_ = admin_app
    r = client.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"
    bad = client.post("/admin/login", data={"email": EMAIL, "password": "mauvais", "csrf": login_csrf(client)},
                      follow_redirects=False)
    assert bad.headers["location"].startswith("/admin/login") and "set-cookie" not in bad.headers
    assert client.get("/admin", follow_redirects=False).status_code == 303
    # Connexion sans le jeton du formulaire de connexion : refusée.
    r = client.post("/admin/login", data={"email": EMAIL, "password": PASSWORD}, follow_redirects=False)
    assert r.headers["location"] == "/admin/login?err=formulaire"


def test_blocage_apres_echecs_repetes(admin_app):
    client, deps, _ = admin_app
    from falcon_fleet import admin as admin_module

    def attempt(pw):
        return client.post("/admin/login", data={"email": EMAIL, "password": pw, "csrf": login_csrf(client)},
                           follow_redirects=False).headers["location"]

    for _ in range(admin_module.MAX_FAILURES):
        attempt("mauvais")
    assert attempt(PASSWORD) == "/admin/login?err=champ"  # bloqué, même avec le bon mot de passe
    # Fenêtre écoulée : le compteur repart de zéro mais se remplit de nouveau.
    for key, (count, since) in list(deps.failures.items()):
        deps.failures[key] = (count, since - admin_module.LOCK_S - 1)
    for _ in range(admin_module.MAX_FAILURES):
        attempt("mauvais")
    assert attempt(PASSWORD) == "/admin/login?err=champ"
    deps.failures.clear()


def test_changement_de_mot_de_passe_ferme_les_autres_sessions(admin_app):
    client, deps, _ = admin_app
    other = TestClient(client.app)
    csrf = login(client)
    login(other)
    new = "un-autre-mot-de-passe-solide"
    r = client.post("/admin/compte", data={"csrf": csrf, "current": PASSWORD, "new": new}, follow_redirects=False)
    assert r.headers["location"].endswith("ok=mot_de_passe")
    assert client.get("/admin", follow_redirects=False).status_code == 200
    assert other.get("/admin", follow_redirects=False).status_code == 303
    csrf = re.search(r'name="csrf" value="([0-9a-f]+)"', client.get("/admin/compte").text)[1]
    client.post("/admin/compte", data={"csrf": csrf, "current": new, "new": PASSWORD})


def test_formulaire_sans_jeton_csrf_refuse(admin_app):
    client, *_ = admin_app
    login(client)
    r = client.post("/admin/clients", data={"slug": "pirate", "name": "X", "csrf": "faux"})
    assert r.status_code == 403


def test_parcours_complet_d_un_nouveau_client(admin_app):
    client, deps, admin_dsn = admin_app
    csrf = login(client)

    r = client.post("/admin/clients", data={"csrf": csrf, "slug": "kouassi", "name": "Transports Kouassi"},
                    follow_redirects=False)
    assert r.headers["location"] == "/admin/clients/kouassi?ok=client_cree"
    assert client.post("/admin/clients", data={"csrf": csrf, "slug": "kouassi", "name": "Doublon"},
                       follow_redirects=False).headers["location"] == "/admin?err=slug_pris"

    # Jeton Telegram : vérifié, chiffré, bot branché sur l'adresse publique.
    r = client.post("/admin/clients/kouassi/telegram", data={"csrf": csrf, "token": "faux"}, follow_redirects=False)
    assert r.headers["location"].endswith("err=telegram")
    assert deps.store.get_secret(deps.store.get_tenant("kouassi").id, "telegram_bot_token") is None
    r = client.post("/admin/clients/kouassi/telegram", data={"csrf": csrf, "token": TOKEN}, follow_redirects=False)
    assert r.headers["location"].endswith("ok=telegram_webhook")
    url, secret = FakeBot.instances[-1].webhooks[-1]
    assert url == "https://flotte.example/telegram/kouassi/webhook"
    with psycopg.connect(admin_dsn) as c:
        stored = [row[0] for row in c.execute(
            "SELECT ciphertext FROM tenant_secrets s JOIN tenants t ON t.id = s.tenant_id WHERE t.slug = 'kouassi'")]
    assert len(stored) == 2 and all(TOKEN not in x and secret not in x for x in stored)
    tenant = deps.store.get_tenant("kouassi")
    assert deps.runtime.secret(tenant, "telegram_bot_token") == TOKEN

    # Le webhook du nouveau client accepte son secret et refuse les autres.
    assert client.post("/telegram/kouassi/webhook", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": "x"}).status_code == 403
    assert client.post("/telegram/kouassi/webhook", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": secret}).status_code == 200

    # Paramètres : référents, prix du mois, seuils.
    r = client.post("/admin/clients/kouassi/parametres", data={
        "csrf": csrf, "name": "Transports Kouassi", "timezone": "Africa/Abidjan", "referents": "111, 222",
        "direction": "333", "price_super": "875", "price_gasoil": "715", "document_alert_days": "30, 15, 7, 3",
        "fuel_gap": "20", "price_tolerance": "5", "advance_days": "10"}, follow_redirects=False)
    assert r.headers["location"].endswith("ok=parametres")
    tenant = deps.store.get_tenant("kouassi")
    assert tenant.referent_chat_ids == [111, 222] and tenant.direction_chat_ids == [333]
    rules = tenant.rules
    assert rules.fuel_gap_ratio == 0.2 and rules.fuel_price_tolerance_ratio == 0.05
    assert rules.advance_justify_days == 10 and rules.document_alert_days == (30, 15, 7, 3)
    assert list(tenant.settings["fuel_prices"].values()) == [{"super": 875, "gasoil": 715}]
    assert not rules.fuel_gauge_photos_required and not rules.monthly_consumption_review   # options désactivées
    assert 'name="opt_gauge_photos" value="1" >' in client.get("/admin/clients/kouassi").text
    client.post("/admin/clients/kouassi/parametres", data={
        "csrf": csrf, "name": "Transports Kouassi", "timezone": "Africa/Abidjan", "referents": "111, 222",
        "opt_gauge_photos": "1", "opt_monthly_review": "1", "model_gap": "25", "opt_fuel_recap": "1"})
    rules = deps.store.get_tenant("kouassi").rules
    assert rules.fuel_gauge_photos_required and rules.monthly_consumption_review and rules.model_gap_ratio == 0.25
    assert rules.daily_fuel_recap and 'name="opt_fuel_recap" value="1" checked' in client.get("/admin/clients/kouassi").text
    assert 'name="opt_monthly_review" value="1" checked' in client.get("/admin/clients/kouassi").text
    client.post("/admin/clients/kouassi/parametres", data={
        "csrf": csrf, "name": "Transports Kouassi", "timezone": "Africa/Abidjan", "referents": "111, 222",
        "fuel_gap": "20", "price_tolerance": "5", "advance_days": "10", "document_alert_days": "30, 15, 7, 3"})
    rules = deps.store.get_tenant("kouassi").rules
    assert not rules.fuel_gauge_photos_required and not rules.monthly_consumption_review   # décochées
    assert not rules.daily_fuel_recap                                                        # récap désactivé
    assert client.post("/admin/clients/kouassi/parametres", data={"csrf": csrf, "name": "x", "timezone": "Mars/Olympus"},
                       follow_redirects=False).headers["location"].endswith("err=fuseau")

    # Wialon : jeton puis import du groupe, sans doublon au second import.
    client.post("/admin/clients/kouassi/wialon", data={"csrf": csrf, "token": "jeton-wialon"})
    client.post("/admin/clients/kouassi/wialon/import", data={"csrf": csrf, "group": "KOUASSI"})
    client.post("/admin/clients/kouassi/wialon/import", data={"csrf": csrf, "group": "KOUASSI"})
    vehicles = deps.store.vehicle_rows(tenant.id)
    assert sorted(v["wialon_unit_id"] for v in vehicles) == [601341078, 601364454]

    # Fiche véhicule complétée.
    dokker = next(v for v in vehicles if v["wialon_unit_id"] == 601341078)
    r = client.post(f"/admin/clients/kouassi/vehicules/{dokker['id']}", data={
        "csrf": csrf, "label": "4868 LL 01 · DOKKER", "plate": "4868 LL 01", "fuel_type": "super",
        "tank_capacity_l": "60", "fuel_reference_l_100km": "7,2", "fuel_reference_l_h": "1.2",
        "fuel_control": "km_heure", "wialon_unit_id": "601341078", "active": "1"}, follow_redirects=False)
    assert r.headers["location"].endswith("ok=vehicule#vehicules")
    v = deps.store.get_vehicle(tenant.id, dokker["id"])
    assert (v.label, v.plate, v.fuel_type, v.tank_capacity_l, v.fuel_reference_l_100km, v.fuel_control) == (
        "4868 LL 01 · DOKKER", "4868 LL 01", "super", 60.0, 7.2, "km_heure")
    bad = client.post(f"/admin/clients/kouassi/vehicules/{dokker['id']}",
                      data={"csrf": csrf, "fuel_control": "n'importe quoi"}, follow_redirects=False)
    assert bad.headers["location"].endswith("err=champ#vehicules")

    # Chauffeur : lien d'activation affiché avec le nom du bot, utilisable par l'agent.
    client.post("/admin/clients/kouassi/chauffeurs", data={"csrf": csrf, "full_name": "KOUAKOU BRUNO",
                                                           "vehicle_id": str(dokker["id"])})
    page = client.get("/admin/clients/kouassi").text
    code = re.search(r"https://t\.me/kouassi_flotte_bot\?start=([\w-]+)", page)[1]
    driver = deps.store.link_driver(tenant.id, code, user_id=42, chat_id=42)
    assert driver is not None and driver.vehicle_id == dokker["id"]
    assert TOKEN not in page and "jeton-wialon" not in page
    # Double envoi du formulaire : pas de second chauffeur.
    r = client.post("/admin/clients/kouassi/chauffeurs", data={"csrf": csrf, "full_name": "Kouakou Bruno"},
                    follow_redirects=False)
    assert r.headers["location"].endswith("err=chauffeur_existe#chauffeurs")
    # Chauffeur désactivé : pas de nouveau lien.
    client.post(f"/admin/clients/kouassi/chauffeurs/{driver.id}", data={"csrf": csrf, "active": ""})
    r = client.post(f"/admin/clients/kouassi/chauffeurs/{driver.id}/lien", data={"csrf": csrf},
                    follow_redirects=False)
    assert r.headers["location"].endswith("err=chauffeur_inactif#chauffeurs")

    # Un seuil vidé revient à la valeur par défaut.
    client.post("/admin/clients/kouassi/parametres", data={"csrf": csrf, "name": "Transports Kouassi",
                                                          "timezone": "Africa/Abidjan", "fuel_gap": ""})
    assert "fuel_gap_ratio" not in deps.store.get_tenant("kouassi").settings["rules"]

    # Le même bot ne peut pas servir un second client.
    client.post("/admin/clients", data={"csrf": csrf, "slug": "autre", "name": "Autre client"})
    r = client.post("/admin/clients/autre/telegram", data={"csrf": csrf, "token": TOKEN}, follow_redirects=False)
    assert r.headers["location"].endswith("err=telegram_pris")

    overview = client.get("/admin").text
    assert "Transports Kouassi" in overview and "@kouassi_flotte_bot" in overview


def test_un_admin_ne_voit_pas_les_jetons_d_un_client_sans_cle(admin_app):
    client, deps, _ = admin_app
    tenant = deps.store.get_tenant("kouassi") or deps.store.get_tenant("falcon")
    other = Runtime(deps.runtime.store, Vault("une-autre-cle-maitresse-0000000"))
    if deps.store.get_secret(tenant.id, "telegram_bot_token"):
        from falcon_fleet.vault import VaultError
        with pytest.raises(VaultError):
            other.secret(tenant, "telegram_bot_token")


def test_webhook_refuse_rien_n_est_enregistre_et_jeton_absent_des_journaux(admin_app, caplog):
    client, deps, _ = admin_app
    csrf = login(client)
    client.post("/admin/clients", data={"csrf": csrf, "slug": "webhook-ko", "name": "Webhook KO"})

    class BrokenBot(FakeBot):
        def get_me(self):
            return {"username": "bot_sans_webhook"}

        def set_webhook(self, url, secret):
            raise RuntimeError(f"https://api.telegram.org/bot{TOKEN}/setWebhook injoignable")

    deps.telegram_factory = BrokenBot
    try:
        r = client.post("/admin/clients/webhook-ko/telegram", data={"csrf": csrf, "token": TOKEN},
                        follow_redirects=False)
    finally:
        deps.telegram_factory = FakeBot
    assert r.headers["location"].endswith("err=webhook")
    tenant = deps.store.get_tenant("webhook-ko")
    assert deps.store.get_secret(tenant.id, "telegram_bot_token") is None
    assert deps.store.tenant_row("webhook-ko")["telegram_bot_username"] is None
    assert TOKEN not in caplog.text


def test_import_rattache_un_vehicule_saisi_a_la_main(admin_app):
    client, deps, _ = admin_app
    csrf = login(client)
    client.post("/admin/clients", data={"csrf": csrf, "slug": "manuel", "name": "Saisie manuelle"})
    tenant = deps.store.get_tenant("manuel")
    vid = deps.store.add_vehicle(tenant.id, "SUZUKI")
    assert deps.store.import_vehicle(tenant.id, "SUZUKI", 601364454) is True
    assert deps.store.import_vehicle(tenant.id, "SUZUKI", 601364454) is False
    rows = deps.store.vehicle_rows(tenant.id)
    assert [(r["id"], r["wialon_unit_id"]) for r in rows] == [(vid, 601364454)]


def test_saisie_des_entretiens(admin_app):
    client, deps, _ = admin_app
    csrf = login(client)
    client.post("/admin/clients", data={"csrf": csrf, "slug": "garage", "name": "Garage"})
    tenant = deps.store.get_tenant("garage")
    vid = deps.store.add_vehicle(tenant.id, "GREAT WALL")
    deps.store.update_vehicle(tenant.id, vid, {"odometer_km": 48_200})

    def post(path, **data):
        return client.post(f"/admin/clients/garage/{path}", data={"csrf": csrf, **data},
                           follow_redirects=False).headers["location"]

    assert post("entretiens", vehicle_id=str(vid), operation="Vidange").endswith("err=entretien#entretiens")
    assert post("entretiens", vehicle_id=str(vid), operation="Vidange", interval_km="5000",
                last_done_on="31/02/2026").endswith("err=entretien#entretiens")
    assert post("entretiens", vehicle_id=str(vid), operation="Vidange", interval_km="5 000",
                interval_months="6", last_done_km="45000", last_done_on="15/10/2026").endswith("ok=entretien#entretiens")
    [row] = deps.store.maintenance_rows(tenant.id)
    assert (row["interval_km"], row["interval_months"], float(row["last_done_km"])) == (5000, 6, 45000)
    page = client.get("/admin/clients/garage").text
    assert "à 50 000 km (dans 1 800 km) ou le 15/04/2027" in page

    # Vidange faite : nouveau point de départ.
    assert post(f"entretiens/{row['id']}", operation="Vidange", interval_km="5000", interval_months="6",
                last_done_km="50100", last_done_on="02/12/2026").endswith("ok=entretien#entretiens")
    [plan] = deps.store.maintenance_plans(tenant.id)
    assert plan.last_done_km == 50100 and plan.current_km == 48200
    assert post(f"entretiens/{row['id']}/supprimer").endswith("ok=entretien_supprime#entretiens")
    assert deps.store.maintenance_rows(tenant.id) == []


def test_consommation_claude_budget_quota_et_simulateur(admin_app):
    from datetime import datetime, timezone

    from falcon_fleet.extraction import Usage
    client, deps, admin_dsn = admin_app
    csrf = login(client)
    client.post("/admin/clients", data={"csrf": csrf, "slug": "conso-a", "name": "Conso A"})
    client.post("/admin/clients", data={"csrf": csrf, "slug": "conso-b", "name": "Conso B"})
    a, b = deps.store.get_tenant("conso-a"), deps.store.get_tenant("conso-b")
    deps.store.add_vehicle(a.id, "DOKKER")

    # Quota attribué dans la fiche du client.
    page = client.get("/admin/clients/conso-a").text
    assert 'name="ai_quota"' in page
    r = client.post("/admin/clients/conso-a/parametres", data={"csrf": csrf, "name": "Conso A", "timezone": "Africa/Abidjan",
                                                               "ai_quota": "10"}, follow_redirects=False)
    assert r.headers["location"].endswith("ok=parametres")
    assert deps.store.get_tenant("conso-a").settings["ai_quota_readings"] == 10

    for _ in range(8):
        deps.store.record_ai_usage(a.id, Usage("claude-opus-5-5", 4000, 2000), purpose="recu_carburant", ok=True)
    deps.store.record_ai_usage(a.id, Usage("claude-opus-4-8", 4000, 2000, fallback=True), purpose="lecture", ok=False)
    month = datetime.now(timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    assert deps.store.count_ai_usage(a.id, month) == 9
    assert deps.store.count_ai_usage(b.id, month) == 0          # Row Level Security : chaque client ses lignes

    page = client.get("/admin/consommation").text
    assert 'action="/admin/logout" class="logout"' in page
    assert "Consommation Agent Bot" in page and "Conso A" in page and "Conso B" in page
    assert "90 %" in page and "sur 10" in page and "illimité" in page
    assert "Reçus carburant" in page and "modèle de secours" in page
    assert "fixez un budget mensuel" in page

    # Budget et taux de change enregistrés ; le reste du budget s'affiche.
    assert client.post("/admin/consommation", data={"csrf": "faux", "budget": "50", "rate": "600"}).status_code == 403
    r = client.post("/admin/consommation", data={"csrf": csrf, "budget": "50", "rate": "610"}, follow_redirects=False)
    assert r.headers["location"] == "/admin/consommation?ok=parametres"
    assert deps.store.platform_settings() == {"claude_budget_usd": 50.0, "usd_fcfa": 610.0}
    page = client.get("/admin/consommation").text
    assert "Reste du budget" in page and "sur 50,00 $" in page and 'class="meter"' in page

    # Simulateur : 20 véhicules x 16 lectures x 0,06 $ = 19,20 $ par mois.
    page = client.get("/admin/consommation?flotte=20&lectures=16&cout=0.06&marge=100").text
    assert "320" in page and "19,20 $" in page
    assert "11\u202f712 F" in page and "140\u202f544 F par an" in page
    # Prix conseillé par véhicule : 16 x 0,06 $ x 2 x 610 F = 1 171 F.
    assert "1\u202f171 F" in page
    assert client.get("/admin/consommation?flotte=abc&cout=-3").status_code == 200   # valeurs farfelues ignorées


def test_page_erreurs_cause_exacte_et_place_dans_la_base(admin_app):
    """15/12 : « problème technique » sur les photos sans accès aux journaux de Render ; la cause exacte
    et la place occupée dans la base se lisent dans /admin/erreurs."""
    from falcon_fleet import admin_erreurs, erreurs
    client, deps, admin_dsn = admin_app
    assert client.get("/admin/erreurs", follow_redirects=False).status_code in (302, 303, 401, 403)
    login(client)
    t = deps.store.get_tenant("falcon")
    deps.store.audit(t.id, "agent", "traitement_echec", "message", None,
                     {"erreur": "BadRequestError: credit balance is too low", "photo": True})
    try:
        raise RuntimeError("could not extend file because project size limit (512 MB) has been exceeded")
    except RuntimeError as err:
        erreurs.record("message (falcon)", err)
    page = client.get("/admin/erreurs").text
    assert "credit balance is too low" in page and "Message non traité" in page
    assert "project size limit" in page and "message (falcon)" in page
    usage = deps.store.storage_usage()
    assert usage["database_bytes"] > 1024 * 1024 and any(f["client"] == t.name for f in usage["files"])
    assert f"Base de données : <strong>{admin_erreurs._mo(usage['database_bytes'])}</strong>" in page


def test_branchement_du_bot_visible_et_rebranchable(admin_app):
    """20/12 : bot muet car Telegram envoyait ses messages à un autre service ; /admin/erreurs le montre
    et le rebranche."""
    client, deps, _ = admin_app
    csrf = login(client)
    client.post("/admin/clients", data={"csrf": csrf, "slug": "branche", "name": "Client branché"})
    t = deps.store.get_tenant("branche")
    secret = "secret-du-webhook"
    deps.store.set_secret(t.id, "telegram_bot_token", deps.vault.encrypt(TOKEN))
    deps.store.set_secret(t.id, "telegram_webhook_secret", deps.vault.encrypt(secret))
    ailleurs = {"url": "https://falcon-station-pro.onrender.com/telegram/fcs/webhook", "pending_update_count": 7,
                "last_error_date": 1766200000, "last_error_message": "Wrong response from the webhook: 403 Forbidden"}
    FakeBot.webhook_info = lambda self: ailleurs
    try:
        page = client.get("/admin/erreurs").text
        assert "pas branché sur ce service" in page and "falcon-station-pro.onrender.com" in page
        assert "Wrong response from the webhook: 403 Forbidden" in page and "en attente chez Telegram : 7" in page
        r = client.post("/admin/erreurs/rebrancher/branche", data={"csrf": csrf}, follow_redirects=False)
        assert r.headers["location"] == "/admin/erreurs?bot=ok"
        assert FakeBot.instances[-1].webhooks[-1] == ("https://flotte.example/telegram/branche/webhook", secret)
        FakeBot.webhook_info = lambda self: {"url": "https://flotte.example/telegram/branche/webhook",
                                             "pending_update_count": 0}
        assert "branché sur ce service" in client.get("/admin/erreurs").text
        assert client.post("/admin/erreurs/rebrancher/branche", data={"csrf": "faux"}).status_code == 403
    finally:
        del FakeBot.webhook_info
