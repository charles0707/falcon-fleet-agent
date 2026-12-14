"""Historique des affectations, badges Wialon, taux d'utilisation et véhicules au garage."""

import time as time_mod
import re
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from falcon_fleet import badges_wialon, utilisation
from falcon_fleet.controls import Sample
from falcon_fleet.rules import Rules

R = Rules()
UTC = timezone.utc


# -- calculs purs ----------------------------------------------------------------------------------------

def test_jours_ouvres_et_taux_d_utilisation():
    v1, v2, v3 = "v1", "v2", "v3"
    vehicles = [{"id": v1, "label": "DOKKER", "wialon_unit_id": 1}, {"id": v2, "label": "SUZUKI", "wialon_unit_id": 2},
                {"id": v3, "label": "KIA"}]
    start, end, today = date(2026, 11, 30), date(2026, 12, 6), date(2026, 12, 7)   # lundi → dimanche
    assert len(utilisation.workdays(start, end, R)) == 6
    assert utilisation.workdays_text(R) == "du lundi au samedi"
    rows = [{"vehicle_id": v1, "day": start + timedelta(days=i), "km": km, "engine_hours": 2, "messages": 50}
            for i, km in enumerate((40, 0, 3, 120, 60, 0, 30))]   # roulé lun, jeu, ven + dimanche
    rows += [{"vehicle_id": v2, "day": start + timedelta(days=i), "km": 0, "engine_hours": None,
              "messages": 0 if i == 0 else 10} for i in range(7)]
    stays = [{"vehicle_id": v2, "entered_on": date(2026, 12, 2), "left_on": None}]
    uses, last = utilisation.compute(vehicles, rows, stays, start, end, today, R)
    assert last == end
    u1, u2, u3 = uses
    assert (u1.used, u1.measured, u1.other_days_used, u1.km) == (3, 6, 1, 253)
    assert u1.rate == 0.5 and u1.tone == "warning"
    assert (u2.used, u2.garage, u2.silent, u2.at_garage) == (0, 4, 1, True)   # mer → sam au garage, lundi muet
    assert u2.available_rate == 0 and u2.tone == "critical"
    assert u3.rate is None and not u3.has_unit
    assert utilisation.fleet_rate(uses) == 3 / 12
    # La journée en cours n'est pas comptée.
    assert utilisation.compute(vehicles, rows, [], start, end, start, R) == ([], None)


def test_arret_en_cours_compte_les_jours_ouvres():
    yesterday = date(2026, 12, 7)   # lundi
    by_day = {yesterday: {"km": 0}, date(2026, 12, 6): {"km": 0}, date(2026, 12, 5): {"km": 1},
              date(2026, 12, 4): {"km": 80}}
    assert utilisation.idle_streak(by_day, yesterday, R) == (date(2026, 12, 5), 2)   # samedi + lundi, dimanche neutre
    assert utilisation.idle_streak({}, yesterday, R) == (None, 0)                    # jour non relevé : rien


def test_noms_et_liens_des_badges():
    assert badges_wialon.name_key("COULIBALY  Alassan") == badges_wialon.name_key("Alassan Coulibaly")
    assert badges_wialon.name_key("Séidou SANOGO") == "sanogo seidou"
    wialon = [{"resource_id": 9, "resource_name": "FLOTTE", "id": 3, "name": "COULIBALY ALASSAN", "code": "AB",
               "unit": None},
              {"resource_id": 9, "resource_name": "FLOTTE", "id": 13, "name": "KOUAKOU BRUNO", "code": None, "unit": 100},
              {"resource_id": 8, "resource_name": "AUTRE CLIENT", "id": 1, "name": "KOUAKOU BRUNO", "code": None,
               "unit": 999}]
    mine = badges_wialon.candidates(wialon, {100}, {})
    assert {w["resource_id"] for w in mine} == {9}          # ressource d'un autre client écartée
    assert badges_wialon.candidates(wialon, set(), {"wialon_driver_resource": "autre client"})[0]["id"] == 1
    drivers = [{"id": "a", "full_name": "Alassan Coulibaly", "active": True},
               {"id": "b", "full_name": "Kouakou Bruno", "active": True, "wialon_driver_id": None},
               {"id": "c", "full_name": "Inconnu", "active": True}]
    assert badges_wialon.auto_links(drivers, mine) == [("a", 9, 3), ("b", 9, 13)]
    t0 = datetime(2026, 12, 1, 7, tzinfo=UTC)
    events = [(t0, 100), (t0 + timedelta(hours=9), 0), (t0 + timedelta(days=1), 555), (t0 + timedelta(days=2), 100)]
    s = badges_wialon.sessions(events, {100: "V1"})
    assert [(x["started_at"], x["ended_at"]) for x in s] == [(t0, t0 + timedelta(hours=9)), (t0 + timedelta(days=2), None)]


# -- base de données ---------------------------------------------------------------------------------------

psycopg = pytest.importorskip("psycopg")


@pytest.fixture
def parc(pg):
    from falcon_fleet.espace_store import EspaceStore
    from falcon_fleet.models import Tenant
    admin_dsn, app_dsn = pg
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        tid = c.execute("""INSERT INTO tenants (slug, name) VALUES ('affect', 'Affect') ON CONFLICT (slug)
                           DO UPDATE SET name = 'Affect' RETURNING id""").fetchone()[0]
        v1, v2 = [c.execute("""INSERT INTO vehicles (tenant_id, label, wialon_unit_id) VALUES (%s, %s, %s)
                               RETURNING id""", (tid, label, unit)).fetchone()[0]
                  for label, unit in (("DOKKER", 100), ("SUZUKI", 200))]
    store = EspaceStore(app_dsn)
    tenant = Tenant(tid, "affect", "Affect", {"referent_telegram_chat_ids": [42]})
    yield store, tenant, v1, v2, admin_dsn
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        for table in ("daily_runs", "driver_badge_sessions", "driver_assignments", "garage_checks", "garage_stays", "vehicle_days",
                      "audit_log", "expenses", "dashboard_readings", "messages", "drivers", "vehicles"):
            c.execute(f"DELETE FROM {table} WHERE tenant_id = %s", (tid,))
        c.execute("DELETE FROM tenants WHERE id = %s", (tid,))


def _history(admin_dsn, tid):
    with psycopg.connect(admin_dsn) as c:
        return c.execute("""SELECT v.label, a.ended_at IS NULL, a.source, a.actor FROM driver_assignments a
                            JOIN vehicles v ON v.id = a.vehicle_id WHERE a.tenant_id = %s
                            ORDER BY a.started_at, a.ended_at NULLS LAST""", (tid,)).fetchall()


def test_chaque_changement_de_vehicule_est_trace(parc):
    store, t, v1, v2, admin_dsn = parc
    store.add_driver(t.id, "KOUAKOU BRUNO", v1, actor="client:ref@a")
    d = store.driver_rows(t.id)[0]["id"]
    assert _history(admin_dsn, t.id) == [("DOKKER", True, "espace", "client:ref@a")]
    store.update_driver(t.id, d, vehicle_id=v1, active=True, actor="client:ref@a")   # rien ne change
    assert len(_history(admin_dsn, t.id)) == 1
    with psycopg.connect(admin_dsn, autocommit=True) as c:   # période ouverte un peu plus tôt
        c.execute("UPDATE driver_assignments SET started_at = now() - interval '2 days' WHERE tenant_id = %s", (t.id,))
    store.update_driver(t.id, d, vehicle_id=v2, active=True, actor="client:ref@a")
    assert _history(admin_dsn, t.id) == [("DOKKER", False, "espace", "client:ref@a"),
                                         ("SUZUKI", True, "espace", "client:ref@a")]
    store.update_driver(t.id, d, vehicle_id=v2, active=False, actor="client:ref@a")   # désactivé : période close
    assert [open_ for _, open_, _, _ in _history(admin_dsn, t.id)] == [False, False]
    # Période passée ajoutée après coup, refusée si elle chevauche.
    now = datetime.now(UTC)
    assert store.add_assignment_period(t.id, d, v2, now - timedelta(days=10), now - timedelta(days=5), "x") is None
    assert store.add_assignment_period(t.id, d, v1, now - timedelta(days=6), now - timedelta(days=4), "x") == "chevauchement"
    rows = store.assignments(t.id, now - timedelta(days=30), now + timedelta(days=1), "Africa/Abidjan")
    assert [(r["vehicle_label"], r["source"]) for r in rows] == [("DOKKER", "espace"), ("SUZUKI", "periode"),
                                                                ("SUZUKI", "espace")]
    added = next(r for r in rows if r["source"] == "periode")
    assert store.delete_assignment_period(t.id, added["id"])["source"] == "periode"
    other = next(r for r in rows if r["source"] == "espace")
    assert store.delete_assignment_period(t.id, other["id"]) is None   # l'historique réel ne s'efface pas


def test_kilometres_et_depenses_pendant_l_affectation(parc):
    store, t, v1, v2, admin_dsn = parc
    store.add_driver(t.id, "A", v1)
    d = store.driver_rows(t.id)[0]["id"]
    now = datetime.now(UTC)
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute("UPDATE driver_assignments SET started_at = %s WHERE driver_id = %s", (now - timedelta(days=3), d))
        for days, km in ((2, 1000), (1, 1250)):
            c.execute("""INSERT INTO dashboard_readings (tenant_id, vehicle_id, driver_id, read_at, odometer_km, recorded)
                         VALUES (%s, %s, %s, %s, %s, true)""", (t.id, v1, d, now - timedelta(days=days), km))
        c.execute("""INSERT INTO expenses (tenant_id, vehicle_id, category, amount_fcfa, liters, status, created_at)
                     VALUES (%s, %s, 'carburant', 30000, 40, 'enregistre', %s),
                            (%s, %s, 'carburant', 99000, 90, 'a_verifier', %s),
                            (%s, %s, 'carburant', 50000, 60, 'valide', %s)""",
                  (t.id, v1, now - timedelta(days=1), t.id, v1, now - timedelta(days=1), t.id, v1, now - timedelta(days=9)))
    row = store.assignments(t.id, now - timedelta(days=30), now + timedelta(days=1), "Africa/Abidjan")[0]
    assert float(row["km_max"]) - float(row["km_min"]) == 250 and row["readings"] == 2
    assert float(row["amount"]) == 30000 and float(row["liters"]) == 40   # à vérifier et hors période exclus


def test_la_prise_du_vehicule_vaut_affectation(parc):
    """« Je prends le véhicule » : affectation à l'heure de la prise, le chauffeur précédent est retiré."""
    store, t, v1, v2, admin_dsn = parc
    store.add_driver(t.id, "KOUAKOU BRUNO", v1)
    store.add_driver(t.id, "MAIGA HAIDARA", None)
    ids = {r["full_name"]: r["id"] for r in store.driver_rows(t.id)}
    bruno, maiga = ids["KOUAKOU BRUNO"], ids["MAIGA HAIDARA"]
    taken = datetime.now(UTC)
    assert store.custody_assign(t.id, maiga, v1, taken, actor="telegram:MAIGA HAIDARA") == [bruno]
    rows = {r["full_name"]: r["vehicle_id"] for r in store.driver_rows(t.id)}
    assert rows == {"KOUAKOU BRUNO": None, "MAIGA HAIDARA": v1}
    assert _history(admin_dsn, t.id) == [("DOKKER", False, "espace", None),
                                         ("DOKKER", True, "garde", "telegram:MAIGA HAIDARA")]
    with psycopg.connect(admin_dsn) as c:
        started = c.execute("SELECT started_at FROM driver_assignments WHERE source = 'garde' AND tenant_id = %s",
                            (t.id,)).fetchone()[0]
    assert abs((started - taken).total_seconds()) < 1                            # à l'heure de la prise
    assert store.driver_at(t.id, v1, datetime.now(UTC)) == maiga
    # Un autre chauffeur resté ouvert sur le véhicule (saisie ancienne) est retiré à la prise suivante.
    store.update_driver(t.id, bruno, vehicle_id=v1, active=True)
    store.update_driver(t.id, maiga, vehicle_id=v1, active=True)
    assert store.custody_assign(t.id, maiga, v1, datetime.now(UTC)) == [bruno]
    # Reprise du même véhicule le lendemain par le même chauffeur : l'affectation continue.
    assert store.custody_assign(t.id, maiga, v1, datetime.now(UTC)) is None
    # Le chauffeur passe sur un autre véhicule : sa période sur le premier se ferme.
    assert store.custody_assign(t.id, maiga, v2, datetime.now(UTC)) == []
    assert [h[:3] for h in _history(admin_dsn, t.id)][-2:] == [("DOKKER", False, "garde"), ("SUZUKI", True, "garde")]


class FakeBadges:
    def __init__(self, bindings, bound=None):
        self.bindings, self.bound = bindings, bound

    def drivers(self):
        return [{"resource_id": 7, "resource_name": "FLOTTE", "id": 13, "name": "KOUAKOU BRUNO", "code": None,
                 "unit": self.bound, "bound_at": datetime.now(UTC) - timedelta(days=60) if self.bound else None},
                {"resource_id": 7, "resource_name": "FLOTTE", "id": 3, "name": "SANS VEHICULE", "code": None,
                 "unit": 100 if self.bound is None else None, "bound_at": None}]

    def driver_bindings(self, resource_id, start, end):
        return {13: self.bindings} if resource_id == 7 else {}


def test_badges_wialon_sessions_et_affectation(parc):
    store, t, v1, v2, admin_dsn = parc
    store.add_driver(t.id, "Bruno Kouakou", v1)
    d = store.driver_rows(t.id)[0]["id"]
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute("UPDATE driver_assignments SET started_at = now() - interval '5 days' WHERE driver_id = %s", (d,))
    now = datetime.now(UTC)
    t1, t2 = now - timedelta(days=2), now - timedelta(hours=3)
    client = FakeBadges([(t1, 100), (t1 + timedelta(hours=8), 0), (t2, 200)])
    assert badges_wialon.sync(store, client, t) == 2
    links = {r["full_name"]: r["wialon_driver_id"] for r in store.badge_links(t.id)}
    assert links == {"Bruno Kouakou": 13}                                         # relié par le nom
    sessions = store.badge_sessions(t.id, now - timedelta(days=7), now)
    assert [(s["vehicle_label"], s["ended_at"] is None) for s in sessions] == [("SUZUKI", True), ("DOKKER", False)]
    assert _history(admin_dsn, t.id)[-2:] == [("DOKKER", False, "espace", None), ("SUZUKI", True, "wialon", "wialon")]
    with psycopg.connect(admin_dsn) as c:
        started = c.execute("SELECT started_at FROM driver_assignments WHERE source = 'wialon' AND tenant_id = %s",
                            (t.id,)).fetchone()[0]
    assert abs((started - t2).total_seconds()) < 1                               # à l'heure du badge
    assert store.driver_rows(t.id)[0]["vehicle_id"] == v2
    # Nouveau passage : idempotent ; la séparation ne retire pas l'affectation.
    client.bindings.append((now - timedelta(hours=1), 0))
    badges_wialon.sync(store, client, t)
    assert len(store.badge_sessions(t.id, now - timedelta(days=7), now)) == 2
    assert store.driver_rows(t.id)[0]["vehicle_id"] == v2
    # Une affectation saisie après le badge fait foi.
    assert store.badge_reassign(t.id, d, v1, now - timedelta(minutes=30)) is True
    store.update_driver(t.id, d, vehicle_id=v2, active=True)
    assert store.badge_reassign(t.id, d, v1, now - timedelta(minutes=10)) is False


def test_badge_pose_avant_la_fenetre(parc):
    store, t, v1, v2, admin_dsn = parc
    store.add_driver(t.id, "Kouakou Bruno", None)
    assert badges_wialon.sync(store, FakeBadges([], bound=200), t) == 1
    s = store.badge_sessions(t.id, datetime.now(UTC) - timedelta(days=90), datetime.now(UTC))
    assert len(s) == 1 and s[0]["vehicle_label"] == "SUZUKI" and s[0]["ended_at"] is None
    assert store.driver_rows(t.id)[0]["vehicle_id"] == v2


class FakeSamples:
    def __init__(self, tz):
        self.tz, self.calls = tz, []

    def samples(self, unit, t0, t1):
        self.calls.append((unit, t0, t1))
        out, day = [], t0
        while day < t1:
            if unit == 100 and day.weekday() != 2:   # le DOKKER ne roule pas le mercredi
                out += [Sample(day + timedelta(hours=8), mileage_km=1000.0), Sample(day + timedelta(hours=9), mileage_km=1042.5)]
            day += timedelta(days=1)
        return out


def test_releve_quotidien_et_question_garage(parc):
    store, t, v1, v2, admin_dsn = parc
    today = date(2026, 12, 4)   # vendredi
    client = FakeSamples(t.tz)
    assert utilisation.collect(store, client, t, today) == 28          # 14 jours × 2 véhicules
    assert len(client.calls) == 4                                       # par tranches de 7 jours
    assert utilisation.collect(store, client, t, today) == 0            # déjà relevés
    days = store.vehicle_days_between(t.id, date(2026, 11, 30), date(2026, 12, 3))
    assert [float(r["km"]) for r in days if r["vehicle_id"] == v1] == [42.5, 42.5, 0, 42.5]
    # SUZUKI à l'arrêt depuis 14 jours : question aux référents, une seule fois.
    sent = []
    sender = SimpleNamespace(send_alert=lambda chat, text, buttons: sent.append((chat, text, buttons)))
    assert utilisation.detect_idle(store, t, today, sender) == ["SUZUKI"]
    assert sent[0][0] == 42 and "SUZUKI n'a pas roulé depuis le" in sent[0][1]
    code = sent[0][2][0][0][1]
    assert re.fullmatch(r"ga:p:[0-9a-f]{32}", code)
    assert utilisation.detect_idle(store, t, today, sender) == []
    check = store.garage_checks_pending(t.id)[0]
    assert "enregistré au garage depuis le" in utilisation.answer(store, t, check["id"], "p", "referent:42")
    assert "déjà reçu une réponse" in utilisation.answer(store, t, check["id"], "n", "referent:42")
    stay = store.garage_stays(t.id)[0]
    assert (stay["vehicle_label"], stay["reason"], stay["entered_on"]) == ("SUZUKI", "panne", check["idle_since"])
    assert store.open_garage_vehicle_ids(t.id) == {v2}
    assert store.close_garage_stay(t.id, stay["id"], stay["entered_on"] - timedelta(days=1), "x") is None
    assert store.close_garage_stay(t.id, stay["id"], today, "x")["left_on"] == today


# -- pages de l'espace client ---------------------------------------------------------------------------------

from test_espace import _plain, connect, csrf_of, espace  # noqa: E402,F401


def test_pages_affectations_utilisation_et_garage(espace, pg):
    app, ids, _ = espace
    admin_dsn, _ = pg
    a = ids["espace-a"]
    lecture = connect(app, "espace-a", "direction@a.example")
    page = _plain(lecture.get("/espace/espace-a/affectations").text)
    assert "Affectations des véhicules" in page and "KOUAKOU BRUNO" in page and "4868 LL 01 · DOKKER" in page
    assert "Ajouter une période passée" not in page and "sans chauffeur" in page   # SUZUKI libre
    csv = lecture.get("/espace/espace-a/affectations.csv")
    assert csv.status_code == 200 and "KOUAKOU BRUNO" in csv.text and csv.text.startswith("﻿Véhicule;")
    assert lecture.get("/espace/espace-a/gestion/garage").status_code == 403
    assert "Utilisation des véhicules" in lecture.get("/espace/espace-a/utilisation").text

    g = connect(app, "espace-a", "referent@a.example")
    csrf = csrf_of(g, "espace-a")
    page = g.get("/espace/espace-a/affectations").text
    assert "Ajouter une période passée" in page
    with psycopg.connect(admin_dsn) as c:
        d1, v1 = c.execute("SELECT id, vehicle_id FROM drivers WHERE tenant_id = %s", (a,)).fetchone()
        v2 = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s AND label = 'SUZUKI'", (a,)).fetchone()[0]
    day = (datetime.now(UTC) - timedelta(days=40)).date()
    r = g.post("/espace/espace-a/affectations", data={"csrf": csrf, "driver_id": str(d1), "vehicle_id": str(v2),
                                                      "du": day.isoformat(), "au": (day + timedelta(days=3)).isoformat()},
               follow_redirects=False)
    assert "ok=periode_ajoutee" in r.headers["location"]
    r = g.post("/espace/espace-a/affectations", data={"csrf": csrf, "driver_id": str(d1), "vehicle_id": str(v2),
                                                      "du": day.isoformat(), "au": day.isoformat()}, follow_redirects=False)
    assert "err=periode_chevauchement" in r.headers["location"]
    # Changement de véhicule dans Gestion > Chauffeurs : tracé avec son auteur.
    g.post(f"/espace/espace-a/gestion/chauffeurs/{d1}", data={"csrf": csrf, "vehicle_id": str(v2), "active": "1"})
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("""SELECT vehicle_id, actor FROM driver_assignments WHERE driver_id = %s AND ended_at IS NULL""",
                         (d1,)).fetchone() == (v2, "client:referent@a.example")

    # Garage : entrée, indicateur, sortie.
    assert "Mettre un véhicule au garage" in g.get("/espace/espace-a/gestion/garage").text
    r = g.post("/espace/espace-a/gestion/garage", data={"csrf": csrf, "vehicle_id": str(v1), "reason": "panne",
                                                        "entered_on": TODAY_.isoformat(), "garage": "Garage du Plateau"},
               follow_redirects=False)
    assert r.headers["location"].endswith("ok=garage_entree")
    r = g.post("/espace/espace-a/gestion/garage", data={"csrf": csrf, "vehicle_id": str(v1), "reason": "panne",
                                                        "entered_on": TODAY_.isoformat()}, follow_redirects=False)
    assert r.headers["location"].endswith("err=garage_deja")
    home = _plain(g.get("/espace/espace-a").text)
    assert "Au garage" in home and "1 / 2" in home and "4868 LL 01 · DOKKER" in home
    util = _plain(g.get("/espace/espace-a/utilisation").text)
    assert "Garage du Plateau" in util and "au garage" in util
    # L'autre client ne voit rien.
    b = connect(app, "espace-b", "direction@b.example")
    assert "KOUAKOU" not in b.get("/espace/espace-b/affectations").text
    assert "Garage du Plateau" not in b.get("/espace/espace-b/utilisation").text
    with psycopg.connect(admin_dsn) as c:
        stay = c.execute("SELECT id FROM garage_stays WHERE tenant_id = %s", (a,)).fetchone()[0]
    r = g.post(f"/espace/espace-a/gestion/garage/{stay}/sortie", data={"csrf": csrf, "left_on": TODAY_.isoformat()},
               follow_redirects=False)
    assert r.headers["location"].endswith("ok=garage_sortie")


def test_question_garage_dans_les_alertes(espace, pg):
    app, ids, _ = espace
    admin_dsn, _ = pg
    a = ids["espace-a"]
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        v2 = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s AND label = 'SUZUKI'", (a,)).fetchone()[0]
        chk = c.execute("""INSERT INTO garage_checks (tenant_id, vehicle_id, idle_since, idle_days)
                           VALUES (%s, %s, %s, 3) RETURNING id""", (a, v2, TODAY_ - timedelta(days=4))).fetchone()[0]
    g = connect(app, "espace-a", "referent@a.example")
    csrf = csrf_of(g, "espace-a")
    page = _plain(g.get("/espace/espace-a/alertes").text)
    assert "SUZUKI n&#39;a pas roulé depuis le" in page and "Au garage ?" in page
    r = g.post(f"/espace/espace-a/gestion/garage/controles/{chk}", data={"csrf": csrf, "reponse": "e", "retour": "accueil"},
               follow_redirects=False)
    assert r.headers["location"].endswith("ok=garage_confirme")
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT reason, entered_on FROM garage_stays WHERE vehicle_id = %s", (v2,)).fetchone() == (
            "entretien", TODAY_ - timedelta(days=4))


TODAY_ = datetime.now(UTC).date()


def test_garde_des_vehicules_dans_les_affectations(espace, pg):
    app, ids, _ = espace
    admin_dsn, _ = pg
    a, b = ids["espace-a"], ids["espace-b"]
    now = datetime.now(UTC)
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        d1, v1 = c.execute("SELECT id, vehicle_id FROM drivers WHERE tenant_id = %s", (a,)).fetchone()
        v2 = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s AND label = 'SUZUKI'", (a,)).fetchone()[0]
        c.execute("""INSERT INTO vehicle_custody (tenant_id, vehicle_id, driver_id, taken_at, taken_km, returned_at,
                         returned_km, returned_to) VALUES (%s, %s, %s, %s, 168000, %s, 168120, 'gestionnaire')""",
                  (a, v2, d1, now - timedelta(hours=6), now - timedelta(hours=3)))
        c.execute("""INSERT INTO vehicle_custody (tenant_id, vehicle_id, driver_id, taken_at, taken_km)
                     VALUES (%s, %s, %s, %s, 168350)""", (a, v1, d1, now - timedelta(hours=2)))
        c.execute("UPDATE tenants SET settings = settings || '{\"vehicle_manager\": \"M. COULIBALY\"}' WHERE id = %s", (a,))
    page = _plain(connect(app, "espace-a", "direction@a.example").get("/espace/espace-a/affectations").text)
    assert "Garde des véhicules" in page and "2 prises de véhicule" in page
    assert "M. COULIBALY" in page and "120" in page and "sous sa garde" in page
    assert "KOUAKOU" not in connect(app, "espace-b", "direction@b.example").get("/espace/espace-b/affectations").text
    assert b


def test_releve_de_secours_depuis_l_espace(parc):
    """Le relevé du matin n'a pas tourné : l'ouverture de l'espace client lance le relevé en arrière-plan."""
    store, t, v1, v2, admin_dsn = parc
    today = date(2026, 12, 4)
    client, memo = FakeSamples(t.tz), {}
    assert utilisation.missing_yesterday(store, t, today)
    assert utilisation.page_collect(store, client, t, today, memo) is True
    for _ in range(100):                       # attend la fin du fil d'arrière-plan
        if t.id not in utilisation._running:
            break
        time_mod.sleep(0.05)
    assert not utilisation.missing_yesterday(store, t, today)
    assert len(store.vehicle_days_between(t.id, date(2026, 11, 3), date(2026, 12, 3))) == 62   # 31 jours × 2
    assert utilisation.page_collect(store, client, t, today, memo) is False                    # rien ne manque
    assert utilisation.page_collect(store, None, t, today, {}) is False                        # pas de Wialon


def test_une_seule_tournee_par_jour(parc, monkeypatch):
    """Tâche planifiée et rattrapage à la première visite : une seule tournée par client et par jour."""
    from falcon_fleet import app as app_mod, jobs
    store, t, v1, v2, admin_dsn = parc
    today = date(2026, 12, 14)
    assert not store.daily_run_done(t.id, today)
    assert store.claim_daily_run(t.id, today, "visite") is True
    assert store.claim_daily_run(t.id, today, "planifiee") is False
    assert store.daily_run_done(t.id, today)
    calls = []
    monkeypatch.setattr(jobs.utilisation, "collect", lambda *a, **k: calls.append(a) or 0)
    jobs.run_daily_alerts(store, {}, date(2026, 12, 15), {t.slug: FakeSamples(t.tz)}, once="visite")
    jobs.run_daily_alerts(store, {}, date(2026, 12, 15), {t.slug: FakeSamples(t.tz)}, once="planifiee")
    assert len([c for c in calls if c[2].id == t.id]) == 1
    assert store.claim_daily_run(t.id, date(2026, 12, 15), "commande") is False   # finie : pas de reprise
    # Tournée commencée il y a plus d'une heure sans être finie (service arrêté) : elle peut être reprise.
    with psycopg.connect(admin_dsn, autocommit=True) as c:
        c.execute("UPDATE daily_runs SET finished_at = NULL, started_at = now() - interval '2 hours' "
                  "WHERE tenant_id = %s AND day = %s", (t.id, today))
    assert not store.daily_run_done(t.id, today)
    assert store.claim_daily_run(t.id, today, "visite") is True
    # Rattrapage sans rien à faire : aucune connexion Telegram ni Wialon ouverte.
    opened = []
    monkeypatch.setattr(app_mod, "_daily_due", lambda s: (False, 600.0))
    assert app_mod._safe_daily(store, lambda: opened.append(1) or {}, None, None, "visite") == 600.0
    assert opened == []


def test_plage_de_la_tournee():
    from uuid import uuid4

    from falcon_fleet import jobs
    from falcon_fleet.models import Tenant
    t = Tenant(uuid4(), "plage", "Plage", {"rules": {"driver_contact_start": "09:30"}})
    tz = t.tz
    assert not jobs.in_daily_window(t, datetime(2026, 12, 14, 8, 15, tzinfo=tz))    # avant l'heure chauffeurs
    assert jobs.in_daily_window(t, datetime(2026, 12, 14, 9, 30, tzinfo=tz))
    assert not jobs.in_daily_window(t, datetime(2026, 12, 14, 19, 5, tzinfo=tz))    # pas de relance la nuit
