"""Espace client : taux d'utilisation des véhicules (tableau de bord > Utilisation) et véhicules au garage
(Gestion de la flotte > Garage, indicateur sur le tableau de bord).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import utilisation
from .dashboard import Item, Kpi, Month
from .espace_affectations import window

MESSAGES = {
    "garage_entree": "Véhicule mis au garage : il apparaît comme indisponible jusqu'à sa sortie.",
    "garage_sortie": "Sortie du garage enregistrée.",
    "garage_prevue": "Date de sortie prévue mise à jour.",
    "garage_annule": "Mise au garage annulée.",
    "garage_confirme": "Véhicule enregistré au garage depuis le premier jour d'arrêt.",
    "garage_disponible": "Noté : le véhicule est disponible. La question ne sera pas reposée pour cet arrêt.",
    "garage_traite": "Cette question a déjà reçu une réponse.",
}
ERRORS = {
    "garage_deja": "Ce véhicule est déjà au garage.",
    "garage_dates": "Dates incohérentes : la sortie ne peut précéder l'entrée, ni dépasser aujourd'hui.",
    "garage_champ": "Choisissez le véhicule, le motif et la date d'entrée.",
}

UTILISATION = """{% extends "base" %}{% from "period" import bar %}{% block title %}Utilisation{% endblock %}{% block crumb %}Utilisation des véhicules{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Utilisation des véhicules</h1><p>Jours roulés sur les jours ouvrés ({{ workdays }}), d'après les balises Wialon · véhicules au garage</p></div>
{{ bar(month, today, kinds, base ~ '/utilisation') }}</div>
{% if collecting %}<div class="flash ok" role="status">Relevé des kilomètres en cours auprès de Wialon : actualisez la page dans une minute pour voir les derniers jours.</div>{% endif %}
<div class="kpis compact">
<div class="kpi {{ fleet_tone }}"><span class="label">Taux d'utilisation</span><span class="value">{{ pct(fleet) }}</span><span class="sub">{{ used }} jour{{ 's' if used > 1 }} roulé{{ 's' if used > 1 }} sur {{ measured }} jour{{ 's' if measured > 1 }} ouvré{{ 's' if measured > 1 }} mesuré{{ 's' if measured > 1 }}</span></div>
<div class="kpi"><span class="label">Kilomètres</span><span class="value">{{ number(km) }}</span><span class="sub">parcourus selon Wialon {{ month.noun }}</span></div>
<div class="kpi {{ 'warning' if idle }}"><span class="label">Peu utilisés</span><span class="value">{{ idle|length }}</span><span class="sub">{{ idle|join(', ') if idle else 'aucun véhicule sous 40 %' }}</span></div>
<div class="kpi {{ 'critical' if open_stays else 'good' }}"><span class="label">Au garage</span><span class="value">{{ open_stays|length }}</span><span class="sub">{% if open_stays %}{{ open_stays|map(attribute='vehicle_label')|join(', ') }}{% else %}tous les véhicules sont disponibles{% endif %}</span></div>
<div class="kpi"><span class="label">Jours au garage</span><span class="value">{{ garage_days }}</span><span class="sub">jours ouvrés d'immobilisation {{ month.noun }}</span></div>
</div>

<section class="panel"><div class="panel-head"><h2>Par véhicule</h2><span>{% if last %}jusqu'au {{ last.strftime('%d/%m/%Y') }} inclus · la journée en cours n'est pas comptée{% else %}la période commence aujourd'hui : rien à compter encore{% endif %}</span></div>
{% if uses %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Chauffeur{{ 's' if many_drivers }}</th><th>Taux d'utilisation</th><th class="num">Jours roulés</th><th class="num">Km</th><th class="num">Heures moteur</th><th class="num">Au garage</th><th class="num">Balise muette</th><th>État</th></tr></thead><tbody>
{% for u in uses %}<tr><td><a href="{{ base }}/affectations?mois={{ month.key }}&amp;vehicule={{ u.vehicle_id }}">{{ u.label }}</a></td>
<td class="wrap-text">{{ drivers_of.get(u.vehicle_id, [])|join(', ') or '—' }}</td>
<td>{% if u.rate is not none %}<div class="rate"><div class="meter" role="img" aria-label="{{ pct(u.rate) }}"><span class="{{ 'critical' if u.tone == 'critical' else ('warning' if u.tone == 'warning' else '') }}" style="width:{{ (u.rate * 100)|round(1) }}%"></span></div><b>{{ pct(u.rate) }}</b></div>{% elif not u.has_unit %}<span class="muted">pas de balise reliée</span>{% else %}<span class="muted">pas encore mesuré</span>{% endif %}</td>
<td class="num">{{ u.used }} / {{ u.measured }}{% if u.other_days_used %} <small class="muted" title="Jours roulés en dehors des jours ouvrés">+{{ u.other_days_used }}</small>{% endif %}</td>
<td class="num">{{ number(u.km) if u.measured else '—' }}</td><td class="num">{{ number(u.engine_hours, 1) if u.engine_hours is not none else '—' }}</td>
<td class="num">{{ u.garage or '—' }}</td><td class="num">{{ u.silent or '—' }}</td>
<td>{% if u.at_garage %}<span class="chip critical">au garage</span>{% elif u.rate is not none %}<span class="chip {{ u.tone }}">{{ 'bien utilisé' if u.tone == 'good' else ('peu utilisé' if u.tone == 'warning' else 'très peu utilisé') }}</span>{% endif %}</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun véhicule actif.</p>{% endif %}
<p class="note">Un jour compte comme roulé au-delà de {{ min_km }} km. Le taux rapporte les jours ouvrés roulés aux jours ouvrés mesurés par la balise ; les jours au garage y restent comptés comme non roulés, et sont détaillés à part. Balise muette : aucun message reçu ce jour-là (balise débranchée, zone sans réseau). Les kilomètres sont relevés chaque matin pour la veille.</p></section>

<section class="panel" id="garage"><div class="panel-head"><h2>Véhicules au garage</h2>{% if user.role == 'gestion' %}<a href="{{ base }}/gestion/garage">Gérer les entrées et sorties</a>{% else %}<span>immobilisations en cours et {{ month.noun }}</span>{% endif %}</div>
{% if stays %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Motif</th><th>Garage</th><th>Entrée</th><th>Sortie</th><th class="num">Durée</th></tr></thead><tbody>
{% for s in stays %}<tr><td>{{ s.vehicle_label }}</td><td>{{ reasons.get(s.reason, s.reason) }}{% if s.details %}<br><small class="muted">{{ s.details }}</small>{% endif %}</td><td>{{ s.garage or '—' }}</td><td>{{ s.entered_on.strftime('%d/%m/%Y') }}</td>
<td>{% if s.left_on %}{{ s.left_on.strftime('%d/%m/%Y') }}{% else %}<span class="chip {{ 'critical' if s.late else 'warning' }}">au garage</span>{% if s.expected_out %} <small class="{{ 'muted' if not s.late else '' }}">prévue le {{ s.expected_out.strftime('%d/%m/%Y') }}{{ ' · dépassée' if s.late }}</small>{% endif %}{% endif %}</td>
<td class="num">{{ s.days }} j</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun véhicule au garage {{ month.noun }}.</p>{% endif %}</section>
{% endblock %}"""

GARAGE = """{% extends "base" %}{% block title %}Garage{% endblock %}{% block crumb %}Gestion de la flotte / Garage{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Garage</h1><p>Entrées et sorties des véhicules immobilisés · le tableau de bord les compte comme indisponibles</p></div>
<div class="months"><a class="btn" href="{{ base }}/gestion">‹ Synthèse de la gestion</a></div></div>
{% if checks %}<section class="panel"><div class="panel-head"><h2>À confirmer</h2><span>véhicules restés à l'arrêt {{ idle_days }} jours ouvrés ou plus, d'après la balise</span></div>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>À l'arrêt depuis</th><th>Réponse</th></tr></thead><tbody>
{% for c in checks %}<tr><td>{{ c.vehicle_label }}</td><td>{{ c.idle_since.strftime('%d/%m/%Y') }} <small class="muted">({{ c.idle_days }} jours ouvrés)</small></td>
<td><form method="post" action="{{ base }}/gestion/garage/controles/{{ c.id }}" class="inline"><input type="hidden" name="csrf" value="{{ csrf }}">
<select name="reponse" aria-label="Motif">{% for k, l in answers %}<option value="{{ k }}">{{ l }}</option>{% endfor %}</select><button class="btn primary">Au garage</button>
<button class="btn" name="reponse" value="n">Disponible</button></form></td></tr>{% endfor %}</tbody></table></div>
<p class="note">La même question part aux référents sur Telegram, avec des boutons. Au garage : le séjour commence au premier jour d'arrêt.</p></section>{% endif %}
<section class="panel"><div class="panel-head"><h2>Mettre un véhicule au garage</h2><span>{{ open_stays|length }} au garage en ce moment</span></div>
<form method="post" action="{{ base }}/gestion/garage" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">{% if pre_incident %}<input type="hidden" name="incident_id" value="{{ pre_incident }}">{% endif %}{% if pre_claim %}<input type="hidden" name="claim_id" value="{{ pre_claim }}">{% endif %}
<label>Véhicule<select name="vehicle_id" required><option value="">Choisir…</option>{% for v in vehicles if v.id not in at_garage %}<option value="{{ v.id }}" {{ 'selected' if v.id|string == pre_vehicle }}>{{ v.label }}</option>{% endfor %}</select></label>
<label>Motif<select name="reason" required>{% for k, l in reasons.items() %}<option value="{{ k }}" {{ 'selected' if k == pre_reason }}>{{ l }}</option>{% endfor %}</select></label>
<label>Garage<input name="garage" placeholder="Nom du garage (facultatif)" maxlength="120"></label>
<label>Entré le<input name="entered_on" type="date" value="{{ today.isoformat() }}" max="{{ today.isoformat() }}" required></label>
<label>Sortie prévue<input name="expected_out" type="date" min="{{ today.isoformat() }}"></label>
<label>Détails<input name="details" placeholder="{{ pre_details or 'Travaux, devis… (facultatif)' }}" value="{{ pre_details }}" maxlength="300"></label>
<button class="btn primary">Mettre au garage</button></form></section>

<section class="panel"><div class="panel-head"><h2>Au garage en ce moment</h2><span>{{ open_stays|length }} véhicule{{ 's' if open_stays|length > 1 }}</span></div>
{% if open_stays %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Motif</th><th>Garage</th><th>Depuis</th><th>Sortie prévue</th><th>Sortie</th><th></th></tr></thead><tbody>
{% for s in open_stays %}<tr><td>{{ s.vehicle_label }}</td><td>{{ reasons.get(s.reason, s.reason) }}{% if s.details %}<br><small class="muted">{{ s.details }}</small>{% endif %}</td><td>{{ s.garage or '—' }}</td>
<td>{{ s.entered_on.strftime('%d/%m/%Y') }}<br><small class="muted">{{ s.days }} j</small></td>
<td><form method="post" action="{{ base }}/gestion/garage/{{ s.id }}/prevue" class="inline"><input type="hidden" name="csrf" value="{{ csrf }}"><input name="expected_out" type="date" value="{{ s.expected_out.isoformat() if s.expected_out else '' }}" min="{{ s.entered_on.isoformat() }}" aria-label="Sortie prévue"><button class="btn">Modifier</button></form>{% if s.late %}<span class="chip critical">dépassée</span>{% endif %}</td>
<td><form method="post" action="{{ base }}/gestion/garage/{{ s.id }}/sortie" class="inline"><input type="hidden" name="csrf" value="{{ csrf }}"><input name="left_on" type="date" value="{{ today.isoformat() }}" min="{{ s.entered_on.isoformat() }}" max="{{ today.isoformat() }}" aria-label="Date de sortie"><button class="btn primary">Sortie du garage</button></form></td>
<td><form method="post" action="{{ base }}/gestion/garage/{{ s.id }}/annuler"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn" title="Saisie par erreur">Annuler</button></form></td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun véhicule au garage : toute la flotte est disponible.</p>{% endif %}</section>

<section class="panel"><div class="panel-head"><h2>Derniers passages</h2><a href="{{ base }}/utilisation#garage">Voir l'utilisation de la flotte</a></div>
{% if past %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Motif</th><th>Garage</th><th>Entrée</th><th>Sortie</th><th class="num">Durée</th></tr></thead><tbody>
{% for s in past %}<tr><td>{{ s.vehicle_label }}</td><td>{{ reasons.get(s.reason, s.reason) }}</td><td>{{ s.garage or '—' }}</td><td>{{ s.entered_on.strftime('%d/%m/%Y') }}</td><td>{{ s.left_on.strftime('%d/%m/%Y') }}</td><td class="num">{{ s.days }} j</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun passage au garage enregistré sur les 90 derniers jours.</p>{% endif %}</section>
{% endblock %}"""


ANSWER_CHOICES = [("p", "Panne"), ("e", "Entretien / vidange"), ("a", "Accident"), ("o", "Autre motif")]


def garage_items(st, t) -> list[Item]:
    """Véhicules restés à l'arrêt : à confirmer au garage (rubrique Alertes)."""
    return [Item("warning", "Au garage ?", f"{c['vehicle_label']} n'a pas roulé depuis le {c['idle_since']:%d/%m/%Y}",
                 f"{c['idle_days']} jours ouvrés à l'arrêt d'après la balise : est-il au garage ?",
                 garage_check_id=c["id"]) for c in st.garage_checks_pending(t.id)]


def pct(x: float | None) -> str:
    return "—" if x is None else f"{round(x * 100)} %"


def stay_view(s: dict, today: date) -> dict:
    end = s["left_on"] or today
    return {**s, "days": max(1, (end - s["entered_on"]).days + (0 if s["left_on"] else 1)),
            "late": bool(not s["left_on"] and s["expected_out"] and s["expected_out"] < today)}


def overview_kpis(st, t, month: Month, today: date) -> list[Kpi]:
    """Indicateurs « Utilisation » et « Au garage » du tableau de bord."""
    vehicles = st.vehicle_rows(t.id)
    stays = st.garage_stays(t.id, month.start, month.end)
    uses, _ = utilisation.compute(vehicles, st.vehicle_days_between(t.id, month.start, month.end), stays,
                                  month.start, month.end, today, t.rules)
    rate = utilisation.fleet_rate(uses)
    open_stays = [s for s in stays if not s["left_on"]]
    pending = len(st.garage_checks_pending(t.id))
    late = sum(1 for s in open_stays if s["expected_out"] and s["expected_out"] < today)
    active = sum(1 for v in vehicles if v["active"])
    kpis = [
        Kpi("Utilisation", pct(rate), "jours roulés sur jours ouvrés" if rate is not None else "relevé Wialon chaque matin",
            "utilisation", "" if rate is None else ("good" if rate >= 0.75 else "warning")),
        Kpi("Au garage", f"{len(open_stays)} / {active}",
            (", ".join(s["vehicle_label"] for s in open_stays[:3]) + (f" · {late} en retard" if late else ""))
            if open_stays else ("toute la flotte est disponible" if not pending else ""), "utilisation",
            "critical" if late else ("warning" if open_stays or pending else "good")),
    ]
    if pending:
        k = kpis[1]
        k.sub = (k.sub + " · " if k.sub else "") + f"{pending} à confirmer"
    return kpis


def _date(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """Routes (h : store, tenant_or_404, require, check_csrf, page). À enregistrer avant les routes de la
    page Gestion (/gestion/{section})."""
    st = h.store

    @r.get("/utilisation", response_class=HTMLResponse)
    def utilisation_page(request: Request, slug: str, mois: str | None = None):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        now = datetime.now(t.tz)
        today = now.date()
        month = Month.parse(mois, today)
        collecting = h.collect(t, today) if getattr(h, "collect", None) else False
        vehicles = st.vehicle_rows(t.id)
        stays = st.garage_stays(t.id, month.start, month.end)
        uses, last = utilisation.compute(vehicles, st.vehicle_days_between(t.id, month.start, month.end), stays,
                                         month.start, month.end, today, t.rules)
        start, end = window(month, t.tz)
        drivers_of: dict = {}
        for a in st.assignments(t.id, start, end, t.timezone):
            names = drivers_of.setdefault(a["vehicle_id"], [])
            if a["driver_name"] not in names:
                names.append(a["driver_name"])
        rate = utilisation.fleet_rate(uses)
        views = [stay_view(s, today) for s in stays]
        return h.page("utilisation", request, t, user, page="home", view="utilisation", mois=month.key, month=month,
                      today=today, uses=uses, last=last, fleet=rate, pct=pct, collecting=collecting,
                      fleet_tone="" if rate is None else ("good" if rate >= 0.75 else "warning"),
                      used=sum(u.used for u in uses), measured=sum(u.measured for u in uses),
                      km=sum(u.km for u in uses), idle=[u.label for u in uses if u.rate is not None and u.rate < 0.4],
                      open_stays=[s for s in views if not s["left_on"]], stays=views,
                      garage_days=sum(u.garage for u in uses), drivers_of=drivers_of,
                      many_drivers=any(len(v) > 1 for v in drivers_of.values()),
                      workdays=utilisation.workdays_text(t.rules), min_km=f"{t.rules.utilization_min_km:g}",
                      reasons=utilisation.GARAGE_REASONS)

    def manager(request: Request, slug: str, csrf: str | None = None):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        if csrf is not None:
            h.check_csrf(user, csrf)
        return t, user

    def back(slug: str, q: str):
        return RedirectResponse(f"/espace/{slug}/gestion/garage?{q}", status_code=303)

    @r.get("/gestion/garage", response_class=HTMLResponse)
    def garage_page(request: Request, slug: str, vehicule: str = "", incident: str = "", motif: str = "",
                    details: str = "", sinistre: str = ""):
        t, user = manager(request, slug)
        today = datetime.now(t.tz).date()
        views = [stay_view(s, today) for s in st.garage_stays(t.id, today - timedelta(days=90), today)]
        open_stays = [s for s in views if not s["left_on"]]
        return h.page("garage", request, t, user, page="gestion", section="garage", mois="", today=today,
                      vehicles=[v for v in st.vehicle_rows(t.id) if v["active"]],
                      at_garage={s["vehicle_id"] for s in open_stays}, open_stays=open_stays,
                      past=[s for s in views if s["left_on"]], reasons=utilisation.GARAGE_REASONS,
                      pre_vehicle=vehicule, pre_incident=incident if _uuid(incident) else "",
                      pre_claim=sinistre if _uuid(sinistre) else "",
                      pre_reason=motif if motif in utilisation.GARAGE_REASONS else "panne", pre_details=details[:300],
                      checks=st.garage_checks_pending(t.id), answers=ANSWER_CHOICES,
                      idle_days=t.rules.garage_idle_workdays)

    @r.post("/gestion/garage/controles/{check_id}")
    async def garage_check(request: Request, slug: str, check_id: UUID):
        f = {k: str(v) for k, v in (await request.form()).items()}
        t, user = manager(request, slug, f.get("csrf", ""))
        code = f.get("reponse", "")
        if code not in utilisation.ANSWERS:
            return back(slug, "err=garage_champ")
        text = utilisation.answer(st, t, check_id, code, user["actor"])
        outcome = "garage_traite" if "déjà" in text else ("garage_confirme" if code != "n" else "garage_disponible")
        if f.get("retour") == "accueil":
            return RedirectResponse(f"/espace/{slug}/alertes?ok={outcome}", status_code=303)
        return back(slug, f"ok={outcome}")

    @r.post("/gestion/garage")
    async def garage_enter(request: Request, slug: str):
        f = {k: str(v) for k, v in (await request.form()).items()}
        t, user = manager(request, slug, f.get("csrf", ""))
        today = datetime.now(t.tz).date()
        vehicle, entered = _uuid(f.get("vehicle_id")), _date(f.get("entered_on"))
        reason = f.get("reason", "")
        if vehicle is None or entered is None or reason not in utilisation.GARAGE_REASONS:
            return back(slug, "err=garage_champ")
        expected = _date(f.get("expected_out"))
        if entered > today or (expected and expected < entered):
            return back(slug, "err=garage_dates")
        stay = st.add_garage_stay(t.id, vehicle, {
            "entered_on": entered, "reason": reason, "garage": (f.get("garage") or "").strip()[:120] or None,
            "details": (f.get("details") or "").strip()[:300] or None, "expected_out": expected,
            "incident_id": _uuid(f.get("incident_id")), "claim_id": _uuid(f.get("claim_id"))}, user["actor"])
        if stay is None:
            return back(slug, "err=garage_deja")
        st.audit(t.id, user["actor"], "garage_entree", "vehicle", vehicle, {"motif": reason, "le": entered.isoformat()})
        return back(slug, "ok=garage_entree")

    @r.post("/gestion/garage/{stay_id}/sortie")
    async def garage_leave(request: Request, slug: str, stay_id: UUID):
        f = {k: str(v) for k, v in (await request.form()).items()}
        t, user = manager(request, slug, f.get("csrf", ""))
        today = datetime.now(t.tz).date()
        left = _date(f.get("left_on"))
        if left is None or left > today:
            return back(slug, "err=garage_dates")
        row = st.close_garage_stay(t.id, stay_id, left, user["actor"])
        if row is None:
            return back(slug, "err=garage_dates")
        st.audit(t.id, user["actor"], "garage_sortie", "vehicle", row["vehicle_id"], {"le": left.isoformat()})
        return back(slug, "ok=garage_sortie")

    @r.post("/gestion/garage/{stay_id}/prevue")
    async def garage_expected(request: Request, slug: str, stay_id: UUID):
        f = {k: str(v) for k, v in (await request.form()).items()}
        t, user = manager(request, slug, f.get("csrf", ""))
        expected = _date(f.get("expected_out"))
        if not st.set_garage_expected_out(t.id, stay_id, expected):
            return back(slug, "err=garage_dates")
        return back(slug, "ok=garage_prevue")

    @r.post("/gestion/garage/{stay_id}/annuler")
    async def garage_cancel(request: Request, slug: str, stay_id: UUID):
        f = {k: str(v) for k, v in (await request.form()).items()}
        t, user = manager(request, slug, f.get("csrf", ""))
        row = st.delete_garage_stay(t.id, stay_id)
        if row:
            st.audit(t.id, user["actor"], "garage_annule", "vehicle", row["vehicle_id"],
                     {"entree": row["entered_on"].isoformat()})
        return back(slug, "ok=garage_annule")


def _uuid(raw) -> UUID | None:
    try:
        return UUID(str(raw)) if raw else None
    except ValueError:
        return None
