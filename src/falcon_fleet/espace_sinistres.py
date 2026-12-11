"""Espace client : sinistres (accidents). Liste de l'année avec indicateurs par chauffeur et par véhicule,
fiche de chaque dossier (réponses du chauffeur, responsabilité, assureur, montants, pièces), export CSV et
indicateur « Sinistres » du tableau de bord.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, time
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from . import sinistres
from .dashboard import Item, Kpi, Month, fcfa
from .espace_dossier import MAX_BYTES, sniff
from .files import compress_image

MESSAGES = {
    "sinistre_cree": "Dossier sinistre ouvert.",
    "sinistre_maj": "Dossier sinistre enregistré.",
    "sinistre_supprime": "Sinistre supprimé : le dossier, ses photos et le signalement ont été effacés.",
    "sinistre_piece": "Pièce rangée dans le dossier du sinistre (et dans le dossier administratif du véhicule).",
}
ERRORS = {
    "sinistre_champ": "Indiquez au moins la date et le véhicule ou le chauffeur.",
    "sinistre_montant": "Montant invalide : saisissez un nombre entier de FCFA.",
    "sinistre_dates": "Date invalide : elle ne peut pas être dans le futur.",
    "sinistre_fichier": "Fichier refusé : photo (JPEG, PNG, WebP) ou PDF de 10 Mo au plus.",
    "sinistre_vehicule": "Choisissez d'abord le véhicule du sinistre pour y ranger des pièces.",
}
AMOUNTS = ("repair_cost_fcfa", "other_cost_fcfa", "deductible_fcfa", "compensation_fcfa")

SINISTRES = """{% extends "base" %}{% block title %}Sinistres{% endblock %}{% block crumb %}Sinistres{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Sinistres</h1><p>Accidents de l'année {{ year }} : dossiers, responsabilité, coûts et immobilisation · par chauffeur et par véhicule</p></div>
<div class="btns"><a class="btn" href="{{ base }}/sinistres?annee={{ year - 1 }}">{{ icon('back') }}{{ year - 1 }}</a>{% if year < this_year %}<a class="btn" href="{{ base }}/sinistres?annee={{ year + 1 }}">{{ year + 1 }}</a>{% endif %}
<a class="btn" href="{{ base }}/sinistres.csv?annee={{ year }}">Télécharger (CSV)</a>{% if user.role == 'gestion' %}<a class="btn primary" href="#nouveau">Nouveau sinistre</a>{% endif %}</div></div>
<div class="kpis compact">
<div class="kpi {{ 'warning' if s.count else 'good' }}"><span class="label">Sinistres</span><span class="value">{{ s.count }}</span><span class="sub">{% if s.injuries %}dont {{ s.injuries }} avec blessé{{ 's' if s.injuries > 1 }}{% else %}aucun blessé déclaré{% endif %}</span></div>
<div class="kpi {{ 'critical' if s.liable_rate and s.liable_rate >= 0.5 else '' }}"><span class="label">Part responsable</span><span class="value">{{ pct(s.liable_rate) }}</span><span class="sub">{{ s.liable }} responsable{{ 's' if s.liable > 1 }} ou partagé{{ 's' if s.liable > 1 }}{% if s.to_settle %} · {{ s.to_settle }} à déterminer{% endif %}</span></div>
<div class="kpi {{ 'warning' if s.open else '' }}"><span class="label">Dossiers ouverts</span><span class="value">{{ s.open }}</span><span class="sub">en attente d'indemnisation ou de clôture</span></div>
<div class="kpi"><span class="label">Coût des sinistres</span><span class="value">{{ fcfa(s.cost) }}</span><span class="sub">réparations et autres frais · {{ fcfa(s.compensation) }} d'indemnités reçues</span></div>
<div class="kpi {{ 'warning' if s.remaining else '' }}"><span class="label">Reste à charge</span><span class="value">{{ fcfa(s.remaining) }}</span><span class="sub">coût moins indemnités</span></div>
<div class="kpi"><span class="label">Immobilisation</span><span class="value">{{ s.garage_days }} j</span><span class="sub">au garage après un sinistre</span></div>
</div>

<section class="panel"><div class="panel-head"><h2>Dossiers {{ year }}</h2><span>{{ claims|length }} sinistre{{ 's' if claims|length > 1 }} · du plus récent au plus ancien</span></div>
{% if claims %}<div class="tablewrap"><table><thead><tr><th>Date</th><th>Véhicule</th><th>Chauffeur</th><th>Circonstances</th><th>Responsabilité</th><th>État</th><th class="num">Coût</th><th class="num">Reste à charge</th><th>Garage</th><th></th></tr></thead><tbody>
{% for c in claims %}<tr><td>{{ c.occurred_at.astimezone(tz).strftime('%d/%m/%Y') }}</td><td>{{ c.vehicle_label or '—' }}</td><td>{{ c.driver_name or '—' }}</td>
<td class="wrap-text">{{ (c.description or '')[:90] }}{% if c.injuries %} <span class="chip critical">blessés</span>{% endif %}{% if summary(c) %}<br><small class="muted">{{ summary(c) }}</small>{% endif %}</td>
<td><span class="chip {{ liab_level[c.liability] }}">{{ liability[c.liability] }}</span></td><td><span class="chip {{ levels[c.status] }}">{{ statuses[c.status] }}</span></td>
<td class="num">{{ fcfa(cost(c)) if cost(c) else '—' }}</td><td class="num">{{ fcfa(remaining(c)) if remaining(c) is not none else '—' }}</td>
<td>{% if c.garage_entered_on %}{{ garage_days(c, today) }} j{% if not c.garage_left_on %} <span class="chip warning">en cours</span>{% endif %}{% else %}—{% endif %}</td>
<td><a class="btn" href="{{ base }}/sinistres/{{ c.id }}">Ouvrir</a></td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun sinistre en {{ year }}.</p>{% endif %}</section>

{% if claims %}<div class="grid2">
<section class="panel"><div class="panel-head"><h2>Par chauffeur</h2><span>classés par nombre de sinistres</span></div>
<div class="tablewrap"><table><thead><tr><th>Chauffeur</th><th class="num">Sinistres</th><th class="num">Responsable</th><th class="num">Reste à charge</th><th>Dernier</th></tr></thead><tbody>
{% for g in s.by_driver %}<tr><td>{{ g.label }}</td><td class="num"><b>{{ g.count }}</b></td><td class="num">{{ g.liable }}</td><td class="num">{{ fcfa(g.remaining) if g.remaining else '—' }}</td><td>{{ g.last.strftime('%d/%m/%Y') }}</td></tr>{% endfor %}
</tbody></table></div></section>
<section class="panel"><div class="panel-head"><h2>Par véhicule</h2><span>classés par nombre de sinistres</span></div>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th class="num">Sinistres</th><th class="num">Responsable</th><th class="num">Reste à charge</th><th class="num">Garage</th></tr></thead><tbody>
{% for g in s.by_vehicle %}<tr><td>{{ g.label }}</td><td class="num"><b>{{ g.count }}</b></td><td class="num">{{ g.liable }}</td><td class="num">{{ fcfa(g.remaining) if g.remaining else '—' }}</td><td class="num">{{ g.garage_days ~ ' j' if g.garage_days else '—' }}</td></tr>{% endfor %}
</tbody></table></div></section>
</div>
<section class="panel"><div class="panel-head"><h2>Sinistres par mois</h2><span>{{ year }}</span></div>
<div class="monthbars" role="img" aria-label="Sinistres par mois en {{ year }}">{% for m, n in months %}<div class="mb"><b>{{ n or '' }}</b><i><span style="height:{{ (n / peak * 100)|round(1) if peak else 0 }}%"></span></i><small>{{ m }}</small></div>{% endfor %}</div></section>{% endif %}

{% if user.role == 'gestion' %}<section class="panel" id="nouveau"><div class="panel-head"><h2>Nouveau sinistre</h2><span>les accidents signalés par les chauffeurs sur Telegram ouvrent leur dossier tout seuls</span></div>
<form method="post" action="{{ base }}/sinistres" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Date et heure<input type="datetime-local" name="occurred_at" required max="{{ now_local }}"></label>
<label>Véhicule<select name="vehicle_id"><option value="">Choisir…</option>{% for v in vehicles %}<option value="{{ v.id }}">{{ v.label }}</option>{% endfor %}</select></label>
<label>Chauffeur<select name="driver_id"><option value="">Selon les affectations</option>{% for d in drivers %}<option value="{{ d.id }}">{{ d.full_name }}</option>{% endfor %}</select></label>
<label>Lieu<input name="location" maxlength="300" placeholder="Carrefour, quartier…"></label>
<label style="flex-basis:100%">Circonstances<input name="description" maxlength="1000" placeholder="Ce qui s'est passé"></label>
<button class="btn primary">Ouvrir le dossier</button></form>
<p class="note">Sans chauffeur choisi, le dossier prend celui qui était affecté au véhicule à cette date (rubrique Affectations).</p></section>{% endif %}
{% endblock %}"""

SINISTRE = """{% extends "base" %}{% from "sinistre_macros" import yesno %}{% block title %}Sinistre{% endblock %}{% block crumb %}<a href="{{ base }}/sinistres?annee={{ year }}">Sinistres</a> / {{ when }}{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Sinistre du {{ when }}</h1><p>{{ c.vehicle_label or 'Véhicule non précisé' }} · {{ c.driver_name or 'chauffeur non identifié' }}{% if c.location %} · {{ c.location }}{% endif %}</p></div>
<div class="btns"><span class="chip {{ levels[c.status] }}">{{ statuses[c.status] }}</span><span class="chip {{ liab_level[c.liability] }}">{{ liability[c.liability] }}</span></div></div>
<div class="kpis compact">
<div class="kpi"><span class="label">Coût</span><span class="value">{{ fcfa(cost(c)) if cost(c) else '—' }}</span><span class="sub">réparations et autres frais</span></div>
<div class="kpi"><span class="label">Indemnité</span><span class="value">{{ fcfa(c.compensation_fcfa) if c.compensation_fcfa is not none else '—' }}</span><span class="sub">{% if c.deductible_fcfa is not none %}franchise {{ fcfa(c.deductible_fcfa) }}{% else %}versée par l'assureur{% endif %}</span></div>
<div class="kpi {{ 'warning' if remaining(c) else '' }}"><span class="label">Reste à charge</span><span class="value">{{ fcfa(remaining(c)) if remaining(c) is not none else '—' }}</span><span class="sub">coût moins indemnité</span></div>
<div class="kpi {{ 'warning' if c.garage_entered_on and not c.garage_left_on else '' }}"><span class="label">Immobilisation</span><span class="value">{{ garage_days(c, today) ~ ' j' if c.garage_entered_on else '—' }}</span><span class="sub">{% if c.garage_entered_on %}au garage depuis le {{ c.garage_entered_on.strftime('%d/%m/%Y') }}{% if c.garage_left_on %}, sorti le {{ c.garage_left_on.strftime('%d/%m/%Y') }}{% endif %}{% else %}pas de séjour au garage lié{% endif %}</span></div>
</div>

<div class="grid21">
<section class="panel"><div class="panel-head"><h2>Dossier</h2><span>{% if user.role == 'gestion' %}complétez au fil de la déclaration{% else %}lecture seule{% endif %}</span></div>
{% set ro = user.role != 'gestion' %}
<form method="post" action="{{ base }}/sinistres/{{ c.id }}" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Date et heure<input type="datetime-local" name="occurred_at" value="{{ local(c.occurred_at) }}" max="{{ now_local }}" required {{ 'disabled' if ro }}></label>
<label>Véhicule<select name="vehicle_id" {{ 'disabled' if ro }}><option value="">—</option>{% for v in vehicles %}<option value="{{ v.id }}" {{ 'selected' if v.id == c.vehicle_id }}>{{ v.label }}</option>{% endfor %}</select></label>
<label>Chauffeur<select name="driver_id" {{ 'disabled' if ro }}><option value="">—</option>{% for d in drivers %}<option value="{{ d.id }}" {{ 'selected' if d.id == c.driver_id }}>{{ d.full_name }}</option>{% endfor %}</select></label>
<label>Lieu<input name="location" value="{{ c.location or '' }}" maxlength="300" {{ 'disabled' if ro }}></label>
<label style="flex-basis:100%">Circonstances<input name="description" value="{{ c.description or '' }}" maxlength="1000" {{ 'disabled' if ro }}></label>
<label>Tiers impliqué{{ yesno('third_party', c.third_party, ro) }}</label>
<label>Blessés{{ yesno('injuries', c.injuries, ro) }}</label>
<label>Constat<select name="report" {{ 'disabled' if ro }}><option value="">Non renseigné</option>{% for k, l in reports.items() %}<option value="{{ k }}" {{ 'selected' if c.report == k }}>{{ l }}</option>{% endfor %}</select></label>
<label>Responsabilité<select name="liability" {{ 'disabled' if ro }}>{% for k, l in liability.items() %}<option value="{{ k }}" {{ 'selected' if c.liability == k }}>{{ l }}</option>{% endfor %}</select></label>
<label>Assureur<input name="insurer" value="{{ c.insurer or '' }}" maxlength="120" {{ 'disabled' if ro }}></label>
<label>N° de dossier assureur<input name="claim_number" value="{{ c.claim_number or '' }}" maxlength="60" {{ 'disabled' if ro }}></label>
<label>Déclaré le<input type="date" name="declared_on" value="{{ c.declared_on.isoformat() if c.declared_on else '' }}" max="{{ today.isoformat() }}" {{ 'disabled' if ro }}></label>
<label>État<select name="status" {{ 'disabled' if ro }}>{% for k, l in statuses.items() %}<option value="{{ k }}" {{ 'selected' if c.status == k }}>{{ l }}</option>{% endfor %}</select></label>
<label>Réparations (FCFA)<input name="repair_cost_fcfa" inputmode="numeric" value="{{ amount(c.repair_cost_fcfa) }}" {{ 'disabled' if ro }}></label>
<label>Autres frais (FCFA)<input name="other_cost_fcfa" inputmode="numeric" value="{{ amount(c.other_cost_fcfa) }}" placeholder="dépannage, location…" {{ 'disabled' if ro }}></label>
<label>Franchise (FCFA)<input name="deductible_fcfa" inputmode="numeric" value="{{ amount(c.deductible_fcfa) }}" {{ 'disabled' if ro }}></label>
<label>Indemnité reçue (FCFA)<input name="compensation_fcfa" inputmode="numeric" value="{{ amount(c.compensation_fcfa) }}" {{ 'disabled' if ro }}></label>
{% if not ro %}<button class="btn primary">Enregistrer</button>{% endif %}</form>
{% if c.created_by == 'chauffeur' %}<p class="note">Dossier ouvert par le signalement de {{ c.driver_name or 'chauffeur' }} sur Telegram{% if c.driver_step %} · questions en cours au chauffeur{% endif %}. Passer l'état à « Clos » clôt aussi l'incident.</p>{% endif %}
{% if not ro %}<form method="post" action="{{ base }}/sinistres/{{ c.id }}/supprimer" style="margin-top:12px"><input type="hidden" name="csrf" value="{{ csrf }}">
<details class="confirm"><summary class="btn danger">Supprimer ce sinistre</summary><p class="note">Pour un faux sinistre (essai, erreur de déclaration) : le dossier, ses photos et le signalement du chauffeur sont effacés définitivement. Un vrai sinistre sans suite se clôt avec l'état « Clos ».</p><button class="btn danger">Confirmer la suppression</button></details></form>{% endif %}</section>

<div style="display:grid;gap:20px;align-content:start">
<section class="panel"><div class="panel-head"><h2>Pièces</h2><span>{{ pieces|length }} pièce{{ 's' if pieces|length > 1 }}</span></div>
{% if pieces %}<div class="tablewrap"><table><thead><tr><th>Pièce</th><th>Ajoutée</th><th></th></tr></thead><tbody>
{% for p in pieces %}<tr><td>{{ piece_kinds.get(p.kind, p.title) }}{% if p.note %}<br><small class="muted">{{ p.note[:120] }}</small>{% endif %}</td><td>{{ p.created_at.astimezone(tz).strftime('%d/%m %H:%M') }}</td>
<td>{{ viewer(base ~ '/administratif/fichier/piece/' ~ p.id, p.file_key, p.id, 'Voir', piece_kinds.get(p.kind, p.title) ~ ' · ' ~ when) }}</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucune pièce : les photos envoyées par le chauffeur juste après l'accident arrivent ici.</p>{% endif %}
{% if user.role == 'gestion' %}<form method="post" action="{{ base }}/sinistres/{{ c.id }}/pieces" enctype="multipart/form-data" class="formrow" style="margin-top:12px"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Type<select name="kind">{% for k, l in piece_kinds.items() %}<option value="{{ k }}">{{ l }}</option>{% endfor %}</select></label>
<label>Fichier<input type="file" name="file" accept="image/jpeg,image/png,image/webp,application/pdf" required></label>
<button class="btn">Ajouter</button></form>{% endif %}</section>

<section class="panel"><div class="panel-head"><h2>Garage</h2></div>
{% if c.garage_stay_id %}<p>{{ c.garage_name or 'Garage' }} : entré le {{ c.garage_entered_on.strftime('%d/%m/%Y') }}{% if c.garage_left_on %}, sorti le {{ c.garage_left_on.strftime('%d/%m/%Y') }}{% else %}, toujours immobilisé{% endif %}.</p>
{% if user.role == 'gestion' %}<div class="btns"><a class="btn" href="{{ base }}/gestion/garage">Gérer la sortie</a></div>{% endif %}
{% elif c.vehicle_id and user.role == 'gestion' %}<p class="muted">Le véhicule n'est pas passé au garage pour ce sinistre.</p>
<div class="btns"><a class="btn" href="{{ base }}/gestion/garage?vehicule={{ c.vehicle_id }}&amp;sinistre={{ c.id }}{% if c.incident_id %}&amp;incident={{ c.incident_id }}{% endif %}&amp;motif=accident&amp;details={{ ('Sinistre du ' ~ when)|urlencode }}">Mettre au garage</a></div>
{% else %}<p class="muted">Pas de séjour au garage lié.</p>{% endif %}</section>
</div></div>
{% endblock %}"""

YESNO = """{% macro yesno(name, value, ro) %}<select name="{{ name }}" {{ 'disabled' if ro }}><option value="">Non renseigné</option><option value="1" {{ 'selected' if value == true }}>Oui</option><option value="0" {{ 'selected' if value == false }}>Non</option></select>{% endmacro %}"""

LIABILITY_LEVEL = {"a_determiner": "warning", "responsable": "critical", "non_responsable": "good", "partage": "info"}


def pct(x: float | None) -> str:
    return "—" if x is None else f"{round(x * 100)} %"


def year_window(year: int, tz) -> tuple[datetime, datetime]:
    return datetime.combine(date(year, 1, 1), time(0), tz), datetime.combine(date(year + 1, 1, 1), time(0), tz)


def _year(annee: str | None, mois: str | None, today: date) -> int:
    if annee and annee.isdigit() and 2000 <= int(annee) <= today.year:
        return int(annee)
    if mois:
        return Month.parse(mois, today).start.year
    return today.year


def _amount(raw: str | None) -> int | None:
    raw = (raw or "").replace(" ", "").replace(" ", "").replace("\xa0", "").replace(".", "")
    if not raw:
        return None
    value = int(raw)
    if value < 0 or value > 10 ** 11:
        raise ValueError(raw)
    return value


def _bool(raw: str | None) -> bool | None:
    return {"1": True, "0": False}.get(raw or "")


def _uuid(raw: str | None) -> UUID | None:
    try:
        return UUID(raw) if raw else None
    except ValueError:
        return None


def _local_dt(raw: str | None, tz) -> datetime | None:
    try:
        return datetime.fromisoformat(raw).replace(tzinfo=tz) if raw else None
    except ValueError:
        return None


def _day(raw: str | None) -> date | None:
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def overview_kpi(st, t, month: Month) -> Kpi:
    """Indicateur « Sinistres » du tableau de bord : accidents de la période, part responsable, dossiers ouverts."""
    start = datetime.combine(month.start, time(0), t.tz)
    end = datetime.combine(month.end, time(23, 59, 59), t.tz)
    claims = st.claims(t.id, start, end)
    s = sinistres.summarize(claims, datetime.now(t.tz).date(), t.tz)
    open_all = len(st.claims_to_complete(t.id))
    parts = []
    if s.count:
        parts.append(f"{s.liable} responsable{'s' if s.liable > 1 else ''}" if s.liable else "aucun responsable")
        if s.remaining:
            parts.append(f"reste {fcfa(s.remaining)}")
    if open_all:
        parts.append(f"{open_all} dossier{'s' if open_all > 1 else ''} à compléter")
    return Kpi("Sinistres", str(s.count), " · ".join(parts) or "aucun accident", "sinistres",
               "critical" if s.injuries else ("warning" if s.count or open_all else "good"))


def claim_items(st, t, listed: set) -> list[Item]:
    """Dossiers encore « ouverts » (rubrique Alertes), sauf ceux déjà présents par leur incident (listed)."""
    out = []
    for c in st.claims_to_complete(t.id):
        day = c["occurred_at"].astimezone(t.tz).date()
        if c["id"] in listed:
            continue
        out.append(Item("critical" if c["injuries"] else "warning", "Sinistre",
                        f"{c['vehicle_label'] or 'Véhicule non précisé'} : dossier du {day:%d/%m/%Y} à compléter",
                        "Responsabilité, assureur et déclaration à renseigner"
                        + (" · blessés signalés" if c["injuries"] else ""), claim_id=c["id"]))
    return out


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """Routes (h : store, tenant_or_404, require, check_csrf, page, save, headers)."""
    st = h.store

    def common(t, today) -> dict:
        tz = t.tz
        return dict(tz=tz, today=today, statuses=sinistres.STATUSES, levels=sinistres.STATUS_LEVEL,
                    liability=sinistres.LIABILITY, liab_level=LIABILITY_LEVEL, reports=sinistres.REPORTS,
                    piece_kinds=sinistres.PIECE_KINDS, cost=sinistres.cost, remaining=sinistres.remaining,
                    garage_days=sinistres.garage_days, summary=sinistres.driver_summary, pct=pct,
                    now_local=f"{datetime.now(tz):%Y-%m-%dT%H:%M}",
                    vehicles=[v for v in st.vehicle_rows(t.id) if v["active"]],
                    drivers=[d for d in st.driver_rows(t.id) if d["active"]])

    @r.get("/sinistres", response_class=HTMLResponse)
    def claims_page(request: Request, slug: str, annee: str | None = None, mois: str | None = None):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        today = datetime.now(t.tz).date()
        year = _year(annee, mois, today)
        claims = st.claims(t.id, *year_window(year, t.tz))
        s = sinistres.summarize(claims, today, t.tz)
        months = sinistres.monthly(claims, year, t.tz)
        return h.page("sinistres", request, t, user, page="sinistres", mois=mois or "", year=year,
                      this_year=today.year, claims=claims, s=s, months=months,
                      peak=max(n for _, n in months), **common(t, today))

    @r.get("/sinistres.csv")
    def claims_csv(request: Request, slug: str, annee: str | None = None):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        today = datetime.now(t.tz).date()
        year = _year(annee, None, today)
        out = io.StringIO()
        out.write("﻿")  # Excel reconnaît l'UTF-8 (accents)
        w = csv.writer(out, delimiter=";", lineterminator="\r\n")
        w.writerow(["Date", "Véhicule", "Plaque", "Chauffeur", "Lieu", "Circonstances", "Tiers", "Blessés", "Constat",
                    "Responsabilité", "Assureur", "N° dossier", "Déclaré le", "État", "Réparations (FCFA)",
                    "Autres frais (FCFA)", "Franchise (FCFA)", "Indemnité (FCFA)", "Reste à charge (FCFA)",
                    "Jours au garage", "Pièces"])
        yn = lambda b: "" if b is None else ("oui" if b else "non")  # noqa: E731
        num = lambda x: "" if x is None else f"{x:.0f}"  # noqa: E731
        for c in st.claims(t.id, *year_window(year, t.tz)):
            w.writerow([f"{c['occurred_at'].astimezone(t.tz):%d/%m/%Y %H:%M}", c["vehicle_label"] or "",
                        c["plate"] or "", c["driver_name"] or "", c["location"] or "", c["description"] or "",
                        yn(c["third_party"]), yn(c["injuries"]), sinistres.REPORTS.get(c["report"], ""),
                        sinistres.LIABILITY[c["liability"]], c["insurer"] or "", c["claim_number"] or "",
                        f"{c['declared_on']:%d/%m/%Y}" if c["declared_on"] else "", sinistres.STATUSES[c["status"]],
                        num(c["repair_cost_fcfa"]), num(c["other_cost_fcfa"]), num(c["deductible_fcfa"]),
                        num(c["compensation_fcfa"]), num(sinistres.remaining(c)),
                        sinistres.garage_days(c, today) or "", c["pieces"]])
        st.audit(t.id, user["actor"], "export_sinistres", "tenant", t.id, {"annee": year})
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={**h.headers, "Content-Disposition":
                                 f'attachment; filename="sinistres-{t.slug}-{year}.csv"'})

    def claim_or_404(t, claim_id: UUID) -> dict:
        c = st.claim(t.id, claim_id)
        if c is None:
            raise HTTPException(status_code=404)
        return c

    @r.get("/sinistres/{claim_id}", response_class=HTMLResponse)
    def claim_page(request: Request, slug: str, claim_id: UUID):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        today = datetime.now(t.tz).date()
        c = claim_or_404(t, claim_id)
        local = c["occurred_at"].astimezone(t.tz)
        ctx = common(t, today)
        # Un véhicule ou un chauffeur désactivé depuis reste affiché dans le dossier.
        if c["vehicle_id"] and all(v["id"] != c["vehicle_id"] for v in ctx["vehicles"]):
            ctx["vehicles"] = [{"id": c["vehicle_id"], "label": c["vehicle_label"]}] + ctx["vehicles"]
        if c["driver_id"] and all(d["id"] != c["driver_id"] for d in ctx["drivers"]):
            ctx["drivers"] = [{"id": c["driver_id"], "full_name": c["driver_name"]}] + list(ctx["drivers"])
        return h.page("sinistre", request, t, user, page="sinistres", mois="", c=c, year=local.year,
                      when=f"{local:%d/%m/%Y}", pieces=st.claim_pieces(t.id, claim_id),
                      local=lambda dt: f"{dt.astimezone(t.tz):%Y-%m-%dT%H:%M}",
                      amount=lambda x: "" if x is None else f"{x:.0f}", **ctx)

    def manager(request: Request, slug: str, form) -> tuple:
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        h.check_csrf(user, str(form.get("csrf", "")))
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        return t, user

    def back(slug: str, target: str, q: str):
        return RedirectResponse(f"/espace/{slug}/sinistres{target}?{q}", status_code=303)

    @r.post("/sinistres")
    async def claim_create(request: Request, slug: str):
        form = await request.form()
        t, user = manager(request, slug, form)
        f = {k: str(v).strip() for k, v in form.items() if isinstance(v, str)}
        at = _local_dt(f.get("occurred_at"), t.tz)
        vehicle, driver = _uuid(f.get("vehicle_id")), _uuid(f.get("driver_id"))
        if at is None or not (vehicle or driver):
            return back(slug, "", "err=sinistre_champ#nouveau")
        if at > datetime.now(t.tz):
            return back(slug, "", "err=sinistre_dates#nouveau")
        if driver is None and vehicle:
            driver = st.driver_at(t.id, vehicle, at)
        claim_id = st.add_claim(t.id, {"occurred_at": at, "vehicle_id": vehicle, "driver_id": driver,
                                       "location": f.get("location", "")[:300] or None,
                                       "description": f.get("description", "")[:1000] or None}, user["actor"])
        st.audit(t.id, user["actor"], "sinistre_ouvert", "claim", claim_id, None)
        return back(slug, f"/{claim_id}", "ok=sinistre_cree")

    @r.post("/sinistres/{claim_id}")
    async def claim_update(request: Request, slug: str, claim_id: UUID):
        form = await request.form()
        t, user = manager(request, slug, form)
        claim_or_404(t, claim_id)
        f = {k: str(v).strip() for k, v in form.items() if isinstance(v, str)}
        at, declared = _local_dt(f.get("occurred_at"), t.tz), _day(f.get("declared_on"))
        today = datetime.now(t.tz).date()
        if at is None or at > datetime.now(t.tz) or (declared and declared > today):
            return back(slug, f"/{claim_id}", "err=sinistre_dates")
        try:
            amounts = {k: _amount(f.get(k)) for k in AMOUNTS}
        except ValueError:
            return back(slug, f"/{claim_id}", "err=sinistre_montant")
        status = f.get("status") if f.get("status") in sinistres.STATUSES else "ouvert"
        values = {
            "occurred_at": at, "vehicle_id": _uuid(f.get("vehicle_id")), "driver_id": _uuid(f.get("driver_id")),
            "location": f.get("location", "")[:300] or None, "description": f.get("description", "")[:1000] or None,
            "third_party": _bool(f.get("third_party")), "injuries": _bool(f.get("injuries")),
            "report": f.get("report") if f.get("report") in sinistres.REPORTS else None,
            "liability": f.get("liability") if f.get("liability") in sinistres.LIABILITY else "a_determiner",
            "insurer": f.get("insurer", "")[:120] or None, "claim_number": f.get("claim_number", "")[:60] or None,
            "declared_on": declared or (today if status == "declare" else None), "status": status,
            "closed_on": today if status == "clos" else None, **amounts,
        }
        st.update_claim(t.id, claim_id, values)
        st.audit(t.id, user["actor"], "sinistre_maj", "claim", claim_id,
                 {"etat": status, "responsabilite": values["liability"]})
        return back(slug, f"/{claim_id}", "ok=sinistre_maj")

    @r.post("/sinistres/{claim_id}/supprimer")
    async def claim_delete(request: Request, slug: str, claim_id: UUID):
        form = await request.form()
        t, user = manager(request, slug, form)
        gone = st.delete_claim(t.id, claim_id)
        if gone is None:
            raise HTTPException(status_code=404)
        day = gone["occurred_at"].astimezone(t.tz)
        st.audit(t.id, user["actor"], "sinistre_supprime", "claim", claim_id,
                 {"date": f"{day:%d/%m/%Y %H:%M}", "vehicule": gone["vehicle_label"], "chauffeur": gone["driver_name"],
                  "etat": gone["status"], "pieces": gone["pieces"], "incident": str(gone["incident_id"] or "")})
        return RedirectResponse(f"/espace/{slug}/sinistres?annee={day.year}&ok=sinistre_supprime", status_code=303)

    @r.post("/sinistres/{claim_id}/pieces")
    async def claim_piece(request: Request, slug: str, claim_id: UUID):
        form = await request.form()
        t, user = manager(request, slug, form)
        c = claim_or_404(t, claim_id)
        if not c["vehicle_id"]:
            return back(slug, f"/{claim_id}", "err=sinistre_vehicule")
        kind = str(form.get("kind") or "")
        if kind not in sinistres.PIECE_KINDS:
            raise HTTPException(status_code=400)
        upload = form.get("file")
        content = await upload.read(MAX_BYTES + 1) if isinstance(upload, UploadFile) else b""
        media_type = sniff(content)
        if not content or len(content) > MAX_BYTES or media_type is None:
            return back(slug, f"/{claim_id}", "err=sinistre_fichier")
        content, media_type = compress_image(content, media_type)
        key = h.save(t, content, media_type)
        day = c["occurred_at"].astimezone(t.tz)
        piece_id = st.add_claim_piece(t.id, claim_id, c["vehicle_id"], kind=kind,
                                      title=f"{sinistres.PIECE_KINDS[kind]} · sinistre du {day:%d/%m/%Y}",
                                      file_key=key, media_type=media_type,
                                      added_by=user["full_name"] if not user.get("falcon") else "FALCON",
                                      doc_date=day.date())
        st.audit(t.id, user["actor"], "sinistre_piece", "vehicle_piece", piece_id, {"type": kind})
        return back(slug, f"/{claim_id}", "ok=sinistre_piece")
