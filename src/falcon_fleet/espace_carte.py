"""Espace client, page « Carte » : les véhicules du client en direct, d'après Wialon.

La page liste les véhicules côté serveur (lisible sans script), puis un petit script local
(Leaflet, servi par l'application) place les véhicules sur un fond de carte et relit leurs
positions toutes les 30 secondes. Seuls les véhicules du client (lus sous sa Row Level Security)
sont demandés à Wialon : le jeton d'un client ne sert jamais à montrer les unités d'un autre.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

log = logging.getLogger("falcon_fleet")

STATIC = Path(__file__).parent / "static"
ASSETS = {"leaflet.js": "text/javascript", "leaflet.css": "text/css", "carte.js": "text/javascript",
          "stations.js": "text/javascript"}
REFRESH_S = 30
CACHE_S = 20            # plusieurs onglets ouverts : un seul appel Wialon toutes les 20 s par client
MOVING_KMH = 3
STALE_MIN = 30          # sans nouvelle position depuis 30 min : « sans signal »


def tiles_url() -> str:
    return os.environ.get("MAP_TILES_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")


def tiles_attribution() -> str:
    return os.environ.get("MAP_TILES_ATTRIBUTION", "© contributeurs OpenStreetMap")


def satellite_url() -> str:
    return os.environ.get("MAP_SATELLITE_URL",
                          "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}")


def satellite_labels_url() -> str:
    """Noms des rues et des lieux posés sur l'image satellite (vide : sans noms)."""
    return os.environ.get("MAP_SATELLITE_LABELS_URL", "https://server.arcgisonline.com/ArcGIS/rest/services/"
                          "Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}")


def satellite_attribution() -> str:
    return os.environ.get("MAP_SATELLITE_ATTRIBUTION", "Imagerie © Esri, Maxar, Earthstar Geographics")


def _origin(url: str) -> str:
    scheme, _, rest = url.partition("://")
    host = rest.split("/", 1)[0].replace("{s}", "*")
    return f"{scheme}://{host}"


def _tiles_origin() -> str:
    origins = []
    for url in (tiles_url(), satellite_url(), satellite_labels_url()):
        if url and _origin(url) not in origins:
            origins.append(_origin(url))
    return " ".join(origins)


def csp() -> str:
    return ("default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; font-src 'self'; "
            f"img-src 'self' data: {_tiles_origin()}; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


CARTE = """{% extends "base" %}{% block title %}Carte{% endblock %}{% block crumb %}Carte en direct{% endblock %}
{% block head %}<link rel="stylesheet" href="{{ base }}/assets/leaflet.css">{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Carte en direct</h1><p>Position, kilométrage et carburant des véhicules d'après les balises, mis à jour toutes les {{ refresh }} secondes</p></div>
<div class="months"><span class="stamp" id="carte-stamp">{% if fetched %}Positions de {{ fetched }}{% endif %}</span></div></div>
{% if error %}<div class="flash err" role="alert">{{ error }}</div>{% endif %}
<div class="kpis compact">
<div class="kpi"><span class="label">En route</span><span class="value" id="n-route">{{ counts.route }}</span><span class="sub">vitesse au-dessus de {{ moving }} km/h</span></div>
<div class="kpi"><span class="label">À l'arrêt</span><span class="value" id="n-arret">{{ counts.arret }}</span><span class="sub">position reçue il y a moins de {{ stale }} min</span></div>
<div class="kpi {{ 'warning' if counts.signal }}"><span class="label">Sans signal</span><span class="value" id="n-signal">{{ counts.signal }}</span><span class="sub">pas de position depuis {{ stale }} min ou plus</span></div>
</div>
<div class="grid21">
<section class="panel mapbox"><div id="carte" data-feed="{{ base }}/carte.json" data-tiles="{{ tiles }}" data-attribution="{{ attribution }}" data-refresh="{{ refresh }}"
 data-satellite="{{ satellite }}" data-satellite-labels="{{ satellite_labels }}" data-satellite-attribution="{{ satellite_attribution }}"
 role="region" aria-label="Carte des véhicules"><noscript><p class="empty">Activez JavaScript pour voir la carte ; la liste ci-contre reste à jour à chaque rechargement.</p></noscript></div>
<div class="maplegend"><span><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2.5l7.5 18-7.5-4.2-7.5 4.2z"/></svg>En route : la flèche montre le sens de circulation</span>
<span><i class="arret">P</i>À l'arrêt, stationné</span><span><i class="signal">!</i>Sans signal depuis {{ stale }} min</span></div></section>
<section class="panel"><div class="panel-head"><h2>Véhicules</h2><span>{{ rows|length }} suivi{{ 's' if rows|length > 1 }}</span></div>
{% if rows %}<ul class="vlist" id="carte-list">{% for v in rows %}<li data-id="{{ v.id }}"><span class="dot {{ v.state }}"></span><div><b>{{ v.label }}</b>
<small>{{ v.driver or 'sans chauffeur attribué' }}</small><small class="vmeta">{{ v.meta }}</small></div><div class="vstate"><span class="chip {{ v.chip }}">{{ v.state_text }}</span><small>{{ v.when or 'aucune position' }}</small></div></li>{% endfor %}</ul>
{% else %}<p class="empty">Aucun véhicule relié à une balise. Contactez FALCON pour relier vos véhicules.</p>{% endif %}
</section></div>
<script src="{{ base }}/assets/leaflet.js"></script><script src="{{ base }}/assets/carte.js"></script>
{% endblock %}"""

STATES = {"route": ("En route", "info"), "arret": ("À l'arrêt", "good"), "signal": ("Sans signal", "warning"),
          "aucune": ("Aucune position", "muted")}


def _ago(at: datetime, now: datetime) -> str:
    minutes = int((now - at).total_seconds() // 60)
    if minutes < 1:
        return "à l'instant"
    if minutes < 60:
        return f"il y a {minutes} min"
    if minutes < 24 * 60:
        return f"il y a {minutes // 60} h {minutes % 60:02d}"
    return f"le {at.strftime('%d/%m à %H h %M')}"


def _num(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ")


def gauges(p, tank_capacity_l) -> tuple[str | None, str | None]:
    """Kilométrage actuel et carburant dans le réservoir (unités à capteur de niveau), en texte."""
    km = f"{_num(p.mileage_km)} km" if p and p.mileage_km else None
    fuel = None
    if p and p.fuel_l is not None:
        fuel = f"{_num(p.fuel_l)} L"
        capacity = float(tank_capacity_l or 0)
        if capacity > 0:
            fuel += f" ({min(100, round(p.fuel_l / capacity * 100))} %)"
    return km, fuel


def vehicle_states(vehicles: list[dict], drivers: list[dict], positions: dict, now: datetime, tz) -> list[dict]:
    """Une ligne par véhicule actif relié à Wialon : position, état et chauffeur attribué."""
    driver_of = {d["vehicle_id"]: d["full_name"] for d in drivers if d.get("active") and d.get("vehicle_id")}
    rows = []
    for v in vehicles:
        if not v.get("active") or not v.get("wialon_unit_id"):
            continue
        p = positions.get(int(v["wialon_unit_id"]))
        if p is None:
            state = "aucune"
        elif (now - p.at).total_seconds() > STALE_MIN * 60:
            state = "signal"
        elif p.speed_kmh > MOVING_KMH:
            state = "route"
        else:
            state = "arret"
        text, chip = STATES[state]
        km, fuel = gauges(p, v.get("tank_capacity_l"))
        if state == "route":
            text = f"En route · {round(p.speed_kmh)} km/h"
        rows.append({"id": str(v["id"]), "label": v["label"], "driver": driver_of.get(v["id"]), "state": state,
                     "state_text": text, "chip": chip,
                     "when": _ago(p.at, now) if p else None,
                     "lat": p.lat if p else None, "lon": p.lon if p else None,
                     "km": km, "fuel": fuel,
                     "meta": " · ".join(x for x in (km, f"carburant {fuel}" if fuel else None) if x),
                     "speed": round(p.speed_kmh) if p else None, "course": p.course if p else None,
                     "at": p.at.astimezone(tz).strftime("%d/%m/%Y %H:%M") if p else None})
    order = {"route": 0, "arret": 1, "signal": 2, "aucune": 3}
    return sorted(rows, key=lambda r: (order[r["state"]], r["label"]))


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """Routes de la carte. h : outils du routeur de l'espace (store, tenant_or_404, require, page,
    telemetry : fonction client → client Wialon ou None, cache : dictionnaire partagé)."""
    st = h.store

    def snapshot(t) -> tuple[list[dict], dict, str | None, datetime | None]:
        vehicles = st.vehicle_rows(t.id)
        units = [int(v["wialon_unit_id"]) for v in vehicles if v.get("active") and v.get("wialon_unit_id")]
        cached = h.cache.get(t.id)
        if cached and time.monotonic() - cached[0] < CACHE_S and cached[1] == units:
            return vehicles, cached[2], None, cached[3]
        client = h.telemetry(t) if h.telemetry else None
        if client is None:
            return vehicles, {}, "Le suivi Wialon de votre flotte n'est pas encore configuré : contactez FALCON.", None
        try:
            positions = client.positions(units)
        except Exception:
            log.exception("Positions Wialon indisponibles pour %s", t.slug)
            if cached:
                return vehicles, cached[2], "Wialon ne répond pas : dernières positions connues.", cached[3]
            return vehicles, {}, "Wialon ne répond pas pour le moment : réessayez dans une minute.", None
        fetched = datetime.now(timezone.utc)
        h.cache[t.id] = (time.monotonic(), units, positions, fetched)
        return vehicles, positions, None, fetched

    def build(t):
        vehicles, positions, error, fetched = snapshot(t)
        now = datetime.now(timezone.utc)
        rows = vehicle_states(vehicles, st.driver_rows(t.id), positions, now, t.tz)
        counts = {k: sum(1 for x in rows if x["state"] == k) for k in STATES}
        counts["signal"] += counts.pop("aucune")
        stamp = fetched.astimezone(t.tz).strftime("%H h %M") if fetched else None
        return rows, counts, error, stamp

    @r.get("/carte")
    def carte(request: Request, slug: str):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        rows, counts, error, stamp = build(t)
        return h.page("carte", request, t, user, page="carte", mois="", rows=rows, counts=counts, error=error,
                      fetched=stamp, refresh=REFRESH_S, moving=MOVING_KMH, stale=STALE_MIN, tiles=tiles_url(),
                      attribution=tiles_attribution(), satellite=satellite_url(),
                      satellite_labels=satellite_labels_url(), satellite_attribution=satellite_attribution(), csp=csp())

    @r.get("/carte.json")
    def carte_json(request: Request, slug: str):
        t = h.tenant_or_404(slug)
        h.require(request, t)
        rows, counts, error, stamp = build(t)
        return JSONResponse({"vehicles": rows, "counts": counts, "error": error, "fetched": stamp},
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    @r.get("/assets/{name}")
    def asset(slug: str, name: str):
        if name not in ASSETS:
            raise HTTPException(status_code=404)
        h.tenant_or_404(slug)
        return Response((STATIC / name).read_bytes(), media_type=ASSETS[name],
                        headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})
