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
import unicodedata
from dataclasses import dataclass, field
from types import SimpleNamespace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable
from uuid import UUID

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import DictLoader, Environment, select_autoescape

from .dashboard import (ANOMALY_TITLES, CATEGORY_LABELS, GROUPS, KINDS, STATUS_LABELS, Month, anomaly_text,
                        build_overview, fcfa, number)
from . import (badges_wialon, changement_vehicule, charts, compteur_wialon, espace_affectations, espace_carte,
               espace_dossier, espace_gestion, espace_sinistres, espace_stations, espace_utilisation, geocode,
               stations, ui, utilisation)
from .espace_store import EspaceStore
from .extraction import quota_of, quota_state
from .store import PostgresStore
from .invitations import CLIENT_MIN_PASSWORD
from .vault import Vault, check_password, hash_password

log = logging.getLogger("falcon_fleet")

COOKIE = "falcon_espace"
SESSION_TTL_S = 12 * 3600
ADMIN_SESSION_TTL_S = 8 * 3600
MAX_FAILURES, LOCK_S, MAX_TRACKED = 5, 15 * 60, 10_000
MIN_PASSWORD = CLIENT_MIN_PASSWORD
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
    "invitation": f"Les deux mots de passe doivent être identiques et faire {MIN_PASSWORD} caractères au moins.",
    "deja_traite": "Ce reçu a déjà été traité : rien n'a été changé.",
}

ALL_MESSAGES = {**MESSAGES, **espace_gestion.MESSAGES, **espace_dossier.MESSAGES, **compteur_wialon.MESSAGES,
                **changement_vehicule.MESSAGES, **espace_affectations.MESSAGES, **espace_utilisation.MESSAGES,
                **espace_sinistres.MESSAGES, **espace_stations.MESSAGES}
ALL_ERRORS = {**ERRORS, **espace_gestion.ERRORS, **espace_dossier.ERRORS, **espace_affectations.ERRORS,
              **espace_utilisation.ERRORS, **espace_sinistres.ERRORS}


@dataclass
class EspaceDeps:
    store: EspaceStore
    vault: Vault
    # Envoi d'un message Telegram au chauffeur (reçu rejeté) ; None : pas de notification.
    notify: Callable[[object, int, str], None] | None = None
    files_root: str | None = None
    secure_cookie: bool = True
    failures: dict = field(default_factory=dict)
    # Client Wialon du client (carte en direct) ; None : carte sans positions.
    telemetry: Callable[[object], object] | None = None
    map_cache: dict = field(default_factory=dict)
    badge_sync: dict = field(default_factory=dict)   # dernière synchronisation des badges Wialon, par client
    utilisation_collect: dict = field(default_factory=dict)   # dernier relevé d'utilisation lancé depuis l'espace
    stations_locate: dict = field(default_factory=dict)       # dernière recherche du lieu des pleins, par client
    # Adresse publique du service : liens d'invitation.
    public_url: str | None = None


# -- gabarits -----------------------------------------------------------------------------------------

BASE = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}Tableau de bord{% endblock %} · {{ t.name }} · Falcon Fleet</title>
<style>{{ ui_css|safe }}</style>{% block head %}{% endblock %}</head><body>
{% if user %}<div class="app"><aside class="side">
<a class="logo" href="{{ base }}"><img src="/marque/logo-blanc.png" alt="FALCON" width="100" height="28"><span><strong>Fleet</strong><small>Gestion de flotte</small></span></a>
<div class="org">{% if user.falcon %}<small>Client</small>
<form method="get" action="/admin/espace"><select name="client" aria-label="Changer de client">{% for c in clients %}<option value="{{ c.slug }}" {{ 'selected' if c.slug == t.slug }}>{{ c.name }}</option>{% endfor %}</select><button>Ouvrir</button></form>
{% else %}<small>Entreprise</small><strong>{{ t.name }}</strong>{% endif %}</div>
<div class="navlabel">Pilotage</div>
<nav aria-label="Menu">
<a href="{{ base }}?mois={{ mois }}" class="{{ 'on' if page == 'home' and view == 'synthese' }}">{{ icon('overview') }}Tableau de bord</a>
{% if page == 'home' %}<div class="subitems">{% for key, label in [('alertes', 'Alertes'), ('parc', 'Parc'), ('utilisation', 'Utilisation'), ('consommation', 'Consommation'), ('echeances', 'Échéances'), ('avances', 'Avances'), ('rapport', 'Rapport des coûts')] %}<a href="{{ base }}/{{ key }}?mois={{ mois }}" class="sub {{ 'on' if view == key }}">{{ label }}</a>{% endfor %}</div>{% endif %}
<a href="{{ base }}/carte" class="{{ 'on' if page == 'carte' }}">{{ icon('map') }}Carte en direct</a>
<a href="{{ base }}/affectations" class="{{ 'on' if page == 'affectations' }}">{{ icon('driver') }}Affectations</a>
<a href="{{ base }}/sinistres" class="{{ 'on' if page == 'sinistres' }}">{{ icon('alert') }}Sinistres</a>
<a href="{{ base }}/depenses?mois={{ mois }}" class="{{ 'on' if page == 'depenses' and not filtre }}">{{ icon('receipt') }}Dépenses et reçus</a>
{% if page == 'depenses' %}<div class="subitems">{% for key, label in expense_filters.items() if key %}<a href="{{ base }}/depenses?mois={{ mois }}&amp;filtre={{ key }}" class="sub {{ 'on' if filtre == key }}">{{ label }}</a>{% endfor %}</div>{% endif %}
<a href="{{ base }}/stations?mois={{ mois }}" class="{{ 'on' if page == 'stations' }}">{{ icon('fuel') }}Stations carburant</a>
<a href="{{ base }}/administratif" class="{{ 'on' if page == 'administratif' }}">{{ icon('folder') }}Administratif</a>
{% if user.role == 'gestion' %}<a href="{{ base }}/gestion" class="{{ 'on' if page == 'gestion' and section == 'synthese' }}">{{ icon('fleet') }}Gestion de la flotte</a>
{% if page == 'gestion' %}<div class="subitems">{% for key, label in [('documents', 'Documents'), ('entretiens', 'Entretiens'), ('chauffeurs', 'Chauffeurs'), ('garage', 'Garage'), ('avances', 'Avances carburant'), ('incidents', 'Incidents'), ('vehicules', 'Véhicules'), ('equipe', 'Équipe et alertes')] %}<a href="{{ base }}/gestion/{{ key }}" class="sub {{ 'on' if section == key }}">{{ label }}</a>{% endfor %}</div>{% endif %}{% endif %}
<a href="{{ base }}/compte" class="{{ 'on' if page == 'compte' }}">{{ icon('user') }}Mon compte</a>
{% if user.falcon %}<a href="/admin">{{ icon('clients') }}Tous les clients</a>{% endif %}</nav>
<div class="me"><span class="avatar">{{ initials(user.full_name) }}</span><div><strong>{{ user.full_name if not user.falcon else user.email }}</strong>
<small>{{ 'Administrateur FALCON' if user.falcon else roles[user.role] }}</small></div>
<form method="post" action="{{ base }}/deconnexion"><input type="hidden" name="csrf" value="{{ csrf }}"><button title="Se déconnecter" aria-label="Se déconnecter">{{ icon('logout') }}</button></form></div>
</aside><main class="main">
<div class="topbar"><div class="crumbs"><a href="{{ base }}">{{ t.name }}</a><span>/</span><span>{% block crumb %}Tableau de bord{% endblock %}</span></div>
<form method="post" action="{{ base }}/deconnexion" class="logout"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">{{ icon('logout') }}Se déconnecter</button></form></div>
<div class="content">
{% if ok %}<div class="flash ok" role="status">{{ ok }}</div>{% endif %}{% if err %}<div class="flash err" role="alert">{{ err }}</div>{% endif %}
{% block body %}{% endblock %}</div></main></div>
{% else %}<div class="single">{% if ok %}<div class="flash ok" role="status">{{ ok }}</div>{% endif %}{% if err %}<div class="flash err" role="alert">{{ err }}</div>{% endif %}
{% block single %}{% endblock %}</div>{% endif %}</body></html>"""

LOGIN = """{% extends "base" %}{% block title %}Connexion{% endblock %}{% block single %}
<section class="panel narrow"><div class="login-head"><img class="logo-full" src="/marque/logo.png" alt="FALCON Control Systems" width="160" height="45"><h1>{{ t.name }}</h1><p class="m">Connexion au tableau de bord de la flotte</p></div>
<form method="post" action="{{ base }}/connexion" class="stack"><input type="hidden" name="csrf" value="{{ login_csrf }}">
<label>E-mail<input name="email" type="email" autocomplete="username" required></label>
<label>Mot de passe<input name="password" type="password" autocomplete="current-password" required></label>
<button class="big">Se connecter</button></form>
<p class="note">Accès fourni par votre administrateur ou par FALCON. Mot de passe oublié : demandez-lui un nouveau lien d'invitation.</p></section>
<p class="note powered">Falcon Fleet · gestion de flotte</p>{% endblock %}"""

INVITE = """{% extends "base" %}{% block title %}Invitation{% endblock %}{% block single %}
<section class="panel narrow"><div class="login-head"><img class="logo-full" src="/marque/logo.png" alt="FALCON Control Systems" width="160" height="45"><h1>{{ t.name }}</h1>
{% if invited %}<p class="m">Bonjour {{ invited.full_name }}, choisissez votre mot de passe pour ouvrir le tableau de bord de la flotte.</p></div>
<form method="post" action="{{ base }}/invitation/{{ code }}" class="stack"><input type="hidden" name="csrf" value="{{ invite_csrf }}">
<label>E-mail (votre identifiant)<input value="{{ invited.email }}" autocomplete="username" readonly></label>
<label>Mot de passe ({{ min_password }} caractères au moins)<input name="new" type="password" autocomplete="new-password" minlength="{{ min_password }}" required></label>
<label>Confirmation<input name="confirm" type="password" autocomplete="new-password" minlength="{{ min_password }}" required></label>
<button class="big">Ouvrir mon accès</button></form>
{% else %}<p class="m">Ce lien d'invitation n'est plus valable : il a déjà servi ou il a expiré (7 jours).</p></div>
<p>Demandez un nouveau lien à la personne qui vous a invité, ou <a href="{{ base }}/connexion">connectez-vous</a> si vous avez déjà choisi votre mot de passe.</p>{% endif %}</section>
<p class="note powered">Falcon Fleet · gestion de flotte</p>{% endblock %}"""

WELCOME = """{% extends "base" %}{% block title %}Bienvenue{% endblock %}{% block crumb %}Bienvenue{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Bienvenue {{ user.full_name }}</h1><p>Votre accès est prêt · rôle {{ roles[user.role] }}</p></div></div>
<section class="panel narrow"><div class="panel-head"><h2>Dernière étape : les alertes sur votre téléphone</h2></div>
{% if user.telegram_chat_id %}<p>Vous recevez déjà les alertes sur Telegram.</p>
{% elif tg_link %}<p>Ouvrez ce lien sur votre téléphone (application Telegram installée), puis appuyez sur « Démarrer » :</p>
<p><a class="btn primary" href="{{ tg_link }}" rel="noopener">Recevoir les alertes sur Telegram</a></p><p class="note"><code>{{ tg_link }}</code></p>
<p class="note">{% if user.role == 'gestion' %}Vous recevrez toutes les alertes de la flotte et les reçus à vérifier.{% else %}Vous recevrez les alertes importantes (documents à moins de 7 jours ou expirés).{% endif %}</p>
{% else %}<p>Les alertes Telegram ne sont pas encore configurées pour votre entreprise.</p>{% endif %}
<p><a class="btn" href="{{ base }}">Ouvrir le tableau de bord</a></p></section>{% endblock %}"""

ACCOUNT = """{% extends "base" %}{% block title %}Mon compte{% endblock %}{% block crumb %}Mon compte{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Mon compte</h1><p>Profil, sécurité et alertes</p></div></div>
<div class="grid2">
<section class="panel"><div class="panel-head"><h2>Profil</h2><span>{{ t.name }}</span></div>
<div class="profile"><span class="avatar">{{ initials(user.full_name) }}</span><dl>
<dt>Nom</dt><dd>{{ user.full_name if not user.falcon else 'FALCON' }}</dd><dt>E-mail</dt><dd>{{ user.email }}</dd>
<dt>Rôle</dt><dd>{{ 'Administrateur FALCON' if user.falcon else roles[user.role] }}</dd>
{% if not user.falcon %}<dt>Alertes Telegram</dt><dd>{% if user.telegram_chat_id %}<span class="chip good">reçues sur votre téléphone</span>{% else %}<span class="chip muted">non reçues</span>{% endif %}</dd>{% endif %}</dl></div>
<p class="note">{% if user.role == 'gestion' %}Rôle Gestion : vous tenez la flotte et recevez toutes les alertes et les reçus à vérifier.{% if not user.falcon %} Alertes Telegram : <a href="{{ base }}/gestion/equipe">Équipe et alertes</a>.{% endif %}{% else %}Rôle Consultation : vous voyez le tableau de bord et recevez les alertes importantes.{% endif %}</p></section>
<section class="panel"><div class="panel-head"><h2>Mot de passe</h2><span>{{ icon('lock') }}</span></div>{% if user.falcon %}
<p>Vous consultez cet espace avec votre compte FALCON. Votre mot de passe se change dans <a href="/admin/compte">l'administration</a>.</p>{% else %}
<form method="post" action="{{ base }}/compte" class="stack"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Mot de passe actuel{% if user.must_change_password %} (provisoire){% endif %}<input name="current" type="password" autocomplete="current-password" required></label>
<label>Nouveau mot de passe ({{ min_password }} caractères au moins)<input name="new" type="password" autocomplete="new-password" minlength="{{ min_password }}" required></label>
<button class="big">Changer le mot de passe</button></form>{% endif %}</section></div>{% endblock %}"""

# Tableau de bord : la synthèse (indicateurs et graphiques) puis une page par sous-rubrique.
VIEWS = {
    "synthese": ("Tableau de bord", "synthèse et analyses"),
    "alertes": ("Alertes", "points à traiter, du plus urgent au moins urgent"),
    "parc": ("Parc", "véhicules, compteurs, documents et entretiens"),
    "consommation": ("Consommation", "litres aux 100 km, plein à plein"),
    "echeances": ("Échéances", "documents et entretiens des 60 prochains jours"),
    "avances": ("Avances carburant", "rapprochement avec les reçus"),
    "rapport": ("Rapport des coûts", "coûts de la période et détail par véhicule"),
}

# Barre de période commune : Jour / Semaine / Mois, puis période précédente, période affichée, suivante.
PERIOD = """{% macro bar(month, today, kinds, url, extra='') %}<div class="period">
<nav class="seg" aria-label="Type de période">{% for k, l in kinds.items() %}<a href="{{ url }}?mois={{ month.switch(k, today) }}{{ extra }}" class="{{ 'on' if month.kind == k }}">{{ l }}</a>{% endfor %}</nav>
<nav class="stepper" aria-label="Changer de période"><a href="{{ url }}?mois={{ month.previous.key }}{{ extra }}" title="{{ month.previous.label|capitalize }}" aria-label="Période précédente : {{ month.previous.label }}">‹</a>
<span class="cur">{{ month.label|capitalize }}</span>
{% if month.next.start <= today %}<a href="{{ url }}?mois={{ month.next.key }}{{ extra }}" title="{{ month.next.label|capitalize }}" aria-label="Période suivante : {{ month.next.label }}">›</a>{% else %}<span class="off" aria-hidden="true">›</span>{% endif %}</nav>
</div>{% endmacro %}
{% macro stats(items) %}<div class="kpis compact stats">{% for label, value, sub, tone in items %}<div class="kpi {{ tone }}"><span class="label">{{ label }}</span><span class="value">{{ value }}</span><span class="sub">{{ sub }}</span></div>{% endfor %}</div>{% endmacro %}"""

HOME = """{% extends "base" %}{% from "period" import bar, stats %}{% block crumb %}{{ titles[view][0] }}{% endblock %}{% block body %}
<div class="pagehead"><div><h1>{{ titles[view][0] }}</h1><p>{{ titles[view][1]|capitalize }} · <span class="stamp">données du {{ now }}</span></p></div>
{% if view in ('echeances', 'avances') %}<span class="asof">situation à ce jour</span>{% else %}{{ bar(o.month, o.today, kinds, view_url) }}{% endif %}</div>
{% set crit = o.queue|selectattr('level', 'equalto', 'critical')|list|length %}
{% if view == 'synthese' %}
<div class="kpis">{% for k in o.kpis %}<a class="kpi {{ k.tone }}" href="{{ base }}/{{ k.href }}?mois={{ mois }}"><span class="label">{{ k.label }}</span><span class="value">{{ k.value }}</span>
<span class="sub">{{ k.sub }}</span>{% if k.delta %}<span class="delta {{ k.delta_tone }}">{{ k.delta }}</span>{% endif %}</a>{% endfor %}</div>
{% if ai.quota %}<section class="panel"><div class="panel-head"><h2>Lectures de photos par l'assistant</h2><span>quota du mois attribué par FALCON</span></div>
<div class="quota"><p><strong>{{ number(ai.used) }}</strong> sur {{ number(ai.quota) }} · reste <strong>{{ number([ai.quota - ai.used, 0]|max) }}</strong></p>
<div class="meter" role="img" aria-label="{{ ai.pct }} % du quota utilisés"><span class="{{ ai.state }}" style="width:{{ [ai.pct, 100]|min }}%"></span></div><span class="chip {{ ai.state }}">{{ ai.pct }} %</span></div>
<p class="note">Chaque reçu, compteur ou document envoyé au bot compte pour une lecture. Au-delà du quota, l'assistant continue de lire vos photos ; le dépassement est facturé par FALCON.</p></section>{% endif %}

<div class="grid21" id="analyses">
<section class="panel"><div class="panel-head"><h2>Évolution des dépenses</h2><span>{{ o.trend|length }} {{ o.month.trend_unit }} · FCFA</span></div>
{% if o.trend|sum(attribute='total') %}<div class="legend">{% for key, name, _ in groups %}<span><i style="background:var(--s-{{ key }})"></i>{{ name }}</span>{% endfor %}</div>
<div class="chartbox">{{ charts.columns(trend_points, chart_series, label="Dépenses par période et par poste sur les " ~ o.trend|length ~ " " ~ o.month.trend_unit) }}</div>
{% else %}<p class="empty">Aucune dépense comptée sur la période.</p>{% endif %}</section>
<section class="panel"><div class="panel-head"><h2>Répartition</h2><span>{{ o.month.label }}</span></div>
{% set mt = month_total %}{% if mt %}<div class="donutbox">{{ charts.donut(o.month_groups, label="Répartition des dépenses " ~ o.month.noun ~ " par poste", center=charts.short(mt), caption="FCFA") }}
<ul class="dlegend">{% for key, name, amount in o.month_groups %}<li><i style="background:var(--s-{{ key }})"></i><span>{{ name }}</span><b>{{ (100 * amount / mt)|round|int }} %</b><small>{{ fcfa(amount) }}</small></li>{% endfor %}</ul></div>
{% else %}<p class="empty">Aucune dépense comptée en {{ o.month.label }}.</p>{% endif %}</section>
</div>

<div class="grid2">
<section class="panel" id="depenses"><div class="panel-head"><h2>Dépenses {{ o.month.noun }} par véhicule</h2><span>FCFA · enregistrées ou validées</span></div>
{% if o.bars %}<div class="legend">{% for key, name, _ in groups %}<span><i style="background:var(--s-{{ key }})"></i>{{ name }}</span>{% endfor %}</div>
<div class="bars" role="img" aria-label="Dépenses par véhicule et par catégorie (détail dans le tableau Dépenses et reçus)">{% for b in o.bars %}<div class="bar"><span class="name" title="{{ b.label }}">{{ b.label }}</span>
<div class="track"><div class="fill" style="width:{{ '%.2f'|format(b.total / o.scale_max * 100 * 0.8) }}%">{% for key, name, amount, pct in b.parts %}<span style="flex:{{ '%.4f'|format(amount) }};background:var(--s-{{ key }})" title="{{ b.label }} · {{ name }} : {{ fcfa(amount) }}CFA"></span>{% endfor %}</div>
<span class="total">{{ fcfa(b.total) }}</span></div></div>{% endfor %}</div>
<div class="axis"><span></span><div style="width:80%"><span>0</span><span>{{ number(o.scale_max / 2) }}</span><span>{{ number(o.scale_max) }}</span></div></div>
{% else %}<p class="empty">Aucune dépense comptée en {{ o.month.label }}.</p>{% endif %}
<p class="note"><a href="{{ base }}/depenses?mois={{ mois }}">Voir le détail des dépenses et des reçus</a></p></section>
<section class="panel" id="tendance-conso"><div class="panel-head"><h2>Consommation de la flotte</h2><span>L/100 km · {{ o.trend|length }} {{ o.month.trend_unit }}</span></div>
{% if o.trend|selectattr('l_100km')|list %}<div class="chartbox">{{ charts.line(trend_l100, label="Consommation moyenne de la flotte en litres aux 100 km, par période", unit="L/100 km") }}</div>
<p class="note">Moyenne de la flotte pondérée par les kilomètres, calculée plein à plein sur les reçus portant le compteur.</p>
{% else %}<p class="empty">Pas encore assez de pleins avec compteur pour tracer la consommation.</p>{% endif %}</section>
</div>

<div class="grid2">
<section class="panel"><div class="panel-head"><h2>Alertes prioritaires</h2><span>{% if crit %}<span class="chip critical">{{ crit }} urgent{{ 's' if crit > 1 }}</span> {% endif %}<a href="{{ base }}/alertes">Voir les {{ o.queue|length }} alertes</a></span></div>
{% if o.queue %}<ul class="queue mini">{% for it in o.queue[:4] %}<li class="{{ it.level }}"><span class="chip {{ it.level }}">{{ it.chip }}</span><div class="txt"><b>{{ it.title }}</b></div></li>{% endfor %}</ul>
{% else %}<p class="empty">Rien à traiter aujourd'hui.</p>{% endif %}</section>
<section class="panel"><div class="panel-head"><h2>Consommation par véhicule</h2><span><a href="{{ base }}/consommation?mois={{ mois }}">Voir le détail</a></span></div>
{% if o.consumption %}{% if o.consumption|selectattr('l_100km')|list %}<div class="chartbox narrow">{{ charts.hbars(cons_rows, label="Consommation de chaque véhicule comparée à sa référence", width=460) }}</div>
<p class="note">Barre : consommation {{ o.month.noun }} (rouge si elle dépasse le seuil d'alerte). Trait noir : référence du véhicule.</p>{% else %}<p class="empty">Pas encore deux pleins avec compteur sur la période pour calculer la consommation.</p>{% endif %}{% else %}<p class="empty">Aucun plein de carburant en {{ o.month.label }}.</p>{% endif %}</section>
</div>
{% elif view == 'alertes' %}
{% set warn = o.queue|selectattr('level', 'equalto', 'warning')|list|length %}{% set receipts = o.queue|selectattr('expense_id')|list|length %}
{{ stats([("Urgent", crit, "à traiter aujourd'hui", "critical" if crit else "good"),
          ("À surveiller", warn, "dans les prochains jours", "warning" if warn else ""),
          ("Reçus à vérifier", receipts, "valider ou rejeter", "warning" if receipts else ""),
          ("Points ouverts", o.queue|length, "situation du jour", "")]) }}
<section class="panel" id="a-traiter"><div class="panel-head"><h2>À traiter</h2><span>{% if crit %}<span class="chip critical">{{ crit }} urgent{{ 's' if crit > 1 }}</span> {% endif %}{{ o.queue|length }} point{{ 's' if o.queue|length > 1 }} ouvert{{ 's' if o.queue|length > 1 }} · situation du jour</span></div>
{% if o.queue %}<ul class="queue">{% for it in o.queue %}<li class="{{ it.level }}"><span class="chip {{ it.level }}">{{ it.chip }}</span>
<div class="txt"><b>{{ it.title }}</b>{% if it.detail %}<small>{{ it.detail }}</small>{% endif %}</div>
<div class="btns">{% if it.expense_id %}{% if it.has_photo %}{{ viewer(base ~ '/pieces/' ~ it.expense_id, it.photo_key, 'a-' ~ it.expense_id, 'Voir la photo', it.title) }}{% endif %}
{% if user.role == 'gestion' %}<form method="post" action="{{ base }}/depenses/{{ it.expense_id }}/valider"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn primary">Valider</button></form>
<form method="post" action="{{ base }}/depenses/{{ it.expense_id }}/rejeter"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Rejeter</button></form>{% endif %}{% endif %}
{% if it.change_id %}{% if it.has_photo %}{{ viewer(base ~ '/releves/' ~ it.change_id ~ '/photo', it.photo_key, 'c-' ~ it.change_id, 'Voir la photo', it.title) }}{% endif %}
{% if user.role == 'gestion' %}<form method="post" action="{{ base }}/releves/{{ it.change_id }}/vehicule/confirmer"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn primary">Confirmer</button></form>
<form method="post" action="{{ base }}/releves/{{ it.change_id }}/vehicule/refuser"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Refuser</button></form>{% endif %}{% endif %}
{% if it.garage_check_id and user.role == 'gestion' %}<form method="post" action="{{ base }}/gestion/garage/controles/{{ it.garage_check_id }}" class="inline"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="retour" value="accueil">
<select name="reponse" aria-label="Motif">{% for k, l in garage_answers %}<option value="{{ k }}">{{ l }}</option>{% endfor %}</select><button class="btn primary">Au garage</button>
<button class="btn" name="reponse" value="n">Disponible</button></form>{% endif %}
{% if it.reading_id %}{% if it.has_photo %}{{ viewer(base ~ '/releves/' ~ it.reading_id ~ '/photo', it.photo_key, 'r-' ~ it.reading_id, 'Voir la photo', it.title) }}{% endif %}
{% if user.role == 'gestion' %}<form method="post" action="{{ base }}/releves/{{ it.reading_id }}/wialon"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn primary">Mettre à jour Wialon</button></form>
<form method="post" action="{{ base }}/releves/{{ it.reading_id }}/wialon/ignorer"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Ignorer</button></form>{% endif %}{% endif %}
{% if user.role == 'gestion' %}{% if it.plan_id %}<form method="post" action="{{ base }}/gestion/entretiens/{{ it.plan_id }}/fait"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="retour" value="accueil"><button class="btn primary">Fait aujourd'hui</button></form>
<a class="btn" href="{{ base }}/gestion/entretiens#plan-{{ it.plan_id }}">Autre date</a>{% endif %}
{% if it.claim_id %}<a class="btn primary" href="{{ base }}/sinistres/{{ it.claim_id }}">Dossier sinistre</a>{% elif it.incident_id %}<form method="post" action="{{ base }}/gestion/incidents/{{ it.incident_id }}/clore"><input type="hidden" name="csrf" value="{{ csrf }}"><input type="hidden" name="retour" value="accueil"><button class="btn primary">Clore</button></form>{% endif %}
{% if it.document %}<a class="btn primary" href="{{ base }}/gestion/documents?vehicule={{ it.document[0] or '' }}&amp;type={{ it.document[1] or '' }}">Saisir le nouveau document</a>{% endif %}
{% if it.driver_id %}<a class="btn" href="{{ base }}/gestion/avances?chauffeur={{ it.driver_id }}">Gérer les avances</a>{% endif %}{% endif %}</div></li>{% endfor %}</ul>
{% else %}<p class="empty">Rien à traiter aujourd'hui.</p>{% endif %}</section>
{% if o.wialon_history %}<section class="panel" id="compteurs-wialon"><div class="panel-head"><h2>Compteurs Wialon recalés sur les photos</h2><span>30 derniers jours · l'ancienne valeur Wialon est gardée</span></div>
<div class="tablewrap"><table><thead><tr><th>Relevé</th><th>Véhicule</th><th class="num">Photo (km)</th><th class="num">Wialon avant (km)</th><th>Suite</th><th></th></tr></thead><tbody>
{% for h in o.wialon_history %}<tr><td>{{ h.when }}</td><td>{{ h.vehicle }}</td><td class="num">{{ h.km }}</td><td class="num">{{ h.previous }}</td><td>{{ wialon_labels[h.status] }}</td>
<td>{% if h.can_undo and user.role == 'gestion' %}<form method="post" action="{{ base }}/releves/{{ h.id }}/wialon/annuler"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Annuler</button></form>{% endif %}</td></tr>{% endfor %}</tbody></table></div></section>{% endif %}
{% elif view == 'parc' %}
{% set docs_due = o.fleet|selectattr('doc_level', 'in', ['critical', 'warning'])|list|length %}{% set maint_due = o.fleet|selectattr('maint_level', 'in', ['critical', 'warning'])|list|length %}
{{ stats([("Véhicules actifs", o.fleet|length, "suivis par l'assistant", ""),
          ("Avec chauffeur", o.vehicles_with_driver, (o.fleet|length - o.vehicles_with_driver) ~ " sans chauffeur attribué", ""),
          ("Documents à renouveler", docs_due, "échéance sous 15 jours ou dépassée", "critical" if docs_due else "good"),
          ("Entretiens à faire", maint_due, "en retard ou à planifier", "warning" if maint_due else "good")]) }}
<section class="panel" id="parc"><div class="panel-head"><h2>Parc</h2><span>{{ o.fleet|length }} véhicule{{ 's' if o.fleet|length > 1 }} actif{{ 's' if o.fleet|length > 1 }} · {{ o.vehicles_with_driver }} avec chauffeur</span></div>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Chauffeur</th><th class="num">Compteur (km)</th><th>Carburant</th><th class="num">Km {{ o.month.noun }}</th><th>Prochain document</th><th>Entretien</th><th class="num">Dépenses {{ o.month.noun }}</th></tr></thead><tbody>
{% for v in o.fleet %}<tr><td><b>{{ v.label }}</b>{% if v.plate and v.plate not in v.label %}<br><small class="m">{{ v.plate }}</small>{% endif %}</td><td>{{ v.drivers }}</td>
<td class="num">{{ v.odometer }}{% if v.odometer_detail %}<br><small class="m">{{ v.odometer_detail }}</small>{% endif %}</td>
<td>{% if v.fuel_detail %}<span class="chip {{ v.fuel_level }}">{{ v.fuel }}</span><br><small class="m">{{ v.fuel_detail }}</small>{% else %}—{% endif %}</td><td class="num">{{ v.km_month }}</td>
<td>{{ v.next_doc }} <span class="chip {{ v.doc_level }}">{{ v.doc_chip }}</span></td><td>{{ v.maintenance }} <span class="chip {{ v.maint_level }}">{{ v.maint_chip }}</span></td>
<td class="num">{{ fcfa(v.spent) if v.spent else '—' }}</td></tr>{% endfor %}</tbody></table></div>
<p class="note">Carburant : niveau de la jauge lu sur la dernière photo du tableau de bord envoyée par le chauffeur. Km {{ o.month.noun }} : écart entre le premier et le dernier plein de la période dont le reçu porte le compteur.</p></section>
{% elif view == 'consommation' %}
{% set measured = o.consumption|selectattr('l_100km')|list %}{% set over = o.consumption|selectattr('over')|list|length %}
{{ stats([("Moyenne de la flotte", (number(o.fleet_l_100km, 1) ~ " L/100") if o.fleet_l_100km else "—", "pondérée par les kilomètres", ""),
          ("Litres achetés", number(o.consumption|sum(attribute='liters')) ~ " L", o.month.label, ""),
          ("Au-dessus de la référence", over, "écart de plus de " ~ gap_pct ~ " %", "critical" if over else "good"),
          ("Véhicules mesurés", measured|length ~ " sur " ~ o.consumption|length, "deux pleins avec compteur", "")]) }}
<section class="panel" id="consommation"><div class="panel-head"><h2>Consommation par véhicule</h2><span>{{ o.month.label }} · L/100 km, plein à plein</span></div>
{% if o.consumption %}{% if o.consumption|selectattr('l_100km')|list %}<div class="chartbox narrow">{{ charts.hbars(cons_rows, label="Consommation de chaque véhicule comparée à sa référence") }}</div>
<p class="note">Barre : consommation {{ o.month.noun }} (rouge si elle dépasse le seuil d'alerte). Trait noir : référence du véhicule.</p>{% endif %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th class="num">Litres</th><th class="num">Km</th><th class="num">L/100 km</th><th class="num">Référence</th><th class="num">Écart</th></tr></thead><tbody>
{% for c in o.consumption %}<tr><td>{{ c.label }}</td><td class="num">{{ number(c.liters) }}</td><td class="num">{{ number(c.km) }}</td><td class="num">{{ number(c.l_100km, 1) }}</td><td class="num">{{ number(c.reference, 1) }}</td>
<td class="num">{% if c.gap is not none %}<span class="chip {{ 'critical' if c.over else 'good' }}">{{ '⚠ ' if c.over }}{{ '+' if c.gap >= 0 }}{{ (c.gap * 100)|round|int }} %</span>{% else %}—{% endif %}</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun plein de carburant en {{ o.month.label }}.</p>{% endif %}
<p class="note">Il faut au moins deux pleins portant le compteur pour calculer une consommation. Alerte au-delà de {{ gap_pct }} % au-dessus de la référence du véhicule.</p></section>
{% set by_model = o.consumption_review|selectattr('model_avg')|list %}{% if by_model %}<section class="panel" id="conso-modeles"><div class="panel-head"><h2>Comparaison entre véhicules du même modèle</h2><span>{{ o.month.label }} · L/100 km</span></div>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Modèle</th><th class="num">L/100 km</th><th class="num">Moyenne du modèle</th><th class="num">Écart</th></tr></thead><tbody>
{% for r in by_model %}{% set over = r.model_gap > model_gap %}<tr><td>{{ r.label }}</td><td>{{ r.model }}</td><td class="num">{{ number(r.l_100km, 1) }}</td><td class="num">{{ number(r.model_avg, 1) }}</td>
<td class="num"><span class="chip {{ 'critical' if over else 'good' }}">{{ '⚠ ' if over }}{{ '+' if r.model_gap >= 0 }}{{ (r.model_gap * 100)|round|int }} %</span></td></tr>{% endfor %}</tbody></table></div>
<p class="note">Moyenne des autres véhicules du même modèle sur la période. Alerte au-delà de {{ (model_gap * 100)|round|int }} % : des petits prélèvements répétés, invisibles plein par plein, se voient ici.</p></section>{% endif %}
{% set shared = o.consumption|selectattr('drivers')|list %}{% if shared %}<section class="panel" id="conso-chauffeurs"><div class="panel-head"><h2>Véhicules à plusieurs chauffeurs</h2><span>{{ o.month.label }} · L/100 km par chauffeur</span></div>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Chauffeur</th><th class="num">Km</th><th class="num">Litres</th><th class="num">L/100 km</th><th class="num">Référence</th></tr></thead><tbody>
{% for c in shared %}{% for name, km, liters, l100 in c.drivers %}<tr><td>{{ c.label if loop.first }}</td><td>{{ name }}</td><td class="num">{{ number(km) }}</td><td class="num">{{ number(liters) }}</td>
<td class="num">{% if l100 is not none and c.reference and l100 > c.reference * (1 + gap_pct / 100) %}<span class="chip critical">⚠ {{ number(l100, 1) }}</span>{% else %}{{ number(l100, 1) }}{% endif %}</td><td class="num">{{ number(c.reference, 1) }}</td></tr>{% endfor %}{% endfor %}</tbody></table></div>
<p class="note">Chaque trajet entre deux pleins est compté au chauffeur qui a fait le plein suivant : c'est lui qui a roulé avec ce carburant.</p></section>{% endif %}
<section class="panel" id="tendance-conso"><div class="panel-head"><h2>Consommation de la flotte</h2><span>L/100 km · {{ o.trend|length }} {{ o.month.trend_unit }}</span></div>
{% if o.trend|selectattr('l_100km')|list %}<div class="chartbox">{{ charts.line(trend_l100, label="Consommation moyenne de la flotte en litres aux 100 km, par période", unit="L/100 km") }}</div>
<p class="note">Moyenne de la flotte pondérée par les kilomètres, calculée plein à plein sur les reçus portant le compteur.</p>
{% else %}<p class="empty">Pas encore assez de pleins avec compteur pour tracer la consommation.</p>{% endif %}</section>
{% elif view == 'echeances' %}
{% set d_crit = o.deadlines|selectattr('level', 'equalto', 'critical')|list|length %}{% set d_warn = o.deadlines|selectattr('level', 'equalto', 'warning')|list|length %}
{{ stats([("Urgentes", d_crit, "dépassées ou sous 7 jours", "critical" if d_crit else "good"),
          ("Bientôt", d_warn, "sous 15 jours", "warning" if d_warn else ""),
          ("Plus tard", o.deadlines|length - d_crit - d_warn, "d'ici 60 jours", ""),
          ("Total", o.deadlines|length, "documents et entretiens", "")]) }}
<section class="panel" id="echeances"><div class="panel-head"><h2>Échéances des 60 prochains jours</h2><span>documents et entretiens</span></div>
{% if o.deadlines %}<ul class="timeline">{% for d in o.deadlines %}<li><span class="d">{{ d.when }}</span><span><b>{{ d.vehicle }}</b><br><small class="m">{{ d.what }}</small></span><span class="chip {{ d.level }}">{{ d.chip }}</span></li>{% endfor %}</ul>
{% else %}<p class="empty">Aucune échéance dans les 60 prochains jours.</p>{% endif %}</section>
{% elif view == 'avances' %}
{% set late = o.advances|selectattr('late')|list|length %}
{{ stats([("Avancé", fcfa(o.advances|sum(attribute='advanced')), o.advances|length ~ " chauffeur" ~ ('s' if o.advances|length > 1 else '') ~ " avec une avance ouverte", ""),
          ("Justifié", fcfa(o.advances|sum(attribute='justified')), "reçus de carburant, autres dépenses acceptées et monnaie rendue", ""),
          ("Reste à justifier", fcfa(o.advances|sum(attribute='remaining')), "à couvrir par des reçus, d'autres dépenses acceptées ou de la monnaie rendue", "warning" if o.advances|sum(attribute='remaining') else "good"),
          ("En retard", late, "avance non justifiée dans le délai", "critical" if late else "good")]) }}
<section class="panel" id="avances"><div class="panel-head"><h2>Avances carburant</h2><span>rapprochement avec les reçus</span></div>
{% if o.advances %}<div class="tablewrap"><table><thead><tr><th>Chauffeur</th><th class="num">Avancé</th><th class="num">Justifié</th><th class="num">Reste</th><th>Plus ancienne ouverte</th></tr></thead><tbody>
{% for a in o.advances %}<tr><td>{{ a.driver }}</td><td class="num">{{ fcfa(a.advanced) }}</td><td class="num">{{ fcfa(a.justified) }}</td><td class="num"><b>{{ fcfa(a.remaining) }}</b></td>
<td>{{ a.oldest }}{% if a.late %} <span class="chip warning">en retard</span>{% endif %}</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucune avance en cours.</p>{% endif %}
<p class="note">Les reçus de carburant enregistrés ou validés, les autres dépenses payées avec l'avance et acceptées par un référent, et la monnaie rendue confirmée par un référent, justifient les avances, la plus ancienne d'abord.</p></section>
{% elif view == 'rapport' %}
<section class="panel" id="rapport"><div class="panel-head"><h2>Rapport des coûts · {{ o.month.label }}</h2><span><a href="{{ base }}/depenses.csv?mois={{ mois }}">Télécharger le détail (Excel, CSV)</a></span></div>
<div class="report">{% for r in o.report %}<div><small>{{ r[0] }}</small><b>{{ r[1] }}</b><small>{{ r[2] }}</small></div>{% endfor %}</div></section>
<section class="panel" id="depenses"><div class="panel-head"><h2>Dépenses {{ o.month.noun }} par véhicule</h2><span>FCFA · enregistrées ou validées</span></div>
{% if o.bars %}<div class="legend">{% for key, name, _ in groups %}<span><i style="background:var(--s-{{ key }})"></i>{{ name }}</span>{% endfor %}</div>
<div class="bars" role="img" aria-label="Dépenses par véhicule et par catégorie (détail dans le tableau Dépenses et reçus)">{% for b in o.bars %}<div class="bar"><span class="name" title="{{ b.label }}">{{ b.label }}</span>
<div class="track"><div class="fill" style="width:{{ '%.2f'|format(b.total / o.scale_max * 100 * 0.8) }}%">{% for key, name, amount, pct in b.parts %}<span style="flex:{{ '%.4f'|format(amount) }};background:var(--s-{{ key }})" title="{{ b.label }} · {{ name }} : {{ fcfa(amount) }}CFA"></span>{% endfor %}</div>
<span class="total">{{ fcfa(b.total) }}</span></div></div>{% endfor %}</div>
<div class="axis"><span></span><div style="width:80%"><span>0</span><span>{{ number(o.scale_max / 2) }}</span><span>{{ number(o.scale_max) }}</span></div></div>
{% else %}<p class="empty">Aucune dépense comptée en {{ o.month.label }}.</p>{% endif %}
<p class="note"><a href="{{ base }}/depenses?mois={{ mois }}">Voir le détail des dépenses et des reçus</a></p></section>
{% endif %}
{% endblock %}"""

EXPENSE_FILTERS = {"": "Toutes les pièces", "a_verifier": "À vérifier", "carburant": "Carburant",
                   "entretien": "Entretien et réparations", "autres": "Péages, amendes, autres", "rejete": "Rejetées"}
EXPENSE_GROUP = {"carburant": "carburant", "reparation": "entretien", "entretien": "entretien", "peage": "autres",
                 "amende": "autres", "autre": "autres"}

EXPENSES = """{% extends "base" %}{% from "period" import bar %}{% block title %}Dépenses{% endblock %}{% block crumb %}Dépenses et reçus{% endblock %}{% block body %}
<div class="pagehead"><div><h1>{{ expense_filters[filtre] if filtre else 'Dépenses et reçus' }}</h1><p>Pièces envoyées par les chauffeurs et saisies</p></div>
<div class="months">{{ bar(month, today, kinds, base ~ '/depenses', '&filtre=' ~ filtre) }}
<a class="btn primary" href="{{ base }}/depenses.csv?mois={{ month.key }}">Télécharger (CSV)</a></div></div>
<div class="kpis compact">
<a class="kpi {{ 'on' if not filtre }}" href="{{ base }}/depenses?mois={{ month.key }}"><span class="label">Total compté</span><span class="value">{{ fcfa(total) }}</span><span class="sub">{{ counted }} pièce{{ 's' if counted > 1 }} enregistrée{{ 's' if counted > 1 }} ou validée{{ 's' if counted > 1 }}</span></a>
<a class="kpi {{ 'on' if filtre == 'carburant' }}" href="{{ base }}/depenses?mois={{ month.key }}&amp;filtre=carburant"><span class="label">Carburant</span><span class="value">{{ fcfa(groups.carburant) }}</span><span class="sub">{{ number(liters) }} L achetés</span></a>
<a class="kpi {{ 'on' if filtre == 'entretien' }}" href="{{ base }}/depenses?mois={{ month.key }}&amp;filtre=entretien"><span class="label">Entretien et réparations</span><span class="value">{{ fcfa(groups.entretien) }}</span><span class="sub">péages, amendes, autres : {{ fcfa(groups.autres) }}</span></a>
<a class="kpi {{ 'warning' if pending else 'good' }} {{ 'on' if filtre == 'a_verifier' }}" href="{{ base }}/depenses?mois={{ month.key }}&amp;filtre=a_verifier"><span class="label">À vérifier</span><span class="value">{{ pending }}</span><span class="sub">{{ fcfa(pending_amount) }} non comptés</span></a>
</div>
<section class="panel"><div class="panel-head"><h2>{{ shown|length }} pièce{{ 's' if shown|length > 1 }}{% if filtre %} · {{ expense_filters[filtre]|lower }}{% endif %}</h2><span>Total compté : {{ fcfa(total) }}CFA</span></div>
{% if shown %}<div class="tablewrap"><table><thead><tr><th>Date</th><th>Véhicule · chauffeur</th><th>Catégorie · fournisseur</th><th class="num">Montant</th><th class="num">Litres</th><th class="num">Compteur</th><th>Statut</th><th>Contrôles</th><th></th></tr></thead><tbody>
{% for e in shown %}<tr><td>{{ e.day.strftime('%d/%m/%Y') }}</td><td class="two">{{ e.vehicle_label or '—' }}<small>{{ e.driver_name or 'sans chauffeur' }}</small></td><td class="two">{{ categories.get(e.category, e.category) }}{% if e.vendor %}<small>{{ e.vendor }}</small>{% endif %}</td>
<td class="num">{{ fcfa(e.amount) }}</td><td class="num">{{ number(e.liters, 1) if e.liters else '—' }}</td><td class="num">{{ number(e.odometer) if e.odometer else '—' }}</td>
<td><span class="chip {{ status_level[e.status] }}">{{ statuses[e.status] }}</span></td><td class="wrap-text"><small>{{ e.controls or '—' }}</small></td>
<td><div class="btns{{ ' review' if e.status == 'a_verifier' and user.role == 'gestion' }}">{% if e.status == 'a_verifier' and user.role == 'gestion' %}<form method="post" action="{{ base }}/depenses/{{ e.id }}/valider?mois={{ month.key }}" class="validate"><input type="hidden" name="csrf" value="{{ csrf }}">
<select name="vehicule" aria-label="Véhicule du reçu" title="Corrigez le véhicule si le reçu concerne un autre véhicule">{% if not e.vehicle_id %}<option value="">Véhicule ?</option>{% endif %}{% for v in vehicles if v.active %}<option value="{{ v.id }}" {{ 'selected' if v.id == e.vehicle_id }}>{{ v.label }}</option>{% endfor %}</select>
<button class="btn primary">Valider</button></form>{% endif %}
{% if e.receipt_file_key %}{{ viewer(base ~ '/pieces/' ~ e.id, e.receipt_file_key, 'd-' ~ e.id, 'Photo', (e.vehicle_label or 'Reçu') ~ ' · ' ~ e.day.strftime('%d/%m/%Y')) }}{% endif %}
{% if e.status == 'a_verifier' and user.role == 'gestion' %}<form method="post" action="{{ base }}/depenses/{{ e.id }}/rejeter?mois={{ month.key }}"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Rejeter</button></form>{% endif %}</div></td></tr>{% endfor %}</tbody>
{% if not filtre %}<tfoot><tr><td colspan="3">Total compté (enregistré ou validé)</td><td class="num">{{ fcfa(total) }}</td><td class="num">{{ number(liters) }}</td><td colspan="4"></td></tr></tfoot>{% endif %}</table></div>
{% else %}<p class="empty">Aucune pièce {{ 'dans cette rubrique ' if filtre }}en {{ month.label }}.</p>{% endif %}
<p class="note">Un reçu « à vérifier » ou « rejeté » n'est pas compté dans les totaux.</p></section>{% endblock %}"""

ENVIRONMENT = Environment(loader=DictLoader({"base": BASE, "login": LOGIN, "account": ACCOUNT, "home": HOME,
                                             "invite": INVITE, "welcome": WELCOME,
                                             "expenses": EXPENSES, "period": PERIOD, "gestion": espace_gestion.GESTION,
                                             "carte": espace_carte.CARTE, "dossier": espace_dossier.DOSSIER,
                                             "affectations": espace_affectations.AFFECTATIONS,
                                             "utilisation": espace_utilisation.UTILISATION,
                                             "stations": espace_stations.STATIONS,
                                             "garage": espace_utilisation.GARAGE,
                                             "sinistres": espace_sinistres.SINISTRES,
                                             "sinistre": espace_sinistres.SINISTRE,
                                             "sinistre_macros": espace_sinistres.YESNO}),
                          autoescape=select_autoescape(default=True, default_for_string=True))


def _search_name(name, query) -> bool:
    """Recherche tolérante (accents, majuscules) dans un nom."""
    fold = lambda x: "".join(c for c in unicodedata.normalize("NFD", str(x or "").lower())  # noqa: E731
                             if unicodedata.category(c) != "Mn")
    return fold(query).strip() in fold(name)


ENVIRONMENT.tests["search_name"] = _search_name
HEADERS = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; font-src 'self'; "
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
            err=ALL_ERRORS.get(request.query_params.get("err", "")), ui_css=ui.LIGHT_CSS, icon=ui.icon, viewer=ui.viewer, initials=ui.initials,
            fcfa=fcfa, number=number, roles=ROLES, min_password=MIN_PASSWORD,
            clients=st.list_tenants() if user and user.get("falcon") else [], expense_filters=EXPENSE_FILTERS, kinds=KINDS, **ctx)
        headers = HEADERS
        if ctx.get("csp"):
            # Page Carte : les serveurs de tuiles (OpenStreetMap…) exigent de connaître le site appelant ;
            # seule l'origine est envoyée, jamais l'adresse complète de la page.
            headers = {**HEADERS, "Content-Security-Policy": ctx["csp"],
                       "Referrer-Policy": "strict-origin-when-cross-origin"}
        return HTMLResponse(html, headers=headers)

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

    # -- invitation : la personne choisit son mot de passe depuis le lien reçu ----------------------------

    @r.get("/invitation/{code}", response_class=HTMLResponse)
    def invite_form(request: Request, slug: str, code: str):
        t = tenant_or_404(slug)
        invited = st.find_invite(t.id, code)
        return page("invite", request, t, None, invited=invited, code=code,
                    invite_csrf=deps.vault.sign({"invite": code, "espace": slug}, 3600))

    @r.post("/invitation/{code}")
    def accept_invite(request: Request, slug: str, code: str, csrf: str = Form(""), new: str = Form(""),
                      confirm: str = Form("")):
        t = tenant_or_404(slug)
        signed = deps.vault.unsign(csrf) or {}
        if signed.get("invite") != code or signed.get("espace") != slug:
            return RedirectResponse(f"/espace/{slug}/invitation/{code}?err=formulaire", status_code=303)
        if len(new) < MIN_PASSWORD or new != confirm:
            return RedirectResponse(f"/espace/{slug}/invitation/{code}?err=invitation", status_code=303)
        user = st.accept_invite(t.id, code, hash_password(new))
        if user is None:
            return RedirectResponse(f"/espace/{slug}/invitation/{code}", status_code=303)
        st.audit(t.id, f"client:{user['email']}", "invitation_acceptee", "client_user", user["id"], None)
        resp = RedirectResponse(f"/espace/{slug}/bienvenue", status_code=303)
        set_session(resp, t, user)
        return resp

    @r.get("/bienvenue", response_class=HTMLResponse)
    def welcome(request: Request, slug: str):
        t = tenant_or_404(slug)
        user = require(request, t)
        bot = (st.tenant_active(slug) or {}).get("telegram_bot_username")
        tg_link = None
        if bot and not user["falcon"] and not user.get("telegram_chat_id"):
            code = user.get("telegram_link_code") or st.new_telegram_code(t.id, user["id"])
            tg_link = f"https://t.me/{bot}?start={code}"
        return page("welcome", request, t, user, page="compte", mois="", tg_link=tg_link)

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

    def overview(request: Request, slug: str, mois: str | None, view: str):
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
                           balances=st.balances(t.id), driver_names={d["id"]: d["full_name"] for d in drivers},
                           history=st.expenses_between(t.id, min(_months_back(month, month.trend_len - 1).start,
                                                                  month.start - timedelta(days=62)), month.end),
                           wialon=[{**r, "read_at": r["read_at"].astimezone(t.tz)}
                                   for r in st.wialon_readings(t.id, compteur_wialon.since(now))],
                           vehicle_changes=[{**c, "read_at": c["read_at"].astimezone(t.tz)}
                                            for c in st.vehicle_changes(t.id)])
        try:
            o.queue += espace_utilisation.garage_items(st, t)
            if view == "synthese":
                # Relevé de secours si celui du matin n'a pas tourné : l'indicateur se remplit à la visite suivante.
                utilisation.page_collect(st, deps.telemetry(t) if deps.telemetry else None, t, today,
                                         deps.utilisation_collect)
                o.kpis += espace_utilisation.overview_kpis(st, t, month, today)
        except Exception:
            log.exception("Indicateurs d'utilisation indisponibles (%s)", t.slug)
        try:
            links = st.claims_by_incident(t.id)
            for it in o.queue:
                if it.incident_id in links:
                    it.claim_id = links[it.incident_id]
            o.queue += espace_sinistres.claim_items(st, t, {it.claim_id for it in o.queue if it.claim_id})
            if view == "synthese":
                o.kpis.append(espace_sinistres.overview_kpi(st, t, month))
        except Exception:
            log.exception("Indicateurs sinistres indisponibles (%s)", t.slug)
        return page("home", request, t, user, page="home", view=view, titles=VIEWS,
                    view_url=f"/espace/{slug}" + (f"/{view}" if view != "synthese" else ""),
                    o=o, mois=month.key, groups=GROUPS, charts=charts, wialon_labels=compteur_wialon.STATUS_LABELS,
                    model_gap=t.rules.model_gap_ratio,
                    trend_points=[(p.label, p.groups) for p in o.trend], chart_series=[(k, n) for k, n, _ in GROUPS],
                    month_total=sum(a for _, _, a in o.month_groups),
                    trend_l100=[(p.label, p.l_100km) for p in o.trend],
                    cons_rows=[(c.label, c.l_100km, c.reference, c.over) for c in o.consumption],
                    now=f"{now:%d/%m/%Y à %H h %M}", gap_pct=round(t.rules.fuel_gap_ratio * 100),
                    ai=ai_quota(t, now) if view == "synthese" else {}, garage_answers=espace_utilisation.ANSWER_CHOICES)

    def ai_quota(t, now) -> dict:
        quota = quota_of(t)
        if not quota:
            return {}
        used = st.count_ai_usage(t.id, now.replace(day=1, hour=0, minute=0, second=0, microsecond=0))
        pct = round(100 * used / quota)
        return {"quota": quota, "used": used, "pct": pct, "state": quota_state(pct)}

    @r.get("", response_class=HTMLResponse)
    def home(request: Request, slug: str, mois: str | None = None):
        return overview(request, slug, mois, "synthese")

    def add_view(view: str):
        def show(request: Request, slug: str, mois: str | None = None):
            return overview(request, slug, mois, view)
        r.add_api_route(f"/{view}", show, methods=["GET"], response_class=HTMLResponse, name=f"vue_{view}")

    for view in VIEWS:
        if view != "synthese":
            add_view(view)

    @r.get("/depenses", response_class=HTMLResponse)
    def expenses(request: Request, slug: str, mois: str | None = None, filtre: str = ""):
        t = tenant_or_404(slug)
        user = require(request, t)
        today = datetime.now(t.tz).date()
        month = Month.parse(mois, today)
        rows = [_expense_view(e) for e in st.expenses_between(t.id, month.start, month.end)]
        counted = [e for e in rows if e["status"] in ("enregistre", "valide")]
        filtre = filtre if filtre in EXPENSE_FILTERS else ""
        if filtre in ("a_verifier", "rejete"):
            shown = [e for e in rows if e["status"] == filtre]
        elif filtre:
            shown = [e for e in rows if EXPENSE_GROUP.get(e["category"], "autres") == filtre and e["status"] != "rejete"]
        else:
            shown = rows
        shown = shown[::-1]   # les plus récents en haut (la requête est chronologique, l'export CSV aussi)
        groups = {"carburant": 0.0, "entretien": 0.0, "autres": 0.0}
        for e in counted:
            groups[EXPENSE_GROUP.get(e["category"], "autres")] += e["amount"] or 0
        pending = [e for e in rows if e["status"] == "a_verifier"]
        return page("expenses", request, t, user, page="depenses", mois=month.key, month=month, today=today,
                    rows=rows, shown=shown, filtre=filtre, groups=groups, counted=len(counted), pending=len(pending),
                    pending_amount=sum(e["amount"] or 0 for e in pending), total=sum(e["amount"] or 0 for e in counted),
                    liters=sum(e["liters"] or 0 for e in counted if e["category"] == "carburant"),
                    categories=CATEGORY_LABELS, statuses=STATUS_LABELS, status_level=STATUS_LEVEL,
                    vehicles=st.vehicle_rows(t.id))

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
        return serve(t, e["receipt_file_key"])

    def serve(t, key: str) -> Response:
        """Pièce du client (reçu, papier, facture…), affichée sans rien pouvoir exécuter."""
        found = st.stored_file(t.id, key)
        if found:
            media_type, content = found["media_type"], bytes(found["content"])
        else:
            content, media_type = _local_file(deps.files_root, key, t.slug)
        if media_type not in ("image/jpeg", "image/png", "image/webp", "application/pdf"):
            media_type = "application/octet-stream"
        return Response(content, media_type=media_type,
                        headers={**HEADERS, "Content-Security-Policy": "default-src 'none'; img-src 'self'; "
                                                                      "frame-ancestors 'none'; sandbox",
                                 "Content-Disposition": "inline"})

    def save_file(t, content: bytes, media_type: str) -> str:
        key = espace_dossier.new_key(t.slug, media_type)
        if deps.files_root:  # développement : pièces sur disque
            path = Path(deps.files_root) / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        else:
            st.save_file(t.id, key, content, media_type)
        return key

    def review(request: Request, slug: str, expense_id: UUID, csrf: str, accept: bool, vehicle: str = ""):
        t = tenant_or_404(slug)
        user = require(request, t)
        check_csrf(user, csrf)
        mois = request.query_params.get("mois")
        back = f"/espace/{slug}/depenses?mois={mois}&" if mois else f"/espace/{slug}/alertes?"
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        e = st.expense(t.id, expense_id)
        status = "valide" if accept else "rejete"
        if accept and e is not None and vehicle and vehicle != str(e["vehicle_id"] or ""):
            # Véhicule partagé ou remplacement : le référent rattache le reçu au bon véhicule avant de valider.
            try:
                new_vehicle = UUID(vehicle)
            except ValueError:
                return RedirectResponse(back + "err=deja_traite", status_code=303)
            if not st.set_expense_vehicle(t.id, expense_id, new_vehicle):
                return RedirectResponse(back + "err=deja_traite", status_code=303)
            st.audit(t.id, user["actor"], "depense_vehicule", "expense", expense_id,
                     {"avant": str(e["vehicle_id"] or ""), "apres": vehicle})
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

    def collect_utilisation(t, today) -> bool:
        return utilisation.page_collect(st, deps.telemetry(t) if deps.telemetry else None, t, today,
                                        deps.utilisation_collect)

    espace_utilisation.add_routes(r, SimpleNamespace(store=st, tenant_or_404=tenant_or_404, require=require,
                                                     check_csrf=check_csrf, page=page, collect=collect_utilisation))
    espace_sinistres.add_routes(r, SimpleNamespace(store=st, tenant_or_404=tenant_or_404, require=require,
                                                   check_csrf=check_csrf, page=page, save=save_file, headers=HEADERS))
    espace_affectations.add_routes(r, SimpleNamespace(
        store=st, tenant_or_404=tenant_or_404, require=require, check_csrf=check_csrf, page=page, headers=HEADERS,
        badges=lambda t: badges_wialon.page_sync(st, deps.telemetry(t) if deps.telemetry else None, t,
                                                 deps.badge_sync),
        telemetry=deps.telemetry, memo=deps.badge_sync))
    espace_gestion.add_routes(r, SimpleNamespace(store=st, tenant_or_404=tenant_or_404, require=require,
                                                 check_csrf=check_csrf, page=page, notify=deps.notify, roles=ROLES,
                                                 public_url=deps.public_url))
    espace_dossier.add_routes(r, SimpleNamespace(store=st, tenant_or_404=tenant_or_404, require=require,
                                                 check_csrf=check_csrf, page=page, serve=serve, save=save_file))
    changement_vehicule.add_routes(r, SimpleNamespace(store=st, tenant_or_404=tenant_or_404, require=require,
                                                      check_csrf=check_csrf, notify=deps.notify,
                                                      telemetry=deps.telemetry))
    compteur_wialon.add_routes(r, SimpleNamespace(store=st, tenant_or_404=tenant_or_404, require=require,
                                                  check_csrf=check_csrf, telemetry=deps.telemetry, serve=serve))
    espace_stations.add_routes(r, SimpleNamespace(
        store=st, tenant_or_404=tenant_or_404, require=require, check_csrf=check_csrf, page=page, headers=HEADERS,
        locate=lambda t: stations.page_locate(st, deps.telemetry(t) if deps.telemetry else None,
                                              geocode.default(), t, deps.stations_locate)))
    espace_carte.add_routes(r, SimpleNamespace(store=st, tenant_or_404=tenant_or_404, require=require, page=page,
                                               telemetry=deps.telemetry, cache=deps.map_cache))

    @r.post("/depenses/{expense_id}/valider")
    def accept(request: Request, slug: str, expense_id: UUID, csrf: str = Form(""), vehicule: str = Form("")):
        return review(request, slug, expense_id, csrf, True, vehicule)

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
            "pending": sum(1 for it in o.queue if it.expense_id), "spent": o.spent_text, "month": month.label,
            "top": o.queue[0].title if o.queue else ""}


def _months_back(month: Month, n: int) -> Month:
    for _ in range(n):
        month = month.previous
    return month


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
