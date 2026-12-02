"""Maintenance préventive : prochaine échéance au kilomètre ou à la date, au premier atteint."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from enum import Enum

from .rules import Rules


class MaintenanceStatus(str, Enum):
    A_SAISIR = "À SAISIR"
    EN_RETARD = "EN RETARD"
    A_PLANIFIER = "À PLANIFIER"
    OK = "OK"


def add_months(d: date, months: int) -> date:
    """Même résultat que EDATE dans Excel (fin de mois ramenée au dernier jour valide)."""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


@dataclass(frozen=True)
class MaintenanceDue:
    due_km: float | None
    due_on: date | None
    km_left: float | None
    days_left: int | None
    status: MaintenanceStatus


def maintenance_due(
    *,
    interval_km: int | None,
    interval_months: int | None,
    last_done_km: float | None,
    last_done_on: date | None,
    current_km: float | None,
    today: date,
    rules: Rules = Rules(),
) -> MaintenanceDue:
    due_km = last_done_km + interval_km if (last_done_km is not None and interval_km) else None
    due_on = add_months(last_done_on, interval_months) if (last_done_on and interval_months) else None
    km_left = due_km - current_km if (due_km is not None and current_km is not None) else None
    days = (due_on - today).days if due_on else None

    if (due_km is None and due_on is None) or (km_left is None and due_on is None):
        # Rien d'évaluable (pas d'historique, ou kilométrage actuel inconnu pour un plan au km)
        status = MaintenanceStatus.A_SAISIR
    elif (km_left is not None and km_left < 0) or (days is not None and days < 0):
        status = MaintenanceStatus.EN_RETARD
    elif (km_left is not None and km_left <= rules.maintenance_alert_km) or (
        days is not None and days <= rules.maintenance_alert_days
    ):
        status = MaintenanceStatus.A_PLANIFIER
    else:
        status = MaintenanceStatus.OK
    return MaintenanceDue(due_km, due_on, km_left, days, status)


def maintenance_next_text(due: MaintenanceDue) -> str:
    """« à 175 000 km (dans 2 300 km) ou le 15/03/2027 », vide si rien n'est calculable."""
    parts = []
    if due.due_km is not None:
        part = f"à {due.due_km:,.0f} km".replace(",", " ")
        if due.km_left is not None:
            gap = f"{abs(due.km_left):,.0f} km".replace(",", " ")
            part += f" (dépassé de {gap})" if due.km_left < 0 else f" (dans {gap})"
        parts.append(part)
    if due.due_on is not None:
        parts.append(f"le {due.due_on:%d/%m/%Y}")
    return " ou ".join(parts)
