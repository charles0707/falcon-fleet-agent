"""Accès aux données.

`Store` décrit ce dont l'agent a besoin. `PostgresStore` est l'implémentation de production :
chaque opération s'exécute dans une transaction où `app.tenant_id` est fixé, si bien que la base
elle-même refuse de lire ou d'écrire les données d'un autre client. `MemoryStore` sert aux tests.
"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Iterator, Protocol
from uuid import UUID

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
    def count_messages_out_today(self, tenant_id: UUID, chat_id: int, today: date) -> int: ...
    def add_expense(self, tenant_id: UUID, expense: Expense) -> UUID: ...
    def update_odometer(self, tenant_id: UUID, vehicle_id: UUID, km: float, source: str) -> None: ...
    def add_document(self, tenant_id: UUID, vehicle_id: UUID, *, doc_type: str, number: str | None,
                     expires_on: date | None, file_key: str | None) -> UUID: ...
    def open_incident(self, tenant_id: UUID, incident: Incident) -> UUID: ...
    def current_documents(self, tenant_id: UUID, vehicle_id: UUID | None = None) -> list[VehicleDocument]: ...
    def maintenance_plans(self, tenant_id: UUID) -> list[MaintenancePlan]: ...
    def alerts_sent(self, tenant_id: UUID, kind: str, ref_id: UUID) -> set[str]: ...
    def mark_alert_sent(self, tenant_id: UUID, kind: str, ref_id: UUID, stage: str) -> None: ...
    def audit(self, tenant_id: UUID, actor: str, action: str, entity: str,
              entity_id: UUID | None, details: dict | None = None) -> None: ...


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
        return Tenant(row["id"], row["slug"], row["name"], row["settings"] or {})

    @staticmethod
    def _driver(row) -> Driver:
        return Driver(row["id"], row["tenant_id"], row["full_name"], row["vehicle_id"],
                      row["telegram_user_id"], row["telegram_chat_id"], row["link_code"])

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
            if not r:
                return None
            return Vehicle(r["id"], r["tenant_id"], r["label"], r["category"], r["plate"],
                           float(r["odometer_km"]) if r["odometer_km"] is not None else None,
                           float(r["fuel_reference_l_100km"]) if r["fuel_reference_l_100km"] else None)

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

    def count_messages_out_today(self, tenant_id, chat_id, today):
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT count(*) AS n FROM messages WHERE direction = 'out'
                   AND external_chat_id = %s AND created_at::date = %s""",
                (str(chat_id), today)).fetchone()["n"]

    def add_expense(self, tenant_id, e: Expense):
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO expenses (tenant_id, vehicle_id, driver_id, category, spent_on,
                       amount_fcfa, liters, odometer_km, vendor, receipt_file_key,
                       extraction_confidence, status, source_message_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, e.vehicle_id, e.driver_id, e.category, e.spent_on, e.amount_fcfa,
                 e.liters, e.odometer_km, e.vendor, e.receipt_file_key, e.extraction_confidence,
                 e.status, e.source_message_id)).fetchone()["id"]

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

    def open_incident(self, tenant_id, i: Incident):
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO incidents (tenant_id, vehicle_id, driver_id, kind, occurred_at, description)
                   VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, i.vehicle_id, i.driver_id, i.kind, i.occurred_at, i.description)
            ).fetchone()["id"]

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

    def audit(self, tenant_id, actor, action, entity, entity_id, details=None):
        with self._tx(tenant_id) as c:
            c.execute("""INSERT INTO audit_log (tenant_id, actor, action, entity, entity_id, details)
                         VALUES (%s,%s,%s,%s,%s,%s)""",
                      (tenant_id, actor, action, entity, entity_id, json.dumps(details or {}, default=str)))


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
            v.odometer_km = km

    def add_document(self, tenant_id, vehicle_id, *, doc_type, number, expires_on, file_key):
        for d in self.documents:
            if d["tenant_id"] == tenant_id and d["vehicle_id"] == vehicle_id and d["doc_type"] == doc_type:
                d["status"] = "remplace"
        did = uuid.uuid4()
        self.documents.append({"id": did, "tenant_id": tenant_id, "vehicle_id": vehicle_id,
                               "doc_type": doc_type, "number": number, "expires_on": expires_on,
                               "file_key": file_key, "status": "en_vigueur"})
        return did

    def open_incident(self, tenant_id, incident):
        iid = uuid.uuid4()
        self.incidents.append((tenant_id, iid, incident))
        return iid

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

    def audit(self, tenant_id, actor, action, entity, entity_id, details=None):
        self.audit_log.append({"tenant_id": tenant_id, "actor": actor, "action": action,
                               "entity": entity, "entity_id": entity_id, "details": details or {}})
