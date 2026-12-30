"""Administration FALCON, page « Consommation Agent Bot » : jetons et coût des lectures de photos par le bot,
reste du budget mensuel, et simulateur du coût selon la taille de la flotte d'un client.

Anthropic ne donne pas le solde du compte avec une clé d'API ordinaire : le « reste » est calculé
d'après un budget mensuel fixé ici, moins le coût enregistré à chaque lecture (prix publics).
Le solde réel du compte reste visible dans la console Anthropic.
"""

from __future__ import annotations

import calendar
import logging
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from .dashboard import number
from .extraction import quota_of, quota_state

log = logging.getLogger("falcon_fleet")

WINDOW_DAYS = 30                 # période glissante qui sert à mesurer l'usage réel
MIN_MEASURED_READINGS = 30       # en dessous, le simulateur garde les hypothèses par défaut
DEFAULT_READINGS = 16            # pièces lues par véhicule et par mois : ~8 reçus carburant, 4 péages, 3 compteurs, 1 document
DEFAULT_COST_USD = 0.06          # par lecture : image + consignes ≈ 4 000 jetons en entrée, ≈ 2 000 en sortie
DEFAULT_TOKENS = 6000
DEFAULT_RATE = 600               # FCFA pour 1 dollar US (à ajuster)
DEFAULT_MARGIN = 100             # % ajoutés au coût Claude pour le prix conseillé
SIZES = [5, 10, 20, 50, 100, 200]

KIND_LABELS = {"recu_carburant": "Reçus carburant", "recu_peage": "Reçus de péage", "recu_autre": "Autres reçus", "facture_reparation": "Factures garage",
               "amende": "Amendes", "tableau_de_bord": "Compteurs (tableau de bord)",
               "document_vehicule": "Documents du véhicule", "photo_vehicule": "Photos du véhicule",
               "autre": "Autres photos", "lecture": "Lectures en échec"}

CONSO = """{% extends "base" %}{% block title %}Consommation Agent Bot{% endblock %}{% block crumb %}Consommation Agent Bot{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Consommation Agent Bot</h1><p>Lectures de photos par le bot, tous clients · {{ month_label }}</p></div></div>
<div class="kpis">
<div class="kpi"><span class="label">Coût du mois</span><span class="value">{{ usd(total.cost) }}</span><span class="sub">≈ {{ fcfa(total.cost) }} · {{ n(total.calls) }} lecture{{ 's' if total.calls > 1 }}</span></div>
<div class="kpi {{ budget_state }}"><span class="label">Reste du budget</span>{% if budget %}<span class="value">{{ usd(remaining) }}</span><span class="sub">sur {{ usd(budget) }} ce mois-ci</span>{% else %}<span class="value">—</span><span class="sub">fixez un budget mensuel ci-dessous</span>{% endif %}</div>
<div class="kpi"><span class="label">Aujourd'hui</span><span class="value">{{ usd(total.cost_today) }}</span><span class="sub">{{ n(total.calls_today) }} lecture{{ 's' if total.calls_today > 1 }} · {{ tokens(total.tokens_today) }} jetons</span></div>
<div class="kpi"><span class="label">Jetons du mois</span><span class="value">{{ tokens(total.input_tokens + total.output_tokens) }}</span><span class="sub">{{ tokens(total.input_tokens) }} lus · {{ tokens(total.output_tokens) }} écrits</span></div>
<div class="kpi"><span class="label">Coût moyen d'une lecture</span><span class="value">{{ usd(per_reading, 3) if per_reading is not none else '—' }}</span><span class="sub">{{ '≈ ' ~ fcfa(per_reading) if per_reading is not none else 'aucune lecture ce mois-ci' }}</span></div>
</div>
{% if budget %}<section class="panel"><div class="panel-head"><h2>Budget mensuel</h2><span>{{ pct }} % utilisés au {{ today_label }}</span></div>
<div class="meter" role="img" aria-label="{{ pct }} % du budget utilisés"><span class="{{ budget_state }}" style="width:{{ [pct, 100]|min }}%"></span></div>
<p class="note">Au rythme actuel, le mois finirait vers <strong>{{ usd(projection) }}</strong> (≈ {{ fcfa(projection) }}){% if projection > budget %}, au-dessus du budget : relevez-le ou rechargez le compte Anthropic à temps{% else %}, dans le budget{% endif %}.
Le solde réel du compte se lit dans la console Anthropic (Billing) : Anthropic ne le donne pas à l'application.</p></section>{% endif %}
<section class="panel"><div class="panel-head"><h2>Par client</h2><span>{{ month_label }}</span></div><div class="tablewrap"><table><thead><tr><th>Client</th><th>Véhicules</th><th>Lectures</th><th>Quota du mois</th><th>Jetons</th><th>Coût</th><th>Par véhicule</th><th>Aujourd'hui</th></tr></thead><tbody>
{% for c in clients %}<tr><td><strong>{{ c.name }}</strong>{% if c.u.failed %}<small class="muted"> · {{ c.u.failed }} en échec</small>{% endif %}</td><td>{{ c.u.vehicles }}</td><td>{{ n(c.u.calls) }}</td>
<td>{% if c.quota %}<span class="chip {{ c.quota_state }}">{{ c.quota_pct }} %</span><small class="muted"> sur {{ n(c.quota) }}</small>{% else %}<span class="muted">illimité</span>{% endif %}</td>
<td>{{ tokens(c.u.input_tokens + c.u.output_tokens) }}</td><td>{{ usd(c.u.cost) }}<small class="muted"> · {{ fcfa(c.u.cost) }}</small></td>
<td>{{ fcfa(c.u.cost / c.u.vehicles) if c.u.vehicles else '—' }}</td><td>{{ usd(c.u.cost_today) }}</td></tr>
{% else %}<tr><td colspan="8" class="muted">Aucun client.</td></tr>{% endfor %}</tbody></table></div>
<p class="note">Le quota de chaque client se règle dans sa fiche (Paramètres). Au-delà, le bot continue de lire ; ses référents sont prévenus à 80 % puis à 100 %.
{% if total.fallback %}{{ total.fallback }} lecture{{ 's' if total.fallback > 1 }} servie{{ 's' if total.fallback > 1 }} par le modèle de secours (modèle principal indisponible), un peu plus cher.{% endif %}</p></section>
<div class="grid2">
<section class="panel"><div class="panel-head"><h2>Pièces lues</h2><span>ce mois-ci, tous clients</span></div>
{% if kinds %}<ul class="kv">{% for label, count in kinds %}<li><span>{{ label }}</span><b>{{ n(count) }}</b></li>{% endfor %}</ul>
{% else %}<p class="empty">Aucune photo lue ce mois-ci.</p>{% endif %}</section>
<section class="panel"><div class="panel-head"><h2>Budget et taux de change</h2><span>tous clients</span></div>
<form method="post" action="/admin/consommation" class="stack"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Budget mensuel de l'Agent Bot (dollars US)<input name="budget" inputmode="decimal" value="{{ fmt(budget) if budget else '' }}" placeholder="ex. 50"></label>
<label>Taux de change (FCFA pour 1 dollar)<input name="rate" inputmode="decimal" value="{{ fmt(rate) }}"></label>
<button class="btn primary">Enregistrer</button></form></section></div>

<section class="panel" id="simulateur"><div class="panel-head"><h2>Simulateur pour une proposition client</h2><span>coût de l'Agent Bot selon la taille de la flotte</span></div>
<form method="get" action="/admin/consommation#simulateur" class="fgrid">
<label>Véhicules du client<input name="flotte" inputmode="numeric" value="{{ sim.vehicles }}"></label>
<label>Pièces lues par véhicule et par mois<input name="lectures" inputmode="decimal" value="{{ fmt(sim.readings) }}"></label>
<label>Coût d'une lecture (dollars US)<input name="cout" inputmode="decimal" value="{{ fmt(sim.cost) }}"></label>
<label>Marge ajoutée (%)<input name="marge" inputmode="numeric" value="{{ fmt(sim.margin) }}"></label>
<button class="btn primary">Calculer</button></form>
<div class="kpis sim">
<div class="kpi"><span class="label">Lectures par mois</span><span class="value">{{ n(sim.result.readings) }}</span><span class="sub">≈ {{ tokens(sim.result.tokens) }} jetons</span></div>
<div class="kpi"><span class="label">Coût Agent Bot par mois</span><span class="value">{{ fcfa(sim.result.cost) }}</span><span class="sub">{{ usd(sim.result.cost) }} · {{ fcfa(sim.result.cost * 12) }} par an</span></div>
<div class="kpi"><span class="label">Coût par véhicule et par mois</span><span class="value">{{ fcfa(sim.result.per_vehicle) }}</span><span class="sub">{{ usd(sim.result.per_vehicle, 3) }}</span></div>
<div class="kpi good"><span class="label">Prix conseillé par véhicule</span><span class="value">{{ fcfa(sim.result.price) }}</span><span class="sub">par mois, part Agent Bot avec {{ fmt(sim.margin) }} % de marge</span></div>
</div>
<div class="tablewrap"><table><thead><tr><th>Véhicules</th><th>Lectures / mois</th><th>Coût Agent Bot / mois</th><th>Usage faible (×0,5)</th><th>Usage fort (×1,5)</th><th>Prix conseillé / véhicule</th><th>Total facturé / mois</th></tr></thead><tbody>
{% for row in sim.table %}<tr class="{{ 'on' if row.vehicles == sim.vehicles }}"><td><strong>{{ row.vehicles }}</strong></td><td>{{ n(row.readings) }}</td><td>{{ fcfa(row.cost) }}</td>
<td class="muted">{{ fcfa(row.cost * 0.5) }}</td><td class="muted">{{ fcfa(row.cost * 1.5) }}</td><td>{{ fcfa(row.price) }}</td><td>{{ fcfa(row.price * row.vehicles) }}</td></tr>{% endfor %}</tbody></table></div>
<p class="note">{{ sim.source }} Le coût ne dépend que du nombre de photos lues : il croît en proportion de la flotte.
Seule la part Agent Bot est chiffrée ici ; ajoutez l'hébergement, Wialon et le suivi FALCON au prix de l'offre.</p></section>
{% endblock %}"""

CSS = """
ul.kv{list-style:none;padding:0}ul.kv li{display:flex;justify-content:space-between;gap:12px;padding:7px 0;border-bottom:1px solid var(--line)}
ul.kv li:last-child{border-bottom:0}.kpis.sim{margin-top:18px;margin-bottom:18px}tr.on td{background:var(--accent-soft)}
"""


def _float(raw, default: float, *, low: float = 0, high: float = 1e9) -> float:
    try:
        value = float(str(raw).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return default
    return default if value != value or not low <= value <= high else value


def simulate(vehicles: int, readings: float, cost: float, margin: float, tokens: float) -> dict:
    """Coût Claude d'une flotte : lectures par mois x coût d'une lecture ; prix conseillé avec marge."""
    n = vehicles * readings
    per_vehicle = readings * cost
    return {"vehicles": vehicles, "readings": n, "tokens": n * tokens, "cost": n * cost,
            "per_vehicle": per_vehicle, "price": per_vehicle * (1 + margin / 100)}


def measured(rows: list[dict], now: datetime) -> tuple[float | None, float | None, float | None]:
    """Usage réel sur la période glissante : pièces par véhicule et par mois, coût et jetons d'une lecture.
    None tant qu'il y a trop peu de lectures pour en tirer une moyenne fiable."""
    calls = sum(r["calls_window"] for r in rows)
    if calls < MIN_MEASURED_READINGS:
        return None, None, None
    cost = sum(r["cost_window"] for r in rows) / calls
    tokens = sum(r["tokens_window"] for r in rows) / calls
    active = [r for r in rows if r["calls_window"] and r["vehicles"]]
    vehicles = sum(r["vehicles"] for r in active)
    first = min((r["first_at"] for r in active if r["first_at"]), default=None)
    if not vehicles or first is None:
        return None, cost, tokens
    days = min(WINDOW_DAYS, max(7.0, (now - first).total_seconds() / 86400))
    per_vehicle = sum(r["calls_window"] for r in active) / vehicles * 30 / days
    return per_vehicle, cost, tokens


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """h : store, require, check_csrf, page (outils du routeur d'administration)."""
    st = h.store

    def settings() -> tuple[float | None, float]:
        saved = st.platform_settings()
        budget = saved.get("claude_budget_usd", os.environ.get("CLAUDE_MONTHLY_BUDGET_USD"))
        budget = _float(budget, 0) if budget not in (None, "") else 0
        return (budget or None), _float(saved.get("usd_fcfa"), DEFAULT_RATE, low=1)

    @r.get("/consommation")
    def consommation(request: Request):
        s = h.require(request)
        now = datetime.now(timezone.utc)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month_start = day_start.replace(day=1)
        rows, kinds = [], {}
        for o in st.overview():
            u = st.ai_usage(o.tenant.id, month_start=month_start, day_start=day_start,
                            since=now - timedelta(days=WINDOW_DAYS))
            q = quota_of(o.tenant)
            pct_q = round(100 * u["calls"] / q) if q else 0
            rows.append(SimpleNamespace(name=o.tenant.name, u=u, quota=q, quota_pct=pct_q,
                                        quota_state=quota_state(pct_q)))
            for k, v in u["kinds"].items():
                kinds[KIND_LABELS.get(k, k)] = kinds.get(KIND_LABELS.get(k, k), 0) + v
        keys = ["calls", "failed", "fallback", "input_tokens", "output_tokens", "cost", "calls_today",
                "tokens_today", "cost_today"]
        total = SimpleNamespace(**{k: sum(x.u[k] for x in rows) for k in keys})
        budget, rate = settings()
        days_in_month = calendar.monthrange(now.year, now.month)[1]
        elapsed = max((now - month_start).total_seconds() / 86400, 1)
        projection = total.cost / elapsed * days_in_month
        pct = round(100 * total.cost / budget) if budget else 0
        state = "" if not budget else ("critical" if total.cost >= budget else
                                       "warning" if pct >= 80 or projection > budget else "good")

        q = request.query_params
        m_readings, m_cost, m_tokens = measured([x.u for x in rows], now)
        sim_vehicles = int(_float(q.get("flotte"), 20, low=1, high=100_000))
        sim_readings = _float(q.get("lectures"), round(m_readings, 1) if m_readings else DEFAULT_READINGS, high=10_000)
        sim_cost = _float(q.get("cout"), round(m_cost, 4) if m_cost else DEFAULT_COST_USD, high=100)
        sim_margin = _float(q.get("marge"), DEFAULT_MARGIN, high=10_000)
        tokens = m_tokens or DEFAULT_TOKENS
        if m_readings:
            source = (f"Hypothèses tirées de l'usage réel des {WINDOW_DAYS} derniers jours : "
                      f"{number(m_readings, 1)} pièces par véhicule et par mois, {number(m_cost, 3)} $ par lecture.")
        elif m_cost:
            source = f"Coût d'une lecture mesuré ({number(m_cost, 3)} $) ; pièces par véhicule : hypothèse de départ."
        else:
            source = ("Hypothèses de départ, en attendant assez de lectures réelles : environ 8 reçus de carburant, "
                      "4 péages, 3 relevés de compteur et 1 document par véhicule et par mois.")
        sizes = sorted(set(SIZES + [sim_vehicles]))
        sim = SimpleNamespace(vehicles=sim_vehicles, readings=sim_readings, cost=sim_cost, margin=sim_margin,
                              result=SimpleNamespace(**simulate(sim_vehicles, sim_readings, sim_cost, sim_margin, tokens)),
                              table=[SimpleNamespace(**simulate(v, sim_readings, sim_cost, sim_margin, tokens)) for v in sizes],
                              source=source)

        def usd(x, digits=2):
            return f"{number(x, digits)} $"

        def fcfa(x):
            return f"{number(x * rate)} F"

        def tokens_fmt(x):
            x = float(x or 0)
            return number(x / 1_000_000, 2) + " M" if x >= 1_000_000 else number(x / 1000, 1) + " k" if x >= 10_000 else number(x)

        months = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
                  "novembre", "décembre"]
        return h.page("conso", request, s, extra_css=CSS, clients=rows, total=total, budget=budget, rate=rate,
                      remaining=max(budget - total.cost, 0) if budget else None, pct=pct, budget_state=state,
                      projection=projection, per_reading=total.cost / total.calls if total.calls else None,
                      kinds=sorted(kinds.items(), key=lambda kv: -kv[1]), sim=sim, usd=usd, fcfa=fcfa,
                      tokens=tokens_fmt, n=number, month_label=f"{months[now.month - 1]} {now.year}",
                      today_label=f"{now.day} {months[now.month - 1]}")

    @r.post("/consommation")
    def save_settings(request: Request, csrf: str = Form(""), budget: str = Form(""), rate: str = Form("")):
        s = h.require(request)
        h.check_csrf(s, csrf)
        value = _float(budget, -1, high=1_000_000) if budget.strip() else 0
        fx = _float(rate, -1, low=1, high=100_000)
        if value < 0 or fx < 0:
            return RedirectResponse("/admin/consommation?err=champ", status_code=303)
        st.set_platform_setting("claude_budget_usd", value)
        st.set_platform_setting("usd_fcfa", fx)
        return RedirectResponse("/admin/consommation?ok=parametres", status_code=303)
