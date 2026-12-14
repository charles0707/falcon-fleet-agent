"""Lieux de prise de carburant : réseau de la station, contrôle des réseaux autorisés par le client,
position du véhicule au moment du plein.

Le réseau et le lieu sont lus sur le reçu (station_brand, station_place) ; la position vient de Wialon :
à l'heure imprimée sur le reçu quand elle est lisible, sinon au dernier arrêt du véhicule avant l'envoi
de la photo (reçus manuscrits sans heure). Réseaux autorisés : tenants.settings.fuel_networks.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta

from .controls import Anomaly, Sample

# Arrêt : vitesse au plus 3 km/h (bruit GPS à l'arrêt).
STOP_KMH = 3
# Reçu sans heure : on cherche le dernier arrêt dans l'heure et demie qui précède l'envoi de la photo.
SENT_LOOKBACK = timedelta(minutes=90)


def fold(text: str | None) -> str:
    """Minuscules, sans accents ni ponctuation : « Afriq'Oil » et « AFRIQ OIL » donnent « afriqoil »."""
    t = unicodedata.normalize("NFD", (text or "").lower())
    return re.sub(r"[^a-z0-9]", "", "".join(c for c in t if unicodedata.category(c) != "Mn"))


def networks(settings: dict) -> list[str]:
    raw = settings.get("fuel_networks") or []
    if isinstance(raw, str):
        raw = raw.split(",")
    return [n.strip() for n in raw if isinstance(n, str) and len(fold(n)) >= 3]


def network_of(names: list[str], brand: str | None, vendor: str | None) -> str | None:
    """Réseau autorisé reconnu dans l'en-tête du reçu, sinon None."""
    seen = fold(brand) + " " + fold(vendor)
    return next((n for n in names if fold(n) in seen), None)


def check_network(settings: dict, brand: str | None, vendor: str | None) -> list[Anomaly]:
    """Client qui impose ses réseaux : un plein pris ailleurs, ou dont la station n'est pas lisible,
    est à vérifier."""
    names = networks(settings)
    if not names or network_of(names, brand, vendor):
        return []
    allowed = ", ".join(names)
    if not (fold(brand) or fold(vendor)):
        return [Anomaly("station_inconnue", f"station non lisible sur le reçu (réseaux autorisés : {allowed})")]
    return [Anomaly("station_hors_reseau", f"plein pris chez {label(brand, vendor)}, hors des réseaux "
                                           f"autorisés ({allowed})")]


def label(brand: str | None, vendor: str | None) -> str:
    """Nom affiché de la station : le réseau, et le nom complet s'il apporte quelque chose."""
    if brand and vendor and fold(brand) in fold(vendor):
        return vendor
    return " · ".join(x for x in (brand, vendor) if x) or "Station non lue"


def stop_position(samples: list[Sample], at: datetime, *, before_only: bool = False) -> tuple[float, float] | None:
    """Position du véhicule au moment du plein : l'arrêt le plus proche de `at` (avant `at` seulement
    pour un reçu sans heure), à défaut le point le plus proche."""
    pts = [s for s in samples if s.lat is not None and s.lon is not None and (not before_only or s.at <= at)]
    if not pts:
        return None
    stops = [s for s in pts if s.speed_kmh is not None and s.speed_kmh <= STOP_KMH]
    best = min(stops or pts, key=lambda s: abs((s.at - at).total_seconds()))
    return round(best.lat, 6), round(best.lon, 6)
