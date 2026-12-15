"""Récapitulatif des pleins d'une journée pour les référents : le matin pour la veille (tournée du jour),
et à la demande avec le bouton « Pleins du jour ». Les alertes en temps réel restent réservées aux anomalies."""

from __future__ import annotations

from datetime import date
from uuid import UUID

MAX_LINES = 40   # un message Telegram tient en 4 096 caractères : au-delà, renvoi vers l'espace client
DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]


def _fcfa(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ") + " FCFA"


def _l(x: float) -> str:
    return f"{x:,.1f}".replace(",", " ").replace(".", ",").removesuffix(",0") + " L"


def text(store, tenant_id: UUID, day: date, title: str, tz: str = "UTC") -> str | None:
    """Texte du récapitulatif, ou None s'il n'y a eu aucun plein ce jour-là."""
    rows = store.fuel_receipts_of_day(tenant_id, day, tz)
    if not rows:
        return None
    drivers = {d.id: d.full_name for d in store.list_drivers(tenant_id, with_inactive=True)}
    liters = sum(e.liters or 0 for _, e, _ in rows)
    amount = sum(e.amount_fcfa or 0 for _, e, _ in rows)
    to_check = sum(1 for _, e, _ in rows if e.status == "a_verifier")
    n = len(rows)
    head = (f"⛽ {title} ({DAYS[day.weekday()]} {day:%d/%m}) : {n} plein{'s' if n > 1 else ''}"
            + (f", {_l(liters)}" if liters else "") + (f", {_fcfa(amount)}" if amount else "") + ".")
    lines = [head]
    for _, e, label in rows[:MAX_LINES]:
        parts = [label or "véhicule non identifié"]
        if e.liters:
            parts.append(_l(e.liters))
        if e.amount_fcfa:
            parts.append(_fcfa(e.amount_fcfa))
        if e.receipt_time:
            parts.append(f"{e.receipt_time:%H:%M}")
        if e.driver_id in drivers:
            parts.append(drivers[e.driver_id])
        if e.station_brand or e.vendor:
            parts.append(e.station_brand or e.vendor)
        status = ("⚠️ à vérifier" if e.status == "a_verifier" else "plein complet" if e.full_tank is True
                  else "appoint" if e.full_tank is False else "")
        lines.append("• " + " · ".join(parts) + (f" ({status})" if status else ""))
    if n > MAX_LINES:
        lines.append(f"… et {n - MAX_LINES} autres : détail dans l'espace client, rubrique « Dépenses et reçus ».")
    if to_check:
        lines.append(f"{to_check} reçu{'s' if to_check > 1 else ''} à vérifier : bouton « Reçus à vérifier ».")
    else:
        lines.append("Tous les reçus sont en règle.")
    return "\n".join(lines)
