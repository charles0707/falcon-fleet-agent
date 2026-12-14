"""Lieux de prise de carburant : réseau de la station, contrôle des réseaux autorisés par le client,
position du véhicule au moment du plein.

Le réseau et le lieu sont lus sur le reçu (station_brand, station_place) ; la position vient de Wialon :
à l'heure imprimée sur le reçu quand elle est lisible, sinon au dernier arrêt du véhicule avant l'envoi
de la photo (reçus manuscrits sans heure). Réseaux autorisés : tenants.settings.fuel_networks.
Quand le reçu n'indique pas le lieu, il est déduit de la position (adresse OpenStreetMap, geocode.py) ;
les pleins enregistrés sans position sont repris depuis l'historique Wialon (locate_pending).
"""

from __future__ import annotations

import logging
import math
import re
import threading
import time as clock
import unicodedata
from datetime import date, datetime, time, timedelta

from .controls import Anomaly, Sample

# Arrêt : vitesse au plus 3 km/h (bruit GPS à l'arrêt).
STOP_KMH = 3
# Reçu sans heure : on cherche le dernier arrêt dans l'heure et demie qui précède l'envoi de la photo.
SENT_LOOKBACK = timedelta(minutes=90)
# Deux pleins à moins de 120 m l'un de l'autre sont pris à la même station : le lieu déjà trouvé sert.
SAME_PLACE_M = 120
LOCATE_BATCH = 30            # pleins localisés par passage (OpenStreetMap : une requête par seconde)
LOCATE_RETRY_S = 900         # page Stations : un passage au plus tous les quart d'heure par client

log = logging.getLogger("falcon_fleet")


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


def position_for(client, unit_id: int, tz, spent_on: date | None, receipt_time: time | None,
                 sent_at: datetime | None, window_minutes: int) -> tuple[tuple[float, float] | None, str | None]:
    """Où le véhicule était au moment du plein : à l'heure du reçu (± fenêtre), sinon au dernier arrêt
    avant l'envoi de la photo. ((lat, lon), « recu » | « envoi ») ou (None, None)."""
    timed = bool(spent_on and receipt_time)
    at = datetime.combine(spent_on, receipt_time, tz) if timed else sent_at
    if at is None:
        return None, None
    window = timedelta(minutes=window_minutes)
    start, end = (at - window, at + window) if timed else (at - SENT_LOOKBACK, at)
    point = stop_position(client.samples(unit_id, start, end), at, before_only=not timed)
    return (point, "recu" if timed else "envoi") if point else (None, None)


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat = math.radians((a[0] + b[0]) / 2)
    dy = (a[0] - b[0]) * 111_320
    dx = (a[1] - b[1]) * 111_320 * math.cos(lat)
    return math.hypot(dx, dy)


def locate_pending(store, client, geocoder, tenant, limit: int = LOCATE_BATCH) -> int:
    """Complète les pleins sans position (historique Wialon) ou sans lieu (adresse OpenStreetMap de la
    position, ou lieu d'un plein déjà connu à moins de 120 m). Un essai par plein et par jour au plus.
    Renvoie le nombre de pleins complétés."""
    done = 0
    known = [((r["station_lat"], r["station_lon"]), r["station_place"]) for r in store.fuel_places(tenant.id)]
    for row in store.fuel_to_locate(tenant.id, limit):
        point = (row["station_lat"], row["station_lon"]) if row["station_lat"] is not None else None
        located, place, source = row["station_located"], None, None
        try:
            if point is None and client is not None and row["wialon_unit_id"]:
                point, located = position_for(client, row["wialon_unit_id"], tenant.tz, row["spent_on"],
                                              row["receipt_time"], row["created_at"],
                                              tenant.rules.receipt_window_minutes)
            if point is not None and not row["station_place"]:
                near = min(known, key=lambda k: distance_m(point, k[0]), default=None)
                if near and distance_m(point, near[0]) <= SAME_PLACE_M:
                    place, source = near[1], "osm"
                elif geocoder is not None:
                    place = geocoder.place(*point)
                    source = "osm" if place else None
                if place:
                    known.append((point, place))
        except Exception:
            log.exception("Lieu du plein introuvable pour l'instant (%s, %s)", tenant.slug, row["id"])
        store.set_station_location(tenant.id, row["id"], point, located, place, source)
        done += bool(point and (place or row["station_place"]))
    return done


_running: set = set()
_running_lock = threading.Lock()


def page_locate(store, client, geocoder, tenant, memo: dict) -> bool:
    """Ouverture de la page Stations : localise en arrière-plan les pleins à compléter. Vrai si un passage
    tourne (la page invite à l'actualiser)."""
    with _running_lock:
        if tenant.id in _running:
            return True
        if clock.monotonic() - memo.get(tenant.id, -LOCATE_RETRY_S) < LOCATE_RETRY_S:
            return False
        memo[tenant.id] = clock.monotonic()
    if not store.fuel_to_locate(tenant.id, 1):
        return False
    with _running_lock:
        _running.add(tenant.id)

    def run():
        try:
            n = locate_pending(store, client, geocoder, tenant)
            log.info("Stations : %d pleins localisés (%s)", n, tenant.slug)
        except Exception:
            log.exception("Localisation des pleins en échec (%s)", tenant.slug)
        finally:
            with _running_lock:
                _running.discard(tenant.id)

    threading.Thread(target=run, name=f"stations-{tenant.slug}", daemon=True).start()
    return True
