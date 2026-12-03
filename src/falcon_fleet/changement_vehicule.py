"""Changement de véhicule annoncé par un chauffeur : le référent le confirme ou le refuse dans l'espace
client (rubrique Alertes).

Le bot a posé la question « Avez-vous changé de véhicule ? » parce que le compteur photographié ne
correspondait pas au véhicule affecté, mais à un autre véhicule du parc ; le chauffeur a répondu OUI.
Confirmer affecte le chauffeur au nouveau véhicule et y enregistre le relevé (compteur, carburant, puis
compteur Wialon recalé comme pour un relevé ordinaire).
"""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import compteur_wialon

log = logging.getLogger("falcon_fleet")

MESSAGES = {
    "vehicule_confirme": "Changement de véhicule confirmé : le chauffeur est affecté au nouveau véhicule et son "
                         "relevé y est enregistré.",
    "vehicule_refuse": "Changement de véhicule refusé : le relevé n'est pas enregistré. Le chauffeur est prévenu.",
    "vehicule_traite": "Ce changement de véhicule a déjà été traité : rien n'a été changé.",
}


def _tell_driver(notify, t, row, text: str) -> None:
    if row["driver_chat_id"] and notify:
        try:
            notify(t, row["driver_chat_id"], text)
        except Exception:
            log.exception("Chauffeur non prévenu du changement de véhicule (%s)", t.slug)


def confirm(st, t, reading_id, actor: str, notify=None, client=None) -> str:
    """Le référent confirme le changement (espace client ou bouton Telegram).
    Renvoie vehicule_confirme ou vehicule_traite."""
    row = st.confirm_vehicle_change(t.id, reading_id)
    if row is None:
        return "vehicule_traite"
    st.audit(t.id, actor, "changement_vehicule_confirme", "driver", row["driver_id"],
             {"avant": row["vehicle_label"], "apres": row["proposed_label"], "releve": str(reading_id)})
    _tell_driver(notify, t, row, f"Le référent a confirmé votre changement de véhicule : vous êtes maintenant affecté "
                                 f"à {row['proposed_label']}, et votre relevé de "
                                 f"{compteur_wialon.num(row['odometer_km'])} km y est enregistré.")
    unit = row["proposed_unit_id"]
    if unit and t.rules.wialon_odometer_sync and compteur_wialon.can_write(client):
        try:
            current = client.mileage_counter(unit)
            decision = compteur_wialon.decide(float(row["odometer_km"]), current, t.rules)
            if decision == "fait":
                compteur_wialon.apply(st, client, t.id, reading_id, unit, float(row["odometer_km"]), current)
            elif decision == "a_valider":
                st.set_reading_wialon(t.id, reading_id, "a_valider", current)
        except Exception:
            log.exception("Compteur Wialon non recalé après changement de véhicule (%s)", t.slug)
    return "vehicule_confirme"


def refuse(st, t, reading_id, actor: str, notify=None) -> str:
    """Le référent refuse le changement. Renvoie vehicule_refuse ou vehicule_traite."""
    row = next((c for c in st.vehicle_changes(t.id) if c["id"] == reading_id), None)
    if row is None or not st.set_vehicle_change(t.id, reading_id, "refuse", "a_confirmer"):
        return "vehicule_traite"
    st.audit(t.id, actor, "changement_vehicule_refuse", "dashboard_reading", reading_id,
             {"propose": row["proposed_label"]})
    _tell_driver(notify, t, row, f"Le référent n'a pas confirmé votre passage sur {row['proposed_label']} : votre "
                                 f"relevé de {compteur_wialon.num(row['odometer_km'])} km n'est pas enregistré. "
                                 "Rapprochez-vous de lui si besoin.")
    return "vehicule_refuse"


def add_routes(r, h) -> None:
    """Routes de l'espace client (h : store, tenant_or_404, require, check_csrf, notify, telemetry)."""
    st = h.store

    def start(request: Request, slug: str, csrf: str):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        h.check_csrf(user, csrf)
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        return t, user

    def back(slug: str, outcome: str):
        ok = outcome != "vehicule_traite"
        return RedirectResponse(f"/espace/{slug}/alertes?{'ok' if ok else 'err'}={outcome}", status_code=303)

    @r.post("/releves/{reading_id}/vehicule/confirmer")
    def confirm_route(request: Request, slug: str, reading_id: UUID, csrf: str = Form("")):
        t, user = start(request, slug, csrf)
        client = h.telemetry(t) if h.telemetry else None
        return back(slug, confirm(st, t, reading_id, user["actor"], h.notify, client))

    @r.post("/releves/{reading_id}/vehicule/refuser")
    def refuse_route(request: Request, slug: str, reading_id: UUID, csrf: str = Form("")):
        t, user = start(request, slug, csrf)
        return back(slug, refuse(st, t, reading_id, user["actor"], h.notify))
