"""Sinistres : dossier de chaque accident, questions au chauffeur sur Telegram, page et indicateurs."""

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from falcon_fleet import sinistres
from falcon_fleet.models import Incident
from test_agent import DRIVER_CHAT, REFERENT, FakeReader, msg, world  # noqa: F401
from test_boutons_telegram import buttons_agent, press

UTC = timezone.utc


# -- calculs ----------------------------------------------------------------------------------------------

def _claim(**kw):
    base = dict(status="ouvert", liability="a_determiner", injuries=None, driver_id="d1", driver_name="KOUAKOU",
                vehicle_id="v1", vehicle_label="DOKKER", occurred_at=datetime(2026, 11, 3, 23, 30, tzinfo=UTC),
                repair_cost_fcfa=None, other_cost_fcfa=None, compensation_fcfa=None)
    base.update(kw)
    return base


def test_reste_a_charge_et_immobilisation():
    assert sinistres.remaining(_claim()) is None
    assert sinistres.remaining(_claim(repair_cost_fcfa=300_000, other_cost_fcfa=20_000, compensation_fcfa=250_000)) == 70_000
    assert sinistres.remaining(_claim(repair_cost_fcfa=100_000, compensation_fcfa=150_000)) == 0
    today = date(2026, 12, 4)
    assert sinistres.garage_days(_claim(), today) == 0
    assert sinistres.garage_days(_claim(garage_entered_on=date(2026, 12, 1)), today) == 4            # en cours
    assert sinistres.garage_days(_claim(garage_entered_on=date(2026, 12, 1), garage_left_on=date(2026, 12, 3)),
                                 today) == 2


def test_indicateurs_par_chauffeur_et_par_vehicule():
    claims = [
        _claim(liability="responsable", injuries=True, repair_cost_fcfa=400_000, compensation_fcfa=100_000,
               garage_entered_on=date(2026, 11, 4), garage_left_on=date(2026, 11, 10)),
        _claim(liability="non_responsable", repair_cost_fcfa=200_000, compensation_fcfa=200_000, status="indemnise",
               occurred_at=datetime(2026, 11, 20, 8, tzinfo=UTC)),
        _claim(driver_id="d2", driver_name="YAO", vehicle_id="v2", vehicle_label="SUZUKI", status="clos"),
    ]
    s = sinistres.summarize(claims, date(2026, 12, 4))
    assert (s.count, s.open, s.liable, s.to_settle, s.injuries) == (3, 1, 1, 1, 1)
    assert (s.cost, s.compensation, s.remaining, s.garage_days) == (600_000, 300_000, 300_000, 6)
    assert s.liable_rate == 0.5                                    # 1 responsable sur 2 dossiers tranchés
    assert [(g.label, g.count, g.liable, g.remaining) for g in s.by_driver] == [("KOUAKOU", 2, 1, 300_000),
                                                                               ("YAO", 1, 0, 0)]
    assert s.by_vehicle[0].last == date(2026, 11, 20)
    # Dernier sinistre lu dans le fuseau du client (23 h 30 UTC = lendemain à Dubaï).
    late = sinistres.summarize(claims[:1], date(2026, 12, 4), ZoneInfo("Asia/Dubai"))
    assert late.by_driver[0].last == date(2026, 11, 4)
    assert sinistres.summarize([], date(2026, 12, 4)).liable_rate is None
    months = sinistres.monthly(claims, 2026, UTC)
    assert months[10] == ("nov.", 3) and sum(n for _, n in months) == 3


# -- Telegram : questions au chauffeur ----------------------------------------------------------------------

def test_accident_ouvre_le_dossier_et_pose_les_questions(world):
    store, tenant, vehicle, driver = world
    agent, tg = buttons_agent(world, FakeReader(kind="photo_vehicule", summary="Pare-choc avant enfoncé"))
    agent.handle(tenant, msg(1, text="J'ai eu un accident au carrefour"))
    [claim] = store.claims
    assert claim["vehicle_id"] == vehicle.id and claim["driver_id"] == driver.id and claim["driver_step"] == "tiers"
    assert store.incidents[0][1] == claim["incident_id"]
    question = [a for a in tg.alerts if a[0] == DRIVER_CHAT][-1]
    assert "autre véhicule" in question[1]
    yes = question[2][0][0][1]
    assert re.fullmatch(r"sq:to:[0-9a-f]{32}", yes) and yes.endswith(claim["id"].hex)
    assert any("Accident signalé par KOUAKOU BRUNO" in t for t in tg.texts(REFERENT))

    agent.handle_callback(tenant, press(yes, chat=DRIVER_CHAT))
    assert claim["third_party"] is True and claim["driver_step"] == "blesses"
    agent.handle_callback(tenant, press(yes, chat=DRIVER_CHAT, message_id=78))       # second appui
    assert tg.answers[-1] == "Vous avez déjà répondu à cette question."
    hurt = [a for a in tg.alerts if a[0] == DRIVER_CHAT][-1][2][0][0][1]
    agent.handle_callback(tenant, press(hurt, chat=DRIVER_CHAT))
    assert claim["injuries"] is True and any("BLESSÉS dans l'accident de KOUAKOU BRUNO" in t for t in tg.texts(REFERENT))
    amiable = [a for a in tg.alerts if a[0] == DRIVER_CHAT][-1][2][0][0][1]
    assert amiable.startswith("sq:ca:")
    agent.handle_callback(tenant, press(amiable, chat=DRIVER_CHAT))
    assert claim["report"] == "amiable" and claim["driver_step"] == "photos"
    assert tg.texts(DRIVER_CHAT)[-1] == sinistres.PHOTOS_TEXT
    assert any("tiers impliqué, BLESSÉS, constat amiable" in t for t in tg.texts(REFERENT))

    # Photo des dégâts : rangée dans le dossier, pas transmise comme une photo quelconque.
    agent.handle(tenant, msg(2, photo="p1"))
    [piece] = store.claim_pieces
    assert piece["claim_id"] == claim["id"] and piece["kind"] == "photo_sinistre"
    assert piece["vehicle_id"] == vehicle.id and piece["note"] == "Pare-choc avant enfoncé"
    assert "dossier de l'accident" in tg.texts(DRIVER_CHAT)[-1]
    # Le lieu écrit ensuite termine la série de questions.
    agent.handle(tenant, msg(3, text="Carrefour de la Riviera 2"))
    assert claim["location"] == "Carrefour de la Riviera 2" and claim["driver_step"] is None
    assert len(store.incidents) == 1                           # pas un nouvel incident


def test_question_d_un_autre_dossier_refusee(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world)
    agent.handle(tenant, msg(1, text="accident sur le pont"))
    agent.handle_callback(tenant, press("sq:tn:" + "0" * 32, chat=DRIVER_CHAT))
    assert "plus en cours" in tg.answers[-1] and store.claims[0]["third_party"] is None
    # Un référent ne peut pas répondre à la place du chauffeur.
    agent.handle_callback(tenant, press(f"sq:tn:{store.claims[0]['id'].hex}", chat=REFERENT))
    assert store.claims[0]["third_party"] is None


def test_accident_declare_par_le_referent(world):
    store, tenant, vehicle, driver = world
    tenant.settings["referent_telegram_chat_ids"] = [REFERENT, 902]
    agent, tg = buttons_agent(world)
    agent.handle(tenant, msg(1, text="🚨 Déclarer un accident", user=REFERENT))
    rows = tg.alerts[-1][2]
    assert rows[0][0] == ("4868 LL 01 · DOKKER", f"sr:v:{vehicle.id.hex}") and rows[-1][0][1] == "sr:x:"
    agent.handle_callback(tenant, press(rows[0][0][1]))
    [claim] = store.claims
    assert (claim["vehicle_id"], claim["driver_id"]) == (vehicle.id, driver.id)
    assert claim["created_by"] == f"referent:{REFERENT}" and "dans l'incapacité" in claim["description"]
    assert any("déclaré par un référent" in t for t in tg.texts(902))
    assert not any("déclaré par un référent" in t for t in tg.texts(REFERENT))
    # Le texte tapé avant la fin des questions ne devient pas le lieu.
    for _ in range(3):
        code = [a for a in tg.alerts if a[0] == REFERENT][-1][2][0][0][1]
        assert code.startswith("sq:") and code.endswith(claim["id"].hex)
        agent.handle_callback(tenant, press(code))
    assert (claim["third_party"], claim["injuries"], claim["report"]) == (True, True, "amiable")
    assert any("BLESSÉS dans l'accident de KOUAKOU BRUNO" in t for t in tg.texts(902))
    assert tg.texts(REFERENT)[-1] == sinistres.PHOTOS_TEXT
    agent.handle(tenant, msg(2, photo="p1", user=REFERENT))
    [piece] = store.claim_pieces
    assert piece["claim_id"] == claim["id"] and piece["added_by"] == f"referent:{REFERENT}"
    agent.handle(tenant, msg(3, text="Pont HKB, sens Plateau", user=REFERENT))
    assert claim["location"] == "Pont HKB, sens Plateau" and claim["driver_step"] is None
    assert "Lieu noté" in tg.texts(REFERENT)[-1]
    # Le chauffeur ne peut pas répondre aux questions de ce dossier à la place du référent, et inversement.
    agent.handle(tenant, msg(4, text="🚨 Déclarer un accident", user=REFERENT))
    agent.handle_callback(tenant, press("sr:x:"))
    assert len(store.claims) == 1 and "annulée" in tg.answers[-1]


def test_panne_n_ouvre_pas_de_dossier(world):
    store, tenant, *_ = world
    agent, tg = buttons_agent(world)
    agent.handle(tenant, msg(1, text="panne de batterie"))
    assert store.claims == [] and len(store.incidents) == 1


# -- PostgreSQL et espace client ------------------------------------------------------------------------------

psycopg = pytest.importorskip("psycopg")
from test_espace import _plain, connect, csrf_of, espace  # noqa: E402,F401

TODAY = datetime.now(UTC).date()


def test_dossier_dans_la_base(espace, pg):
    app, ids, _ = espace
    admin_dsn, app_dsn = pg
    from falcon_fleet.espace_store import EspaceStore
    st = EspaceStore(app_dsn)
    a = ids["espace-a"]
    with psycopg.connect(admin_dsn) as c:
        d1, v1 = c.execute("SELECT id, vehicle_id FROM drivers WHERE tenant_id = %s", (a,)).fetchone()
    now = datetime.now(UTC)
    incident = st.open_incident(a, Incident("accident", v1, d1, now, "accroché un taxi"))
    claim_id = st.open_claim(a, incident, Incident("accident", v1, d1, now, "accroché un taxi"))
    assert st.open_claim(a, incident, Incident("accident", v1, d1, now, "x")) is None        # un seul dossier
    claim = st.driver_open_claim(a, d1, now - timedelta(hours=6))
    assert claim["id"] == claim_id and claim["driver_step"] == "tiers"
    assert st.claim_driver_answer(a, claim_id, "tiers", "third_party", True, "blesses")["third_party"] is True
    assert st.claim_driver_answer(a, claim_id, "tiers", "third_party", False, "blesses") is None
    st.claim_location(a, claim_id, "Plateau")
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT location FROM incidents WHERE id = %s", (incident,)).fetchone()[0] == "Plateau"
    st.add_claim_piece(a, claim_id, v1, kind="photo_sinistre", title="Photo", file_key="espace-a/x.jpg",
                       media_type="image/jpeg", added_by="chauffeur")
    assert st.claim(a, claim_id)["pieces"] == 1
    assert st.claims_by_incident(a) == {incident: claim_id}
    # L'autre client ne voit pas le dossier (RLS).
    assert st.claim(ids["espace-b"], claim_id) is None
    assert st.driver_at(a, v1, now) == d1


def test_pages_sinistres(espace, pg):
    app, ids, _ = espace
    admin_dsn, _ = pg
    a = ids["espace-a"]
    with psycopg.connect(admin_dsn) as c:
        d1, v1 = c.execute("SELECT id, vehicle_id FROM drivers WHERE tenant_id = %s", (a,)).fetchone()
        c.execute("UPDATE driver_assignments SET started_at = now() - interval '30 days' WHERE driver_id = %s", (d1,))
    g = connect(app, "espace-a", "referent@a.example")
    csrf = csrf_of(g, "espace-a")
    page = _plain(g.get("/espace/espace-a/sinistres").text)
    assert "Aucun sinistre en" in page and "Nouveau sinistre" in page
    when = f"{TODAY - timedelta(days=3):%Y-%m-%d}T08:15"
    r = g.post("/espace/espace-a/sinistres", data={"csrf": csrf, "occurred_at": when, "vehicle_id": str(v1),
                                                   "description": "Rétroviseur arraché"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("ok=sinistre_cree")
    claim_id = r.headers["location"].split("/sinistres/")[1].split("?")[0]
    with psycopg.connect(admin_dsn) as c:   # chauffeur déduit des affectations
        assert c.execute("SELECT driver_id FROM claims WHERE id = %s", (claim_id,)).fetchone()[0] == d1
    r = g.post("/espace/espace-a/sinistres", data={"csrf": csrf, "occurred_at": when}, follow_redirects=False)
    assert "err=sinistre_champ" in r.headers["location"]

    fiche = f"/espace/espace-a/sinistres/{claim_id}"
    form = {"csrf": csrf, "occurred_at": when, "vehicle_id": str(v1), "driver_id": str(d1), "third_party": "1",
            "description": "Rétroviseur arraché", "location": "Cocody",
            "injuries": "0", "report": "amiable", "liability": "responsable", "insurer": "NSIA",
            "claim_number": "AUTO-2026-114", "status": "reparation", "repair_cost_fcfa": "350 000",
            "other_cost_fcfa": "25000", "deductible_fcfa": "100000", "compensation_fcfa": "250000"}
    r = g.post(fiche, data={**form, "repair_cost_fcfa": "beaucoup"}, follow_redirects=False)
    assert r.headers["location"].endswith("err=sinistre_montant")
    r = g.post(fiche, data=form, follow_redirects=False)
    assert r.headers["location"].endswith("ok=sinistre_maj")
    page = _plain(g.get(fiche).text)
    assert "AUTO-2026-114" in page and "125 000 F" in page and "En réparation" in page
    # Pièce jointe : rangée dans le dossier et dans l'administratif du véhicule.
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    r = g.post(f"{fiche}/pieces", data={"csrf": csrf, "kind": "devis"}, files={"file": ("devis.png", png, "image/png")},
               follow_redirects=False)
    assert r.headers["location"].endswith("ok=sinistre_piece")
    assert "Devis de réparation" in _plain(g.get(f"/espace/espace-a/administratif/{v1}").text)
    # Mise au garage depuis le dossier : l'immobilisation est comptée.
    garage = _plain(g.get(f"/espace/espace-a/gestion/garage?vehicule={v1}&sinistre={claim_id}&motif=accident").text)
    assert f'name="claim_id" value="{claim_id}"' in garage
    g.post("/espace/espace-a/gestion/garage", data={"csrf": csrf, "vehicle_id": str(v1), "reason": "accident",
                                                    "entered_on": (TODAY - timedelta(days=2)).isoformat(),
                                                    "claim_id": claim_id})
    liste = _plain(g.get("/espace/espace-a/sinistres").text)
    assert "Rétroviseur arraché" in liste and "Part responsable" in liste and "100 %" in liste
    assert "3 j" in liste and "KOUAKOU BRUNO" in liste
    csv = g.get(f"/espace/espace-a/sinistres.csv?annee={TODAY.year}")
    assert csv.status_code == 200 and "AUTO-2026-114" in csv.text and "125000" in csv.text
    # Tableau de bord : indicateur Sinistres.
    home = _plain(g.get("/espace/espace-a").text)
    assert "Sinistres" in home and "1 responsable" in home

    # Consultation : lecture seule ; autre client : rien.
    lecture = connect(app, "espace-a", "direction@a.example")
    page = lecture.get(fiche).text
    assert "AUTO-2026-114" in page and "Enregistrer" not in page
    assert lecture.post(fiche, data={**form, "csrf": csrf_of(lecture, "espace-a")}).status_code == 403
    b = connect(app, "espace-b", "direction@b.example")
    assert b.get(f"/espace/espace-b/sinistres/{claim_id}").status_code == 404
    assert "Rétroviseur" not in b.get("/espace/espace-b/sinistres").text

    # Clos : l'état passe et le dossier sort des points à traiter.
    g.post(fiche, data={**form, "status": "clos"})
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT status, closed_on FROM claims WHERE id = %s", (claim_id,)).fetchone() == ("clos", TODAY)


def test_supprimer_un_faux_sinistre(espace, pg):
    """Sinistre déclaré pendant les essais : Gestion le supprime (dossier, photos, signalement) ; tracé."""
    app, ids, _ = espace
    admin_dsn, app_dsn = pg
    from falcon_fleet.espace_store import EspaceStore
    st = EspaceStore(app_dsn)
    a = ids["espace-a"]
    with psycopg.connect(admin_dsn) as c:
        d1, v1 = c.execute("SELECT id, vehicle_id FROM drivers WHERE tenant_id = %s", (a,)).fetchone()
    now = datetime.now(UTC)
    incident = st.open_incident(a, Incident("accident", v1, d1, now, "test accident"))
    claim_id = st.open_claim(a, incident, Incident("accident", v1, d1, now, "test accident"))
    st.add_claim_piece(a, claim_id, v1, kind="photo_sinistre", title="Photo", file_key="espace-a/t.jpg",
                       media_type="image/jpeg", added_by="chauffeur")
    fiche = f"/espace/espace-a/sinistres/{claim_id}"

    lecture = connect(app, "espace-a", "direction@a.example")
    assert "Supprimer ce sinistre" not in lecture.get(fiche).text
    assert lecture.post(f"{fiche}/supprimer", data={"csrf": csrf_of(lecture, "espace-a")}).status_code == 403
    b = connect(app, "espace-b", "direction@b.example")
    assert b.post(f"/espace/espace-b/sinistres/{claim_id}/supprimer",
                  data={"csrf": csrf_of(b, "espace-b")}, follow_redirects=False).status_code in (403, 404)

    g = connect(app, "espace-a", "referent@a.example")
    assert "Supprimer ce sinistre" in g.get(fiche).text
    r = g.post(f"{fiche}/supprimer", data={"csrf": csrf_of(g, "espace-a")}, follow_redirects=False)
    assert r.status_code == 303 and "ok=sinistre_supprime" in r.headers["location"]
    assert g.get(fiche).status_code == 404
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT count(*) FROM claims WHERE id = %s", (claim_id,)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM incidents WHERE id = %s", (incident,)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM vehicle_pieces WHERE claim_id = %s", (claim_id,)).fetchone()[0] == 0
        details = c.execute("""SELECT details FROM audit_log WHERE action = 'sinistre_supprime'
                               AND entity_id = %s""", (str(claim_id),)).fetchone()[0]
    assert details["pieces"] == 1 and details["etat"] == "ouvert"
