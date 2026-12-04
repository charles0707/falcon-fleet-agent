"""Charte de l'interface : police servie par le service, autorisée par la politique de contenu."""

from fastapi.testclient import TestClient

from falcon_fleet import ui
from falcon_fleet.app import create_app
from falcon_fleet.espace import HEADERS
from falcon_fleet.store import MemoryStore


def test_police_servie_et_autorisee():
    client = TestClient(create_app(MemoryStore(), lambda t: None))
    r = client.get("/fonts/plex-sans-400.woff2")
    assert r.status_code == 200 and r.headers["content-type"] == "font/woff2" and r.content[:4] == b"wOF2"
    assert "immutable" in r.headers["cache-control"]
    assert client.get("/fonts/..%2Fapp.py").status_code == 404
    assert client.get("/fonts/autre.woff2").status_code == 404
    assert "font-src 'self'" in HEADERS["Content-Security-Policy"]
    assert "/fonts/plex-sans-600.woff2" in ui.LIGHT_CSS and "Charte FALCON (v2)" in ui.LIGHT_CSS


def test_logo_falcon_servi():
    client = TestClient(create_app(MemoryStore(), lambda t: None))
    for name in ("logo.png", "logo-blanc.png"):
        r = client.get(f"/marque/{name}")
        assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG"
    assert client.get("/marque/autre.png").status_code == 404
