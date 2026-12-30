from datetime import datetime, time, timezone

from falcon_fleet import keepalive


def test_plage_par_defaut_et_desactivation():
    assert keepalive.window(None) == (time(6), time(21))
    assert keepalive.window("off") is None and keepalive.window("n'importe quoi") is None
    assert keepalive.window("") is None   # vide explicite = désactivé
    assert keepalive.window("06:00+01:00-21:00") == (time(6), time(21))   # décalage ignoré, pas de plantage
    assert keepalive.window("22:00-02:00") == (time(22), time(2))


def test_dans_la_plage_heure_d_abidjan():
    w = keepalive.window(None)
    at = lambda h, m=0: datetime(2026, 12, 21, h, m, tzinfo=timezone.utc)   # Abidjan = UTC
    assert keepalive.in_window(at(6), w) and keepalive.in_window(at(20, 59), w)
    assert not keepalive.in_window(at(21), w) and not keepalive.in_window(at(3), w)
    nuit = keepalive.window("22:00-02:00")
    assert keepalive.in_window(at(23), nuit) and keepalive.in_window(at(1), nuit) and not keepalive.in_window(at(12), nuit)


def test_rien_sans_adresse_publique_ou_si_desactive():
    assert keepalive.start(None) is None
    assert keepalive.start("https://flotte.example", "off") is None


def test_appelle_sa_propre_adresse(monkeypatch):
    import threading
    calls, done = [], threading.Event()

    class FakeClient:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, url):
            calls.append(url)
            done.set()

    monkeypatch.setattr(keepalive, "EVERY_S", 0.01)
    monkeypatch.setattr(keepalive.httpx, "Client", FakeClient)
    th = keepalive.start("https://flotte.example/", "00:00-00:00")   # plage de 24 h : appel dès le démarrage
    assert done.wait(2)
    th.stop.set()
    th.join(2)
    assert calls[0] == "https://flotte.example/health"


def test_attente_jusqu_a_l_ouverture_de_la_plage():
    """Hors plage à 05:56 : prochain appel à 06:00, pas à 06:06 (Render dort à 15 minutes)."""
    w = keepalive.window("06:00-21:00")
    at = lambda h, m=0: datetime(2026, 12, 21, h, m, tzinfo=timezone.utc)
    assert keepalive.next_wait(at(5, 56), w) == 240
    assert keepalive.next_wait(at(12), w) == keepalive.EVERY_S
    assert keepalive.next_wait(at(23), w) == keepalive.EVERY_S   # ouverture lointaine : revérifier dans 10 min
