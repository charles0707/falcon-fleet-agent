"""Adresse d'une position GPS (géocodage inverse OpenStreetMap / Nominatim).

Sert à nommer le lieu d'un plein quand le reçu ne l'indique pas : quartier et commune, et le nom de la
station quand OpenStreetMap en connaît une à cet endroit. Seules les coordonnées sont envoyées.
Règles d'usage de Nominatim : au plus une requête par seconde, un User-Agent qui nomme l'application,
résultats gardés en base (chaque plein n'est cherché qu'une fois).
"""

from __future__ import annotations

import logging
import os
import threading
import time as clock

import httpx

log = logging.getLogger("falcon_fleet")

DEFAULT_URL = "https://nominatim.openstreetmap.org/reverse"
USER_AGENT = "FalconFleetAgent/1.0 (gestion de flotte)"
MIN_INTERVAL_S = 1.1
AREA_KEYS = ("neighbourhood", "quarter", "suburb", "hamlet")
TOWN_KEYS = ("city_district", "city", "town", "village", "municipality", "county")


def place_from(data: dict) -> str | None:
    """Lieu lisible depuis une réponse Nominatim (format jsonv2) : « [station ·] quartier, commune »."""
    if not isinstance(data, dict) or data.get("error"):
        return None
    address = data.get("address") or {}
    parts: list[str] = []
    for keys in (AREA_KEYS, TOWN_KEYS):
        value = next((address[k] for k in keys if address.get(k)), None)
        if value and value not in parts:
            parts.append(value)
    if not parts and address.get("road"):
        parts.append(address["road"])
    text = ", ".join(parts)
    if data.get("category") == "amenity" and data.get("type") == "fuel":
        station = data.get("name") or address.get("amenity") or (data.get("extratags") or {}).get("brand")
        if station:
            text = f"{station} · {text}" if text else station
    return text[:120] or None


class Nominatim:
    def __init__(self, url: str | None = None, http: httpx.Client | None = None):
        self.url = url or os.environ.get("GEOCODE_URL") or DEFAULT_URL
        self.http = http or httpx.Client(timeout=8, headers={"User-Agent": USER_AGENT})
        self._lock = threading.Lock()
        self._last = 0.0

    def place(self, lat: float, lon: float) -> str | None:
        """Lieu de la position, None si OpenStreetMap ne connaît rien d'utile. Lève en cas d'erreur réseau."""
        with self._lock:   # une requête par seconde au plus, tous clients confondus
            wait = self._last + MIN_INTERVAL_S - clock.monotonic()
            if wait > 0:
                clock.sleep(wait)
            try:
                r = self.http.get(self.url, params={"format": "jsonv2", "lat": f"{lat:.6f}", "lon": f"{lon:.6f}",
                                                    "zoom": 18, "addressdetails": 1, "accept-language": "fr"})
            finally:
                self._last = clock.monotonic()
        r.raise_for_status()
        return place_from(r.json())


_default: Nominatim | None = None


def default() -> Nominatim | None:
    """Géocodeur partagé ; GEOCODE_URL=off le coupe."""
    global _default
    if os.environ.get("GEOCODE_URL", "").lower() == "off":
        return None
    if _default is None:
        _default = Nominatim()
    return _default
