"""Autres dépenses payées avec l'avance carburant (hébergement, péage…) : le chauffeur déclare la part payée
avec l'avance sur son reçu, le référent l'accepte ; seules les parts acceptées sont déduites de l'avance."""

from datetime import date, datetime, timezone

from falcon_fleet.models import Expense

from test_agent import DRIVER_CHAT, REFERENT, FakeReader, msg, world  # noqa: F401
from test_boutons_telegram import buttons_agent, press

TODAY = datetime.now(timezone.utc).date()
HOTEL = dict(kind="recu_autre", summary="Hébergement, Hôtel du Lac", vendor="Hôtel du Lac", amount_fcfa=13_000,
             liters=None, date=date(2026, 12, 29))


def _setup(world, advance=True):
    store, tenant, vehicle, driver = world
    agent, tg = buttons_agent(world)
    if advance:
        a = store.add_advance(tenant.id, driver.id, 50_000, TODAY, "especes", REFERENT)
        store.set_advance_status(tenant.id, a, "confirmee")
        store.add_expense(tenant.id, Expense(category="carburant", vehicle_id=vehicle.id, driver_id=driver.id,
                                             spent_on=TODAY, amount_fcfa=42_000, liters=50))
    agent.reader = FakeReader(**HOTEL)
    return store, tenant, driver, agent, tg


def _codes(tg, chat):
    """Boutons du dernier message à boutons envoyé à `chat` : {libellé: code}."""
    rows = [r for c, _, r, _ in tg.alerts if c == chat and r][-1]
    return {label: code for label, code in (sum(rows, []) if isinstance(rows[0], list) else rows)}


def test_hebergement_paye_en_partie_avec_l_avance(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle(tenant, msg(1, photo="hotel"))
    assert "payé cette dépense avec votre avance carburant" in tg.texts(DRIVER_CHAT)[-1]
    codes = _codes(tg, DRIVER_CHAT)
    assert set(codes) == {"Tout : 8 000 FCFA", "Une partie", "Non"}          # au plus le reste à justifier
    assert all(len(c.encode()) <= 64 for c in codes.values())
    agent.handle_callback(tenant, press(codes["Une partie"], chat=DRIVER_CHAT))
    agent.handle(tenant, msg(2, text="9000"))                                  # plus que le reste
    assert "au plus 8 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle(tenant, msg(3, text="3 000"))
    assert "3 000 FCFA payés avec l'avance" in tg.texts(DRIVER_CHAT)[-1]
    [(_, ask, rows, photo)] = [a for a in tg.alerts if a[0] == REFERENT]
    assert "déclare avoir payé 3 000 FCFA avec son avance carburant : Autre dépense – Hôtel du Lac, reçu de " \
           "13 000 FCFA du 29/12/2026" in ask
    assert photo is not None                                                   # le reçu est joint
    assert agent._balance(tenant, driver.id).remaining == 8_000                # pas encore accepté
    agent.handle(tenant, msg(4, text="💰 Mon solde"))
    assert "Autres dépenses en attente d'accord du référent : 3 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]

    agent.handle_callback(tenant, press(_codes(tg, REFERENT)["✅ Oui, déduire"]))
    assert agent._balance(tenant, driver.id).remaining == 5_000
    assert "Merci : 3 000 FCFA déduits de l'avance de KOUAKOU BRUNO (Autre dépense – Hôtel du Lac" in tg.texts(REFERENT)[-1]
    assert "accepte de déduire 3 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]
    assert "Reste à justifier : 5 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle(tenant, msg(5, text="💰 Mon solde"))
    assert "3 000 FCFA d'autres dépenses acceptées par le référent" in tg.texts(DRIVER_CHAT)[-1]
    assert "monnaie rendue" not in tg.texts(DRIVER_CHAT)[-1].split("restant")[0]
    agent.handle_callback(tenant, press(codes["Tout : 8 000 FCFA"], chat=DRIVER_CHAT, message_id=90))
    assert "déjà déclarée" in tg.answers[-1]                                   # un reçu, une déclaration


def test_tout_puis_le_referent_corrige_ou_refuse(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle(tenant, msg(1, photo="hotel"))
    agent.handle_callback(tenant, press(_codes(tg, DRIVER_CHAT)["Tout : 8 000 FCFA"], chat=DRIVER_CHAT))
    other = _codes(tg, REFERENT)["✏️ Autre montant"]
    agent.handle_callback(tenant, press(other))
    assert "montant à déduire de l'avance" in tg.texts(REFERENT)[-1]
    agent.handle(tenant, msg(2, text="6000", user=REFERENT))
    assert agent._balance(tenant, driver.id).remaining == 2_000
    assert "6 000 FCFA déduits de l'avance de KOUAKOU BRUNO (déclaré : 8 000 FCFA)" in tg.texts(REFERENT)[-1]
    assert "accepte de déduire 6 000 FCFA de votre avance sur les 8 000 FCFA déclarés" in tg.texts(DRIVER_CHAT)[-1]

    agent.handle(tenant, msg(3, photo="hotel2"))                               # 2e reçu : le référent refuse
    agent.handle_callback(tenant, press(_codes(tg, DRIVER_CHAT)["Tout : 2 000 FCFA"], chat=DRIVER_CHAT,
                                        message_id=91))
    agent.handle_callback(tenant, press(_codes(tg, REFERENT)["❌ Non"], message_id=92))
    assert agent._balance(tenant, driver.id).remaining == 2_000
    assert "refuse de déduire 2 000 FCFA" in tg.texts(DRIVER_CHAT)[-1]


def test_non_et_sans_avance(world):
    store, tenant, driver, agent, tg = _setup(world)
    agent.handle(tenant, msg(1, photo="hotel"))
    agent.handle_callback(tenant, press(_codes(tg, DRIVER_CHAT)["Non"], chat=DRIVER_CHAT))
    assert "pas payée avec l'avance" in tg.answers[-1] + " ".join(tg.texts(DRIVER_CHAT)[-1:])
    assert not [a for a in tg.alerts if a[0] == REFERENT]
    assert agent._balance(tenant, driver.id).remaining == 8_000


def test_aucune_question_sans_avance_a_justifier(world):
    store, tenant, driver, agent, tg = _setup(world, advance=False)
    agent.handle(tenant, msg(1, photo="hotel"))
    assert not any("avance carburant" in t for t in tg.texts(DRIVER_CHAT))
    [(_, e)] = [(i, e) for t, i, e in store.expenses if e.category == "autre"]
    assert e.amount_fcfa == 13_000                                             # le reçu reste enregistré


def test_justificatifs_par_nature_en_base(pg):
    import psycopg
    from falcon_fleet.store import PostgresStore
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        tid = c.execute("""INSERT INTO tenants (slug, name) VALUES ('depav', 'Dépenses') ON CONFLICT (slug)
                           DO UPDATE SET name = 'Dépenses' RETURNING id""").fetchone()[0]
        did = c.execute("INSERT INTO drivers (tenant_id, full_name) VALUES (%s, 'KOUAKOU') RETURNING id",
                        (tid,)).fetchone()[0]
        eid = c.execute("""INSERT INTO expenses (tenant_id, driver_id, category, spent_on, amount_fcfa, vendor)
                           VALUES (%s, %s, 'autre', '2026-12-29', 13000, 'Hôtel') RETURNING id""",
                        (tid, did)).fetchone()[0]
    store = PostgresStore(app_dsn)
    since = date(2026, 12, 1)
    money = store.add_advance_return(tid, did, 2000, date(2026, 12, 30))
    spend = store.add_advance_return(tid, did, 3000, date(2026, 12, 30), kind="depense", expense_id=eid,
                                     label="Hébergement")
    assert store.spend_for_expense(tid, eid)["id"] == spend
    assert store.returned_fcfa(tid, did, since, "en_attente") == 5000
    assert store.returned_fcfa(tid, did, since, "en_attente", kind="depense") == 3000
    store.decide_advance_return(tid, spend, "confirmee", 900)
    store.decide_advance_return(tid, money, "contestee", 900)
    assert store.justified_fuel_fcfa(tid, did, since) == 3000
    assert store.advance_return(tid, spend)["kind"] == "depense"
    _, e = store.find_expense(tid, str(eid))
    assert (e.vendor, e.category) == ("Hôtel", "autre")
