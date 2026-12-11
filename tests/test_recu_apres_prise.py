"""Reçu envoyé après « Je prends le véhicule » : le véhicule pris vaut affectation, et une lettre mal lue
sur une plaque manuscrite (2196 HU 01 lue 2196HJ01) ne fait pas perdre le véhicule."""

from datetime import datetime, timezone

from test_agent import DRIVER_CHAT, FakeReader, activated, msg, world  # noqa: F401

from falcon_fleet.agent import _plate_close


def take(store, tenant, vehicle, driver):
    store.add_custody(tenant.id, {"vehicle_id": vehicle.id, "driver_id": driver.id,
                                  "taken_at": datetime(2026, 11, 29, 7, 30, tzinfo=timezone.utc)})


def test_plaque_a_une_lettre_pres():
    assert _plate_close("2196 HU 01", "2196HJ01")
    assert _plate_close("4868 LL 01", "4868-LL-01")
    assert not _plate_close("2196 HU 01", "2197HU01")      # un chiffre différent : autre véhicule
    assert not _plate_close("2196 HU 01", "2196HJ02")
    assert not _plate_close("2196 HU 01", "2196JJ01")      # deux lettres différentes


def test_recu_apres_prise_sans_affectation(world):
    """Cas réel du 10/12 : chauffeur sans affectation, véhicule pris la veille, plaque manuscrite mal lue."""
    store, tenant, _, driver = world
    cav = store.add_vehicle(tenant, "2196 HU 01 · CAV", plate="2196 HU 01")
    driver.vehicle_id = None
    take(store, tenant, cav, driver)
    agent, tg = activated(world, FakeReader(plate_seen="2196HJ01"))
    agent.handle(tenant, msg(photo="f1"))
    expense = store.expenses[0][2]
    assert expense.vehicle_id == cav.id
    assert "sans véhicule affecté" not in " ".join(t for _, t in tg.sent)
    assert "CAV" in tg.texts(DRIVER_CHAT)[0]


def test_recu_sans_plaque_va_sur_le_vehicule_pris(world):
    store, tenant, assigned, driver = world
    cav = store.add_vehicle(tenant, "2196 HU 01 · CAV", plate="2196 HU 01")
    take(store, tenant, cav, driver)
    agent, tg = activated(world, FakeReader(plate_seen=None))
    agent.handle(tenant, msg(photo="f1"))
    assert store.expenses[0][2].vehicle_id == cav.id


def test_lettre_douteuse_ne_choisit_pas_au_hasard(world):
    """Deux véhicules à une lettre près : on ne devine pas, le reçu reste sur le véhicule en main."""
    store, tenant, vehicle, driver = world
    store.add_vehicle(tenant, "2196 HU 01 · CAV", plate="2196 HU 01")
    store.add_vehicle(tenant, "2196 HV 01 · KIA", plate="2196 HV 01")
    agent, tg = activated(world, FakeReader(plate_seen="2196HJ01"))
    agent.handle(tenant, msg(photo="f1"))
    assert store.expenses[0][2].vehicle_id == vehicle.id
