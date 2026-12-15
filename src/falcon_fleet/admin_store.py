"""Accès aux données de l'espace d'administration (PostgreSQL).

Même rôle falcon_app que le reste de l'application : chaque lecture ou écriture des données d'un
client se fait dans une transaction où app.tenant_id est fixé, donc sous la Row Level Security.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from uuid import UUID

from .models import Tenant
from .espace_store import VEHICLE_FIELDS, EspaceStore, new_link_code  # noqa: F401 (réexportés)


@dataclass
class TenantOverview:
    tenant: Tenant
    bot_username: str | None
    active: bool
    secrets: set[str] = field(default_factory=set)
    vehicles: int = 0
    drivers: int = 0
    drivers_linked: int = 0




class AdminStore(EspaceStore):
    # Les comptes de l'espace client (users, add_user, update_user, set_user_password) viennent d'EspaceStore.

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

    # -- réglages de la plateforme et consommation de Claude --------------------------------------

    def recent_failures(self, limit: int = 30) -> list[dict]:
        """Échecs notés dans le journal d'audit, tous clients, les plus récents d'abord."""
        out = []
        for t in self.list_tenants():
            with self._tx(t.id) as c:
                rows = c.execute("""SELECT at, action, details FROM audit_log
                                    WHERE action IN ('traitement_echec', 'lecture_echec', 'releve_echec',
                                                     'stockage_echec', 'alerte_referent_echec')
                                    ORDER BY at DESC LIMIT %s""", (limit,)).fetchall()
            out += [{**r, "client": t.name} for r in rows]
        return sorted(out, key=lambda r: r["at"], reverse=True)[:limit]

    def storage_usage(self) -> dict:
        """Taille de la base et des pièces rangées (photos, PDF), par client."""
        with self._tx() as c:
            size = c.execute("SELECT pg_database_size(current_database()) AS b").fetchone()["b"]
        files = []
        for t in self.list_tenants():
            with self._tx(t.id) as c:
                r = c.execute("SELECT count(*) AS n, coalesce(sum(size_bytes), 0) AS b FROM stored_files").fetchone()
            files.append({"client": t.name, "count": r["n"], "bytes": int(r["b"])})
        return {"database_bytes": int(size), "files": files}

    def platform_settings(self) -> dict:
        with self._tx() as c:
            return {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM platform_settings")}

    def set_platform_setting(self, key: str, value) -> None:
        with self._tx() as c:
            c.execute("""INSERT INTO platform_settings (key, value) VALUES (%s, %s)
                         ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
                      (key, json.dumps(value)))

    def ai_usage(self, tenant_id: UUID, *, month_start, day_start, since) -> dict:
        """Lectures et jetons d'un client (sous sa Row Level Security) : aujourd'hui, ce mois-ci,
        et sur la période glissante qui sert au simulateur ; véhicules actifs pour le ratio par véhicule."""
        with self._tx(tenant_id) as c:
            row = c.execute(
                """SELECT count(*) FILTER (WHERE created_at >= %(m)s) AS calls,
                          count(*) FILTER (WHERE created_at >= %(m)s AND NOT ok) AS failed,
                          count(*) FILTER (WHERE created_at >= %(m)s AND fallback) AS fallback,
                          coalesce(sum(input_tokens + cache_creation_tokens + cache_read_tokens)
                                   FILTER (WHERE created_at >= %(m)s), 0) AS input_tokens,
                          coalesce(sum(output_tokens) FILTER (WHERE created_at >= %(m)s), 0) AS output_tokens,
                          coalesce(sum(cost_usd) FILTER (WHERE created_at >= %(m)s), 0) AS cost,
                          count(*) FILTER (WHERE created_at >= %(d)s) AS calls_today,
                          coalesce(sum(input_tokens + output_tokens + cache_creation_tokens + cache_read_tokens)
                                   FILTER (WHERE created_at >= %(d)s), 0) AS tokens_today,
                          coalesce(sum(cost_usd) FILTER (WHERE created_at >= %(d)s), 0) AS cost_today,
                          count(*) FILTER (WHERE created_at >= %(s)s) AS calls_window,
                          coalesce(sum(cost_usd) FILTER (WHERE created_at >= %(s)s), 0) AS cost_window,
                          coalesce(sum(input_tokens + output_tokens + cache_creation_tokens + cache_read_tokens)
                                   FILTER (WHERE created_at >= %(s)s), 0) AS tokens_window,
                          min(created_at) AS first_at,
                          (SELECT count(*) FROM vehicles WHERE active) AS vehicles
                   FROM ai_usage WHERE created_at >= least(%(m)s, %(s)s)""",
                {"m": month_start, "d": day_start, "s": since}).fetchone()
            kinds = {r["purpose"]: r["n"] for r in c.execute(
                "SELECT purpose, count(*) AS n FROM ai_usage WHERE created_at >= %s GROUP BY purpose", (month_start,))}
        return {**{k: (float(v) if k.startswith("cost") else v) for k, v in row.items()}, "kinds": kinds}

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

    def bot_owner(self, username: str | None, *, exclude: UUID) -> str | None:
        """Client qui utilise déjà ce bot Telegram (un bot n'a qu'un webhook, donc qu'un client)."""
        if not username:
            return None
        with self._tx() as c:
            row = c.execute("SELECT slug FROM tenants WHERE lower(telegram_bot_username) = lower(%s) AND id <> %s",
                            (username, exclude)).fetchone()
        return row["slug"] if row else None

    def save_bot(self, tenant_id: UUID, username: str | None, token_ct: str, webhook_secret_ct: str) -> None:
        """Jeton, secret du webhook et nom du bot enregistrés ensemble, ou pas du tout."""
        with self._tx(tenant_id) as c:
            c.execute("UPDATE tenants SET telegram_bot_username = %s WHERE id = %s", (username, tenant_id))
            for kind, ct in (("telegram_bot_token", token_ct), ("telegram_webhook_secret", webhook_secret_ct)):
                c.execute("""INSERT INTO tenant_secrets (tenant_id, kind, ciphertext) VALUES (%s, %s, %s)
                             ON CONFLICT (tenant_id, kind) DO UPDATE
                             SET ciphertext = EXCLUDED.ciphertext, updated_at = now()""",
                          (tenant_id, kind, ct))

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
        """Ajoute un véhicule venu de Wialon. Un véhicule saisi à la main sous le même nom et sans
        unité Wialon y est rattaché. Renvoie False si l'unité était déjà connue ou le nom déjà pris.

        Sûr en cas d'imports simultanés : contraintes d'unicité (client, nom) et (client, unité)."""
        with self._tx(tenant_id) as c:
            if c.execute("SELECT 1 FROM vehicles WHERE wialon_unit_id = %s", (wialon_unit_id,)).fetchone():
                return False
            linked = c.execute("""UPDATE vehicles SET wialon_unit_id = %s
                                  WHERE label = %s AND wialon_unit_id IS NULL RETURNING id""",
                               (wialon_unit_id, label)).fetchone()
            if linked:
                return True
            return c.execute("""INSERT INTO vehicles (tenant_id, label, wialon_unit_id) VALUES (%s, %s, %s)
                                ON CONFLICT DO NOTHING RETURNING id""",
                             (tenant_id, label, wialon_unit_id)).fetchone() is not None

    def add_vehicle(self, tenant_id: UUID, label: str) -> UUID:
        with self._tx(tenant_id) as c:
            return c.execute("INSERT INTO vehicles (tenant_id, label) VALUES (%s, %s) RETURNING id",
                             (tenant_id, label)).fetchone()["id"]
