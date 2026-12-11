"""Espace client, page « Affectations » : qui a conduit quel véhicule, et sur quelle période.

L'historique est tenu par la base (table driver_assignments, alimentée à chaque changement de véhicule
d'un chauffeur, quel que soit le chemin : Gestion > Chauffeurs, changement confirmé depuis Telegram…).
La page montre la période choisie (jour, semaine, mois) : affectations en cours, chronologie par
véhicule, historique détaillé avec les kilomètres relevés et les dépenses comptées pendant chaque
affectation, filtres par véhicule et par chauffeur, export CSV. Un utilisateur Gestion peut ajouter une
période passée (avant la mise en service de l'historique, ou oubliée).
"""

from __future__ import annotations

import csv
import io
import logging
import time as clock
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import badges_wialon
from .dashboard import Month

log = logging.getLogger("falcon_fleet")

SOURCES = {"reprise": "Reprise (début estimé)", "espace": "Espace client", "telegram": "Changement confirmé",
           "periode": "Ajoutée après coup", "admin": "FALCON", "wialon": "Badge Wialon",
           "garde": "Prise du véhicule"}
COLORS = 6

MESSAGES = {
    "periode_ajoutee": "Période ajoutée à l'historique des affectations.",
    "periode_retiree": "Période retirée de l'historique.",
    "badge_relie": "Badge Wialon enregistré : ses prises de poste apparaissent dans l'historique.",
}
ERRORS = {
    "periode_dates": "Dates incomplètes ou incohérentes : la fin doit suivre le début, et ne pas dépasser aujourd'hui.",
    "periode_chevauchement": "Ce chauffeur avait déjà un véhicule sur une partie de cette période : "
                             "vérifiez l'historique avant d'ajouter.",
    "periode_inconnue": "Chauffeur ou véhicule introuvable.",
}

AFFECTATIONS = """{% extends "base" %}{% from "period" import bar %}{% block title %}Affectations{% endblock %}{% block crumb %}Affectations{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Affectations des véhicules</h1><p>Qui a conduit quel véhicule, et sur quelle période</p></div>
<div class="months">{{ bar(month, today, kinds, base ~ '/affectations', extra) }}
<a class="btn primary" href="{{ base }}/affectations.csv?mois={{ month.key }}{{ extra }}">Télécharger (CSV)</a></div></div>
{% if badge_error %}<div class="flash err" role="alert">{{ badge_error }}</div>{% endif %}
<div class="kpis compact">
<div class="kpi {{ 'good' if assigned == active_vehicles else 'warning' }}"><span class="label">Véhicules avec chauffeur</span><span class="value">{{ assigned }} / {{ active_vehicles }}</span><span class="sub">aujourd'hui</span></div>
<div class="kpi {{ 'warning' if idle_drivers else '' }}"><span class="label">Chauffeurs sans véhicule</span><span class="value">{{ idle_drivers|length }}</span><span class="sub">{{ idle_drivers|join(', ') if idle_drivers else 'tous les chauffeurs actifs ont un véhicule' }}</span></div>
<div class="kpi"><span class="label">Changements</span><span class="value">{{ changes }}</span><span class="sub">nouvelles affectations {{ month.noun }}</span></div>
<div class="kpi"><span class="label">Véhicules partagés</span><span class="value">{{ shared }}</span><span class="sub">conduits par plusieurs chauffeurs {{ month.noun }}</span></div>
</div>

<section class="panel"><form method="get" action="{{ base }}/affectations" class="formrow filters"><input type="hidden" name="mois" value="{{ month.key }}">
<label>Véhicule<select name="vehicule"><option value="">Tous les véhicules</option>{% for v in vehicles %}<option value="{{ v.id }}" {{ 'selected' if v.id|string == f_vehicle }}>{{ v.label }}</option>{% endfor %}</select></label>
<label>Chauffeur<select name="chauffeur"><option value="">Tous les chauffeurs</option>{% for d in drivers %}<option value="{{ d.id }}" {{ 'selected' if d.id|string == f_driver }}>{{ d.full_name }}{{ '' if d.active else ' (inactif)' }}</option>{% endfor %}</select></label>
<button class="btn primary">Afficher</button>{% if f_vehicle or f_driver %}<a class="btn" href="{{ base }}/affectations?mois={{ month.key }}">Tout afficher</a>{% endif %}</form></section>

<div class="grid21">
<section class="panel"><div class="panel-head"><h2>Chronologie</h2><span>{{ month.label }}</span></div>
{% if lanes %}<div class="gantt" role="img" aria-label="Chronologie des affectations par véhicule (détail dans le tableau Historique)">
{% for lane in lanes %}<div class="row"><b title="{{ lane.label }}">{{ lane.label }}</b><div class="lane">
{% for b in lane.badges %}<span class="seg badge" style="left:{{ b.left }}%;width:{{ b.width }}%" title="{{ b.title }}"></span>{% endfor %}
{% for s in lane.segs %}<a class="seg {{ s.css }}" style="left:{{ s.left }}%;width:{{ s.width }}%" href="{{ base }}/affectations?mois={{ month.key }}&amp;chauffeur={{ s.driver_id }}" title="{{ s.title }}">{{ s.name }}</a>{% endfor %}
{% if future %}<span class="future" style="width:{{ future }}%" aria-hidden="true"></span>{% endif %}</div></div>{% endfor %}
<div class="scale"><span></span><div><span>{{ scale[0] }}</span><span>{{ scale[1] }}</span><span>{{ scale[2] }}</span></div></div></div>
{% if badges %}<p class="note"><span class="badge-key"></span> trait fin : prises de poste réelles lues par badge dans Wialon.</p>{% endif %}
{% else %}<p class="empty">Aucune affectation enregistrée {{ month.noun }}{{ ' pour ce filtre' if f_vehicle or f_driver }}.</p>{% endif %}</section>

<section class="panel"><div class="panel-head"><h2>Aujourd'hui</h2><span>qui conduit quoi</span></div>
{% if current %}<div class="tablewrap"><table><thead><tr><th>Véhicule · chauffeur</th><th>Depuis</th></tr></thead><tbody>
{% for a in current %}<tr><td class="two"><a href="{{ base }}/affectations?mois={{ month.key }}&amp;vehicule={{ a.vehicle_id }}">{{ a.vehicle_label }}</a><small><a href="{{ base }}/affectations?mois={{ month.key }}&amp;chauffeur={{ a.driver_id }}">{{ a.driver_name }}</a></small></td>
<td class="two">{{ a.since }}<small>{{ a.duration }}</small></td></tr>{% endfor %}
{% for v in free_vehicles %}<tr><td>{{ v }}</td><td><span class="chip warning">sans chauffeur</span></td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun chauffeur affecté pour le moment.</p>{% endif %}</section>
</div>

<section class="panel" id="garde"><div class="panel-head"><h2>Garde des véhicules</h2><span>prise et remise des clés déclarées sur Telegram, photo du tableau de bord à l'appui</span></div>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Clés en ce moment</th><th>Depuis</th><th class="num">Compteur à la prise</th></tr></thead><tbody>
{% for k in keys_now %}<tr><td>{{ k.vehicle_label }}</td><td>{% if k.driver_name %}<b>{{ k.driver_name }}</b>{% elif k.returned_to == 'gestionnaire' %}{{ manager }}{% else %}<span class="muted">aucun chauffeur</span>{% endif %}</td>
<td>{{ k.since or '—' }}{% if k.duration %}<small class="muted"> · {{ k.duration }}</small>{% endif %}</td><td class="num">{{ number(k.taken_km) if k.taken_km else '—' }}</td></tr>{% endfor %}</tbody></table></div>
{% if custody %}<details {{ 'open' if custody|length <= 12 }}><summary>{{ custody|length }} prise{{ 's' if custody|length > 1 }} de véhicule {{ month.noun }}</summary>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Chauffeur</th><th>Pris le</th><th>Remis le</th><th>Remis à</th><th class="num">Km parcourus</th></tr></thead><tbody>
{% for k in custody %}<tr><td>{{ k.vehicle_label }}</td><td>{{ k.driver_name }}</td><td>{{ k.taken_text }}</td>
<td>{% if k.open %}<span class="chip info">sous sa garde</span>{% else %}{{ k.returned_text }}{% endif %}</td>
<td>{% if k.returned_to == 'chauffeur' %}{{ k.to_name }}{% elif k.returned_to == 'gestionnaire' %}{{ manager }}{% elif k.returned_to == 'automatique' %}<span class="chip warning" title="{{ k.note or '' }}">remise non déclarée</span>{% endif %}</td>
<td class="num">{{ number(k.km) if k.km is not none else '—' }}</td></tr>{% endfor %}</tbody></table></div></details>{% endif %}
<p class="note">Tant que la remise n'est pas déclarée, le véhicule reste sous la garde du chauffeur : kilomètres, carburant, amendes et dommages lui sont imputés.</p></section>

<section class="panel" id="historique"><div class="panel-head"><h2>Historique</h2><span>kilomètres et dépenses comptés sur la part de chaque affectation comprise dans la période</span></div>
{% if rows %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Chauffeur</th><th>Du</th><th>Au</th><th class="num">Durée</th><th class="num">Km relevés</th><th class="num">Dépenses</th><th class="num">Carburant</th><th>Origine</th>{% if user.role == 'gestion' %}<th></th>{% endif %}</tr></thead><tbody>
{% for a in rows %}<tr><td><a href="{{ base }}/affectations?mois={{ month.key }}&amp;vehicule={{ a.vehicle_id }}">{{ a.vehicle_label }}</a></td>
<td><a href="{{ base }}/affectations?mois={{ month.key }}&amp;chauffeur={{ a.driver_id }}">{{ a.driver_name }}</a></td>
<td>{{ a.start_text }}</td><td>{% if a.open %}<span class="chip info">en cours</span>{% else %}{{ a.end_text }}{% endif %}</td>
<td class="num">{{ a.duration }}</td><td class="num">{{ number(a.km) if a.km is not none else '—' }}</td>
<td class="num">{{ fcfa(a.amount) if a.amount else '—' }}</td><td class="num">{{ (number(a.liters) ~ ' L') if a.liters else '—' }}</td>
<td><small class="muted" title="{{ a.actor or '' }}">{{ sources.get(a.source, a.source) }}</small></td>
{% if user.role == 'gestion' %}<td>{% if a.source == 'periode' %}<form method="post" action="{{ base }}/affectations/{{ a.id }}/retirer?mois={{ month.key }}"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Retirer</button></form>{% endif %}</td>{% endif %}</tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucune affectation {{ month.noun }}{{ ' pour ce filtre' if f_vehicle or f_driver }}.</p>{% endif %}
<p class="note">Km relevés : écart entre les compteurs photographiés par les chauffeurs pendant l'affectation (deux relevés au moins). Dépenses : reçus enregistrés ou validés sur le véhicule pendant l'affectation.</p></section>

<section class="panel" id="badges"><div class="panel-head"><h2>Prises de poste par badge</h2><span>lues dans Wialon{% if badge_drivers %} · {{ badge_drivers }} chauffeur{{ 's' if badge_drivers > 1 }} relié{{ 's' if badge_drivers > 1 }} à un badge{% endif %}</span></div>
{% if badges %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Chauffeur</th><th>Prise de poste</th><th>Fin</th><th class="num">Durée</th></tr></thead><tbody>
{% for b in badges[:200] %}<tr><td>{{ b.vehicle_label }}</td><td>{{ b.driver_name }}</td><td>{{ b.start_text }}</td><td>{% if b.open %}<span class="chip info">badge en place</span>{% else %}{{ b.end_text }}{% endif %}</td><td class="num">{{ b.duration }}</td></tr>{% endfor %}</tbody></table></div>
{% elif badge_drivers %}<p class="empty">Aucune prise de poste par badge {{ month.noun }}{{ ' pour ce filtre' if f_vehicle or f_driver }}.</p>
{% else %}<p class="empty">Aucun chauffeur n'est encore relié à un badge Wialon.{% if user.role == 'gestion' %} Reliez-les ci-dessous.{% endif %}</p>{% endif %}
<p class="note">Quand un chauffeur badge sur un autre véhicule que le sien, son affectation change à l'heure du badge (origine « Badge Wialon »). Retirer le badge ne retire pas l'affectation.</p>
{% if user.role == 'gestion' and wialon_choices is not none %}<details {{ 'open' if not badge_drivers }}><summary>Relier les chauffeurs aux badges Wialon</summary>
{% if wialon_choices %}<div class="tablewrap"><table><thead><tr><th>Chauffeur</th><th>Badge Wialon</th><th></th></tr></thead><tbody>
{% for d in drivers if d.active %}{% set f = 'b-' ~ d.id %}<tr><td>{{ d.full_name }}</td><td><select form="{{ f }}" name="badge" aria-label="Badge Wialon de {{ d.full_name }}"><option value="">Aucun badge</option>{% for w in wialon_choices %}<option value="{{ w.resource_id }}:{{ w.id }}" {{ 'selected' if d.wialon_driver_id == w.id and d.wialon_resource_id == w.resource_id }}>{{ w.name }}{{ ' · ' ~ w.code if w.code }}</option>{% endfor %}</select></td>
<td><form id="{{ f }}" method="post" action="{{ base }}/affectations/badges/{{ d.id }}?mois={{ month.key }}"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Enregistrer</button></form></td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun chauffeur Wialon trouvé pour vos véhicules. FALCON peut indiquer la ressource Wialon de vos chauffeurs.</p>{% endif %}</details>{% endif %}</section>

{% if user.role == 'gestion' %}<section class="panel"><div class="panel-head"><h2>Ajouter une période passée</h2><span>avant la mise en service de l'historique, ou oubliée</span></div>
<form method="post" action="{{ base }}/affectations" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="mois" value="{{ month.key }}">
<label>Chauffeur<select name="driver_id" required>{% for d in drivers %}<option value="{{ d.id }}" {{ 'selected' if d.id|string == f_driver }}>{{ d.full_name }}</option>{% endfor %}</select></label>
<label>Véhicule<select name="vehicle_id" required>{% for v in vehicles %}<option value="{{ v.id }}" {{ 'selected' if v.id|string == f_vehicle }}>{{ v.label }}</option>{% endfor %}</select></label>
<label>Du<input name="du" type="date" max="{{ today.isoformat() }}" required></label>
<label>Au (inclus)<input name="au" type="date" max="{{ today.isoformat() }}" required></label>
<button class="btn primary">Ajouter</button></form>
<p class="note">Les changements de véhicule faits dans <a href="{{ base }}/gestion/chauffeurs">Gestion &gt; Chauffeurs</a> ou confirmés depuis Telegram s'ajoutent tout seuls à l'historique.</p></section>{% endif %}
{% endblock %}"""


def duration_text(delta: timedelta) -> str:
    hours = int(delta.total_seconds() // 3600)
    if hours < 1:
        return "moins d'1 h"
    if hours < 24:
        return f"{hours} h"
    d, h = divmod(hours, 24)
    return f"{d} j" + (f" {h} h" if h and d < 7 else "")


def _when(dt: datetime, tz) -> str:
    local = dt.astimezone(tz)
    return f"{local:%d/%m/%Y}" if local.time() == time(0) else f"{local:%d/%m/%Y %H:%M}"


def window(month: Month, tz) -> tuple[datetime, datetime]:
    return (datetime.combine(month.start, time(0), tz),
            datetime.combine(month.end + timedelta(days=1), time(0), tz))


def lanes(rows: list[dict], start: datetime, end: datetime, now: datetime, palette: dict,
          badges: list[dict] = ()) -> list[dict]:
    """Une ligne par véhicule ; chaque affectation y est un segment placé en % de la période, les prises de
    poste par badge un trait fin en bas de la ligne."""
    span = (end - start).total_seconds()
    out: dict = {}
    for b in badges:
        lo, hi = max(b["started_at"], start), min(b["ended_at"] or now, end)
        if hi <= lo:
            continue
        left = (lo - start).total_seconds() / span * 100
        lane = out.setdefault(b["vehicle_id"], {"label": b["vehicle_label"], "segs": [], "badges": []})
        lane["badges"].append({"left": f"{left:.2f}",
                               "width": f"{min(max((hi - lo).total_seconds() / span * 100, 0.4), 100 - left):.2f}",
                               "title": f"Badge {b['driver_name']} · {b['start_text']} → "
                                        f"{'en place' if b['open'] else b['end_text']}"})
    for a in rows:
        lo, hi = max(a["started_at"], start), min(a["ended_at"] or now, end)
        if hi <= lo:
            continue
        left = (lo - start).total_seconds() / span * 100
        width = max((hi - lo).total_seconds() / span * 100, 0.6)
        lane = out.setdefault(a["vehicle_id"], {"label": a["vehicle_label"], "segs": [], "badges": []})
        lane["segs"].append({"left": f"{left:.2f}", "width": f"{min(width, 100 - left):.2f}",
                             "name": a["driver_name"], "driver_id": a["driver_id"],
                             "css": f"c{palette[a['driver_id']] % COLORS}",
                             "title": f"{a['driver_name']} · {a['vehicle_label']} · {a['start_text']} → "
                                      f"{'en cours' if a['open'] else a['end_text']}"})
    return sorted(out.values(), key=lambda x: x["label"])


def build(st, t, month: Month, now: datetime, f_vehicle: UUID | None, f_driver: UUID | None) -> dict:
    tz = t.tz
    start, end = window(month, tz)
    rows = []
    for a in st.assignments(t.id, start, end, t.timezone):
        if (f_vehicle and a["vehicle_id"] != f_vehicle) or (f_driver and a["driver_id"] != f_driver):
            continue
        km = (float(a["km_max"]) - float(a["km_min"])) if a["readings"] and a["readings"] >= 2 else None
        rows.append({**a, "open": a["ended_at"] is None, "start_text": _when(a["started_at"], tz),
                     "end_text": _when(a["ended_at"], tz) if a["ended_at"] else "",
                     "duration": duration_text((a["ended_at"] or now) - a["started_at"]), "km": km,
                     "amount": float(a["amount"]) if a["amount"] else None,
                     "liters": float(a["liters"]) if a["liters"] else None})
    rows.sort(key=lambda a: (a["vehicle_label"], a["started_at"]))
    badges = [{**b, "open": b["ended_at"] is None, "start_text": _when(b["started_at"], tz),
               "end_text": _when(b["ended_at"], tz) if b["ended_at"] else "",
               "duration": duration_text((b["ended_at"] or now) - b["started_at"])}
              for b in st.badge_sessions(t.id, start, end)
              if not ((f_vehicle and b["vehicle_id"] != f_vehicle) or (f_driver and b["driver_id"] != f_driver))]
    order = sorted({(a["driver_name"], a["driver_id"]) for a in rows})
    palette = {d: i for i, (_, d) in enumerate(order)}
    shown_end = min(end, now)
    future = max(0.0, (end - now).total_seconds() / (end - start).total_seconds() * 100) if end > now else 0
    mid = start + (end - start) / 2
    changes = sum(1 for a in rows if a["started_at"] >= start and a["source"] != "reprise")
    per_vehicle: dict = {}
    for a in rows:
        per_vehicle.setdefault(a["vehicle_id"], set()).add(a["driver_id"])
    return {"rows": rows, "lanes": lanes(rows, start, end, now, palette, badges), "badges": badges, "future": f"{future:.2f}" if future else "",
            "scale": [f"{start:%d/%m}", f"{mid:%d/%m}" if month.kind != "jour" else "12 h",
                      f"{(end - timedelta(seconds=1)):%d/%m}" if month.kind != "jour" else "24 h"],
            "changes": changes, "shared": sum(1 for s in per_vehicle.values() if len(s) > 1), "shown_end": shown_end}


def custody_view(st, t, month: Month, now: datetime, vehicles: list[dict], f_vehicle, f_driver):
    """Prises et remises des clés de la période, et qui a les clés de chaque véhicule en ce moment."""
    tz = t.tz
    start, end = window(month, tz)
    log, last = [], {}
    for k in st.custody_log(t.id, start, end):
        last.setdefault(k["vehicle_id"], k)            # trié du plus récent au plus ancien
        if (f_vehicle and k["vehicle_id"] != f_vehicle) or (f_driver and k["driver_id"] != f_driver):
            continue
        if k["taken_at"] >= end:
            continue
        km = (float(k["returned_km"]) - float(k["taken_km"])) if k["returned_km"] and k["taken_km"] else None
        log.append({**k, "open": k["returned_at"] is None, "taken_text": _when(k["taken_at"], tz),
                    "returned_text": _when(k["returned_at"], tz) if k["returned_at"] else "",
                    "km": km if km is None or km >= 0 else None})
    keys_now = []
    for v in vehicles:
        if f_vehicle and v["id"] != f_vehicle:
            continue
        k = last.get(v["id"])
        held = k and k["returned_at"] is None
        keys_now.append({"vehicle_label": v["label"], "driver_name": k["driver_name"] if held else None,
                         "returned_to": None if held or not k else k["returned_to"],
                         "since": _when((k["taken_at"] if held else k["returned_at"]), tz) if k else None,
                         "duration": duration_text(now - k["taken_at"]) if held else "",
                         "taken_km": k["taken_km"] if held else None})
    return log, keys_now


def _uuid(raw: str) -> UUID | None:
    try:
        return UUID(raw) if raw else None
    except ValueError:
        return None


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """Routes des affectations (h : store, tenant_or_404, require, check_csrf, page, headers)."""
    st = h.store

    def context(t, mois: str | None, vehicule: str, chauffeur: str):
        now = datetime.now(t.tz)
        today = now.date()
        # Sans période choisie : la semaine en cours, plus lisible que le mois pour une chronologie.
        month = Month.parse(mois, today) if mois else Month.of(today, "semaine")
        fv, fd = _uuid(vehicule), _uuid(chauffeur)
        return now, today, month, fv, fd

    @r.get("/affectations", response_class=HTMLResponse)
    def affectations(request: Request, slug: str, mois: str | None = None, vehicule: str = "", chauffeur: str = ""):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        badge_error = h.badges(t)
        now, today, month, fv, fd = context(t, mois, vehicule, chauffeur)
        data = build(st, t, month, now, fv, fd)
        vehicles = [v for v in st.vehicle_rows(t.id) if v["active"]]
        drivers = st.driver_rows(t.id)
        current = [{**a, "since": f"{a['started_at'].astimezone(t.tz):%d/%m/%Y}", "duration": "depuis " + duration_text(now - a["started_at"]),
                    "estimated": a["source"] == "reprise"} for a in st.open_assignments(t.id)]
        taken = {a["vehicle_id"] for a in current}
        busy = {a["driver_id"] for a in current}
        extra = (f"&vehicule={fv}" if fv else "") + (f"&chauffeur={fd}" if fd else "")
        custody, keys_now = custody_view(st, t, month, now, vehicles, fv, fd)
        manager = (t.settings.get("vehicle_manager") or "").strip() or "Gestionnaire des véhicules"
        return h.page("affectations", request, t, user, page="affectations", mois=month.key, month=month, today=today,
                      extra=extra, f_vehicle=str(fv or ""), f_driver=str(fd or ""), vehicles=vehicles, drivers=drivers,
                      current=current, free_vehicles=[v["label"] for v in vehicles if v["id"] not in taken],
                      idle_drivers=[d["full_name"] for d in drivers if d["active"] and d["id"] not in busy],
                      assigned=len({v["id"] for v in vehicles} & taken), active_vehicles=len(vehicles),
                      sources=SOURCES, badge_error=badge_error,
                      badge_drivers=sum(1 for d in drivers if d.get("wialon_driver_id")),
                      wialon_choices=wialon_choices(t, vehicles) if user["role"] == "gestion" else None,
                      custody=custody, keys_now=keys_now, manager=manager, **data)

    @r.get("/affectations.csv")
    def affectations_csv(request: Request, slug: str, mois: str | None = None, vehicule: str = "", chauffeur: str = ""):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        now, _, month, fv, fd = context(t, mois, vehicule, chauffeur)
        out = io.StringIO()
        out.write("﻿")  # Excel reconnaît l'UTF-8 (accents)
        w = csv.writer(out, delimiter=";", lineterminator="\r\n")
        w.writerow(["Véhicule", "Plaque", "Chauffeur", "Début", "Fin", "Durée (heures)", "Km relevés (période)",
                    "Dépenses comptées (FCFA, période)", "Carburant (L, période)", "Origine", "Saisi par"])
        dec = lambda x, d=0: "" if x is None else f"{x:.{d}f}".replace(".", ",")  # noqa: E731
        tz = t.tz
        for a in build(st, t, month, now, fv, fd)["rows"]:
            w.writerow([a["vehicle_label"], a["plate"] or "", a["driver_name"],
                        f"{a['started_at'].astimezone(tz):%d/%m/%Y %H:%M}",
                        f"{a['ended_at'].astimezone(tz):%d/%m/%Y %H:%M}" if a["ended_at"] else "en cours",
                        dec(((a["ended_at"] or now) - a["started_at"]).total_seconds() / 3600, 1), dec(a["km"]),
                        dec(a["amount"]), dec(a["liters"], 2), SOURCES.get(a["source"], a["source"]),
                        a["actor"] or ""])
        st.audit(t.id, user["actor"], "export_affectations", "tenant", t.id, {"mois": month.key})
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={**h.headers, "Content-Disposition":
                                 f'attachment; filename="affectations-{t.slug}-{month.key}.csv"'})

    def wialon_choices(t, vehicles) -> list[dict] | None:
        """Chauffeurs Wialon proposés pour relier les badges (None : pas de Wialon pour ce client)."""
        client = h.telemetry(t) if h.telemetry else None
        if client is None or not hasattr(client, "drivers"):
            return None
        key = ("wialon_drivers", t.id)
        cached = h.memo.get(key)
        if cached and clock.monotonic() - cached[0] < badges_wialon.PAGE_SYNC_S:
            return cached[1]
        try:
            units = {int(v["wialon_unit_id"]) for v in vehicles if v.get("wialon_unit_id")}
            found = badges_wialon.candidates(client.drivers(), units, t.settings)
        except Exception:
            log.exception("Chauffeurs Wialon indisponibles (%s)", t.slug)
            return cached[1] if cached else []
        h.memo[key] = (clock.monotonic(), found)
        return found

    @r.post("/affectations/badges/{driver_id}")
    def link_badge(request: Request, slug: str, driver_id: UUID, mois: str = "", csrf: str = Form(""),
                   badge: str = Form("")):
        t, user = manager(request, slug, csrf)
        mois = Month.parse(mois, datetime.now(t.tz).date()).key
        res = wid = None
        if badge:
            try:
                res, wid = (int(x) for x in badge.split(":", 1))
            except ValueError:
                return back(slug, mois, "err=periode_inconnue")
            vehicles = st.vehicle_rows(t.id)
            allowed = {(w["resource_id"], w["id"]) for w in (wialon_choices(t, vehicles) or [])}
            if (res, wid) not in allowed:
                return back(slug, mois, "err=periode_inconnue")
        st.link_wialon_driver(t.id, driver_id, res, wid, actor=user["actor"])
        h.memo.pop(t.id, None)   # prochaine ouverture de la page : synchronisation des badges
        return RedirectResponse(f"/espace/{slug}/affectations?mois={mois}&ok=badge_relie#badges", status_code=303)

    def manager(request: Request, slug: str, csrf: str):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        h.check_csrf(user, csrf)
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        return t, user

    def back(slug: str, mois: str, q: str):
        return RedirectResponse(f"/espace/{slug}/affectations?mois={mois}&{q}#historique", status_code=303)

    @r.post("/affectations")
    def add_period(request: Request, slug: str, csrf: str = Form(""), mois: str = Form(""), driver_id: str = Form(""),
                   vehicle_id: str = Form(""), du: str = Form(""), au: str = Form("")):
        t, user = manager(request, slug, csrf)
        today = datetime.now(t.tz).date()
        mois = Month.parse(mois, today).key
        try:
            first, last = date.fromisoformat(du), date.fromisoformat(au)
        except ValueError:
            return back(slug, mois, "err=periode_dates")
        dv, dd = _uuid(vehicle_id), _uuid(driver_id)
        if last < first or last > today or dv is None or dd is None:
            return back(slug, mois, "err=periode_dates" if dv and dd else "err=periode_inconnue")
        start = datetime.combine(first, time(0), t.tz)
        end = min(datetime.combine(last + timedelta(days=1), time(0), t.tz), datetime.now(t.tz))
        refused = st.add_assignment_period(t.id, dd, dv, start, end, user["actor"])
        if refused:
            return back(slug, mois, f"err=periode_{refused}")
        st.audit(t.id, user["actor"], "affectation_ajoutee", "driver", dd,
                 {"vehicule": str(dv), "du": first.isoformat(), "au": last.isoformat()})
        return back(slug, mois, f"ok=periode_ajoutee&chauffeur={dd}")

    @r.post("/affectations/{assignment_id}/retirer")
    def delete_period(request: Request, slug: str, assignment_id: UUID, mois: str = "", csrf: str = Form("")):
        t, user = manager(request, slug, csrf)
        row = st.delete_assignment_period(t.id, assignment_id)
        if row:
            st.audit(t.id, user["actor"], "affectation_retiree", "driver", row["driver_id"],
                     {"vehicule": str(row["vehicle_id"]), "du": str(row["started_at"]), "au": str(row["ended_at"])})
        mois = Month.parse(mois, datetime.now(t.tz).date()).key
        return back(slug, mois, "ok=periode_retiree" if row else "err=periode_inconnue")
