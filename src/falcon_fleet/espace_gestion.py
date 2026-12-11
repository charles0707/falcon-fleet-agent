"""Espace client, page « Gestion » : le client tient lui-même son parc, sans passer par FALCON ni par
des commandes Telegram (rôle Gestion uniquement).

Documents, entretiens, chauffeurs et liens d'activation, véhicules, avances, incidents, accès de son
équipe et alertes Telegram par simple lien. Chaque écriture se fait sous la Row Level Security du
client et est inscrite au journal d'audit.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from .dashboard import INCIDENT_LABELS
from .deadlines import DOC_LABELS, document_status
from .maintenance import maintenance_due, maintenance_next_text
from .invitations import CLIENT_MIN_PASSWORD, invite_view, unusable_password_hash
from .vault import hash_password

log = logging.getLogger("falcon_fleet")

DOC_TYPES = list(DOC_LABELS.items())
METHODS = [("especes", "Espèces"), ("mobile_money", "Mobile Money"), ("autre", "Autre")]
METHOD_TEXT = {"especes": "en espèces", "mobile_money": "par Mobile Money", "autre": ""}
EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
MIN_PASSWORD = CLIENT_MIN_PASSWORD

MESSAGES = {
    "document": "Document enregistré : les alertes repartent sur la nouvelle échéance.",
    "entretien_fait": "Entretien noté comme fait : le prochain est recalculé.",
    "entretien": "Entretien ajouté.",
    "chauffeur": "Chauffeur ajouté : envoyez-lui son lien d'activation (bouton « Copier » ou par SMS/WhatsApp).",
    "chauffeur_modifie": "Chauffeur mis à jour.",
    "chauffeur_supprime": "Chauffeur supprimé.",
    "lien": "Nouveau lien d'activation créé : l'ancien téléphone est détaché.",
    "vehicule": "Véhicule mis à jour.",
    "avance": "Avance enregistrée.",
    "avance_prevenu": "Avance enregistrée : le chauffeur doit confirmer la réception sur Telegram.",
    "incident": "Incident clos.",
    "acces": "Accès créé : envoyez-lui le lien d'invitation ci-dessous (WhatsApp ou e-mail).",
    "invitation_en_cours": "Invitation en cours : renvoyez ce message à la personne.",
    "invitation": "Nouveau lien d'invitation créé : l'ancien ne marche plus. Envoyez-le à la personne.",
    "acces_modifie": "Accès mis à jour.",
    "acces_supprime": "Accès supprimé.",
    "telegram": "Lien créé : ouvrez-le sur le téléphone qui doit recevoir les alertes.",
    "telegram_arret": "Vous ne recevez plus les alertes sur Telegram.",
}
ERRORS = {
    "champ": "Valeur invalide ou manquante dans le formulaire.",
    "date": "Date invalide.",
    "entretien": "Indiquez l'opération et au moins un intervalle (km ou mois).",
    "chauffeur_existe": "Un chauffeur actif porte déjà ce nom.",
    "chauffeur_inactif": "Réactivez d'abord ce chauffeur.",
    "chauffeur_donnees": "Ce chauffeur a déjà des données (reçus, messages, avances…) : désactivez-le plutôt.",
    "acces": "Accès incomplet : nom et e-mail valide.",
    "acces_existe": "Un accès existe déjà pour cet e-mail.",
    "soi_meme": "Vous ne pouvez pas retirer votre propre rôle Gestion ni désactiver votre propre accès.",
    "bot": "Le bot Telegram de votre flotte n'est pas encore configuré : contactez FALCON.",
}

SECTIONS = {
    "synthese": ("Gestion de la flotte", "documents, entretiens, chauffeurs, avances et accès : l'état en un coup d'œil"),
    "documents": ("Documents des véhicules", "assurance, visite technique, vignette… le nouveau remplace l'ancien"),
    "entretiens": ("Entretiens", "prochaine échéance au premier atteint : kilomètres ou date"),
    "chauffeurs": ("Chauffeurs", "véhicule attribué et activation de l'assistant Telegram"),
    "avances": ("Avances carburant", "le chauffeur confirme sur Telegram, ses reçus justifient l'avance"),
    "incidents": ("Incidents", "pannes, accidents et amendes signalés par les chauffeurs"),
    "vehicules": ("Véhicules", "données utilisées par les contrôles du carburant"),
    "equipe": ("Équipe et alertes", "accès au tableau de bord et alertes Telegram"),
}

GESTION = """{% extends "base" %}{% block title %}Gestion{% endblock %}{% block crumb %}Gestion de la flotte{% endblock %}{% block body %}
<div class="pagehead"><div><h1>{{ sections[section][0] }}</h1><p>{{ sections[section][1] }}</p></div>
{% if section != 'synthese' %}<div class="months"><a class="btn" href="{{ base }}/gestion">‹ Synthèse de la gestion</a></div>{% endif %}</div>
{% set d_crit = documents|selectattr('level', 'equalto', 'critical')|list|length %}{% set d_warn = documents|selectattr('level', 'in', ['warning', 'info'])|list|length %}
{% set p_crit = plans|selectattr('level', 'equalto', 'critical')|list|length %}{% set p_warn = plans|selectattr('level', 'equalto', 'warning')|list|length %}
{% set active_drivers = drivers|selectattr('active')|list|length %}{% set to_link = drivers|selectattr('active')|rejectattr('telegram_user_id')|list|length %}
{% set active_vehicles = vehicles|selectattr('active')|list|length %}{% set no_ref = vehicles|selectattr('active')|rejectattr('fuel_reference_l_100km')|list|length %}
{% set alerted = users|selectattr('telegram_chat_id')|list|length %}
{% if section == 'synthese' %}
<div class="kpis compact">
<a class="kpi {{ 'critical' if d_crit else ('warning' if d_warn else 'good') }}" href="{{ base }}/gestion/documents"><span class="label">Documents à renouveler</span><span class="value">{{ d_crit + d_warn }}</span><span class="sub">{{ d_crit }} urgent{{ 's' if d_crit > 1 }} · {{ documents|length }} suivi{{ 's' if documents|length > 1 }}</span></a>
<a class="kpi {{ 'critical' if p_crit else ('warning' if p_warn else 'good') }}" href="{{ base }}/gestion/entretiens"><span class="label">Entretiens à faire</span><span class="value">{{ p_crit + p_warn }}</span><span class="sub">{{ p_crit }} en retard · {{ plans|length }} plan{{ 's' if plans|length > 1 }}</span></a>
<a class="kpi {{ 'warning' if to_link else 'good' }}" href="{{ base }}/gestion/chauffeurs"><span class="label">Chauffeurs à activer</span><span class="value">{{ to_link }}</span><span class="sub">sur {{ active_drivers }} actifs · lien Telegram</span></a>
<a class="kpi {{ 'critical' if incidents else 'good' }}" href="{{ base }}/gestion/incidents"><span class="label">Incidents ouverts</span><span class="value">{{ incidents|length }}</span><span class="sub">pannes, accidents, amendes</span></a>
</div>
<section class="panel"><div class="panel-head"><h2>Rubriques de gestion</h2><span>tout ce que vous tenez vous-même, sans passer par FALCON</span></div>
<div class="hub">
<a class="hubcard" href="{{ base }}/gestion/documents">{{ icon('doc') }}<span><b>Documents</b><small>Assurance, visite technique, vignette : saisie des nouvelles échéances.</small></span><em class="{{ 'critical' if d_crit else ('warning' if d_warn else 'good') }}">{{ d_crit + d_warn }} à renouveler</em></a>
<a class="hubcard" href="{{ base }}/gestion/entretiens">{{ icon('wrench') }}<span><b>Entretiens</b><small>Vidanges et révisions : noter un entretien fait, ajouter un suivi.</small></span><em class="{{ 'critical' if p_crit else ('warning' if p_warn else 'good') }}">{{ p_crit + p_warn }} à faire</em></a>
<a class="hubcard" href="{{ base }}/gestion/chauffeurs">{{ icon('driver') }}<span><b>Chauffeurs</b><small>Ajout, véhicule attribué, lien d'activation de l'assistant.</small></span><em class="{{ 'warning' if to_link else 'good' }}">{{ active_drivers }} actifs{% if to_link %} · {{ to_link }} à activer{% endif %}</em></a>
<a class="hubcard" href="{{ base }}/gestion/avances">{{ icon('cash') }}<span><b>Avances carburant</b><small>Remise d'argent au chauffeur, confirmée sur Telegram.</small></span><em class="muted">nouvelle avance</em></a>
<a class="hubcard" href="{{ base }}/gestion/garage">{{ icon('garage') }}<span><b>Garage</b><small>Véhicules immobilisés : entrée, motif, sortie prévue.</small></span><em class="good">entrées et sorties</em></a>
<a class="hubcard" href="{{ base }}/gestion/incidents">{{ icon('alert') }}<span><b>Incidents</b><small>Pannes, accidents, amendes signalés par les chauffeurs.</small></span><em class="{{ 'critical' if incidents else 'good' }}">{{ incidents|length }} ouvert{{ 's' if incidents|length > 1 }}</em></a>
<a class="hubcard" href="{{ base }}/gestion/vehicules">{{ icon('fleet') }}<span><b>Véhicules</b><small>Immatriculation, carburant, réservoir et consommation de référence.</small></span><em class="{{ 'warning' if no_ref else 'good' }}">{{ active_vehicles }} véhicule{{ 's' if active_vehicles > 1 }}{% if no_ref %} · {{ no_ref }} sans référence{% endif %}</em></a>
<a class="hubcard" href="{{ base }}/gestion/equipe">{{ icon('team') }}<span><b>Équipe et alertes</b><small>Accès au tableau de bord et alertes Telegram de votre équipe.</small></span><em class="good">{{ users|length }} accès · {{ alerted }} sur Telegram</em></a>
</div></section>
{% endif %}
{% if section == 'documents' %}<section class="panel" id="documents"><div class="panel-head"><h2>Documents des véhicules</h2><span>assurance, visite technique, vignette…</span></div>
<form method="post" action="{{ base }}/gestion/documents" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Véhicule<select name="vehicle_id" required>{% for v in vehicles if v.active %}<option value="{{ v.id }}" {{ 'selected' if v.id|string == pre_vehicle }}>{{ v.label }}</option>{% endfor %}</select></label>
<label>Document<select name="doc_type">{% for k, l in doc_types %}<option value="{{ k }}" {{ 'selected' if k == pre_type }}>{{ l|capitalize }}</option>{% endfor %}</select></label>
<label>Valable jusqu'au<input name="expires_on" type="date" required></label>
<label>Numéro (facultatif)<input name="number"></label>
<button class="btn primary">Enregistrer</button></form>
<p class="note">Le nouveau document remplace le précédent du même type. Les chauffeurs peuvent aussi envoyer la photo à l'assistant, qui lit la date.</p>
{% if documents %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Document</th><th>Échéance</th><th>Statut</th></tr></thead><tbody>
{% for d in documents %}<tr><td>{{ d.vehicle_label }}</td><td>{{ d.label }}</td><td>{{ d.expires_on.strftime('%d/%m/%Y') if d.expires_on else '—' }}</td><td><span class="chip {{ d.level }}">{{ d.status }}</span></td></tr>{% endfor %}</tbody></table></div>{% endif %}</section>{% endif %}

{% if section == 'entretiens' %}<section class="panel" id="entretiens"><div class="panel-head"><h2>Entretiens</h2><span>prochaine échéance au premier atteint : km ou date</span></div>
{% if plans %}<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Opération</th><th>Fréquence</th><th>Prochaine échéance</th><th>Statut</th><th>Fait le / à</th></tr></thead><tbody>
{% for m in plans %}<tr id="plan-{{ m.id }}"><td>{{ m.label }}</td><td>{{ m.operation }}</td><td>{{ m.every }}</td><td>{{ m.next }}</td><td><span class="chip {{ m.level }}">{{ m.status }}</span></td>
<td><form method="post" action="{{ base }}/gestion/entretiens/{{ m.id }}/fait" class="inline"><input type="hidden" name="csrf" value="{{ csrf }}">
<input name="done_on" type="date" value="{{ today.isoformat() }}" aria-label="Date"><input name="done_km" inputmode="numeric" placeholder="km (compteur actuel)" aria-label="Kilométrage" class="km">
<button class="btn primary">Fait</button></form></td></tr>{% endfor %}</tbody></table></div>{% endif %}
<details><summary>Ajouter un entretien à suivre</summary>
<form method="post" action="{{ base }}/gestion/entretiens" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Véhicule<select name="vehicle_id" required>{% for v in vehicles if v.active %}<option value="{{ v.id }}">{{ v.label }}</option>{% endfor %}</select></label>
<label>Opération<input name="operation" value="Vidange" required></label>
<label>Tous les (km)<input name="interval_km" inputmode="numeric" placeholder="10000"></label>
<label>Tous les (mois)<input name="interval_months" inputmode="numeric" placeholder="6"></label>
<label>Dernière fois le<input name="last_done_on" type="date"></label>
<label>Dernière fois à (km)<input name="last_done_km" inputmode="numeric"></label>
<button class="btn primary">Ajouter</button></form></details></section>{% endif %}

{% if section == 'chauffeurs' %}<section class="panel" id="chauffeurs"><div class="panel-head"><h2>Chauffeurs</h2><span>{{ drivers|selectattr('active')|list|length }} actifs</span></div>
{% macro driver_row(d) %}{% set f = 'd-' ~ d.id %}<tr><td><input form="{{ f }}" name="full_name" value="{{ d.full_name }}" maxlength="120" required aria-label="Nom du chauffeur" class="name"></td>
<td><select form="{{ f }}" name="vehicle_id"><option value="">Aucun</option>{% for v in vehicles if v.active %}<option value="{{ v.id }}" {{ 'selected' if v.id == d.vehicle_id }}>{{ v.label }}</option>{% endfor %}</select></td>
<td class="wrap-text">{% if d.telegram_user_id %}<span class="chip good">activé</span>{% elif d.link_code and bot %}<span class="chip warning">à activer</span><br><code>https://t.me/{{ bot }}?start={{ d.link_code }}</code>{% elif d.link_code %}<span class="chip muted">bot non configuré</span>{% endif %}</td>
<td><input form="{{ f }}" type="checkbox" name="active" value="1" {{ 'checked' if d.active }} aria-label="Actif"></td>
<td><form id="{{ f }}" method="post" action="{{ base }}/gestion/chauffeurs/{{ d.id }}" class="btns"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Enregistrer</button>
{% if d.active %}<button class="btn" formaction="{{ base }}/gestion/chauffeurs/{{ d.id }}/lien">Nouveau lien</button>{% endif %}
{% if d.id in deletable %}<details class="confirm"><summary class="btn danger">Supprimer</summary><button class="btn danger" formaction="{{ base }}/gestion/chauffeurs/{{ d.id }}/supprimer" formnovalidate>Confirmer la suppression</button></details>{% endif %}</form></td></tr>{% endmacro %}
{% set shown = drivers|selectattr('active')|list %}{% set off = drivers|rejectattr('active')|list %}
{% if q %}{% set shown = shown|selectattr('full_name', 'search_name', q)|list %}{% set off = off|selectattr('full_name', 'search_name', q)|list %}{% endif %}
{% if drivers|length > 8 or q %}<form method="get" action="{{ base }}/gestion/chauffeurs" class="formrow search"><label>Rechercher<input name="q" value="{{ q }}" placeholder="Nom du chauffeur"></label><button class="btn">Rechercher</button>{% if q %}<a class="btn" href="{{ base }}/gestion/chauffeurs">Tout afficher</a>{% endif %}</form>{% endif %}
{% if shown %}<div class="tablewrap {{ 'long' if shown|length > 10 }}"><table><thead><tr><th>Nom</th><th>Véhicule</th><th>Assistant Telegram</th><th>Actif</th><th></th></tr></thead><tbody>
{% for d in shown %}{{ driver_row(d) }}{% endfor %}</tbody></table></div>{% else %}<p class="empty">{{ 'Aucun chauffeur actif ne correspond à « ' ~ q ~ ' ».' if q else 'Aucun chauffeur actif.' }}</p>{% endif %}
{% if off %}<details class="folded"><summary>{{ off|length }} chauffeur{{ 's' if off|length > 1 }} désactivé{{ 's' if off|length > 1 }}</summary>
<div class="tablewrap {{ 'long' if off|length > 10 }}"><table><thead><tr><th>Nom</th><th>Véhicule</th><th>Assistant Telegram</th><th>Actif</th><th></th></tr></thead><tbody>
{% for d in off %}{{ driver_row(d) }}{% endfor %}</tbody></table></div></details>{% endif %}
<p class="note">Corrigez le nom directement dans le tableau, puis « Enregistrer ». « Supprimer » n'apparaît que pour un chauffeur sans aucune donnée (reçus, relevés, avances…) ; sinon, décochez « Actif » : il passe dans les chauffeurs désactivés, repliés en bas de liste, et son historique est conservé.</p>
<form method="post" action="{{ base }}/gestion/chauffeurs" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Nouveau chauffeur<input name="full_name" required placeholder="Nom et prénom"></label>
<label>Véhicule<select name="vehicle_id"><option value="">Aucun</option>{% for v in vehicles if v.active %}<option value="{{ v.id }}">{{ v.label }}</option>{% endfor %}</select></label>
<button class="btn primary">Ajouter</button></form>
<p class="note">Le chauffeur ouvre son lien sur son téléphone : l'assistant le reconnaît aussitôt. Téléphone perdu ou changé : « Nouveau lien ». Chaque changement de véhicule est gardé dans l'<a href="{{ base }}/affectations">historique des affectations</a>.</p></section>{% endif %}

{% if section == 'avances' %}<section class="panel" id="avances"><div class="panel-head"><h2>Avances carburant</h2><span>remplace la commande /avance</span></div>
<form method="post" action="{{ base }}/gestion/avances" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Chauffeur<select name="driver_id" required>{% for d in drivers if d.active %}<option value="{{ d.id }}" {{ 'selected' if d.id|string == pre_driver }}>{{ d.full_name }}</option>{% endfor %}</select></label>
<label>Montant (FCFA)<input name="amount" inputmode="numeric" required placeholder="50000"></label>
<label>Remise<select name="method">{% for k, l in methods %}<option value="{{ k }}">{{ l }}</option>{% endfor %}</select></label>
<label>Le<input name="given_on" type="date" value="{{ today.isoformat() }}" required></label>
<button class="btn primary">Enregistrer l'avance</button></form>
<p class="note">Le chauffeur confirme la réception sur Telegram ; ses reçus de carburant justifient ensuite l'avance. Le solde par chauffeur est sur la <a href="{{ base }}/avances">page Avances du tableau de bord</a>.</p></section>{% endif %}

{% if section == 'incidents' %}<section class="panel" id="incidents"><div class="panel-head"><h2>Incidents ouverts</h2><span>pannes, accidents, amendes signalés par les chauffeurs</span></div>
{% if incidents %}<div class="tablewrap"><table><thead><tr><th>Date</th><th>Véhicule</th><th>Type</th><th>Description</th><th>Clore</th></tr></thead><tbody>
{% for i in incidents %}<tr id="incident-{{ i.id }}"><td>{{ (i.occurred_at or i.created_at).strftime('%d/%m/%Y') }}</td><td>{{ vehicle_labels.get(i.vehicle_id, '—') }}</td><td>{{ incident_labels.get(i.kind, i.kind) }}</td><td class="wrap-text">{{ i.description or '' }}</td>
<td><form method="post" action="{{ base }}/gestion/incidents/{{ i.id }}/clore" class="inline"><input type="hidden" name="csrf" value="{{ csrf }}"><input name="cost" inputmode="numeric" placeholder="coût FCFA (facultatif)" class="km" aria-label="Coût"><button class="btn primary">Clore</button></form>
{% if i.vehicle_id and i.kind in ('panne', 'accident') %}<a class="btn" href="{{ base }}/gestion/garage?vehicule={{ i.vehicle_id }}&amp;incident={{ i.id }}&amp;motif={{ i.kind }}&amp;details={{ (i.description or '')[:200]|urlencode }}">Mettre au garage</a>{% endif %}</td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucun incident ouvert.</p>{% endif %}</section>{% endif %}

{% if section == 'vehicules' %}<section class="panel" id="vehicules"><div class="panel-head"><h2>Véhicules</h2><span>données utilisées par les contrôles du carburant</span></div>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Immatriculation</th><th>Modèle</th><th>Carburant</th><th>Réservoir (L)</th><th>Référence (L/100 km)</th><th></th></tr></thead><tbody>
{% for v in vehicles if v.active %}{% set f = 'v-' ~ v.id %}<tr><td>{{ v.label }}</td>
<td><input form="{{ f }}" name="plate" value="{{ v.plate or '' }}" class="km" aria-label="Immatriculation"></td>
<td><input form="{{ f }}" name="model" value="{{ v.model or '' }}" class="km" aria-label="Modèle" placeholder="déduit du nom"></td>
<td><select form="{{ f }}" name="fuel_type" aria-label="Carburant"><option value=""></option>{% for ft in ['super', 'gasoil'] %}<option {{ 'selected' if v.fuel_type == ft }}>{{ ft }}</option>{% endfor %}</select></td>
<td><input form="{{ f }}" name="tank_capacity_l" value="{{ num(v.tank_capacity_l) }}" class="s" inputmode="decimal" aria-label="Réservoir"></td>
<td><input form="{{ f }}" name="fuel_reference_l_100km" value="{{ num(v.fuel_reference_l_100km) }}" class="s" inputmode="decimal" aria-label="Référence"></td>
<td><form id="{{ f }}" method="post" action="{{ base }}/gestion/vehicules/{{ v.id }}"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Enregistrer</button></form></td></tr>{% endfor %}</tbody></table></div>
<p class="note">Modèle : sert à comparer la consommation des véhicules du même modèle ; laissé vide, il est déduit du nom du véhicule (texte après le dernier « · » ou « / »). Ajout ou retrait d'un véhicule : contactez FALCON (il est relié à sa balise de suivi).</p></section>{% endif %}

{% if section == 'equipe' %}<section class="panel" id="equipe"><div class="panel-head"><h2>Équipe et alertes Telegram</h2><span>qui consulte ce tableau de bord, qui reçoit les alertes</span></div>
{% if not user.falcon %}<div class="callout"><b>Recevoir les alertes sur mon téléphone</b>
{% if user.telegram_chat_id %}<p>Vous les recevez déjà sur Telegram.</p>
<form method="post" action="{{ base }}/gestion/equipe/telegram/arret"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Ne plus les recevoir</button></form>
{% elif my_link %}<p>Ouvrez ce lien sur votre téléphone (Telegram installé) : <a href="{{ my_link }}" rel="noopener">{{ my_link }}</a></p>
{% else %}<p>Un clic, puis ouvrez le lien sur votre téléphone : aucun identifiant à recopier.</p>
<form method="post" action="{{ base }}/gestion/equipe/telegram"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn primary">Créer mon lien</button></form>{% endif %}</div>{% endif %}
{% if invite %}<div class="callout" id="invitation"><b>Invitation de {{ invite_user.full_name }}</b>
{% if invite.expired %}<p>Ce lien a expiré : créez-en un nouveau.</p>{% else %}<p>Envoyez ce message à la personne. Elle choisira son mot de passe et activera ses alertes Telegram au même endroit.</p>
<pre class="note" style="white-space:pre-wrap">{{ invite.text }}</pre>
<p><a class="btn primary" href="{{ invite.whatsapp }}" target="_blank" rel="noopener">Envoyer par WhatsApp</a></p>{% endif %}</div>{% endif %}
{% macro user_row(u) %}{% set f = 'u-' ~ u.id %}<tr><td><input form="{{ f }}" name="full_name" value="{{ u.full_name }}" maxlength="120" required aria-label="Nom" class="name"></td><td>{{ u.email }}</td>
<td><select form="{{ f }}" name="role" aria-label="Rôle">{% for k, l in roles.items() %}<option value="{{ k }}" {{ 'selected' if u.role == k }}>{{ l }}</option>{% endfor %}</select></td>
<td>{% if u.telegram_chat_id %}<span class="chip good">oui</span>{% elif u.telegram_link_code and bot %}<span class="chip warning">lien envoyé</span><br><code>https://t.me/{{ bot }}?start={{ u.telegram_link_code }}</code>{% else %}<span class="chip muted">non</span>{% endif %}</td>
<td>{% if u.invite_code %}<span class="chip warning">invitation envoyée</span>{% else %}{{ u.last_login_at.strftime('%d/%m/%Y') if u.last_login_at else 'jamais' }}{% endif %}</td>
<td><input form="{{ f }}" type="checkbox" name="active" value="1" {{ 'checked' if u.active }} aria-label="Actif"></td>
<td><form id="{{ f }}" method="post" action="{{ base }}/gestion/equipe/{{ u.id }}" class="btns"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Enregistrer</button>
{% if u.active and not u.telegram_chat_id and u.id != user.id %}<button class="btn" formaction="{{ base }}/gestion/equipe/{{ u.id }}/telegram">Lien d'alertes</button>{% endif %}
{% if u.active and u.id != user.id %}<button class="btn" formaction="{{ base }}/gestion/equipe/{{ u.id }}/invitation" title="Première connexion ou mot de passe oublié">{{ "Voir l’invitation" if u.invite_code else "Nouveau lien d’accès" }}</button>{% endif %}
{% if u.id != user.id %}<details class="confirm"><summary class="btn danger">Supprimer</summary><button class="btn danger" formaction="{{ base }}/gestion/equipe/{{ u.id }}/supprimer" formnovalidate>Confirmer la suppression</button></details>{% endif %}</form></td></tr>{% endmacro %}
{% set on = users|selectattr('active')|list %}{% set gone = users|rejectattr('active')|list %}
<div class="tablewrap {{ 'long' if on|length > 10 }}"><table><thead><tr><th>Nom</th><th>E-mail</th><th>Rôle</th><th>Alertes Telegram</th><th>Dernière connexion</th><th>Actif</th><th></th></tr></thead><tbody>
{% for u in on %}{{ user_row(u) }}{% endfor %}</tbody></table></div>
{% if gone %}<details class="folded"><summary>{{ gone|length }} accès désactivé{{ 's' if gone|length > 1 }}</summary>
<div class="tablewrap {{ 'long' if gone|length > 10 }}"><table><thead><tr><th>Nom</th><th>E-mail</th><th>Rôle</th><th>Alertes Telegram</th><th>Dernière connexion</th><th>Actif</th><th></th></tr></thead><tbody>
{% for u in gone %}{{ user_row(u) }}{% endfor %}</tbody></table></div></details>{% endif %}
<form method="post" action="{{ base }}/gestion/equipe" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Nom<input name="full_name" required></label><label>E-mail<input name="email" type="email" required></label>
<label>Rôle<select name="role">{% for k, l in roles.items() %}<option value="{{ k }}">{{ l }}</option>{% endfor %}</select></label>
<button class="btn primary">Inviter</button></form>
<p class="note">La personne reçoit un lien (valable 7 jours) pour choisir elle-même son mot de passe. Mot de passe oublié : « Nouveau lien d’accès ». Corrigez un nom directement dans le tableau, puis « Enregistrer » ; « Supprimer » retire l'accès définitivement (ses actions passées restent dans le journal).</p>
<p class="note">Consultation : voit le tableau de bord ; sur Telegram, reçoit les alertes importantes (documents à moins de 7 jours ou expirés). Gestion : tient la flotte ici et reçoit toutes les alertes et les reçus à vérifier.</p></section>{% endif %}
{% endblock %}"""


def _num(raw: str | None, kind=float):
    raw = (raw or "").replace(" ", "").replace(" ", "").replace(",", ".")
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
    return date(int(m[3]), int(m[2]), int(m[1])) if m else date.fromisoformat(raw)


def _uuid(raw) -> UUID | None:
    try:
        return UUID(str(raw)) if raw else None
    except ValueError:
        return None


def _fmt(x) -> str:
    return "" if x is None else f"{float(x):g}".replace(".", ",")


def _every(m: dict) -> str:
    parts = []
    if m["interval_km"]:
        parts.append(f"{m['interval_km']:,} km".replace(",", " "))
    if m["interval_months"]:
        parts.append(f"{m['interval_months']} mois")
    return " ou ".join(parts)


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """Routes de la page Gestion. h : outils du routeur de l'espace (store, tenant_or_404, require,
    check_csrf, page, notify, environnement des gabarits)."""
    st = h.store

    def manager(request: Request, slug: str, csrf: str | None = None):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        if csrf is not None:
            h.check_csrf(user, csrf)
        return t, user

    def back(slug: str, anchor: str, *, ok: str | None = None, err: str | None = None, extra: str = "",
             home: bool = False):
        q = f"ok={ok}" if ok else f"err={err}"
        if home:  # action lancée depuis la page Alertes du tableau de bord
            return RedirectResponse(f"/espace/{slug}/alertes?{q}", status_code=303)
        return RedirectResponse(f"/espace/{slug}/gestion/{anchor}?{q}{extra}", status_code=303)

    async def form_of(request: Request) -> dict:
        return {k: str(v) for k, v in (await request.form()).items()}

    @r.get("/gestion")
    def gestion_home(request: Request, slug: str):
        return gestion(request, slug, "synthese")

    @r.get("/gestion/{section}")
    def gestion(request: Request, slug: str, section: str, vehicule: str = "", type: str = "", chauffeur: str = "",
                lien: str = "", invite: str = "", q: str = ""):
        if section not in SECTIONS:
            raise HTTPException(status_code=404)
        t, user = manager(request, slug)
        row = st.tenant_active(slug)
        bot = row.get("telegram_bot_username")
        today = datetime.now(t.tz).date()
        vehicles = st.vehicle_rows(t.id)
        docs = []
        for d in st.current_documents(t.id):
            status = document_status(d.expires_on, today)
            docs.append({"vehicle_label": d.vehicle_label, "label": DOC_LABELS.get(d.doc_type, d.doc_type).capitalize(),
                         "expires_on": d.expires_on, "status": status.value,
                         "level": {"EXPIRÉ": "critical", "J-7": "critical", "J-15": "warning", "J-30": "info",
                                   "OK": "good"}.get(status.value, "muted")})
        plans = []
        for m in st.maintenance_rows(t.id):
            due = maintenance_due(interval_km=m["interval_km"], interval_months=m["interval_months"],
                                  last_done_km=float(m["last_done_km"]) if m["last_done_km"] is not None else None,
                                  last_done_on=m["last_done_on"],
                                  current_km=float(m["odometer_km"]) if m["odometer_km"] is not None else None,
                                  today=today, rules=t.rules)
            plans.append({**m, "every": _every(m), "next": maintenance_next_text(due) or "à saisir",
                          "status": due.status.value,
                          "level": {"EN RETARD": "critical", "À PLANIFIER": "warning", "OK": "good"}.get(
                              due.status.value, "muted")})
        my_link = f"https://t.me/{bot}?start={user['telegram_link_code']}" if (
            bot and user.get("telegram_link_code") and lien == "moi") else None
        users = st.users(t.id)
        invite_user = next((u for u in users if str(u["id"]) == invite), None) if section == "equipe" else None
        return h.page("gestion", request, t, user, page="gestion", section=section, sections=SECTIONS, mois="", today=today, vehicles=vehicles,
                      invite_user=invite_user, invite=invite_view(invite_user, t, h.public_url) if invite_user else None,
                      documents=docs, plans=plans, drivers=st.driver_rows(t.id), users=users, bot=bot,
                      deletable=st.deletable_driver_ids(t.id) if section == "chauffeurs" else set(),
                      incidents=st.open_incidents(t.id), vehicle_labels={v["id"]: v["label"] for v in vehicles},
                      incident_labels=INCIDENT_LABELS, doc_types=DOC_TYPES, methods=METHODS, num=_fmt,
                      pre_vehicle=vehicule, pre_type=type, pre_driver=chauffeur, my_link=my_link, q=q.strip()[:60])

    # -- documents, entretiens --------------------------------------------------------------------------

    @r.post("/gestion/documents")
    async def add_document(request: Request, slug: str):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        vehicle_id, doc_type = _uuid(f.get("vehicle_id")), f.get("doc_type")
        try:
            expires_on = _date(f.get("expires_on"))
        except ValueError:
            return back(slug, "documents", err="date")
        if vehicle_id is None or doc_type not in DOC_LABELS or expires_on is None:
            return back(slug, "documents", err="champ")
        if st.get_vehicle(t.id, vehicle_id) is None:
            raise HTTPException(status_code=404)
        doc_id = st.add_document(t.id, vehicle_id, doc_type=doc_type, number=(f.get("number") or "").strip() or None,
                                 expires_on=expires_on, file_key=None)
        st.audit(t.id, user["actor"], "document_saisi", "vehicle_document", doc_id,
                 {"type": doc_type, "echeance": expires_on.isoformat()})
        return back(slug, "documents", ok="document")

    @r.post("/gestion/entretiens/{plan_id}/fait")
    async def maintenance_done(request: Request, slug: str, plan_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        try:
            km = _num(f.get("done_km"))
            on = _date(f.get("done_on")) or datetime.now(t.tz).date()
        except ValueError:
            return back(slug, "entretiens", err="champ", home=f.get("retour") == "accueil")
        if st.maintenance_done(t.id, plan_id, km, on) is None:
            raise HTTPException(status_code=404)
        st.audit(t.id, user["actor"], "entretien_fait", "maintenance_plan", plan_id,
                 {"km": km, "date": on.isoformat()})
        return back(slug, "entretiens", ok="entretien_fait", home=f.get("retour") == "accueil")

    @r.post("/gestion/entretiens")
    async def add_maintenance(request: Request, slug: str):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        try:
            values = {"operation": (f.get("operation") or "").strip(),
                      "interval_km": _num(f.get("interval_km"), int),
                      "interval_months": _num(f.get("interval_months"), int),
                      "last_done_km": _num(f.get("last_done_km")), "last_done_on": _date(f.get("last_done_on"))}
        except ValueError:
            return back(slug, "entretiens", err="entretien")
        vehicle_id = _uuid(f.get("vehicle_id"))
        if not values["operation"] or not (values["interval_km"] or values["interval_months"]) or vehicle_id is None:
            return back(slug, "entretiens", err="entretien")
        if st.get_vehicle(t.id, vehicle_id) is None:
            raise HTTPException(status_code=404)
        plan_id = st.add_maintenance(t.id, vehicle_id, values)
        st.audit(t.id, user["actor"], "entretien_ajoute", "maintenance_plan", plan_id, None)
        return back(slug, "entretiens", ok="entretien")

    # -- chauffeurs, véhicules ------------------------------------------------------------------------

    @r.post("/gestion/chauffeurs")
    async def add_driver(request: Request, slug: str):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        name = (f.get("full_name") or "").strip()
        vehicle_id = _uuid(f.get("vehicle_id"))
        if not name or (vehicle_id and st.get_vehicle(t.id, vehicle_id) is None):
            return back(slug, "chauffeurs", err="champ")
        if st.active_driver_named(t.id, name):
            return back(slug, "chauffeurs", err="chauffeur_existe")
        st.add_driver(t.id, name, vehicle_id, actor=user["actor"])
        st.audit(t.id, user["actor"], "chauffeur_ajoute", "driver", None, {"nom": name})
        return back(slug, "chauffeurs", ok="chauffeur")

    @r.post("/gestion/chauffeurs/{driver_id}")
    async def update_driver(request: Request, slug: str, driver_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        vehicle_id = _uuid(f.get("vehicle_id"))
        if vehicle_id and st.get_vehicle(t.id, vehicle_id) is None:
            return back(slug, "chauffeurs", err="champ")
        name = " ".join((f.get("full_name") or "").split())[:120] or None
        active = f.get("active") == "1"
        if name and active and st.driver_name_taken(t.id, name, driver_id):
            return back(slug, "chauffeurs", err="chauffeur_existe")
        st.update_driver(t.id, driver_id, vehicle_id=vehicle_id, active=active, actor=user["actor"], full_name=name)
        st.audit(t.id, user["actor"], "chauffeur_modifie", "driver", driver_id, {"nom": name} if name else None)
        return back(slug, "chauffeurs", ok="chauffeur_modifie")

    @r.post("/gestion/chauffeurs/{driver_id}/supprimer")
    async def delete_driver(request: Request, slug: str, driver_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        gone = st.delete_driver(t.id, driver_id)
        if gone is None:
            return back(slug, "chauffeurs", err="chauffeur_donnees")
        st.audit(t.id, user["actor"], "chauffeur_supprime", "driver", driver_id, {"nom": gone["full_name"]})
        return back(slug, "chauffeurs", ok="chauffeur_supprime")

    @r.post("/gestion/chauffeurs/{driver_id}/lien")
    async def new_link(request: Request, slug: str, driver_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        if not st.new_driver_code(t.id, driver_id):
            return back(slug, "chauffeurs", err="chauffeur_inactif")
        st.audit(t.id, user["actor"], "nouveau_lien", "driver", driver_id, None)
        return back(slug, "chauffeurs", ok="lien")

    @r.post("/gestion/vehicules/{vehicle_id}")
    async def update_vehicle(request: Request, slug: str, vehicle_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        try:
            values = {"plate": (f.get("plate") or "").strip() or None, "fuel_type": f.get("fuel_type") or None,
                      "model": (f.get("model") or "").strip()[:40] or None,
                      "tank_capacity_l": _num(f.get("tank_capacity_l")),
                      "fuel_reference_l_100km": _num(f.get("fuel_reference_l_100km"))}
        except ValueError:
            return back(slug, "vehicules", err="champ")
        if values["fuel_type"] not in (None, "super", "gasoil") or values["tank_capacity_l"] == 0 or \
                st.get_vehicle(t.id, vehicle_id) is None:
            return back(slug, "vehicules", err="champ")
        st.update_vehicle(t.id, vehicle_id, values)
        st.audit(t.id, user["actor"], "vehicule_modifie", "vehicle", vehicle_id, None)
        return back(slug, "vehicules", ok="vehicule")

    # -- avances, incidents ------------------------------------------------------------------------------

    @r.post("/gestion/avances")
    async def add_advance(request: Request, slug: str):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        try:
            amount = _num(f.get("amount"), int)
            given_on = _date(f.get("given_on")) or datetime.now(t.tz).date()
        except ValueError:
            return back(slug, "avances", err="champ")
        driver = st.driver(t.id, _uuid(f.get("driver_id"))) if _uuid(f.get("driver_id")) else None
        method = f.get("method") if f.get("method") in METHOD_TEXT else "especes"
        if not amount or driver is None or given_on > datetime.now(t.tz).date():
            return back(slug, "avances", err="champ")
        advance_id = st.add_advance(t.id, driver["id"], amount, given_on, method, None)
        st.audit(t.id, user["actor"], "avance_creee", "fuel_advance", advance_id,
                 {"montant": amount, "mode": method})
        if driver["telegram_chat_id"] and h.notify:
            text = (f"Le référent a enregistré une avance carburant de {amount:,} FCFA {METHOD_TEXT[method]} le "
                    f"{given_on:%d/%m/%Y}. L'avez-vous bien reçue ? Répondez OUI ou NON.").replace(",", " ").replace("  ", " ")
            try:
                h.notify(t, driver["telegram_chat_id"], text)
                return back(slug, "avances", ok="avance_prevenu")
            except Exception:
                log.exception("Chauffeur non prévenu d'une avance (%s)", slug)
        return back(slug, "avances", ok="avance")

    @r.post("/gestion/incidents/{incident_id}/clore")
    async def close_incident(request: Request, slug: str, incident_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        try:
            cost = _num(f.get("cost"))
        except ValueError:
            return back(slug, "incidents", err="champ", home=f.get("retour") == "accueil")
        if st.close_incident(t.id, incident_id, cost):
            st.audit(t.id, user["actor"], "incident_clos", "incident", incident_id, {"cout": cost})
        return back(slug, "incidents", ok="incident", home=f.get("retour") == "accueil")

    # -- équipe et alertes ---------------------------------------------------------------------------------

    @r.post("/gestion/equipe")
    async def add_user(request: Request, slug: str):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        email = (f.get("email") or "").strip().lower()
        name, role = (f.get("full_name") or "").strip(), f.get("role")
        if not name or not EMAIL.fullmatch(email) or role not in h.roles:
            return back(slug, "equipe", err="acces")
        new_id = st.invite_user(t.id, email=email, full_name=name, role=role, unusable_hash=unusable_password_hash())
        if new_id is None:
            return back(slug, "equipe", err="acces_existe")
        st.audit(t.id, user["actor"], "acces_cree", "client_user", new_id, {"email": email, "role": role})
        return back(slug, "equipe", ok="acces", extra=f"&invite={new_id}#invitation")

    @r.post("/gestion/equipe/{user_id}/invitation")
    async def user_invite(request: Request, slug: str, user_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        target = st.get_user(t.id, user_id)
        if target is None or user_id == user["id"]:
            return back(slug, "equipe", err="acces")
        if target.get("invite_code") and invite_view(target, t, h.public_url).get("expired") is False:
            return back(slug, "equipe", ok="invitation_en_cours", extra=f"&invite={user_id}#invitation")
        st.new_invite(t.id, user_id)
        st.audit(t.id, user["actor"], "invitation", "client_user", user_id, None)
        return back(slug, "equipe", ok="invitation", extra=f"&invite={user_id}#invitation")

    @r.post("/gestion/equipe/telegram")
    async def my_telegram(request: Request, slug: str):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        if user["falcon"]:
            raise HTTPException(status_code=403)
        if not st.tenant_active(slug).get("telegram_bot_username"):
            return back(slug, "equipe", err="bot")
        st.new_telegram_code(t.id, user["id"])
        return back(slug, "equipe", ok="telegram", extra="&lien=moi")

    @r.post("/gestion/equipe/telegram/arret")
    async def stop_telegram(request: Request, slug: str):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        if user["falcon"]:
            raise HTTPException(status_code=403)
        st.stop_telegram(t.id, user["id"])
        st.audit(t.id, user["actor"], "alertes_telegram_arret", "client_user", user["id"], None)
        return back(slug, "equipe", ok="telegram_arret")

    @r.post("/gestion/equipe/{user_id}/telegram")
    async def user_telegram(request: Request, slug: str, user_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        if not st.tenant_active(slug).get("telegram_bot_username"):
            return back(slug, "equipe", err="bot")
        st.new_telegram_code(t.id, user_id)
        return back(slug, "equipe", ok="telegram")

    @r.post("/gestion/equipe/{user_id}")
    async def update_user(request: Request, slug: str, user_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        role, active, password = f.get("role"), f.get("active") == "1", f.get("password") or ""
        if role not in h.roles or (password and len(password) < MIN_PASSWORD):
            return back(slug, "equipe", err="acces")
        if user_id == user["id"] and (role != "gestion" or not active):
            return back(slug, "equipe", err="soi_meme")
        name = " ".join(f.get("full_name", "").split())[:120] or None
        st.update_user(t.id, user_id, role=role, active=active, full_name=name)
        if password:
            st.set_user_password(t.id, user_id, hash_password(password), provisional=True)
        st.audit(t.id, user["actor"], "acces_modifie", "client_user", user_id,
                 {"role": role, "actif": active, "mot_de_passe": bool(password), "nom": name})
        return back(slug, "equipe", ok="acces_modifie")

    @r.post("/gestion/equipe/{user_id}/supprimer")
    async def delete_user(request: Request, slug: str, user_id: UUID):
        f = await form_of(request)
        t, user = manager(request, slug, f.get("csrf", ""))
        if user_id == user["id"]:
            return back(slug, "equipe", err="soi_meme")
        gone = st.delete_user(t.id, user_id)
        if gone is None:
            raise HTTPException(status_code=404)
        st.audit(t.id, user["actor"], "acces_supprime", "client_user", user_id,
                 {"nom": gone["full_name"], "email": gone["email"], "role": gone["role"]})
        return back(slug, "equipe", ok="acces_supprime")
