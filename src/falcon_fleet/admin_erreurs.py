"""Administration FALCON, page « Erreurs » : dernières erreurs du bot (en mémoire du service et dans le
journal d'audit) et place occupée dans la base, pour diagnostiquer sans accès aux journaux de l'hébergeur."""

from __future__ import annotations

import logging
from types import SimpleNamespace

from fastapi import APIRouter, Request

from . import erreurs

log = logging.getLogger("falcon_fleet")

ERREURS = """{% extends "base" %}{% block title %}Erreurs{% endblock %}{% block crumb %}Erreurs{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Erreurs du bot</h1><p>Dernières erreurs et place occupée dans la base · heure d'Abidjan (UTC)</p></div></div>
<section class="panel"><div class="panel-head"><h2>Place dans la base</h2></div>
{% if storage %}<p>Base de données : <strong>{{ mo(storage.database_bytes) }}</strong>{% if limit %} sur {{ mo(limit) }} ({{ (100 * storage.database_bytes / limit)|round|int }} %){% endif %}.</p>
<table><thead><tr><th>Client</th><th>Pièces rangées</th><th>Taille</th></tr></thead><tbody>
{% for f in storage.files %}<tr><td>{{ f.client }}</td><td>{{ f.count }}</td><td>{{ mo(f.bytes) }}</td></tr>{% endfor %}</tbody></table>
{% else %}<p class="muted">Lecture impossible : {{ storage_err }}</p>{% endif %}</section>
<section class="panel"><div class="panel-head"><h2>Erreurs depuis le dernier démarrage du service</h2></div>
{% if live %}<table><thead><tr><th>Quand</th><th>Où</th><th>Erreur</th></tr></thead><tbody>
{% for e in live %}<tr><td>{{ e.at.strftime('%d/%m %H:%M:%S') }}</td><td>{{ e.where }}</td><td class="wrap-text"><strong>{{ e.error }}</strong>{% if e.trace %}<br><small class="muted">{{ e.trace|join(' → ') }}</small>{% endif %}</td></tr>{% endfor %}</tbody></table>
{% else %}<p class="muted">Aucune erreur depuis le dernier démarrage.</p>{% endif %}</section>
<section class="panel"><div class="panel-head"><h2>Échecs notés dans le journal</h2></div>
{% if audit %}<table><thead><tr><th>Quand</th><th>Client</th><th>Type</th><th>Détail</th></tr></thead><tbody>
{% for a in audit %}<tr><td>{{ a.at.strftime('%d/%m %H:%M:%S') }}</td><td>{{ a.client }}</td><td>{{ labels.get(a.action, a.action) }}</td><td class="wrap-text">{{ a.details.get('erreur') or a.details.get('err') or '—' }}</td></tr>{% endfor %}</tbody></table>
{% elif audit_err %}<p class="muted">Lecture impossible : {{ audit_err }}</p>{% else %}<p class="muted">Aucun échec noté.</p>{% endif %}</section>
{% endblock %}"""

LABELS = {"traitement_echec": "Message non traité", "lecture_echec": "Photo non lue", "releve_echec": "Relevé en échec",
          "stockage_echec": "Pièce non rangée", "alerte_referent_echec": "Alerte référent non remise"}
NEON_FREE_LIMIT = 512 * 1024 * 1024


def _mo(n: int) -> str:
    return f"{n / 1024 / 1024:,.1f} Mo".replace(",", " ").replace(".", ",")


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """h : store, require, page (outils du routeur d'administration)."""

    @r.get("/erreurs")
    def erreurs_page(request: Request):
        s = h.require(request)
        storage = storage_err = audit_err = None
        audit = []
        try:
            storage = h.store.storage_usage()
        except Exception as err:
            log.exception("Place dans la base illisible")
            storage_err = f"{type(err).__name__}: {err}"[:300]
        try:
            audit = h.store.recent_failures()
        except Exception as err:
            log.exception("Journal des échecs illisible")
            audit_err = f"{type(err).__name__}: {err}"[:300]
        return h.page("erreurs", request, s, live=erreurs.recent(), audit=audit, audit_err=audit_err,
                      storage=storage, storage_err=storage_err, limit=NEON_FREE_LIMIT, mo=_mo, labels=LABELS)
