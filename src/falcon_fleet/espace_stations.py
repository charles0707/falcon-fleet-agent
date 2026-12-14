"""Espace client, page « Stations carburant » : où les véhicules prennent leur carburant.

Chaque reçu de carburant porte la station lue sur le reçu (réseau, nom, lieu) et la position du véhicule
au moment du plein (Wialon). La page regroupe les pleins par station : nombre, litres, montant, véhicules ;
une carte place les pleins localisés. Le client peut imposer ses réseaux (ex. Afriq'Oil) : les pleins pris
ailleurs sont signalés ici et partent « à vérifier » chez le référent, sur Telegram.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from types import SimpleNamespace

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from . import stations
from .dashboard import Month
from .espace_carte import csp, satellite_attribution, satellite_labels_url, satellite_url, tiles_attribution, tiles_url

MESSAGES = {"reseaux": "Réseaux autorisés enregistrés : les prochains reçus sont contrôlés."}
OFF_CODES = ("station_hors_reseau", "station_inconnue")

STATIONS = """{% extends "base" %}{% from "period" import bar %}{% block title %}Stations carburant{% endblock %}{% block crumb %}Stations carburant{% endblock %}
{% block head %}<link rel="stylesheet" href="{{ base }}/assets/leaflet.css">{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Stations carburant</h1><p>Où les véhicules prennent leur carburant : station lue sur le reçu, position du véhicule au moment du plein (balise)</p></div>
{{ bar(month, today, kinds, base ~ '/stations') }}</div>
{% if locating %}<div class="flash ok" role="status">Recherche du lieu des pleins en cours (position Wialon, adresse OpenStreetMap) : actualisez la page dans une minute.</div>{% endif %}
<div class="kpis compact">
<div class="kpi"><span class="label">Pleins</span><span class="value">{{ fills|length }}</span><span class="sub">{{ number(liters) }} L · {{ fcfa(amount) }}</span></div>
<div class="kpi"><span class="label">Stations</span><span class="value">{{ groups|length }}</span><span class="sub">lieux de prise différents {{ month.noun }}</span></div>
{% if nets %}<div class="kpi {{ 'critical' if off_count else 'good' }}"><span class="label">Hors réseau</span><span class="value">{{ off_count }}</span><span class="sub">{% if off_count %}{{ number(off_liters) }} L pris hors de {{ nets|join(', ') }}{% else %}tous les pleins chez {{ nets|join(', ') }}{% endif %}</span></div>
{% else %}<div class="kpi"><span class="label">Réseaux autorisés</span><span class="value">—</span><span class="sub">aucun réseau imposé : toutes les stations sont acceptées</span></div>{% endif %}
<div class="kpi {{ 'warning' if unlocated else '' }}"><span class="label">Localisés</span><span class="value">{{ fills|length - unlocated }}</span><span class="sub">{% if unlocated %}{{ unlocated }} plein{{ 's' if unlocated > 1 }} sans position (véhicule sans balise, balise muette){% else %}tous placés sur la carte{% endif %}</span></div>
</div>

<div class="grid21">
<section class="panel mapbox"><div id="stations-map" data-points="{{ points }}" data-tiles="{{ tiles }}" data-attribution="{{ attribution }}"
 data-satellite="{{ satellite }}" data-satellite-labels="{{ satellite_labels }}" data-satellite-attribution="{{ satellite_attribution }}"
 role="region" aria-label="Carte des pleins"><noscript><p class="empty">Activez JavaScript pour voir la carte ; le tableau ci-dessous reste complet.</p></noscript></div>
<div class="maplegend"><span><i class="ok">L</i>Plein dans un réseau autorisé (ou aucun réseau imposé)</span><span><i class="off">!</i>Plein hors réseau</span><span>Position à l'heure du reçu, sinon au dernier arrêt avant l'envoi du reçu</span></div></section>
<section class="panel"><div class="panel-head"><h2>Réseaux autorisés</h2><span>{{ 'contrôle actif' if nets else 'aucun contrôle' }}</span></div>
{% if nets %}<p>{% for n in nets %}<span class="chip good">{{ n }}</span> {% endfor %}</p><p class="note">Un plein pris dans une autre station, ou dont la station n'est pas lisible sur le reçu, part « à vérifier » : le référent est prévenu sur Telegram avec les boutons Valider / Rejeter.</p>
{% else %}<p class="note">Indiquez les réseaux où vos chauffeurs doivent faire le plein (ex. Afriq'Oil) : les pleins pris ailleurs vous seront signalés.</p>{% endif %}
{% if user.role == 'gestion' %}<form method="post" action="{{ base }}/stations/reseaux" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label style="flex-basis:100%">Réseaux autorisés, séparés par des virgules<input name="reseaux" value="{{ nets|join(', ') }}" maxlength="300" placeholder="Afriq'Oil, Petroci"></label>
<button class="btn primary">Enregistrer</button></form>{% endif %}</section></div>

<section class="panel"><div class="panel-head"><h2>Par station</h2><a href="{{ base }}/stations.csv?mois={{ month.key }}">Télécharger les pleins (CSV)</a></div>
{% if groups %}<div class="tablewrap {{ 'long' if groups|length > 10 }}"><table><thead><tr><th>Station</th><th>Lieu</th>{% if nets %}<th>Réseau</th>{% endif %}<th class="num">Pleins</th><th class="num">Litres</th><th class="num">Montant</th><th>Véhicules</th><th>Dernier plein</th></tr></thead><tbody>
{% for g in groups %}<tr><td>{{ g.name }}</td><td class="wrap-text">{{ g.place or '—' }}{% if g.place and g.auto %}<br><small class="muted">d'après la position GPS</small>{% endif %}</td>
{% if nets %}<td>{% if g.network %}<span class="chip good">{{ g.network }}</span>{% else %}<span class="chip critical">hors réseau</span>{% endif %}</td>{% endif %}
<td class="num">{{ g.count }}</td><td class="num">{{ number(g.liters, 1) }}</td><td class="num">{{ fcfa(g.amount) }}</td>
<td class="wrap-text">{{ g.vehicles|join(', ') }}</td><td>{{ g.last.strftime('%d/%m/%Y') }}</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun reçu de carburant {{ month.noun }}.</p>{% endif %}</section>

{% if fills %}<section class="panel"><div class="panel-head"><h2>Détail des pleins</h2><span>{{ fills|length }} reçu{{ 's' if fills|length > 1 }}</span></div>
<div class="tablewrap {{ 'long' if fills|length > 12 }}"><table><thead><tr><th>Date</th><th>Véhicule</th><th>Station</th><th class="num">Litres</th><th class="num">Montant</th><th>Position</th><th></th></tr></thead><tbody>
{% for f in fills %}<tr><td>{{ f.day.strftime('%d/%m/%Y') }}{% if f.receipt_time %}<br><small class="muted">{{ f.receipt_time.strftime('%H:%M') }}</small>{% endif %}</td>
<td class="two">{{ f.vehicle_label or '—' }}<small>{{ f.driver_name or 'sans chauffeur' }}</small></td>
<td class="two">{{ f.name }}<small>{{ f.station_place or '' }}{% if f.station_place and f.station_place_source == 'osm' %} (GPS){% endif %}</small></td>
<td class="num">{{ number(f.liters, 1) if f.liters else '—' }}</td><td class="num">{{ fcfa(f.amount) if f.amount else '—' }}</td>
<td>{% if f.station_lat is not none %}<a href="https://www.openstreetmap.org/?mlat={{ f.station_lat }}&amp;mlon={{ f.station_lon }}#map=17/{{ f.station_lat }}/{{ f.station_lon }}" target="_blank" rel="noopener">Voir</a>{% if f.station_located == 'envoi' %} <small class="muted">approx.</small>{% endif %}{% else %}<span class="muted">—</span>{% endif %}</td>
<td>{% if f.off %}<span class="chip critical">{{ 'station non lue' if f.off == 'station_inconnue' else 'hors réseau' }}</span>{% elif f.status == 'a_verifier' %}<span class="chip warning">à vérifier</span>{% endif %}</td></tr>{% endfor %}</tbody></table></div></section>{% endif %}
<script src="{{ base }}/assets/leaflet.js"></script><script src="{{ base }}/assets/stations.js"></script>
{% endblock %}"""


def _off(fill: dict) -> str | None:
    codes = [a.get("code") for a in (fill.get("anomalies") or []) if isinstance(a, dict)]
    return next((c for c in OFF_CODES if c in codes), None)


def build(rows: list[dict], nets: list[str]) -> tuple[list[dict], list[dict]]:
    """Pleins enrichis (nom de station, hors réseau) et regroupement par station (réseau/nom + lieu)."""
    fills, groups = [], {}
    for r in rows:
        name = stations.label(r["station_brand"], r["vendor"])
        network = stations.network_of(nets, r["station_brand"], r["vendor"]) if nets else None
        fill = {**r, "name": name, "network": network, "off": _off(r)}
        fills.append(fill)
        key = (stations.fold(name), stations.fold(r["station_place"]))
        g = groups.setdefault(key, {"name": name, "place": r["station_place"], "network": network, "count": 0,
                                    "liters": 0.0, "amount": 0.0, "vehicles": [], "last": r["day"],
                                    "auto": r.get("station_place_source") == "osm"})
        g["count"] += 1
        g["auto"] = g["auto"] or r.get("station_place_source") == "osm"
        g["liters"] += r["liters"] or 0
        g["amount"] += r["amount"] or 0
        g["last"] = max(g["last"], r["day"])
        if r["vehicle_label"] and r["vehicle_label"] not in g["vehicles"]:
            g["vehicles"].append(r["vehicle_label"])
    ordered = sorted(groups.values(), key=lambda g: (-g["liters"], -g["count"], g["name"]))
    return fills, ordered


def points(fills: list[dict]) -> str:
    """Pleins localisés, pour la carte (JSON placé dans un attribut, échappé par le gabarit)."""
    return json.dumps([{"lat": f["station_lat"], "lon": f["station_lon"], "name": f["name"],
                        "place": f["station_place"] or "", "vehicle": f["vehicle_label"] or "",
                        "day": f"{f['day']:%d/%m/%Y}", "liters": f["liters"], "off": bool(f["off"]),
                        "approx": f["station_located"] == "envoi"}
                       for f in fills if f["station_lat"] is not None and f["station_lon"] is not None],
                      ensure_ascii=False)


def _cell(value) -> str:
    """Cellule CSV : le texte lu sur un reçu ne doit pas devenir une formule Excel (=, +, -, @)."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """Routes (h : store, tenant_or_404, require, check_csrf, page, headers)."""
    st = h.store

    def data(t, mois):
        today = datetime.now(t.tz).date()
        month = Month.parse(mois, today)
        nets = stations.networks(t.settings)
        fills, groups = build(st.station_fills(t.id, month.start, month.end, t.timezone), nets)
        return today, month, nets, fills, groups

    @r.get("/stations")
    def stations_page(request: Request, slug: str, mois: str | None = None):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        locating = h.locate(t) if getattr(h, "locate", None) else False
        today, month, nets, fills, groups = data(t, mois)
        off = [f for f in fills if f["off"] == "station_hors_reseau"]
        return h.page("stations", request, t, user, page="stations", mois=month.key, month=month, today=today,
                      nets=nets, fills=fills, groups=groups, points=points(fills), locating=locating,
                      liters=sum(f["liters"] or 0 for f in fills), amount=sum(f["amount"] or 0 for f in fills),
                      off_count=len(off), off_liters=sum(f["liters"] or 0 for f in off),
                      unlocated=sum(1 for f in fills if f["station_lat"] is None),
                      tiles=tiles_url(), attribution=tiles_attribution(), satellite=satellite_url(),
                      satellite_labels=satellite_labels_url(), satellite_attribution=satellite_attribution(), csp=csp())

    @r.get("/stations.csv")
    def stations_csv(request: Request, slug: str, mois: str | None = None):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        _, month, nets, fills, _ = data(t, mois)
        out = io.StringIO()
        out.write("﻿")
        w = csv.writer(out, delimiter=";")
        w.writerow(["Date", "Heure", "Véhicule", "Chauffeur", "Station", "Réseau", "Lieu", "Litres", "Montant (FCFA)",
                    "Latitude", "Longitude", "Position", "Contrôle"])
        for f in fills:
            w.writerow([f"{f['day']:%d/%m/%Y}", f"{f['receipt_time']:%H:%M}" if f["receipt_time"] else "",
                        _cell(f["vehicle_label"]), _cell(f["driver_name"]), _cell(f["name"]), _cell(f["station_brand"]),
                        _cell(f["station_place"]), str(f["liters"] or "").replace(".", ","), f"{f['amount'] or 0:.0f}",
                        f["station_lat"] if f["station_lat"] is not None else "",
                        f["station_lon"] if f["station_lon"] is not None else "",
                        {"recu": "heure du reçu", "envoi": "dernier arrêt avant l'envoi"}.get(f["station_located"], ""),
                        {"station_hors_reseau": "hors réseau", "station_inconnue": "station non lue"}.get(f["off"], "")])
        st.audit(t.id, user["actor"], "export_stations", "tenant", t.id, {"mois": month.key})
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={**h.headers, "Content-Disposition":
                                 f'attachment; filename="stations-{t.slug}-{month.key}.csv"'})

    @r.post("/stations/reseaux")
    def save_networks(request: Request, slug: str, csrf: str = Form(""), reseaux: str = Form("")):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        h.check_csrf(user, csrf)
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        names = stations.networks({"fuel_networks": reseaux[:300]})
        st.set_fuel_networks(t.id, names)
        st.audit(t.id, user["actor"], "reseaux_carburant", "tenant", t.id, {"reseaux": names})
        return RedirectResponse(f"/espace/{slug}/stations?ok=reseaux", status_code=303)
