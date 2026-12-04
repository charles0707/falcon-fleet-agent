"""Sinistres : dossier de chaque accident, du signalement à l'indemnisation, et indicateurs.

Un accident signalé par un chauffeur ouvre un dossier (table claims). Le chauffeur répond par boutons
sur Telegram (tiers impliqué, blessés, constat) puis envoie ses photos, rangées dans le dossier ; le
référent complète le reste dans l'espace client. Les indicateurs (nombre, part responsable, coût,
reste à charge, immobilisation) se lisent par chauffeur et par véhicule.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

STATUSES = {"ouvert": "Ouvert", "declare": "Déclaré à l'assureur", "expertise": "En expertise",
            "reparation": "En réparation", "indemnise": "Indemnisé", "clos": "Clos"}
STATUS_LEVEL = {"ouvert": "warning", "declare": "info", "expertise": "info", "reparation": "info",
                "indemnise": "good", "clos": "muted"}
LIABILITY = {"a_determiner": "À déterminer", "responsable": "Responsable", "non_responsable": "Non responsable",
             "partage": "Partagée"}
REPORTS = {"amiable": "Constat amiable", "police": "Constat de police", "aucun": "Aucun constat"}
PIECE_KINDS = {"photo_sinistre": "Photo des dégâts", "constat": "Constat", "devis": "Devis",
               "facture_garage": "Facture de garage", "expertise": "Rapport d'expertise", "autre": "Autre pièce"}
PHOTO_HOURS = 6        # après le signalement, les photos du chauffeur vont au dossier pendant 6 h


def remaining(c: dict) -> float | None:
    """Reste à charge : réparations et autres frais, moins l'indemnité reçue (None si aucun coût connu)."""
    cost = float(c.get("repair_cost_fcfa") or 0) + float(c.get("other_cost_fcfa") or 0)
    if not cost and c.get("repair_cost_fcfa") is None and c.get("other_cost_fcfa") is None:
        return None
    return max(cost - float(c.get("compensation_fcfa") or 0), 0.0)


def cost(c: dict) -> float:
    return float(c.get("repair_cost_fcfa") or 0) + float(c.get("other_cost_fcfa") or 0)


@dataclass
class Group:
    key: object
    label: str
    count: int = 0
    liable: int = 0
    cost: float = 0.0
    remaining: float = 0.0
    garage_days: int = 0
    last: date | None = None


@dataclass
class Summary:
    count: int = 0
    open: int = 0
    liable: int = 0
    to_settle: int = 0                 # responsabilité à déterminer
    injuries: int = 0
    cost: float = 0.0
    compensation: float = 0.0
    remaining: float = 0.0
    garage_days: int = 0
    by_driver: list[Group] = field(default_factory=list)
    by_vehicle: list[Group] = field(default_factory=list)

    @property
    def liable_rate(self) -> float | None:
        known = self.count - self.to_settle
        return self.liable / known if known else None


def summarize(claims: list[dict], today: date, tz=None) -> Summary:
    """Indicateurs d'une liste de sinistres (déjà filtrée sur la période) ; tz : fuseau du client."""
    s = Summary()
    drivers: dict = {}
    vehicles: dict = {}
    for c in claims:
        s.count += 1
        s.open += c["status"] not in ("indemnise", "clos")
        liable = c["liability"] in ("responsable", "partage")
        s.liable += liable
        s.to_settle += c["liability"] == "a_determiner"
        s.injuries += bool(c.get("injuries"))
        s.cost += cost(c)
        s.compensation += float(c.get("compensation_fcfa") or 0)
        s.remaining += remaining(c) or 0
        days = garage_days(c, today)
        s.garage_days += days
        for groups, key, label in ((drivers, c.get("driver_id"), c.get("driver_name") or "Chauffeur non identifié"),
                                   (vehicles, c.get("vehicle_id"), c.get("vehicle_label") or "Véhicule non précisé")):
            g = groups.setdefault(key, Group(key, label))
            g.count += 1
            g.liable += liable
            g.cost += cost(c)
            g.remaining += remaining(c) or 0
            g.garage_days += days
            at = c["occurred_at"]
            day = (at.astimezone(tz) if tz and at.tzinfo else at).date() if isinstance(at, datetime) else at
            g.last = max(g.last, day) if g.last else day
    order = lambda g: (-g.count, -g.remaining, g.label)  # noqa: E731
    s.by_driver = sorted(drivers.values(), key=order)
    s.by_vehicle = sorted(vehicles.values(), key=order)
    return s


def garage_days(c: dict, today: date) -> int:
    if not c.get("garage_entered_on"):
        return 0
    end = c.get("garage_left_on") or today
    return max(1, (end - c["garage_entered_on"]).days + (0 if c.get("garage_left_on") else 1))


# -- questions au chauffeur (Telegram) -------------------------------------------------------------------

QUESTIONS = {
    "tiers": ("Un autre véhicule, un piéton ou un bien (mur, poteau…) est-il touché ?",
              [[("Oui", "sq:to:{ref}"), ("Non", "sq:tn:{ref}")]]),
    "blesses": ("Y a-t-il des blessés ?", [[("Oui", "sq:bo:{ref}"), ("Non", "sq:bn:{ref}")]]),
    "constat": ("Un constat a-t-il été fait ?",
                [[("Constat amiable", "sq:ca:{ref}"), ("Police", "sq:cp:{ref}")], [("Aucun", "sq:cn:{ref}")]]),
}
STEP_OF_FIELD = {"third_party": "tiers", "injuries": "blesses", "report": "constat"}
ANSWERS = {   # code → (champ, valeur, étape suivante)
    "to": ("third_party", True, "blesses"), "tn": ("third_party", False, "blesses"),
    "bo": ("injuries", True, "constat"), "bn": ("injuries", False, "constat"),
    "ca": ("report", "amiable", "photos"), "cp": ("report", "police", "photos"), "cn": ("report", "aucun", "photos"),
}
PHOTOS_TEXT = ("Merci. Envoyez maintenant les photos des dégâts (plusieurs angles) et du constat s'il y en a "
               "un, puis écrivez le lieu de l'accident. Elles seront rangées dans le dossier du sinistre.")


def question(step: str, claim_id) -> tuple[str, list]:
    text, rows = QUESTIONS[step]
    return text, [[(label, data.format(ref=claim_id.hex)) for label, data in row] for row in rows]


def photo_window(now: datetime) -> datetime:
    return now - timedelta(hours=PHOTO_HOURS)


def driver_summary(c: dict) -> str:
    """Réponses du chauffeur, pour le référent."""
    parts = []
    if c.get("third_party") is not None:
        parts.append("tiers impliqué" if c["third_party"] else "pas de tiers")
    if c.get("injuries") is not None:
        parts.append("BLESSÉS" if c["injuries"] else "pas de blessé")
    if c.get("report"):
        parts.append(REPORTS[c["report"]].lower())
    return ", ".join(parts)


def by_year(claims: list[dict], year: int, tz) -> list[dict]:
    return [c for c in claims if c["occurred_at"].astimezone(tz).year == year]


def monthly(claims: list[dict], year: int, tz) -> list[tuple[str, int]]:
    counts: dict = defaultdict(int)
    for c in claims:
        counts[c["occurred_at"].astimezone(tz).month] += 1
    names = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")
    return [(names[m - 1], counts.get(m, 0)) for m in range(1, 13)]
