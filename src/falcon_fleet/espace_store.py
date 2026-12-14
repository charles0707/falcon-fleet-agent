"""Accès aux données de l'espace client (PostgreSQL, rôle falcon_app, sous Row Level Security).

Chaque lecture se fait dans une transaction où app.tenant_id est le client de l'utilisateur
connecté : la base elle-même empêche un utilisateur de voir les données d'un autre client.
"""

from __future__ import annotations

import json
import secrets
from datetime import date, datetime
from uuid import UUID

from .controls import COUNTED_ADVANCES, advance_balance
from .store import COUNTED_EXPENSES, PostgresStore, _set_contact, trace_assignment

VEHICLE_FIELDS = {
    "label": str, "plate": str, "category": str, "fuel_type": str, "tank_capacity_l": float,
    "fuel_reference_l_100km": float, "fuel_reference_l_h": float, "fuel_control": str,
    "wialon_unit_id": int, "odometer_km": float, "active": bool, "model": str,
}


def new_link_code() -> str:
    """Code d'activation d'un chauffeur, à usage unique (lien t.me/<bot>?start=<code>)."""
    return secrets.token_urlsafe(9)


EXPENSE_COLUMNS = """e.id, e.vehicle_id, e.driver_id, e.category, e.spent_on, e.created_at, e.amount_fcfa,
                     e.liters, e.odometer_km, e.vendor, e.status, e.anomalies, e.receipt_file_key,
                     e.receipt_number, e.full_tank"""


INVITE_DAYS = 7

# Champs du dossier sinistre que le référent complète dans l'espace client.
CLAIM_FIELDS = ("vehicle_id", "driver_id", "occurred_at", "location", "description", "third_party", "injuries",
                "report", "liability", "insurer", "claim_number", "declared_on", "status", "repair_cost_fcfa",
                "other_cost_fcfa", "deductible_fcfa", "compensation_fcfa", "closed_on")
CLAIM_SELECT = """SELECT cl.*, d.full_name AS driver_name, v.label AS vehicle_label, v.plate,
                         gs.id AS garage_stay_id, gs.entered_on AS garage_entered_on, gs.left_on AS garage_left_on,
                         gs.garage AS garage_name,
                         (SELECT count(*) FROM vehicle_pieces p WHERE p.claim_id = cl.id AND p.archived_at IS NULL)
                             AS pieces
                    FROM claims cl
                    LEFT JOIN drivers d ON d.id = cl.driver_id
                    LEFT JOIN vehicles v ON v.id = cl.vehicle_id
                    LEFT JOIN LATERAL (
                         SELECT g.id, g.entered_on, g.left_on, g.garage FROM garage_stays g
                          WHERE g.claim_id = cl.id OR (cl.incident_id IS NOT NULL AND g.incident_id = cl.incident_id)
                          ORDER BY g.entered_on LIMIT 1) gs ON true"""


class EspaceStore(PostgresStore):

    def set_expense_vehicle(self, tenant_id: UUID, expense_id: UUID, vehicle_id: UUID) -> bool:
        """Rattache un reçu encore « à vérifier » à un autre véhicule actif du même client (RLS : un véhicule
        d'un autre client est invisible ici, donc refusé)."""
        with self._tx(tenant_id) as c:
            return c.execute("""UPDATE expenses SET vehicle_id = %s
                                WHERE id = %s AND status = 'a_verifier'
                                  AND EXISTS (SELECT 1 FROM vehicles WHERE id = %s AND active) RETURNING id""",
                             (vehicle_id, expense_id, vehicle_id)).fetchone() is not None

    # -- comptes ---------------------------------------------------------------------------------------

    def find_user(self, tenant_id: UUID, email: str) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM client_users WHERE email = %s AND active",
                             (email.strip().lower(),)).fetchone()

    def get_user(self, tenant_id: UUID, user_id: UUID) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM client_users WHERE id = %s AND active", (user_id,)).fetchone()

    def admin_user(self, admin_id: UUID) -> dict | None:
        """Administrateur FALCON actif (compte unique qui gère tous les clients)."""
        with self._tx() as c:
            return c.execute("SELECT id, email, password_hash FROM admin_users WHERE id = %s AND active",
                             (admin_id,)).fetchone()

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

    # -- invitations ------------------------------------------------------------------------------

    def invite_user(self, tenant_id: UUID, *, email: str, full_name: str, role: str,
                    unusable_hash: str) -> UUID | None:
        """Crée un accès sans mot de passe utilisable et son lien d'invitation. None si l'e-mail existe déjà."""
        with self._tx(tenant_id) as c:
            row = c.execute(
                """INSERT INTO client_users (tenant_id, email, full_name, role, password_hash)
                   VALUES (%s, %s, %s, %s, %s) ON CONFLICT (tenant_id, email) DO NOTHING RETURNING id""",
                (tenant_id, email.strip().lower(), full_name, role, unusable_hash)).fetchone()
        if row is None:
            return None
        self.new_invite(tenant_id, row["id"])
        return row["id"]

    def new_invite(self, tenant_id: UUID, user_id: UUID, days: int = INVITE_DAYS) -> str | None:
        """Nouveau lien d'invitation (première connexion ou mot de passe oublié). L'ancien lien ne marche plus."""
        code = secrets.token_urlsafe(24)
        with self._tx(tenant_id) as c:
            row = c.execute("""UPDATE client_users SET invite_code = %s,
                                   invite_expires_at = now() + make_interval(days => %s)
                               WHERE id = %s AND active RETURNING id""", (code, days, user_id)).fetchone()
        return code if row else None

    def find_invite(self, tenant_id: UUID, code: str) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT * FROM client_users WHERE invite_code = %s AND active
                                AND invite_expires_at > now()""", (code,)).fetchone()

    def accept_invite(self, tenant_id: UUID, code: str, password_hash: str) -> dict | None:
        """Mot de passe choisi : le lien est consommé. Renvoie le compte, ou None si le lien n'est plus valable."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """UPDATE client_users SET password_hash = %s, must_change_password = false, invite_code = NULL,
                       invite_expires_at = NULL, last_login_at = now()
                   WHERE invite_code = %s AND active AND invite_expires_at > now() RETURNING *""",
                (password_hash, code)).fetchone()

    def update_user(self, tenant_id: UUID, user_id: UUID, *, role: str, active: bool,
                    full_name: str | None = None) -> None:
        """Rôle, nom et activation d'un accès. Les alertes Telegram suivent : un accès désactivé ne les reçoit
        plus, un changement de rôle le fait passer de la liste des référents à celle de la direction."""
        with self._tx(tenant_id) as c:
            if full_name:
                c.execute("UPDATE client_users SET full_name = %s WHERE id = %s", (full_name, user_id))
            row = c.execute("UPDATE client_users SET role = %s, active = %s WHERE id = %s RETURNING telegram_chat_id",
                            (role, active, user_id)).fetchone()
            if row and row["telegram_chat_id"]:
                _set_contact(c, tenant_id, row["telegram_chat_id"], role if active else None)
                if not active:
                    c.execute("UPDATE client_users SET telegram_chat_id = NULL WHERE id = %s", (user_id,))

    def delete_user(self, tenant_id: UUID, user_id: UUID) -> dict | None:
        """Retire définitivement un accès (créé par erreur, personne partie) ; il ne reçoit plus d'alertes."""
        with self._tx(tenant_id) as c:
            row = c.execute("DELETE FROM client_users WHERE id = %s RETURNING full_name, email, role, telegram_chat_id",
                            (user_id,)).fetchone()
            if row and row["telegram_chat_id"]:
                _set_contact(c, tenant_id, row["telegram_chat_id"], None)
            return row

    # -- alertes Telegram des utilisateurs (référents, direction) -----------------------------------

    def new_telegram_code(self, tenant_id: UUID, user_id: UUID) -> str:
        code = "a" + secrets.token_urlsafe(9)
        with self._tx(tenant_id) as c:
            c.execute("UPDATE client_users SET telegram_link_code = %s WHERE id = %s AND active", (code, user_id))
        return code

    def stop_telegram(self, tenant_id: UUID, user_id: UUID) -> None:
        with self._tx(tenant_id) as c:
            row = c.execute("SELECT telegram_chat_id FROM client_users WHERE id = %s FOR UPDATE", (user_id,)).fetchone()
            c.execute("UPDATE client_users SET telegram_chat_id = NULL, telegram_link_code = NULL WHERE id = %s",
                      (user_id,))
            if row and row["telegram_chat_id"]:
                _set_contact(c, tenant_id, row["telegram_chat_id"], None)

    # -- actions de gestion --------------------------------------------------------------------------

    def close_incident(self, tenant_id: UUID, incident_id: UUID, cost_fcfa: float | None) -> bool:
        with self._tx(tenant_id) as c:
            return c.execute("""UPDATE incidents SET status = 'clos', cost_fcfa = coalesce(%s, cost_fcfa)
                                WHERE id = %s AND status <> 'clos' RETURNING id""",
                             (cost_fcfa, incident_id)).fetchone() is not None

    def maintenance_done(self, tenant_id: UUID, plan_id: UUID, km: float | None, on: date) -> dict | None:
        """Entretien fait : le cycle repart du kilométrage et de la date donnés (compteur actuel par défaut)."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """UPDATE maintenance_plans p SET last_done_on = %s,
                       last_done_km = coalesce(%s, (SELECT odometer_km FROM vehicles v WHERE v.id = p.vehicle_id))
                   WHERE p.id = %s RETURNING p.operation, p.vehicle_id""", (on, km, plan_id)).fetchone()

    def driver(self, tenant_id: UUID, driver_id: UUID) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM drivers WHERE id = %s AND active", (driver_id,)).fetchone()

    # -- tableau de bord ------------------------------------------------------------------------------

    def tenant_active(self, slug: str) -> dict | None:
        with self._tx() as c:
            return c.execute("SELECT * FROM tenants WHERE slug = %s AND active", (slug,)).fetchone()

    def vehicle_rows(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM vehicles ORDER BY label").fetchall()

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

    # -- sinistres ------------------------------------------------------------------------------------

    def claims(self, tenant_id: UUID, start: datetime, end: datetime) -> list[dict]:
        """Sinistres survenus dans [start, end[, avec chauffeur, véhicule, séjour au garage et pièces."""
        with self._tx(tenant_id) as c:
            return c.execute(CLAIM_SELECT + """ WHERE cl.occurred_at >= %s AND cl.occurred_at < %s
                                                ORDER BY cl.occurred_at DESC""", (start, end)).fetchall()

    def claim(self, tenant_id: UUID, claim_id: UUID) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute(CLAIM_SELECT + " WHERE cl.id = %s", (claim_id,)).fetchone()

    def claim_pieces(self, tenant_id: UUID, claim_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT * FROM vehicle_pieces WHERE claim_id = %s AND archived_at IS NULL
                                ORDER BY created_at""", (claim_id,)).fetchall()

    def claims_to_complete(self, tenant_id: UUID) -> list[dict]:
        """Dossiers ouverts : responsabilité encore à déterminer, ou pas encore déclarés à l'assureur."""
        with self._tx(tenant_id) as c:
            return c.execute(CLAIM_SELECT + """ WHERE cl.status = 'ouvert' ORDER BY cl.occurred_at""").fetchall()

    def claims_by_incident(self, tenant_id: UUID) -> dict:
        """Dossier sinistre de chaque incident « accident » encore ouvert."""
        with self._tx(tenant_id) as c:
            return {r["incident_id"]: r["id"] for r in c.execute(
                """SELECT cl.incident_id, cl.id FROM claims cl JOIN incidents i ON i.id = cl.incident_id
                   WHERE i.status <> 'clos'""")}

    def driver_at(self, tenant_id: UUID, vehicle_id: UUID, at: datetime) -> UUID | None:
        """Chauffeur affecté au véhicule à cet instant (historique des affectations)."""
        with self._tx(tenant_id) as c:
            row = c.execute("""SELECT driver_id FROM driver_assignments WHERE vehicle_id = %s AND started_at <= %s
                                 AND coalesce(ended_at, 'infinity') > %s ORDER BY started_at DESC LIMIT 1""",
                            (vehicle_id, at, at)).fetchone()
            return row["driver_id"] if row else None

    def add_claim(self, tenant_id: UUID, values: dict, actor: str) -> UUID:
        """Dossier ouvert à la main dans l'espace client."""
        cols = [k for k in CLAIM_FIELDS if values.get(k) is not None]
        from psycopg import sql
        query = sql.SQL("INSERT INTO claims (tenant_id, created_by, {}) VALUES (%s, %s, {}) RETURNING id").format(
            sql.SQL(", ").join(sql.Identifier(k) for k in cols), sql.SQL(", ").join(sql.Placeholder() * len(cols)))
        with self._tx(tenant_id) as c:
            return c.execute(query, [tenant_id, actor] + [values[k] for k in cols]).fetchone()["id"]

    def delete_claim(self, tenant_id: UUID, claim_id: UUID) -> dict | None:
        """Faux sinistre (essai, erreur) : efface le dossier, ses pièces et l'incident « accident » qui l'a
        ouvert ; un séjour au garage lié est gardé, détaché du dossier. Renvoie ce qui a été effacé."""
        with self._tx(tenant_id) as c:
            cl = c.execute("""SELECT cl.id, cl.incident_id, cl.occurred_at, cl.status, v.label AS vehicle_label,
                                     d.full_name AS driver_name
                                FROM claims cl LEFT JOIN vehicles v ON v.id = cl.vehicle_id
                                LEFT JOIN drivers d ON d.id = cl.driver_id
                               WHERE cl.id = %s FOR UPDATE OF cl""", (claim_id,)).fetchone()
            if cl is None:
                return None
            pieces = c.execute("DELETE FROM vehicle_pieces WHERE claim_id = %s RETURNING id", (claim_id,)).fetchall()
            c.execute("UPDATE garage_stays SET claim_id = NULL WHERE claim_id = %s", (claim_id,))
            c.execute("DELETE FROM claims WHERE id = %s", (claim_id,))
            if cl["incident_id"]:
                c.execute("UPDATE garage_stays SET incident_id = NULL WHERE incident_id = %s", (cl["incident_id"],))
                c.execute("DELETE FROM incidents WHERE id = %s", (cl["incident_id"],))
            return {**cl, "pieces": len(pieces)}

    def update_claim(self, tenant_id: UUID, claim_id: UUID, values: dict) -> bool:
        cols = [k for k in values if k in CLAIM_FIELDS]
        if not cols:
            return False
        from psycopg import sql
        query = sql.SQL("UPDATE claims SET {}, updated_at = now() WHERE id = %s RETURNING id").format(
            sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in cols))
        with self._tx(tenant_id) as c:
            row = c.execute(query, [values[k] for k in cols] + [claim_id]).fetchone()
            if row and values.get("status") == "clos":
                c.execute("""UPDATE incidents SET status = 'clos' WHERE id = (SELECT incident_id FROM claims
                             WHERE id = %s)""", (claim_id,))
            return row is not None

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

    def save_file(self, tenant_id: UUID, key: str, content: bytes, media_type: str) -> None:
        """Range une pièce ajoutée depuis l'espace client (même table que les photos reçues par le bot)."""
        with self._tx(tenant_id) as c:
            c.execute("""INSERT INTO stored_files (tenant_id, key, media_type, size_bytes, content)
                         VALUES (%s, %s, %s, %s, %s)""", (tenant_id, key, media_type, len(content), content))

    # -- dossier administratif des véhicules -----------------------------------------------------------

    def binder_counts(self, tenant_id: UUID) -> dict:
        """Par véhicule : types de documents à échéance en vigueur, pièces classées et fichiers joints."""
        with self._tx(tenant_id) as c:
            docs = c.execute("""SELECT vehicle_id, array_agg(doc_type) AS types,
                                       count(*) FILTER (WHERE file_key IS NOT NULL) AS with_file
                                FROM vehicle_documents WHERE status = 'en_vigueur' GROUP BY vehicle_id""").fetchall()
            pieces = c.execute("""SELECT vehicle_id, count(*) AS n FROM vehicle_pieces WHERE archived_at IS NULL
                                  GROUP BY vehicle_id""").fetchall()
        out: dict = {}
        for r in docs:
            out.setdefault(r["vehicle_id"], {})["types"] = set(r["types"])
            out[r["vehicle_id"]]["with_file"] = r["with_file"]
        for r in pieces:
            out.setdefault(r["vehicle_id"], {})["pieces"] = r["n"]
        return out

    def vehicle_document_history(self, tenant_id: UUID, vehicle_id: UUID) -> list[dict]:
        """Tous les documents à échéance du véhicule, en vigueur puis remplacés, du plus récent au plus ancien."""
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT id, doc_type, number, expires_on, file_key, status, created_at
                                FROM vehicle_documents WHERE vehicle_id = %s
                                ORDER BY status = 'remplace', created_at DESC""", (vehicle_id,)).fetchall()

    def vehicle_document(self, tenant_id: UUID, doc_id: UUID) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM vehicle_documents WHERE id = %s", (doc_id,)).fetchone()

    def vehicle_pieces(self, tenant_id: UUID, vehicle_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT * FROM vehicle_pieces WHERE vehicle_id = %s
                                ORDER BY archived_at IS NOT NULL, coalesce(doc_date, created_at::date) DESC,
                                         created_at DESC""", (vehicle_id,)).fetchall()

    def vehicle_piece(self, tenant_id: UUID, piece_id: UUID) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT * FROM vehicle_pieces WHERE id = %s", (piece_id,)).fetchone()

    def add_piece(self, tenant_id: UUID, vehicle_id: UUID, *, kind: str, title: str, doc_date: date | None,
                  note: str | None, file_key: str, media_type: str, added_by: str) -> UUID:
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO vehicle_pieces (tenant_id, vehicle_id, kind, title, doc_date, note, file_key,
                       media_type, added_by) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, vehicle_id, kind, title, doc_date, note, file_key, media_type, added_by)).fetchone()["id"]

    def set_piece_archived(self, tenant_id: UUID, piece_id: UUID, archived: bool) -> dict | None:
        with self._tx(tenant_id) as c:
            return c.execute("""UPDATE vehicle_pieces SET archived_at = CASE WHEN %s THEN now() END
                                WHERE id = %s RETURNING vehicle_id""", (archived, piece_id)).fetchone()

    # -- gestion du parc (partagée avec l'espace d'administration) ---------------------------------

    def update_vehicle(self, tenant_id: UUID, vehicle_id: UUID, values: dict) -> None:
        cols = [k for k in values if k in VEHICLE_FIELDS]
        if not cols:
            return
        from psycopg import sql

        query = sql.SQL("UPDATE vehicles SET {} WHERE id = %s").format(
            sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in cols))
        with self._tx(tenant_id) as c:
            c.execute(query, [values[k] for k in cols] + [vehicle_id])

    # -- entretiens ---------------------------------------------------------------------------------

    def maintenance_rows(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute("""SELECT p.*, v.label, v.odometer_km FROM maintenance_plans p
                                JOIN vehicles v ON v.id = p.vehicle_id
                                ORDER BY v.label, p.operation""").fetchall()

    def add_maintenance(self, tenant_id: UUID, vehicle_id: UUID, values: dict) -> UUID:
        with self._tx(tenant_id) as c:
            return c.execute(
                """INSERT INTO maintenance_plans (tenant_id, vehicle_id, operation, interval_km,
                       interval_months, last_done_km, last_done_on) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                (tenant_id, vehicle_id, values["operation"], values["interval_km"], values["interval_months"],
                 values["last_done_km"], values["last_done_on"])).fetchone()["id"]

    def update_maintenance(self, tenant_id: UUID, plan_id: UUID, values: dict) -> None:
        with self._tx(tenant_id) as c:
            c.execute("""UPDATE maintenance_plans SET operation = %s, interval_km = %s, interval_months = %s,
                             last_done_km = %s, last_done_on = %s WHERE id = %s""",
                      (values["operation"], values["interval_km"], values["interval_months"],
                       values["last_done_km"], values["last_done_on"], plan_id))

    def delete_maintenance(self, tenant_id: UUID, plan_id: UUID) -> None:
        with self._tx(tenant_id) as c:
            c.execute("DELETE FROM maintenance_plans WHERE id = %s", (plan_id,))

    # -- chauffeurs ---------------------------------------------------------------------------------

    def driver_rows(self, tenant_id: UUID) -> list[dict]:
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT d.*, v.label AS vehicle_label FROM drivers d
                   LEFT JOIN vehicles v ON v.id = d.vehicle_id
                   ORDER BY d.active DESC, d.full_name""").fetchall()

    def active_driver_named(self, tenant_id: UUID, full_name: str) -> bool:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT 1 FROM drivers WHERE active AND lower(full_name) = lower(%s)",
                             (full_name,)).fetchone() is not None

    def add_driver(self, tenant_id: UUID, full_name: str, vehicle_id: UUID | None, actor: str | None = None) -> str:
        code = new_link_code()
        with self._tx(tenant_id) as c:
            trace_assignment(c, "espace", actor)
            c.execute("INSERT INTO drivers (tenant_id, full_name, vehicle_id, link_code) VALUES (%s, %s, %s, %s)",
                      (tenant_id, full_name, vehicle_id, code))
        return code

    def update_driver(self, tenant_id: UUID, driver_id: UUID, *, vehicle_id: UUID | None, active: bool,
                      actor: str | None = None, full_name: str | None = None) -> None:
        with self._tx(tenant_id) as c:
            trace_assignment(c, "espace", actor)
            c.execute("UPDATE drivers SET vehicle_id = %s, active = %s, full_name = coalesce(%s, full_name) "
                      "WHERE id = %s", (vehicle_id, active, full_name, driver_id))

    def driver_name_taken(self, tenant_id: UUID, full_name: str, other_than: UUID) -> bool:
        with self._tx(tenant_id) as c:
            return c.execute("SELECT 1 FROM drivers WHERE active AND lower(full_name) = lower(%s) AND id <> %s",
                             (full_name, other_than)).fetchone() is not None

    def deletable_driver_ids(self, tenant_id: UUID) -> set:
        """Chauffeurs sans aucune donnée (créés par erreur) : ni message, reçu, avance, relevé, incident,
        sinistre ni badge. Leurs périodes d'affectation, tenues automatiquement, partent avec eux."""
        with self._tx(tenant_id) as c:
            return {r["id"] for r in c.execute(
                """SELECT d.id FROM drivers d WHERE d.telegram_user_id IS NULL
                     AND NOT EXISTS (SELECT 1 FROM messages x WHERE x.driver_id = d.id)
                     AND NOT EXISTS (SELECT 1 FROM expenses x WHERE x.driver_id = d.id)
                     AND NOT EXISTS (SELECT 1 FROM fuel_advances x WHERE x.driver_id = d.id)
                     AND NOT EXISTS (SELECT 1 FROM dashboard_readings x WHERE x.driver_id = d.id)
                     AND NOT EXISTS (SELECT 1 FROM incidents x WHERE x.driver_id = d.id)
                     AND NOT EXISTS (SELECT 1 FROM claims x WHERE x.driver_id = d.id)
                     AND NOT EXISTS (SELECT 1 FROM driver_badge_sessions x WHERE x.driver_id = d.id)""")}

    def delete_driver(self, tenant_id: UUID, driver_id: UUID) -> dict | None:
        """Supprime un chauffeur créé par erreur. None s'il a déjà des données (il faut alors le désactiver)."""
        if driver_id not in self.deletable_driver_ids(tenant_id):
            return None
        with self._tx(tenant_id) as c:
            c.execute("DELETE FROM driver_assignments WHERE driver_id = %s", (driver_id,))
            return c.execute("DELETE FROM drivers WHERE id = %s RETURNING full_name", (driver_id,)).fetchone()

    def new_driver_code(self, tenant_id: UUID, driver_id: UUID) -> str | None:
        """Nouveau lien d'activation (téléphone changé ou perdu) : l'ancien compte Telegram est détaché.
        None si le chauffeur est inactif (le lien serait refusé à l'activation)."""
        code = new_link_code()
        with self._tx(tenant_id) as c:
            row = c.execute("""UPDATE drivers SET link_code = %s, telegram_user_id = NULL, telegram_chat_id = NULL
                               WHERE id = %s AND active RETURNING id""", (code, driver_id)).fetchone()
        return code if row else None


    # -- lieux de prise de carburant ----------------------------------------------------------------

    def station_fills(self, tenant_id: UUID, start: date, end: date, tz: str) -> list[dict]:
        """Reçus de carburant de la période (hors rejetés), avec la station, le lieu et la position."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT e.id, coalesce(e.spent_on, (e.created_at AT TIME ZONE %(tz)s)::date) AS day,
                          e.receipt_time, e.liters::float AS liters, e.amount_fcfa::float AS amount, e.vendor,
                          e.station_brand, e.station_place, e.station_place_source, e.station_lat, e.station_lon,
                          e.station_located,
                          e.status, e.anomalies, e.vehicle_id, v.label AS vehicle_label, d.full_name AS driver_name
                     FROM expenses e LEFT JOIN vehicles v ON v.id = e.vehicle_id
                     LEFT JOIN drivers d ON d.id = e.driver_id
                    WHERE e.category = 'carburant' AND e.status <> 'rejete'
                      AND coalesce(e.spent_on, (e.created_at AT TIME ZONE %(tz)s)::date) BETWEEN %(start)s AND %(end)s
                    ORDER BY day DESC, e.receipt_time DESC NULLS LAST, e.created_at DESC""",
                {"tz": tz, "start": start, "end": end}).fetchall()

    def set_fuel_networks(self, tenant_id: UUID, names: list[str]) -> None:
        """Réseaux de stations autorisés du client (liste vide : tous les réseaux sont acceptés)."""
        with self._tx(tenant_id) as c:
            row = c.execute("SELECT settings FROM tenants WHERE id = %s FOR UPDATE", (tenant_id,)).fetchone()
            settings = dict(row["settings"] or {})
            if names:
                settings["fuel_networks"] = names
            else:
                settings.pop("fuel_networks", None)
            c.execute("UPDATE tenants SET settings = %s WHERE id = %s", (json.dumps(settings), tenant_id))

    # -- historique des affectations ----------------------------------------------------------------

    def assignments(self, tenant_id: UUID, start: datetime, end: datetime, tz: str) -> list[dict]:
        """Périodes d'affectation qui touchent [start, end[, avec ce qui s'est passé sur le véhicule pendant
        la part de la période comprise dans la fenêtre : kilomètres relevés, dépenses comptées, litres."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """WITH a AS (
                       SELECT a.*, d.full_name AS driver_name, v.label AS vehicle_label, v.plate,
                              greatest(a.started_at, %(start)s) AS lo,
                              least(coalesce(a.ended_at, now()), %(end)s) AS hi
                         FROM driver_assignments a JOIN drivers d ON d.id = a.driver_id
                         JOIN vehicles v ON v.id = a.vehicle_id
                        WHERE a.started_at < %(end)s AND coalesce(a.ended_at, 'infinity') > %(start)s)
                   SELECT a.*, r.km_min, r.km_max, r.readings, e.amount, e.liters, e.receipts
                     FROM a
                     LEFT JOIN LATERAL (
                          SELECT min(odometer_km) AS km_min, max(odometer_km) AS km_max, count(*) AS readings
                            FROM dashboard_readings
                           WHERE vehicle_id = a.vehicle_id AND recorded AND odometer_km IS NOT NULL
                             AND read_at >= a.lo AND read_at < a.hi) r ON true
                     LEFT JOIN LATERAL (
                          SELECT sum(amount_fcfa) AS amount,
                                 sum(liters) FILTER (WHERE category = 'carburant') AS liters, count(*) AS receipts
                            FROM expenses x
                           WHERE x.vehicle_id = a.vehicle_id AND x.status = ANY(%(counted)s)
                             AND CASE WHEN x.spent_on IS NULL OR x.spent_on = (x.created_at AT TIME ZONE %(tz)s)::date
                                      THEN x.created_at
                                      ELSE (x.spent_on + time '12:00') AT TIME ZONE %(tz)s END
                                 >= a.lo
                             AND CASE WHEN x.spent_on IS NULL OR x.spent_on = (x.created_at AT TIME ZONE %(tz)s)::date
                                      THEN x.created_at
                                      ELSE (x.spent_on + time '12:00') AT TIME ZONE %(tz)s END
                                 < a.hi) e ON true
                    ORDER BY a.vehicle_label, a.started_at""",
                {"start": start, "end": end, "tz": tz, "counted": list(COUNTED_EXPENSES)}).fetchall()

    def badge_sessions(self, tenant_id: UUID, start: datetime, end: datetime) -> list[dict]:
        """Prises de poste par badge Wialon qui touchent [start, end[."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT b.*, d.full_name AS driver_name, v.label AS vehicle_label FROM driver_badge_sessions b
                   JOIN drivers d ON d.id = b.driver_id JOIN vehicles v ON v.id = b.vehicle_id
                   WHERE b.started_at < %s AND coalesce(b.ended_at, 'infinity') > %s
                   ORDER BY b.started_at DESC""", (end, start)).fetchall()

    def custody_log(self, tenant_id: UUID, start: datetime, end: datetime) -> list[dict]:
        """Gardes des véhicules (prise et remise des clés) qui touchent [start, end[, et toutes celles en cours."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT k.*, d.full_name AS driver_name, v.label AS vehicle_label, r.full_name AS to_name
                     FROM vehicle_custody k JOIN drivers d ON d.id = k.driver_id JOIN vehicles v ON v.id = k.vehicle_id
                     LEFT JOIN drivers r ON r.id = k.returned_to_driver_id
                    WHERE k.returned_at IS NULL OR (k.taken_at < %s AND k.returned_at > %s)
                    ORDER BY k.taken_at DESC""", (end, start)).fetchall()

    def open_assignments(self, tenant_id: UUID) -> list[dict]:
        """Affectations en cours : qui conduit quoi aujourd'hui, et depuis quand."""
        with self._tx(tenant_id) as c:
            return c.execute(
                """SELECT a.*, d.full_name AS driver_name, v.label AS vehicle_label FROM driver_assignments a
                   JOIN drivers d ON d.id = a.driver_id JOIN vehicles v ON v.id = a.vehicle_id
                   WHERE a.ended_at IS NULL ORDER BY v.label, a.started_at""").fetchall()

    def add_assignment_period(self, tenant_id: UUID, driver_id: UUID, vehicle_id: UUID, start: datetime,
                              end: datetime, actor: str) -> str | None:
        """Période passée ajoutée après coup. Renvoie None, ou la raison du refus : « chevauchement » si le
        chauffeur avait déjà un véhicule sur une partie de la période, « inconnu » sinon."""
        with self._tx(tenant_id) as c:
            # Verrou sur le chauffeur : deux ajouts simultanés ne peuvent pas se chevaucher.
            if c.execute("SELECT 1 FROM drivers WHERE id = %s FOR UPDATE", (driver_id,)).fetchone() is None:
                return "inconnu"
            if c.execute("SELECT 1 FROM vehicles WHERE id = %s", (vehicle_id,)).fetchone() is None:
                return "inconnu"
            if c.execute("""SELECT 1 FROM driver_assignments WHERE driver_id = %s AND started_at < %s
                              AND coalesce(ended_at, 'infinity') > %s""", (driver_id, end, start)).fetchone():
                return "chevauchement"
            c.execute("""INSERT INTO driver_assignments (tenant_id, driver_id, vehicle_id, started_at, ended_at,
                                                         source, actor, ended_by)
                         VALUES (%s, %s, %s, %s, %s, 'periode', %s, %s)""",
                      (tenant_id, driver_id, vehicle_id, start, end, actor, actor))
        return None

    def delete_assignment_period(self, tenant_id: UUID, assignment_id: UUID) -> dict | None:
        """Retire une période ajoutée après coup (les autres périodes sont l'historique réel : on ne les
        efface pas). Renvoie la période retirée, ou None."""
        with self._tx(tenant_id) as c:
            return c.execute("""DELETE FROM driver_assignments WHERE id = %s AND source = 'periode'
                                RETURNING *""", (assignment_id,)).fetchone()


__all__ = ["EspaceStore", "COUNTED_EXPENSES"]
