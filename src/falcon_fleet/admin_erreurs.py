"""Administration FALCON, page « Erreurs » : dernières erreurs du bot (en mémoire du service et dans le
journal d'audit) et place occupée dans la base, pour diagnostiquer sans accès aux journaux de l'hébergeur."""

from __future__ import annotations

import logging
from types import SimpleNamespace

from datetime import datetime, timezone

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from . import erreurs

log = logging.getLogger("falcon_fleet")

ERREURS = """{% extends "base" %}{% block title %}Erreurs{% endblock %}{% block crumb %}Erreurs{% endblock %}{% block body %}
<div class="pagehead"><div><h1>Erreurs du bot</h1><p>Dernières erreurs et place occupée dans la base · heure d'Abidjan (UTC)</p></div></div>
<section class="panel"><div class="panel-head"><h2>Branchement des bots Telegram</h2></div>
{% if ok_bot %}<p class="flash ok">Bot rebranché sur ce service.</p>{% endif %}
{% for b in bots %}<div class="stack">
<p><strong>{{ b.client }}</strong>{% if b.bot %} · @{{ b.bot }}{% endif %} :
{% if b.err %}<span class="muted">lecture impossible ({{ b.err }})</span>
{% elif b.ok %}branché sur ce service{% else %}<strong>pas branché sur ce service</strong> : Telegram envoie les messages
{% if b.url %}à <code>{{ b.url }}</code>{% else %}nulle part (aucune adresse){% endif %}{% endif %}</p>
{% if not b.err %}<p class="muted">Messages en attente chez Telegram : {{ b.pending }}{% if b.last_error %} · dernière erreur de remise
{{ b.last_error_at }} : <strong>{{ b.last_error }}</strong>{% endif %}</p>{% endif %}
{% if b.can_fix %}<form method="post" action="/admin/erreurs/rebrancher/{{ b.slug }}"><input type="hidden" name="csrf" value="{{ csrf }}">
<button class="btn">Rebrancher le bot sur ce service</button></form>{% endif %}</div>
{% else %}<p class="muted">Aucun bot Telegram enregistré.</p>{% endfor %}</section>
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


def _webhook_url(public_url: str | None, slug: str) -> str | None:
    return f"{public_url.rstrip('/')}/telegram/{slug}/webhook" if public_url else None


def bots_state(h: SimpleNamespace) -> list[dict]:
    """Pour chaque client qui a un bot : adresse où Telegram envoie ses messages, comparée à ce service."""
    out = []
    try:
        tenants = h.runtime.store.list_tenants()
    except Exception as err:
        return [{"client": "—", "slug": "", "err": f"{type(err).__name__}: {err}"[:200]}]
    try:
        usernames = {o.tenant.slug: o.bot_username for o in h.store.overview()}
    except Exception:
        usernames = {}
    for t in tenants:
        row = {"client": t.name, "slug": t.slug, "bot": usernames.get(t.slug)}
        try:
            token = h.runtime.secret(t, "telegram_bot_token")
            if not token:
                continue
            info = h.telegram_factory(token).webhook_info()
        except Exception as err:
            # Jamais l'exception complète d'un appel Telegram : son URL contient le jeton.
            row["err"] = type(err).__name__
            out.append(row)
            continue
        expected = _webhook_url(h.public_url, t.slug)
        url = info.get("url") or ""
        last = info.get("last_error_date")
        row.update(url=url, ok=bool(expected) and url == expected, pending=info.get("pending_update_count", 0),
                   last_error=(info.get("last_error_message") or "")[:200],
                   last_error_at=datetime.fromtimestamp(last, timezone.utc).strftime("%d/%m %H:%M") if last else "")
        row["can_fix"] = not row["ok"] and bool(expected)
        out.append(row)
    return out


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """h : store, require, page, check_csrf, runtime, public_url, telegram_factory (routeur d'administration)."""

    @r.post("/erreurs/rebrancher/{slug}")
    def rebrancher(request: Request, slug: str, csrf: str = Form("")):
        """Rebranche le bot du client sur ce service (son adresse a été prise par un autre service, ou effacée)."""
        s = h.require(request)
        h.check_csrf(s, csrf)
        t = h.runtime.store.get_tenant(slug)
        url = _webhook_url(h.public_url, slug)
        token = h.runtime.secret(t, "telegram_bot_token") if t else None
        secret = h.runtime.secret(t, "telegram_webhook_secret") if t else None
        if not (url and token and secret):
            return RedirectResponse("/admin/erreurs", status_code=303)
        try:
            h.telegram_factory(token).set_webhook(url, secret)
        except Exception as err:
            erreurs.record(f"rebranchement du bot ({slug})", RuntimeError(type(err).__name__))
            return RedirectResponse("/admin/erreurs", status_code=303)
        h.store.audit(t.id, f"admin:{s['email']}", "bot_rebranche", "tenant", t.id, {"url": url})
        return RedirectResponse("/admin/erreurs?bot=ok", status_code=303)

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
        return h.page("erreurs", request, s, bots=bots_state(h), ok_bot=request.query_params.get("bot") == "ok",
                      live=erreurs.recent(), audit=audit, audit_err=audit_err,
                      storage=storage, storage_err=storage_err, limit=NEON_FREE_LIMIT, mo=_mo, labels=LABELS)
