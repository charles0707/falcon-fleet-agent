from fastapi.testclient import TestClient

from falcon_fleet import config
from falcon_fleet.app import create_app
from falcon_fleet.store import MemoryStore


class FakeSender:
    def __init__(self):
        self.sent = []

    def send_message(self, chat_id, text):
        self.sent.append((chat_id, text))
        return {}


def _client(monkeypatch, secret="s3cret"):
    if secret:
        monkeypatch.setenv("JOBS_SECRET", secret)
    else:
        monkeypatch.delenv("JOBS_SECRET", raising=False)
    store = MemoryStore()
    store.add_tenant("falcon", "FALCON")
    calls = []
    app = create_app(store, agent_for=lambda t: None, senders=lambda: calls.append(1) or {})
    return TestClient(app), calls


def test_alertes_du_jour_exigent_le_secret(monkeypatch):
    client, calls = _client(monkeypatch)
    assert client.post("/jobs/daily").status_code == 403
    assert client.post("/jobs/daily", headers={"Authorization": "Bearer faux"}).status_code == 403
    assert calls == []
    assert client.post("/jobs/daily", headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert calls == [1]


def test_alertes_refusees_sans_secret_configure(monkeypatch):
    client, calls = _client(monkeypatch, secret=None)
    assert client.post("/jobs/daily", headers={"Authorization": "Bearer "}).status_code == 403
    assert calls == []


def test_url_applicative_derivee_de_l_admin():
    url = config.app_url_from_admin(
        "postgresql://owner:pw@ep-x.eu-central-1.aws.neon.tech/neondb?sslmode=require", "a/b@c")
    assert url == "postgresql://falcon_app:a%2Fb%40c@ep-x.eu-central-1.aws.neon.tech/neondb?sslmode=require"


def test_database_url_prioritaire(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://falcon_app:x@h/db")
    assert config.database_url() == "postgresql://falcon_app:x@h/db"
    monkeypatch.delenv("DATABASE_URL")
    monkeypatch.setenv("ADMIN_DATABASE_URL", "postgresql://owner:pw@h:5432/db")
    monkeypatch.setenv("FALCON_APP_PASSWORD", "p")
    assert config.database_url() == "postgresql://falcon_app:p@h:5432/db"


def test_clients_a_creer(monkeypatch):
    monkeypatch.setenv("SEED_TENANTS", "falcon:FALCON, autre:Autre client")
    assert config.tenants_to_seed() == [("falcon", "FALCON"), ("autre", "Autre client")]


def test_secret_webhook_compatible_telegram(monkeypatch):
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET__FALCON", "abc_DEF-123")
    assert config.telegram_webhook_secret("falcon") == "abc_DEF-123"
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET__FALCON", "a+b/c=")
    s = config.telegram_webhook_secret("falcon")
    assert len(s) == 64 and s.isalnum()


def test_rattrapage_lance_seulement_par_une_requete_reconnue(monkeypatch):
    """Une requête anonyme ne lance pas la tournée du jour ; un message Telegram authentifié, oui."""
    import time

    from falcon_fleet import app as app_mod
    started = []
    monkeypatch.setattr(app_mod, "_safe_daily", lambda *a: started.append(a[-1]))
    store = MemoryStore()
    store.add_tenant("falcon", "FALCON")
    client = TestClient(create_app(store, agent_for=lambda t: None, senders=lambda: {},
                                   webhook_secret=lambda t: "wh"))
    assert client.get("/health").status_code == 200
    assert client.post("/telegram/falcon/webhook", json={}).status_code == 403
    time.sleep(0.1)
    assert started == []
    r = client.post("/telegram/falcon/webhook", json={"update_id": 1},
                    headers={"X-Telegram-Bot-Api-Secret-Token": "wh"})
    assert r.status_code == 200
    for _ in range(40):
        if started:
            break
        time.sleep(0.05)
    assert started == ["visite"]
