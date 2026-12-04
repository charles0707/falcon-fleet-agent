"""Espace client, rubrique « Administratif » : le dossier de chaque véhicule.

Les papiers à échéance (carte grise, assurance, visite technique…) avec leur copie et leur historique,
et toutes les autres pièces (facture d'achat, contrat, constat, procès-verbal, facture de garage…).
Tout le monde consulte ; le rôle Gestion ajoute et archive. Une pièce n'est jamais effacée.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from types import SimpleNamespace
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.datastructures import UploadFile

from .deadlines import DOC_LABELS, document_status
from .espace_gestion import _date
from .files import compress_image

MAX_BYTES = 10 * 1024 * 1024
# Papiers attendus pour tout véhicule ; patente et carte de stationnement dépendent de l'usage.
REQUIRED = ("carte_grise", "assurance", "visite_technique", "vignette")
NO_EXPIRY = {"carte_grise"}
PIECE_KINDS = {
    "facture_achat": "Facture d'achat",
    "contrat": "Contrat (leasing, crédit, location)",
    "constat": "Constat d'accident",
    "proces_verbal": "Procès-verbal, amende",
    "facture_garage": "Facture de garage",
    "photo_sinistre": "Photo d'un sinistre",
    "devis": "Devis de réparation",
    "expertise": "Rapport d'expertise",
    "autre": "Autre pièce",
}
LEVELS = {"EXPIRÉ": "critical", "J-7": "critical", "J-15": "warning", "J-30": "info", "OK": "good"}

MESSAGES = {
    "piece": "Pièce rangée dans le dossier du véhicule.",
    "papier": "Papier enregistré : il remplace le précédent, qui reste dans l'historique.",
    "archive": "Pièce archivée : elle reste consultable dans les pièces archivées.",
    "restaure": "Pièce remise dans le dossier.",
}
ERRORS = {
    "fichier": "Joignez une photo (JPEG, PNG, WebP) ou un PDF de 10 Mo au plus.",
    "intitule": "Donnez un intitulé à la pièce (par exemple « Facture CFAO du 12/03/2024 »).",
    "echeance": "Indiquez la date de fin de validité de ce papier.",
}

DOSSIER = """{% extends "base" %}{% block title %}Administratif{% endblock %}{% block crumb %}Administratif{% endblock %}{% block body %}
{% if not vehicle %}
<div class="pagehead"><div><h1>Dossier administratif</h1><p>tous les papiers de chaque véhicule, rangés au même endroit</p></div></div>
<div class="kpis compact">
<div class="kpi {{ 'good' if complete == rows|length else 'warning' }}"><span class="label">Dossiers complets</span><span class="value">{{ complete }}/{{ rows|length }}</span><span class="sub">carte grise, assurance, visite, vignette</span></div>
<div class="kpi {{ 'warning' if missing else 'good' }}"><span class="label">Papiers manquants</span><span class="value">{{ missing }}</span><span class="sub">à saisir ou à envoyer par le chauffeur</span></div>
<div class="kpi {{ 'info' if no_copy else 'good' }}"><span class="label">Papiers sans copie</span><span class="value">{{ no_copy }}</span><span class="sub">date connue, photo ou PDF à joindre</span></div>
<div class="kpi good"><span class="label">Autres pièces</span><span class="value">{{ pieces }}</span><span class="sub">factures, contrats, constats…</span></div>
</div>
<section class="panel"><div class="panel-head"><h2>Véhicules</h2><span>ouvrez un véhicule pour voir et ajouter ses pièces</span></div>
<div class="tablewrap"><table><thead><tr><th>Véhicule</th><th>Immatriculation</th><th>Papiers attendus</th><th>Manquants</th><th>Copies jointes</th><th>Autres pièces</th><th></th></tr></thead><tbody>
{% for r in rows %}<tr><td><a href="{{ base }}/administratif/{{ r.id }}">{{ r.label }}</a></td><td>{{ r.plate or '—' }}</td>
<td><span class="chip {{ 'good' if not r.missing else 'warning' }}">{{ r.have }}/{{ required|length }}</span></td>
<td class="wrap-text">{{ r.missing|join(', ') or '—' }}</td><td>{{ r.with_file }}/{{ r.docs }}</td><td>{{ r.pieces }}</td>
<td><a class="btn" href="{{ base }}/administratif/{{ r.id }}">Ouvrir le dossier</a></td></tr>{% endfor %}</tbody></table></div>
<p class="note">Les papiers photographiés par les chauffeurs sur Telegram arrivent ici d'eux-mêmes, avec leur copie.</p></section>
{% else %}
<div class="pagehead"><div><h1>{{ vehicle.label }}</h1><p>{{ vehicle.plate or 'immatriculation non saisie' }} · dossier administratif</p></div>
<div class="months"><a class="btn" href="{{ base }}/administratif">‹ Tous les véhicules</a></div></div>
<section class="panel"><div class="panel-head"><h2>Papiers à échéance</h2><span>le plus récent fait foi, les précédents restent dans l'historique</span></div>
<div class="tablewrap"><table><thead><tr><th>Papier</th><th>Numéro</th><th>Valable jusqu'au</th><th>Statut</th><th>Copie</th><th>Historique</th></tr></thead><tbody>
{% for p in papers %}<tr><td>{{ p.label }}</td><td>{{ p.current.number if p.current and p.current.number else '—' }}</td>
<td>{{ p.current.expires_on.strftime('%d/%m/%Y') if p.current and p.current.expires_on else '—' }}</td>
<td><span class="chip {{ p.level }}">{{ p.status }}</span></td>
<td>{% if p.current and p.current.file_key %}{{ viewer(base ~ '/administratif/fichier/doc/' ~ p.current.id, p.current.file_key, p.current.id, 'Voir', p.label ~ ' · ' ~ vehicle.label) }}{% elif p.current %}<span class="chip muted">pas de copie</span>{% else %}—{% endif %}</td>
<td class="wrap-text">{% if p.old %}<details><summary>{{ p.old|length }} précédent{{ 's' if p.old|length > 1 }}</summary><ul class="plain">{% for o in p.old %}<li>{{ 'jusqu\\'au ' ~ o.expires_on.strftime('%d/%m/%Y') if o.expires_on else 'sans échéance' }} · saisi le {{ o.created_at.strftime('%d/%m/%Y') }}{% if o.file_key %} · <a href="{{ base }}/administratif/fichier/doc/{{ o.id }}" target="_blank" rel="noopener">voir</a>{% endif %}</li>{% endfor %}</ul></details>{% else %}—{% endif %}</td></tr>{% endfor %}</tbody></table></div></section>
<section class="panel"><div class="panel-head"><h2>Autres pièces</h2><span>factures, contrats, constats, procès-verbaux…</span></div>
{% if active %}<div class="tablewrap"><table><thead><tr><th>Date</th><th>Type</th><th>Intitulé</th><th>Note</th><th>Ajoutée par</th><th></th></tr></thead><tbody>
{% for p in active %}<tr><td>{{ p.doc_date.strftime('%d/%m/%Y') if p.doc_date else p.created_at.strftime('%d/%m/%Y') }}</td><td>{{ kinds_labels.get(p.kind, p.kind) }}</td><td>{{ p.title }}</td><td class="wrap-text">{{ p.note or '' }}</td><td>{{ p.added_by }}</td>
<td><div class="btns">{{ viewer(base ~ '/administratif/fichier/piece/' ~ p.id, p.file_key, p.id, 'Voir', p.title) }}
{% if user.role == 'gestion' %}<form method="post" action="{{ base }}/administratif/pieces/{{ p.id }}/archiver"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Archiver</button></form>{% endif %}</div></td></tr>{% endfor %}</tbody></table></div>
{% else %}<p class="empty">Aucune autre pièce pour ce véhicule.</p>{% endif %}
{% if archived %}<details><summary>Pièces archivées ({{ archived|length }})</summary><div class="tablewrap"><table><tbody>
{% for p in archived %}<tr><td>{{ p.doc_date.strftime('%d/%m/%Y') if p.doc_date else p.created_at.strftime('%d/%m/%Y') }}</td><td>{{ kinds_labels.get(p.kind, p.kind) }}</td><td>{{ p.title }}</td>
<td><div class="btns">{{ viewer(base ~ '/administratif/fichier/piece/' ~ p.id, p.file_key, p.id, 'Voir', p.title) }}
{% if user.role == 'gestion' %}<form method="post" action="{{ base }}/administratif/pieces/{{ p.id }}/restaurer"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn">Remettre</button></form>{% endif %}</div></td></tr>{% endfor %}</tbody></table></div></details>{% endif %}</section>
{% if user.role == 'gestion' %}<section class="panel"><div class="panel-head"><h2>Ajouter une pièce</h2><span>photo ou PDF, 10 Mo au plus</span></div>
<form method="post" action="{{ base }}/administratif/{{ vehicle.id }}" enctype="multipart/form-data" class="formrow"><input type="hidden" name="csrf" value="{{ csrf }}">
<label>Type<select name="type" required><optgroup label="Papiers à échéance">{% for k, l in doc_labels.items() %}<option value="doc:{{ k }}">{{ l|capitalize }}</option>{% endfor %}</optgroup>
<optgroup label="Autres pièces">{% for k, l in kinds_labels.items() %}<option value="piece:{{ k }}" {{ 'selected' if k == 'facture_achat' }}>{{ l }}</option>{% endfor %}</optgroup></select></label>
<label>Intitulé<input name="title" placeholder="Facture CFAO du 12/03/2024"></label>
<label>Date du document<input name="doc_date" type="date"></label>
<label>Valable jusqu'au (papiers)<input name="expires_on" type="date"></label>
<label>Numéro (facultatif)<input name="number"></label>
<label>Note (facultatif)<input name="note" maxlength="300"></label>
<label>Fichier<input name="file" type="file" accept="image/jpeg,image/png,image/webp,application/pdf" required></label>
<button class="btn primary">Ranger la pièce</button></form>
<p class="note">Un papier à échéance remplace le précédent (qui reste dans l'historique) et relance les alertes sur sa nouvelle date. Les photos sont allégées automatiquement.</p></section>{% endif %}
{% endif %}{% endblock %}"""


def sniff(content: bytes) -> str | None:
    """Type réel du fichier, d'après ses premiers octets (le type annoncé par le navigateur n'est pas fiable)."""
    if content.startswith(b"%PDF-"):
        return "application/pdf"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def _paper_rows(history: list[dict], today: date) -> list[dict]:
    rows = []
    for doc_type, label in DOC_LABELS.items():
        of_type = [d for d in history if d["doc_type"] == doc_type]
        current = next((d for d in of_type if d["status"] == "en_vigueur"), None)
        if current is None:
            status, level = ("À AJOUTER", "warning") if doc_type in REQUIRED else ("FACULTATIF", "muted")
        elif doc_type in NO_EXPIRY:
            status, level = "EN VIGUEUR", "good"
        else:
            status = document_status(current["expires_on"], today).value
            level = LEVELS.get(status, "muted")
        rows.append({"type": doc_type, "label": label.capitalize(), "current": current, "status": status,
                     "level": level, "old": [d for d in of_type if d is not current]})
    return rows


def add_routes(r: APIRouter, h: SimpleNamespace) -> None:
    """Routes de la rubrique Administratif. h : outils du routeur de l'espace (store, tenant_or_404, require,
    check_csrf, page, serve, save)."""
    st = h.store

    def vehicle_or_404(t, vehicle_id: UUID) -> dict:
        v = next((v for v in st.vehicle_rows(t.id) if v["id"] == vehicle_id), None)
        if v is None:
            raise HTTPException(status_code=404)
        return v

    def back(slug: str, vehicle_id, *, ok: str | None = None, err: str | None = None):
        q = f"ok={ok}" if ok else f"err={err}"
        return RedirectResponse(f"/espace/{slug}/administratif/{vehicle_id}?{q}", status_code=303)

    @r.get("/administratif")
    def binder(request: Request, slug: str):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        counts = st.binder_counts(t.id)
        rows = []
        for v in st.vehicle_rows(t.id):
            if not v["active"]:
                continue
            c = counts.get(v["id"], {})
            types = c.get("types", set())
            missing = [DOC_LABELS[k] for k in REQUIRED if k not in types]
            rows.append({"id": v["id"], "label": v["label"], "plate": v["plate"], "missing": missing,
                         "have": len(REQUIRED) - len(missing), "docs": len(types), "with_file": c.get("with_file", 0),
                         "pieces": c.get("pieces", 0)})
        return h.page("dossier", request, t, user, page="administratif", mois="", vehicle=None, rows=rows,
                      required=REQUIRED, complete=sum(1 for x in rows if not x["missing"]),
                      missing=sum(len(x["missing"]) for x in rows),
                      no_copy=sum(x["docs"] - x["with_file"] for x in rows), pieces=sum(x["pieces"] for x in rows))

    @r.get("/administratif/{vehicle_id}")
    def folder(request: Request, slug: str, vehicle_id: UUID):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        v = vehicle_or_404(t, vehicle_id)
        today = datetime.now(t.tz).date()
        pieces = st.vehicle_pieces(t.id, vehicle_id)
        return h.page("dossier", request, t, user, page="administratif", mois="", vehicle=v,
                      papers=_paper_rows(st.vehicle_document_history(t.id, vehicle_id), today),
                      active=[p for p in pieces if not p["archived_at"]],
                      archived=[p for p in pieces if p["archived_at"]],
                      doc_labels=DOC_LABELS, kinds_labels=PIECE_KINDS)

    @r.post("/administratif/{vehicle_id}")
    async def add(request: Request, slug: str, vehicle_id: UUID):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        form = await request.form()
        h.check_csrf(user, str(form.get("csrf", "")))
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        vehicle_or_404(t, vehicle_id)
        text = lambda k: str(form.get(k) or "").strip()  # noqa: E731
        family, _, kind = text("type").partition(":")
        if not ((family == "doc" and kind in DOC_LABELS) or (family == "piece" and kind in PIECE_KINDS)):
            raise HTTPException(status_code=400)
        try:
            doc_date, expires_on = _date(text("doc_date")), _date(text("expires_on"))
        except ValueError:
            return back(slug, vehicle_id, err="date")
        if family == "piece" and not text("title"):
            return back(slug, vehicle_id, err="intitule")
        if family == "doc" and kind not in NO_EXPIRY and expires_on is None:
            return back(slug, vehicle_id, err="echeance")
        upload = form.get("file")
        content = await upload.read(MAX_BYTES + 1) if isinstance(upload, UploadFile) else b""
        media_type = sniff(content)
        if not content or len(content) > MAX_BYTES or media_type is None:
            return back(slug, vehicle_id, err="fichier")
        content, media_type = compress_image(content, media_type)
        key = h.save(t, content, media_type)
        if family == "doc":
            doc_id = st.add_document(t.id, vehicle_id, doc_type=kind, number=text("number")[:60] or None,
                                     expires_on=expires_on, file_key=key)
            st.audit(t.id, user["actor"], "dossier_papier", "vehicle_document", doc_id,
                     {"type": kind, "echeance": expires_on.isoformat() if expires_on else None})
            return back(slug, vehicle_id, ok="papier")
        piece_id = st.add_piece(t.id, vehicle_id, kind=kind, title=text("title")[:120], doc_date=doc_date,
                                note=text("note")[:300] or None, file_key=key, media_type=media_type,
                                added_by=user["full_name"] if not user.get("falcon") else "FALCON")
        st.audit(t.id, user["actor"], "dossier_piece", "vehicle_piece", piece_id, {"type": kind})
        return back(slug, vehicle_id, ok="piece")

    async def archive(request: Request, slug: str, piece_id: UUID, archived: bool):
        t = h.tenant_or_404(slug)
        user = h.require(request, t)
        h.check_csrf(user, str((await request.form()).get("csrf", "")))
        if user["role"] != "gestion":
            raise HTTPException(status_code=403)
        row = st.set_piece_archived(t.id, piece_id, archived)
        if row is None:
            raise HTTPException(status_code=404)
        st.audit(t.id, user["actor"], "dossier_archive" if archived else "dossier_restaure", "vehicle_piece",
                 piece_id, None)
        return back(slug, row["vehicle_id"], ok="archive" if archived else "restaure")

    @r.post("/administratif/pieces/{piece_id}/archiver")
    async def archive_piece(request: Request, slug: str, piece_id: UUID):
        return await archive(request, slug, piece_id, True)

    @r.post("/administratif/pieces/{piece_id}/restaurer")
    async def restore_piece(request: Request, slug: str, piece_id: UUID):
        return await archive(request, slug, piece_id, False)

    @r.get("/administratif/fichier/{family}/{item_id}")
    def file(request: Request, slug: str, family: str, item_id: UUID):
        t = h.tenant_or_404(slug)
        h.require(request, t)
        row = (st.vehicle_document(t.id, item_id) if family == "doc"
               else st.vehicle_piece(t.id, item_id) if family == "piece" else None)
        if not row or not row["file_key"]:
            raise HTTPException(status_code=404)
        return h.serve(t, row["file_key"])


def new_key(slug: str, media_type: str) -> str:
    ext = {"application/pdf": ".pdf", "image/png": ".png", "image/webp": ".webp"}.get(media_type, ".jpg")
    return f"{slug}/dossier/{uuid.uuid4().hex}{ext}"
