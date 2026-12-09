"""Telegram sans commandes à taper : menu du référent et du chauffeur, avance carburant en quelques appuis,
reçus à vérifier, réponses Oui / Non du chauffeur par boutons."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import httpx

from falcon_fleet.models import Expense
from falcon_fleet.rules import Rules
from falcon_fleet.telegram import TelegramClient
from test_agent import DRIVER_CHAT, REFERENT, FakeReader, msg, world  # noqa: F401
from test_boutons_telegram import buttons_agent, press
from test_releves import T0, answer, at, reader


def say(m, text, chat=REFERENT):
    return replace(msg(m, text=text, user=chat), sent_at=datetime.now(timezone.utc))


def labels(buttons):
    rows = buttons if isinstance(buttons[0], list) else [buttons]
    return [label for row in rows for label, _ in row]


def code(buttons, label):
    rows = buttons if isinstance(buttons[0], list) else [buttons]
    return next(c for row in rows for lab, c in row if lab == label)


def last_buttons(tg, chat=REFERENT):
    return [a for a in tg.alerts if a[0] == chat][-1][2]


def test_menu_du_referent_et_aide_sans_commande(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world)
    agent.handle(tenant, say(1, "bonjour"))
    chat, menu = tg.menus[-1]
    assert chat == REFERENT and menu[0][0] == "💰 Donner une avance"
    agent.handle(tenant, say(2, "❓ Aide"))
    text = tg.texts(REFERENT)[-1]
    assert "« Donner une avance »" in text and "/avance" not in text and "/valider" not in text


def test_avance_donnee_en_trois_appuis(world):
    store, tenant, vehicle, driver = world
    agent, tg = buttons_agent(world)
    driver.telegram_user_id = driver.telegram_chat_id = DRIVER_CHAT
    agent.handle(tenant, say(1, "💰 Donner une avance"))
    assert tg.texts(REFERENT)[-1] == "À quel chauffeur remettez-vous l'avance carburant ?"
    agent.handle_callback(tenant, press(code(last_buttons(tg), "KOUAKOU BRUNO"), message_id=10))
    assert labels(last_buttons(tg))[:4] == ["10 000 FCFA", "20 000 FCFA", "30 000 FCFA", "50 000 FCFA"]
    agent.handle_callback(tenant, press(code(last_buttons(tg), "50 000 FCFA"), message_id=11))
    assert "Avance de 50 000 FCFA à KOUAKOU BRUNO" in tg.texts(REFERENT)[-1]
    confirm = code(last_buttons(tg), "💵 En espèces")
    agent.handle_callback(tenant, press(confirm, message_id=12))
    [a] = store.advances(tenant.id)
    assert (a.amount_fcfa, a.method) == (50_000, "especes")
    assert "enregistrée pour KOUAKOU BRUNO" in tg.texts(REFERENT)[-1]
    assert tg.cleared[-3:] == [(REFERENT, 10), (REFERENT, 11), (REFERENT, 12)]   # anciennes étapes fermées
    agent.handle_callback(tenant, press(confirm, message_id=12))                # second appui
    assert len(store.advances(tenant.id)) == 1 and tg.answers[-1] == "Cette avance est déjà enregistrée."

    # Le chauffeur confirme d'un appui.
    ask = [x for x in tg.alerts if x[0] == DRIVER_CHAT][-1]
    assert "L'avez-vous bien reçue ?" in ask[1] and "OUI" not in ask[1]
    agent.handle_callback(tenant, press(code(ask[2], "✅ Oui, reçue"), chat=DRIVER_CHAT))
    assert store.advances(tenant.id)[0].status == "confirmee"
    agent.handle_callback(tenant, press(code(ask[2], "❌ Non"), chat=DRIVER_CHAT))
    assert store.advances(tenant.id)[0].status == "confirmee" and tg.answers[-1].startswith("Vous avez déjà")


def test_avance_autre_montant_tape_puis_mobile_money(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world)
    agent.handle(tenant, say(1, "💰 Donner une avance"))
    agent.handle_callback(tenant, press(code(last_buttons(tg), "KOUAKOU BRUNO")))
    agent.handle_callback(tenant, press(code(last_buttons(tg), "Autre montant")))
    assert "Écrivez le montant remis à KOUAKOU BRUNO" in tg.texts(REFERENT)[-1]
    agent.handle(tenant, say(2, "abc"))                                         # autre chose : abandon
    agent.handle(tenant, say(3, "35000"))
    assert not store.advances(tenant.id)
    agent.handle(tenant, say(6, "💰 Donner une avance"))
    agent.handle_callback(tenant, press(code(last_buttons(tg), "KOUAKOU BRUNO")))
    agent.handle_callback(tenant, press(code(last_buttons(tg), "Autre montant")))
    agent.handle(tenant, say(4, "0"))
    assert "pas valable" in tg.texts(REFERENT)[-1]
    agent.handle(tenant, say(5, "35 000 F"))
    agent.handle_callback(tenant, press(code(last_buttons(tg), "📱 Par Mobile Money"), message_id=20))
    [a] = store.advances(tenant.id)
    assert (a.amount_fcfa, a.method) == (35_000, "mobile_money")


def test_avance_annulee_et_reservee_aux_referents(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world)
    agent.handle(tenant, say(1, "💰 Donner une avance"))
    pick = code(last_buttons(tg), "KOUAKOU BRUNO")
    agent.handle_callback(tenant, press(pick, chat=DRIVER_CHAT))
    assert tg.answers[-1].startswith("Seul un référent")
    agent.handle_callback(tenant, press(code(last_buttons(tg), "Annuler")))
    assert tg.answers[-1] == "Avance annulée : rien n'a été enregistré." and not store.advances(tenant.id)


def test_montants_proposes_reglables_par_client():
    assert Rules.from_settings({"rules": {"advance_amounts_fcfa": [25000, "5000", 0]}}).advance_amounts_fcfa \
        == (5000, 25000)
    assert Rules.from_settings({"rules": {"advance_amounts_fcfa": ["x"]}}).advance_amounts_fcfa == (10_000, 20_000,
                                                                                                    30_000, 50_000)


def test_recus_a_verifier_depuis_le_menu(world):
    store, tenant, vehicle, driver = world
    agent, tg = buttons_agent(world)
    agent.handle(tenant, say(1, "🧾 Reçus à vérifier"))
    assert tg.texts(REFERENT)[-1] == "Aucun reçu à vérifier."
    for n in range(12):
        store.add_expense(tenant.id, Expense("carburant", vehicle.id, driver.id, date(2026, 12, 1), 20_000 + n,
                                             liters=25, receipt_file_key="falcon/r.jpg", status="a_verifier",
                                             anomalies=[{"code": "prix", "texte": "prix au litre élevé"}]))
    agent.handle(tenant, say(2, "🧾 Reçus à vérifier"))
    assert "12 reçus à vérifier, voici les 10 plus anciens" in tg.texts(REFERENT)[-11]
    first = [a for a in tg.alerts if a[0] == REFERENT][0]
    assert first[1].startswith("Reçu carburant de KOUAKOU BRUNO (4868 LL 01 · DOKKER) : 20 000 FCFA, 25 L")
    assert "Prix au litre : prix au litre élevé" in first[1] and first[3] is not None
    agent.handle_callback(tenant, press(code(first[2], "✅ Valider")))
    assert store.expenses[0][2].status == "valide"


def test_changement_de_vehicule_repondu_par_bouton(world):
    store, tenant, vehicle, driver = world
    gwm = store.add_vehicle(tenant, "AA-193 VB-01 · GREAT WALL", plate="AA-193 VB-01", odometer_km=23_400)
    agent, tg = buttons_agent(world, reader(odometer_km=23_476.0, plate_seen=None, fuel_level_pct=40))
    agent.handle(tenant, at(1, datetime.now(timezone.utc) - timedelta(minutes=5)))
    question = [a for a in tg.alerts if a[0] == DRIVER_CHAT][-1]
    assert question[1].endswith("Avez-vous changé de véhicule ?") and labels(question[2]) == ["Oui", "Non"]
    agent.handle_callback(tenant, press(code(question[2], "Oui"), chat=REFERENT))   # pas pour le référent
    assert store.readings[-1]["change_status"] == "question"
    agent.handle_callback(tenant, press(code(question[2], "Oui"), chat=DRIVER_CHAT))
    assert store.readings[-1]["change_status"] == "a_confirmer" and gwm.id
    assert "va confirmer votre affectation" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle_callback(tenant, press(code(question[2], "Non"), chat=DRIVER_CHAT))
    assert store.readings[-1]["change_status"] == "a_confirmer" and "déjà reçu une réponse" in tg.answers[-1]


def test_menu_du_chauffeur(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world)
    agent.handle(tenant, say(1, "❓ Aide", chat=DRIVER_CHAT))
    assert "« Mes échéances »" in tg.texts(DRIVER_CHAT)[-1] and tg.menus[-1][1][1][0] == "📅 Mes échéances"
    agent.handle(tenant, say(2, "💰 Mon solde", chat=DRIVER_CHAT))
    assert "Aucune avance carburant" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle(tenant, say(3, "📅 Mes échéances", chat=DRIVER_CHAT))
    assert "échéance" in tg.texts(DRIVER_CHAT)[-1].lower()


def test_alerte_sans_commande_a_taper(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world, FakeReader(confidence=0.6))
    agent.handle(tenant, msg(1, photo="r1"))
    text = [a for a in tg.alerts if a[0] == REFERENT][0][1]
    assert "/valider" not in text and "boutons ci-dessous" in text


def test_menu_envoye_a_telegram():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True, "result": {}})

    tg = TelegramClient("t0k", httpx.Client(transport=httpx.MockTransport(handler)))
    tg.send_alert(900, "Bonjour", menu=[["💰 Donner une avance", "❓ Aide"]])
    body = calls[-1].content.decode()
    assert '"keyboard"' in body and '"is_persistent":true' in body and "inline_keyboard" not in body
    tg.send_alert(900, "Choix", [[("A", "av:d:1"), ("B", "av:d:2")], [("Annuler", "av:x:")]])
    assert calls[-1].content.decode().count('"callback_data"') == 3


def test_reponses_texte_toujours_acceptees(world):
    """Sans boutons (autre messagerie), les réponses OUI / NON tapées restent comprises."""
    store, tenant, vehicle, driver = world
    store.add_vehicle(tenant, "AA-193 VB-01 · GREAT WALL", plate="AA-193 VB-01", odometer_km=23_400)
    from test_agent import activated
    agent, tg = activated(world, reader(odometer_km=23_476.0, plate_seen=None, fuel_level_pct=40))
    agent.handle(tenant, at(1, T0))
    assert tg.texts(DRIVER_CHAT)[-1].endswith("Répondez OUI ou NON.")
    agent.handle(tenant, answer(2, "Oui"))
    assert store.readings[-1]["change_status"] == "a_confirmer"
