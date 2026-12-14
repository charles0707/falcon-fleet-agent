"""Lieux de prise de carburant : réseau de la station, réseaux autorisés par client, position du plein."""

from datetime import datetime, time, timedelta

from test_controle_carburant import (DRIVER, REFERENT, UTC, FakeReader, FakeTelemetry, agent_for, m,  # noqa: F401
                                     world)

from falcon_fleet import stations
from falcon_fleet.controls import Sample


def test_reseaux_et_controle():
    s = {"fuel_networks": ["Afriq'Oil", "Petroci"]}
    assert stations.networks({"fuel_networks": "Afriq'Oil, , Petroci"}) == ["Afriq'Oil", "Petroci"]
    assert stations.network_of(stations.networks(s), "AFRIQ OIL", "Station Afriq Oil Yopougon") == "Afriq'Oil"
    assert stations.network_of(stations.networks(s), None, "PETROCI Marcory") == "Petroci"
    assert stations.check_network(s, "AFRIQ'OIL", None) == []
    [a] = stations.check_network(s, "TotalEnergies", "TotalEnergies Riviera 3")
    assert a.code == "station_hors_reseau" and "TotalEnergies Riviera 3" in a.text and "Afriq'Oil, Petroci" in a.text
    [a] = stations.check_network(s, None, None)
    assert a.code == "station_inconnue"
    assert stations.check_network({}, "TotalEnergies", None) == []          # aucun réseau imposé
    assert stations.label("Petroci", "PETROCI Marcory") == "PETROCI Marcory"
    assert stations.label("Ivoire Win", "Biafra-Piste") == "Ivoire Win · Biafra-Piste"


def test_position_au_moment_du_plein():
    at = datetime(2026, 11, 28, 14, 12, tzinfo=UTC)
    pts = [Sample(at - timedelta(minutes=20), 5.30, -4.00, 40), Sample(at - timedelta(minutes=2), 5.31, -4.01, 0),
           Sample(at + timedelta(minutes=6), 5.32, -4.02, 0), Sample(at + timedelta(minutes=15), 5.40, -4.10, 50)]
    assert stations.stop_position(pts, at) == (5.31, -4.01)
    assert stations.stop_position(pts, at + timedelta(minutes=5)) == (5.32, -4.02)
    assert stations.stop_position(pts, at + timedelta(minutes=5), before_only=True) == (5.31, -4.01)
    assert stations.stop_position([Sample(at)], at) is None


def test_plein_hors_reseau_a_verifier_et_localise(world):
    store, tenant, vehicle, driver = world
    tenant.settings["fuel_networks"] = ["Afriq'Oil"]
    at = datetime(2026, 11, 28, 14, 12, tzinfo=tenant.tz)
    pts = [Sample(at - timedelta(minutes=3), 5.3561, -4.0083, 0), Sample(at + timedelta(minutes=20), 5.4, -4.1, 45)]
    agent, tg = agent_for(store, FakeReader(vendor="TotalEnergies Riviera 3", station_brand="TotalEnergies",
                                            station_place="Riviera 3", receipt_time=time(14, 12)),
                          telemetry=FakeTelemetry(pts))
    agent.handle(tenant, m(1, photo="p1"))
    e = store.expenses[0][2]
    assert e.status == "a_verifier" and [a["code"] for a in e.anomalies] == ["station_hors_reseau"]
    assert (e.station_brand, e.station_place, e.station_lat, e.station_lon, e.station_located) == \
        ("TotalEnergies", "Riviera 3", 5.3561, -4.0083, "recu")
    alert = tg.texts(REFERENT)[-1]
    assert "Station hors réseau" in alert and "Afriq'Oil" in alert


def test_plein_dans_le_reseau_compte_et_position_approx_sans_heure(world):
    store, tenant, vehicle, driver = world
    tenant.settings["fuel_networks"] = ["Afriq'Oil"]
    sent = datetime(2026, 11, 28, 15, tzinfo=UTC)
    pts = [Sample(sent - timedelta(minutes=40), 5.30, -4.00, 0), Sample(sent - timedelta(minutes=5), 5.35, -4.05, 30)]
    agent, tg = agent_for(store, FakeReader(vendor="AFRIQ OIL Yopougon", station_brand="Afriq Oil",
                                            receipt_time=None), telemetry=FakeTelemetry(pts))
    agent.handle(tenant, m(1, photo="p1"))
    e = store.expenses[0][2]
    assert not any(a["code"].startswith("station") for a in e.anomalies)
    assert (e.station_lat, e.station_lon, e.station_located) == (5.30, -4.00, "envoi")


# -- page Stations carburant (PostgreSQL) ------------------------------------------------------------------

import json  # noqa: E402

import pytest  # noqa: E402

psycopg = pytest.importorskip("psycopg")
from test_espace import _plain, connect, csrf_of, espace  # noqa: E402,F401


def test_page_stations(espace, pg):
    app, ids, _ = espace
    admin_dsn, _ = pg
    a = ids["espace-a"]
    today = datetime.now(UTC).date()
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        v1 = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s ORDER BY label LIMIT 1", (a,)).fetchone()[0]
        rows = [("AFRIQ OIL Yopougon", "Afriq'Oil", "Yopougon", 5.33, -4.08, 30, 22500, "enregistre", []),
                ("AFRIQ OIL Yopougon", "Afriq'Oil", "Yopougon", 5.33, -4.08, 20, 15000, "enregistre", []),
                ("TotalEnergies Riviera 3", "TotalEnergies", "Riviera 3", 5.36, -3.96, 25, 18750, "a_verifier",
                 [{"code": "station_hors_reseau", "texte": "hors réseau"}]),
                ("Shell Plateau", "Shell", "Plateau", None, None, 10, 7500, "rejete", [])]
        for vendor, brand, place, lat, lon, liters, amount, status, anomalies in rows:
            c.execute("""INSERT INTO expenses (tenant_id, vehicle_id, category, spent_on, amount_fcfa, liters, vendor,
                                               station_brand, station_place, station_lat, station_lon,
                                               station_located, status, anomalies)
                         VALUES (%s, %s, 'carburant', %s, %s, %s, %s, %s, %s, %s, %s, 'recu', %s, %s)""",
                      (a, v1, today, amount, liters, vendor, brand, place, lat, lon, status, json.dumps(anomalies)))
    lecture = connect(app, "espace-a", "direction@a.example")
    page = _plain(lecture.get("/espace/espace-a/stations").text)
    assert "Stations carburant" in page and "aucun réseau imposé" in page
    assert "AFRIQ OIL Yopougon" in page and "TotalEnergies Riviera 3" in page and "Shell" not in page   # rejeté exclu
    assert lecture.post("/espace/espace-a/stations/reseaux",
                        data={"csrf": csrf_of(lecture, "espace-a"), "reseaux": "Total"}).status_code == 403

    g = connect(app, "espace-a", "referent@a.example")
    r = g.post("/espace/espace-a/stations/reseaux", data={"csrf": csrf_of(g, "espace-a"), "reseaux": "Afriq'Oil"},
               follow_redirects=False)
    assert r.status_code == 303 and "ok=reseaux" in r.headers["location"]
    html = g.get("/espace/espace-a/stations").text
    page = _plain(html)
    assert "Hors réseau" in page and "25 L pris hors de Afriq" in page
    assert "hors réseau" in page and 'data-points="[' in html and "stations.js" in html
    csv = g.get(f"/espace/espace-a/stations.csv?mois={today:%Y-%m}")
    assert csv.status_code == 200 and "TotalEnergies Riviera 3" in csv.text and "hors réseau" in csv.text
    b = connect(app, "espace-b", "direction@b.example")
    assert "AFRIQ OIL" not in b.get("/espace/espace-b/stations").text      # cloisonnement
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute("DELETE FROM expenses WHERE tenant_id = %s AND station_brand IS NOT NULL", (a,))
        c.execute("UPDATE tenants SET settings = settings - 'fuel_networks' WHERE id = %s", (a,))


def test_csv_neutralise_les_formules():
    from falcon_fleet.espace_stations import _cell
    assert _cell("=cmd") == "'=cmd"
    assert _cell("Afriq'Oil") == "Afriq'Oil"
    assert _cell(None) == ""


def test_adresse_openstreetmap():
    import httpx

    from falcon_fleet import geocode
    station = {"category": "amenity", "type": "fuel", "name": "Afriq'Oil Koumassi",
               "address": {"amenity": "Afriq'Oil Koumassi", "suburb": "Koumassi Remblais", "city_district": "Koumassi",
                           "city": "Abidjan"}}
    assert geocode.place_from(station) == "Afriq'Oil Koumassi · Koumassi Remblais, Koumassi"
    assert geocode.place_from({"category": "highway", "address": {"road": "Boulevard VGE", "city": "Abidjan"}}) \
        == "Abidjan"
    assert geocode.place_from({"error": "Unable to geocode"}) is None
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=station)

    g = geocode.Nominatim("https://osm.test/reverse", httpx.Client(transport=httpx.MockTransport(handler)))
    g.http.headers["User-Agent"] = geocode.USER_AGENT
    assert g.place(5.2963, -3.9551) == "Afriq'Oil Koumassi · Koumassi Remblais, Koumassi"
    q = seen[0].url.params
    assert q["lat"] == "5.296300" and q["lon"] == "-3.955100" and q["format"] == "jsonv2"
    assert "FalconFleetAgent" in seen[0].headers["User-Agent"]


def test_lieu_des_pleins_depuis_le_gps(espace, pg):
    """Pleins sans position (historique Wialon) ou sans lieu (OpenStreetMap, ou plein voisin déjà connu)."""
    import psycopg

    from falcon_fleet.espace_store import EspaceStore
    from falcon_fleet.models import Tenant
    from test_espace import _plain, connect
    app, ids, _ = espace
    admin_dsn, app_dsn = pg
    a = ids["espace-a"]
    today = datetime.now(UTC).date()
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        v1 = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s ORDER BY label LIMIT 1", (a,)).fetchone()[0]
        c.execute("UPDATE vehicles SET wialon_unit_id = 777 WHERE id = %s", (v1,))
        ins = """INSERT INTO expenses (tenant_id, vehicle_id, category, spent_on, receipt_time, amount_fcfa, liters,
                                       vendor, station_lat, station_lon, station_place, status)
                 VALUES (%s, %s, 'carburant', %s, %s, 20000, 25, %s, %s, %s, %s, 'enregistre') RETURNING id"""
        # Les autres reçus de la base d'essai ne sont pas concernés par ce test.
        c.execute("UPDATE expenses SET station_lookup_at = now() WHERE station_lookup_at IS NULL")
        old = c.execute(ins, (a, v1, today, time(9, 0), "TICKET 1", None, None, None)).fetchone()[0]   # avant migr.
        near = c.execute(ins, (a, v1, today, None, "TICKET 2", 5.29631, -3.95512, None)).fetchone()[0]

    class Samples:
        def samples(self, unit, start, end):
            assert unit == 777
            mid = start + (end - start) / 2
            return [Sample(mid, 5.2963, -3.9551, 0)]

    class Geo:
        calls = 0

        def place(self, lat, lon):
            Geo.calls += 1
            return "Afriq'Oil Koumassi · Koumassi"

    store = EspaceStore(app_dsn)
    tenant = Tenant(a, "espace-a", "A", {})
    assert stations.locate_pending(store, Samples(), Geo(), tenant) == 2
    assert Geo.calls == 1                       # le 2e plein, à 2 m du 1er, reprend son lieu
    assert store.fuel_to_locate(a, 10) == []    # rien à refaire
    with psycopg.connect(admin_dsn) as c:
        rows = {r[0]: r[1:] for r in c.execute(
            "SELECT id, station_place, station_place_source, station_located, station_lat FROM expenses "
            "WHERE id IN (%s, %s)", (old, near))}
    assert rows[old] == ("Afriq'Oil Koumassi · Koumassi", "osm", "recu", 5.2963)
    assert rows[near][:2] == ("Afriq'Oil Koumassi · Koumassi", "osm")
    page = _plain(connect(app, "espace-a", "direction@a.example").get("/espace/espace-a/stations").text)
    assert "Afriq'Oil Koumassi · Koumassi (GPS)" in page.replace("&#39;", "'")
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute("DELETE FROM expenses WHERE id IN (%s, %s)", (old, near))
        c.execute("UPDATE vehicles SET wialon_unit_id = NULL WHERE id = %s", (v1,))
