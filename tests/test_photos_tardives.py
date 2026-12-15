"""Photos du tableau de bord envoyées après coup (plein du matin envoyé à midi) : datées par le GPS,
sans fausse alerte, et reçu manuscrit sans heure rattaché au moment du plein."""

from datetime import date, datetime, timedelta, timezone

from falcon_fleet.controls import Sample

from test_agent import DRIVER_CHAT, REFERENT, FakeReader, activated, world  # noqa: F401
from test_releves import at, reader, reading

DAY = datetime(2026, 12, 15, tzinfo=timezone.utc)   # Abidjan = UTC
H = lambda h, m=0: DAY + timedelta(hours=h, minutes=m)   # noqa: E731


class Journee:
    """Hier soir garé à 5 000 km Wialon ; ce matin 20 km jusqu'à la station (arrêt 8 h 00 - 8 h 20),
    puis 60 km jusqu'à midi."""
    PTS = [(H(-6), 5000, 0), (H(7, 30), 5000, 0), (H(7, 45), 5010, 40), (H(8), 5020, 0), (H(8, 10), 5020, 0),
           (H(8, 20), 5020, 0), (H(9), 5050, 50), (H(11), 5080, 0)]

    def samples(self, unit_id, start, end):
        return [Sample(at=t, mileage_km=km, speed_kmh=v) for t, km, v in self.PTS if start <= t <= end]


def _setup(world, photo_reader):
    store, tenant, vehicle, _ = world
    vehicle.wialon_unit_id, vehicle.tank_capacity_l = 1001, 50
    reading(store, tenant, vehicle, H(-6), 168_307, 30)                  # relevé d'hier soir
    agent, tg = activated(world, photo_reader)
    agent.telemetry = Journee()
    return agent, tg


def test_photos_avant_et_apres_le_plein_envoyees_a_midi(world):
    store, tenant, vehicle, _ = world
    agent, tg = _setup(world, reader(odometer_km=168_327.0, fuel_level_pct=20))
    agent.handle(tenant, at(1, H(11, 10), "avant"))
    agent.reader = reader(odometer_km=168_327.0, fuel_level_pct=95)
    agent.handle(tenant, at(2, H(11, 11), "apres"))
    avant, apres = store.readings[-2:]
    assert avant["recorded"] and apres["recorded"]
    assert avant["read_at"] == H(8, 20) and apres["read_at"] == H(8, 22)   # moment du plein, ordre gardé
    assert avant["sent_at"] == H(11, 10)
    assert not tg.texts(REFERENT)                                        # aucune fausse alerte
    assert "Relevé du 15/12/2026 à 08:20" in tg.texts(DRIVER_CHAT)[-2]
    assert "retrouvée grâce au GPS" in tg.texts(DRIVER_CHAT)[-1]

    # Reçu manuscrit : la date, pas d'heure. Le plein est placé au moment des photos.
    agent.reader = FakeReader(date=date(2026, 12, 15), receipt_time=None, liters=37.0, amount_fcfa=30_000)
    agent.handle(tenant, at(3, H(11, 12), "recu"))
    [(_, _, e)] = store.expenses
    assert e.receipt_time.strftime("%H:%M") == "08:21"
    assert e.odometer_km == 168_327 and e.full_tank is True
    assert e.status != "a_verifier"


def test_photo_du_moment_reste_datee_de_son_envoi(world):
    store, tenant, vehicle, _ = world
    agent, tg = _setup(world, reader(odometer_km=168_387.0, fuel_level_pct=60))
    agent.handle(tenant, at(1, H(11, 5)))                                # 80 km GPS, 80 km au compteur
    assert store.readings[-1]["read_at"] == H(11, 5) and vehicle.odometer_km == 168_387


class Hier(Journee):
    """Le véhicule a roulé hier soir après la photo ; il n'a pas bougé depuis."""
    PTS = [(H(-20), 5000, 0), (H(-19), 5010, 0), (H(-18), 5080, 40), (H(11), 5080, 0)]


def test_photo_trop_ancienne_reste_signalee(world):
    store, tenant, vehicle, _ = world
    agent, tg = _setup(world, reader(odometer_km=168_317.0, fuel_level_pct=30))
    store.readings[-1]["read_at"] = H(-20)
    agent.telemetry = Hier()
    agent.handle(tenant, at(1, H(11, 5)))                                # compteur d'hier à 17 h (> 12 h)
    assert store.readings[-1]["recorded"] is False
    assert "le GPS compte 80 km" in tg.texts(REFERENT)[-1]


def test_heure_d_envoi_gardee_en_base(pg):
    import psycopg
    from falcon_fleet.store import PostgresStore
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        tid = c.execute("""INSERT INTO tenants (slug, name) VALUES ('tardives', 'Tardives') ON CONFLICT (slug)
                           DO UPDATE SET name = 'Tardives' RETURNING id""").fetchone()[0]
        vid = c.execute("INSERT INTO vehicles (tenant_id, label) VALUES (%s, 'DOKKER') RETURNING id",
                        (tid,)).fetchone()[0]
    store = PostgresStore(app_dsn)
    store.add_dashboard_reading(tid, {"vehicle_id": vid, "driver_id": None, "read_at": H(8, 20),
                                      "sent_at": H(11, 10), "odometer_km": 168_327, "fuel_level_pct": 95,
                                      "warning_lights": [], "file_key": None, "recorded": True})
    [r] = store.dashboard_readings(tid, vid, H(0), H(12))
    assert r["read_at"] == H(8, 20) and r["sent_at"] == H(11, 10)
