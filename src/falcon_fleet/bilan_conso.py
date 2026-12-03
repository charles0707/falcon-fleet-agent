"""Bilan mensuel de la consommation (option du client) : chaque véhicule comparé à sa référence et à la
moyenne des véhicules du même modèle, d'après les pleins de carburant portant un compteur.

Les petits vols répétés (quelques litres à chaque plein) passent sous les contrôles plein par plein ;
cumulés sur un mois, ils se voient dans la consommation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .rules import Rules


@dataclass
class VehicleConsumption:
    vehicle_id: object
    label: str
    model: str | None
    km: float
    liters: float
    l_100km: float
    reference: float | None = None
    reference_gap: float | None = None   # +0,30 = 30 % au-dessus de la référence
    model_avg: float | None = None        # moyenne des autres véhicules du même modèle
    model_gap: float | None = None
    reasons: list[str] = field(default_factory=list)


def vehicle_model(label: str, model: str | None = None) -> str | None:
    """Modèle saisi, sinon déduit du libellé : « 4868 LL 01 · DOKKER » → DOKKER,
    « AA-193 VB-01/ RB 659578 / GREAT WALL.. » → GREAT WALL."""
    if model and model.strip():
        return model.strip().upper()
    last = re.split(r"[·/]", label or "")[-1]
    last = re.sub(r"[.\s]+$", "", last).strip().upper()
    if not last or sum(c.isdigit() for c in last) * 2 >= len(last.replace(" ", "")):
        return None   # c'est une immatriculation, pas un modèle
    return last


def _f(x) -> float | None:
    return None if x is None else float(x)


def review(vehicles: list[dict], consumption: dict, rules: Rules) -> list[VehicleConsumption]:
    """vehicles : id, label, model, fuel_reference_l_100km ; consumption : id → (km, litres consommés).
    Renvoie un bilan par véhicule ayant une consommation calculable, raisons d'alerte comprises."""
    rows = []
    for v in vehicles:
        km, used = consumption.get(v["id"], (None, 0.0))
        if not km:
            continue
        ref = _f(v.get("fuel_reference_l_100km"))
        row = VehicleConsumption(v["id"], v["label"], vehicle_model(v["label"], v.get("model")), km, used,
                                 100 * used / km, ref)
        if ref:
            row.reference_gap = row.l_100km / ref - 1
        rows.append(row)
    for row in rows:
        peers = [r for r in rows if r is not row and row.model and r.model == row.model]
        if peers:
            row.model_avg = 100 * sum(r.liters for r in peers) / sum(r.km for r in peers)
            row.model_gap = row.l_100km / row.model_avg - 1
        if row.reference_gap is not None and row.reference_gap > rules.fuel_gap_ratio:
            row.reasons.append(f"{round(row.reference_gap * 100)} % au-dessus de sa référence "
                               f"({_n(row.reference)} L/100 km)")
        if row.model_gap is not None and row.model_gap > rules.model_gap_ratio:
            row.reasons.append(f"{round(row.model_gap * 100)} % au-dessus des autres {row.model} "
                               f"({_n(row.model_avg)} L/100 km en moyenne)")
    return rows


def _n(x: float | None) -> str:
    return "—" if x is None else f"{x:.1f}".replace(".", ",")


def alert_text(month_label: str, rows: list[VehicleConsumption]) -> str | None:
    flagged = [r for r in rows if r.reasons]
    if not flagged:
        return None
    lines = [f"⛽ Bilan carburant de {month_label} : {len(flagged)} véhicule"
             + ("s consomment" if len(flagged) > 1 else " consomme") + " plus que la normale."]
    for r in flagged:
        km = f"{r.km:,.0f}".replace(",", " ")
        lines.append(f"• {r.label} : {_n(r.l_100km)} L/100 km sur {km} km, " + " et ".join(r.reasons))
    lines.append("Des petits prélèvements répétés peuvent expliquer l'écart : vérifiez les reçus et les photos "
                 "de la jauge de ces véhicules.")
    return "\n".join(lines)
