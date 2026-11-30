"""Paramétrage d'un client au démarrage, à partir de variables d'environnement (compte propriétaire).

- REFERENT_TELEGRAM_IDS__<SLUG>="123,456" : identifiants Telegram des référents flotte (valeur de
  départ : ignorée dès que la liste a été enregistrée, par exemple depuis l'espace d'administration) ;
- DIRECTION_TELEGRAM_IDS__<SLUG>="789"    : copie des alertes urgentes ;
- TEST_DRIVER_CODE__<SLUG>="essai-xxxx"   : crée un véhicule et un chauffeur d'essai, activables
  par le lien t.me/<bot>?start=essai-xxxx. Pour tester avant l'import du registre réel.
"""

from __future__ import annotations

import json
import logging
import os

from .config import env_key

log = logging.getLogger("falcon_fleet")

TEST_VEHICLE = "ESSAI · véhicule de test"
TEST_PLATE = "ESSAI 0001"


def _ids(raw: str | None) -> list[int] | None:
    if raw is None:
        return None
    # Valeurs non numériques ignorées : Render impose parfois une valeur (« - », « aucun »).
    return [int(x) for x in raw.replace(";", ",").replace(" ", "").split(",") if x.lstrip("-").isdigit()]


def configure_tenants(admin_dsn: str) -> None:
    import psycopg

    with psycopg.connect(admin_dsn, connect_timeout=10) as conn:
        conn.execute("SET client_encoding TO 'UTF8'")
        for tid, slug in conn.execute("SELECT id, slug FROM tenants").fetchall():
            key = env_key(slug)
            for env, setting in ((f"REFERENT_TELEGRAM_IDS__{key}", "referent_telegram_chat_ids"),
                                 (f"DIRECTION_TELEGRAM_IDS__{key}", "direction_telegram_chat_ids")):
                ids = _ids(os.environ.get(env))
                # Valeur de départ seulement : une liste enregistrée depuis l'espace d'administration
                # n'est jamais écrasée au redémarrage.
                if ids is not None and conn.execute(
                        """UPDATE tenants SET settings = jsonb_set(coalesce(settings, '{}'::jsonb), %s, %s::jsonb)
                           WHERE id = %s AND NOT (coalesce(settings, '{}'::jsonb) ? %s)""",
                        ([setting], json.dumps(ids), tid, setting)).rowcount:
                    log.info("%s : %d contact(s) %s", slug, len(ids), setting)
            code = (os.environ.get(f"TEST_DRIVER_CODE__{key}") or "").strip()
            if len(code) >= 6:  # un code trop court (« - », « non ») n'active pas le mode test
                vid = conn.execute(
                    """INSERT INTO vehicles (tenant_id, label, plate, category, odometer_km, odometer_source)
                       VALUES (%s, %s, %s, 'VL', 100000, 'releve')
                       ON CONFLICT (tenant_id, label) DO UPDATE SET plate = EXCLUDED.plate RETURNING id""",
                    (tid, TEST_VEHICLE, TEST_PLATE)).fetchone()[0]
                exists = conn.execute("SELECT 1 FROM drivers WHERE tenant_id = %s AND full_name = %s",
                                      (tid, "Chauffeur d'essai")).fetchone()
                if not exists:
                    conn.execute("""INSERT INTO drivers (tenant_id, full_name, vehicle_id, link_code)
                                    VALUES (%s, %s, %s, %s)""", (tid, "Chauffeur d'essai", vid, code))
                    log.info("%s : chauffeur d'essai créé (code d'activation fourni par TEST_DRIVER_CODE)", slug)
