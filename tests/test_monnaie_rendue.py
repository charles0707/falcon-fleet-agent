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


def _referent_codes(tg):
    """Boutons de la dernière question de monnaie posée au référent : {libellé: code}."""
    rows = [r for c, _, r, _ in tg.alerts if c == REFERENT][-1]
    return {label: code for label, code in (sum(rows, []) if isinstance(rows[0], list) else rows)}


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
    codes = _referent_codes(tg)
    yes, no = codes["✅ Oui, reçue"], codes["❌ Non"]
    assert codes["✏️ Autre montant"].startswith("rm:a:")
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
    no = _referent_codes(tg)["❌ Non"]
    agent.handle_callback(tenant, press(no))
    assert agent._balance(tenant, driver.id).remaining == 8_000
    assert "ne pas avoir reçu les 5 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]


def test_seul_un_referent_confirme(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle_callback(tenant, press("rd:m:3000", chat=DRIVER_CHAT))
    yes = _referent_codes(tg)["✅ Oui, reçue"]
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
    other = store.add_advance_return(tid, did, 5000, date(2026, 12, 30))      # « Autre montant » : 3 000 reçus
    assert store.decide_advance_return(tid, other, "confirmee", 900, amount=3000)
    row = store.advance_return(tid, other)
    assert (row["amount_fcfa"], float(row["declared_fcfa"])) == (3000, 5000)
    assert store.advance_return(tid, rid)["declared_fcfa"] is None


def test_retour_refuse_s_il_depasse_le_reste_au_moment_de_confirmer(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle_callback(tenant, press("rd:m:8000", chat=DRIVER_CHAT))
    store.add_expense(tenant.id, Expense(category="carburant", vehicle_id=None, driver_id=driver.id,
                                         spent_on=TODAY, amount_fcfa=5_000, liters=6))   # reçu compté entre-temps
    yes = _referent_codes(tg)["✅ Oui, reçue"]
    agent.handle_callback(tenant, press(yes))
    assert "dépasse ce qui reste à justifier (3 000 FCFA)" in tg.texts(REFERENT)[-1]
    assert agent._balance(tenant, driver.id).remaining == 3_000


def test_le_referent_tape_le_montant_recu(world):
    """« Autre montant » : seule la somme réellement reçue est déduite ; le chauffeur est prévenu de l'écart."""
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle_callback(tenant, press("rd:m:8000", chat=DRIVER_CHAT))
    other = _referent_codes(tg)["✏️ Autre montant"]
    agent.handle_callback(tenant, press(other))
    assert "réellement reçu" in tg.texts(REFERENT)[-1] and "déclaré : 8 000 FCFA" in tg.texts(REFERENT)[-1]
    agent.handle(tenant, msg(1, text="9000", user=REFERENT))                # plus que le reste à justifier
    assert "dépasse ce qui reste à justifier" in tg.texts(REFERENT)[-1]
    assert store.advance_return(tenant.id, _return_id(other))["status"] == "en_attente"
    agent.handle_callback(tenant, press(other, message_id=81))
    agent.handle(tenant, msg(2, text="6 000 F", user=REFERENT))
    assert "6 000 FCFA reçus de KOUAKOU BRUNO (déclaré : 8 000 FCFA)" in tg.texts(REFERENT)[-1]
    assert "reçu 6 000 FCFA sur les 8 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]
    assert "Reste à justifier : 2 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]
    assert agent._balance(tenant, driver.id).remaining == 2_000
    row = store.advance_return(tenant.id, _return_id(other))
    assert (row["status"], row["amount_fcfa"], row["declared_fcfa"]) == ("confirmee", 6_000, 8_000)
    agent.handle_callback(tenant, press(_referent_codes(tg)["✅ Oui, reçue"], message_id=82))
    assert "déjà été traité" in tg.answers[-1] and agent._balance(tenant, driver.id).remaining == 2_000


def test_autre_montant_zero_vaut_non_et_saisie_abandonnee(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle_callback(tenant, press("rd:m:8000", chat=DRIVER_CHAT))
    other = _referent_codes(tg)["✏️ Autre montant"]
    agent.handle_callback(tenant, press(other))
    agent.handle(tenant, msg(1, text="📊 Soldes des avances", user=REFERENT))   # autre chose : la question revient
    assert any("déclare vous avoir rendu 8 000 FCFA" in t for c, t, _, _ in tg.alerts if c == REFERENT)
    assert store.advance_return(tenant.id, _return_id(other))["status"] == "en_attente"
    agent.handle_callback(tenant, press(_referent_codes(tg)["✏️ Autre montant"], message_id=83))
    agent.handle(tenant, msg(2, text="0", user=REFERENT))
    assert store.advance_return(tenant.id, _return_id(other))["status"] == "contestee"
    assert agent._balance(tenant, driver.id).remaining == 8_000
    assert "ne pas avoir reçu les 8 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]


def _return_id(code):
    import uuid
    return uuid.UUID(hex=code.rsplit(":", 1)[-1])
