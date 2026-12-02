"""Accès aux données de l'espace client (PostgreSQL, rôle falcon_app, sous Row Level Security).

Chaque lecture se fait dans une transaction où app.tenant_id est le client de l'utilisateur
connecté : la base elle-même empêche un utilisateur de voir les données d'un autre client.
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from .controls import COUNTED_ADVANCES, advance_balance
from .store import COUNTED_EXPENSES, PostgresStore

EXPENSE_COLUMNS = """e.id, e.vehicle_id, e.driver_id, e.category, e.spent_on, e.created_at, e.amount_fcfa,
                     e.liters, e.odometer_km, e.vendor, e.status, e.anomalies, e.receipt_file_key,
                     e.receipt_number"""


class EspaceStore(PostgresStore):
    # -- comptes ---------------------------------------------------------------------------------------

    def find_user(self, tenant_id: UUID, email: str) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM client_users WHERE email = %s AND active",
                             (email.strip().lower(),)).fetchone()

    def get_user(self, tenant_id: UUID, user_id: UUID) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM client_users WHERE id = %s AND active", (user_id,)).fetchone()

    def touch_user_login(self, tenant_id: UUID, user_id: UUID) -> None:
        with self._tx(tenant_id) as c:
            c.execute("UPDATE client_users SET last_login_at = now() WHERE id = %s", (user_id,))

    def set_user_password(self, tenant_id: UUID, user_id: UUID, password_hash: str, *, provisional: bool) -> None:
        with self._tx(tenant_id) as c:
            c.execute("UPDATE client_users SET password_hash = %s, must_change_password = %s WHERE id = %s",
                      (password_hash, provisional, user_id))

    def users(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM client_users ORDER BY active DESC, full_name").fetchall()

    def add_user(self, tenant_id: UUID, *, email: str, full_name: str, role: str, password_hash: str) -> bool:
        """False si un compte existe déjà avec cet e-mail chez ce client."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO client_users (tenant_id, email, full_name, role, password_hash)
                   VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, email) DO NOTHING RETURNING id""",
                (tenant_id, email.strip().lower(), full_name, role, password_hash)).fetchone() is not None

    def update_user(self, tenant_id: UUID, user_id: UUID, *, role: str, active: bool) -> None:
        with self._tx(tenant_id) as c:
            c.execute("UPDATE client_users SET role = %s, active = %s WHERE id = %s", (role, active, user_id))

    # -- tableau de bord ------------------------------------------------------------------------------

    def tenant_active(self, slug: str) -> dict | None:
        with self._tx() as c:
            return c.execute("SELECT * FROM tenants WHERE slug = %s AND active", (slug,)).fetchone()

    def vehicle_rows(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM vehicles ORDER BY label").fetchall()

    def driver_rows(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT id, full_name, vehicle_id, active FROM drivers ORDER BY full_name").fetchall()

    def expenses_between(self, tenant_id: UUID, start: date, end: date) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute(
                f"""SELECT {EXPENSE_COLUMNS}, v.label AS vehicle_label, d.full_name AS driver_name
                    FROM expenses e LEFT JOIN vehicles v ON v.id = e.vehicle_id
                    LEFT JOIN drivers d ON d.id = e.driver_id
                    WHERE coalesce(e.spent_on, e.created_at::date) BETWEEN %s AND %s
                    ORDER BY coalesce(e.spent_on, e.created_at::date), e.created_at""",
                (start, end)).fetchall()

    def pending_expenses(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute(f"""SELECT {EXPENSE_COLUMNS} FROM expenses e WHERE e.status = 'a_verifier'
                                 ORDER BY e.created_at""").fetchall()

    def open_incidents(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT * FROM incidents WHERE status <> 'clos'
                                ORDER BY coalesce(occurred_at, created_at) DESC""").fetchall()

    def balances(self, tenant_id: UUID) -> dict:
        """Avances non entièrement justifiées, par chauffeur (même calcul que /solde dans le bot)."""
        out = {}
        for driver_id, rows in self._advances_by_driver(tenant_id).items():
            counted = [a for a in rows if a.status in COUNTED_ADVANCES]
            if not counted:
                continue
            since = min(a.given_on for a in counted)
            b = advance_balance(rows, self.justified_fuel_fcfa(tenant_id, driver_id, since))
            if b.advanced > 0:
                out[driver_id] = b
        return out

    def _advances_by_driver(self, tenant_id: UUID) -> dict:
        grouped: dict = {}
        for a in self.advances(tenant_id):
            grouped.setdefault(a.driver_id, []).append(a)
        return grouped

    def expense(self, tenant_id: UUID, expense_id: UUID) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute(f"""SELECT {EXPENSE_COLUMNS}, d.telegram_chat_id
                                 FROM expenses e LEFT JOIN drivers d ON d.id = e.driver_id AND d.active
                                 WHERE e.id = %s""", (expense_id,)).fetchone()

    def stored_file(self, tenant_id: UUID, key: str) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT media_type, content FROM stored_files WHERE key = %s", (key,)).fetchone()


__all__ = ["EspaceStore", "COUNTED_EXPENSES"]
