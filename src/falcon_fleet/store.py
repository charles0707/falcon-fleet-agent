"""Accès aux données.

`Store` décrit ce dont l'agent a besoin. `PostgresStore` est l'implémentation de production :
chaque opération s'exécute dans une transaction où `app.tenant_id` est fixé, si bien que la base
elle-même refuse de lire ou d'écrire les données d'un autre client. `MemoryStore` sert aux tests.
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import date, datetime, time, timezone
from typing import Iterator, Protocol
from uuid import UUID

from .controls import Advance
from .models import Driver, Expense, Incident, MaintenancePlan, Tenant, Vehicle, VehicleDocument


class Store(Protocol):
    def list_tenants(self) -> list[Tenant]: ...
    def get_tenant(self, slug: str) -> Tenant | None: ...
    def find_driver_by_telegram(self, tenant_id: UUID, user_id: int) -> Driver | None: ...
    def link_driver(self, tenant_id: UUID, code: str, user_id: int, chat_id: int) -> Driver | None: ...
    def get_vehicle(self, tenant_id: UUID, vehicle_id: UUID) -> Vehicle | None: ...
    def record_message(self, tenant_id: UUID, *, channel: str, direction: str, chat_id: int,
                       external_id: str | None, body: str | None, driver_id: UUID | None = None,
                       media_file_key: str | None = None) -> UUID | None: ...
    def forget_message(self, tenant_id: UUID, message_id: UUID) -> None: ...
    def count_messages_out_today(self, tenant_id: UUID, chat_id: int, today: date) -> int: ...
    def add_expense(self, tenant_id: UUID, expense: Expense) -> UUID: ...
    def update_odometer(self, tenant_id: UUID, vehicle_id: UUID, km: float, source: str) -> None: ...
    def add_document(self, tenant_id: UUID, vehicle_id: UUID, *, doc_type: str, number: str | None,
                     expires_on: date | None, file_key: str | None) -> UUID: ...
    def open_incident(self, tenant_id: UUID, incident: Incident) -> UUID: ...
    def add_dashboard_reading(self, tenant_id: UUID, reading: dict) -> UUID: ...
    def dashboard_readings(self, tenant_id: UUID, vehicle_id: UUID, start: datetime, end: datetime) -> list[dict]: ...
    def find_duplicate_reading(self, tenant_id: UUID, file_sha256: str) -> datetime | None: ...
    def set_reading_wialon(self, tenant_id: UUID, reading_id: UUID, status: str,
                           previous_km: float | None) -> None: ...
    def wialon_reading(self, tenant_id: UUID, reading_id: UUID) -> dict | None: ...
    def reading_lights(self, tenant_id: UUID, reading_id: UUID) -> dict | None: ...
    def pending_vehicle_change(self, tenant_id: UUID, driver_id: UUID, since: datetime) -> dict | None: ...
    def recent_readings(self, tenant_id: UUID, vehicle_id: UUID, since: datetime) -> list[dict]: ...
    def set_vehicle_change(self, tenant_id: UUID, reading_id: UUID, status: str, expected: str) -> bool: ...
    def vehicle_changes(self, tenant_id: UUID) -> list[dict]: ...
    def confirm_vehicle_change(self, tenant_id: UUID, reading_id: UUID) -> dict | None: ...
    def wialon_readings(self, tenant_id: UUID, since: datetime) -> list[dict]: ...
    def fuel_expenses_between(self, tenant_id: UUID, vehicle_id: UUID, start: datetime, end: datetime) -> list[dict]: ...
    def flag_expense(self, tenant_id: UUID, expense_id: UUID, anomaly: dict) -> str | None: ...
    def clear_expense_anomaly(self, tenant_id: UUID, expense_id: UUID, code: str) -> str | None: ...
    def complete_fill(self, tenant_id: UUID, expense_id: UUID, *, odometer_km: float | None = None,
                      full_tank: bool | None = None) -> None: ...
    def fuel_fills(self, tenant_id: UUID, start: date, end: date) -> list[dict]: ...
    def fuel_receipts_of_day(self, tenant_id: UUID, day: date, tz: str = "UTC") -> list[tuple[UUID, Expense, str | None]]: ...
    def current_documents(self, tenant_id: UUID, vehicle_id: UUID | None = None) -> list[VehicleDocument]: ...
    def maintenance_plans(self, tenant_id: UUID) -> list[MaintenancePlan]: ...
    def alerts_sent(self, tenant_id: UUID, kind: str, ref_id: UUID) -> set[str]: ...
    def mark_alert_sent(self, tenant_id: UUID, kind: str, ref_id: UUID, stage: str) -> None: ...
    def audit(self, tenant_id: UUID, actor: str, action: str, entity: str,
              entity_id: UUID | None, details: dict | None = None) -> None: ...
    # Contrôle du carburant
    def list_vehicles(self, tenant_id: UUID) -> list[Vehicle]: ...
    def list_drivers(self, tenant_id: UUID, with_inactive: bool = False) -> list[Driver]: ...
    def find_duplicate_expense(self, tenant_id: UUID, *, file_sha256: str | None, receipt_number: str | None,
                               vendor: str | None, spent_on: date | None) -> date | None: ...
    def find_expense(self, tenant_id: UUID, ref: str) -> tuple[UUID, Expense] | None: ...
    def set_expense_status(self, tenant_id: UUID, expense_id: UUID, status: str) -> bool: ...
    def expenses_to_review(self, tenant_id: UUID, limit: int = 10) -> tuple[list[tuple[UUID, Expense]], int]: ...
    def chat_state(self, tenant_id: UUID, chat_id: int, since: datetime) -> dict | None: ...
    def set_chat_state(self, tenant_id: UUID, chat_id: int, state: dict | None) -> None: ...
    def open_custodies(self, tenant_id: UUID) -> list[dict]: ...
    def custody_assign(self, tenant_id: UUID, driver_id: UUID, vehicle_id: UUID, at: datetime,
                       actor: str | None = None) -> list[UUID] | None: ...
    def add_custody(self, tenant_id: UUID, custody: dict) -> UUID: ...
    def close_custody(self, tenant_id: UUID, custody_id: UUID, closing: dict) -> bool: ...
    def add_advance(self, tenant_id: UUID, driver_id: UUID, amount_fcfa: float, given_on: date,
                    method: str, given_by: int | None) -> UUID: ...
    def advances(self, tenant_id: UUID, driver_id: UUID | None = None) -> list[Advance]: ...
    def set_advance_status(self, tenant_id: UUID, advance_id: UUID, status: str) -> None: ...
    def justified_fuel_fcfa(self, tenant_id: UUID, driver_id: UUID, since: date) -> float: ...
    def add_advance_return(self, tenant_id: UUID, driver_id: UUID, amount_fcfa: float, returned_on: date,
                           kind: str = "monnaie", expense_id: UUID | None = None, label: str | None = None) -> UUID: ...
    def spend_for_expense(self, tenant_id: UUID, expense_id: UUID) -> dict | None: ...
    def advance_return(self, tenant_id: UUID, return_id: UUID) -> dict | None: ...
    def decide_advance_return(self, tenant_id: UUID, return_id: UUID, status: str, by: int,
                              amount: float | None = None) -> bool: ...
    def returned_fcfa(self, tenant_id: UUID, driver_id: UUID, since: date, status: str = "confirmee",
                      kind: str | None = None) -> float: ...
    def declared_fuel_liters(self, tenant_id: UUID, vehicle_id: UUID, start: date, end: date) -> float: ...
    def get_secret(self, tenant_id: UUID, kind: str) -> str | None: ...
    def link_contact(self, tenant_id: UUID, code: str, chat_id: int) -> dict | None: ...
    def record_ai_usage(self, tenant_id: UUID, usage, *, purpose: str, ok: bool) -> None: ...
    def count_ai_usage(self, tenant_id: UUID, since: datetime) -> int: ...


COUNTED_EXPENSES = ("enregistre", "valide")


def trace_assignment(conn, source: str, actor: str | None) -> None:
    """Source et auteur d'un changement d'affectation, lus par le déclencheur qui tient l'historique
    (driver_assignments) ; valables jusqu'à la fin de la transaction."""
    conn.execute("SELECT set_config('app.assignment_source', %s, true), set_config('app.actor', %s, true)",
                 (source, actor or ""))

CHANGE_READING = """r.id, r.driver_id, r.vehicle_id, r.read_at, r.odometer_km::float AS odometer_km, r.fuel_level_pct,
                    r.file_key, r.proposed_vehicle_id, r.change_status, v.label AS vehicle_label,
                    v.odometer_km::float AS vehicle_km, p.label AS proposed_label, p.odometer_km::float AS proposed_km,
                    p.wialon_unit_id AS proposed_unit_id, d.full_name AS driver_name,
                    d.telegram_chat_id AS driver_chat_id"""

WIALON_READING = """r.id, r.vehicle_id, r.driver_id, r.read_at, r.odometer_km::float AS odometer_km, r.file_key,
                    r.wialon_status, r.wialon_previous_km::float AS wialon_previous_km, r.wialon_updated_at,
                    v.label AS vehicle_label, v.wialon_unit_id"""


def expense_ref(expense_id: UUID) -> str:
    """Référence courte d'une dépense, à taper dans /valider ou /rejeter."""
    return str(expense_id)[:8]


class DuplicateReceipt(Exception):
    """La même photo vient d'être enregistrée par un traitement concurrent."""


# ------------------------------------------------------------------------------------------------
# PostgreSQL

CONNECT_TIMEOUT_S = 10  # une base injoignable doit échouer vite, pas bloquer le service


class PostgresStore:
    def __init__(self, dsn: str):
        import psycopg
        from psycopg.rows import dict_row
        self._psycopg = psycopg
        self._dict_row = dict_row
        self._dsn = dsn

    @contextmanager
    def _tx(self, tenant_id: UUID | None = None) -> Iterator:
        with self._psycopg.connect(self._dsn, row_factory=self._dict_row, connect_timeout=CONNECT_TIMEOUT_S) as conn:
            conn.execute("SET client_encoding TO 'UTF8'")
            with conn.transaction():
                if tenant_id is not None:
                    conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
                yield conn

    @staticmethod
    def _tenant(row) -> Tenant:
        return Tenant(row["id"], row["slug"], row["name"], row["settings"] or {},
                      row.get("timezone") or "Africa/Abidjan")

    @staticmethod
    def _driver(row) -> Driver:
        return Driver(row["id"], row["tenant_id"], row["full_name"], row["vehicle_id"],
                      row["telegram_user_id"], row["telegram_chat_id"], row["link_code"], row["active"])

    def list_tenants(self) -> list[Tenant]:
        with self._tx() as c:
            return [self._tenant(r) for r in c.execute("SELECT * FROM tenants ORDER BY slug")]

    def get_tenant(self, slug: str) -> Tenant | None:
        with self._tx() as c:
            row = c.execute("SELECT * FROM tenants WHERE slug = %s", (slug,)).fetchone()
            return self._tenant(row) if row else None

    def find_driver_by_telegram(self, tenant_id, user_id):
        with self._tx(tenant_id) as c:
            row = c.execute("SELECT * FROM drivers WHERE telegram_user_id = %s AND active",
                            (user_id,)).fetchone()
            return self._driver(row) if row else None

    def link_driver(self, tenant_id, code, user_id, chat_id):
        with self._tx(tenant_id) as c:
            row = c.execute(
                """UPDATE drivers SET telegram_user_id = %s, telegram_chat_id = %s, link_code = NULL
                   WHERE link_code = %s AND active RETURNING *""",
                (user_id, chat_id, code)).fetchone()
            return self._driver(row) if row else None

    def get_vehicle(self, tenant_id, vehicle_id):
        with self._tx(tenant_id) as c:
            r = c.execute("SELECT * FROM vehicles WHERE id = %s", (vehicle_id,)).fetchone()
            return self._vehicle(r) if r else None

    @staticmethod
    def _vehicle(r) -> Vehicle:
        f = lambda x: float(x) if x is not None else None  # noqa: E731
        return Vehicle(r["id"], r["tenant_id"], r["label"], r["category"], r["plate"],
                       f(r["odometer_km"]), f(r["fuel_reference_l_100km"]), f(r["fuel_reference_l_h"]),
                       r["fuel_control"], r["fuel_type"], f(r["tank_capacity_l"]), r["wialon_unit_id"],
                       r.get("odometer_at"), r.get("odometer_source"),
                       model=r.get("model"))

    def record_message(self, tenant_id, *, channel, direction, chat_id, external_id, body,
                       driver_id=None, media_file_key=None):
        with self._tx(tenant_id) as c:
            row = c.execute(
                """INSERT INTO messages (tenant_id, channel, direction, driver_id, external_chat_id,
                                         external_message_id, body, media_file_key)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT DO NOTHING RETURNING id""",
                (tenant_id, channel, direction, driver_id, str(chat_id), external_id, body,
                 media_file_key)).fetchone()
            return row["id"] if row else None

    def forget_message(self, tenant_id, message_id):
        with self._tx(tenant_id) as c:
            c.execute("DELETE FROM messages WHERE id = %s", (message_id,))

    def count_messages_out_today(self, tenant_id, chat_id, today):
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT count(*) AS n FROM messages WHERE direction = 'out'
                   AND external_chat_id = %s AND created_at::date = %s""",
                (str(chat_id), today)).fetchone()["n"]

    def add_expense(self, tenant_id, e: Expense):
        try:
            return self._insert_expense(tenant_id, e)
        except self._psycopg.errors.UniqueViolation as err:
            raise DuplicateReceipt from err

    def _insert_expense(self, tenant_id, e: Expense):
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO expenses (tenant_id, vehicle_id, driver_id, category, spent_on,
                       amount_fcfa, liters, odometer_km, vendor, receipt_file_key,
                       extraction_confidence, status, source_message_id, receipt_number,
                       receipt_time, file_sha256, anomalies, full_tank, station_brand, station_place,
                       station_lat, station_lon, station_located, station_place_source)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, e.vehicle_id, e.driver_id, e.category, e.spent_on, e.amount_fcfa,
                 e.liters, e.odometer_km, e.vendor, e.receipt_file_key, e.extraction_confidence,
                 e.status, e.source_message_id, e.receipt_number, e.receipt_time, e.file_sha256,
                 json.dumps(e.anomalies), e.full_tank, e.station_brand, e.station_place,
                 e.station_lat, e.station_lon, e.station_located,
                 "recu" if e.station_place else None)).fetchone()["id"]

    # -- lieu des pleins (stations.locate_pending) --------------------------------------------------

    def fuel_to_locate(self, tenant_id, limit: int) -> list[dict]:
        """Pleins sans position (véhicule balisé, 120 derniers jours : historique Wialon) ou sans lieu, pas
        essayés depuis un jour ; jamais essayés d'abord, puis les essais les plus anciens."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT e.id, e.spent_on, e.receipt_time, e.created_at, e.station_lat, e.station_lon,
                          e.station_located, e.station_place, v.wialon_unit_id
                     FROM expenses e LEFT JOIN vehicles v ON v.id = e.vehicle_id
                    WHERE e.category = 'carburant' AND e.status <> 'rejete'
                      AND (e.station_lookup_at IS NULL OR e.station_lookup_at < now() - interval '1 day')
                      AND ((e.station_lat IS NULL AND v.wialon_unit_id IS NOT NULL
                            AND e.created_at > now() - interval '120 days')
                           OR (e.station_lat IS NOT NULL AND e.station_place IS NULL))
                    ORDER BY e.station_lookup_at NULLS FIRST, e.created_at DESC LIMIT %s""", (limit,)).fetchall()

    def fuel_places(self, tenant_id) -> list[dict]:
        """Positions de pleins dont le lieu est connu (pour nommer un plein pris au même endroit)."""
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT station_lat, station_lon, station_place FROM expenses
                                 WHERE category = 'carburant' AND status <> 'rejete' AND station_lat IS NOT NULL
                                   AND station_place IS NOT NULL
                                 ORDER BY created_at DESC LIMIT 500""").fetchall()

    def set_station_location(self, tenant_id, expense_id, point, located, place, source) -> None:
        """Note l'essai et ce qu'il a trouvé ; ne remplace jamais un lieu ou une position déjà connus."""
        with self._tx(tenant_id) as c:
            c.execute("""UPDATE expenses SET station_lookup_at = now(),
                             station_lat = coalesce(station_lat, %s), station_lon = coalesce(station_lon, %s),
                             station_located = coalesce(station_located, %s),
                             station_place_source = CASE WHEN station_place IS NULL THEN %s
                                                         ELSE station_place_source END,
                             station_place = coalesce(station_place, %s)
                           WHERE id = %s""",
                      (point[0] if point else None, point[1] if point else None, located if point else None,
                       source if place else None, place, expense_id))

    def update_odometer(self, tenant_id, vehicle_id, km, source):
        with self._tx(tenant_id) as c:
            c.execute("""UPDATE vehicles SET odometer_km = %s, odometer_source = %s, odometer_at = now()
                         WHERE id = %s""", (km, source, vehicle_id))

    def add_document(self, tenant_id, vehicle_id, *, doc_type, number, expires_on, file_key):
        with self._tx(tenant_id) as c:
            c.execute("""UPDATE vehicle_documents SET status = 'remplace'
                         WHERE vehicle_id = %s AND doc_type = %s AND status = 'en_vigueur'""",
                      (vehicle_id, doc_type))
            return c.execute(
                """INSERT INTO vehicle_documents (tenant_id, vehicle_id, doc_type, number,
                       expires_on, file_key) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, vehicle_id, doc_type, number, expires_on, file_key)).fetchone()["id"]

    def add_dashboard_reading(self, tenant_id, reading):
        """Relevé du tableau de bord (keys : vehicle_id, driver_id, read_at, odometer_km, fuel_level_pct,
        warning_lights, file_key, recorded). Le niveau de carburant d'un relevé retenu devient celui du véhicule."""
        r = reading
        with self._tx(tenant_id) as c:
            rid = c.execute(
                """INSERT INTO dashboard_readings (tenant_id, vehicle_id, driver_id, read_at, odometer_km,
                       fuel_level_pct, warning_lights, file_key, recorded, file_sha256, anomalies,
                       proposed_vehicle_id, change_status, sent_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, r["vehicle_id"], r["driver_id"], r["read_at"], r["odometer_km"], r["fuel_level_pct"],
                 list(r["warning_lights"]), r["file_key"], r["recorded"], r.get("file_sha256"),
                 json.dumps(r.get("anomalies") or []), r.get("proposed_vehicle_id"),
                 r.get("change_status"), r.get("sent_at"))).fetchone()["id"]
            if r["recorded"] and r["vehicle_id"] and r["fuel_level_pct"] is not None:
                c.execute("""UPDATE vehicles SET fuel_level_pct = %s, fuel_level_at = %s
                             WHERE id = %s AND (fuel_level_at IS NULL OR fuel_level_at <= %s)""",
                          (r["fuel_level_pct"], r["read_at"], r["vehicle_id"], r["read_at"]))
            return rid

    def dashboard_readings(self, tenant_id, vehicle_id, start, end):
        """Relevés retenus d'un véhicule sur la période, du plus ancien au plus récent."""
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT read_at, odometer_km::float AS odometer_km, fuel_level_pct, sent_at
                                FROM dashboard_readings WHERE vehicle_id = %s AND recorded
                                  AND read_at BETWEEN %s AND %s ORDER BY read_at""",
                             (vehicle_id, start, end)).fetchall()

    def set_reading_wialon(self, tenant_id, reading_id, status, previous_km):
        """Suite donnée au compteur Wialon pour ce relevé ; previous_km None garde l'ancienne valeur notée."""
        with self._tx(tenant_id) as c:
            c.execute("""UPDATE dashboard_readings SET wialon_status = %s, wialon_updated_at = now(),
                                wialon_previous_km = coalesce(%s, wialon_previous_km) WHERE id = %s""",
                      (status, previous_km, reading_id))

    def wialon_reading(self, tenant_id, reading_id):
        with self._tx(tenant_id) as c:
            return c.execute(f"""SELECT {WIALON_READING} FROM dashboard_readings r
                                 LEFT JOIN vehicles v ON v.id = r.vehicle_id WHERE r.id = %s""", (reading_id,)).fetchone()

    def reading_lights(self, tenant_id, reading_id):
        """Voyants relevés sur une photo du tableau de bord : véhicule, chauffeur, voyants, photo."""
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT vehicle_id, driver_id, warning_lights, file_key, read_at,
                                       proposed_vehicle_id FROM dashboard_readings WHERE id = %s""", (reading_id,)).fetchone()

    def wialon_readings(self, tenant_id, since):
        """Compteurs Wialon à valider ou en erreur, et ceux recalés ou annulés depuis « since »."""
        with self._tx(tenant_id) as c:
            return c.execute(f"""SELECT {WIALON_READING} FROM dashboard_readings r
                                 JOIN vehicles v ON v.id = r.vehicle_id
                                 WHERE r.wialon_status IN ('a_valider', 'erreur')
                                    OR (r.wialon_status IS NOT NULL AND r.wialon_updated_at >= %s)
                                 ORDER BY r.read_at DESC""", (since,)).fetchall()

    def recent_readings(self, tenant_id, vehicle_id, since):
        """Tous les relevés d'un véhicule depuis « since », retenus ou non, du plus ancien au plus récent."""
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT read_at, odometer_km::float AS odometer_km, recorded, anomalies
                                FROM dashboard_readings WHERE vehicle_id = %s AND read_at >= %s
                                ORDER BY read_at""", (vehicle_id, since)).fetchall()

    def pending_vehicle_change(self, tenant_id, driver_id, since):
        """Dernière question « As-tu changé de véhicule ? » restée sans réponse du chauffeur."""
        with self._tx(tenant_id) as c:
            return c.execute(f"""SELECT {CHANGE_READING} FROM dashboard_readings r
                                 JOIN vehicles p ON p.id = r.proposed_vehicle_id
                                 LEFT JOIN vehicles v ON v.id = r.vehicle_id LEFT JOIN drivers d ON d.id = r.driver_id
                                 WHERE r.driver_id = %s AND r.change_status = 'question' AND r.read_at >= %s
                                 ORDER BY r.read_at DESC LIMIT 1""", (driver_id, since)).fetchone()

    def set_vehicle_change(self, tenant_id, reading_id, status, expected):
        """Passe le changement de véhicule de « expected » à « status ». False s'il a déjà été traité."""
        with self._tx(tenant_id) as c:
            return c.execute("""UPDATE dashboard_readings SET change_status = %s
                                WHERE id = %s AND change_status = %s""", (status, reading_id, expected)).rowcount == 1

    def vehicle_changes(self, tenant_id):
        """Changements de véhicule annoncés par les chauffeurs, à confirmer par le référent."""
        with self._tx(tenant_id) as c:
            return c.execute(f"""SELECT {CHANGE_READING} FROM dashboard_readings r
                                 JOIN vehicles p ON p.id = r.proposed_vehicle_id
                                 LEFT JOIN vehicles v ON v.id = r.vehicle_id LEFT JOIN drivers d ON d.id = r.driver_id
                                 WHERE r.change_status = 'a_confirmer' ORDER BY r.read_at""").fetchall()

    def confirm_vehicle_change(self, tenant_id, reading_id, actor=None):
        """Le référent confirme : le chauffeur est affecté au nouveau véhicule et le relevé y est enregistré
        (compteur et niveau de carburant). Renvoie le relevé, ou None s'il a déjà été traité."""
        with self._tx(tenant_id) as c:
            r = c.execute(f"""SELECT {CHANGE_READING} FROM dashboard_readings r
                              JOIN vehicles p ON p.id = r.proposed_vehicle_id
                              LEFT JOIN vehicles v ON v.id = r.vehicle_id LEFT JOIN drivers d ON d.id = r.driver_id
                              WHERE r.id = %s AND r.change_status = 'a_confirmer' FOR UPDATE OF r""",
                          (reading_id,)).fetchone()
            if r is None:
                return None
            c.execute("""UPDATE dashboard_readings SET change_status = 'confirme', vehicle_id = proposed_vehicle_id,
                                recorded = true WHERE id = %s""", (reading_id,))
            if r["driver_id"]:
                trace_assignment(c, "telegram", actor)
                c.execute("UPDATE drivers SET vehicle_id = %s WHERE id = %s", (r["proposed_vehicle_id"], r["driver_id"]))
            c.execute("""UPDATE vehicles SET odometer_km = %s, odometer_source = 'photo', odometer_at = now()
                         WHERE id = %s AND (odometer_km IS NULL OR odometer_km <= %s)""",
                      (r["odometer_km"], r["proposed_vehicle_id"], r["odometer_km"]))
            if r["fuel_level_pct"] is not None:
                c.execute("""UPDATE vehicles SET fuel_level_pct = %s, fuel_level_at = %s
                             WHERE id = %s AND (fuel_level_at IS NULL OR fuel_level_at <= %s)""",
                          (r["fuel_level_pct"], r["read_at"], r["proposed_vehicle_id"], r["read_at"]))
            return r

    def find_duplicate_reading(self, tenant_id, file_sha256):
        with self._tx(tenant_id) as c:
            row = c.execute("""SELECT read_at FROM dashboard_readings WHERE file_sha256 = %s
                               ORDER BY read_at LIMIT 1""", (file_sha256,)).fetchone()
            return row["read_at"] if row else None

    def fuel_expenses_between(self, tenant_id, vehicle_id, start, end):
        """Reçus de carburant non rejetés d'un véhicule, datés à l'heure du ticket si elle est lue
        (sinon à l'heure d'envoi), entre start et end."""
        with self._tx(tenant_id) as c:
            tz = c.execute("SELECT timezone FROM tenants WHERE id = %s", (tenant_id,)).fetchone()["timezone"]
            return c.execute(
                """SELECT id, liters::float AS liters, status, at, odometer_km, full_tank FROM (
                       SELECT id, liters, status, odometer_km::float AS odometer_km, full_tank,
                              CASE WHEN spent_on IS NOT NULL AND receipt_time IS NOT NULL
                                   THEN (spent_on + receipt_time) AT TIME ZONE %s ELSE created_at END AS at
                       FROM expenses WHERE vehicle_id = %s AND category = 'carburant' AND status <> 'rejete') e
                   WHERE at BETWEEN %s AND %s ORDER BY at""", (tz, vehicle_id, start, end)).fetchall()

    def flag_expense(self, tenant_id, expense_id, anomaly):
        """Ajoute un contrôle en échec à un reçu ; un reçu enregistré repasse « à vérifier »."""
        with self._tx(tenant_id) as c:
            row = c.execute("""UPDATE expenses SET anomalies = anomalies || %s::jsonb,
                                   status = CASE WHEN status = 'enregistre' THEN 'a_verifier' ELSE status END
                               WHERE id = %s RETURNING status""", (json.dumps([anomaly]), expense_id)).fetchone()
            return row["status"] if row else None

    def fuel_fills(self, tenant_id, start, end):
        """Pleins de carburant comptés (enregistrés ou validés) de la période, tous véhicules."""
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT id, vehicle_id, driver_id, liters, odometer_km, spent_on, created_at,
                                       full_tank
                                FROM expenses WHERE category = 'carburant' AND status IN ('enregistre', 'valide')
                                  AND coalesce(spent_on, created_at::date) BETWEEN %s AND %s""",
                             (start, end)).fetchall()

    def fuel_receipts_of_day(self, tenant_id, day, tz="UTC"):
        """Reçus de carburant du jour (date du reçu, sinon date d'envoi chez le client), rejetés exceptés, dans
        l'ordre du plein, avec le nom du véhicule (même désactivé depuis)."""
        with self._tx(tenant_id) as c:
            rows = c.execute("""SELECT e.*, v.label AS vehicle_label FROM expenses e
                                LEFT JOIN vehicles v ON v.id = e.vehicle_id
                                WHERE e.category = 'carburant' AND e.status <> 'rejete'
                                  AND coalesce(e.spent_on, (e.created_at AT TIME ZONE %s)::date) = %s
                                ORDER BY e.receipt_time NULLS LAST, e.created_at""", (tz, day)).fetchall()
        f = lambda x: float(x) if x is not None else None  # noqa: E731
        return [(r["id"], Expense(r["category"], r["vehicle_id"], r["driver_id"], r["spent_on"], f(r["amount_fcfa"]),
                                  f(r["liters"]), odometer_km=f(r["odometer_km"]), vendor=r["vendor"],
                                  status=r["status"], receipt_time=r["receipt_time"], anomalies=r["anomalies"] or [],
                                  full_tank=r["full_tank"], station_brand=r["station_brand"],
                                  station_place=r["station_place"]), r["vehicle_label"])
                for r in rows]

    def complete_fill(self, tenant_id, expense_id, *, odometer_km=None, full_tank=None):
        """Complète un plein : kilométrage repris d'un relevé s'il manque (le premier relevé l'emporte),
        plein complet ou appoint (la dernière réponse l'emporte)."""
        with self._tx(tenant_id) as c:
            c.execute("""UPDATE expenses SET odometer_km = coalesce(odometer_km, %s),
                                full_tank = coalesce(%s, full_tank) WHERE id = %s AND category = 'carburant'""",
                      (odometer_km, full_tank, expense_id))

    def clear_expense_anomaly(self, tenant_id, expense_id, code):
        """Retire un contrôle levé (photo attendue reçue). Un reçu « à vérifier » pour ce seul motif est
        enregistré. Renvoie le statut du reçu, ou None s'il ne portait pas ce contrôle."""
        with self._tx(tenant_id) as c:
            row = c.execute(
                """UPDATE expenses SET
                       anomalies = (SELECT coalesce(jsonb_agg(a), '[]'::jsonb) FROM jsonb_array_elements(anomalies) a
                                    WHERE a->>'code' <> %(code)s),
                       status = CASE WHEN status = 'a_verifier' AND jsonb_array_length(anomalies) = 1
                                          AND anomalies @> %(only)s::jsonb THEN 'enregistre' ELSE status END
                   WHERE id = %(id)s AND anomalies @> %(has)s::jsonb RETURNING status""",
                {"code": code, "id": expense_id, "has": json.dumps([{"code": code}]),
                 "only": json.dumps([{"code": code, "seul": True}])}).fetchone()
            return row["status"] if row else None

    def open_incident(self, tenant_id, i: Incident):
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO incidents (tenant_id, vehicle_id, driver_id, kind, occurred_at, description)
                   VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, i.vehicle_id, i.driver_id, i.kind, i.occurred_at, i.description)
            ).fetchone()["id"]

    # -- sinistres (accidents) ---------------------------------------------------------------------

    def open_claim(self, tenant_id, incident_id, i: Incident, created_by: str = "chauffeur") -> UUID | None:
        """Dossier sinistre d'un accident signalé : les questions commencent par le tiers."""
        with self._tx(tenant_id) as c:
            row = c.execute(
                """INSERT INTO claims (tenant_id, incident_id, vehicle_id, driver_id, occurred_at, description,
                                       driver_step, created_by)
                   VALUES (%s, %s, %s, %s, coalesce(%s, now()), %s, 'tiers', %s)
                   ON CONFLICT (incident_id) DO NOTHING RETURNING id""",
                (tenant_id, incident_id, i.vehicle_id, i.driver_id, i.occurred_at, i.description,
                 created_by)).fetchone()
            return row["id"] if row else None

    def claim_brief(self, tenant_id, claim_id) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT id, vehicle_id, driver_step, status FROM claims WHERE id = %s",
                             (claim_id,)).fetchone()

    def driver_open_claim(self, tenant_id, driver_id, since) -> dict | None:
        """Dernier dossier ouvert par ce chauffeur depuis « since » (questions et photos en cours)."""
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT * FROM claims WHERE driver_id = %s AND created_at >= %s
                                AND status NOT IN ('indemnise', 'clos') ORDER BY created_at DESC LIMIT 1""",
                             (driver_id, since)).fetchone()

    def claim_driver_answer(self, tenant_id, claim_id, step: str, field: str, value, next_step: str) -> dict | None:
        """Réponse du chauffeur à la question « step » ; None si elle a déjà reçu une réponse."""
        from psycopg import sql
        query = sql.SQL("""UPDATE claims SET {} = %s, driver_step = %s, updated_at = now()
                           WHERE id = %s AND driver_step = %s RETURNING *""").format(sql.Identifier(field))
        with self._tx(tenant_id) as c:
            return c.execute(query, (value, next_step, claim_id, step)).fetchone()

    def claim_location(self, tenant_id, claim_id, location: str) -> None:
        """Lieu écrit par le chauffeur après les photos : la série de questions est terminée."""
        with self._tx(tenant_id) as c:
            row = c.execute("""UPDATE claims SET location = %s, driver_step = NULL, updated_at = now()
                               WHERE id = %s RETURNING incident_id""", (location, claim_id)).fetchone()
            if row and row["incident_id"]:
                c.execute("UPDATE incidents SET location = %s WHERE id = %s", (location, row["incident_id"]))

    def add_claim_piece(self, tenant_id, claim_id, vehicle_id, *, kind: str, title: str, file_key: str,
                        media_type: str, added_by: str, doc_date=None, note: str | None = None) -> UUID:
        """Pièce du sinistre, rangée aussi dans le dossier administratif du véhicule."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO vehicle_pieces (tenant_id, vehicle_id, claim_id, kind, title, doc_date, note,
                       file_key, media_type, added_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, vehicle_id, claim_id, kind, title, doc_date, note, file_key, media_type,
                 added_by)).fetchone()["id"]

    def current_documents(self, tenant_id, vehicle_id=None):
        with self._tx(tenant_id) as c:
            rows = c.execute(
                """SELECT d.id, d.vehicle_id, v.label, d.doc_type, d.expires_on,
                          coalesce(array_agg(dr.telegram_chat_id) FILTER
                                   (WHERE dr.telegram_chat_id IS NOT NULL), '{}') AS chats
                   FROM vehicle_documents d
                   JOIN vehicles v ON v.id = d.vehicle_id AND v.active
                   LEFT JOIN drivers dr ON dr.vehicle_id = v.id AND dr.active
                   WHERE d.status = 'en_vigueur' AND (%s::uuid IS NULL OR d.vehicle_id = %s::uuid)
                   GROUP BY d.id, v.label ORDER BY d.expires_on NULLS LAST""",
                (vehicle_id, vehicle_id)).fetchall()
            return [VehicleDocument(r["id"], r["vehicle_id"], r["label"], r["doc_type"],
                                    r["expires_on"], list(r["chats"])) for r in rows]

    def maintenance_plans(self, tenant_id):
        with self._tx(tenant_id) as c:
            rows = c.execute(
                """SELECT p.*, v.label, v.category, v.odometer_km FROM maintenance_plans p
                   JOIN vehicles v ON v.id = p.vehicle_id AND v.active""").fetchall()
            f = lambda x: float(x) if x is not None else None  # noqa: E731
            return [MaintenancePlan(r["id"], r["vehicle_id"], r["label"], r["category"], r["operation"],
                                    r["interval_km"], r["interval_months"], f(r["last_done_km"]),
                                    r["last_done_on"], f(r["odometer_km"])) for r in rows]

    def alerts_sent(self, tenant_id, kind, ref_id):
        with self._tx(tenant_id) as c:
            return {r["stage"] for r in c.execute(
                "SELECT stage FROM alerts_sent WHERE kind = %s AND ref_id = %s", (kind, ref_id))}

    def mark_alert_sent(self, tenant_id, kind, ref_id, stage):
        with self._tx(tenant_id) as c:
            c.execute("""INSERT INTO alerts_sent (tenant_id, kind, ref_id, stage)
                         VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (tenant_id, kind, ref_id, stage))

    def record_ai_usage(self, tenant_id, usage, *, purpose, ok):
        with self._tx(tenant_id) as c:
            c.execute("""INSERT INTO ai_usage (tenant_id, model, purpose, ok, fallback, input_tokens, output_tokens,
                                               cache_creation_tokens, cache_read_tokens, cost_usd)
                         VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                      (tenant_id, usage.model, purpose, ok, usage.fallback, usage.input_tokens, usage.output_tokens,
                       usage.cache_creation_tokens, usage.cache_read_tokens, round(usage.cost_usd, 6)))

    def count_ai_usage(self, tenant_id, since):
        with self._tx(tenant_id) as c:
            return c.execute("SELECT count(*) AS n FROM ai_usage WHERE created_at >= %s", (since,)).fetchone()["n"]

    def audit(self, tenant_id, actor, action, entity, entity_id, details=None):
        with self._tx(tenant_id) as c:
            c.execute("""INSERT INTO audit_log (tenant_id, actor, action, entity, entity_id, details)
                         VALUES (%s,%s,%s,%s,%s,%s)""",
                      (tenant_id, actor, action, entity, entity_id, json.dumps(details or {}, default=str)))

    # -- contrôle du carburant -------------------------------------------------------------------

    def list_vehicles(self, tenant_id):
        with self._tx(tenant_id) as c:
            return [self._vehicle(r) for r in c.execute("SELECT * FROM vehicles WHERE active ORDER BY label")]

    # -- badges Wialon ----------------------------------------------------------------------------

    def badge_links(self, tenant_id):
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT id, full_name, active, vehicle_id, wialon_driver_code, wialon_resource_id,
                                       wialon_driver_id FROM drivers ORDER BY full_name""").fetchall()

    def link_wialon_driver(self, tenant_id, driver_id, resource_id, wialon_driver_id, actor=None):
        """Relie un chauffeur à un chauffeur Wialon (None : délie). Un badge ne sert qu'à un chauffeur."""
        with self._tx(tenant_id) as c:
            if wialon_driver_id is not None:
                c.execute("""UPDATE drivers SET wialon_resource_id = NULL, wialon_driver_id = NULL
                             WHERE wialon_resource_id = %s AND wialon_driver_id = %s AND id <> %s""",
                          (resource_id, wialon_driver_id, driver_id))
            c.execute("UPDATE drivers SET wialon_resource_id = %s, wialon_driver_id = %s WHERE id = %s",
                      (resource_id if wialon_driver_id is not None else None, wialon_driver_id, driver_id))
            c.execute("""INSERT INTO audit_log (tenant_id, actor, action, entity, entity_id, details)
                         VALUES (%s, %s, 'badge_wialon_relie', 'driver', %s, %s)""",
                      (tenant_id, actor or "agent", driver_id,
                       json.dumps({"ressource": resource_id, "chauffeur_wialon": wialon_driver_id})))

    def badge_last_start(self, tenant_id):
        with self._tx(tenant_id) as c:
            return c.execute("SELECT max(started_at) AS m FROM driver_badge_sessions").fetchone()["m"]

    def save_badge_sessions(self, tenant_id, driver_id, rows, first_event_at):
        """Enregistre les sessions relues ; une session restée ouverte avant le premier événement relu est
        fermée à cet événement."""
        with self._tx(tenant_id) as c:
            c.execute("""UPDATE driver_badge_sessions SET ended_at = %s, synced_at = now()
                         WHERE driver_id = %s AND ended_at IS NULL AND started_at < %s""",
                      (first_event_at, driver_id, first_event_at))
            for r in rows:
                c.execute("""INSERT INTO driver_badge_sessions (tenant_id, driver_id, vehicle_id, started_at, ended_at)
                             VALUES (%s, %s, %s, %s, %s)
                             ON CONFLICT (tenant_id, driver_id, started_at) DO UPDATE
                             SET vehicle_id = EXCLUDED.vehicle_id, ended_at = EXCLUDED.ended_at, synced_at = now()""",
                          (tenant_id, driver_id, r["vehicle_id"], r["started_at"], r["ended_at"]))

    def badge_reassign(self, tenant_id, driver_id, vehicle_id, at):
        """Le chauffeur a badgé sur `vehicle_id` à `at` : si c'est un autre véhicule que celui déclaré, et plus
        récent que la dernière affectation, l'affectation change à l'heure du badge. True si changée."""
        with self._tx(tenant_id) as c:
            d = c.execute("SELECT vehicle_id, active FROM drivers WHERE id = %s FOR UPDATE", (driver_id,)).fetchone()
            if d is None or not d["active"] or d["vehicle_id"] == vehicle_id:
                return False
            if c.execute("SELECT 1 FROM driver_assignments WHERE driver_id = %s AND started_at >= %s",
                         (driver_id, at)).fetchone():
                return False   # une affectation plus récente que le badge fait foi
            trace_assignment(c, "wialon", "wialon")
            c.execute("""UPDATE driver_assignments SET ended_at = %s, ended_by = 'wialon'
                         WHERE driver_id = %s AND ended_at IS NULL""", (at, driver_id))
            c.execute("""INSERT INTO driver_assignments (tenant_id, driver_id, vehicle_id, started_at, source, actor)
                         VALUES (%s, %s, %s, %s, 'wialon', 'wialon')""", (tenant_id, driver_id, vehicle_id, at))
            c.execute("UPDATE drivers SET vehicle_id = %s WHERE id = %s", (vehicle_id, driver_id))
            return True

    def custody_assign(self, tenant_id, driver_id, vehicle_id, at, actor=None):
        """Prise du véhicule déclarée sur Telegram : le chauffeur devient affecté au véhicule à l'heure de la
        prise, et le chauffeur qui l'avait jusque-là ne l'est plus. Rien ne change si le chauffeur est déjà
        le dernier affecté à ce véhicule, ou si une affectation plus récente que la prise fait foi.
        Renvoie les chauffeurs retirés du véhicule (liste vide si rien n'a changé), ou None sans changement."""
        with self._tx(tenant_id) as c:
            # Le véhicule d'abord : deux prises simultanées du même véhicule passent l'une après l'autre.
            if c.execute("SELECT 1 FROM vehicles WHERE id = %s FOR UPDATE", (vehicle_id,)).fetchone() is None:
                return None
            d = c.execute("SELECT vehicle_id, active FROM drivers WHERE id = %s FOR UPDATE", (driver_id,)).fetchone()
            if d is None or not d["active"]:
                return None
            holders = {r["driver_id"] for r in c.execute(
                "SELECT driver_id FROM driver_assignments WHERE vehicle_id = %s AND ended_at IS NULL", (vehicle_id,))}
            if d["vehicle_id"] == vehicle_id and holders == {driver_id}:
                return None   # déjà seul affecté à ce véhicule : l'affectation continue
            if c.execute("""SELECT 1 FROM driver_assignments WHERE (driver_id = %s OR vehicle_id = %s)
                              AND started_at >= %s""", (driver_id, vehicle_id, at)).fetchone():
                return None   # une affectation plus récente que la prise fait foi
            trace_assignment(c, "garde", actor)
            others = [r["driver_id"] for r in c.execute(
                """UPDATE driver_assignments SET ended_at = %s, ended_by = 'garde'
                   WHERE ended_at IS NULL AND (driver_id = %s OR vehicle_id = %s) RETURNING driver_id""",
                (at, driver_id, vehicle_id)) if r["driver_id"] != driver_id]
            c.execute("""INSERT INTO driver_assignments (tenant_id, driver_id, vehicle_id, started_at, source, actor)
                         VALUES (%s, %s, %s, %s, 'garde', %s)""", (tenant_id, driver_id, vehicle_id, at, actor))
            c.execute("UPDATE drivers SET vehicle_id = %s WHERE id = %s", (vehicle_id, driver_id))
            if others:
                c.execute("UPDATE drivers SET vehicle_id = NULL WHERE id = ANY(%s) AND vehicle_id = %s",
                          (others, vehicle_id))
            return others

    # -- garage et utilisation -------------------------------------------------------------------------

    def vehicle_days_between(self, tenant_id: UUID, start: date, end: date) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM vehicle_days WHERE day BETWEEN %s AND %s ORDER BY day",
                             (start, end)).fetchall()

    def garage_stays(self, tenant_id: UUID, start: date | None = None, end: date | None = None) -> list[dict]:
        """Séjours au garage : ceux en cours, et ceux qui touchent [start, end] si la période est donnée."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT g.*, v.label AS vehicle_label FROM garage_stays g JOIN vehicles v ON v.id = g.vehicle_id
                   WHERE g.left_on IS NULL
                      OR (%(start)s::date IS NOT NULL AND g.entered_on <= %(end)s AND g.left_on > %(start)s)
                   ORDER BY g.left_on IS NOT NULL, g.entered_on DESC""",
                {"start": start, "end": end}).fetchall()

    def add_garage_stay(self, tenant_id: UUID, vehicle_id: UUID, values: dict, actor: str) -> UUID | None:
        """Met un véhicule au garage. None s'il y est déjà (un seul séjour ouvert par véhicule)."""
        with self._tx(tenant_id) as c:
            if c.execute("SELECT 1 FROM vehicles WHERE id = %s FOR UPDATE", (vehicle_id,)).fetchone() is None:
                return None
            if c.execute("SELECT 1 FROM garage_stays WHERE vehicle_id = %s AND left_on IS NULL",
                         (vehicle_id,)).fetchone():
                return None
            return c.execute(
                """INSERT INTO garage_stays (tenant_id, vehicle_id, entered_on, reason, garage, details,
                                             expected_out, incident_id, claim_id, created_by)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (tenant_id, vehicle_id, values["entered_on"], values["reason"], values.get("garage"),
                 values.get("details"), values.get("expected_out"), values.get("incident_id"),
                 values.get("claim_id"), actor)).fetchone()["id"]

    def close_garage_stay(self, tenant_id: UUID, stay_id: UUID, left_on: date, actor: str) -> dict | None:
        """Sortie du garage. None si le séjour est déjà clos ou si la date précède l'entrée."""
        with self._tx(tenant_id) as c:
            return c.execute("""UPDATE garage_stays SET left_on = %s, closed_by = %s
                                WHERE id = %s AND left_on IS NULL AND entered_on <= %s
                                RETURNING *""", (left_on, actor, stay_id, left_on)).fetchone()

    def set_garage_expected_out(self, tenant_id: UUID, stay_id: UUID, expected_out: date | None) -> bool:
        with self._tx(tenant_id) as c:
            return c.execute("""UPDATE garage_stays SET expected_out = %s
                                WHERE id = %s AND left_on IS NULL AND (%s::date IS NULL OR %s >= entered_on)
                                RETURNING id""", (expected_out, stay_id, expected_out, expected_out)).fetchone() is not None

    def delete_garage_stay(self, tenant_id: UUID, stay_id: UUID) -> dict | None:
        """Annule une mise au garage saisie par erreur."""
        with self._tx(tenant_id) as c:
            return c.execute("DELETE FROM garage_stays WHERE id = %s RETURNING *", (stay_id,)).fetchone()


    def open_garage_vehicle_ids(self, tenant_id) -> set:
        with self._tx(tenant_id) as c:
            return {r["vehicle_id"] for r in c.execute("SELECT vehicle_id FROM garage_stays WHERE left_on IS NULL")}

    def vehicle_days_since(self, tenant_id, since) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM vehicle_days WHERE day >= %s ORDER BY day", (since,)).fetchall()

    def garage_check_create(self, tenant_id, vehicle_id, idle_since, idle_days):
        """Nouvelle question « au garage ? ». None si cet arrêt a déjà fait l'objet d'une question."""
        with self._tx(tenant_id) as c:
            row = c.execute("""INSERT INTO garage_checks (tenant_id, vehicle_id, idle_since, idle_days)
                               VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id""",
                            (tenant_id, vehicle_id, idle_since, idle_days)).fetchone()
            return row["id"] if row else None

    def garage_checks_answered(self, tenant_id, vehicle_id) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM garage_checks WHERE vehicle_id = %s ORDER BY idle_since DESC",
                             (vehicle_id,)).fetchall()

    def garage_checks_pending(self, tenant_id) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT g.*, v.label AS vehicle_label FROM garage_checks g
                                JOIN vehicles v ON v.id = g.vehicle_id
                                WHERE g.status = 'a_confirmer' ORDER BY g.idle_since""").fetchall()

    def garage_check_answer(self, tenant_id, check_id, reason, actor):
        """Réponse du référent : reason (motif) met le véhicule au garage depuis le premier jour d'arrêt ;
        None : le véhicule est disponible. Renvoie la question traitée, ou None si elle l'a déjà été."""
        with self._tx(tenant_id) as c:
            chk = c.execute("""SELECT g.*, v.label AS vehicle_label FROM garage_checks g
                               JOIN vehicles v ON v.id = g.vehicle_id
                               WHERE g.id = %s AND g.status = 'a_confirmer' FOR UPDATE OF g""",
                            (check_id,)).fetchone()
            if chk is None:
                return None
            stay_id = None
            if reason:
                open_stay = c.execute("SELECT id FROM garage_stays WHERE vehicle_id = %s AND left_on IS NULL",
                                      (chk["vehicle_id"],)).fetchone()
                stay_id = open_stay["id"] if open_stay else c.execute(
                    """INSERT INTO garage_stays (tenant_id, vehicle_id, entered_on, reason, details, created_by)
                       VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                    (tenant_id, chk["vehicle_id"], chk["idle_since"], reason,
                     "Arrêt repéré par l'agent, confirmé par le référent", actor)).fetchone()["id"]
            c.execute("""UPDATE garage_checks SET status = %s, stay_id = %s, answered_by = %s, answered_at = now()
                         WHERE id = %s""", ("confirme" if reason else "refuse", stay_id, actor, check_id))
            return {**chk, "stay_id": stay_id}

    # -- utilisation des véhicules (relevé quotidien Wialon) ---------------------------------------

    def daily_run_done(self, tenant_id, day) -> bool:
        """Vrai si la tournée du jour est faite, ou commencée il y a moins d'une heure."""
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT 1 FROM daily_runs WHERE day = %s
                                AND (finished_at IS NOT NULL OR started_at > now() - interval '1 hour')""",
                             (day,)).fetchone() is not None

    def claim_daily_run(self, tenant_id, day, trigger: str) -> bool:
        """Réserve la tournée du jour pour ce client ; faux si elle est faite ou en cours. Une tournée
        commencée il y a plus d'une heure sans être finie (service arrêté) peut être reprise."""
        with self._tx(tenant_id) as c:
            return c.execute("""INSERT INTO daily_runs (tenant_id, day, trigger) VALUES (%s, %s, %s)
                                ON CONFLICT (tenant_id, day) DO UPDATE
                                    SET trigger = EXCLUDED.trigger, started_at = now()
                                    WHERE daily_runs.finished_at IS NULL
                                      AND daily_runs.started_at <= now() - interval '1 hour'
                                RETURNING day""", (tenant_id, day, trigger)).fetchone() is not None

    def finish_daily_run(self, tenant_id, day) -> None:
        with self._tx(tenant_id) as c:
            c.execute("UPDATE daily_runs SET finished_at = now() WHERE day = %s", (day,))

    def vehicle_days_known(self, tenant_id, since):
        with self._tx(tenant_id) as c:
            return {(r["vehicle_id"], r["day"]) for r in c.execute(
                "SELECT vehicle_id, day FROM vehicle_days WHERE day >= %s", (since,))}

    def save_vehicle_days(self, tenant_id, rows):
        with self._tx(tenant_id) as c:
            for r in rows:
                c.execute("""INSERT INTO vehicle_days (tenant_id, vehicle_id, day, km, engine_hours, messages)
                             VALUES (%s, %s, %s, %s, %s, %s)
                             ON CONFLICT (tenant_id, vehicle_id, day) DO UPDATE
                             SET km = EXCLUDED.km, engine_hours = EXCLUDED.engine_hours,
                                 messages = EXCLUDED.messages, computed_at = now()""",
                          (tenant_id, r["vehicle_id"], r["day"], r["km"], r["engine_hours"], r["messages"]))

    def list_drivers(self, tenant_id, with_inactive=False):
        with self._tx(tenant_id) as c:
            return [self._driver(r) for r in c.execute(
                "SELECT * FROM drivers WHERE active OR %s ORDER BY full_name", (with_inactive,))]

    def find_duplicate_expense(self, tenant_id, *, file_sha256, receipt_number, vendor, spent_on):
        with self._tx(tenant_id) as c:
            row = c.execute(
                """SELECT coalesce(spent_on, created_at::date) AS d FROM expenses
                   WHERE status <> 'rejete' AND (
                         (%(sha)s::text IS NOT NULL AND file_sha256 = %(sha)s)
                      OR (%(num)s::text IS NOT NULL AND receipt_number = %(num)s
                          AND spent_on IS NOT DISTINCT FROM %(on)s::date
                          AND coalesce(vendor, '') = coalesce(%(vendor)s::text, '')))
                   ORDER BY created_at LIMIT 1""",
                {"sha": file_sha256, "num": receipt_number, "on": spent_on, "vendor": vendor}).fetchone()
            return row["d"] if row else None

    def find_expense(self, tenant_id, ref):
        ref = (ref or "").strip().lower()
        if len(ref) < 6 or not all(ch in "0123456789abcdef-" for ch in ref):
            return None
        with self._tx(tenant_id) as c:
            rows = c.execute("SELECT * FROM expenses WHERE id::text LIKE %s LIMIT 2", (ref + "%",)).fetchall()
            if len(rows) != 1:
                return None
            r = rows[0]
            f = lambda x: float(x) if x is not None else None  # noqa: E731
            return r["id"], Expense(r["category"], r["vehicle_id"], r["driver_id"], r["spent_on"],
                                    f(r["amount_fcfa"]), f(r["liters"]), status=r["status"],
                                    anomalies=r["anomalies"] or [], vendor=r["vendor"],
                                    receipt_file_key=r["receipt_file_key"])

    def expenses_to_review(self, tenant_id, limit=10):
        """Reçus « à vérifier », les plus anciens d'abord (au plus « limit »), et leur nombre total."""
        with self._tx(tenant_id) as c:
            total = c.execute("SELECT count(*) AS n FROM expenses WHERE status = 'a_verifier'").fetchone()["n"]
            rows = c.execute("""SELECT * FROM expenses WHERE status = 'a_verifier' ORDER BY created_at
                                LIMIT %s""", (limit,)).fetchall()
        f = lambda x: float(x) if x is not None else None  # noqa: E731
        return [(r["id"], Expense(r["category"], r["vehicle_id"], r["driver_id"], r["spent_on"], f(r["amount_fcfa"]),
                                  f(r["liters"]), vendor=r["vendor"], receipt_file_key=r["receipt_file_key"],
                                  status=r["status"], anomalies=r["anomalies"] or []))
                for r in rows], total

    def chat_state(self, tenant_id, chat_id, since):
        """Étape en cours d'une conversation menée par boutons, si elle date d'après « since »."""
        with self._tx(tenant_id) as c:
            row = c.execute("SELECT state FROM chat_states WHERE chat_id = %s AND updated_at >= %s",
                            (chat_id, since)).fetchone()
        return row["state"] if row else None

    def set_chat_state(self, tenant_id, chat_id, state):
        with self._tx(tenant_id) as c:
            if state is None:
                c.execute("DELETE FROM chat_states WHERE chat_id = %s", (chat_id,))
            else:
                c.execute("""INSERT INTO chat_states (tenant_id, chat_id, state) VALUES (%s, %s, %s)
                             ON CONFLICT (tenant_id, chat_id) DO UPDATE SET state = EXCLUDED.state,
                                                                          updated_at = now()""",
                          (tenant_id, chat_id, json.dumps(state)))

    # -- garde des véhicules (prise et remise des clés) ---------------------------------------------

    def open_custodies(self, tenant_id):
        """Gardes en cours : véhicule pris et pas encore remis."""
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT * FROM vehicle_custody WHERE returned_at IS NULL
                                ORDER BY taken_at""").fetchall()

    def add_custody(self, tenant_id, custody):
        k = custody
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO vehicle_custody (tenant_id, vehicle_id, driver_id, taken_at, taken_reading_id,
                       taken_km, taken_fuel_pct) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, k["vehicle_id"], k["driver_id"], k["taken_at"], k.get("reading_id"), k.get("km"),
                 k.get("fuel_pct"))).fetchone()["id"]

    def close_custody(self, tenant_id, custody_id, closing):
        """Remise des clés ; sans effet sur une garde déjà close."""
        k = closing
        with self._tx(tenant_id) as c:
            return c.execute(
                """UPDATE vehicle_custody SET returned_at = %s, returned_reading_id = %s, returned_km = %s,
                       returned_fuel_pct = %s, returned_to = %s, returned_to_driver_id = %s, note = %s
                   WHERE id = %s AND returned_at IS NULL""",
                (k["returned_at"], k.get("reading_id"), k.get("km"), k.get("fuel_pct"), k["to"],
                 k.get("to_driver_id"), k.get("note"), custody_id)).rowcount == 1

    def set_expense_status(self, tenant_id, expense_id, status):
        """Décision du référent : seul un reçu encore « à vérifier » peut être tranché."""
        with self._tx(tenant_id) as c:
            return c.execute("""UPDATE expenses SET status = %s, reviewed_at = now()
                                WHERE id = %s AND status = 'a_verifier' RETURNING id""",
                             (status, expense_id)).fetchone() is not None

    def add_advance(self, tenant_id, driver_id, amount_fcfa, given_on, method, given_by):
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO fuel_advances (tenant_id, driver_id, amount_fcfa, given_on, method, given_by)
                   VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, driver_id, amount_fcfa, given_on, method, given_by)).fetchone()["id"]

    def advances(self, tenant_id, driver_id=None):
        with self._tx(tenant_id) as c:
            rows = c.execute("""SELECT * FROM fuel_advances WHERE (%s::uuid IS NULL OR driver_id = %s::uuid)
                                ORDER BY given_on, created_at""", (driver_id, driver_id)).fetchall()
            return [Advance(r["id"], r["driver_id"], float(r["amount_fcfa"]), r["given_on"], r["method"],
                            r["status"]) for r in rows]

    def set_advance_status(self, tenant_id, advance_id, status):
        with self._tx(tenant_id) as c:
            c.execute("""UPDATE fuel_advances SET status = %s,
                         confirmed_at = CASE WHEN %s = 'confirmee' THEN now() ELSE confirmed_at END
                         WHERE id = %s""", (status, status, advance_id))

    def justified_fuel_fcfa(self, tenant_id, driver_id, since):
        """Avances justifiées : reçus de carburant comptés, plus la monnaie rendue confirmée par le référent."""
        with self._tx(tenant_id) as c:
            receipts = float(c.execute(
                """SELECT coalesce(sum(amount_fcfa), 0) AS s FROM expenses
                   WHERE driver_id = %s AND category = 'carburant' AND status = ANY(%s)
                   AND coalesce(spent_on, created_at::date) >= %s""",
                (driver_id, list(COUNTED_EXPENSES), since)).fetchone()["s"])
        return receipts + self.returned_fcfa(tenant_id, driver_id, since)

    def add_advance_return(self, tenant_id, driver_id, amount_fcfa, returned_on, kind="monnaie", expense_id=None,
                           label=None):
        """Justificatif d'avance à confirmer par le référent : monnaie rendue, ou autre dépense payée avec
        l'avance (`kind` « depense », rattachée au reçu `expense_id`)."""
        with self._tx(tenant_id) as c:
            return c.execute("""INSERT INTO advance_returns (tenant_id, driver_id, amount_fcfa, returned_on, kind,
                                                             expense_id, label)
                                VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                             (tenant_id, driver_id, amount_fcfa, returned_on, kind, expense_id,
                              label)).fetchone()["id"]

    def spend_for_expense(self, tenant_id, expense_id):
        """Part d'un reçu déjà déclarée payée avec l'avance (en attente ou acceptée), s'il y en a une."""
        with self._tx(tenant_id) as c:
            row = c.execute("""SELECT * FROM advance_returns WHERE expense_id = %s AND status <> 'contestee'
                               ORDER BY created_at DESC LIMIT 1""", (expense_id,)).fetchone()
        return {**row, "amount_fcfa": float(row["amount_fcfa"])} if row else None

    def advance_return(self, tenant_id, return_id):
        with self._tx(tenant_id) as c:
            row = c.execute("SELECT * FROM advance_returns WHERE id = %s", (return_id,)).fetchone()
        return {**row, "amount_fcfa": float(row["amount_fcfa"])} if row else None

    def decide_advance_return(self, tenant_id, return_id, status, by, amount=None):
        """Le référent confirme (ou conteste) la monnaie rendue ; une seule décision par retour. `amount` :
        somme réellement reçue quand elle diffère de la déclaration (la déclaration est gardée à part)."""
        with self._tx(tenant_id) as c:
            return c.execute("""UPDATE advance_returns SET status = %s, decided_by = %s, decided_at = now(),
                                       declared_fcfa = CASE WHEN %s::numeric IS NULL THEN declared_fcfa
                                                            ELSE amount_fcfa END,
                                       amount_fcfa = coalesce(%s::numeric, amount_fcfa)
                                WHERE id = %s AND status = 'en_attente' RETURNING id""",
                             (status, by, amount, amount, return_id)).fetchone() is not None

    def returned_fcfa(self, tenant_id, driver_id, since, status="confirmee", kind=None):
        """Somme des justificatifs d'avance (monnaie rendue et autres dépenses, ou un seul `kind`)."""
        with self._tx(tenant_id) as c:
            return float(c.execute("""SELECT coalesce(sum(amount_fcfa), 0) AS s FROM advance_returns
                                      WHERE driver_id = %s AND status = %s AND returned_on >= %s
                                      AND (%s::text IS NULL OR kind = %s)""",
                                   (driver_id, status, since, kind, kind)).fetchone()["s"])

    def get_secret(self, tenant_id, kind):
        """Jeton chiffré saisi dans l'espace admin (déchiffré par l'appelant, voir runtime.py)."""
        with self._tx(tenant_id) as c:
            row = c.execute("SELECT ciphertext FROM tenant_secrets WHERE kind = %s", (kind,)).fetchone()
            return row["ciphertext"] if row else None

    def declared_fuel_liters(self, tenant_id, vehicle_id, start, end):
        with self._tx(tenant_id) as c:
            return float(c.execute(
                """SELECT coalesce(sum(liters), 0) AS s FROM expenses
                   WHERE vehicle_id = %s AND category = 'carburant' AND status <> 'rejete'
                   AND spent_on BETWEEN %s AND %s""", (vehicle_id, start, end)).fetchone()["s"])

    def link_contact(self, tenant_id, code, chat_id):
        """Lien t.me/<bot>?start=<code> ouvert par un utilisateur de l'espace : son compte Telegram est
        ajouté aux référents (rôle Gestion) ou à la direction (Consultation), sans identifiant à recopier."""
        with self._tx(tenant_id) as c:
            row = c.execute("""UPDATE client_users SET telegram_chat_id = %s, telegram_link_code = NULL
                               WHERE telegram_link_code = %s AND active RETURNING full_name, role""",
                            (chat_id, code)).fetchone()
            if row:
                _set_contact(c, tenant_id, chat_id, row["role"])
            return row


def _set_contact(conn, tenant_id: UUID, chat_id: int, role: str | None) -> None:
    """Range un identifiant Telegram dans les référents (gestion) ou la direction (lecture) du client,
    et le retire de l'autre liste ; role None le retire des deux. Verrouille la ligne du client."""
    row = conn.execute("SELECT settings FROM tenants WHERE id = %s FOR UPDATE", (tenant_id,)).fetchone()
    settings = dict(row["settings"] or {})
    for key, wanted in (("referent_telegram_chat_ids", role == "gestion"),
                        ("direction_telegram_chat_ids", role == "lecture")):
        ids = [int(x) for x in settings.get(key, []) if int(x) != int(chat_id)]
        if wanted:
            ids.append(int(chat_id))
        settings[key] = ids
    conn.execute("UPDATE tenants SET settings = %s WHERE id = %s", (json.dumps(settings), tenant_id))


# ------------------------------------------------------------------------------------------------
# Mémoire (tests et démonstrations)

class MemoryStore:
    def __init__(self):
        self.tenants: dict[UUID, Tenant] = {}
        self.vehicles: dict[UUID, Vehicle] = {}
        self.drivers: dict[UUID, Driver] = {}
        self.messages: list[dict] = []
        self.expenses: list[tuple[UUID, UUID, Expense]] = []
        self.documents: list[dict] = []
        self.incidents: list[tuple[UUID, UUID, Incident]] = []
        self.plans: list[tuple[UUID, MaintenancePlan]] = []
        self.sent: set[tuple] = set()
        self.audit_log: list[dict] = []
        self.fuel_advances: list[tuple[UUID, Advance]] = []
        self.secrets: dict[tuple[UUID, str], str] = {}
        self.contact_codes: dict[tuple[UUID, str], dict] = {}
        self.ai_usage: list[dict] = []
        self.readings: list[dict] = []
        self.chat_states: dict[tuple[UUID, int], tuple[dict, datetime]] = {}
        self.claims: list[dict] = []
        self.claim_pieces: list[dict] = []
        self.custodies: list[dict] = []

    # Aides de construction pour les tests
    def add_tenant(self, slug: str, name: str, settings: dict | None = None) -> Tenant:
        t = Tenant(uuid.uuid4(), slug, name, settings or {})
        self.tenants[t.id] = t
        return t

    def add_vehicle(self, tenant: Tenant, label: str, **kw) -> Vehicle:
        v = Vehicle(uuid.uuid4(), tenant.id, label, **kw)
        self.vehicles[v.id] = v
        return v

    def add_driver(self, tenant: Tenant, name: str, **kw) -> Driver:
        d = Driver(uuid.uuid4(), tenant.id, name, **kw)
        self.drivers[d.id] = d
        return d

    # Store
    def list_tenants(self):
        return sorted(self.tenants.values(), key=lambda t: t.slug)

    def get_tenant(self, slug):
        return next((t for t in self.tenants.values() if t.slug == slug), None)

    def find_driver_by_telegram(self, tenant_id, user_id):
        return next((d for d in self.drivers.values()
                     if d.tenant_id == tenant_id and d.telegram_user_id == user_id), None)

    def link_driver(self, tenant_id, code, user_id, chat_id):
        for d in self.drivers.values():
            if d.tenant_id == tenant_id and d.link_code and d.link_code == code:
                d.telegram_user_id, d.telegram_chat_id, d.link_code = user_id, chat_id, None
                return d
        return None

    def get_vehicle(self, tenant_id, vehicle_id):
        v = self.vehicles.get(vehicle_id)
        return v if v and v.tenant_id == tenant_id else None

    def record_message(self, tenant_id, *, channel, direction, chat_id, external_id, body,
                       driver_id=None, media_file_key=None):
        key = (tenant_id, channel, direction, str(chat_id), external_id)
        if external_id is not None and any(m["key"] == key for m in self.messages):
            return None
        mid = uuid.uuid4()
        self.messages.append({"id": mid, "key": key, "tenant_id": tenant_id, "direction": direction,
                              "chat_id": chat_id, "body": body, "driver_id": driver_id,
                              "at": datetime.now(timezone.utc)})
        return mid

    def forget_message(self, tenant_id, message_id):
        self.messages = [m for m in self.messages if not (m["tenant_id"] == tenant_id and m["id"] == message_id)]

    def count_messages_out_today(self, tenant_id, chat_id, today):
        return sum(1 for m in self.messages if m["tenant_id"] == tenant_id and m["direction"] == "out"
                   and m["chat_id"] == chat_id and m["at"].date() == today)

    def add_expense(self, tenant_id, expense):
        eid = uuid.uuid4()
        self.expenses.append((tenant_id, eid, expense))
        return eid

    def update_odometer(self, tenant_id, vehicle_id, km, source):
        v = self.get_vehicle(tenant_id, vehicle_id)
        if v:
            v.odometer_km, v.odometer_at, v.odometer_source = km, datetime.now(timezone.utc), source

    def add_document(self, tenant_id, vehicle_id, *, doc_type, number, expires_on, file_key):
        for d in self.documents:
            if d["tenant_id"] == tenant_id and d["vehicle_id"] == vehicle_id and d["doc_type"] == doc_type:
                d["status"] = "remplace"
        did = uuid.uuid4()
        self.documents.append({"id": did, "tenant_id": tenant_id, "vehicle_id": vehicle_id,
                               "doc_type": doc_type, "number": number, "expires_on": expires_on,
                               "file_key": file_key, "status": "en_vigueur"})
        return did

    def add_dashboard_reading(self, tenant_id, reading):
        rid = uuid.uuid4()
        self.readings.append({"id": rid, "tenant_id": tenant_id, **reading})
        return rid

    def reading_lights(self, tenant_id, reading_id):
        r = next((r for r in self.readings if r["tenant_id"] == tenant_id and r["id"] == reading_id), None)
        return {k: r.get(k) for k in ("vehicle_id", "driver_id", "warning_lights", "file_key", "read_at",
                                    "proposed_vehicle_id")} if r else None

    def dashboard_readings(self, tenant_id, vehicle_id, start, end):
        return sorted((r for r in self.readings if r["tenant_id"] == tenant_id and r["vehicle_id"] == vehicle_id
                       and r["recorded"] and start <= r["read_at"] <= end), key=lambda r: r["read_at"])

    def set_reading_wialon(self, tenant_id, reading_id, status, previous_km):
        r = next(r for r in self.readings if r["tenant_id"] == tenant_id and r["id"] == reading_id)
        r.update(wialon_status=status, wialon_updated_at=datetime.now(timezone.utc))
        if previous_km is not None:
            r["wialon_previous_km"] = previous_km

    def _wialon_row(self, r):
        v = self.vehicles.get(r["vehicle_id"])
        return {"id": r["id"], "vehicle_id": r["vehicle_id"], "driver_id": r["driver_id"], "read_at": r["read_at"],
                "odometer_km": r["odometer_km"], "file_key": r["file_key"],
                "wialon_status": r.get("wialon_status"), "wialon_previous_km": r.get("wialon_previous_km"),
                "wialon_updated_at": r.get("wialon_updated_at"), "vehicle_label": v.label if v else None,
                "wialon_unit_id": v.wialon_unit_id if v else None}

    def wialon_reading(self, tenant_id, reading_id):
        r = next((r for r in self.readings if r["tenant_id"] == tenant_id and r["id"] == reading_id), None)
        return self._wialon_row(r) if r else None

    def wialon_readings(self, tenant_id, since):
        rows = [self._wialon_row(r) for r in self.readings if r["tenant_id"] == tenant_id and r.get("wialon_status")
                and (r["wialon_status"] in ("a_valider", "erreur") or r["wialon_updated_at"] >= since)]
        return sorted(rows, key=lambda r: r["read_at"], reverse=True)

    def _change_row(self, r):
        v, p, d = (self.vehicles.get(r["vehicle_id"]), self.vehicles.get(r.get("proposed_vehicle_id")),
                   self.drivers.get(r["driver_id"]))
        return {"id": r["id"], "driver_id": r["driver_id"], "vehicle_id": r["vehicle_id"], "read_at": r["read_at"],
                "odometer_km": r["odometer_km"], "fuel_level_pct": r["fuel_level_pct"], "file_key": r["file_key"],
                "proposed_vehicle_id": r.get("proposed_vehicle_id"), "change_status": r.get("change_status"),
                "vehicle_label": v.label if v else None, "vehicle_km": v.odometer_km if v else None,
                "proposed_label": p.label if p else None, "proposed_km": p.odometer_km if p else None,
                "proposed_unit_id": p.wialon_unit_id if p else None,
                "driver_name": d.full_name if d else None, "driver_chat_id": d.telegram_chat_id if d else None}

    def recent_readings(self, tenant_id, vehicle_id, since):
        return sorted(({"read_at": r["read_at"], "odometer_km": r["odometer_km"], "recorded": r["recorded"],
                        "anomalies": r.get("anomalies") or []} for r in self.readings
                       if r["tenant_id"] == tenant_id and r["vehicle_id"] == vehicle_id and r["read_at"] >= since),
                      key=lambda r: r["read_at"])

    def pending_vehicle_change(self, tenant_id, driver_id, since):
        rows = [r for r in self.readings if r["tenant_id"] == tenant_id and r["driver_id"] == driver_id
                and r.get("change_status") == "question" and r["read_at"] >= since]
        return self._change_row(max(rows, key=lambda r: r["read_at"])) if rows else None

    def set_vehicle_change(self, tenant_id, reading_id, status, expected):
        r = next((r for r in self.readings if r["tenant_id"] == tenant_id and r["id"] == reading_id), None)
        if not r or r.get("change_status") != expected:
            return False
        r["change_status"] = status
        return True

    def vehicle_changes(self, tenant_id):
        return [self._change_row(r) for r in sorted(self.readings, key=lambda r: r["read_at"])
                if r["tenant_id"] == tenant_id and r.get("change_status") == "a_confirmer"]

    def confirm_vehicle_change(self, tenant_id, reading_id, actor=None):
        r = next((r for r in self.readings if r["tenant_id"] == tenant_id and r["id"] == reading_id), None)
        if not r or r.get("change_status") != "a_confirmer":
            return None
        row = self._change_row(r)
        r.update(change_status="confirme", vehicle_id=r["proposed_vehicle_id"], recorded=True)
        if r["driver_id"] in self.drivers:
            self.drivers[r["driver_id"]].vehicle_id = r["proposed_vehicle_id"]
        p = self.vehicles[r["proposed_vehicle_id"]]
        if p.odometer_km is None or p.odometer_km <= r["odometer_km"]:
            p.odometer_km, p.odometer_at = r["odometer_km"], datetime.now(timezone.utc)
        return row

    def find_duplicate_reading(self, tenant_id, file_sha256):
        return next((r["read_at"] for r in self.readings
                     if r["tenant_id"] == tenant_id and r.get("file_sha256") == file_sha256), None)

    def fuel_expenses_between(self, tenant_id, vehicle_id, start, end):
        out = []
        tz = self.tenants[tenant_id].tz if tenant_id in self.tenants else timezone.utc
        for t, eid, e in self.expenses:
            if t != tenant_id or e.vehicle_id != vehicle_id or e.category != "carburant" or e.status == "rejete":
                continue
            at = (datetime.combine(e.spent_on, e.receipt_time, tz) if e.spent_on and e.receipt_time
                  else getattr(e, "created_at", None) or datetime.now(timezone.utc))
            if start <= at <= end:
                out.append({"id": eid, "liters": e.liters, "status": e.status, "at": at,
                            "odometer_km": e.odometer_km, "full_tank": e.full_tank})
        return sorted(out, key=lambda x: x["at"])

    def flag_expense(self, tenant_id, expense_id, anomaly):
        for t, eid, e in self.expenses:
            if t == tenant_id and eid == expense_id:
                e.anomalies.append(anomaly)
                if e.status == "enregistre":
                    e.status = "a_verifier"
                return e.status
        return None

    def fuel_fills(self, tenant_id, start, end):
        return [{"id": eid, "vehicle_id": e.vehicle_id, "driver_id": e.driver_id, "liters": e.liters,
                 "odometer_km": e.odometer_km, "spent_on": e.spent_on, "created_at": datetime.now(timezone.utc),
                 "full_tank": e.full_tank}
                for t, eid, e in self.expenses
                if t == tenant_id and e.category == "carburant" and e.status in ("enregistre", "valide")
                and e.spent_on and start <= e.spent_on <= end]

    def fuel_receipts_of_day(self, tenant_id, day, tz="UTC"):
        rows = [(eid, e, getattr(self.vehicles.get(e.vehicle_id), "label", None)) for t, eid, e in self.expenses
                if t == tenant_id and e.category == "carburant" and e.status != "rejete"
                and (e.spent_on or date.today()) == day]
        return sorted(rows, key=lambda r: (r[1].receipt_time is None, r[1].receipt_time or time()))

    def complete_fill(self, tenant_id, expense_id, *, odometer_km=None, full_tank=None):
        for t, eid, e in self.expenses:
            if t == tenant_id and eid == expense_id and e.category == "carburant":
                if e.odometer_km is None:
                    e.odometer_km = odometer_km
                if full_tank is not None:
                    e.full_tank = full_tank

    def clear_expense_anomaly(self, tenant_id, expense_id, code):
        for t, eid, e in self.expenses:
            if t == tenant_id and eid == expense_id:
                found = [a for a in e.anomalies if a.get("code") == code]
                if not found:
                    return None
                e.anomalies = [a for a in e.anomalies if a.get("code") != code]
                if e.status == "a_verifier" and not e.anomalies and found[0].get("seul"):
                    e.status = "enregistre"
                return e.status
        return None

    def open_incident(self, tenant_id, incident):
        iid = uuid.uuid4()
        self.incidents.append((tenant_id, iid, incident))
        return iid

    def claim_brief(self, tenant_id, claim_id):
        return next((dict(c) for c in self.claims if c["id"] == claim_id), None)

    def open_claim(self, tenant_id, incident_id, i, created_by="chauffeur"):
        if any(c["incident_id"] == incident_id for c in self.claims):
            return None
        claim = {"id": uuid.uuid4(), "tenant_id": tenant_id, "incident_id": incident_id, "vehicle_id": i.vehicle_id,
                 "driver_id": i.driver_id, "occurred_at": i.occurred_at or datetime.now(timezone.utc),
                 "description": i.description, "location": None, "third_party": None, "injuries": None,
                 "report": None, "liability": "a_determiner", "status": "ouvert", "driver_step": "tiers",
                 "created_by": created_by, "created_at": datetime.now(timezone.utc)}
        self.claims.append(claim)
        return claim["id"]

    def driver_open_claim(self, tenant_id, driver_id, since):
        found = [c for c in self.claims if c["tenant_id"] == tenant_id and c["driver_id"] == driver_id
                 and c["created_at"] >= since and c["status"] not in ("indemnise", "clos")]
        return dict(max(found, key=lambda c: c["created_at"])) if found else None

    def claim_driver_answer(self, tenant_id, claim_id, step, field, value, next_step):
        for c in self.claims:
            if c["id"] == claim_id and c["driver_step"] == step:
                c[field], c["driver_step"] = value, next_step
                return dict(c)
        return None

    def claim_location(self, tenant_id, claim_id, location):
        for c in self.claims:
            if c["id"] == claim_id:
                c["location"], c["driver_step"] = location, None

    def add_claim_piece(self, tenant_id, claim_id, vehicle_id, **kw):
        piece = {"id": uuid.uuid4(), "claim_id": claim_id, "vehicle_id": vehicle_id, **kw}
        self.claim_pieces.append(piece)
        return piece["id"]

    def current_documents(self, tenant_id, vehicle_id=None):
        out = []
        for d in self.documents:
            if d["tenant_id"] != tenant_id or d["status"] != "en_vigueur":
                continue
            if vehicle_id and d["vehicle_id"] != vehicle_id:
                continue
            v = self.vehicles[d["vehicle_id"]]
            chats = [dr.telegram_chat_id for dr in self.drivers.values()
                     if dr.vehicle_id == v.id and dr.telegram_chat_id]
            out.append(VehicleDocument(d["id"], v.id, v.label, d["doc_type"], d["expires_on"], chats))
        return sorted(out, key=lambda d: (d.expires_on is None, d.expires_on or date.max))

    def maintenance_plans(self, tenant_id):
        return [p for t, p in self.plans if t == tenant_id]

    def alerts_sent(self, tenant_id, kind, ref_id):
        return {s for (t, k, r, s) in self.sent if (t, k, r) == (tenant_id, kind, ref_id)}

    def mark_alert_sent(self, tenant_id, kind, ref_id, stage):
        self.sent.add((tenant_id, kind, ref_id, stage))

    def record_ai_usage(self, tenant_id, usage, *, purpose, ok):
        self.ai_usage.append({"tenant_id": tenant_id, "usage": usage, "purpose": purpose, "ok": ok,
                              "at": datetime.now(timezone.utc)})

    def count_ai_usage(self, tenant_id, since):
        return sum(1 for u in self.ai_usage if u["tenant_id"] == tenant_id and u.get("at", since) >= since)

    def audit(self, tenant_id, actor, action, entity, entity_id, details=None):
        self.audit_log.append({"tenant_id": tenant_id, "actor": actor, "action": action,
                               "entity": entity, "entity_id": entity_id, "details": details or {}})

    # -- contrôle du carburant -------------------------------------------------------------------

    def list_vehicles(self, tenant_id):
        return sorted((v for v in self.vehicles.values() if v.tenant_id == tenant_id), key=lambda v: v.label)

    def list_drivers(self, tenant_id, with_inactive=False):
        return sorted((d for d in self.drivers.values() if d.tenant_id == tenant_id and (d.active or with_inactive)),
                      key=lambda d: d.full_name)

    def _expenses(self, tenant_id):
        return [(eid, e) for t, eid, e in self.expenses if t == tenant_id]

    def find_duplicate_expense(self, tenant_id, *, file_sha256, receipt_number, vendor, spent_on):
        for _, e in self._expenses(tenant_id):
            if e.status == "rejete":
                continue
            if (file_sha256 and e.file_sha256 == file_sha256) or (
                    receipt_number and e.receipt_number == receipt_number and e.spent_on == spent_on
                    and (e.vendor or "") == (vendor or "")):
                return e.spent_on or date.today()
        return None

    def find_expense(self, tenant_id, ref):
        ref = (ref or "").strip().lower()
        if len(ref) < 6:
            return None
        found = [(eid, e) for eid, e in self._expenses(tenant_id) if str(eid).startswith(ref)]
        return found[0] if len(found) == 1 else None

    def expenses_to_review(self, tenant_id, limit=10):
        rows = [(eid, e) for eid, e in self._expenses(tenant_id) if e.status == "a_verifier"]
        return rows[:limit], len(rows)

    def chat_state(self, tenant_id, chat_id, since):
        found = self.chat_states.get((tenant_id, chat_id))
        return found[0] if found and found[1] >= since else None

    def set_chat_state(self, tenant_id, chat_id, state):
        if state is None:
            self.chat_states.pop((tenant_id, chat_id), None)
        else:
            self.chat_states[(tenant_id, chat_id)] = (state, datetime.now(timezone.utc))

    def custody_assign(self, tenant_id, driver_id, vehicle_id, at, actor=None):
        d = self.drivers.get(driver_id)
        if d is None or not d.active:
            return None
        others = [o.id for o in self.drivers.values()
                  if o.tenant_id == tenant_id and o.id != driver_id and o.vehicle_id == vehicle_id]
        if d.vehicle_id == vehicle_id and not others:
            return None
        for o in others:
            self.drivers[o].vehicle_id = None
        d.vehicle_id = vehicle_id
        return others

    def open_custodies(self, tenant_id):
        return sorted((k for k in self.custodies if k["tenant_id"] == tenant_id and k["returned_at"] is None),
                      key=lambda k: k["taken_at"])

    def add_custody(self, tenant_id, custody):
        cid = uuid.uuid4()
        self.custodies.append({"id": cid, "tenant_id": tenant_id, "vehicle_id": custody["vehicle_id"],
                               "driver_id": custody["driver_id"], "taken_at": custody["taken_at"],
                               "taken_reading_id": custody.get("reading_id"), "taken_km": custody.get("km"),
                               "taken_fuel_pct": custody.get("fuel_pct"), "returned_at": None,
                               "returned_to": None, "returned_to_driver_id": None, "note": None})
        return cid

    def close_custody(self, tenant_id, custody_id, closing):
        k = next((k for k in self.custodies if k["tenant_id"] == tenant_id and k["id"] == custody_id
                  and k["returned_at"] is None), None)
        if k is None:
            return False
        k.update(returned_at=closing["returned_at"], returned_reading_id=closing.get("reading_id"),
                 returned_km=closing.get("km"), returned_fuel_pct=closing.get("fuel_pct"),
                 returned_to=closing["to"], returned_to_driver_id=closing.get("to_driver_id"),
                 note=closing.get("note"))
        return True

    def set_expense_status(self, tenant_id, expense_id, status):
        for eid, e in self._expenses(tenant_id):
            if eid == expense_id and e.status == "a_verifier":
                e.status = status
                return True
        return False

    def add_advance(self, tenant_id, driver_id, amount_fcfa, given_on, method, given_by):
        a = Advance(uuid.uuid4(), driver_id, float(amount_fcfa), given_on, method)
        self.fuel_advances.append((tenant_id, a))
        return a.id

    def advances(self, tenant_id, driver_id=None):
        return sorted((a for t, a in self.fuel_advances if t == tenant_id
                       and (driver_id is None or a.driver_id == driver_id)), key=lambda a: a.given_on)

    def set_advance_status(self, tenant_id, advance_id, status):
        from dataclasses import replace
        self.fuel_advances = [(t, replace(a, status=status) if (t, a.id) == (tenant_id, advance_id) else a)
                              for t, a in self.fuel_advances]

    def justified_fuel_fcfa(self, tenant_id, driver_id, since):
        return float(sum(e.amount_fcfa or 0 for _, e in self._expenses(tenant_id)
                         if e.driver_id == driver_id and e.category == "carburant"
                         and e.status in COUNTED_EXPENSES and (e.spent_on or date.today()) >= since)) \
            + self.returned_fcfa(tenant_id, driver_id, since)

    def add_advance_return(self, tenant_id, driver_id, amount_fcfa, returned_on, kind="monnaie", expense_id=None,
                           label=None):
        rid = uuid.uuid4()
        self.__dict__.setdefault("advance_returns", []).append(
            {"id": rid, "tenant_id": tenant_id, "driver_id": driver_id, "amount_fcfa": float(amount_fcfa),
             "returned_on": returned_on, "status": "en_attente", "decided_by": None, "declared_fcfa": None,
             "kind": kind, "expense_id": expense_id, "label": label})
        return rid

    def spend_for_expense(self, tenant_id, expense_id):
        return next((r for r in reversed(self.__dict__.get("advance_returns", []))
                     if r["tenant_id"] == tenant_id and r["expense_id"] == expense_id
                     and r["status"] != "contestee"), None)

    def advance_return(self, tenant_id, return_id):
        return next((r for r in self.__dict__.get("advance_returns", [])
                     if r["tenant_id"] == tenant_id and r["id"] == return_id), None)

    def decide_advance_return(self, tenant_id, return_id, status, by, amount=None):
        r = self.advance_return(tenant_id, return_id)
        if r is None or r["status"] != "en_attente":
            return False
        r.update(status=status, decided_by=by)
        if amount is not None:
            r.update(declared_fcfa=r["amount_fcfa"], amount_fcfa=float(amount))
        return True

    def returned_fcfa(self, tenant_id, driver_id, since, status="confirmee", kind=None):
        return float(sum(r["amount_fcfa"] for r in self.__dict__.get("advance_returns", [])
                         if r["tenant_id"] == tenant_id and r["driver_id"] == driver_id
                         and r["status"] == status and r["returned_on"] >= since
                         and (kind is None or r["kind"] == kind)))

    def declared_fuel_liters(self, tenant_id, vehicle_id, start, end):
        return float(sum(e.liters or 0 for _, e in self._expenses(tenant_id)
                         if e.vehicle_id == vehicle_id and e.category == "carburant"
                         and e.status != "rejete" and e.spent_on and start <= e.spent_on <= end))

    def link_contact(self, tenant_id, code, chat_id):
        contact = self.contact_codes.pop((tenant_id, code), None)
        if contact is None:
            return None
        t = self.tenants[tenant_id]
        key = "referent_telegram_chat_ids" if contact["role"] == "gestion" else "direction_telegram_chat_ids"
        t.settings.setdefault(key, []).append(chat_id)
        return contact

    def get_secret(self, tenant_id, kind):
        return self.secrets.get((tenant_id, kind))
