"""Monnaie rendue au référent sur les avances carburant : déclarée par le chauffeur par boutons, comptée
une fois que le référent en confirme la réception."""

from datetime import date, datetime, timezone

from falcon_fleet.models import Expense

from test_agent import DRIVER_CHAT, REFERENT, msg, world  # noqa: F401
from test_boutons_telegram import buttons_agent, press

TODAY = datetime.now(timezone.utc).date()


def _setup(world):
    store, tenant, vehicle, driver = world
    agent, tg = buttons_agent(world)
    advance = store.add_advance(tenant.id, driver.id, 50_000, TODAY, "especes", REFERENT)
    store.set_advance_status(tenant.id, advance, "confirmee")
    store.add_expense(tenant.id, Expense(category="carburant", vehicle_id=vehicle.id, driver_id=driver.id,
                                         spent_on=TODAY, amount_fcfa=42_000, liters=50))
    return store, tenant, driver, agent, tg


def _buttons(tg, chat):
    return [b for c, _, rows, _ in tg.alerts if c == chat for b in
            (sum(rows, []) if rows and isinstance(rows[0], list) else rows)]


def test_le_chauffeur_rend_la_monnaie_et_le_referent_confirme(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle(tenant, msg(1, text="💰 Mon solde"))
    assert "8 000 FCFA restant à justifier" in tg.texts(DRIVER_CHAT)[-1]
    assert ("↩️ Rendre la monnaie", "rd:s:") in _buttons(tg, DRIVER_CHAT)
    agent.handle_callback(tenant, press("rd:s:", chat=DRIVER_CHAT))
    assert ("Tout : 8 000 FCFA", "rd:m:8000") in _buttons(tg, DRIVER_CHAT)
    agent.handle_callback(tenant, press("rd:m:8000", chat=DRIVER_CHAT, message_id=78))
    assert "8 000 FCFA rendus au référent" in tg.texts(DRIVER_CHAT)[-1]
    ask = [t for c, t, _, _ in tg.alerts if c == REFERENT][-1]
    assert "KOUAKOU BRUNO déclare vous avoir rendu 8 000 FCFA" in ask
    [yes, no] = [code for _, code in _buttons(tg, REFERENT)[-2:]]
    assert agent._balance(tenant, driver.id).remaining == 8_000          # pas encore compté

    agent.handle_callback(tenant, press(yes))
    assert agent._balance(tenant, driver.id).remaining == 0
    assert "déduits de son reste à justifier" in tg.texts(REFERENT)[-1]
    assert "Reste à justifier : 0 FCFA" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle_callback(tenant, press(no, message_id=79))               # second appui
    assert "déjà été traité" in tg.answers[-1] and agent._balance(tenant, driver.id).remaining == 0
    agent.handle(tenant, msg(2, text="💰 Mon solde"))
    assert "8 000 FCFA de monnaie rendue" in tg.texts(DRIVER_CHAT)[-1]


def test_autre_montant_tape_et_referent_conteste(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle_callback(tenant, press("rd:a:", chat=DRIVER_CHAT))
    agent.handle(tenant, msg(1, text="9000"))                             # plus que le reste
    assert "au plus 8 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle(tenant, msg(2, text="5 000"))
    assert "5 000 FCFA rendus au référent" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle(tenant, msg(3, text="💰 Mon solde"))
    assert "en attente de confirmation du référent : 5 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]
    no = [code for _, code in _buttons(tg, REFERENT)][-1]
    agent.handle_callback(tenant, press(no))
    assert agent._balance(tenant, driver.id).remaining == 8_000
    assert "ne pas avoir reçu les 5 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]


def test_seul_un_referent_confirme(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle_callback(tenant, press("rd:m:3000", chat=DRIVER_CHAT))
    yes = [code for _, code in _buttons(tg, REFERENT)][-2]
    agent.handle_callback(tenant, press(yes, chat=DRIVER_CHAT, message_id=80))   # le chauffeur lui-même
    assert agent._balance(tenant, driver.id).remaining == 8_000


def test_monnaie_rendue_en_base(pg):
    import psycopg
    from falcon_fleet.store import PostgresStore
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        tid = c.execute("""INSERT INTO tenants (slug, name) VALUES ('monnaie', 'Monnaie') ON CONFLICT (slug)
                           DO UPDATE SET name = 'Monnaie' RETURNING id""").fetchone()[0]
        did = c.execute("INSERT INTO drivers (tenant_id, full_name) VALUES (%s, 'KOUAKOU') RETURNING id",
                        (tid,)).fetchone()[0]
    store = PostgresStore(app_dsn)
    rid = store.add_advance_return(tid, did, 8000, date(2026, 12, 17))
    assert store.returned_fcfa(tid, did, date(2026, 12, 1)) == 0
    assert store.returned_fcfa(tid, did, date(2026, 12, 1), "en_attente") == 8000
    assert store.decide_advance_return(tid, rid, "confirmee", 900)
    assert not store.decide_advance_return(tid, rid, "contestee", 901)
    assert store.justified_fuel_fcfa(tid, did, date(2026, 12, 1)) == 8000
    assert store.advance_return(tid, rid)["amount_fcfa"] == 8000


def test_retour_refuse_s_il_depasse_le_reste_au_moment_de_confirmer(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle_callback(tenant, press("rd:m:8000", chat=DRIVER_CHAT))
    store.add_expense(tenant.id, Expense(category="carburant", vehicle_id=None, driver_id=driver.id,
                                         spent_on=TODAY, amount_fcfa=5_000, liters=6))   # reçu compté entre-temps
    yes = [code for _, code in _buttons(tg, REFERENT)][-2]
    agent.handle_callback(tenant, press(yes))
    assert "dépasse ce qui reste à justifier (3 000 FCFA)" in tg.texts(REFERENT)[-1]
    assert agent._balance(tenant, driver.id).remaining == 3_000
