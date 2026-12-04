"""Chauffeur créé par erreur : nom corrigé, ou suppression s'il n'a aucune donnée."""

import psycopg

from test_espace import _plain, connect, csrf_of, espace  # noqa: F401


def test_corriger_et_supprimer_un_chauffeur(espace, pg):
    app, ids, _ = espace
    admin_dsn, _ = pg
    a = ids["espace-a"]
    g = connect(app, "espace-a", "referent@a.example")
    csrf = csrf_of(g, "espace-a")
    with psycopg.connect(admin_dsn) as c:
        d1, v1 = c.execute("SELECT id, vehicle_id FROM drivers WHERE tenant_id = %s", (a,)).fetchone()
        v2 = c.execute("SELECT id FROM vehicles WHERE tenant_id = %s AND label = 'SUZUKI'", (a,)).fetchone()[0]
    g.post("/espace/espace-a/gestion/chauffeurs", data={"csrf": csrf, "full_name": "Yao Srege", "vehicle_id": str(v2)})
    with psycopg.connect(admin_dsn) as c:
        d2 = c.execute("SELECT id FROM drivers WHERE tenant_id = %s AND full_name = 'Yao Srege'", (a,)).fetchone()[0]
        c.execute("INSERT INTO messages (tenant_id, channel, direction, external_chat_id, body, driver_id) "
                  "VALUES (%s, 'telegram', 'in', '1', 'x', %s)", (a, d1))
        c.commit()
    page = g.get("/espace/espace-a/gestion/chauffeurs").text
    assert f"/gestion/chauffeurs/{d2}/supprimer" in page and f"/gestion/chauffeurs/{d1}/supprimer" not in page

    # Nom corrigé ; un nom déjà porté par un autre chauffeur actif est refusé.
    r = g.post(f"/espace/espace-a/gestion/chauffeurs/{d2}", data={"csrf": csrf, "full_name": "  Yao   Serge ",
                                                                  "vehicle_id": str(v2), "active": "1"},
               follow_redirects=False)
    assert r.headers["location"].endswith("ok=chauffeur_modifie")
    r = g.post(f"/espace/espace-a/gestion/chauffeurs/{d2}", data={"csrf": csrf, "full_name": "kouakou bruno",
                                                                  "vehicle_id": str(v2), "active": "1"},
               follow_redirects=False)
    assert "err=chauffeur_existe" in r.headers["location"]
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT full_name FROM drivers WHERE id = %s", (d2,)).fetchone()[0] == "Yao Serge"

    # Suppression : seulement sans données ; l'affectation automatique part avec lui.
    r = g.post(f"/espace/espace-a/gestion/chauffeurs/{d1}/supprimer", data={"csrf": csrf}, follow_redirects=False)
    assert "err=chauffeur_donnees" in r.headers["location"]
    r = g.post(f"/espace/espace-a/gestion/chauffeurs/{d2}/supprimer", data={"csrf": csrf}, follow_redirects=False)
    assert r.headers["location"].endswith("ok=chauffeur_supprime")
    with psycopg.connect(admin_dsn) as c:
        assert c.execute("SELECT count(*) FROM drivers WHERE id = %s", (d2,)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM driver_assignments WHERE driver_id = %s", (d2,)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM drivers WHERE id = %s", (d1,)).fetchone()[0] == 1
    # Consultation : pas le droit.
    lecture = connect(app, "espace-a", "direction@a.example")
    assert lecture.post(f"/espace/espace-a/gestion/chauffeurs/{d1}/supprimer",
                        data={"csrf": csrf_of(lecture, "espace-a")}).status_code == 403
