"""Compteur kilométrique Wialon recalé sur le relevé photographié du tableau de bord.

Le relevé n'arrive ici qu'une fois retenu par l'agent (plaque, compteur qui ne recule pas, cohérence
avec le GPS, photo non renvoyée). Ensuite :
- écart avec le compteur Wialon sous wialon_odometer_min_gap_km : rien à faire ;
- écart jusqu'à wialon_odometer_validation_km : le compteur Wialon est recalé tout de suite ;
- au-delà, ou compteur Wialon illisible : le référent valide en un clic dans l'espace client.
L'ancienne valeur Wialon reste sur le relevé (wialon_previous_km) : « Annuler » la remet.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from .rules import Rules

log = logging.getLogger("falcon_fleet")

HISTORY_DAYS = 30

MESSAGES = {
    "compteur_wialon": "Compteur Wialon mis à jour avec le kilométrage de la photo.",
    "compteur_ignore": "Compteur Wialon laissé tel quel.",
    "compteur_annule": "Compteur Wialon remis à sa valeur d'avant la photo.",
    "compteur_traite": "Ce compteur a déjà été traité : rien n'a été changé.",
    "wialon": "Wialon n'a pas accepté la modification du compteur. Vérifiez que l'accès Wialon a le droit "
              "de modifier les compteurs, puis réessayez.",
}
STATUS_LABELS = {"fait": "Recalé", "annule": "Annulé", "ignore": "Laissé tel quel", "a_valider": "À valider",
                 "erreur": "Refusé par Wialon"}


def decide(photo_km: float, wialon_km: float | None, rules: Rules) -> str | None:
    """« fait » (recaler tout de suite), « a_valider » (le référent décide) ou None (rien à faire)."""
    if wialon_km is None:
        return "a_valider"
    gap = abs(photo_km - wialon_km)
    if gap < rules.wialon_odometer_min_gap_km:
        return None
    return "a_valider" if gap > rules.wialon_odometer_validation_km else "fait"


def can_write(client) -> bool:
    return client is not None and hasattr(client, "set_mileage_counter") and hasattr(client, "mileage_counter")


def apply(store, client, tenant_id, reading_id, unit_id: int, km: float, previous_km: float | None) -> bool:
    """Écrit le compteur dans Wialon et note le résultat sur le relevé. False si Wialon refuse."""
    try:
        client.set_mileage_counter(unit_id, km)
    except Exception:
        log.exception("Compteur Wialon non mis à jour (unité %s)", unit_id)
        store.set_reading_wialon(tenant_id, reading_id, "erreur", previous_km)
        return False
    store.set_reading_wialon(tenant_id, reading_id, "fait", previous_km)
    return True


def validate(store, client, tenant_id, reading_id, actor: str) -> str:
    """Le référent valide la mise à jour du compteur Wialon (espace client ou bouton Telegram).
    Renvoie la clé du message : compteur_wialon, compteur_traite ou wialon."""
    reading = store.wialon_reading(tenant_id, reading_id)
    if not reading or not reading["wialon_unit_id"] or reading["wialon_status"] not in ("a_valider", "erreur"):
        return "compteur_traite"
    if not can_write(client):
        return "wialon"
    previous = reading["wialon_previous_km"]
    try:   # valeur Wialon du moment, pour pouvoir y revenir
        previous = client.mileage_counter(reading["wialon_unit_id"])
    except Exception:
        log.exception("Compteur Wialon illisible (unité %s)", reading["wialon_unit_id"])
    ok = apply(store, client, tenant_id, reading_id, reading["wialon_unit_id"], float(reading["odometer_km"]),
               None if previous is None else float(previous))
    store.audit(tenant_id, actor, "compteur_wialon" if ok else "compteur_wialon_erreur", "dashboard_reading",
                reading_id, {"km": float(reading["odometer_km"]), "avant": previous})
    return "compteur_wialon" if ok else "wialon"


def ignore(store, tenant_id, reading_id, actor: str) -> str:
    """Le référent laisse le compteur Wialon tel quel. Renvoie compteur_ignore ou compteur_traite."""
    reading = store.wialon_reading(tenant_id, reading_id)
    if not reading or reading["wialon_status"] not in ("a_valider", "erreur"):
        return "compteur_traite"
    store.set_reading_wialon(tenant_id, reading_id, "ignore", None)
    store.audit(tenant_id, actor, "compteur_wialon_ignore", "dashboard_reading", reading_id, None)
    return "compteur_ignore"


def num(x: float | None) -> str:
    return "—" if x is None else f"{x:,.0f}".replace(",", " ")


def add_routes(r, h) -> None:
    """Routes de l'espace client (h : store, tenant_or_404, require, check_csrf, telemetry, serve)."""
    st = h.store

    def load(request: Request, slug: str, reading_id: UUID, csrf: str):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        h.check_csrf(user, csrf)
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        reading = st.wialon_reading(t.id, reading_id)
        if not reading or not reading["wialon_unit_id"]:
            raise HTTPException(status_code=404)
        return t, user, reading

    def back(slug: str, outcome: str):
        return RedirectResponse(f"/espace/{slug}/alertes?{outcome}#compteurs-wialon", status_code=303)

    def client_of(t):
        client = h.telemetry(t) if h.telemetry else None
        return client if can_write(client) else None

    @r.post("/releves/{reading_id}/wialon")
    def validate_route(request: Request, slug: str, reading_id: UUID, csrf: str = Form("")):
        t, user, _ = load(request, slug, reading_id, csrf)
        outcome = validate(st, client_of(t), t.id, reading_id, user["actor"])
        return back(slug, ("ok=" if outcome == "compteur_wialon" else "err=") + outcome)

    @r.post("/releves/{reading_id}/wialon/ignorer")
    def ignore_route(request: Request, slug: str, reading_id: UUID, csrf: str = Form("")):
        t, user, _ = load(request, slug, reading_id, csrf)
        outcome = ignore(st, t.id, reading_id, user["actor"])
        return back(slug, ("ok=" if outcome == "compteur_ignore" else "err=") + outcome)

    @r.post("/releves/{reading_id}/wialon/annuler")
    def undo(request: Request, slug: str, reading_id: UUID, csrf: str = Form("")):
        t, user, reading = load(request, slug, reading_id, csrf)
        if reading["wialon_status"] != "fait" or reading["wialon_previous_km"] is None:
            return back(slug, "err=compteur_traite")
        client = client_of(t)
        if client is None:
            return back(slug, "err=wialon")
        previous = float(reading["wialon_previous_km"])
        try:
            client.set_mileage_counter(reading["wialon_unit_id"], previous)
        except Exception:
            log.exception("Compteur Wialon non remis à l'ancienne valeur (%s)", slug)
            return back(slug, "err=wialon")
        st.set_reading_wialon(t.id, reading_id, "annule", None)
        st.audit(t.id, user["actor"], "compteur_wialon_annule", "dashboard_reading", reading_id,
                 {"remis_a": previous, "photo": float(reading["odometer_km"])})
        return back(slug, "ok=compteur_annule")

    @r.get("/releves/{reading_id}/photo")
    def photo(request: Request, slug: str, reading_id: UUID):
        t = h.tenant_or_404(slug)
        h.require(request, t)
        reading = st.wialon_reading(t.id, reading_id)
        if not reading or not reading["file_key"]:
            raise HTTPException(status_code=404)
        return h.serve(t, reading["file_key"])


def since(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)) - timedelta(days=HISTORY_DAYS)
