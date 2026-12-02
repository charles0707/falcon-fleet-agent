"""Espace client : tableau de bord de la flotte, sous /espace/<client>.

Pages HTML rendues par le serveur, sans JavaScript. Chaque client a sa propre adresse de connexion ;
les comptes (e-mail, mot de passe provisoire) sont créés par FALCON dans l'espace d'administration.
Session dans un cookie signé limité à /espace/<client> (HttpOnly, SameSite=Strict), jeton anti-CSRF
sur chaque formulaire. Toutes les lectures passent par la Row Level Security du client.
"""

from __future__ import annotations

import csv
import hashlib
import hmac
import io
import logging
import mimetypes
import secrets
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from datetime import datetime
from pathlib import Path
from typing import Callable
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import DictLoader, Environment, select_autoescape

from .dashboard import (ANOMALY_TITLES, CATEGORY_LABELS, GROUPS, STATUS_LABELS, Month, anomaly_text,
                        build_overview, fcfa, number)
from . import espace_gestion
from .espace_store import EspaceStore
from .store import PostgresStore
from .vault import Vault, check_password, hash_password

log = logging.getLogger("falcon_fleet")

COOKIE = "falcon_espace"
SESSION_TTL_S = 12 * 3600
ADMIN_SESSION_TTL_S = 8 * 3600
MAX_FAILURES, LOCK_S, MAX_TRACKED = 5, 15 * 60, 10_000
MIN_PASSWORD = 12
ROLES = {"lecture": "Consultation", "gestion": "Gestion"}

MESSAGES = {
    "mot_de_passe": "Mot de passe changé.",
    "valide": "Reçu validé : il est compté dans les dépenses et justifie les avances du chauffeur.",
    "rejete": "Reçu rejeté. Le chauffeur en est informé par l'assistant.",
}
ERRORS = {
    "connexion": "E-mail ou mot de passe incorrect.",
    "formulaire": "Formulaire expiré : rechargez la page et recommencez.",
    "mot_de_passe": f"Mot de passe actuel incorrect, ou nouveau mot de passe trop court ({MIN_PASSWORD} caractères au moins).",
    "provisoire": "Choisissez votre mot de passe personnel avant de continuer.",
    "deja_traite": "Ce reçu a déjà été traité : rien n'a été changé.",
}

ALL_MESSAGES = {**MESSAGES, **espace_gestion.MESSAGES}
ALL_ERRORS = {**ERRORS, **espace_gestion.ERRORS}


@dataclass
class EspaceDeps:
    store: EspaceStore
    vault: Vault
    # Envoi d'un message Telegram au chauffeur (reçu rejeté) ; None : pas de notification.
    notify: Callable[[object, int, str], None] | None = None
    files_root: str | None = None
    secure_cookie: bool = True
    failures: dict = field(default_factory=dict)


# -- gabarits -----------------------------------------------------------------------------------------

BASE = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}Tableau de bord{% endblock %} · {{ t.name }}</title>
<style>
:root{--bg:#eef1f0;--surface:#fff;--surface-2:#f5f7f6;--ink:#18211f;--muted:#5b6764;--line:#d5dcda;--grid:#e6ebe9;
--accent:#0d6b5a;--accent-soft:#d9ece7;--s-carburant:#257de0;--s-entretien:#f47230;--s-autres:#00b894;
--critical:#c62828;--critical-soft:#fde7e7;--warning:#9a5b00;--warning-soft:#fbeedb;--good:#1b7f3b;--good-soft:#e3f3e7;--info:#3c5a99;--info-soft:#e6ecf8;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#111716;--surface:#182120;--surface-2:#1d2827;--ink:#e5ecea;--muted:#9aa8a4;--line:#2b3735;--grid:#24302e;
--accent:#5cc4ab;--accent-soft:#1d3832;--s-carburant:#338ced;--s-entretien:#e76624;--s-autres:#00a888;
--critical:#ff8a80;--critical-soft:#3d1f1f;--warning:#f0b35c;--warning-soft:#3a2d1a;--good:#6fd38d;--good-soft:#1c3324;--info:#9db4ec;--info-soft:#1f2a42;color-scheme:dark}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 "Segoe UI",system-ui,-apple-system,Roboto,sans-serif}
a{color:var(--accent)}
.topbar{position:sticky;top:0;z-index:5;background:var(--surface);border-bottom:1px solid var(--line)}
.topbar-in{max-width:1240px;margin:0 auto;padding:10px 16px;display:flex;flex-wrap:wrap;align-items:center;gap:8px 20px}
.brand{font-weight:700;font-size:16px;display:flex;align-items:center;gap:8px;color:var(--ink);text-decoration:none}
.brand i{width:24px;height:24px;border-radius:7px;background:var(--accent);display:inline-block}
nav{display:flex;gap:4px;flex-wrap:wrap}
nav a{color:var(--muted);text-decoration:none;font-weight:500;padding:5px 10px;border-radius:7px}
nav a:hover,nav a:focus-visible,nav a.on{background:var(--accent-soft);color:var(--ink);outline:none}
.who{margin-left:auto;font-size:13px;color:var(--muted);display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.wrap{max-width:1240px;margin:0 auto;padding:20px 16px 56px;display:flex;flex-direction:column;gap:18px}
.pagehead{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:6px 16px}
h1{font-size:clamp(21px,3vw,27px);margin:0}h2{font-size:17px;margin:0}
.pagehead p{margin:0;color:var(--muted)}
.months{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.panel{background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:16px;display:flex;flex-direction:column;gap:12px;min-width:0;scroll-margin-top:70px}
.panel-head{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:4px 12px}
.panel-head span{color:var(--muted);font-size:13px}
.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:18px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}
.kpi{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:12px 14px;display:flex;flex-direction:column;gap:2px}
.kpi .label{font-size:12px;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;font-weight:600}
.kpi .value{font-size:23px;font-weight:650;font-variant-numeric:tabular-nums}
.kpi .sub{font-size:12px;color:var(--muted)}
.queue{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px}
.queue li{display:grid;grid-template-columns:auto 1fr auto;gap:10px 12px;align-items:center;padding:10px 12px;border-radius:10px;background:var(--surface-2);border-left:4px solid var(--line)}
.queue li.critical{border-left-color:var(--critical)}.queue li.warning{border-left-color:var(--warning)}.queue li.info{border-left-color:var(--info)}
.queue .txt{min-width:0}.queue .txt b{display:block}.queue .txt small{color:var(--muted)}
.empty{color:var(--muted);margin:0}
.chip{font-size:11px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;padding:2px 8px;border-radius:99px;white-space:nowrap;display:inline-block}
.chip.critical{background:var(--critical-soft);color:var(--critical)}.chip.warning{background:var(--warning-soft);color:var(--warning)}
.chip.info{background:var(--info-soft);color:var(--info)}.chip.good{background:var(--good-soft);color:var(--good)}
.chip.muted{background:var(--surface-2);color:var(--muted);border:1px solid var(--line)}
.btns{display:flex;gap:6px;flex-wrap:wrap;justify-content:flex-end}.btns form{margin:0}
.btn{font:600 12px/1.4 inherit;font-family:inherit;border-radius:7px;padding:5px 10px;cursor:pointer;border:1px solid var(--line);background:var(--surface);color:var(--ink);text-decoration:none;display:inline-block}
.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--surface)}
.btn:focus-visible{outline:3px solid var(--accent);outline-offset:2px}
.tablewrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);white-space:nowrap;vertical-align:top}
td.wrap-text{white-space:normal;min-width:220px}
th{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);font-weight:600}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
tfoot td{font-weight:700;border-bottom:0}
small.m,.m{color:var(--muted)}
.legend{display:flex;flex-wrap:wrap;gap:6px 16px;font-size:12px;color:var(--muted)}
.legend span{display:inline-flex;align-items:center;gap:6px}.legend i{width:10px;height:10px;border-radius:3px;display:inline-block}
.bars{display:flex;flex-direction:column;gap:10px}
.bar{display:grid;grid-template-columns:minmax(90px,170px) 1fr;gap:10px;align-items:center}
.bar .name{font-size:12px;text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar .track{display:flex;align-items:center;gap:8px;min-width:0}
.bar .fill{display:flex;gap:2px;height:18px;flex:none}
.bar .fill span{height:100%;min-width:2px}.bar .fill span:first-child{border-radius:4px 0 0 4px}.bar .fill span:last-child{border-radius:0 4px 4px 0}
.bar .fill span:only-child{border-radius:4px}
.bar .total{font-size:12px;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
.axis{display:grid;grid-template-columns:minmax(90px,170px) 1fr;gap:10px;font-size:11px;color:var(--muted)}
.axis div{display:flex;justify-content:space-between}
.timeline{list-style:none;margin:0;padding:0}
.timeline li{display:grid;grid-template-columns:96px 1fr auto;gap:10px;align-items:center;padding:7px 0;border-bottom:1px solid var(--grid)}
.timeline .d{font-variant-numeric:tabular-nums;font-weight:600}
.report{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}
.report div{background:var(--surface-2);border-radius:10px;padding:10px 12px}
.report b{display:block;font-size:18px;font-variant-numeric:tabular-nums}
.report small{color:var(--muted)}
.note{font-size:12px;color:var(--muted);margin:0}
.flash{padding:10px 12px;border-radius:10px;border:1px solid var(--line);background:var(--surface)}
.flash.ok{color:var(--good)}.flash.err{color:var(--critical)}
form.stack{display:flex;flex-direction:column;gap:12px}
label{display:block;font-size:13px;color:var(--muted)}
input{display:block;width:100%;margin-top:4px;font:inherit;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:8px 10px}
button.big{font:inherit;font-weight:600;border:0;border-radius:8px;padding:9px 14px;background:var(--accent);color:var(--surface);cursor:pointer}
.narrow{max-width:400px;width:100%;margin:40px auto}
{{ gestion_css|safe }}
.switch{display:flex;gap:6px;align-items:center;margin:0}.switch select{font:inherit;font-size:13px;color:var(--ink);background:var(--bg);border:1px solid var(--line);border-radius:7px;padding:4px 6px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
@media (max-width:560px){.queue li{grid-template-columns:1fr}.btns{justify-content:flex-start}.timeline li{grid-template-columns:80px 1fr}.timeline li .chip{grid-column:2}}
</style></head><body>
{% if user %}<header class="topbar"><div class="topbar-in">
<a class="brand" href="{{ base }}"><i aria-hidden="true"></i>Falcon Fleet</a>
<nav aria-label="Sections">
<a href="{{ base }}?mois={{ mois }}" class="{{ 'on' if page == 'home' }}">Vue d'ensemble</a>
<a href="{{ base }}/depenses?mois={{ mois }}" class="{{ 'on' if page == 'depenses' }}">Dépenses et reçus</a>
{% if user.role == 'gestion' %}<a href="{{ base }}/gestion" class="{{ 'on' if page == 'gestion' }}">Gestion</a>{% endif %}
<a href="{{ base }}/compte" class="{{ 'on' if page == 'compte' }}">Mon compte</a></nav>
<div class="who">{% if user.falcon %}<span class="chip info">Compte FALCON</span>
<form method="get" action="/admin/espace" class="switch"><label class="sr">Client</label><select name="client" aria-label="Changer de client">{% for c in clients %}<option value="{{ c.slug }}" {{ 'selected' if c.slug == t.slug }}>{{ c.name }}</option>{% endfor %}</select><button class="btn">Ouvrir</button></form>
<a class="btn" href="/admin">Administration</a>{% else %}<span>{{ t.name }} · {{ user.full_name }}</span>{% endif %}
<form method="post" action="{{ base }}/deconnexion" style="margin:0"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Se déconnecter</button></form></div>
</div></header>{% endif %}
<div class="wrap">{% if ok %}<div class="flash ok" role="status">{{ ok }}</div>{% endif %}{% if err %}<div class="flash err" role="alert">{{ err }}</div>{% endif %}
{% block body %}{% endblock %}</div></body></html>"""

LOGIN = """{% extends "base" %}{% block title %}Connexion{% endblock %}{% block body %}
<section class="panel narrow"><div><h1>{{ t.name }}</h1><p class="m" style="margin:4px 0 0">Tableau de bord de la flotte</p></div>
<form method="post" action="{{ base }}/connexion" class="stack"><input type="hidden" name="csrf" value="{{ login_csrf }}">
<label>E-mail<input name="email" type="email" autocomplete="username" required></label>
<label>Mot de passe<input name="password" type="password" autocomplete="current-password" required></label>
<button class="big">Se connecter</button></form>
<p class="note">Accès fourni par FALCON. Mot de passe oublié : contactez votre interlocuteur FALCON.</p></section>{% endblock %}"""

ACCOUNT = """{% extends "base" %}{% block title %}Mon compte{% endblock %}{% block body %}
<section class="panel narrow"><h1>Mon compte</h1>{% if user.falcon %}
<p>Vous consultez cet espace avec votre compte FALCON. Votre mot de passe se change dans <a href="/admin/compte">l'administration</a>.</p></section>{% else %}
<p class="m" style="margin:0">{{ user.full_name }} · {{ user.email }} · {{ roles[user.role] }}</p>
<form method="post" action="{{ base }}/compte" class="stack"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Mot de passe actuel{% if user.must_change_password %} (provisoire){% endif %}<input name="current" type="password" autocomplete="current-password" required></label>
<label>Nouveau mot de passe ({{ min_password }} caractères au moins)<input name="new" type="password" autocomplete="new-password" minlength="{{ min_password }}" required></label>
<button class="big">Changer le mot de passe</button></form></section>{% endif %}{% endblock %}"""

HOME = """{% extends "base" %}{% block body %}
<div class="pagehead"><h1>Vue d'ensemble · {{ o.month.label }}</h1>
<div class="months"><a class="btn" href="{{ base }}?mois={{ o.month.previous.key }}">‹ {{ o.month.previous.label }}</a>
{% if o.month.next.start <= o.today %}<a class="btn" href="{{ base }}?mois={{ o.month.next.key }}">{{ o.month.next.label }} ›</a>{% endif %}
<span class="m">Données du {{ now }}</span></div></div>

<section class="panel" id="a-traiter"><div class="panel-head"><h2>À traiter</h2><span>{{ o.queue|length }} élément{{ 's' if o.queue|length > 1 }} ouvert{{ 's' if o.queue|length > 1 }} · situation du jour</span></div>
{% if o.queue %}<ul class="queue">{% for it in o.queue %}<li class="{{ it.level }}"><span class="chip {{ it.level }}">{{ it.chip }}</span>
<div class="txt"><b>{{ it.title }}</b>{% if it.detail %}<small>{{ it.detail }}</small>{% endif %}</div>
<div class="btns">{% if it.expense_id %}{% if it.has_photo %}<a class="btn" href="{{ base }}/pieces/{{ it.expense_id }}" target="_blank" rel="noopener">Voir la photo</a>{% endif %}
{% if user.role == 'gestion' %}<form method="post" action="{{ base }}/depenses/{{ it.expense_id }}/valider"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn primary">Valider</button></form>
<form method="post" action="{{ base }}/depenses/{{ it.expense_id }}/rejeter"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Rejeter</button></form>{% endif %}{% endif %}
{% if user.role == 'gestion' %}{% if it.plan_id %}<form method="post" action="{{ base }}/gestion/entretiens/{{ it.plan_id }}/fait"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="retour" value="accueil"><button class="btn primary">Fait aujourd'hui</button></form>
<a class="btn" href="{{ base }}/gestion#plan-{{ it.plan_id }}">Autre date</a>{% endif %}
{% if it.incident_id %}<form method="post" action="{{ base }}/gestion/incidents/{{ it.incident_id }}/clore"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="retour" value="accueil"><button class="btn primary">Clore</button></form>{% endif %}
{% if it.document %}<a class="btn primary" href="{{ base }}/gestion?vehicule={{ it.document[0] or '' }}&amp;type={{ it.document[1] or '' }}#documents">Saisir le nouveau document</a>{% endif %}
{% if it.driver_id %}<a class="btn" href="{{ base }}/gestion?chauffeur={{ it.driver_id }}#avances">Gérer les avances</a>{% endif %}{% endif %}</div></li>{% endfor %}</ul>
{% else %}<p class="empty">Rien à traiter aujourd'hui.</p>{% endif %}</section>

<div class="kpis">{% for k in o.kpis %}<div class="kpi"><span class="label">{{ k[0] }}</span><span class="value">{{ k[1] }}</span><span class="sub">{{ k[2] }}</span></div>{% endfor %}</div>

<section class="panel" id="parc"><div class="panel-head"><h2>Parc</h2><span>{{ o.fleet|length }} véhicule{{ 's' if o.fleet|length > 1 }} actif{{ 's' if o.fleet|length > 1 }}</span></div>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Chauffeur</th><th class="num">Compteur (km)</th><th class="num">Km du mois</th><th>Prochain document</th><th>Entretien</th><th class="num">Dépenses du mois</th></tr></thead><tbody>
{% for v in o.fleet %}<tr><td><b>{{ v.label }}</b>{% if v.plate and v.plate not in v.label %}<br><small class="m">{{ v.plate }}</small>{% endif %}</td><td>{{ v.drivers }}</td>
<td class="num">{{ v.odometer }}{% if v.odometer_detail %}<br><small class="m">{{ v.odometer_detail }}</small>{% endif %}</td><td class="num">{{ v.km_month }}</td>
<td>{{ v.next_doc }} <span class="chip {{ v.doc_level }}">{{ v.doc_chip }}</span></td><td>{{ v.maintenance }} <span class="chip {{ v.maint_level }}">{{ v.maint_chip }}</span></td>
<td class="num">{{ fcfa(v.spent) if v.spent else '—' }}</td></tr>{% endfor %}</tbody></table></div>
<p class="note">Km du mois : écart entre le premier et le dernier plein du mois dont le reçu porte le compteur.</p></section>

<div class="grid2">
<section class="panel" id="depenses"><div class="panel-head"><h2>Dépenses du mois par véhicule</h2><span>FCFA · enregistrées ou validées</span></div>
{% if o.bars %}<div class="legend">{% for key, name, _ in groups %}<span><i style="background:var(--s-{{ key }})"></i>{{ name }}</span>{% endfor %}</div>
<div class="bars" role="img" aria-label="Dépenses du mois par véhicule et par catégorie (détail dans le tableau Dépenses et reçus)">{% for b in o.bars %}<div class="bar"><span class="name" title="{{ b.label }}">{{ b.label }}</span>
<div class="track"><div class="fill" style="width:{{ '%.2f'|format(b.total / o.scale_max * 100 * 0.8) }}%">{% for key, name, amount, pct in b.parts %}<span style="flex:{{ '%.4f'|format(amount) }};background:var(--s-{{ key }})" title="{{ b.label }} · {{ name }} : {{ fcfa(amount) }}CFA"></span>{% endfor %}</div>
<span class="total">{{ fcfa(b.total) }}</span></div></div>{% endfor %}</div>
<div class="axis"><span></span><div style="width:80%"><span>0</span><span>{{ number(o.scale_max / 2) }}</span><span>{{ number(o.scale_max) }}</span></div></div>
{% else %}<p class="empty">Aucune dépense comptée en {{ o.month.label }}.</p>{% endif %}
<p class="note"><a href="{{ base }}/depenses?mois={{ mois }}">Voir le détail des dépenses et des reçus</a></p></section>

<section class="panel" id="consommation"><div class="panel-head"><h2>Consommation</h2><span>L/100 km, plein à plein</span></div>
{% if o.consumption %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th class="num">Litres</th><th class="num">Km</th><th class="num">L/100 km</th><th class="num">Référence</th><th class="num">Écart</th></tr></thead><tbody>
{% for c in o.consumption %}<tr><td>{{ c.label }}</td><td class="num">{{ number(c.liters) }}</td><td class="num">{{ number(c.km) }}</td><td class="num">{{ number(c.l_100km, 1) }}</td><td class="num">{{ number(c.reference, 1) }}</td>
<td class="num">{% if c.gap is not none %}<span class="chip {{ 'critical' if c.over else 'good' }}">{{ '⚠ ' if c.over }}{{ '+' if c.gap >= 0 }}{{ (c.gap * 100)|round|int }} %</span>{% else %}—{% endif %}</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun plein de carburant en {{ o.month.label }}.</p>{% endif %}
<p class="note">Il faut au moins deux pleins portant le compteur pour calculer une consommation. Alerte au-delà de {{ gap_pct }} % au-dessus de la référence du véhicule.</p></section>
</div>

<div class="grid2">
<section class="panel" id="echeances"><div class="panel-head"><h2>Échéances des 60 prochains jours</h2><span>documents et entretiens</span></div>
{% if o.deadlines %}<ul class="timeline">{% for d in o.deadlines %}<li><span class="d">{{ d.when }}</span><span><b>{{ d.vehicle }}</b><br><small class="m">{{ d.what }}</small></span><span class="chip {{ d.level }}">{{ d.chip }}</span></li>{% endfor %}</ul>
{% else %}<p class="empty">Aucune échéance dans les 60 prochains jours.</p>{% endif %}</section>

<section class="panel" id="avances"><div class="panel-head"><h2>Avances carburant</h2><span>rapprochement avec les reçus</span></div>
{% if o.advances %}<div class="tablewrap"><table><thead><tr><th>Chauffeur</th><th class="num">Avancé</th><th class="num">Justifié</th><th class="num">Reste</th><th>Plus ancienne ouverte</th></tr></thead><tbody>
{% for a in o.advances %}<tr><td>{{ a.driver }}</td><td class="num">{{ fcfa(a.advanced) }}</td><td class="num">{{ fcfa(a.justified) }}</td><td class="num"><b>{{ fcfa(a.remaining) }}</b></td>
<td>{{ a.oldest }}{% if a.late %} <span class="chip warning">en retard</span>{% endif %}</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucune avance en cours.</p>{% endif %}
<p class="note">Les reçus de carburant enregistrés ou validés justifient les avances, la plus ancienne d'abord.</p></section>
</div>

<section class="panel" id="rapport"><div class="panel-head"><h2>Rapport mensuel des coûts · {{ o.month.label }}</h2><span><a href="{{ base }}/depenses.csv?mois={{ mois }}">Télécharger le détail (Excel, CSV)</a></span></div>
<div class="report">{% for r in o.report %}<div><small>{{ r[0] }}</small><b>{{ r[1] }}</b><small>{{ r[2] }}</small></div>{% endfor %}</div></section>
{% endblock %}"""

EXPENSES = """{% extends "base" %}{% block title %}Dépenses{% endblock %}{% block body %}
<div class="pagehead"><h1>Dépenses et reçus · {{ month.label }}</h1>
<div class="months"><a class="btn" href="{{ base }}/depenses?mois={{ month.previous.key }}">‹ {{ month.previous.label }}</a>
{% if month.next.start <= today %}<a class="btn" href="{{ base }}/depenses?mois={{ month.next.key }}">{{ month.next.label }} ›</a>{% endif %}
<a class="btn primary" href="{{ base }}/depenses.csv?mois={{ month.key }}">Télécharger (CSV)</a></div></div>
<section class="panel"><div class="panel-head"><h2>{{ rows|length }} pièce{{ 's' if rows|length > 1 }}</h2><span>Total compté : {{ fcfa(total) }}CFA</span></div>
{% if rows %}<div class="tablewrap"><table><thead><tr><th>Date</th><th>Véhicule</th><th>Chauffeur</th><th>Catégorie</th><th class="num">Montant</th><th class="num">Litres</th><th class="num">Compteur</th><th>Fournisseur</th><th>Statut</th><th>Contrôles</th><th></th></tr></thead><tbody>
{% for e in rows %}<tr><td>{{ e.day.strftime('%d/%m/%Y') }}</td><td>{{ e.vehicle_label or '—' }}</td><td>{{ e.driver_name or '—' }}</td><td>{{ categories.get(e.category, e.category) }}</td>
<td class="num">{{ fcfa(e.amount) }}</td><td class="num">{{ number(e.liters, 1) if e.liters else '—' }}</td><td class="num">{{ number(e.odometer) if e.odometer else '—' }}</td><td>{{ e.vendor or '—' }}</td>
<td><span class="chip {{ status_level[e.status] }}">{{ statuses[e.status] }}</span></td><td class="wrap-text"><small>{{ e.controls or '—' }}</small></td>
<td><div class="btns">{% if e.receipt_file_key %}<a class="btn" href="{{ base }}/pieces/{{ e.id }}" target="_blank" rel="noopener">Photo</a>{% endif %}
{% if e.status == 'a_verifier' and user.role == 'gestion' %}<form method="post" action="{{ base }}/depenses/{{ e.id }}/valider?mois={{ month.key }}"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn primary">Valider</button></form>
<form method="post" action="{{ base }}/depenses/{{ e.id }}/rejeter?mois={{ month.key }}"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Rejeter</button></form>{% endif %}</div></td></tr>{% endfor %}</tbody>
<tfoot><tr><td colspan="4">Total compté (enregistré ou validé)</td><td class="num">{{ fcfa(total) }}</td><td class="num">{{ number(liters) }}</td><td colspan="5"></td></tr></tfoot></table></div>
{% else %}<p class="empty">Aucune pièce en {{ month.label }}.</p>{% endif %}
<p class="note">Un reçu « à vérifier » ou « rejeté » n'est pas compté dans les totaux.</p></section>{% endblock %}"""

ENVIRONMENT = Environment(loader=DictLoader({"base": BASE, "login": LOGIN, "account": ACCOUNT, "home": HOME,
                                             "expenses": EXPENSES, "gestion": espace_gestion.GESTION}),
                          autoescape=select_autoescape(default=True, default_for_string=True))
HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; "
                                      "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"}
STATUS_LEVEL = {"enregistre": "good", "valide": "good", "a_verifier": "warning", "rejete": "muted"}


def _expense_view(e: dict) -> dict:
    f = lambda x: float(x) if x is not None else None  # noqa: E731
    return {**e, "day": e["spent_on"] or e["created_at"].date(), "amount": f(e["amount_fcfa"]),
            "liters": f(e["liters"]), "odometer": f(e["odometer_km"]), "controls": anomaly_text(e["anomalies"])}


def build_router(deps: EspaceDeps) -> APIRouter:
    r = APIRouter(prefix="/espace/{slug}")
    st = deps.store

    # -- client, session ------------------------------------------------------------------------------

    def tenant_or_404(slug: str):
        row = st.tenant_active(slug)
        if row is None:
            raise HTTPException(status_code=404)
        return PostgresStore._tenant(row)

    def fingerprint(user: dict) -> str:
        # Change avec le mot de passe : un changement ou une réinitialisation ferme les autres sessions.
        return hmac.new(deps.vault.csrf("espace").encode(), user["password_hash"].encode(),
                        hashlib.sha256).hexdigest()[:24]

    def set_session(resp, t, user: dict) -> None:
        token = deps.vault.sign({"uid": str(user["id"]), "tid": str(t.id), "pv": fingerprint(user)}, SESSION_TTL_S)
        resp.set_cookie(COOKIE, token, max_age=SESSION_TTL_S, httponly=True, secure=deps.secure_cookie,
                        samesite="strict", path=f"/espace/{t.slug}")

    def require(request: Request, t, *, allow_provisional: bool = False) -> dict:
        token = request.cookies.get(COOKIE)
        data = deps.vault.unsign(token) or {}
        user = None
        if data.get("tid") == str(t.id) and data.get("aid"):
            # Compte FALCON : ouvre l'espace de n'importe quel client depuis /admin, avec les droits Gestion.
            try:
                admin = st.admin_user(UUID(data["aid"]))
            except ValueError:
                admin = None
            if admin and hmac.compare_digest(admin_fingerprint(deps.vault, admin), str(data.get("pv", ""))):
                return {"id": None, "email": admin["email"], "full_name": "FALCON", "role": "gestion",
                        "must_change_password": False, "telegram_chat_id": None, "telegram_link_code": None,
                        "falcon": True, "actor": f"admin:{admin['email']}", "token": token}
            raise HTTPException(status_code=303, headers={"Location": "/admin/login"})
        if data.get("tid") == str(t.id):
            try:
                user = st.get_user(t.id, UUID(data["uid"]))
            except (KeyError, ValueError):
                user = None
        if user is None or not hmac.compare_digest(fingerprint(user), str(data.get("pv", ""))):
            raise HTTPException(status_code=303, headers={"Location": f"/espace/{t.slug}/connexion"})
        if user["must_change_password"] and not allow_provisional:
            raise HTTPException(status_code=303, headers={"Location": f"/espace/{t.slug}/compte?err=provisoire"})
        return {**user, "falcon": False, "actor": f"client:{user['email']}", "token": token}

    def check_csrf(user: dict, token: str) -> None:
        if not secrets.compare_digest(deps.vault.csrf(user["token"]), token or ""):
            raise HTTPException(status_code=403, detail="Formulaire expiré : rechargez la page.")

    def page(name: str, request: Request, t, user: dict | None, **ctx) -> HTMLResponse:
        html = ENVIRONMENT.get_template(name).render(
            t=t, user=user, base=f"/espace/{t.slug}", csrf=user and deps.vault.csrf(user["token"]),
            ok=ALL_MESSAGES.get(request.query_params.get("ok", "")),
            err=ALL_ERRORS.get(request.query_params.get("err", "")), gestion_css=espace_gestion.CSS,
            fcfa=fcfa, number=number, roles=ROLES, min_password=MIN_PASSWORD,
            clients=st.list_tenants() if user and user.get("falcon") else [], **ctx)
        return HTMLResponse(html, headers=HEADERS)

    def failure_state(key) -> tuple[int, float]:
        now = time.time()
        if len(deps.failures) > MAX_TRACKED:
            for k, (_, since) in list(deps.failures.items()):
                if now - since >= LOCK_S:
                    deps.failures.pop(k, None)
            while len(deps.failures) > MAX_TRACKED:
                deps.failures.pop(next(iter(deps.failures)))
        count, since = deps.failures.get(key, (0, now))
        if now - since >= LOCK_S:
            deps.failures.pop(key, None)
            return 0, now
        return count, since

    # -- connexion ------------------------------------------------------------------------------------

    @r.get("/connexion", response_class=HTMLResponse)
    def login_form(request: Request, slug: str):
        t = tenant_or_404(slug)
        return page("login", request, t, None, login_csrf=deps.vault.sign({"espace": slug}, 3600))

    @r.post("/connexion")
    def login(request: Request, slug: str, email: str = Form(...), password: str = Form(...), csrf: str = Form("")):
        t = tenant_or_404(slug)
        if (deps.vault.unsign(csrf) or {}).get("espace") != slug:
            return RedirectResponse(f"/espace/{slug}/connexion?err=formulaire", status_code=303)
        key = (slug, request.client.host if request.client else "?", email.strip().lower())
        count, since = failure_state(key)
        user = None if count >= MAX_FAILURES else st.find_user(t.id, email)
        if user is None or not check_password(password, user["password_hash"]):
            if count < MAX_FAILURES:
                deps.failures[key] = (count + 1, since)
            log.warning("Échec de connexion à l'espace client %s", slug)
            return RedirectResponse(f"/espace/{slug}/connexion?err=connexion", status_code=303)
        deps.failures.pop(key, None)
        st.touch_user_login(t.id, user["id"])
        st.audit(t.id, f"client:{user['email']}", "connexion", "client_user", user["id"], None)
        target = f"/espace/{slug}/compte?err=provisoire" if user["must_change_password"] else f"/espace/{slug}"
        resp = RedirectResponse(target, status_code=303)
        set_session(resp, t, user)
        return resp

    @r.post("/deconnexion")
    def logout(request: Request, slug: str, csrf: str = Form("")):
        t = tenant_or_404(slug)
        user = require(request, t, allow_provisional=True)
        check_csrf(user, csrf)
        resp = RedirectResponse("/admin" if user["falcon"] else f"/espace/{slug}/connexion", status_code=303)
        resp.delete_cookie(COOKIE, path=f"/espace/{slug}")
        return resp

    @r.get("/compte", response_class=HTMLResponse)
    def account(request: Request, slug: str):
        t = tenant_or_404(slug)
        user = require(request, t, allow_provisional=True)
        return page("account", request, t, user, page="compte", mois="")

    @r.post("/compte")
    def change_password(request: Request, slug: str, csrf: str = Form(""), current: str = Form(...),
                        new: str = Form(...)):
        t = tenant_or_404(slug)
        user = require(request, t, allow_provisional=True)
        check_csrf(user, csrf)
        if user["falcon"]:
            raise HTTPException(status_code=403)
        if not check_password(current, user["password_hash"]) or len(new) < MIN_PASSWORD or new == current:
            return RedirectResponse(f"/espace/{slug}/compte?err=mot_de_passe", status_code=303)
        new_hash = hash_password(new)
        st.set_user_password(t.id, user["id"], new_hash, provisional=False)
        st.audit(t.id, user["actor"], "mot_de_passe", "client_user", user["id"], None)
        resp = RedirectResponse(f"/espace/{slug}?ok=mot_de_passe", status_code=303)
        set_session(resp, t, {**user, "password_hash": new_hash})
        return resp

    # -- tableau de bord ------------------------------------------------------------------------------

    @r.get("", response_class=HTMLResponse)
    def home(request: Request, slug: str, mois: str | None = None):
        t = tenant_or_404(slug)
        user = require(request, t)
        now = datetime.now(t.tz)
        today = now.date()
        month = Month.parse(mois, today)
        drivers = st.driver_rows(t.id)
        o = build_overview(today=today, month=month, rules=t.rules, vehicles=st.vehicle_rows(t.id), drivers=drivers,
                           documents=st.current_documents(t.id), plans=st.maintenance_plans(t.id),
                           expenses=st.expenses_between(t.id, month.start, month.end),
                           pending=st.pending_expenses(t.id), incidents=st.open_incidents(t.id),
                           balances=st.balances(t.id), driver_names={d["id"]: d["full_name"] for d in drivers})
        return page("home", request, t, user, page="home", o=o, mois=month.key, groups=GROUPS,
                    now=f"{now:%d/%m/%Y à %H h %M}", gap_pct=round(t.rules.fuel_gap_ratio * 100))

    @r.get("/depenses", response_class=HTMLResponse)
    def expenses(request: Request, slug: str, mois: str | None = None):
        t = tenant_or_404(slug)
        user = require(request, t)
        today = datetime.now(t.tz).date()
        month = Month.parse(mois, today)
        rows = [_expense_view(e) for e in st.expenses_between(t.id, month.start, month.end)]
        counted = [e for e in rows if e["status"] in ("enregistre", "valide")]
        return page("expenses", request, t, user, page="depenses", mois=month.key, month=month, today=today,
                    rows=rows, total=sum(e["amount"] or 0 for e in counted),
                    liters=sum(e["liters"] or 0 for e in counted if e["category"] == "carburant"),
                    categories=CATEGORY_LABELS, statuses=STATUS_LABELS, status_level=STATUS_LEVEL)

    @r.get("/depenses.csv")
    def expenses_csv(request: Request, slug: str, mois: str | None = None):
        t = tenant_or_404(slug)
        user = require(request, t)
        month = Month.parse(mois, datetime.now(t.tz).date())
        out = io.StringIO()
        out.write("﻿")  # Excel reconnaît l'UTF-8 (accents)
        w = csv.writer(out, delimiter=";", lineterminator="\r\n")
        w.writerow(["Date", "Véhicule", "Chauffeur", "Catégorie", "Montant (FCFA)", "Litres", "Compteur (km)",
                    "Fournisseur", "N° de reçu", "Statut", "Compté dans les totaux", "Contrôles", "Référence"])
        dec = lambda x, d=0: "" if x is None else f"{x:.{d}f}".replace(".", ",")  # noqa: E731
        for e in map(_expense_view, st.expenses_between(t.id, month.start, month.end)):
            w.writerow([f"{e['day']:%d/%m/%Y}", e["vehicle_label"] or "", e["driver_name"] or "",
                        CATEGORY_LABELS.get(e["category"], e["category"]), dec(e["amount"]), dec(e["liters"], 2),
                        dec(e["odometer"]), _cell(e["vendor"]), _cell(e["receipt_number"]),
                        STATUS_LABELS.get(e["status"], e["status"]),
                        "oui" if e["status"] in ("enregistre", "valide") else "non", _cell(e["controls"]),
                        str(e["id"])[:8]])
        st.audit(t.id, user["actor"], "export_depenses", "tenant", t.id, {"mois": month.key})
        filename = f"depenses-{t.slug}-{month.key}.csv"
        return Response(out.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={**HEADERS, "Content-Disposition": f'attachment; filename="{filename}"'})

    @r.get("/pieces/{expense_id}")
    def receipt_file(request: Request, slug: str, expense_id: UUID):
        t = tenant_or_404(slug)
        require(request, t)
        e = st.expense(t.id, expense_id)
        if not e or not e["receipt_file_key"]:
            raise HTTPException(status_code=404)
        found = st.stored_file(t.id, e["receipt_file_key"])
        if found:
            media_type, content = found["media_type"], bytes(found["content"])
        else:
            content, media_type = _local_file(deps.files_root, e["receipt_file_key"], t.slug)
        if media_type not in ("image/jpeg", "image/png", "image/webp", "application/pdf"):
            media_type = "application/octet-stream"
        return Response(content, media_type=media_type,
                        headers={**HEADERS, "Content-Security-Policy": "default-src 'none'; img-src 'self'; "
                                                                      "frame-ancestors 'none'; sandbox",
                                 "Content-Disposition": "inline"})

    def review(request: Request, slug: str, expense_id: UUID, csrf: str, accept: bool):
        t = tenant_or_404(slug)
        user = require(request, t)
        check_csrf(user, csrf)
        mois = request.query_params.get("mois")
        back = f"/espace/{slug}/depenses?mois={mois}&" if mois else f"/espace/{slug}?"
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        e = st.expense(t.id, expense_id)
        status = "valide" if accept else "rejete"
        if e is None or not st.set_expense_status(t.id, expense_id, status):
            return RedirectResponse(back + "err=deja_traite", status_code=303)
        st.audit(t.id, user["actor"], f"depense_{status}", "expense", expense_id, None)
        if not accept and e["telegram_chat_id"] and deps.notify:
            amount = fcfa(float(e["amount_fcfa"])).replace(" F", " FCFA") if e["amount_fcfa"] else "montant inconnu"
            day = e["spent_on"] or e["created_at"].date()
            try:
                deps.notify(t, e["telegram_chat_id"], f"Votre reçu {amount} du {day:%d/%m/%Y} n'a pas été accepté "
                                                      "par le référent. Rapprochez-vous de lui si besoin.")
            except Exception:
                log.exception("Chauffeur non prévenu du rejet d'un reçu (%s)", slug)
        return RedirectResponse(back + f"ok={status}", status_code=303)

    espace_gestion.add_routes(r, SimpleNamespace(store=st, tenant_or_404=tenant_or_404, require=require,
                                                 check_csrf=check_csrf, page=page, notify=deps.notify, roles=ROLES))

    @r.post("/depenses/{expense_id}/valider")
    def accept(request: Request, slug: str, expense_id: UUID, csrf: str = Form("")):
        return review(request, slug, expense_id, csrf, True)

    @r.post("/depenses/{expense_id}/rejeter")
    def reject(request: Request, slug: str, expense_id: UUID, csrf: str = Form("")):
        return review(request, slug, expense_id, csrf, False)

    return r


def admin_fingerprint(vault: Vault, admin: dict) -> str:
    """Empreinte du mot de passe d'un administrateur FALCON : un changement de mot de passe ferme aussi
    les espaces clients qu'il a ouverts."""
    return hmac.new(vault.csrf("espace-admin").encode(), admin["password_hash"].encode(),
                    hashlib.sha256).hexdigest()[:24]


def admin_session(vault: Vault, admin: dict, tenant) -> tuple[str, dict]:
    """Cookie d'espace client ouvert par un administrateur FALCON (droits Gestion sur ce client)."""
    token = vault.sign({"aid": str(admin["id"]), "tid": str(tenant.id), "pv": admin_fingerprint(vault, admin)},
                       ADMIN_SESSION_TTL_S)
    return COOKIE, {"value": token, "max_age": ADMIN_SESSION_TTL_S, "httponly": True, "samesite": "strict",
                    "path": f"/espace/{tenant.slug}"}


def client_summary(store: EspaceStore, tenant, today) -> dict:
    """Synthèse d'un client pour la vue « tous les clients » de l'administration."""
    month = Month.of(today)
    drivers = store.driver_rows(tenant.id)
    o = build_overview(today=today, month=month, rules=tenant.rules, vehicles=store.vehicle_rows(tenant.id),
                       drivers=drivers, documents=store.current_documents(tenant.id),
                       plans=store.maintenance_plans(tenant.id),
                       expenses=store.expenses_between(tenant.id, month.start, month.end),
                       pending=store.pending_expenses(tenant.id), incidents=store.open_incidents(tenant.id),
                       balances=store.balances(tenant.id), driver_names={d["id"]: d["full_name"] for d in drivers})
    levels = [it.level for it in o.queue]
    return {"vehicles": len(o.fleet), "critical": levels.count("critical"), "warning": levels.count("warning"),
            "pending": sum(1 for it in o.queue if it.expense_id), "spent": o.kpis[1][1], "month": month.label,
            "top": o.queue[0].title if o.queue else ""}


def _cell(value) -> str:
    """Texte d'une cellule CSV : neutralise les formules qu'Excel exécuterait (=, +, -, @)."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _local_file(root: str | None, key: str, slug: str) -> tuple[bytes, str]:
    """Pièce stockée sur disque (développement). La clé doit rester dans le dossier du client."""
    if not root:
        raise HTTPException(status_code=404)
    base = (Path(root) / slug).resolve()
    path = (Path(root) / key).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise HTTPException(status_code=404)
    return path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream"


__all__ = ["EspaceDeps", "build_router", "ANOMALY_TITLES"]
