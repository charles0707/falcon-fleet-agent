"""Garde des véhicules : « Je prends le véhicule » / « Je remets le véhicule », photo du tableau de bord
à chaque étape ; tant que la remise n'est pas déclarée, le véhicule reste sous la garde du chauffeur."""

from datetime import datetime, timedelta, timezone

from test_agent import DRIVER_CHAT, REFERENT, world  # noqa: F401
from test_boutons_telegram import buttons_agent, press
from test_menu_telegram import code, labels, say
from test_releves import at, reader

OTHER_CHAT = 555


def photo(m, minutes=0):
    return at(m, datetime.now(timezone.utc) + timedelta(minutes=minutes))


def driver_buttons(tg, chat=DRIVER_CHAT):
    return [a for a in tg.alerts if a[0] == chat][-1][2]


def setup(world):
    store, tenant, vehicle, driver = world
    tenant.settings["vehicle_manager"] = "M. COULIBALY"
    other = store.add_driver(tenant, "YAO SERGE", telegram_user_id=OTHER_CHAT, telegram_chat_id=OTHER_CHAT)
    agent, tg = buttons_agent(world, reader(odometer_km=168_350.0, plate_seen=None, fuel_level_pct=60))
    return store, tenant, vehicle, driver, other, agent, tg


def test_prise_puis_remise_a_un_autre_chauffeur(world):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.handle(tenant, say(1, "🔑 Je prends le véhicule", chat=DRIVER_CHAT))
    assert "Envoyez maintenant la photo du tableau de bord" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle(tenant, photo(2))
    [k] = store.open_custodies(tenant.id)
    assert (k["vehicle_id"], k["driver_id"], k["taken_km"]) == (vehicle.id, driver.id, 168_350.0)
    assert "Prise du 4868 LL 01 · DOKKER enregistrée" in tg.texts(DRIVER_CHAT)[-1]

    agent.handle(tenant, say(3, "🔑 Je remets le véhicule", chat=DRIVER_CHAT))
    assert labels(driver_buttons(tg)) == ["Au gestionnaire (M. COULIBALY)", "YAO SERGE", "Annuler"]
    agent.handle_callback(tenant, press(code(driver_buttons(tg), "YAO SERGE"), chat=DRIVER_CHAT))
    assert "Remise à YAO SERGE" in tg.texts(DRIVER_CHAT)[-1]
    assert store.open_custodies(tenant.id)          # pas close tant que la photo n'est pas arrivée
    agent.reader = reader(odometer_km=168_420.0, plate_seen=None, fuel_level_pct=45)
    agent.handle(tenant, photo(4, 1))
    assert store.open_custodies(tenant.id) == []
    [k] = store.custodies
    assert (k["returned_to"], k["returned_to_driver_id"], k["returned_km"]) == ("chauffeur", other.id, 168_420.0)
    assert "n'est plus sous votre garde" in tg.texts(DRIVER_CHAT)[-1]
    assert "KOUAKOU BRUNO vous remet les clés du 4868 LL 01 · DOKKER" in tg.texts(OTHER_CHAT)[-1]


def test_remise_au_gestionnaire_et_annulation(world):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.handle(tenant, say(1, "🔑 Je remets le véhicule", chat=DRIVER_CHAT))
    assert "Aucune prise de véhicule n'est enregistrée" in tg.texts(DRIVER_CHAT)[-1]
    agent.handle(tenant, say(2, "🔑 Je prends le véhicule", chat=DRIVER_CHAT))
    agent.handle(tenant, photo(3))
    agent.handle(tenant, say(4, "🔑 Je remets le véhicule", chat=DRIVER_CHAT))
    agent.handle_callback(tenant, press(code(driver_buttons(tg), "Annuler"), chat=DRIVER_CHAT))
    assert "reste sous votre garde" in tg.answers[-1]
    agent.handle(tenant, say(5, "🔑 Je remets le véhicule", chat=DRIVER_CHAT))
    agent.handle_callback(tenant, press(code(driver_buttons(tg), "Au gestionnaire (M. COULIBALY)"), chat=DRIVER_CHAT))
    agent.reader = reader(odometer_km=168_380.0, plate_seen=None, fuel_level_pct=50)
    agent.handle(tenant, photo(6, 1))
    [k] = store.custodies
    assert k["returned_to"] == "gestionnaire" and k["returned_at"] is not None
    assert "Remise du 4868 LL 01 · DOKKER à M. COULIBALY enregistrée" in tg.texts(DRIVER_CHAT)[-1]


def test_photo_sans_bouton_n_ouvre_pas_de_garde(world):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.handle(tenant, photo(1))
    assert store.custodies == []


def test_remise_non_declaree_close_automatiquement(world):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.handle(tenant, say(1, "🔑 Je prends le véhicule", chat=DRIVER_CHAT))
    agent.handle(tenant, photo(2))
    # YAO SERGE prend le même véhicule sans que KOUAKOU BRUNO ait déclaré la remise.
    other.vehicle_id = vehicle.id
    agent.reader = reader(odometer_km=168_400.0, plate_seen=None, fuel_level_pct=40)
    agent.handle(tenant, say(3, "🔑 Je prends le véhicule", chat=OTHER_CHAT))
    agent.handle(tenant, replace_chat(photo(4, 1), OTHER_CHAT))
    first, second = store.custodies
    assert first["returned_to"] == "automatique" and first["returned_to_driver_id"] == other.id
    assert second["driver_id"] == other.id and second["returned_at"] is None
    assert any("KOUAKOU BRUNO n'a pas déclaré la remise" in t for t in tg.texts(REFERENT))


def replace_chat(m, chat):
    from dataclasses import replace
    return replace(m, chat_id=chat, user_id=chat)


def test_prise_avec_kilometrage_incertain_ne_perd_pas_la_garde(world):
    """Pendant une prise, pas de question de kilométrage : elle effacerait l'étape « garde » en cours."""
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.reader = reader(odometer_km=168_350.0, plate_seen=None, fuel_level_pct=60, confidence=0.7)
    agent.handle(tenant, say(1, "🔑 Je prends le véhicule", chat=DRIVER_CHAT))
    agent.handle(tenant, photo(2))
    [k] = store.open_custodies(tenant.id)
    assert k["driver_id"] == driver.id and not any("Est-ce bien le kilométrage" in t for t in tg.texts(DRIVER_CHAT))


def test_la_prise_vaut_affectation(world):
    """Le chauffeur qui prend le véhicule y devient affecté ; celui qui l'avait ne l'est plus."""
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.handle(tenant, say(1, "🔑 Je prends le véhicule", chat=OTHER_CHAT))
    agent.handle(tenant, _photo_from(OTHER_CHAT, 2))
    assert store.drivers[other.id].vehicle_id == vehicle.id
    assert store.drivers[driver.id].vehicle_id is None
    alert = tg.texts(REFERENT)[-1]
    assert "YAO SERGE est désormais affecté au 4868 LL 01 · DOKKER" in alert and "KOUAKOU BRUNO n'y est plus" in alert
    # Nouvelle prise du même véhicule par le même chauffeur : rien ne change, pas de nouvelle alerte.
    count = len(tg.texts(REFERENT))
    agent.handle(tenant, say(3, "🔑 Je prends le véhicule", chat=OTHER_CHAT))
    agent.handle(tenant, _photo_from(OTHER_CHAT, 4))
    assert len(tg.texts(REFERENT)) == count


def _photo_from(chat, m):
    from dataclasses import replace
    return replace(photo(m), chat_id=chat, user_id=chat)


# -- voyants sur la photo de remise des clés (11/12/2026, MAIGA HAIDARA, 2196 HU 01) -----------------------

REMISE_LIGHTS = ["moteur (check engine)", "frein / alerte freinage", "ABS", "entretien (clé)"]


def remise_with_lights(world, engine_running):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.handle(tenant, say(1, "🔑 Je prends le véhicule", chat=DRIVER_CHAT))
    agent.handle(tenant, photo(2))
    agent.handle(tenant, say(3, "🔑 Je remets le véhicule", chat=DRIVER_CHAT))
    agent.handle_callback(tenant, press(code(driver_buttons(tg), "Au gestionnaire (M. COULIBALY)"), chat=DRIVER_CHAT))
    agent.reader = reader(odometer_km=168_380.0, plate_seen=None, fuel_level_pct=50,
                          warning_lights=REMISE_LIGHTS, engine_running=engine_running)
    agent.handle(tenant, photo(4, 1))
    return store, tenant, agent, tg


def test_voyants_a_la_remise_moteur_non_lu_ne_previennent_pas_le_referent(world):
    # Photo prise contact mis pour la remise : 4 voyants du test des ampoules, compte-tours non lu.
    store, tenant, agent, tg = remise_with_lights(world, None)
    assert not store.incidents and not any("voyant" in t for t in tg.texts(REFERENT))
    assert [k["returned_to"] for k in store.custodies] == ["gestionnaire"]
    assert any("s'éteignent-ils tous" in a[1] for a in tg.alerts if a[0] == DRIVER_CHAT)
    # Le chauffeur démarre : un voyant reste allumé → le référent est prévenu, la vraie alerte n'est pas perdue.
    lights = next(a[2] for a in tg.alerts if a[0] == DRIVER_CHAT and "s'éteignent-ils tous" in a[1])
    agent.handle_callback(tenant, press(lights[1][1], chat=DRIVER_CHAT))
    assert len(store.incidents) == 1
    assert any("reste allumé moteur démarré" in t and "ABS" in t for t in tg.texts(REFERENT))


def test_voyants_a_la_remise_lus_moteur_en_marche_demandent_confirmation(world):
    # Le modèle croit le moteur en marche, mais moteur + frein + ABS ensemble : c'est le test des ampoules.
    store, tenant, agent, tg = remise_with_lights(world, True)
    assert not store.incidents and not any("voyant" in t for t in tg.texts(REFERENT))
    lights = next(a[2] for a in tg.alerts if a[0] == DRIVER_CHAT and "s'éteignent-ils tous" in a[1])
    agent.handle_callback(tenant, press(lights[0][1], chat=DRIVER_CHAT))
    assert not store.incidents and tg.answers[-1] == "Merci, aucun voyant à signaler."


def test_frein_a_main_seul_moteur_en_marche_demande_confirmation(world):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.reader = reader(odometer_km=168_380.0, plate_seen=None, warning_lights=["frein à main"],
                          engine_running=True)
    agent.handle(tenant, photo(1))
    assert not store.incidents and not tg.texts(REFERENT)
    [(text, buttons)] = [(a[1], a[2]) for a in tg.alerts if a[0] == DRIVER_CHAT and "s'éteignent-ils" in a[1]]
    assert [b[0] for b in buttons] == ["✅ Tous éteints", "⚠️ Un voyant reste allumé"]


def test_voyant_frein_seul_moteur_en_marche_reste_une_alerte_immediate(world):
    # Le voyant de frein sans précision peut dire liquide de frein bas : pas confondu avec le frein à main.
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.reader = reader(odometer_km=168_380.0, plate_seen=None, warning_lights=["frein / alerte freinage"],
                          engine_running=True)
    agent.handle(tenant, photo(1))
    assert len(store.incidents) == 1


def test_voyants_hors_test_des_ampoules_moteur_en_marche_restent_signales(world):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    lights = ["pneu", "pression pneus", "boîte de vitesses", "filtre à particules", "antidémarrage", "4x4"]
    agent.reader = reader(odometer_km=168_380.0, plate_seen=None, warning_lights=lights, engine_running=True)
    agent.handle(tenant, photo(1))
    assert len(store.incidents) == 1


def test_voyant_huile_moteur_en_marche_reste_une_alerte_immediate(world):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    agent.reader = reader(odometer_km=168_380.0, plate_seen=None, warning_lights=["huile"], engine_running=True)
    agent.handle(tenant, photo(1))
    assert len(store.incidents) == 1 and any("huile" in t for t in tg.texts(REFERENT))


# -- la remise des clés aboutit même quand une étape annexe échoue (incident du 15/12) ----------------

def _remise_jusqu_a_la_photo(store, tenant, agent, tg):
    agent.handle(tenant, say(1, "🔑 Je prends le véhicule", chat=DRIVER_CHAT))
    agent.handle(tenant, photo(2))
    agent.handle(tenant, say(3, "🔑 Je remets le véhicule", chat=DRIVER_CHAT))
    agent.handle_callback(tenant, press(code(driver_buttons(tg), "Au gestionnaire (M. COULIBALY)"), chat=DRIVER_CHAT))


def test_remise_aboutit_quand_un_referent_est_injoignable(world):
    """Jauge presque vide : l'alerte « carburant bas » part au référent avant la réponse au chauffeur. Un
    référent injoignable sur Telegram faisait échouer tout le message (« problème technique »)."""
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    _remise_jusqu_a_la_photo(store, tenant, agent, tg)
    sent = tg.send_alert

    def referent_injoignable(chat_id, *a, **k):
        if chat_id == REFERENT:
            raise RuntimeError("sendMessage: Forbidden: bot was blocked by the user")
        return sent(chat_id, *a, **k)

    tg.send_alert = referent_injoignable
    agent.reader = reader(odometer_km=168_380.0, plate_seen=None, fuel_level_pct=10)
    agent.handle(tenant, photo(6, 1))
    [k] = store.custodies
    assert k["returned_to"] == "gestionnaire" and k["returned_km"] == 168_380.0
    assert "Remise du 4868 LL 01 · DOKKER à M. COULIBALY enregistrée" in tg.texts(DRIVER_CHAT)[-1]
    assert not any("problème technique" in t for t in tg.texts(DRIVER_CHAT))
    [echec] = [a for a in store.audit_log if a["action"] == "alerte_referent_echec"]
    assert "Forbidden" in echec["details"]["erreur"]


def test_remise_aboutit_quand_la_photo_ne_peut_pas_etre_lue(world):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    _remise_jusqu_a_la_photo(store, tenant, agent, tg)

    class Indisponible:
        def extract(self, image, media_type, context=""):
            raise RuntimeError("API indisponible")

    agent.reader = Indisponible()
    agent.handle(tenant, photo(6, 1))
    [k] = store.custodies
    assert k["returned_to"] == "gestionnaire" and k["returned_at"] is not None and k["returned_km"] is None
    assert "Remise du 4868 LL 01 · DOKKER à M. COULIBALY enregistrée" in tg.texts(DRIVER_CHAT)[-1]
    assert "n'a pas pu être lue" in tg.texts(REFERENT)[-1]


def test_remise_aboutit_quand_un_controle_du_releve_echoue(world, monkeypatch):
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    _remise_jusqu_a_la_photo(store, tenant, agent, tg)

    def en_panne(*a, **k):
        raise TypeError("contrôle carburant en échec")

    monkeypatch.setattr(agent, "_fuel_checks", en_panne)
    agent.reader = reader(odometer_km=168_380.0, plate_seen=None, fuel_level_pct=40)
    agent.handle(tenant, photo(6, 1))
    [k] = store.custodies
    assert k["returned_to"] == "gestionnaire" and k["returned_at"] is not None
    assert "n'est plus sous votre garde" in tg.texts(DRIVER_CHAT)[-1]
    assert any(a["action"] == "releve_echec" for a in store.audit_log)


def test_photo_du_tableau_de_bord_lue_sans_etre_rangee(world):
    """Demande de CHARLES (15/12) : la photo du tableau de bord sert à la lecture, elle n'est pas stockée."""
    store, tenant, vehicle, driver, other, agent, tg = setup(world)
    saved = []
    agent.files.save = lambda *a: saved.append(a) or "falcon/piece.jpg"
    agent.handle(tenant, photo(1))
    assert saved == [] and store.readings[-1]["file_key"] is None and store.readings[-1]["recorded"]


def test_releve_enregistre_quand_le_stockage_est_plein(world):
    """Base pleine : une pièce qui ne peut pas être rangée ne fait plus échouer le message."""
    store, tenant, vehicle, driver, other, agent, tg = setup(world)

    def plein(*a):
        raise RuntimeError("could not extend file because project size limit (512 MB) has been exceeded")

    agent.files.save = plein
    from test_agent import FakeReader
    agent.reader = FakeReader(plate_seen="4868 LL 01")   # reçu de carburant : pièce à ranger
    agent.handle(tenant, photo(1))
    assert not any("problème technique" in t for t in tg.texts(DRIVER_CHAT))
    assert any(a["action"] == "stockage_echec" for a in store.audit_log)
