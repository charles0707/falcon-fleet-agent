from datetime import datetime, time, timezone

from falcon_fleet import keepalive


def test_plage_par_defaut_et_desactivation():
    assert keepalive.window(None) == (time(6), time(21))
    assert keepalive.window("off") is None and keepalive.window("n'importe quoi") is None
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
    calls = []

    class FakeClient:
        def __init__(self, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, url):
            calls.append(url)
            th.stop.set()

    monkeypatch.setattr(keepalive, "EVERY_S", 0.01)
    monkeypatch.setattr(keepalive.httpx, "Client", FakeClient)
    th = keepalive.start("https://flotte.example/", "00:00-00:00")   # plage de 24 h
    th.join(2)
    assert calls == ["https://flotte.example/health"]
