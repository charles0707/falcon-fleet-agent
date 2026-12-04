"""Invitation à l'espace client : un seul lien à envoyer (WhatsApp, e-mail), où la personne choisit
son mot de passe puis active ses alertes Telegram. Aucun mot de passe provisoire à transmettre."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from urllib.parse import quote

from .vault import hash_password

# Utilisateurs de l'espace client (le compte administrateur FALCON reste à 12 caractères). Le blocage
# après échecs répétés à la connexion protège contre les essais en série.
CLIENT_MIN_PASSWORD = 8

ROLE_LABELS = {"lecture": "Consultation", "gestion": "Gestion"}


def unusable_password_hash() -> str:
    """Empreinte d'un mot de passe que personne ne connaît : le compte ne s'ouvre que par l'invitation."""
    return hash_password(secrets.token_urlsafe(32))


def invite_url(base_url: str | None, slug: str, code: str) -> str:
    return f"{(base_url or '').rstrip('/')}/espace/{slug}/invitation/{code}"


def invite_message(full_name: str, tenant_name: str, role: str, url: str) -> str:
    first = full_name.split()[0] if full_name.split() else full_name
    return (f"Bonjour {first},\n"
            f"Votre accès au tableau de bord de la flotte {tenant_name} est prêt "
            f"(rôle {ROLE_LABELS.get(role, role)}).\n"
            f"Ouvrez ce lien pour choisir votre mot de passe (valable 7 jours, une seule fois) :\n{url}")


def whatsapp_link(text: str) -> str:
    """Ouvre WhatsApp avec le message prêt : la personne choisit le destinataire, rien n'est envoyé d'ici."""
    return "https://wa.me/?text=" + quote(text, safe="")


def invite_view(user: dict, tenant, base_url: str | None) -> dict | None:
    """Lien, message et bouton WhatsApp d'une invitation en cours, ou None."""
    code = user.get("invite_code")
    if not code:
        return None
    expires = user.get("invite_expires_at")
    if expires is not None and expires <= datetime.now(timezone.utc):
        return {"expired": True}
    url = invite_url(base_url, tenant.slug, code)
    text = invite_message(user["full_name"], tenant.name, user["role"], url)
    return {"expired": False, "url": url, "text": text, "whatsapp": whatsapp_link(text), "expires": user.get("invite_expires_at")}
