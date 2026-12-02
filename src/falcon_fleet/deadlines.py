"""Échéances documentaires : statut et palier d'alerte (J-30, J-15, J-7, puis chaque jour)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum

from .rules import Rules

DOC_LABELS = {
    "carte_grise": "carte grise",
    "assurance": "assurance",
    "visite_technique": "visite technique",
    "vignette": "vignette",
    "patente": "patente",
    "carte_stationnement": "carte de stationnement",
}


class DocStatus(str, Enum):
    A_SAISIR = "À SAISIR"
    EXPIRE = "EXPIRÉ"
    J7 = "J-7"
    J15 = "J-15"
    J30 = "J-30"
    OK = "OK"


def days_left(expires_on: date, today: date) -> int:
    return (expires_on - today).days


def document_status(expires_on: date | None, today: date) -> DocStatus:
    """Même logique que la colonne « Statut » du registre Excel."""
    if expires_on is None:
        return DocStatus.A_SAISIR
    left = days_left(expires_on, today)
    if left < 0:
        return DocStatus.EXPIRE
    if left <= 7:
        return DocStatus.J7
    if left <= 15:
        return DocStatus.J15
    if left <= 30:
        return DocStatus.J30
    return DocStatus.OK


@dataclass(frozen=True)
class AlertDecision:
    stage: str          # clé stockée dans alerts_sent, ex. "J-15" ou "expire:2026-12-02"
    days_left: int
    escalate: bool      # True : chauffeur et Direction en copie


def next_document_alert(
    expires_on: date | None,
    today: date,
    already_sent: set[str],
    rules: Rules = Rules(),
) -> AlertDecision | None:
    """Renvoie l'alerte à envoyer aujourd'hui, ou None.

    Si plusieurs paliers sont franchis d'un coup (document saisi tardivement), seul le plus
    urgent part : on n'envoie pas J-30 et J-15 le même jour.
    Après l'échéance, une alerte par jour jusqu'à réception du nouveau document.
    """
    if expires_on is None:
        return None
    left = days_left(expires_on, today)
    if left < 0:
        stage = f"expire:{today.isoformat()}"
        return None if stage in already_sent else AlertDecision(stage, left, escalate=True)
    reached = [d for d in rules.document_alert_days if left <= d]
    if not reached:
        return None
    most_urgent = min(reached)
    stage = f"J-{most_urgent}"
    if stage in already_sent:
        return None
    return AlertDecision(stage, left, escalate=most_urgent <= rules.document_escalation_days)


def document_alert_text(doc_type: str, vehicle_label: str, expires_on: date, today: date) -> str:
    label = DOC_LABELS.get(doc_type, doc_type)
    left = days_left(expires_on, today)
    when = expires_on.strftime("%d/%m/%Y")
    if left < 0:
        n = -left
        return (f"⚠️ {vehicle_label} : la {label} est expirée depuis {n} jour{'s' if n > 1 else ''} "
                f"(échéance du {when}). Le véhicule ne doit pas circuler sans le nouveau document. "
                f"Envoyez-en la photo ici dès réception.")
    if left == 0:
        return (f"⚠️ {vehicle_label} : la {label} expire aujourd'hui ({when}). "
                f"Envoyez la photo du nouveau document dès réception.")
    return (f"{vehicle_label} : la {label} expire dans {left} jour{'s' if left > 1 else ''}, "
            f"le {when}. Merci de lancer le renouvellement et d'envoyer ici la photo du nouveau document.")
