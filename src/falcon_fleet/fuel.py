"""Carburant : consommation plein à plein et détection des écarts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .rules import Rules


@dataclass(frozen=True)
class Fill:
    on: date
    odometer_km: float
    liters: float
    full_tank: bool = True


@dataclass(frozen=True)
class ConsumptionInterval:
    start: date
    end: date
    distance_km: float
    liters: float

    @property
    def l_per_100km(self) -> float:
        return self.liters / self.distance_km * 100


def full_to_full_intervals(fills: list[Fill]) -> list[ConsumptionInterval]:
    """Découpe les pleins en intervalles plein à plein.

    Le carburant d'un intervalle est la somme des litres versés après le plein de départ,
    jusqu'au plein d'arrivée inclus (les appoints intermédiaires sont comptés).
    Un intervalle dont le kilométrage ne progresse pas est ignoré : c'est une anomalie
    à traiter à part (plein sans déplacement), pas une consommation.
    """
    ordered = sorted(fills, key=lambda f: (f.on, f.odometer_km))
    intervals: list[ConsumptionInterval] = []
    anchor: Fill | None = None
    liters_since_anchor = 0.0
    for fill in ordered:
        if anchor is None:
            if fill.full_tank:
                anchor = fill
            continue
        liters_since_anchor += fill.liters
        if fill.full_tank:
            distance = fill.odometer_km - anchor.odometer_km
            if distance > 0:
                intervals.append(ConsumptionInterval(anchor.on, fill.on, distance, liters_since_anchor))
            anchor, liters_since_anchor = fill, 0.0
    return intervals


@dataclass(frozen=True)
class FuelGap:
    interval: ConsumptionInterval
    reference_l_100km: float
    ratio: float  # 0.25 = 25 % au-dessus de la référence


def detect_gaps(
    intervals: list[ConsumptionInterval], reference_l_100km: float | None, rules: Rules = Rules()
) -> list[FuelGap]:
    if not reference_l_100km:
        return []
    gaps = []
    for interval in intervals:
        ratio = interval.l_per_100km / reference_l_100km - 1
        if ratio > rules.fuel_gap_ratio:
            gaps.append(FuelGap(interval, reference_l_100km, ratio))
    return gaps


def fill_without_movement(distance_since_previous_fill_km: float, liters: float, min_km: float = 5) -> bool:
    """Plein déclaré alors que le suivi Wialon ne montre quasiment aucun déplacement."""
    return liters > 0 and distance_since_previous_fill_km < min_km
