"""Contrôles des relevés du tableau de bord (photo envoyée par le chauffeur).

Fonctions pures, sans base ni Telegram : l'agent leur passe les relevés et reçus déjà chargés.

- photo ancienne : kilomètres de la photo comparés aux kilomètres comptés par le GPS depuis le
  relevé précédent, et heure affichée par le tableau de bord comparée à l'heure d'envoi ;
- plein : hausse de la jauge entre la photo d'avant et celle d'après, comparée aux litres du reçu ;
- consommation entre deux relevés : carburant disparu (jauge + achats) rapporté aux kilomètres ;
- sonde Wialon : niveau de la photo comparé à la sonde carburant, quand le véhicule en a une.
"""

from __future__ import annotations

from datetime import datetime, time

from .controls import Anomaly
from .models import estimated_liters
from .rules import Rules


def _l(x: float) -> str:
    return f"{x:.0f} L"


def clock_gap_minutes(display: time | None, sent_local: datetime) -> int | None:
    """Écart, en minutes, entre l'heure affichée par le tableau de bord et l'heure d'envoi (à minuit
    près : 23 h 55 affichée pour un envoi à 0 h 05 fait 10 minutes)."""
    if display is None:
        return None
    shown = display.hour * 60 + display.minute
    sent = sent_local.hour * 60 + sent_local.minute
    gap = abs(shown - sent)
    return min(gap, 24 * 60 - gap)


def gps_gap(photo_km: float, previous_km: float, gps_km: float, since: datetime, rules: Rules) -> Anomaly | None:
    """Le GPS a compté nettement plus de kilomètres que le compteur photographié depuis le relevé
    précédent : la photo est probablement ancienne (ou le compteur mal lu)."""
    photo_delta = photo_km - previous_km
    tolerance = max(rules.gps_km_tolerance, gps_km * rules.gps_km_ratio)
    if gps_km - photo_delta > tolerance:
        return Anomaly("photo_ancienne",
                       f"le GPS compte {gps_km:.0f} km depuis le relevé du {since:%d/%m à %H:%M}, le compteur "
                       f"photographié seulement {max(photo_delta, 0):.0f} km : photo prise avant ?")
    return None


def fill_gap(before_pct: float, after_pct: float, capacity_l: float | None, liters: float | None,
             rules: Rules) -> Anomaly | None:
    """Plein contrôlé par la jauge : litres du reçu contre la hausse du niveau entre la photo d'avant
    et celle d'après. Une jauge se lit à 10 % près : la tolérance est large."""
    added = estimated_liters(after_pct - before_pct, capacity_l)
    if added is None or not liters:
        return None
    gap = liters - added
    if gap > max(rules.gauge_gap_min_l, liters * rules.gauge_gap_ratio):
        return Anomaly("jauge", f"{_l(liters)} sur le reçu, mais la jauge est passée de {before_pct:.0f} % à "
                                f"{after_pct:.0f} %, soit environ {_l(max(added, 0))} ajoutés "
                                f"(réservoir de {capacity_l:g} L)")
    return None


def consumption_gap(*, km: float, before_pct: float, after_pct: float, purchased_l: float,
                    capacity_l: float | None, reference_l_100km: float | None, rules: Rules) -> tuple[float, Anomaly | None]:
    """Consommation entre deux relevés : carburant disparu = niveau d'avant + achats − niveau d'après.
    Rend (L/100 km, anomalie si nettement au-dessus de la référence du véhicule)."""
    before_l, after_l = estimated_liters(before_pct, capacity_l), estimated_liters(after_pct, capacity_l)
    if before_l is None or after_l is None or km < rules.gauge_consumption_min_km:
        return 0.0, None
    used = before_l + purchased_l - after_l
    per_100 = used / km * 100
    if reference_l_100km and per_100 > reference_l_100km * (1 + rules.gauge_consumption_gap_ratio):
        return per_100, Anomaly("consommation_jauge",
                                f"{_l(used)} disparus pour {km:.0f} km, soit {per_100:.1f} L/100 km "
                                f"(référence {reference_l_100km:g}) : fuite ou siphonnage possible")
    return per_100, None


def sensor_gap(photo_pct: float, sensor_l: float, capacity_l: float | None, rules: Rules) -> Anomaly | None:
    """Niveau lu sur la photo contre la sonde carburant Wialon au même moment."""
    if not capacity_l:
        return None
    sensor_pct = sensor_l / float(capacity_l) * 100
    if abs(sensor_pct - photo_pct) > rules.gauge_sensor_gap_pct:
        return Anomaly("sonde_jauge", f"jauge photographiée à {photo_pct:.0f} %, sonde Wialon à "
                                      f"{sensor_pct:.0f} % ({_l(sensor_l)})")
    return None


def odometer_fits(photo_km: float, known_km: float | None, known_at: datetime | None, now: datetime,
                  rules: Rules) -> bool | None:
    """Le kilométrage photographié peut-il être celui d'un véhicule dont le compteur connu est known_km ?
    Il ne recule pas, et n'avance pas plus que ce qu'un véhicule roule depuis le dernier relevé.
    None quand le compteur du véhicule est inconnu."""
    if known_km is None:
        return None
    if photo_km < known_km:
        return False
    days = max(1.0, (now - known_at).total_seconds() / 86400) if known_at else rules.vehicle_change_unknown_days
    return photo_km - known_km <= max(rules.vehicle_change_min_jump_km, days * rules.vehicle_max_km_per_day)


def cumulative_km(samples) -> list[float]:
    """Kilomètres parcourus depuis le premier message, message par message (compteur Wialon s'il est
    remonté, sinon distance entre les positions)."""
    from .controls import _haversine_km
    out, total = [0.0], 0.0
    for a, b in zip(samples, samples[1:]):
        if a.mileage_km is not None and b.mileage_km is not None and b.mileage_km >= a.mileage_km:
            total += b.mileage_km - a.mileage_km
        else:
            total += _haversine_km(a, b)
        out.append(total)
    return out
