"""Assistant « Direction » : les responsables d'un client posent leurs questions sur la flotte en
français dans Telegram, l'agent répond à partir des données du client et de Wialon.

Lecture seule : les outils ne font que lire, toujours dans le cloisonnement du client (RLS). Les
chauffeurs n'y ont pas accès ; l'agent ne l'appelle que pour un contact direction ou référent.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Protocol
from uuid import UUID

from .dashboard import consumption_by_driver, consumption_of
from .deadlines import DOC_LABELS, DocStatus, days_left, document_status
from .extraction import MODEL, Usage
from .maintenance import MaintenanceStatus, maintenance_due
from .models import Tenant, estimated_liters

log = logging.getLogger("falcon_fleet")

MAX_TOKENS = 16000
MAX_STEPS = 8                         # appels au modèle par question, au plus
MAX_PERIOD_DAYS = 92                  # période maximale d'une recherche
MAX_TRIP_DAYS = 31                    # Wialon : messages bruts, période plus courte
HISTORY_TURNS = 3                     # questions précédentes gardées pour « et le mois dernier ? »
HISTORY_TTL = timedelta(minutes=30)
JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")

SYSTEM = """Tu es l'assistant de gestion de flotte d'une entreprise cliente de FALCON (Abidjan). \
Tu réponds aux questions de la direction et des référents flotte, dans Telegram, en français.

Règles :
- Appuie chaque chiffre sur un outil. Si les données manquent (pas de reçu, pas de compteur, \
balise sans données), dis-le simplement au lieu d'estimer.
- Réponds court, comme un message de messagerie : la réponse d'abord, puis au plus quelques lignes \
de détail. Pas de tableau Markdown, pas de titres ; des puces « • » si une liste aide.
- Montants en FCFA avec espaces (125 000 FCFA), dates au format 03/12/2026, consommations en L/100 km.
- Les périodes s'entendent dans le fuseau du client. « Ce mois-ci » va du 1er du mois à aujourd'hui.
- Tu ne peux rien modifier. Pour valider un reçu ou enregistrer une avance, indique les boutons du \
menu en bas de l'écran (« Reçus à vérifier », « Donner une avance ») ou l'espace en ligne.
- Si la question ne porte pas sur la flotte de l'entreprise, réponds en une phrase que tu ne traites \
que les questions sur la flotte."""


def _tool(name: str, description: str, properties: dict, required: list[str] | None = None) -> dict:
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": properties, "required": required or [],
                             "additionalProperties": False}}


_DATE = {"type": "string", "description": "Date au format AAAA-MM-JJ"}
_VEHICLE = {"type": "string", "description": "Libellé ou plaque du véhicule (facultatif : toute la flotte sinon)"}

TOOLS = [
    _tool("flotte", "Véhicules du client : libellé, plaque, chauffeur affecté, compteur connu, référence de "
          "consommation, dernier niveau de carburant relevé sur photo du tableau de bord, et dernière position Wialon (vitesse, heure, coordonnées) quand elle est disponible.", {}),
    _tool("depenses", "Dépenses enregistrées entre deux dates : totaux par catégorie et par véhicule, litres "
          "de carburant, reçus à vérifier, et les dernières lignes.",
          {"debut": _DATE, "fin": _DATE, "vehicule": _VEHICLE}, ["debut", "fin"]),
    _tool("consommation", "Consommation de carburant entre deux dates, calculée plein à plein avec le compteur "
          "lu sur les reçus : L/100 km par véhicule, comparée à la référence, et par chauffeur quand plusieurs "
          "chauffeurs ont fait le plein du même véhicule.",
          {"debut": _DATE, "fin": _DATE}, ["debut", "fin"]),
    _tool("echeances", "Documents (assurance, visite technique, vignette, patente, carte grise, carte de "
          "stationnement) et entretiens à renouveler ou en retard dans les prochains jours.",
          {"jours": {"type": "integer", "description": "Horizon en jours (60 par défaut)"}}),
    _tool("avances", "Avances carburant remises aux chauffeurs et non encore justifiées par des reçus : montant "
          "avancé, justifié, reste à justifier, date de la plus ancienne avance ouverte.", {}),
    _tool("trajets", "Kilomètres parcourus, heures moteur et heures de ralenti mesurés par Wialon entre deux "
          f"dates (au plus {MAX_TRIP_DAYS} jours), par véhicule.",
          {"debut": _DATE, "fin": _DATE, "vehicule": _VEHICLE}, ["debut", "fin"]),
    _tool("incidents", "Incidents et pannes encore ouverts.", {}),
    _tool("affectations", "Historique des affectations chauffeur / véhicule entre deux dates : qui conduisait quel "
          "véhicule, du quand au quand (heure locale), et les prises de poste lues par badge Wialon. Pour « qui "
          "conduisait X le 12/11 ? », demander ce jour-là.",
          {"debut": _DATE, "fin": _DATE, "vehicule": _VEHICLE,
           "chauffeur": {"type": "string", "description": "Nom du chauffeur (facultatif)"}}, ["debut", "fin"]),
    _tool("utilisation", "Taux d'utilisation des véhicules entre deux dates (jours ouvrés roulés sur jours ouvrés "
          "mesurés par Wialon, km) et véhicules au garage (en cours et sur la période).",
          {"debut": _DATE, "fin": _DATE}, ["debut", "fin"]),
    _tool("sinistres", "Sinistres (accidents) survenus entre deux dates : nombre, part responsable, coût, "
          "indemnités, reste à charge, jours au garage, détail par chauffeur et par véhicule, et chaque dossier "
          "(état, responsabilité, assureur).",
          {"debut": _DATE, "fin": _DATE}, ["debut", "fin"]),
]


class FleetSource(Protocol):
    """Lecture des données d'un client (EspaceStore en production)."""

    def vehicle_rows(self, tenant_id: UUID) -> list[dict]: ...
    def driver_rows(self, tenant_id: UUID) -> list[dict]: ...
    def expenses_between(self, tenant_id: UUID, start: date, end: date) -> list[dict]: ...
    def current_documents(self, tenant_id: UUID, vehicle_id: UUID | None = None) -> list: ...
    def maintenance_rows(self, tenant_id: UUID) -> list[dict]: ...
    def balances(self, tenant_id: UUID) -> dict: ...
    def open_incidents(self, tenant_id: UUID) -> list[dict]: ...


class ToolError(ValueError):
    pass


def _n(x) -> float | None:
    return float(x) if x is not None else None


def _r(x, digits: int = 0):
    return None if x is None else round(float(x), digits) if digits else round(float(x))


def _day(e: dict) -> date:
    return e.get("spent_on") or e["created_at"].date()


def _hm(dt, tz) -> str:
    return f"{dt.astimezone(tz):%d/%m/%Y %H:%M}"


@dataclass
class FleetTools:
    """Les outils de l'assistant, pour un client donné."""

    source: FleetSource
    tenant: Tenant
    today: date
    telemetry: object | None = None    # WialonClient : positions() et samples()

    def run(self, name: str, args: dict) -> dict:
        fn = getattr(self, f"t_{name}", None)
        if fn is None or name not in {t["name"] for t in TOOLS}:
            raise ToolError(f"Outil inconnu : {name}")
        return fn(**args)

    # -- aides ---------------------------------------------------------------------------------

    def _period(self, debut: str, fin: str, max_days: int = MAX_PERIOD_DAYS) -> tuple[date, date]:
        try:
            start, end = date.fromisoformat(debut), date.fromisoformat(fin)
        except (TypeError, ValueError):
            raise ToolError("Dates attendues au format AAAA-MM-JJ") from None
        if end < start:
            start, end = end, start
        if (end - start).days > max_days:
            raise ToolError(f"Période trop longue : {max_days} jours au plus")
        return start, end

    def _vehicles(self, vehicule: str | None = None) -> list[dict]:
        rows = [v for v in self.source.vehicle_rows(self.tenant.id) if v.get("active", True)]
        if not vehicule:
            return rows
        key = "".join(ch for ch in vehicule.lower() if ch.isalnum())
        found = [v for v in rows if key in "".join(ch for ch in f"{v['label']} {v.get('plate') or ''}".lower()
                                                   if ch.isalnum())]
        if not found:
            raise ToolError(f"Aucun véhicule ne correspond à « {vehicule} »")
        return found

    # -- outils --------------------------------------------------------------------------------

    def t_flotte(self) -> dict:
        vehicles = self._vehicles()
        drivers: dict = {}
        for d in self.source.driver_rows(self.tenant.id):
            if d.get("active", True) and d.get("vehicle_id"):
                drivers.setdefault(d["vehicle_id"], []).append(d["full_name"])
        positions = {}
        if self.telemetry is not None:
            units = [v["wialon_unit_id"] for v in vehicles if v.get("wialon_unit_id")]
            try:
                positions = self.telemetry.positions(units)
            except Exception as err:   # Wialon indisponible : on répond quand même sans positions
                log.warning("Positions Wialon indisponibles (%s) : %s", self.tenant.slug, err)
        out = []
        for v in vehicles:
            p = positions.get(v.get("wialon_unit_id"))
            out.append({
                "vehicule": v["label"], "plaque": v.get("plate"), "chauffeurs": drivers.get(v["id"], []),
                "compteur_km": _r(v.get("odometer_km")),
                "reference_l_100km": _r(v.get("fuel_reference_l_100km"), 1),
                "carburant_pct": v.get("fuel_level_pct"),
                "carburant_litres_estimes": estimated_liters(v.get("fuel_level_pct"), v.get("tank_capacity_l")),
                "carburant_releve_le": v["fuel_level_at"].astimezone(self.tenant.tz).strftime("%d/%m/%Y %H:%M")
                if v.get("fuel_level_at") else None,
                "position": None if p is None else {
                    "lat": round(p.lat, 5), "lon": round(p.lon, 5), "vitesse_kmh": round(p.speed_kmh),
                    "a_l_arret": p.speed_kmh < 3,
                    "heure": p.at.astimezone(self.tenant.tz).strftime("%d/%m/%Y %H:%M")},
            })
        return {"vehicules": out, "positions_wialon": self.telemetry is not None}

    def t_depenses(self, debut: str, fin: str, vehicule: str | None = None) -> dict:
        start, end = self._period(debut, fin)
        ids = {v["id"] for v in self._vehicles(vehicule)} if vehicule else None
        rows = [e for e in self.source.expenses_between(self.tenant.id, start, end)
                if ids is None or e.get("vehicle_id") in ids]
        counted = [e for e in rows if e["status"] != "rejete"]
        by_cat: dict = {}
        by_vehicle: dict = {}
        for e in counted:
            amount = _n(e.get("amount_fcfa")) or 0
            by_cat[e["category"]] = by_cat.get(e["category"], 0) + amount
            label = e.get("vehicle_label") or "Véhicule non précisé"
            by_vehicle[label] = by_vehicle.get(label, 0) + amount
        return {
            "periode": f"{start:%d/%m/%Y} au {end:%d/%m/%Y}",
            "total_fcfa": round(sum(by_cat.values())),
            "par_categorie_fcfa": {k: round(v) for k, v in sorted(by_cat.items(), key=lambda kv: -kv[1])},
            "par_vehicule_fcfa": {k: round(v) for k, v in sorted(by_vehicle.items(), key=lambda kv: -kv[1])},
            "litres_carburant": _r(sum(_n(e.get("liters")) or 0 for e in counted if e["category"] == "carburant"), 1),
            "nombre_de_recus": len(counted),
            "recus_a_verifier": sum(1 for e in rows if e["status"] == "a_verifier"),
            "recus_rejetes": sum(1 for e in rows if e["status"] == "rejete"),
            "dernieres_lignes": [
                {"date": f"{_day(e):%d/%m/%Y}", "vehicule": e.get("vehicle_label"), "chauffeur": e.get("driver_name"),
                 "categorie": e["category"], "montant_fcfa": _r(e.get("amount_fcfa")), "litres": _r(e.get("liters"), 1),
                 "statut": e["status"]}
                for e in counted[-15:]],
        }

    def t_consommation(self, debut: str, fin: str) -> dict:
        start, end = self._period(debut, fin)
        fuel = [e for e in self.source.expenses_between(self.tenant.id, start - timedelta(days=62), end)
                if e["category"] == "carburant" and e["status"] != "rejete"]
        prior = [e for e in fuel if (e.get("spent_on") or e["created_at"].date()) < start]
        fuel = [e for e in fuel if e not in prior]
        names = {d["id"]: d["full_name"] for d in self.source.driver_rows(self.tenant.id)}
        out = []
        for v in self._vehicles():
            fills = [e for e in fuel if e.get("vehicle_id") == v["id"]]
            if not fills:
                continue
            before = [e for e in prior if e.get("vehicle_id") == v["id"]]
            km, used = consumption_of(fills, before)
            l100 = 100 * used / km if km else None
            ref = _n(v.get("fuel_reference_l_100km"))
            out.append({
                "vehicule": v["label"], "pleins": len(fills),
                "litres_achetes": _r(sum(_n(e.get("liters")) or 0 for e in fills), 1),
                "km_plein_a_plein": _r(km), "l_100km": _r(l100, 1), "reference_l_100km": _r(ref, 1),
                "ecart_pct": round(100 * (l100 - ref) / ref) if (l100 is not None and ref) else None,
                "par_chauffeur": [{"chauffeur": n, "km": _r(k), "litres": _r(lt, 1), "l_100km": _r(c, 1)}
                                  for n, k, lt, c in consumption_by_driver(fills, names, before)],
            })
        return {"periode": f"{start:%d/%m/%Y} au {end:%d/%m/%Y}", "vehicules": out,
                "note": "Il faut au moins deux pleins portant le compteur pour calculer une consommation."}

    def t_echeances(self, jours: int = 60) -> dict:
        horizon = max(1, min(int(jours or 60), 366))
        docs = []
        for d in self.source.current_documents(self.tenant.id):
            status = document_status(d.expires_on, self.today)
            if d.expires_on is None or days_left(d.expires_on, self.today) <= horizon:
                docs.append({"vehicule": d.vehicle_label, "document": DOC_LABELS.get(d.doc_type, d.doc_type),
                             "expire_le": f"{d.expires_on:%d/%m/%Y}" if d.expires_on else None,
                             "jours_restants": days_left(d.expires_on, self.today) if d.expires_on else None,
                             "statut": "expiré" if status == DocStatus.EXPIRE else
                                       "date à saisir" if status == DocStatus.A_SAISIR else "à renouveler"})
        plans = []
        for p in self.source.maintenance_rows(self.tenant.id):
            due = maintenance_due(interval_km=p.get("interval_km"), interval_months=p.get("interval_months"),
                                  last_done_km=_n(p.get("last_done_km")), last_done_on=p.get("last_done_on"),
                                  current_km=_n(p.get("odometer_km")), today=self.today, rules=self.tenant.rules)
            if due.status in (MaintenanceStatus.EN_RETARD, MaintenanceStatus.A_PLANIFIER) or (
                    due.days_left is not None and due.days_left <= horizon):
                plans.append({"vehicule": p["label"], "entretien": p["operation"], "statut": due.status.value,
                              "a_km": _r(due.due_km), "km_restants": _r(due.km_left),
                              "le": f"{due.due_on:%d/%m/%Y}" if due.due_on else None})
        docs.sort(key=lambda d: (d["jours_restants"] is None, d["jours_restants"] or 0))
        return {"horizon_jours": horizon, "documents": docs, "entretiens": plans}

    def t_avances(self) -> dict:
        names = {d["id"]: d["full_name"] for d in self.source.driver_rows(self.tenant.id)}
        out = []
        for driver_id, b in self.source.balances(self.tenant.id).items():
            oldest = min((a.given_on for a, _ in b.open_items), default=None)
            out.append({"chauffeur": names.get(driver_id, "Chauffeur inconnu"), "avance_fcfa": round(b.advanced),
                        "justifie_fcfa": round(b.justified), "reste_a_justifier_fcfa": round(b.remaining),
                        "plus_ancienne_avance_ouverte": f"{oldest:%d/%m/%Y}" if oldest else None})
        out.sort(key=lambda r: -r["reste_a_justifier_fcfa"])
        return {"chauffeurs": out}

    def t_trajets(self, debut: str, fin: str, vehicule: str | None = None) -> dict:
        if self.telemetry is None:
            raise ToolError("Ce client n'a pas de compte Wialon relié")
        from .controls import usage
        start, end = self._period(debut, fin, MAX_TRIP_DAYS)
        tz = self.tenant.tz
        t0 = datetime.combine(start, datetime.min.time(), tz)
        t1 = min(datetime.combine(end + timedelta(days=1), datetime.min.time(), tz), datetime.now(tz))
        out = []
        for v in self._vehicles(vehicule):
            if not v.get("wialon_unit_id"):
                out.append({"vehicule": v["label"], "erreur": "pas de balise Wialon reliée"})
                continue
            try:
                u = usage(self.telemetry.samples(v["wialon_unit_id"], t0, t1))
            except Exception as err:
                log.warning("Trajets Wialon indisponibles (%s, %s) : %s", self.tenant.slug, v["label"], err)
                out.append({"vehicule": v["label"], "erreur": "données Wialon indisponibles"})
                continue
            out.append({"vehicule": v["label"], "km": _r(u.distance_km), "heures_moteur": _r(u.engine_hours, 1),
                        "heures_ralenti": _r(u.idle_hours, 1)})
        return {"periode": f"{start:%d/%m/%Y} au {end:%d/%m/%Y}", "vehicules": out}

    def t_affectations(self, debut: str, fin: str, vehicule: str | None = None, chauffeur: str | None = None) -> dict:
        if not hasattr(self.source, "assignments"):
            raise ToolError("Historique des affectations indisponible")
        start, end = self._period(debut, fin)
        tz = self.tenant.tz
        t0 = datetime.combine(start, datetime.min.time(), tz)
        t1 = datetime.combine(end + timedelta(days=1), datetime.min.time(), tz)
        ids = {v["id"] for v in self._vehicles(vehicule)} if vehicule else None
        who = (chauffeur or "").strip().lower()
        keep = lambda r: (ids is None or r["vehicle_id"] in ids) and (not who or who in r["driver_name"].lower())  # noqa: E731
        rows = [{"vehicule": a["vehicle_label"], "chauffeur": a["driver_name"], "du": _hm(a["started_at"], tz),
                 "au": _hm(a["ended_at"], tz) if a["ended_at"] else "en cours",
                 "debut_estime": a["source"] == "reprise"}
                for a in self.source.assignments(self.tenant.id, t0, t1, self.tenant.timezone) if keep(a)]
        badges = [{"vehicule": b["vehicle_label"], "chauffeur": b["driver_name"], "du": _hm(b["started_at"], tz),
                   "au": _hm(b["ended_at"], tz) if b["ended_at"] else "badge en place"}
                  for b in (self.source.badge_sessions(self.tenant.id, t0, t1)
                            if hasattr(self.source, "badge_sessions") else []) if keep(b)]
        return {"periode": f"{start:%d/%m/%Y} au {end:%d/%m/%Y}", "affectations": rows,
                "prises_de_poste_badge": badges[:60]}

    def t_utilisation(self, debut: str, fin: str) -> dict:
        if not hasattr(self.source, "vehicle_days_between"):
            raise ToolError("Utilisation indisponible")
        from . import utilisation
        start, end = self._period(debut, fin)
        stays = self.source.garage_stays(self.tenant.id, start, end)
        uses, last = utilisation.compute(self.source.vehicle_rows(self.tenant.id),
                                         self.source.vehicle_days_between(self.tenant.id, start, end), stays,
                                         start, end, self.today, self.tenant.rules)
        return {"periode": f"{start:%d/%m/%Y} au {(last or end):%d/%m/%Y}",
                "jours_ouvres": utilisation.workdays_text(self.tenant.rules),
                "taux_flotte_pct": _r(100 * utilisation.fleet_rate(uses)) if utilisation.fleet_rate(uses) is not None else None,
                "vehicules": [{"vehicule": u.label, "taux_pct": _r(100 * u.rate) if u.rate is not None else None,
                               "jours_roules": u.used, "jours_ouvres_mesures": u.measured, "km": _r(u.km),
                               "jours_au_garage": u.garage, "au_garage_aujourdhui": u.at_garage} for u in uses],
                "garage": [{"vehicule": s["vehicle_label"], "motif": utilisation.GARAGE_REASONS.get(s["reason"]),
                            "entree": f"{s['entered_on']:%d/%m/%Y}",
                            "sortie": f"{s['left_on']:%d/%m/%Y}" if s["left_on"] else "toujours au garage",
                            "sortie_prevue": f"{s['expected_out']:%d/%m/%Y}" if s["expected_out"] else None}
                           for s in stays]}

    def t_sinistres(self, debut: str, fin: str) -> dict:
        if not hasattr(self.source, "claims"):
            raise ToolError("Sinistres indisponibles")
        from . import sinistres
        start, end = self._period(debut, fin, max_days=366)
        tz = self.tenant.tz
        claims = self.source.claims(self.tenant.id, datetime.combine(start, datetime.min.time(), tz),
                                    datetime.combine(end + timedelta(days=1), datetime.min.time(), tz))
        s = sinistres.summarize(claims, self.today, tz)
        group = lambda g: {"nom": g.label, "sinistres": g.count, "responsable": g.liable,  # noqa: E731
                           "reste_a_charge_fcfa": _r(g.remaining), "jours_garage": g.garage_days,
                           "dernier": f"{g.last:%d/%m/%Y}"}
        return {"periode": f"{start:%d/%m/%Y} au {end:%d/%m/%Y}", "nombre": s.count, "dossiers_ouverts": s.open,
                "responsables_ou_partages": s.liable, "responsabilite_a_determiner": s.to_settle,
                "avec_blesses": s.injuries, "cout_fcfa": _r(s.cost), "indemnites_fcfa": _r(s.compensation),
                "reste_a_charge_fcfa": _r(s.remaining), "jours_garage": s.garage_days,
                "par_chauffeur": [group(g) for g in s.by_driver], "par_vehicule": [group(g) for g in s.by_vehicle],
                "dossiers": [{"date": _hm(c["occurred_at"], tz), "vehicule": c["vehicle_label"],
                              "chauffeur": c["driver_name"], "lieu": c["location"],
                              "circonstances": (c["description"] or "")[:200],
                              "etat": sinistres.STATUSES[c["status"]],
                              "responsabilite": sinistres.LIABILITY[c["liability"]], "assureur": c["insurer"],
                              "cout_fcfa": _r(sinistres.cost(c)) or None,
                              "reste_a_charge_fcfa": _r(sinistres.remaining(c))} for c in claims[:40]]}

    def t_incidents(self) -> dict:
        labels = {v["id"]: v["label"] for v in self.source.vehicle_rows(self.tenant.id)}
        return {"incidents": [
            {"vehicule": labels.get(i.get("vehicle_id")), "type": i.get("kind"), "description": i.get("description"),
             "depuis": f"{(i.get('occurred_at') or i['created_at']):%d/%m/%Y}", "statut": i.get("status")}
            for i in self.source.open_incidents(self.tenant.id)]}


@dataclass
class Answer:
    text: str
    usage: Usage | None
    tools_used: list[str] = field(default_factory=list)


def _add(total: Usage | None, u: Usage | None) -> Usage | None:
    if u is None:
        return total
    if total is None:
        return u
    return Usage(model=total.model, input_tokens=total.input_tokens + u.input_tokens,
                 output_tokens=total.output_tokens + u.output_tokens,
                 cache_creation_tokens=total.cache_creation_tokens + u.cache_creation_tokens,
                 cache_read_tokens=total.cache_read_tokens + u.cache_read_tokens,
                 fallback=total.fallback or u.fallback)


class FleetAssistant:
    """Répond à une question en laissant le modèle appeler les outils de lecture."""

    def __init__(self, source: FleetSource, client=None, model: str = MODEL):
        if client is None:
            import anthropic
            client = anthropic.Anthropic()
        self.source = source
        self._client = client
        self._model = model
        self._history: dict[tuple, tuple[float, list[dict]]] = {}

    def ask(self, tenant: Tenant, chat_id: int, question: str, *, telemetry=None,
            today: date | None = None) -> Answer:
        today = today or datetime.now(tenant.tz).date()
        tools = FleetTools(self.source, tenant, today, telemetry)
        key = (tenant.id, chat_id)
        seen, past = self._history.get(key, (0.0, []))
        if time.monotonic() - seen > HISTORY_TTL.total_seconds():
            past = []
        header = f"[Aujourd'hui : {JOURS[today.weekday()]} {today:%d/%m/%Y} · entreprise : {tenant.name}]\n"
        messages = past + [{"role": "user", "content": header + question.strip()}]
        total: Usage | None = None
        used: list[str] = []
        text = ""
        for _ in range(MAX_STEPS):
            response = self._client.beta.messages.create(
                model=self._model, max_tokens=MAX_TOKENS,
                system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                tools=TOOLS, messages=messages,
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
                output_config={"effort": "medium"},
            )
            total = _add(total, Usage.of(response, self._model))
            if response.stop_reason == "refusal":
                text = "Je ne peux pas répondre à cette question."
                break
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason != "tool_use":
                text = "\n".join(b.text for b in response.content if b.type == "text").strip()
                break
            results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                used.append(block.name)
                try:
                    payload = tools.run(block.name, dict(block.input or {}))
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": json.dumps(payload, ensure_ascii=False, default=str)})
                except (ToolError, TypeError) as err:
                    results.append({"type": "tool_result", "tool_use_id": block.id, "content": str(err),
                                    "is_error": True})
            messages.append({"role": "user", "content": results})
        else:
            text = "La question demande trop de recherches. Pouvez-vous la préciser (un véhicule, une période) ?"
        if not text:
            text = "Je n'ai pas de réponse à cette question."
        # Pour les questions suivantes, on ne garde que les échanges en texte (pas les données brutes).
        turns = past + [{"role": "user", "content": header + question.strip()}, {"role": "assistant", "content": text}]
        self._history[key] = (time.monotonic(), turns[-2 * HISTORY_TURNS:])
        return Answer(text=text, usage=total, tools_used=used)
