"""Tableau de bord d'un client : calculs à partir des données de la base, sans accès à la base.

Toutes les valeurs affichées dans l'espace client sont calculées ici, par le code et selon les
règles du client (paliers d'alerte, écart de consommation toléré…), jamais par le modèle.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from .controls import AdvanceBalance
from .deadlines import DOC_LABELS, DocStatus, days_left, document_status
from .maintenance import MaintenanceStatus, maintenance_due, maintenance_next_text
from .bilan_conso import review
from .rules import Rules
from .models import estimated_liters

# Dépenses comptées dans les totaux : enregistrées ou validées (un reçu « à vérifier » ou rejeté
# n'est pas compté tant que le référent ne l'a pas tranché).
COUNTED = ("enregistre", "valide")

# Trois groupes de catégories, dans un ordre fixe (couleur attachée au groupe, jamais au rang).
GROUPS = [
    ("carburant", "Carburant", ("carburant",)),
    ("entretien", "Réparation et entretien", ("reparation", "entretien")),
    ("autres", "Péages, amendes, autres", ("peage", "amende", "autre")),
]
CATEGORY_LABELS = {"carburant": "Carburant", "peage": "Péage", "reparation": "Réparation",
                   "entretien": "Entretien", "amende": "Amende", "autre": "Autre"}
STATUS_LABELS = {"enregistre": "Enregistré", "a_verifier": "À vérifier", "valide": "Validé", "rejete": "Rejeté"}
INCIDENT_LABELS = {"panne": "Panne", "accident": "Accident", "amende": "Amende", "autre": "Incident"}
ODOMETER_SOURCES = {"wialon": "Wialon", "releve": "relevé", "photo": "photo du compteur",
                    "gps": "GPS, compteur en panne"}
MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
          "octobre", "novembre", "décembre"]

# Niveau d'un élément « à traiter », du plus urgent au moins urgent.
LEVELS = {"critical": 0, "warning": 1, "info": 2}
DOC_LEVEL = {DocStatus.EXPIRE: "critical", DocStatus.J7: "critical", DocStatus.J15: "warning",
             DocStatus.J30: "info"}
MAINT_LEVEL = {MaintenanceStatus.EN_RETARD: "critical", MaintenanceStatus.A_PLANIFIER: "warning"}


def fcfa(x: float | None) -> str:
    if x is None:
        return "—"
    return f"{x:,.0f}".replace(",", " ") + " F"


def number(x: float | None, digits: int = 0) -> str:
    if x is None:
        return "—"
    return f"{x:,.{digits}f}".replace(",", " ").replace(".", ",")


DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
KINDS = {"jour": "Jour", "semaine": "Semaine", "mois": "Mois"}


def _short_month_name(d: date) -> str:
    name = MONTHS[d.month - 1]
    return name if len(name) <= 5 else (name[:4] if name.startswith(("janv", "févr", "juil", "sept")) else name[:3]) + "."


@dataclass(frozen=True)
class Month:
    """Période d'analyse du tableau de bord : un mois (par défaut), une semaine (lundi à dimanche) ou un
    jour. Le nom est resté « Month » pour la compatibilité ; `kind` dit laquelle."""
    start: date
    end: date  # inclus
    kind: str = "mois"

    @property
    def key(self) -> str:
        if self.kind == "jour":
            return f"{self.start:%Y-%m-%d}"
        if self.kind == "semaine":
            y, w, _ = self.start.isocalendar()
            return f"{y}-S{w:02d}"
        return f"{self.start:%Y-%m}"

    @property
    def label(self) -> str:
        if self.kind == "jour":
            return f"{DAYS[self.start.weekday()]} {self.start.day} {MONTHS[self.start.month - 1]} {self.start.year}"
        if self.kind == "semaine":
            s, e = self.start, self.end
            first = f"{s.day} {_short_month_name(s)}" if s.month != e.month else str(s.day)
            return f"semaine du {first} au {e.day} {_short_month_name(e)} {e.year}"
        return f"{MONTHS[self.start.month - 1]} {self.start.year}"

    @property
    def nav(self) -> str:
        """Libellé court des boutons précédent / suivant."""
        if self.kind == "jour":
            return f"{DAYS[self.start.weekday()][:3]}. {self.start.day} {_short_month_name(self.start)}"
        if self.kind == "semaine":
            return f"semaine {self.start.isocalendar()[1]}"
        return self.label

    @property
    def short(self) -> str:
        """Libellé d'axe des graphiques et des comparaisons (« nov. », « S48 », « mar. 1 »)."""
        if self.kind == "jour":
            return f"{DAYS[self.start.weekday()][:3]}. {self.start.day}"
        if self.kind == "semaine":
            return f"S{self.start.isocalendar()[1]}"
        return _short_month_name(self.start)

    @property
    def noun(self) -> str:
        return {"jour": "du jour", "semaine": "de la semaine"}.get(self.kind, "du mois")

    @property
    def trend_len(self) -> int:
        return {"jour": 7, "semaine": 8}.get(self.kind, 6)

    @property
    def trend_unit(self) -> str:
        return {"jour": "derniers jours", "semaine": "dernières semaines"}.get(self.kind, "derniers mois")

    @property
    def previous(self) -> "Month":
        return Month.of(self.start - timedelta(days=1), self.kind)

    @property
    def next(self) -> "Month":
        return Month.of(self.end + timedelta(days=1), self.kind)

    def switch(self, kind: str, today: date) -> str:
        """Clé de la période de type `kind` qui contient cette période (ou aujourd'hui si elle est en cours)."""
        return Month.of(min(self.end, today), kind).key

    @classmethod
    def of(cls, d: date, kind: str = "mois") -> "Month":
        if kind == "jour":
            return cls(d, d, "jour")
        if kind == "semaine":
            start = d - timedelta(days=d.weekday())
            return cls(start, start + timedelta(days=6), "semaine")
        start = d.replace(day=1)
        nxt = (start + timedelta(days=32)).replace(day=1)
        return cls(start, nxt - timedelta(days=1))

    @classmethod
    def parse(cls, raw: str | None, today: date) -> "Month":
        """« 2026-11 » (mois), « 2026-S48 » (semaine ISO) ou « 2026-11-30 » (jour) ; une valeur absente,
        illisible ou future donne le mois en cours."""
        raw = raw or ""
        period = None
        try:
            if m := re.fullmatch(r"(\d{4})-(\d{2})", raw):
                if 1 <= int(m[2]) <= 12 and 2000 <= int(m[1]):
                    period = cls.of(date(int(m[1]), int(m[2]), 1))
            elif m := re.fullmatch(r"(\d{4})-S(\d{1,2})", raw):
                if 2000 <= int(m[1]):
                    period = cls.of(date.fromisocalendar(int(m[1]), int(m[2]), 1), "semaine")
            elif m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", raw):
                if 2000 <= int(m[1]):
                    period = cls.of(date(int(m[1]), int(m[2]), int(m[3])), "jour")
        except ValueError:
            period = None
        if period is not None and period.start <= today:
            return period
        return cls.of(today)


@dataclass
class Item:
    level: str
    chip: str
    title: str
    detail: str = ""
    expense_id: object = None  # reçu à vérifier : boutons Valider / Rejeter
    has_photo: bool = False
    photo_key: str | None = None
    incident_id: object = None  # incident : bouton Clore
    plan_id: object = None      # entretien : bouton Fait
    document: tuple | None = None  # (véhicule, type) : saisir le nouveau document
    driver_id: object = None    # avance : voir le chauffeur
    reading_id: object = None   # compteur Wialon à valider : boutons Mettre à jour / Ignorer
    change_id: object = None    # changement de véhicule annoncé : boutons Confirmer / Refuser
    garage_check_id: object = None  # véhicule à l'arrêt : au garage (motif) ou disponible
    claim_id: object = None     # sinistre : ouvrir le dossier


@dataclass
class VehicleRow:
    id: object
    label: str
    plate: str | None
    drivers: str
    odometer: str
    odometer_detail: str
    next_doc: str
    doc_level: str
    doc_chip: str
    maintenance: str
    maint_level: str
    maint_chip: str
    spent: float
    km_month: str
    fuel: str = "—"
    fuel_detail: str = ""
    fuel_level: str = "muted"


def _fuel_cells(v: dict) -> tuple[str, str, str]:
    """Dernier niveau de carburant relevé sur la photo du tableau de bord : texte, date, couleur."""
    pct = v.get("fuel_level_pct")
    if pct is None:
        return "—", "", "muted"
    at = v.get("fuel_level_at")
    liters = estimated_liters(pct, v.get("tank_capacity_l"))
    return (f"{pct} %" + (f" · ≈ {liters:.0f} L" if liters is not None else ""), f"photo, {at:%d/%m/%Y %H:%M}" if at else "photo",
            "critical" if pct <= 15 else "warning" if pct <= 30 else "good")


@dataclass
class Bar:
    label: str
    total: float
    parts: list[tuple[str, str, float, float]]  # (clé, libellé, montant, part de l'échelle en %)


@dataclass
class Consumption:
    label: str
    liters: float
    km: float | None
    l_100km: float | None
    reference: float | None
    gap: float | None
    over: bool
    # (chauffeur, km, litres, L/100 km) quand plusieurs chauffeurs ont fait le plein du véhicule
    drivers: list[tuple[str, float, float, float | None]] = field(default_factory=list)


@dataclass
class Deadline:
    sort_key: tuple
    when: str
    vehicle: str
    what: str
    level: str
    chip: str


@dataclass
class AdvanceRow:
    driver: str
    advanced: float
    justified: float
    remaining: float
    oldest: str
    late: bool


@dataclass
class Kpi:
    """Indicateur de la vue d'ensemble : valeur, contexte, lien vers le détail et niveau d'attention."""
    label: str
    value: str
    sub: str
    href: str
    tone: str = ""            # "", "good", "warning" ou "critical"
    delta: str | None = None  # évolution par rapport au mois précédent
    delta_tone: str = "muted"


@dataclass
class TrendPoint:
    """Un mois de l'historique : dépenses par groupe et consommation moyenne de la flotte."""
    label: str
    groups: dict[str, float]
    total: float
    l_100km: float | None


@dataclass
class Overview:
    month: Month
    today: date
    queue: list[Item] = field(default_factory=list)
    kpis: list[Kpi] = field(default_factory=list)
    spent_text: str = ""
    trend: list[TrendPoint] = field(default_factory=list)
    month_groups: list[tuple[str, str, float]] = field(default_factory=list)
    fleet_l_100km: float | None = None
    vehicles_with_driver: int = 0
    fleet: list[VehicleRow] = field(default_factory=list)
    bars: list[Bar] = field(default_factory=list)
    scale_max: float = 0
    consumption: list[Consumption] = field(default_factory=list)
    deadlines: list[Deadline] = field(default_factory=list)
    advances: list[AdvanceRow] = field(default_factory=list)
    report: list[tuple[str, str, str]] = field(default_factory=list)
    wialon_history: list[dict] = field(default_factory=list)   # compteurs Wialon recalés récemment
    consumption_review: list = field(default_factory=list)   # option bilan mensuel : véhicule par véhicule


ANOMALY_TITLES = {"doublon": "Doublon", "capacite": "Capacité du réservoir", "prix": "Prix au litre",
                  "position": "Position GPS", "sonde": "Sonde carburant",
                  "station_hors_reseau": "Station hors réseau", "station_inconnue": "Station non lue",
                  "jauge": "Jauge avant / après le plein",
                  "compteur_bloque": "Compteur en panne",
                  "jauge_avant_manquante": "Photo de la jauge avant le plein",
                  "jauge_apres_attendue": "Photo de la jauge après le plein"}


def anomaly_text(anomalies) -> str:
    """Contrôles en échec d'un reçu, en une ligne (vide si la pièce est seulement peu lisible)."""
    out = []
    for a in anomalies or []:
        title = ANOMALY_TITLES.get(a.get("code"), a.get("code") or "Contrôle")
        out.append(f"{title} : {a['texte']}" if a.get("texte") else title)
    return " ; ".join(out)


def _f(x) -> float | None:
    return float(x) if x is not None else None


def _expense_day(e: dict) -> date:
    return e["spent_on"] or e["created_at"].date()


def _doc_label(doc_type: str) -> str:
    label = DOC_LABELS.get(doc_type, doc_type)
    return label[:1].upper() + label[1:]


def _nice_max(x: float) -> float:
    """Borne haute lisible de l'échelle (1, 2, 2,5 ou 5 × 10^n)."""
    if x <= 0:
        return 1
    p = 10 ** (len(str(int(x))) - 1)
    for m in (1, 2, 2.5, 5, 10):
        if x <= m * p:
            return m * p
    return 10 * p


def _km(f: dict) -> float | None:
    return float(f["odometer_km"]) if f.get("odometer_km") is not None else None


def _full(f: dict) -> bool:
    """Plein complet, ou non précisé (les reçus enregistrés avant la question comptent comme des pleins)."""
    return f.get("full_tank") is not False


def _fill_key(f: dict):
    return (_expense_day(f), _km(f) if _km(f) is not None else float("inf"))


def fill_intervals(fills: list[dict], before: list[dict] | None = None) -> list[tuple[float, float, dict]]:
    """Intervalles plein à plein : (km parcourus, litres versés, plein de clôture).

    Un intervalle va d'un plein complet portant le compteur au plein complet suivant portant le compteur ;
    ses litres sont ceux versés après le plein de départ, appoints compris, jusqu'au plein d'arrivée inclus.
    Un reçu non précisé (enregistré avant la question « plein complet ? ») sans compteur est ignoré.
    `before` : pleins antérieurs à la période ; le dernier plein complet avec compteur y sert de départ,
    pour que le premier plein de la période ferme un intervalle au lieu d'être perdu."""
    chain: list[dict] = []
    prior = sorted((f for f in before or [] if f.get("liters")), key=_fill_key)
    for i in range(len(prior) - 1, -1, -1):
        if _full(prior[i]) and _km(prior[i]) is not None:
            chain = prior[i:]
            break
    chain += sorted((f for f in fills if f.get("liters")), key=_fill_key)
    out: list[tuple[float, float, dict]] = []
    anchor, liters = None, 0.0
    for f in chain:
        if f.get("full_tank") is None and _km(f) is None:
            continue                      # reçu ancien sans compteur ni précision : ignoré, comme avant
        if anchor is None:
            if _full(f) and _km(f) is not None:
                anchor = f
            continue
        liters += float(f["liters"])
        if not _full(f):
            continue                      # appoint : ses litres vont à l'intervalle en cours
        if _km(f) is None:
            anchor, liters = None, 0.0    # plein complet sans compteur : la chaîne repart au suivant
            continue
        km = _km(f) - _km(anchor)
        if km > 0:
            out.append((km, liters, f))
        anchor, liters = f, 0.0
    return out


def consumption_of(fills: list[dict], before: list[dict] | None = None) -> tuple[float | None, float]:
    """Kilomètres parcourus et litres consommés sur les intervalles plein à plein qui se ferment dans la
    période. Sans `before`, le premier plein de la période sert seulement de départ."""
    intervals = fill_intervals(fills, before)
    if not intervals:
        return None, 0.0
    return sum(k for k, _, _ in intervals), sum(lt for _, lt, _ in intervals)


def consumption_by_driver(fills: list[dict], driver_names: dict,
                          before: list[dict] | None = None) -> list[tuple[str, float, float, float | None]]:
    """Consommation par chauffeur sur un même véhicule : chaque intervalle plein à plein est compté
    au chauffeur qui a fait le plein de clôture (il a roulé avec le carburant de l'intervalle)."""
    sums: dict = {}
    for km, liters, closing in fill_intervals(fills, before):
        name = driver_names.get(closing.get("driver_id"), "Chauffeur inconnu")
        k, l = sums.get(name, (0.0, 0.0))
        sums[name] = (k + km, l + liters)
    if len({f.get("driver_id") for f in fills}) < 2:
        return []
    return sorted(((n, k, l, 100 * l / k if k else None) for n, (k, l) in sums.items()),
                  key=lambda r: -(r[3] or 0))


def fills_before(history: list[dict] | None, vehicle_id, start: date) -> list[dict]:
    """Pleins comptés d'un véhicule antérieurs à la période (départ du premier intervalle)."""
    return [e for e in history or [] if e["status"] in COUNTED and e["category"] == "carburant"
            and e["vehicle_id"] == vehicle_id and _expense_day(e) < start]


def short_month(m: "Month") -> str:
    return m.short


def trend_of(history: list[dict], month: "Month", months: int, group_of: dict) -> list[TrendPoint]:
    """Dépenses comptées par mois et par groupe, et consommation moyenne de la flotte (plein à plein),
    sur les `months` mois qui finissent par `month`."""
    span = [month]
    while len(span) < months:
        span.insert(0, span[0].previous)
    out = []
    for m in span:
        counted = [e for e in history if e["status"] in COUNTED and m.start <= _expense_day(e) <= m.end]
        groups = {key: 0.0 for key, _, _ in GROUPS}
        for e in counted:
            groups[group_of.get(e["category"], "autres")] += _f(e["amount_fcfa"]) or 0
        km_total = used_total = 0.0
        by_vehicle: dict = {}
        for e in counted:
            if e["category"] == "carburant":
                by_vehicle.setdefault(e["vehicle_id"], []).append(e)
        for vid, fills in by_vehicle.items():
            km, used = consumption_of(fills, fills_before(history, vid, m.start))
            if km:
                km_total += km
                used_total += used
        label = short_month(m) + (f" {m.start:%y}" if m.kind == "mois" and m.start.month == 1 else "")
        out.append(TrendPoint(label, groups, sum(groups.values()),
                              100 * used_total / km_total if km_total else None))
    return out


def _delta(current: float, previous: float | None, month: "Month") -> tuple[str | None, str]:
    """Évolution d'un montant par rapport à la période précédente (une hausse de dépenses est signalée)."""
    if previous is None:
        return None, "muted"
    label = short_month(month.previous)
    if not previous:
        return (f"aucune dépense en {label}" if current else None), "muted"
    pct = round(100 * (current - previous) / previous)
    if pct == 0:
        return f"= {label}", "muted"
    return f"{'▲ +' if pct > 0 else '▼ '}{pct} % vs {label}", "warning" if pct > 0 else "good"


def build_overview(*, today: date, month: Month, rules: Rules, vehicles: list[dict], drivers: list[dict],
                   documents: list, plans: list, expenses: list[dict], pending: list[dict],
                   incidents: list[dict], balances: dict, driver_names: dict,
                   previous: list[dict] | None = None, history: list[dict] | None = None,
                   history_months: int | None = None, wialon: list[dict] | None = None,
                   vehicle_changes: list[dict] | None = None) -> Overview:
    o = Overview(month=month, today=today)
    active = [v for v in vehicles if v["active"]]
    labels = {v["id"]: v["label"] for v in vehicles}

    # -- documents et entretiens ---------------------------------------------------------------------
    docs_by_vehicle: dict = {}
    for d in documents:
        docs_by_vehicle.setdefault(d.vehicle_id, []).append(d)
    dues = []
    for p in plans:
        due = maintenance_due(interval_km=p.interval_km, interval_months=p.interval_months,
                              last_done_km=p.last_done_km, last_done_on=p.last_done_on,
                              current_km=p.current_km, today=today, rules=rules)
        dues.append((p, due))

    for d in documents:
        status = document_status(d.expires_on, today)
        level = DOC_LEVEL.get(status)
        what = _doc_label(d.doc_type)
        if level:
            left = days_left(d.expires_on, today)
            if left < 0:
                title = f"{d.vehicle_label} : {what.lower()} expirée depuis {-left} jour{'s' if left < -1 else ''}"
            elif left == 0:
                title = f"{d.vehicle_label} : {what.lower()} expire aujourd'hui"
            else:
                title = f"{d.vehicle_label} : {what.lower()} expire dans {left} jour{'s' if left > 1 else ''}"
            o.queue.append(Item(level, "Expiré" if left < 0 else status.value, title,
                                f"Échéance du {d.expires_on:%d/%m/%Y} · le chauffeur et le référent sont "
                                "relancés par l'assistant jusqu'à réception du nouveau document",
                                document=(d.vehicle_id, d.doc_type)))
        if d.expires_on and days_left(d.expires_on, today) <= 60:
            left = days_left(d.expires_on, today)
            o.deadlines.append(Deadline((0, d.expires_on.toordinal()), f"{d.expires_on:%d/%m/%Y}", d.vehicle_label,
                                        what, level or "muted", "expiré" if left < 0 else f"J-{left}"))

    for p, due in dues:
        level = MAINT_LEVEL.get(due.status)
        nxt = maintenance_next_text(due)
        if level:
            o.queue.append(Item(level, "Entretien", f"{p.vehicle_label} : {p.operation.lower()} "
                                f"{'en retard' if level == 'critical' else 'à planifier'}",
                                f"Échéance {nxt}" if nxt else "", plan_id=p.id))
        soon = (due.km_left is not None and due.km_left <= 2 * rules.maintenance_alert_km) or (
            due.days_left is not None and due.days_left <= 60)
        if soon:
            when = (f"≈ {number(due.km_left)} km" if due.km_left is not None and due.km_left >= 0
                    else f"{due.due_on:%d/%m/%Y}" if due.due_on and (due.km_left is None or due.km_left >= 0)
                    else "dépassé")
            o.deadlines.append(Deadline((1 if level != "critical" else -1, due.days_left or 0,
                                         due.km_left or 0), when, p.vehicle_label, p.operation,
                                        level or "muted", due.status.value.lower()))

    no_docs = [v["label"] for v in active if v["id"] not in docs_by_vehicle]
    if no_docs:
        o.queue.append(Item("info", "À saisir", f"{len(no_docs)} véhicule{'s' if len(no_docs) > 1 else ''} "
                            "sans aucun document enregistré",
                            ", ".join(no_docs[:6]) + (" …" if len(no_docs) > 6 else "")
                            + " · saisissez les échéances ici, ou les chauffeurs envoient la photo à l'assistant",
                            document=(None, None)))

    # -- reçus à vérifier, incidents, avances ---------------------------------------------------------
    for e in pending:
        reasons = anomaly_text(e["anomalies"])
        who = driver_names.get(e["driver_id"], "chauffeur inconnu")
        what = f"{CATEGORY_LABELS.get(e['category'], e['category'])} de {fcfa(_f(e['amount_fcfa']))}"
        if e["vehicle_id"] in labels:
            what += f" pour {labels[e['vehicle_id']]}"
        o.queue.append(Item("warning", "À vérifier", f"{what}, envoyé par {who}",
                            (reasons + " · " if reasons else "") + f"reçu le {_expense_day(e):%d/%m/%Y}",
                            expense_id=e["id"], has_photo=bool(e["receipt_file_key"]),
                            photo_key=e["receipt_file_key"]))

    for c in vehicle_changes or []:   # read_at déjà à l'heure du client
        before = c["vehicle_label"] or "aucun véhicule"
        known = []
        if c["proposed_km"] is not None:
            known.append(f"{c['proposed_label']} à {number(_f(c['proposed_km']))} km")
        if c["vehicle_label"] and c["vehicle_km"] is not None:
            known.append(f"{c['vehicle_label']} à {number(_f(c['vehicle_km']))} km")
        o.queue.append(Item("warning", "Changement de véhicule",
                            f"{c['driver_name'] or 'Un chauffeur'} est passé de {before} à {c['proposed_label']}",
                            f"Compteur photographié à {number(_f(c['odometer_km']))} km"
                            + (f" ({', '.join(known)} au dernier relevé)" if known else "")
                            + f" · relevé du {c['read_at']:%d/%m/%Y à %H:%M}, confirmé par le chauffeur",
                            change_id=c["id"], has_photo=bool(c["file_key"]), photo_key=c["file_key"]))

    for r in wialon or []:   # read_at déjà à l'heure du client
        km, before = _f(r["odometer_km"]), _f(r["wialon_previous_km"])
        if r["wialon_status"] in ("a_valider", "erreur"):
            who = driver_names.get(r["driver_id"], "chauffeur inconnu")
            wialon_text = f"Wialon à {number(before)} km" if before is not None else "Wialon illisible"
            detail = (f"Écart de {number(abs(km - before))} km · " if before is not None and km is not None else "")
            if r["wialon_status"] == "erreur":
                detail = "Wialon a refusé la mise à jour (droits de l'accès Wialon ?) · " + detail
            o.queue.append(Item("warning", "Compteur Wialon",
                                f"{r['vehicle_label']} : compteur photographié à {number(km)} km, {wialon_text}",
                                detail + f"relevé du {r['read_at']:%d/%m/%Y à %H:%M}, envoyé par {who}",
                                reading_id=r["id"], has_photo=bool(r["file_key"]), photo_key=r["file_key"]))
        elif r["wialon_status"] in ("fait", "annule", "ignore"):
            o.wialon_history.append({"id": r["id"], "when": f"{r['read_at']:%d/%m/%Y %H:%M}",
                                     "vehicle": r["vehicle_label"], "km": number(km), "previous": number(before),
                                     "status": r["wialon_status"],
                                     "can_undo": r["wialon_status"] == "fait" and before is not None})

    for i in incidents:
        when = i["occurred_at"] or i["created_at"]
        o.queue.append(Item("critical" if i["kind"] == "accident" else "warning",
                            INCIDENT_LABELS.get(i["kind"], "Incident"),
                            f"{labels.get(i['vehicle_id'], 'Véhicule non précisé')} : "
                            f"{(i['description'] or '').strip()[:140] or INCIDENT_LABELS.get(i['kind'], 'incident')}",
                            f"Signalé le {when:%d/%m/%Y} · {'en cours' if i['status'] == 'en_cours' else 'ouvert'}",
                            incident_id=i["id"]))

    total_remaining = 0.0
    for driver_id, b in balances.items():
        b: AdvanceBalance
        name = driver_names.get(driver_id, "Chauffeur")
        oldest = min((a.given_on for a, _ in b.open_items), default=None)
        late = oldest is not None and (today - oldest).days > rules.advance_justify_days
        total_remaining += b.remaining
        o.advances.append(AdvanceRow(name, b.advanced, min(b.justified, b.advanced), b.remaining,
                                     f"{oldest:%d/%m/%Y} ({(today - oldest).days} j)" if oldest else "—", late))
        if late:
            o.queue.append(Item("warning", "Avance", f"{name} : {fcfa(b.remaining)} d'avance carburant à justifier",
                                f"Plus ancienne avance non justifiée : {oldest:%d/%m/%Y} · relances "
                                "automatiques en cours", driver_id=driver_id))
    o.advances.sort(key=lambda a: -a.remaining)

    o.queue.sort(key=lambda it: LEVELS[it.level])
    o.deadlines.sort(key=lambda d: d.sort_key)

    # -- dépenses du mois ------------------------------------------------------------------------------
    counted = [e for e in expenses if e["status"] in COUNTED]
    by_vehicle: dict = {}
    for e in counted:
        by_vehicle.setdefault(e["vehicle_id"], []).append(e)
    group_of = {cat: key for key, _, cats in GROUPS for cat in cats}
    raw_bars = []
    for vid, rows in by_vehicle.items():
        sums = {key: 0.0 for key, _, _ in GROUPS}
        for e in rows:
            sums[group_of.get(e["category"], "autres")] += _f(e["amount_fcfa"]) or 0
        total = sum(sums.values())
        if total > 0:
            raw_bars.append((labels.get(vid, "Sans véhicule"), total, sums))
    raw_bars.sort(key=lambda b: -b[1])
    o.scale_max = _nice_max(max((b[1] for b in raw_bars), default=0))
    for label, total, sums in raw_bars:
        o.bars.append(Bar(label, total, [(key, name, sums[key], 100 * sums[key] / o.scale_max)
                                         for key, name, _ in GROUPS if sums[key] > 0]))

    total = sum(_f(e["amount_fcfa"]) or 0 for e in counted)
    fuel = [e for e in counted if e["category"] == "carburant"]
    liters = sum(_f(e["liters"]) or 0 for e in fuel)

    # -- consommation (plein à plein, compteur lu sur les reçus) ---------------------------------------
    km_month: dict = {}
    used_month: dict = {}
    fleet_km = fleet_used = 0.0
    over_count = 0
    for v in active:
        fills = [e for e in fuel if e["vehicle_id"] == v["id"]]
        if not fills:
            continue
        before = fills_before(history, v["id"], month.start)
        km, used = consumption_of(fills, before)
        km_month[v["id"]] = km
        used_month[v["id"]] = (km, used)
        if km:
            fleet_km += km
            fleet_used += used
        ref = _f(v["fuel_reference_l_100km"])
        l100 = 100 * used / km if km else None
        gap = (l100 - ref) / ref if (l100 is not None and ref) else None
        o.consumption.append(Consumption(v["label"], sum(_f(e["liters"]) or 0 for e in fills), km, l100, ref, gap,
                                         gap is not None and gap > rules.fuel_gap_ratio,
                                         consumption_by_driver(fills, driver_names, before)))
        if gap is not None and gap > rules.fuel_gap_ratio:
            over_count += 1
            o.queue.append(Item("warning", "Écart", f"{v['label']} consomme {number(l100, 1)} L/100 km, soit "
                                f"{round(gap * 100)} % au-dessus de sa référence ({number(ref, 1)})",
                                f"{len(fills)} pleins en {month.label} · seuil d'alerte : "
                                f"{round(rules.fuel_gap_ratio * 100)} %"))
    if rules.monthly_consumption_review:   # option : comparaison aux véhicules du même modèle
        o.consumption_review = review(active, used_month, rules)
        for r in o.consumption_review:
            if r.model_gap is not None and r.model_gap > rules.model_gap_ratio:
                o.queue.append(Item("warning", "Écart modèle", f"{r.label} consomme {number(r.l_100km, 1)} L/100 km, "
                                    f"soit {round(r.model_gap * 100)} % de plus que les autres {r.model} "
                                    f"({number(r.model_avg, 1)})",
                                    f"{month.label} · des petits prélèvements répétés peuvent expliquer l'écart"))
    o.queue.sort(key=lambda it: LEVELS[it.level])

    # -- parc ------------------------------------------------------------------------------------------
    names_by_vehicle: dict = {}
    for d in drivers:
        if d["active"] and d["vehicle_id"]:
            names_by_vehicle.setdefault(d["vehicle_id"], []).append(d["full_name"])
    worst_maint: dict = {}
    for p, due in dues:
        rank = {MaintenanceStatus.EN_RETARD: 0, MaintenanceStatus.A_PLANIFIER: 1, MaintenanceStatus.OK: 2,
                MaintenanceStatus.A_SAISIR: 3}[due.status]
        if p.vehicle_id not in worst_maint or rank < worst_maint[p.vehicle_id][0]:
            worst_maint[p.vehicle_id] = (rank, p, due)
    spent_by_vehicle = {vid: sum(_f(e["amount_fcfa"]) or 0 for e in rows) for vid, rows in by_vehicle.items()}
    for v in active:
        docs = sorted(docs_by_vehicle.get(v["id"], []), key=lambda d: d.expires_on or date.max)
        if docs:
            st = document_status(docs[0].expires_on, today)
            next_doc, doc_level, doc_chip = _doc_label(docs[0].doc_type), DOC_LEVEL.get(st, "good"), st.value
            if st == DocStatus.A_SAISIR:
                doc_level = "muted"
        else:
            next_doc, doc_level, doc_chip = "Aucun document", "muted", "À SAISIR"
        if v["id"] in worst_maint:
            _, p, due = worst_maint[v["id"]]
            maint = p.operation
            maint_level = {MaintenanceStatus.EN_RETARD: "critical", MaintenanceStatus.A_PLANIFIER: "warning",
                           MaintenanceStatus.OK: "good"}.get(due.status, "muted")
            maint_chip = due.status.value
        else:
            maint, maint_level, maint_chip = "Aucun plan", "muted", "À SAISIR"
        odo = _f(v["odometer_km"])
        detail = ODOMETER_SOURCES.get(v["odometer_source"], "")
        if v["odometer_at"]:
            detail += f", {v['odometer_at']:%d/%m/%Y}" if detail else f"{v['odometer_at']:%d/%m/%Y}"
        o.fleet.append(VehicleRow(v["id"], v["label"], v["plate"], ", ".join(names_by_vehicle.get(v["id"], []))
                                  or "Aucun", number(odo) if odo is not None else "—", detail, next_doc, doc_level,
                                  doc_chip, maint, maint_level, maint_chip, spent_by_vehicle.get(v["id"], 0.0),
                                  number(km_month[v["id"]]) if km_month.get(v["id"]) else "—",
                                  *_fuel_cells(v)))

    # -- indicateurs et rapport -------------------------------------------------------------------------
    soon = [d for d in documents if d.expires_on and 0 <= days_left(d.expires_on, today) <= 30]
    expired = [d for d in documents if d.expires_on and days_left(d.expires_on, today) < 0]
    under7 = [d for d in soon if days_left(d.expires_on, today) <= 7]
    o.spent_text = fcfa(total)
    o.vehicles_with_driver = sum(1 for v in active if v["id"] in names_by_vehicle)
    fuel_cost = sum(_f(e["amount_fcfa"]) or 0 for e in fuel)
    if previous is None and history is not None:
        p = month.previous
        previous = [e for e in history if p.start <= _expense_day(e) <= p.end]
    prev_total = prev_fuel = None
    if previous is not None:
        prev_counted = [e for e in previous if e["status"] in COUNTED]
        prev_total = sum(_f(e["amount_fcfa"]) or 0 for e in prev_counted)
        prev_fuel = sum(_f(e["amount_fcfa"]) or 0 for e in prev_counted if e["category"] == "carburant")
    late_adv = sum(1 for a in o.advances if a.late)
    open_adv = sum(1 for a in o.advances if a.remaining > 0)
    urgent = sum(1 for it in o.queue if it.level == "critical")
    renew = len(soon) + len(expired)
    plural = lambda n: "s" if n > 1 else ""  # noqa: E731
    o.kpis = [
        Kpi(f"Dépenses {month.noun}", fcfa(total), f"{len(counted)} pièce{plural(len(counted))} comptée"
            f"{plural(len(counted))}", "depenses", "", *_delta(total, prev_total, month)),
        Kpi("Carburant", fcfa(fuel_cost), f"{number(liters)} L achetés", "consommation", "",
            *_delta(fuel_cost, prev_fuel, month)),
        Kpi("Consommation", f"{number(100 * fleet_used / fleet_km, 1)} L/100" if fleet_km else "—",
            (f"{over_count} véhicule{plural(over_count)} au-dessus de la référence" if over_count
             else "aucun écart au-dessus du seuil") if fleet_km else "il faut deux pleins avec compteur",
            "consommation", "warning" if over_count else ("good" if fleet_km else "")),
        Kpi("Documents", str(renew),
            "à renouveler sous 30 jours" + "".join(x for x in (f" · {len(expired)} expiré{plural(len(expired))}"
                                                               if expired else "",
                                                               f" · {len(under7)} sous 7 j" if under7 else "") if x),
            "echeances", "critical" if (expired or under7) else ("warning" if soon else "good")),
        Kpi("Avances", fcfa(total_remaining),
            f"à justifier · {open_adv} chauffeur{plural(open_adv)}" + (f", {late_adv} en retard" if late_adv else ""),
            "avances", "warning" if late_adv else ""),
        Kpi("À traiter", str(len(o.queue)),
            f"{urgent} urgente{plural(urgent)} · {len(pending)} reçu{plural(len(pending))} à vérifier",
            "alertes", "critical" if urgent else ("warning" if o.queue else "good")),
    ]
    group_totals = {key: 0.0 for key, _, _ in GROUPS}
    for e in counted:
        group_totals[group_of.get(e["category"], "autres")] += _f(e["amount_fcfa"]) or 0
    o.month_groups = [(key, name, group_totals[key]) for key, name, _ in GROUPS]
    o.fleet_l_100km = 100 * fleet_used / fleet_km if fleet_km else None
    if history is not None:
        o.trend = trend_of(history, month, history_months or month.trend_len, group_of)
    with_photo = sum(1 for e in counted if e["receipt_file_key"])
    top = max(raw_bars, key=lambda b: b[1], default=None)
    o.report = [(f"Total {month.label}", fcfa(total), "dépenses enregistrées ou validées")]
    for key, name, _ in GROUPS:
        o.report.append((name, fcfa(group_totals[key]),
                         f"{round(100 * group_totals[key] / total)} % du total" if total else "—"))
    o.report.append(("Pièces justificatives", f"{round(100 * with_photo / len(counted))} %" if counted else "—",
                     "des dépenses ont leur photo"))
    o.report.append(("Véhicule le plus coûteux", top[0] if top else "—", fcfa(top[1]) if top else ""))
    if rules.monthly_consumption_review:
        flagged = [r for r in o.consumption_review if r.reasons]
        o.report.append(("Consommation hors norme", str(len(flagged)) if o.consumption_review else "—",
                         ", ".join(r.label for r in flagged[:3]) + (" …" if len(flagged) > 3 else "")
                         if flagged else "par rapport à la référence et au modèle"))
    return o
