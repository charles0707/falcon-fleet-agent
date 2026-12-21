"""Espace d'administration FALCON : création et paramétrage des clients.

Pages HTML rendues par le serveur, sous /admin. Accès par e-mail et mot de passe ; session dans un
cookie signé (HttpOnly, SameSite=Strict) et jeton anti-CSRF sur chaque formulaire. Les jetons
Telegram et Wialon saisis ici sont chiffrés avant d'être enregistrés et ne sont jamais réaffichés.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import date, datetime
import hashlib
import hmac
from types import SimpleNamespace
from typing import Callable
from uuid import UUID
from zoneinfo import available_timezones

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from jinja2 import DictLoader, Environment, select_autoescape

from . import admin_conso, admin_erreurs, stations, ui
from .admin_store import VEHICLE_FIELDS, AdminStore
from .invitations import CLIENT_MIN_PASSWORD, invite_view, unusable_password_hash
from .espace import admin_session, client_summary
from .maintenance import maintenance_due, maintenance_next_text
from .runtime import ENV, Runtime
from .telegram import TelegramClient
from .vault import Vault, check_password, hash_password

log = logging.getLogger("falcon_fleet")

COOKIE = "falcon_admin"
SESSION_TTL_S = 8 * 3600
MAX_FAILURES, LOCK_S = 5, 15 * 60

MESSAGES = {
    "client_cree": "Client créé. Complétez ses paramètres ci-dessous.",
    "parametres": "Paramètres enregistrés.",
    "telegram": "Bot Telegram enregistré et vérifié.",
    "telegram_webhook": "Bot Telegram enregistré, vérifié et branché sur le service.",
    "wialon": "Jeton Wialon enregistré.",
    "vehicule": "Véhicule enregistré.",
    "chauffeur": "Chauffeur ajouté : transmettez-lui son lien d'activation.",
    "lien": "Nouveau lien d'activation créé. L'ancien téléphone est détaché.",
    "mot_de_passe": "Mot de passe changé.",
    "import": "Import Wialon terminé.",
    "entretien": "Entretien enregistré.",
    "entretien_supprime": "Entretien supprimé.",
    "acces": "Accès créé : envoyez-lui le lien d'invitation ci-dessous (WhatsApp ou e-mail).",
    "invitation": "Nouveau lien d'invitation créé : l'ancien ne marche plus. Envoyez-le à la personne.",
    "invitation_en_cours": "Invitation en cours : renvoyez ce message à la personne.",
    "acces_modifie": "Accès mis à jour.",
}
ERRORS = {
    "slug": "Identifiant invalide : lettres minuscules, chiffres et tirets (3 à 30 caractères).",
    "slug_pris": "Cet identifiant est déjà utilisé.",
    "telegram": "Jeton Telegram refusé par Telegram. Vérifiez-le auprès de @BotFather.",
    "wialon": "Jeton Wialon refusé ou groupe introuvable.",
    "wialon_absent": "Enregistrez d'abord le jeton Wialon du client.",
    "champ": "Valeur invalide dans le formulaire.",
    "entretien": "Entretien incomplet : indiquez l'opération et au moins un intervalle (km ou mois). "
                 "Dates au format JJ/MM/AAAA.",
    "mot_de_passe": "Mot de passe actuel incorrect, ou nouveau mot de passe trop court (12 caractères au moins).",
    "fuseau": "Fuseau horaire inconnu (exemple : Africa/Abidjan).",
    "telegram_pris": "Ce bot Telegram est déjà utilisé par un autre client : un bot ne peut servir qu'un client.",
    "telegram_env": "Le jeton de ce bot est fixé dans l'hébergement (variable d'environnement) : retirez-la avant d'en saisir un ici.",
    "webhook": "Telegram n'a pas accepté le branchement du bot. Rien n'a été modifié : réessayez dans un instant.",
    "chauffeur_inactif": "Réactivez d'abord ce chauffeur : un lien d'activation ne fonctionne que pour un chauffeur actif.",
    "chauffeur_existe": "Un chauffeur actif porte déjà ce nom.",
    "formulaire": "Formulaire expiré : rechargez la page et recommencez.",
    "acces": "Accès incomplet : nom et e-mail valide.",
    "acces_existe": "Un accès existe déjà pour cet e-mail chez ce client.",
}
MAX_TRACKED_FAILURES = 10_000


@dataclass
class AdminDeps:
    store: AdminStore
    vault: Vault
    runtime: Runtime
    public_url: str | None = None
    telegram_factory: Callable[[str], object] = TelegramClient
    wialon_factory: Callable[[str], object] | None = None
    secure_cookie: bool = True
    failures: dict = field(default_factory=dict)


# -- gabarits --------------------------------------------------------------------------------------

BASE = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{% block title %}Administration{% endblock %} · Falcon Fleet</title>
<style>{{ ui_css|safe }}
.fgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:12px;align-items:end}
.fgrid label input,.fgrid label select{display:block;width:100%;margin-top:6px}
.fgrid>button,form.stack>button.btn{justify-self:start;align-self:flex-start}
input.s{width:72px}input.m{width:136px}td select{max-width:170px}.muted{color:var(--muted)}
.panel-head .btns{margin-left:auto}.pagehead .btn{white-space:nowrap}
{{ extra_css|safe if extra_css }}</style></head><body>
{% if admin %}<div class="app"><aside class="side">
<a class="logo" href="/admin"><img src="/marque/logo-blanc.png" alt="FALCON" width="100" height="28"><span><strong>Fleet</strong><small>Administration</small></span></a>
<div class="org"><small>Espace</small><strong>FALCON · tous les clients</strong></div>
<div class="navlabel">Administration</div>
<nav aria-label="Menu">
<a href="/admin" class="{{ 'on' if nav == 'home' }}">{{ icon('clients') }}Clients</a>
{% if t %}<a href="/admin/clients/{{ t.slug }}" class="on">{{ icon('settings') }}{{ t.name }}</a>
<a href="/admin/clients/{{ t.slug }}/espace">{{ icon('overview') }}Son tableau de bord</a>{% endif %}
<a href="/admin/consommation" class="{{ 'on' if nav == 'conso' }}">{{ icon('gauge') }}Consommation Agent Bot</a>
<a href="/admin/erreurs" class="{{ 'on' if nav == 'erreurs' }}">{{ icon('alert') }}Erreurs</a>
<a href="/admin/compte" class="{{ 'on' if nav == 'compte' }}">{{ icon('user') }}Mon compte</a></nav>
<div class="me"><span class="avatar">{{ initials(admin) }}</span><div><strong>{{ admin }}</strong><small>Administrateur FALCON</small></div>
<form method="post" action="/admin/logout"><input type="hidden" name="csrf" value="{{ csrf }}"><button title="Se déconnecter" aria-label="Se déconnecter">{{ icon('logout') }}</button></form></div>
</aside><main class="main">
<div class="topbar"><div class="crumbs"><a href="/admin">Administration</a><span>/</span><span>{% block crumb %}Clients{% endblock %}</span></div>
<form method="post" action="/admin/logout" class="logout"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">{{ icon('logout') }}Se déconnecter</button></form></div>
<div class="content">
{% if ok %}<div class="flash ok" role="status">{{ ok }}</div>{% endif %}{% if err %}<div class="flash err" role="alert">{{ err }}</div>{% endif %}
{% block body %}{% endblock %}</div></main></div>
{% else %}<div class="single">{% if ok %}<div class="flash ok" role="status">{{ ok }}</div>{% endif %}{% if err %}<div class="flash err" role="alert">{{ err }}</div>{% endif %}
{% block single %}{% endblock %}</div>{% endif %}</body></html>"""

LOGIN = """{% extends "base" %}{% block title %}Connexion{% endblock %}{% block single %}
<section class="panel narrow"><div class="login-head"><img class="logo-full" src="/marque/logo.png" alt="FALCON Control Systems" width="160" height="45"><h1>Administration</h1><p class="m">Falcon Fleet · accès réservé à FALCON</p></div>
<form method="post" action="/admin/login" class="stack">
<input type="hidden" name="csrf" value="{{ login_csrf }}">
<label>E-mail<input name="email" type="email" autocomplete="username" required></label>
<label>Mot de passe<input name="password" type="password" autocomplete="current-password" required></label>
<button class="big">Se connecter</button></form></section>{% endblock %}"""

HOME = """{% extends "base" %}{% block body %}
<div class="pagehead"><div><h1>Clients</h1><p>{{ clients|length }} client{{ 's' if clients|length > 1 }} · un seul compte FALCON pour tous les tableaux de bord</p></div></div>
<section class="panel"><div class="panel-head"><h2>Tableaux de bord</h2><span>situation du jour, droits Gestion</span></div><div class="tablewrap"><table><thead><tr><th>Client</th><th>Critique</th><th>À surveiller</th><th>Reçus à vérifier</th><th>Dépenses du mois</th><th>Premier point à traiter</th><th></th></tr></thead><tbody>
{% for o in clients if o.summary %}<tr><td><strong>{{ o.tenant.name }}</strong></td>
<td>{% if o.summary.critical %}<span class="chip critical">{{ o.summary.critical }}</span>{% else %}<span class="chip good">0</span>{% endif %}</td>
<td>{% if o.summary.warning %}<span class="chip warning">{{ o.summary.warning }}</span>{% else %}0{% endif %}</td>
<td>{{ o.summary.pending }}</td><td>{{ o.summary.spent }}</td><td class="muted wrap-text">{{ o.summary.top[:90] }}</td>
<td><a class="btn primary" href="/admin/clients/{{ o.tenant.slug }}/espace">Ouvrir le tableau de bord</a></td></tr>
{% else %}<tr><td colspan="7" class="muted">Aucun client actif.</td></tr>{% endfor %}</tbody></table></div>
<p class="note">Votre compte FALCON ouvre le tableau de bord de chaque client avec les droits Gestion, sans identifiant propre au client.</p></section>
<section class="panel"><div class="panel-head"><h2>Paramétrage</h2><span>bot, Wialon et activation des chauffeurs</span></div><div class="tablewrap"><table><thead><tr><th>Client</th><th>Bot Telegram</th><th>Wialon</th><th>Véhicules</th><th>Chauffeurs activés</th></tr></thead><tbody>
{% for o in clients %}<tr><td><a href="/admin/clients/{{ o.tenant.slug }}">{{ o.tenant.name }}</a> <span class="muted">{{ o.tenant.slug }}</span></td>
<td>{% if o.bot_username %}<span class="chip good">@{{ o.bot_username }}</span>{% elif o.env_bot %}<span class="chip good">variable Render</span>{% else %}<span class="chip muted">à configurer</span>{% endif %}</td>
<td>{% if 'wialon_token' in o.secrets or o.env_wialon %}<span class="chip good">connecté</span>{% else %}<span class="chip muted">à configurer</span>{% endif %}</td>
<td>{{ o.vehicles }}</td><td>{{ o.drivers_linked }} / {{ o.drivers }}</td></tr>{% endfor %}</tbody></table></div></section>
<section class="panel"><div class="panel-head"><h2>Nouveau client</h2></div><form method="post" action="/admin/clients" class="formrow">
<input type="hidden" name="csrf" value="{{ csrf }}">
<label>Nom<input name="name" required placeholder="Transports Kouassi"></label>
<label>Identifiant<input name="slug" required pattern="[a-z0-9-]{3,30}" placeholder="kouassi"></label>
<button class="btn primary">Créer</button></form>
<p class="note">L'identifiant apparaît dans l'adresse du bot et ne peut plus être changé.</p></section>{% endblock %}"""

CLIENT = """{% extends "base" %}{% block title %}{{ t.name }}{% endblock %}{% block crumb %}{{ t.name }}{% endblock %}{% block body %}
<div class="pagehead"><div><h1>{{ t.name }}</h1><p>Identifiant {{ t.slug }} · paramétrage du client</p></div>
<div class="actions"><a class="btn primary" href="/admin/clients/{{ t.slug }}/espace">Ouvrir son tableau de bord</a></div></div>
<nav class="subnav" aria-label="Rubriques"><a href="#bot">Bot Telegram</a><a href="#wialon">Wialon</a><a href="#parametres">Paramètres</a><a href="#vehicules">Véhicules</a><a href="#entretiens">Entretiens</a><a href="#chauffeurs">Chauffeurs</a><a href="#acces">Accès</a></nav>

<section class="panel" id="bot"><div class="panel-head"><h2>Bot Telegram</h2></div>
{% if env_bot %}<p><span class="chip good">défini par variable Render</span> Le jeton saisi ici ne sera utilisé que si la variable est vidée.</p>{% endif %}
{% if bot %}<p>Bot actuel : <strong>@{{ bot }}</strong></p>{% endif %}
<form method="post" action="/admin/clients/{{ t.slug }}/telegram" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Jeton donné par @BotFather<input name="token" type="password" autocomplete="off" required placeholder="{{ 'Remplacer le jeton enregistré' if has_bot else '123456:ABC…' }}"></label>
<button class="btn primary">Vérifier et enregistrer</button></form></section>

<section class="panel" id="wialon"><div class="panel-head"><h2>Wialon</h2></div>
{% if env_wialon %}<p><span class="chip good">défini par variable Render</span></p>{% elif has_wialon %}<p><span class="chip good">jeton enregistré</span></p>{% endif %}
<form method="post" action="/admin/clients/{{ t.slug }}/wialon" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Jeton en lecture seule<input name="token" type="password" autocomplete="off" required></label>
<button class="btn primary">Enregistrer</button></form>
<form method="post" action="/admin/clients/{{ t.slug }}/wialon/import" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Importer les véhicules d'un groupe Wialon<input name="group" required placeholder="Nom exact du groupe, ex. FALCON"></label>
<button class="btn">Importer</button></form></section>

<section class="panel" id="parametres"><div class="panel-head"><h2>Paramètres</h2></div><form method="post" action="/admin/clients/{{ t.slug }}/parametres" class="stack"><input type="hidden" name="csrf" value="{{ csrf }}">
<div class="fgrid">
<label>Nom<input name="name" value="{{ t.name }}" required></label>
<label>Fuseau horaire<input name="timezone" value="{{ t.timezone }}" required></label>
<label>Référents (identifiants Telegram)<input name="referents" value="{{ referents }}" placeholder="123456789, 987654321"></label>
<label>Direction (identifiants Telegram)<input name="direction" value="{{ direction }}"></label>
<label>Gestionnaire des véhicules (remise des clés)<input name="vehicle_manager" value="{{ t.settings.get('vehicle_manager', '') }}" maxlength="60" placeholder="M. COULIBALY"></label>
<label>Réseaux de stations autorisés<input name="fuel_networks" value="{{ (t.settings.get('fuel_networks') or [])|join(', ') }}" maxlength="300" placeholder="Afriq'Oil, Petroci (vide = tous)"></label>
<label>Prix du super, {{ month }} (FCFA/L)<input name="price_super" inputmode="numeric" value="{{ price_super }}"></label>
<label>Prix du gasoil, {{ month }} (FCFA/L)<input name="price_gasoil" inputmode="numeric" value="{{ price_gasoil }}"></label>
<label>Alertes documents (jours avant échéance)<input name="document_alert_days" value="{{ doc_days }}"></label>
<label>Écart de consommation toléré (%)<input name="fuel_gap" inputmode="decimal" value="{{ fuel_gap }}"></label>
<label>Écart de prix au litre toléré (%)<input name="price_tolerance" inputmode="decimal" value="{{ price_tol }}"></label>
<label>Délai de justification d'une avance (jours)<input name="advance_days" inputmode="numeric" value="{{ advance_days }}"></label>
<label>Quota mensuel de lectures de photos (vide : illimité)<input name="ai_quota" inputmode="numeric" value="{{ ai_quota or '' }}" placeholder="ex. {{ quota_hint }}"></label>
</div>
<fieldset class="options"><legend>Options anti-fraude carburant (selon la demande du client)</legend>
<label class="check"><input type="checkbox" name="opt_gauge_photos" value="1" {{ 'checked' if opt_gauge_photos }}> Reçu de carburant compté seulement avec la photo de la jauge avant et après le plein</label>
<label class="check"><input type="checkbox" name="opt_monthly_review" value="1" {{ 'checked' if opt_monthly_review }}> Bilan mensuel de la consommation : chaque véhicule comparé à sa référence et aux véhicules du même modèle</label>
<label class="check"><input type="checkbox" name="opt_fuel_recap" value="1" {{ 'checked' if opt_fuel_recap }}> Récapitulatif des pleins de la veille envoyé chaque matin aux référents</label>
<label>Écart toléré avec le même modèle (%)<input name="model_gap" inputmode="decimal" value="{{ model_gap }}"></label></fieldset>
<p class="note">Quota : nombre de photos que l'Agent Bot lit chaque mois pour ce client (≈ 16 par véhicule). Au-delà, le bot continue ; le client et ses référents sont prévenus à 80 % puis à 100 %, et le dépassement apparaît dans Consommation Agent Bot.</p>
<p class="note">Le plus simple : chaque utilisateur de l'espace client crée son lien d'alertes dans Gestion > Équipe (aucun identifiant à recopier). Sinon, un référent obtient son identifiant en écrivant « bonjour » au bot.</p><button class="btn primary">Enregistrer</button></form></section>

<section class="panel" id="vehicules"><div class="panel-head"><h2>Véhicules</h2></div><div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Immatriculation</th><th>Carburant</th><th>Réservoir (L)</th><th>L/100 km</th><th>L/h ralenti</th><th>Contrôle</th><th>Unité Wialon</th><th>Actif</th><th></th></tr></thead><tbody>
{% for v in vehicles %}{% set f = 'v-' ~ v.id %}<tr>
<td><input form="{{ f }}" name="label" value="{{ v.label }}" class="m"></td>
<td><input form="{{ f }}" name="plate" value="{{ v.plate or '' }}" class="m"></td>
<td><select form="{{ f }}" name="fuel_type"><option value=""></option>{% for ft in ['super','gasoil'] %}<option {{ 'selected' if v.fuel_type == ft }}>{{ ft }}</option>{% endfor %}</select></td>
<td><input form="{{ f }}" name="tank_capacity_l" value="{{ fmt(v.tank_capacity_l) }}" class="s"></td>
<td><input form="{{ f }}" name="fuel_reference_l_100km" value="{{ fmt(v.fuel_reference_l_100km) }}" class="s"></td>
<td><input form="{{ f }}" name="fuel_reference_l_h" value="{{ fmt(v.fuel_reference_l_h) }}" class="s"></td>
<td><select form="{{ f }}" name="fuel_control">{% for k, l in controls %}<option value="{{ k }}" {{ 'selected' if v.fuel_control == k }}>{{ l }}</option>{% endfor %}</select></td>
<td><input form="{{ f }}" name="wialon_unit_id" value="{{ v.wialon_unit_id or '' }}" class="m"></td>
<td><input form="{{ f }}" type="checkbox" name="active" value="1" {{ 'checked' if v.active }}></td>
<td><form id="{{ f }}" method="post" action="/admin/clients/{{ t.slug }}/vehicules/{{ v.id }}"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Enregistrer</button></form></td></tr>{% endfor %}</tbody></table></div>
<form method="post" action="/admin/clients/{{ t.slug }}/vehicules" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Ajouter un véhicule<input name="label" required placeholder="2183 LP 01 · L200"></label><button class="btn">Ajouter</button></form></section>

<section class="panel" id="entretiens"><div class="panel-head"><h2>Entretiens</h2></div>
<p class="note">Prochaine échéance au premier atteint : kilométrage (dernier fait + intervalle) ou date (dernière fois + nombre de mois). Après une intervention, mettez à jour « dernier fait » : les alertes repartent sur le nouveau cycle.</p>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Opération</th><th>Tous les (km)</th><th>Tous les (mois)</th><th>Dernier fait (km)</th><th>Dernier fait (date)</th><th>Prochaine échéance</th><th>Statut</th><th></th></tr></thead><tbody>
{% for m in plans %}{% set f = 'm-' ~ m.id %}<tr>
<td>{{ m.label }}</td>
<td><input form="{{ f }}" name="operation" value="{{ m.operation }}" class="m"></td>
<td><input form="{{ f }}" name="interval_km" value="{{ m.interval_km or '' }}" class="s" inputmode="numeric"></td>
<td><input form="{{ f }}" name="interval_months" value="{{ m.interval_months or '' }}" class="s" inputmode="numeric"></td>
<td><input form="{{ f }}" name="last_done_km" value="{{ fmt(m.last_done_km) }}" class="s" inputmode="numeric"></td>
<td><input form="{{ f }}" name="last_done_on" value="{{ m.last_done_on.strftime('%d/%m/%Y') if m.last_done_on else '' }}" class="m" placeholder="JJ/MM/AAAA"></td>
<td>{{ m.next }}</td><td><span class="chip {{ m.tag }}">{{ m.status }}</span></td>
<td><form id="{{ f }}" method="post" action="/admin/clients/{{ t.slug }}/entretiens/{{ m.id }}" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Enregistrer</button>
<button class="btn" formaction="/admin/clients/{{ t.slug }}/entretiens/{{ m.id }}/supprimer">Supprimer</button></form></td></tr>{% endfor %}</tbody></table></div>
<form method="post" action="/admin/clients/{{ t.slug }}/entretiens" class="fgrid"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Véhicule<select name="vehicle_id" required>{% for v in vehicles if v.active %}<option value="{{ v.id }}">{{ v.label }}</option>{% endfor %}</select></label>
<label>Opération<input name="operation" required value="Vidange"></label>
<label>Tous les (km)<input name="interval_km" inputmode="numeric" placeholder="5000"></label>
<label>Tous les (mois)<input name="interval_months" inputmode="numeric" placeholder="6"></label>
<label>Dernier fait à (km)<input name="last_done_km" inputmode="numeric"></label>
<label>Dernier fait le<input name="last_done_on" placeholder="JJ/MM/AAAA"></label>
<button class="btn">Ajouter</button></form></section>

<section class="panel" id="chauffeurs"><div class="panel-head"><h2>Chauffeurs</h2></div><div class="tablewrap"><table><thead><tr><th>Nom</th><th>Véhicule</th><th>Telegram</th><th>Actif</th><th></th></tr></thead><tbody>
{% for d in drivers %}{% set f = 'd-' ~ d.id %}<tr>
<td>{{ d.full_name }}</td>
<td><select form="{{ f }}" name="vehicle_id"><option value="">Aucun</option>{% for v in vehicles if v.active %}<option value="{{ v.id }}" {{ 'selected' if v.id == d.vehicle_id }}>{{ v.label }}</option>{% endfor %}</select></td>
<td>{% if d.telegram_user_id %}<span class="chip good">activé</span>{% elif d.link_code %}{% if bot %}<code>https://t.me/{{ bot }}?start={{ d.link_code }}</code>{% else %}code <code>{{ d.link_code }}</code>{% endif %}{% endif %}</td>
<td><input form="{{ f }}" type="checkbox" name="active" value="1" {{ 'checked' if d.active }}></td>
<td><form id="{{ f }}" method="post" action="/admin/clients/{{ t.slug }}/chauffeurs/{{ d.id }}" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Enregistrer</button>
<button class="btn" formaction="/admin/clients/{{ t.slug }}/chauffeurs/{{ d.id }}/lien">Nouveau lien</button></form></td></tr>{% endfor %}</tbody></table></div>
<form method="post" action="/admin/clients/{{ t.slug }}/chauffeurs" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Nom du chauffeur<input name="full_name" required></label>
<label>Véhicule<select name="vehicle_id"><option value="">Aucun</option>{% for v in vehicles if v.active %}<option value="{{ v.id }}">{{ v.label }}</option>{% endfor %}</select></label>
<button class="btn">Ajouter</button></form></section>

<section class="panel" id="acces"><div class="panel-head"><h2>Accès au tableau de bord</h2></div>
<p class="note">Saisissez le nom, l'e-mail et le rôle, puis cliquez « Inviter » : vous obtenez un message prêt à envoyer par WhatsApp. La personne y choisit son mot de passe (lien valable 7 jours) puis active ses alertes Telegram. Adresse de connexion ensuite : <code>{{ espace_url }}</code>. « Gestion » permet aussi de valider ou rejeter les reçus à vérifier.</p>
{% if invite %}<div class="callout" id="invitation"><b>Invitation de {{ invite_user.full_name }}</b>
{% if invite.expired %}<p>Ce lien a expiré : créez-en un nouveau.</p>{% else %}<pre class="note" style="white-space:pre-wrap">{{ invite.text }}</pre>
<p><a class="btn primary" href="{{ invite.whatsapp }}" target="_blank" rel="noopener">Envoyer par WhatsApp</a></p>{% endif %}</div>{% endif %}
{% if users %}<div class="tablewrap"><table><thead><tr><th>Nom</th><th>E-mail</th><th>Rôle</th><th>Dernière connexion</th><th>Actif</th><th></th></tr></thead><tbody>
{% for u in users %}{% set f = 'u-' ~ u.id %}<tr>
<td>{{ u.full_name }}</td><td>{{ u.email }}</td>
<td><select form="{{ f }}" name="role">{% for k, l in roles %}<option value="{{ k }}" {{ 'selected' if u.role == k }}>{{ l }}</option>{% endfor %}</select></td>
<td>{% if u.invite_code %}<span class="chip warning">invitation envoyée</span>{% else %}{{ u.last_login_at.strftime('%d/%m/%Y %H:%M') if u.last_login_at else 'jamais' }}{% if u.must_change_password %} <span class="chip warning">provisoire</span>{% endif %}{% endif %}</td>
<td><input form="{{ f }}" type="checkbox" name="active" value="1" {{ 'checked' if u.active }}></td>
<td><form id="{{ f }}" method="post" action="/admin/clients/{{ t.slug }}/acces/{{ u.id }}" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Enregistrer</button>
{% if u.active %}<button class="btn" formaction="/admin/clients/{{ t.slug }}/acces/{{ u.id }}/invitation" title="Première connexion ou mot de passe oublié">{{ "Voir l’invitation" if u.invite_code else "Nouveau lien d’accès" }}</button>{% endif %}</form></td></tr>{% endfor %}</tbody></table></div>{% endif %}
<form method="post" action="/admin/clients/{{ t.slug }}/acces" class="fgrid"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Nom<input name="full_name" required placeholder="Awa Koné"></label>
<label>E-mail<input name="email" type="email" required></label>
<label>Rôle<select name="role">{% for k, l in roles %}<option value="{{ k }}">{{ l }}</option>{% endfor %}</select></label>
<button class="btn primary">Inviter</button></form></section>{% endblock %}"""

ACCOUNT = """{% extends "base" %}{% block title %}Mon compte{% endblock %}{% block crumb %}Mon compte{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Mon compte</h1><p>{{ admin }} · Administrateur FALCON</p></div></div>
<section class="panel narrow"><div class="panel-head"><h2>Changer de mot de passe</h2></div>
<form method="post" action="/admin/compte" class="stack"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Mot de passe actuel<input name="current" type="password" autocomplete="current-password" required></label>
<label>Nouveau mot de passe (12 caractères au moins)<input name="new" type="password" autocomplete="new-password" minlength="12" required></label>
<button class="big">Changer</button></form></section>{% endblock %}"""

ENVIRONMENT = Environment(loader=DictLoader({"base": BASE, "login": LOGIN, "home": HOME, "client": CLIENT,
                                             "account": ACCOUNT, "conso": admin_conso.CONSO,
                                             "erreurs": admin_erreurs.ERREURS}),
                          autoescape=select_autoescape(default=True, default_for_string=True))
ACCESS_ROLES = [("lecture", "Consultation"), ("gestion", "Gestion")]
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
CONTROLS = [("km", "par km"), ("km_heure", "km + ralenti"), ("heure", "par heure (engin)")]
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{1,28}[a-z0-9]")


def _fmt(x) -> str:
    if x is None:
        return ""
    return f"{float(x):g}"


def _ids(raw: str) -> list[int]:
    return [int(x) for x in re.split(r"[,;\s]+", raw or "") if x.lstrip("-").isdigit()]


def _num(raw: str | None, kind=float):
    raw = (raw or "").replace(" ", "").replace(",", ".")
    if raw == "":
        return None
    value = kind(float(raw))
    if value < 0:
        raise ValueError(raw)
    return value


def _date(raw: str | None) -> date | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", raw)
    if m:
        return date(int(m[3]), int(m[2]), int(m[1]))
    return date.fromisoformat(raw)  # ValueError si illisible


def _plan_values(form) -> dict:
    """Champs d'un plan d'entretien ; ValueError si incomplet ou invalide."""
    values = {
        "operation": str(form.get("operation", "")).strip(),
        "interval_km": _num(str(form.get("interval_km", "")), int),
        "interval_months": _num(str(form.get("interval_months", "")), int),
        "last_done_km": _num(str(form.get("last_done_km", ""))),
        "last_done_on": _date(str(form.get("last_done_on", ""))),
    }
    if not values["operation"] or not (values["interval_km"] or values["interval_months"]):
        raise ValueError("entretien incomplet")
    for key in ("interval_km", "interval_months"):
        if values[key] == 0:
            raise ValueError(key)
    return values


def _plan_row(m: dict, today: date, rules) -> dict:
    due = maintenance_due(interval_km=m["interval_km"], interval_months=m["interval_months"],
                          last_done_km=float(m["last_done_km"]) if m["last_done_km"] is not None else None,
                          last_done_on=m["last_done_on"],
                          current_km=float(m["odometer_km"]) if m["odometer_km"] is not None else None,
                          today=today, rules=rules)
    return {**m, "next": maintenance_next_text(due) or "—", "status": due.status.value,
            "tag": {"OK": "good", "À PLANIFIER": "warning", "EN RETARD": "critical"}.get(due.status.value, "muted")}


def build_router(deps: AdminDeps) -> APIRouter:
    r = APIRouter(prefix="/admin")
    st = deps.store

    # -- session -------------------------------------------------------------------------------------

    def fingerprint(admin: dict) -> str:
        # Change avec le mot de passe : une session ouverte avant un changement de mot de passe
        # (ou un cookie copié) cesse d'être valable.
        return hmac.new(deps.vault.csrf("session").encode(), admin["password_hash"].encode(),
                        hashlib.sha256).hexdigest()[:24]

    def new_session(admin: dict) -> str:
        return deps.vault.sign({"aid": str(admin["id"]), "email": admin["email"], "pv": fingerprint(admin)},
                               SESSION_TTL_S)

    def set_session(resp, admin: dict) -> None:
        resp.set_cookie(COOKIE, new_session(admin), max_age=SESSION_TTL_S, httponly=True,
                        secure=deps.secure_cookie, samesite="strict", path="/admin")

    def require(request: Request) -> dict:
        token = request.cookies.get(COOKIE)
        data = deps.vault.unsign(token)
        admin = st.find_admin(data["email"]) if data and data.get("email") else None
        if admin is None or str(admin["id"]) != data.get("aid") or not hmac.compare_digest(
                fingerprint(admin), str(data.get("pv", ""))):
            raise HTTPException(status_code=303, headers={"Location": "/admin/login"})
        return {**data, "token": token}

    def failure_state(key) -> tuple[int, float]:
        now = time.time()
        if len(deps.failures) > MAX_TRACKED_FAILURES:
            for k, (_, since) in list(deps.failures.items()):
                if now - since >= LOCK_S:
                    deps.failures.pop(k, None)
            while len(deps.failures) > MAX_TRACKED_FAILURES:
                deps.failures.pop(next(iter(deps.failures)))
        count, since = deps.failures.get(key, (0, now))
        if now - since >= LOCK_S:  # fenêtre écoulée : on repart de zéro, à partir de maintenant
            deps.failures.pop(key, None)
            return 0, now
        return count, since

    def check_csrf(s: dict, token: str) -> None:
        if not secrets.compare_digest(deps.vault.csrf(s["token"]), token or ""):
            raise HTTPException(status_code=403, detail="Formulaire expiré : rechargez la page.")

    def page(name: str, request: Request, s: dict | None, **ctx) -> HTMLResponse:
        ok = MESSAGES.get(request.query_params.get("ok", ""))
        err = ERRORS.get(request.query_params.get("err", ""))
        html = ENVIRONMENT.get_template(name).render(
            admin=s and s["email"], csrf=s and deps.vault.csrf(s["token"]), ok=ok, err=err, fmt=_fmt,
            ui_css=ui.LIGHT_CSS, icon=ui.icon, initials=ui.initials, nav=name, **ctx)
        return HTMLResponse(html, headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY",
                                           "Referrer-Policy": "no-referrer"})

    def back(slug: str, *, ok: str | None = None, err: str | None = None, anchor: str = "") -> RedirectResponse:
        q = f"?ok={ok}" if ok else (f"?err={err}" if err else "")
        return RedirectResponse(f"/admin/clients/{slug}{q}{anchor}", status_code=303)

    def tenant_or_404(slug: str):
        row = st.tenant_row(slug)
        if row is None:
            raise HTTPException(status_code=404)
        return st._tenant(row), row

    # -- connexion ----------------------------------------------------------------------------------

    @r.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        return page("login", request, None, login_csrf=deps.vault.sign({"login": 1}, 3600))

    @r.post("/login")
    def login(request: Request, email: str = Form(...), password: str = Form(...), csrf: str = Form("")):
        if not (deps.vault.unsign(csrf) or {}).get("login"):
            return RedirectResponse("/admin/login?err=formulaire", status_code=303)
        key = (request.client.host if request.client else "?", email.strip().lower())
        count, since = failure_state(key)
        if count >= MAX_FAILURES:
            return RedirectResponse("/admin/login?err=champ", status_code=303)
        admin = st.find_admin(email)
        if not admin or not check_password(password, admin["password_hash"]):
            deps.failures[key] = (count + 1, since)
            log.warning("Échec de connexion à l'espace admin pour %s", key[1])
            return RedirectResponse("/admin/login?err=champ", status_code=303)
        deps.failures.pop(key, None)
        st.touch_login(admin["id"])
        resp = RedirectResponse("/admin", status_code=303)
        set_session(resp, admin)
        return resp

    @r.post("/logout")
    def logout(request: Request, csrf: str = Form("")):
        s = require(request)
        check_csrf(s, csrf)
        resp = RedirectResponse("/admin/login", status_code=303)
        resp.delete_cookie(COOKIE, path="/admin")
        return resp

    @r.get("/compte", response_class=HTMLResponse)
    def account(request: Request):
        return page("account", request, require(request))

    @r.post("/compte")
    def change_password(request: Request, csrf: str = Form(""), current: str = Form(...), new: str = Form(...)):
        s = require(request)
        check_csrf(s, csrf)
        admin = st.find_admin(s["email"])
        if not admin or not check_password(current, admin["password_hash"]) or len(new) < 12:
            return RedirectResponse("/admin/compte?err=mot_de_passe", status_code=303)
        new_hash = hash_password(new)
        st.set_password(admin["id"], new_hash)
        # Les autres sessions sont invalidées ; celle-ci reçoit un cookie à jour.
        resp = RedirectResponse("/admin/compte?ok=mot_de_passe", status_code=303)
        set_session(resp, {**admin, "password_hash": new_hash})
        return resp

    # -- clients -------------------------------------------------------------------------------------

    @r.get("", response_class=HTMLResponse)
    def home(request: Request):
        s = require(request)
        clients = st.overview()
        for o in clients:
            o.env_bot = bool(ENV["telegram_bot_token"](o.tenant.slug))
            o.env_wialon = bool(ENV["wialon_token"](o.tenant.slug))
            o.summary = None
            if o.active:
                try:
                    o.summary = client_summary(st, o.tenant, datetime.now(o.tenant.tz).date())
                except Exception:
                    log.exception("Synthèse du client %s impossible", o.tenant.slug)
        return page("home", request, s, clients=clients)

    def open_espace(request: Request, slug: str):
        s = require(request)
        t, row = tenant_or_404(slug)
        if not row["active"]:
            raise HTTPException(status_code=404)
        admin = st.find_admin(s["email"])
        name, cookie = admin_session(deps.vault, admin, t)
        resp = RedirectResponse(f"/espace/{slug}", status_code=303)
        resp.set_cookie(name, secure=deps.secure_cookie, **cookie)
        st.audit(t.id, f"admin:{s['email']}", "ouverture_espace", "tenant", t.id, None)
        return resp

    @r.get("/clients/{slug}/espace")
    def open_client_espace(request: Request, slug: str):
        """Compte FALCON unique : ouvre le tableau de bord du client (droits Gestion)."""
        return open_espace(request, slug)

    @r.get("/espace")
    def switch_client(request: Request, client: str = ""):
        return open_espace(request, client.strip().lower())

    @r.post("/clients")
    def create_client(request: Request, csrf: str = Form(""), slug: str = Form(...), name: str = Form(...)):
        s = require(request)
        check_csrf(s, csrf)
        slug = slug.strip().lower()
        if not SLUG.fullmatch(slug) or not name.strip():
            return RedirectResponse("/admin?err=slug", status_code=303)
        if st.tenant_row(slug):
            return RedirectResponse("/admin?err=slug_pris", status_code=303)
        try:
            t = st.create_tenant(slug, name.strip())
        except Exception as e:  # création simultanée du même identifiant
            if type(e).__name__ != "UniqueViolation":
                raise
            return RedirectResponse("/admin?err=slug_pris", status_code=303)
        st.audit(t.id, f"admin:{s['email']}", "client_cree", "tenant", t.id, None)
        return back(slug, ok="client_cree")

    @r.get("/clients/{slug}", response_class=HTMLResponse)
    def client(request: Request, slug: str, invite: str = ""):
        s = require(request)
        t, row = tenant_or_404(slug)
        month = f"{datetime.now(t.tz):%Y-%m}"
        users = st.users(t.id)
        invite_user = next((u for u in users if str(u["id"]) == invite), None)
        prices = (t.settings.get("fuel_prices") or {})
        prices = prices.get(month, {}) if isinstance(prices.get(month), dict) else prices
        rules = t.rules
        kinds = {k for k in ("telegram_bot_token", "wialon_token") if st.get_secret(t.id, k)}
        return page("client", request, s, t=t, bot=row["telegram_bot_username"], month=month,
                    has_bot="telegram_bot_token" in kinds, has_wialon="wialon_token" in kinds,
                    env_bot=bool(ENV["telegram_bot_token"](slug)), env_wialon=bool(ENV["wialon_token"](slug)),
                    referents=", ".join(map(str, t.referent_chat_ids)),
                    direction=", ".join(map(str, t.direction_chat_ids)),
                    price_super=_fmt(prices.get("super")), price_gasoil=_fmt(prices.get("gasoil")),
                    doc_days=", ".join(map(str, rules.document_alert_days)),
                    fuel_gap=_fmt(round(rules.fuel_gap_ratio * 100, 1)),
                    model_gap=_fmt(round(rules.model_gap_ratio * 100, 1)),
                    opt_gauge_photos=rules.fuel_gauge_photos_required, opt_monthly_review=rules.monthly_consumption_review,
                    opt_fuel_recap=rules.daily_fuel_recap,
                    price_tol=_fmt(round(rules.fuel_price_tolerance_ratio * 100, 1)),
                    advance_days=rules.advance_justify_days, controls=CONTROLS,
                    ai_quota=t.settings.get("ai_quota_readings"),
                    quota_hint=admin_conso.DEFAULT_READINGS * max(1, sum(1 for v in st.vehicle_rows(t.id) if v["active"])),
                    vehicles=st.vehicle_rows(t.id), drivers=st.driver_rows(t.id),
                    plans=[_plan_row(m, datetime.now(t.tz).date(), rules) for m in st.maintenance_rows(t.id)],
                    users=users, roles=ACCESS_ROLES, invite_user=invite_user,
                    invite=invite_view(invite_user, t, deps.public_url) if invite_user else None,
                    espace_url=f"{(deps.public_url or '').rstrip('/')}/espace/{slug}")

    @r.post("/clients/{slug}/parametres")
    def save_settings(request: Request, slug: str, csrf: str = Form(""), name: str = Form(...),
                      timezone: str = Form(...), referents: str = Form(""), direction: str = Form(""),
                      price_super: str = Form(""), price_gasoil: str = Form(""),
                      document_alert_days: str = Form(""), fuel_gap: str = Form(""),
                      price_tolerance: str = Form(""), advance_days: str = Form(""), ai_quota: str = Form(""),
                      opt_gauge_photos: str = Form(""), opt_monthly_review: str = Form(""), model_gap: str = Form(""),
                      opt_fuel_recap: str = Form(""),
                      vehicle_manager: str = Form(""), fuel_networks: str = Form("")):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        if timezone.strip() not in available_timezones():
            return back(slug, err="fuseau")
        settings = json.loads(json.dumps(t.settings))
        settings["referent_telegram_chat_ids"] = _ids(referents)
        settings["direction_telegram_chat_ids"] = _ids(direction)
        if vehicle_manager.strip():
            settings["vehicle_manager"] = vehicle_manager.strip()[:60]
        else:
            settings.pop("vehicle_manager", None)
        nets = stations.networks({"fuel_networks": fuel_networks[:300]})
        if nets:
            settings["fuel_networks"] = nets
        else:
            settings.pop("fuel_networks", None)
        try:
            month = f"{datetime.now(t.tz):%Y-%m}"
            prices = settings.get("fuel_prices") if isinstance(settings.get("fuel_prices"), dict) else {}
            if prices and not any(re.fullmatch(r"\d{4}-\d{2}", k) for k in prices):
                prices = {}  # ancien barème unique : remplacé par un barème mensuel
            current = {k: v for k, v in (("super", _num(price_super, int)), ("gasoil", _num(price_gasoil, int)))
                       if v}
            prices[month] = current
            settings["fuel_prices"] = prices
            rules = dict(settings.get("rules") or {})
            days = sorted({int(d) for d in re.findall(r"\d+", document_alert_days)}, reverse=True)
            # Un champ vidé retire le réglage du client : la valeur par défaut s'applique de nouveau.
            if days:
                rules["document_alert_days"] = days
            else:
                rules.pop("document_alert_days", None)
            # Options anti-fraude : enregistrées seulement quand elles sont activées (désactivées par défaut).
            for key, on in (("fuel_gauge_photos_required", opt_gauge_photos), ("monthly_consumption_review",
                                                                               opt_monthly_review)):
                if on == "1":
                    rules[key] = True
                else:
                    rules.pop(key, None)
            if opt_fuel_recap == "1":   # activé par défaut : seule la désactivation est enregistrée
                rules.pop("daily_fuel_recap", None)
            else:
                rules["daily_fuel_recap"] = False
            for key, raw in (("fuel_gap_ratio", fuel_gap), ("fuel_price_tolerance_ratio", price_tolerance),
                             ("model_gap_ratio", model_gap)):
                v = _num(raw)
                if v is not None:
                    rules[key] = v / 100
                else:
                    rules.pop(key, None)
            v = _num(advance_days, int)
            if v:
                rules["advance_justify_days"] = v
            else:
                rules.pop("advance_justify_days", None)
            settings["rules"] = rules
            quota = _num(ai_quota, int)
            if quota:
                settings["ai_quota_readings"] = quota
            else:
                settings.pop("ai_quota_readings", None)
        except ValueError:
            return back(slug, err="champ")
        st.update_tenant(t.id, name=name.strip() or t.name, timezone=timezone.strip(), settings=settings)
        st.audit(t.id, f"admin:{s['email']}", "parametres", "tenant", t.id, None)
        return back(slug, ok="parametres")

    # -- jetons ------------------------------------------------------------------------------------------

    @r.post("/clients/{slug}/telegram")
    def save_telegram(request: Request, slug: str, csrf: str = Form(""), token: str = Form(...)):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        if ENV["telegram_bot_token"](slug) or ENV["telegram_webhook_secret"](slug):
            return back(slug, err="telegram_env")
        token = token.strip()
        try:
            client = deps.telegram_factory(token)
            me = client.get_me()
        except Exception:
            return back(slug, err="telegram")
        username = me.get("username")
        if st.bot_owner(username, exclude=t.id):
            return back(slug, err="telegram_pris")
        webhook_secret = secrets.token_urlsafe(32)
        if deps.public_url:
            # Le webhook est branché avant l'enregistrement : en cas d'échec, rien n'est modifié.
            try:
                client.set_webhook(f"{deps.public_url.rstrip('/')}/telegram/{slug}/webhook", webhook_secret)
            except Exception as e:
                # Jamais l'exception complète : l'URL d'appel de Telegram contient le jeton.
                log.warning("Webhook Telegram non enregistré pour %s (%s)", slug, type(e).__name__)
                return back(slug, err="webhook")
        st.save_bot(t.id, username, deps.vault.encrypt(token), deps.vault.encrypt(webhook_secret))
        st.audit(t.id, f"admin:{s['email']}", "jeton_telegram", "tenant", t.id, {"bot": username})
        return back(slug, ok="telegram_webhook" if deps.public_url else "telegram")

    @r.post("/clients/{slug}/wialon")
    def save_wialon(request: Request, slug: str, csrf: str = Form(""), token: str = Form(...)):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        if not token.strip():
            return back(slug, err="champ")
        st.set_secret(t.id, "wialon_token", deps.vault.encrypt(token.strip()))
        st.audit(t.id, f"admin:{s['email']}", "jeton_wialon", "tenant", t.id, None)
        return back(slug, ok="wialon")

    @r.post("/clients/{slug}/wialon/import")
    def import_wialon(request: Request, slug: str, csrf: str = Form(""), group: str = Form(...)):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        token = deps.runtime.secret(t, "wialon_token")
        if not token:
            return back(slug, err="wialon_absent")
        try:
            factory = deps.wialon_factory
            if factory is None:
                from . import config
                from .wialon import WialonClient
                factory = lambda tok: WialonClient(tok, config.wialon_host())  # noqa: E731
            units = factory(token).group_units(group.strip())
        except Exception as e:
            log.warning("Import Wialon impossible pour %s (%s: %s)", slug, type(e).__name__,
                        e if type(e).__name__ == "WialonError" else "détail masqué")
            return back(slug, err="wialon")
        added = sum(st.import_vehicle(t.id, name, uid) for uid, name in units)
        st.audit(t.id, f"admin:{s['email']}", "import_wialon", "tenant", t.id,
                 {"groupe": group, "unites": len(units), "ajoutes": added})
        return back(slug, ok="import", anchor="#vehicules")

    # -- véhicules -----------------------------------------------------------------------------------------

    @r.post("/clients/{slug}/vehicules")
    def add_vehicle(request: Request, slug: str, csrf: str = Form(""), label: str = Form(...)):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        if not label.strip():
            return back(slug, err="champ")
        try:
            st.add_vehicle(t.id, label.strip())
        except Exception:
            return back(slug, err="champ")
        return back(slug, ok="vehicule", anchor="#vehicules")

    @r.post("/clients/{slug}/vehicules/{vehicle_id}")
    async def update_vehicle(request: Request, slug: str, vehicle_id: UUID):
        s = require(request)
        form = await request.form()
        check_csrf(s, form.get("csrf", ""))
        t, _ = tenant_or_404(slug)
        values: dict = {"active": form.get("active") == "1"}
        try:
            for key, kind in VEHICLE_FIELDS.items():
                if key not in form or kind is bool:
                    continue
                raw = str(form[key]).strip()
                if kind is str:
                    values[key] = raw or None
                else:
                    values[key] = _num(raw, kind)
            if values.get("fuel_control") not in (None, "km", "km_heure", "heure"):
                raise ValueError("contrôle")
            if values.get("fuel_type") not in (None, "super", "gasoil"):
                raise ValueError("carburant")
            if not values.get("label"):
                values.pop("label", None)
            if values.get("fuel_control") is None:
                values.pop("fuel_control", None)
        except ValueError:
            return back(slug, err="champ", anchor="#vehicules")
        try:
            st.update_vehicle(t.id, vehicle_id, values)
        except Exception:
            log.exception("Véhicule non enregistré (%s)", slug)
            return back(slug, err="champ", anchor="#vehicules")
        return back(slug, ok="vehicule", anchor="#vehicules")

    # -- entretiens -------------------------------------------------------------------------------------

    @r.post("/clients/{slug}/entretiens")
    async def add_maintenance(request: Request, slug: str):
        s = require(request)
        form = await request.form()
        check_csrf(s, form.get("csrf", ""))
        t, _ = tenant_or_404(slug)
        vehicle = _vehicle(str(form.get("vehicle_id", "")))
        try:
            values = _plan_values(form)
        except ValueError:
            return back(slug, err="entretien", anchor="#entretiens")
        if vehicle is None:
            return back(slug, err="entretien", anchor="#entretiens")
        try:
            st.add_maintenance(t.id, vehicle, values)
        except Exception:
            log.exception("Entretien non enregistré (%s)", slug)
            return back(slug, err="entretien", anchor="#entretiens")
        return back(slug, ok="entretien", anchor="#entretiens")

    @r.post("/clients/{slug}/entretiens/{plan_id}")
    async def update_maintenance(request: Request, slug: str, plan_id: UUID):
        s = require(request)
        form = await request.form()
        check_csrf(s, form.get("csrf", ""))
        t, _ = tenant_or_404(slug)
        try:
            values = _plan_values(form)
        except ValueError:
            return back(slug, err="entretien", anchor="#entretiens")
        st.update_maintenance(t.id, plan_id, values)
        return back(slug, ok="entretien", anchor="#entretiens")

    @r.post("/clients/{slug}/entretiens/{plan_id}/supprimer")
    def delete_maintenance(request: Request, slug: str, plan_id: UUID, csrf: str = Form("")):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        st.delete_maintenance(t.id, plan_id)
        return back(slug, ok="entretien_supprime", anchor="#entretiens")

    # -- chauffeurs ---------------------------------------------------------------------------------------

    def _vehicle(raw: str) -> UUID | None:
        try:
            return UUID(raw) if raw else None
        except ValueError:
            return None

    @r.post("/clients/{slug}/chauffeurs")
    def add_driver(request: Request, slug: str, csrf: str = Form(""), full_name: str = Form(...),
                   vehicle_id: str = Form("")):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        if not full_name.strip():
            return back(slug, err="champ")
        if st.active_driver_named(t.id, full_name.strip()):  # double envoi du formulaire, homonyme
            return back(slug, err="chauffeur_existe", anchor="#chauffeurs")
        st.add_driver(t.id, full_name.strip(), _vehicle(vehicle_id))
        return back(slug, ok="chauffeur", anchor="#chauffeurs")

    @r.post("/clients/{slug}/chauffeurs/{driver_id}")
    def update_driver(request: Request, slug: str, driver_id: UUID, csrf: str = Form(""),
                      vehicle_id: str = Form(""), active: str = Form("")):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        st.update_driver(t.id, driver_id, vehicle_id=_vehicle(vehicle_id), active=active == "1")
        return back(slug, ok="chauffeur", anchor="#chauffeurs")

    @r.post("/clients/{slug}/chauffeurs/{driver_id}/lien")
    def new_link(request: Request, slug: str, driver_id: UUID, csrf: str = Form("")):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        if not st.new_driver_code(t.id, driver_id):
            return back(slug, err="chauffeur_inactif", anchor="#chauffeurs")
        st.audit(t.id, f"admin:{s['email']}", "nouveau_lien", "driver", driver_id, None)
        return back(slug, ok="lien", anchor="#chauffeurs")

    # -- accès au tableau de bord du client -------------------------------------------------------------

    @r.post("/clients/{slug}/acces")
    def add_access(request: Request, slug: str, csrf: str = Form(""), full_name: str = Form(""),
                   email: str = Form(""), role: str = Form("lecture")):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        email = email.strip().lower()
        if not full_name.strip() or not EMAIL.fullmatch(email) or role not in dict(ACCESS_ROLES):
            return back(slug, err="acces", anchor="#acces")
        new_id = st.invite_user(t.id, email=email, full_name=full_name.strip(), role=role,
                                unusable_hash=unusable_password_hash())
        if new_id is None:
            return back(slug, err="acces_existe", anchor="#acces")
        st.audit(t.id, f"admin:{s['email']}", "acces_cree", "client_user", new_id, {"email": email, "role": role})
        return RedirectResponse(f"/admin/clients/{slug}?ok=acces&invite={new_id}#invitation", status_code=303)

    @r.post("/clients/{slug}/acces/{user_id}/invitation")
    def access_invite(request: Request, slug: str, user_id: UUID, csrf: str = Form("")):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        target = st.get_user(t.id, user_id)
        if target is None:
            return back(slug, err="acces", anchor="#acces")
        ok = "invitation_en_cours"
        if not (target.get("invite_code") and invite_view(target, t, deps.public_url).get("expired") is False):
            st.new_invite(t.id, user_id)
            st.audit(t.id, f"admin:{s['email']}", "invitation", "client_user", user_id, None)
            ok = "invitation"
        return RedirectResponse(f"/admin/clients/{slug}?ok={ok}&invite={user_id}#invitation", status_code=303)

    @r.post("/clients/{slug}/acces/{user_id}")
    def update_access(request: Request, slug: str, user_id: UUID, csrf: str = Form(""),
                      role: str = Form("lecture"), active: str = Form(""), password: str = Form("")):
        s = require(request)
        check_csrf(s, csrf)
        t, _ = tenant_or_404(slug)
        if role not in dict(ACCESS_ROLES) or (password and len(password) < CLIENT_MIN_PASSWORD):
            return back(slug, err="acces", anchor="#acces")
        st.update_user(t.id, user_id, role=role, active=active == "1")
        if password:
            # Mot de passe provisoire : à changer à la prochaine connexion ; les sessions ouvertes sont fermées.
            st.set_user_password(t.id, user_id, hash_password(password), provisional=True)
        st.audit(t.id, f"admin:{s['email']}", "acces_modifie", "client_user", user_id,
                 {"role": role, "actif": active == "1", "mot_de_passe": bool(password)})
        return back(slug, ok="acces_modifie", anchor="#acces")

    admin_conso.add_routes(r, SimpleNamespace(store=st, require=require, check_csrf=check_csrf, page=page))
    admin_erreurs.add_routes(r, SimpleNamespace(store=st, require=require, page=page, check_csrf=check_csrf,
                                                runtime=deps.runtime, public_url=deps.public_url,
                                                telegram_factory=deps.telegram_factory))
    return r
