"""Contrôles du carburant : reçus, avances aux chauffeurs, consommation par km et par heure moteur.

Tout est déterministe et paramétrable par client (voir rules.py). Un contrôle qui manque de
données (pas de sonde, pas d'heure sur le reçu, prix du mois non saisi) est sauté, jamais deviné :
il ne produit ni alerte ni faux reproche au chauffeur.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import UUID

from .rules import Rules


@dataclass(frozen=True)
class Anomaly:
    code: str   # doublon, capacite, prix, position, sonde
    text: str   # phrase destinée au référent


def _l(x: float) -> str:
    return f"{x:,.1f}".replace(",", " ").replace(".", ",").removesuffix(",0") + " L"


def _f(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ") + " FCFA"


# -- Contrôles d'un reçu, sans télémétrie ------------------------------------------------------

def fuel_price(settings: dict, fuel_type: str | None, on: date | None) -> float | None:
    """Prix officiel au litre. tenants.settings["fuel_prices"] accepte un barème unique
    {"super": 875, "gasoil": 715} ou un barème par mois {"2026-11": {"super": …}}."""
    prices = (settings or {}).get("fuel_prices") or {}
    if not fuel_type or not prices:
        return None
    if on is not None and isinstance(prices.get(f"{on:%Y-%m}"), dict):
        prices = prices[f"{on:%Y-%m}"]
    value = prices.get(fuel_type)
    return float(value) if isinstance(value, (int, float)) else None


def check_receipt(*, liters: float | None, amount_fcfa: float | None, spent_on: date | None,
                  tank_capacity_l: float | None, fuel_type: str | None, settings: dict,
                  rules: Rules, duplicate_of: str | None = None) -> list[Anomaly]:
    out: list[Anomaly] = []
    if duplicate_of:
        out.append(Anomaly("doublon", f"reçu déjà envoyé ({duplicate_of})"))
    if liters and tank_capacity_l and liters > tank_capacity_l * (1 + rules.tank_tolerance_ratio):
        out.append(Anomaly("capacite", f"{_l(liters)} déclarés pour un réservoir de {_l(tank_capacity_l)}"))
    price = fuel_price(settings, fuel_type, spent_on)
    if liters and amount_fcfa and price:
        unit = amount_fcfa / liters
        if abs(unit / price - 1) > rules.fuel_price_tolerance_ratio:
            out.append(Anomaly("prix", f"{_f(unit)} le litre d'après le reçu, pour un prix officiel "
                                       f"de {_f(price)}"))
    return out


# -- Télémétrie (Wialon) ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Sample:
    at: datetime
    lat: float | None = None
    lon: float | None = None
    speed_kmh: float | None = None
    fuel_l: float | None = None
    engine_on: bool | None = None
    mileage_km: float | None = None


def _haversine_km(a: Sample, b: Sample) -> float:
    if None in (a.lat, a.lon, b.lat, b.lon):
        return 0.0
    r = 6371.0
    p1, p2 = math.radians(a.lat), math.radians(b.lat)
    dp, dl = p2 - p1, math.radians(b.lon - a.lon)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def stop_near(samples: list[Sample], at: datetime, window: timedelta,
              min_stop: timedelta = timedelta(minutes=2), max_speed: float = 3) -> Sample | None:
    """Premier arrêt d'au moins `min_stop` dans la fenêtre autour de `at`, ou None.

    Renvoie None aussi quand la fenêtre ne contient aucune donnée : l'appelant distingue
    « pas d'arrêt » (véhicule en route) de « pas de données » avec `has_data`.
    """
    pts = sorted((s for s in samples if abs(s.at - at) <= window and s.speed_kmh is not None),
                 key=lambda s: s.at)
    run: list[Sample] = []
    for s in pts:
        if s.speed_kmh <= max_speed:
            run.append(s)
            if run[-1].at - run[0].at >= min_stop:
                return run[0]
        else:
            run = []
    return None


def has_data(samples: list[Sample], at: datetime, window: timedelta) -> bool:
    return sum(1 for s in samples if abs(s.at - at) <= window and s.speed_kmh is not None) >= 3


def measured_fill(samples: list[Sample], at: datetime, window: timedelta) -> float | None:
    """Litres réellement entrés dans le réservoir autour de `at`, d'après la sonde.

    Niveau le plus bas avant le plein, niveau le plus haut après. None si la sonde ne donne pas
    au moins une valeur de chaque côté.
    """
    before = [s.fuel_l for s in samples if at - window <= s.at <= at and s.fuel_l is not None]
    after = [s.fuel_l for s in samples if at <= s.at <= at + window and s.fuel_l is not None]
    if not before or not after:
        return None
    return max(0.0, max(after) - min(before))


def check_telemetry(samples: list[Sample], at: datetime, liters: float | None, rules: Rules) -> list[Anomaly]:
    window = timedelta(minutes=rules.receipt_window_minutes)
    out: list[Anomaly] = []
    if has_data(samples, at, window) and stop_near(samples, at, window) is None:
        out.append(Anomaly("position", f"le véhicule n'a fait aucun arrêt entre {(at - window):%H:%M} et "
                                       f"{(at + window):%H:%M} d'après le GPS"))
    measured = measured_fill(samples, at, window)
    if liters and measured is not None:
        gap = liters - measured
        if gap > max(rules.sensor_gap_min_l, liters * rules.sensor_gap_ratio):
            out.append(Anomaly("sonde", f"{_l(liters)} sur le reçu, {_l(measured)} mesurés par la sonde "
                                        f"(écart de {_l(gap)})"))
    return out


@dataclass(frozen=True)
class Usage:
    distance_km: float
    engine_hours: float | None   # None : pas de capteur de contact fiable
    idle_hours: float | None
    fuel_start_l: float | None
    fuel_end_l: float | None


def usage(samples: list[Sample], max_gap: timedelta = timedelta(minutes=10)) -> Usage:
    """Kilomètres, heures moteur et heures de ralenti sur une suite de messages.

    Un intervalle entre deux messages plus long que `max_gap` (balise éteinte, zone blanche)
    n'est pas compté comme du temps moteur.
    """
    pts = sorted(samples, key=lambda s: s.at)
    if len(pts) < 2:
        return Usage(0.0, None, None, None, None)
    miles = [s.mileage_km for s in pts if s.mileage_km is not None]
    if len(miles) >= 2 and miles[-1] >= miles[0]:
        distance = miles[-1] - miles[0]
    else:
        distance = sum(_haversine_km(a, b) for a, b in zip(pts, pts[1:]))
    with_engine = any(s.engine_on is not None for s in pts)
    engine = idle = 0.0
    for a, b in zip(pts, pts[1:]):
        dt = b.at - a.at
        if dt > max_gap or not a.engine_on:
            continue
        hours = dt.total_seconds() / 3600
        engine += hours
        if (a.speed_kmh or 0) <= 3:
            idle += hours
    fuels = [s.fuel_l for s in pts if s.fuel_l is not None]
    return Usage(distance, engine if with_engine else None, idle if with_engine else None,
                 fuels[0] if fuels else None, fuels[-1] if fuels else None)


@dataclass(frozen=True)
class ConsumptionCheck:
    expected_l: float
    used_l: float
    ratio: float          # 0.2 = 20 % au-dessus de l'attendu
    basis: str            # phrase décrivant le calcul


def expected_consumption(u: Usage, *, mode: str, l_100km: float | None, l_h: float | None) -> tuple[float, str] | None:
    """Carburant attendu sur la période, selon le mode de contrôle du véhicule.

    km       : litres aux 100 km × distance
    heure    : litres par heure × heures moteur (engins, groupes électrogènes)
    km_heure : litres aux 100 km × distance + litres par heure × heures de ralenti
    """
    km_part = f"{u.distance_km:,.0f} km".replace(",", " ")
    if mode == "heure":
        if not l_h or u.engine_hours is None:
            return None
        return l_h * u.engine_hours, f"{u.engine_hours:.1f} h moteur".replace(".", ",")
    if not l_100km:
        return None
    expected = l_100km * u.distance_km / 100
    if mode == "km_heure":
        if not l_h or u.idle_hours is None:
            # Sans capteur de contact ou sans référence au ralenti, le ralenti n'est pas mesurable :
            # le bilan est fait sur les km seuls et le dit, pour que le référent en tienne compte.
            return expected, f"{km_part}, ralenti non mesuré"
        return (expected + l_h * u.idle_hours,
                f"{km_part} et {u.idle_hours:.1f} h de ralenti".replace(".", ","))
    return expected, km_part


def check_consumption(u: Usage, declared_l: float, *, mode: str, l_100km: float | None,
                      l_h: float | None, rules: Rules) -> ConsumptionCheck | None:
    """Compare le carburant déclaré (reçus) à l'attendu. La variation de niveau mesurée par la
    sonde entre le début et la fin de la période est prise en compte quand elle existe."""
    exp = expected_consumption(u, mode=mode, l_100km=l_100km, l_h=l_h)
    if exp is None:
        return None
    expected, basis = exp
    used = declared_l
    if u.fuel_start_l is not None and u.fuel_end_l is not None:
        used = declared_l + u.fuel_start_l - u.fuel_end_l
    if expected <= 0 or declared_l < rules.consumption_min_l:
        return None
    ratio = used / expected - 1
    return ConsumptionCheck(expected, used, ratio, basis) if ratio > rules.fuel_gap_ratio else None


# -- Avances aux chauffeurs --------------------------------------------------------------------

@dataclass(frozen=True)
class Advance:
    id: UUID
    driver_id: UUID
    amount_fcfa: float
    given_on: date
    method: str = "especes"
    status: str = "en_attente"


@dataclass(frozen=True)
class AdvanceBalance:
    advanced: float
    justified: float
    open_items: list[tuple[Advance, float]]  # avances non entièrement justifiées, avec le reste

    @property
    def remaining(self) -> float:
        return max(0.0, self.advanced - self.justified)


COUNTED_ADVANCES = ("en_attente", "confirmee")


def advance_balance(advances: list[Advance], justified_fcfa: float) -> AdvanceBalance:
    """Rapproche avances et reçus validés, la plus ancienne avance étant justifiée en premier."""
    counted = sorted((a for a in advances if a.status in COUNTED_ADVANCES), key=lambda a: a.given_on)
    left = justified_fcfa
    open_items = []
    for a in counted:
        used = min(a.amount_fcfa, left)
        left -= used
        if a.amount_fcfa - used > 0:
            open_items.append((a, a.amount_fcfa - used))
    return AdvanceBalance(sum(a.amount_fcfa for a in counted), justified_fcfa, open_items)


def advance_reminder_stage(advance: Advance, today: date, rules: Rules) -> str | None:
    """Étape de relance d'une avance non justifiée : à J+N, puis tous les M jours."""
    late = (today - advance.given_on).days - rules.advance_justify_days
    if late < 0:
        return None
    return f"rappel:{late // max(1, rules.advance_reminder_every_days)}"
