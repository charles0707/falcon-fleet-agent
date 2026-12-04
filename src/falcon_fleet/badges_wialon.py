"""Badges Wialon (iButton) : prises de poste réelles des chauffeurs, lues dans Wialon.

Chaque chauffeur de l'espace client peut être relié à un chauffeur Wialon (ressource + identifiant). Le
lien se fait tout seul quand le code du badge ou le nom correspond sans ambiguïté ; sinon un utilisateur
Gestion le choisit dans la page Affectations. Seules les ressources Wialon du client sont considérées :
celle nommée dans settings["wialon_driver_resource"], sinon celles dont un badge est affecté à l'un de
ses véhicules (un compte revendeur voit les ressources de tous ses clients).

La synchronisation lit les affectations et séparations des badges (resource/get_driver_bindings), en
fait des sessions (driver_badge_sessions) et, quand un chauffeur badge sur un autre véhicule que celui
déclaré, change son affectation à l'heure du badge (historique, source « wialon »). Une séparation ne
retire pas l'affectation : le véhicule reste celui du chauffeur jusqu'au prochain badge ou changement.
"""

from __future__ import annotations

import logging
import time as clock
import unicodedata
from datetime import datetime, timedelta, timezone

log = logging.getLogger("falcon_fleet")

BACKFILL_DAYS = 31          # premier passage : le dernier mois
OVERLAP = timedelta(days=2)  # passages suivants : on relit les 2 derniers jours (sessions encore ouvertes)
PAGE_SYNC_S = 600           # page Affectations : au plus une synchronisation toutes les 10 minutes


def name_key(name: str | None) -> str:
    """Nom comparable : sans accents ni casse, mots dans l'ordre alphabétique (« COULIBALY Alassan » =
    « Alassan Coulibaly »)."""
    plain = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return " ".join(sorted(plain.replace("-", " ").split()))


def client_resources(wialon_drivers: list[dict], units: set[int], settings: dict) -> set[int]:
    wanted = (settings or {}).get("wialon_driver_resource")
    if wanted:
        return {d["resource_id"] for d in wialon_drivers if d["resource_name"].strip().lower() == wanted.strip().lower()}
    return {d["resource_id"] for d in wialon_drivers if d["unit"] in units}


def candidates(wialon_drivers: list[dict], units: set[int], settings: dict) -> list[dict]:
    """Chauffeurs Wialon du client (ressources retenues), par nom."""
    res = client_resources(wialon_drivers, units, settings)
    return sorted((d for d in wialon_drivers if d["resource_id"] in res), key=lambda d: name_key(d["name"]))


def auto_links(drivers: list[dict], wialon: list[dict]) -> list[tuple[object, int, int]]:
    """Liens évidents à créer : (chauffeur, ressource, chauffeur Wialon), par code de badge puis par nom,
    seulement si la correspondance est unique des deux côtés."""
    taken = {(d["wialon_resource_id"], d["wialon_driver_id"]) for d in drivers if d.get("wialon_driver_id")}
    free_w = [w for w in wialon if (w["resource_id"], w["id"]) not in taken]
    out = []
    for d in drivers:
        if d.get("wialon_driver_id") or not d.get("active", True):
            continue
        match = []
        if d.get("wialon_driver_code"):
            match = [w for w in free_w if w["code"] and w["code"].lower() == d["wialon_driver_code"].lower()]
        if not match:
            key = name_key(d["full_name"])
            match = [w for w in free_w if key and name_key(w["name"]) == key]
            same_name = [x for x in drivers if name_key(x["full_name"]) == key]
            if len(same_name) > 1:
                match = []
        if len(match) == 1:
            w = match[0]
            out.append((d["id"], w["resource_id"], w["id"]))
            free_w.remove(w)
    return out


def sessions(events: list[tuple[datetime, int]], vehicle_of: dict[int, object]) -> list[dict]:
    """Sessions d'un badge : chaque affectation à une unité du client ouvre une session, fermée par
    l'événement suivant (séparation ou autre unité)."""
    out: list[dict] = []
    for i, (at, unit) in enumerate(events):
        if not unit or unit not in vehicle_of:
            continue
        end = events[i + 1][0] if i + 1 < len(events) else None
        out.append({"vehicle_id": vehicle_of[unit], "started_at": at, "ended_at": end, "unit": unit})
    return out


def sync(store, client, tenant, now: datetime | None = None) -> int:
    """Relit les badges Wialon du client. Renvoie le nombre de sessions enregistrées."""
    now = now or datetime.now(timezone.utc)
    vehicles = [v for v in store.list_vehicles(tenant.id) if v.wialon_unit_id]
    if not vehicles:
        return 0
    vehicle_of = {int(v.wialon_unit_id): v.id for v in vehicles}
    wialon = client.drivers()
    mine = candidates(wialon, set(vehicle_of), tenant.settings)
    drivers = store.badge_links(tenant.id)
    for driver_id, res, wid in auto_links(drivers, mine):
        store.link_wialon_driver(tenant.id, driver_id, res, wid, actor="wialon")
    drivers = [d for d in store.badge_links(tenant.id) if d.get("wialon_driver_id")]
    if not drivers:
        return 0
    last = store.badge_last_start(tenant.id)
    since = (last - OVERLAP) if last else now - timedelta(days=BACKFILL_DAYS)
    by_resource: dict[int, dict] = {}
    for res in {d["wialon_resource_id"] for d in drivers}:
        by_resource[res] = client.driver_bindings(res, since, now)
    current = {(w["resource_id"], w["id"]): w for w in mine}
    saved = 0
    for d in drivers:
        events = by_resource.get(d["wialon_resource_id"], {}).get(int(d["wialon_driver_id"]), [])
        if not events:
            # Badge posé avant la fenêtre relue et toujours en place : session ouverte depuis sa pose.
            w = current.get((d["wialon_resource_id"], int(d["wialon_driver_id"])))
            if not (w and w["unit"] in vehicle_of and w.get("bound_at")):
                continue
            events = [(w["bound_at"], w["unit"])]
        rows = sessions(events, vehicle_of)
        store.save_badge_sessions(tenant.id, d["id"], rows, first_event_at=events[0][0])
        saved += len(rows)
        if rows and d.get("active", True):
            latest = rows[-1]
            store.badge_reassign(tenant.id, d["id"], latest["vehicle_id"], latest["started_at"])
    return saved


def page_sync(store, client, tenant, memo: dict) -> str | None:
    """Synchronisation à l'ouverture de la page Affectations, au plus toutes les 10 minutes par client.
    Renvoie un message d'erreur à afficher, ou None."""
    if client is None or not hasattr(client, "driver_bindings"):
        return None
    if clock.monotonic() - memo.get(tenant.id, -PAGE_SYNC_S) < PAGE_SYNC_S:
        return None
    memo[tenant.id] = clock.monotonic()
    try:
        sync(store, client, tenant)
    except Exception:
        log.exception("Badges Wialon non synchronisés (%s)", tenant.slug)
        return "Wialon ne répond pas : les prises de poste par badge les plus récentes ne sont pas encore affichées."
    return None
