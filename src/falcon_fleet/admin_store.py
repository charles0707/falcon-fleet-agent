"""Accès aux données de l'espace d'administration (PostgreSQL).

Même rôle falcon_app que le reste de l'application : chaque lecture ou écriture des données d'un
client se fait dans une transaction où app.tenant_id est fixé, donc sous la Row Level Security.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field
from uuid import UUID

from .models import Tenant
from .store import PostgresStore

VEHICLE_FIELDS = {
    "label": str, "plate": str, "category": str, "fuel_type": str, "tank_capacity_l": float,
    "fuel_reference_l_100km": float, "fuel_reference_l_h": float, "fuel_control": str,
    "wialon_unit_id": int, "odometer_km": float, "active": bool,
}


@dataclass
class TenantOverview:
    tenant: Tenant
    bot_username: str | None
    active: bool
    secrets: set[str] = field(default_factory=set)
    vehicles: int = 0
    drivers: int = 0
    drivers_linked: int = 0


def new_link_code() -> str:
    """Code d'activation d'un chauffeur, à usage unique (lien t.me/<bot>?start=<code>)."""
    return secrets.token_urlsafe(9)


class AdminStore(PostgresStore):
    # -- administrateurs -------------------------------------------------------------------------

    def find_admin(self, email: str) -> dict | None:
        with self._tx() as c:
            return c.execute("SELECT * FROM admin_users WHERE email = %s AND active",
                             (email.strip().lower(),)).fetchone()

    def touch_login(self, admin_id: UUID) -> None:
        with self._tx() as c:
            c.execute("UPDATE admin_users SET last_login_at = now() WHERE id = %s", (admin_id,))

    def set_password(self, admin_id: UUID, password_hash: str) -> None:
        with self._tx() as c:
            c.execute("UPDATE admin_users SET password_hash = %s WHERE id = %s", (password_hash, admin_id))

    # -- clients -----------------------------------------------------------------------------------

    def overview(self) -> list[TenantOverview]:
        out = []
        with self._tx() as c:
            rows = c.execute("SELECT * FROM tenants ORDER BY name").fetchall()
        for r in rows:
            t = self._tenant(r)
            with self._tx(t.id) as c:
                counts = c.execute(
                    """SELECT (SELECT count(*) FROM vehicles WHERE active) AS v,
                              (SELECT count(*) FROM drivers WHERE active) AS d,
                              (SELECT count(*) FROM drivers WHERE active AND telegram_user_id IS NOT NULL) AS l"""
                ).fetchone()
                kinds = {k["kind"] for k in c.execute("SELECT kind FROM tenant_secrets")}
            out.append(TenantOverview(t, r["telegram_bot_username"], r["active"], kinds,
                                      counts["v"], counts["d"], counts["l"]))
        return out

    def create_tenant(self, slug: str, name: str) -> Tenant:
        with self._tx() as c:
            row = c.execute("INSERT INTO tenants (slug, name) VALUES (%s, %s) RETURNING *", (slug, name)).fetchone()
            return self._tenant(row)

    def tenant_row(self, slug: str) -> dict | None:
        with self._tx() as c:
            return c.execute("SELECT * FROM tenants WHERE slug = %s", (slug,)).fetchone()

    def update_tenant(self, tenant_id: UUID, *, name: str, timezone: str, settings: dict) -> None:
        with self._tx() as c:
            c.execute("UPDATE tenants SET name = %s, timezone = %s, settings = %s WHERE id = %s",
                      (name, timezone, json.dumps(settings), tenant_id))

    def set_bot_username(self, tenant_id: UUID, username: str | None) -> None:
        with self._tx() as c:
            c.execute("UPDATE tenants SET telegram_bot_username = %s WHERE id = %s", (username, tenant_id))

    # -- jetons chiffrés ---------------------------------------------------------------------------

    def set_secret(self, tenant_id: UUID, kind: str, ciphertext: str) -> None:
        with self._tx(tenant_id) as c:
            c.execute("""INSERT INTO tenant_secrets (tenant_id, kind, ciphertext) VALUES (%s, %s, %s)
                         ON CONFLICT (tenant_id, kind) DO UPDATE
                         SET ciphertext = EXCLUDED.ciphertext, updated_at = now()""",
                      (tenant_id, kind, ciphertext))

    def delete_secret(self, tenant_id: UUID, kind: str) -> None:
        with self._tx(tenant_id) as c:
            c.execute("DELETE FROM tenant_secrets WHERE kind = %s", (kind,))

    # -- véhicules ---------------------------------------------------------------------------------

    def vehicle_rows(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM vehicles ORDER BY active DESC, label").fetchall()

    def import_vehicle(self, tenant_id: UUID, label: str, wialon_unit_id: int) -> bool:
        """Ajoute un véhicule venu de Wialon. Renvoie False s'il existait déjà (même unité ou même nom)."""
        with self._tx(tenant_id) as c:
            exists = c.execute("SELECT 1 FROM vehicles WHERE wialon_unit_id = %s OR label = %s",
                               (wialon_unit_id, label)).fetchone()
            if exists:
                return False
            c.execute("INSERT INTO vehicles (tenant_id, label, wialon_unit_id) VALUES (%s, %s, %s)",
                      (tenant_id, label, wialon_unit_id))
            return True

    def add_vehicle(self, tenant_id: UUID, label: str) -> UUID:
        with self._tx(tenant_id) as c:
            return c.execute("INSERT INTO vehicles (tenant_id, label) VALUES (%s, %s) RETURNING id",
                             (tenant_id, label)).fetchone()["id"]

    def update_vehicle(self, tenant_id: UUID, vehicle_id: UUID, values: dict) -> None:
        cols = [k for k in values if k in VEHICLE_FIELDS]
        if not cols:
            return
        assignments = ", ".join(f"{k} = %s" for k in cols)  # noms issus de VEHICLE_FIELDS uniquement
        with self._tx(tenant_id) as c:
            c.execute(f"UPDATE vehicles SET {assignments} WHERE id = %s",
                      [values[k] for k in cols] + [vehicle_id])

    # -- chauffeurs ---------------------------------------------------------------------------------

    def driver_rows(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT d.*, v.label AS vehicle_label FROM drivers d
                   LEFT JOIN vehicles v ON v.id = d.vehicle_id
                   ORDER BY d.active DESC, d.full_name""").fetchall()

    def add_driver(self, tenant_id: UUID, full_name: str, vehicle_id: UUID | None) -> str:
        code = new_link_code()
        with self._tx(tenant_id) as c:
            c.execute("INSERT INTO drivers (tenant_id, full_name, vehicle_id, link_code) VALUES (%s, %s, %s, %s)",
                      (tenant_id, full_name, vehicle_id, code))
        return code

    def update_driver(self, tenant_id: UUID, driver_id: UUID, *, vehicle_id: UUID | None, active: bool) -> None:
        with self._tx(tenant_id) as c:
            c.execute("UPDATE drivers SET vehicle_id = %s, active = %s WHERE id = %s",
                      (vehicle_id, active, driver_id))

    def new_driver_code(self, tenant_id: UUID, driver_id: UUID) -> str:
        """Nouveau lien d'activation (téléphone changé ou perdu) : l'ancien compte Telegram est détaché."""
        code = new_link_code()
        with self._tx(tenant_id) as c:
            c.execute("""UPDATE drivers SET link_code = %s, telegram_user_id = NULL, telegram_chat_id = NULL
                         WHERE id = %s""", (code, driver_id))
        return code
