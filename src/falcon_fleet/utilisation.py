"""Taux d'utilisation des véhicules et immobilisations au garage.

Chaque matin, le kilométrage de la veille de chaque véhicule est lu dans Wialon et rangé jour par jour
(table vehicle_days, jour local du client). Un jour compte comme « roulé » au-delà de
rules.utilization_min_km. Le taux d'utilisation d'une période est la part des jours ouvrés
(rules.utilization_workdays, du lundi au samedi par défaut) où le véhicule a roulé ; les jours passés au
garage sont comptés à part, pour distinguer un véhicule inutilisé d'un véhicule indisponible.
"""

from __future__ import annotations

import logging
import threading
import time as clock
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from .controls import usage

log = logging.getLogger("falcon_fleet")

BACKFILL_DAYS = 14        # premier passage : les 14 derniers jours
CHUNK_DAYS = 7            # messages Wialon lus par tranches de 7 jours au plus
PAGE_BACKFILL_DAYS = 31   # relevé lancé depuis l'espace client : tout le mois écoulé
PAGE_RETRY_S = 1800       # après un relevé depuis la page, pas de nouvel essai avant 30 min

GARAGE_REASONS = {"panne": "Panne", "accident": "Accident", "entretien": "Entretien / vidange",
                  "carrosserie": "Carrosserie", "pneus": "Pneus", "autre": "Autre"}
WEEKDAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")


def days(start: date, end: date) -> list[date]:
    """Jours de start à end inclus."""
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def workdays(start: date, end: date, rules) -> list[date]:
    return [d for d in days(start, end) if d.weekday() in rules.utilization_workdays]


def workdays_text(rules) -> str:
    wd = sorted(rules.utilization_workdays)
    if wd and wd == list(range(wd[0], wd[-1] + 1)) and len(wd) > 2:
        return f"du {WEEKDAYS[wd[0]]} au {WEEKDAYS[wd[-1]]}"
    return ", ".join(WEEKDAYS[d] for d in wd) or "aucun jour"


def garage_days(stays: list[dict], start: date, end: date, today: date) -> dict:
    """Jours au garage par véhicule entre start et end inclus : {vehicle_id: set(jours)}. Le jour d'entrée
    compte, le jour de sortie non (le véhicule repart ce jour-là)."""
    out: dict = defaultdict(set)
    for s in stays:
        last = (s["left_on"] - timedelta(days=1)) if s.get("left_on") else today
        lo, hi = max(s["entered_on"], start), min(last, end)
        if lo <= hi:
            out[s["vehicle_id"]].update(days(lo, hi))
    return out


@dataclass
class VehicleUse:
    vehicle_id: object
    label: str
    workdays: int                 # jours ouvrés de la période (jusqu'à hier)
    measured: int                 # jours ouvrés dont Wialon a donné le kilométrage
    used: int                     # jours ouvrés roulés
    garage: int                   # jours ouvrés au garage
    silent: int                   # jours ouvrés sans aucun message de la balise (hors garage)
    other_days_used: int          # jours roulés hors jours ouvrés (dimanche…)
    km: float
    engine_hours: float | None
    rate: float | None            # jours roulés / jours ouvrés mesurés
    available_rate: float | None  # jours roulés / jours ouvrés mesurés hors garage
    at_garage: bool
    has_unit: bool

    @property
    def tone(self) -> str:
        if self.rate is None:
            return "muted"
        return "good" if self.rate >= 0.75 else ("warning" if self.rate >= 0.4 else "critical")


def compute(vehicles: list[dict], rows: list[dict], stays: list[dict], start: date, end: date, today: date,
            rules) -> tuple[list[VehicleUse], date | None]:
    """Utilisation de chaque véhicule actif de start à end (inclus), aujourd'hui exclu (journée en cours).
    Renvoie aussi le dernier jour compté (None si la période ne contient aucun jour écoulé)."""
    last = min(end, today - timedelta(days=1))
    if last < start:
        return [], None
    wd = set(workdays(start, last, rules))
    by_vehicle: dict = defaultdict(dict)
    for r in rows:
        if start <= r["day"] <= last:
            by_vehicle[r["vehicle_id"]][r["day"]] = r
    garage = garage_days(stays, start, last, today)
    open_garage = {s["vehicle_id"] for s in stays if not s.get("left_on")}
    out = []
    for v in vehicles:
        if not v.get("active", True):
            continue
        measured = by_vehicle.get(v["id"], {})
        g = garage.get(v["id"], set()) & wd
        used = {d for d, r in measured.items() if float(r["km"]) >= rules.utilization_min_km}
        measured_wd = {d for d in measured if d in wd}
        silent = {d for d in measured_wd if not measured[d]["messages"]} - g
        engine = [float(r["engine_hours"]) for r in measured.values() if r.get("engine_hours") is not None]
        avail = measured_wd - g
        out.append(VehicleUse(
            vehicle_id=v["id"], label=v["label"], workdays=len(wd), measured=len(measured_wd),
            used=len(used & wd), garage=len(g), silent=len(silent), other_days_used=len(used - wd),
            km=sum(float(r["km"]) for r in measured.values()), engine_hours=sum(engine) if engine else None,
            rate=len(used & wd) / len(measured_wd) if measured_wd else None,
            available_rate=len(used & avail) / len(avail) if avail else None,
            at_garage=v["id"] in open_garage, has_unit=bool(v.get("wialon_unit_id"))))
    return out, last


def fleet_rate(uses: list[VehicleUse]) -> float | None:
    measured = sum(u.measured for u in uses)
    return sum(u.used for u in uses) / measured if measured else None


# -- relevé quotidien Wialon ---------------------------------------------------------------------------

def collect(store, client, tenant, today: date, backfill_days: int = BACKFILL_DAYS) -> int:
    """Range dans vehicle_days le kilométrage de chaque jour écoulé encore inconnu (les `backfill_days`
    derniers jours au plus). Renvoie le nombre de jours enregistrés. Un véhicule en échec (Wialon
    indisponible) est journalisé et retenté le lendemain."""
    yesterday = today - timedelta(days=1)
    since = yesterday - timedelta(days=backfill_days - 1)
    known = store.vehicle_days_known(tenant.id, since)
    tz = tenant.tz
    saved = 0
    for v in store.list_vehicles(tenant.id):
        if not v.wialon_unit_id:
            continue
        missing = [d for d in days(since, yesterday) if (v.id, d) not in known]
        if not missing:
            continue
        try:
            rows = []
            first = missing[0]
            while first <= yesterday:
                chunk_end = min(first + timedelta(days=CHUNK_DAYS - 1), yesterday)
                t0 = datetime.combine(first, time(0), tz)
                t1 = datetime.combine(chunk_end + timedelta(days=1), time(0), tz)
                per_day: dict = defaultdict(list)
                for s in client.samples(v.wialon_unit_id, t0, t1):
                    per_day[s.at.astimezone(tz).date()].append(s)
                for d in days(first, chunk_end):
                    if (v.id, d) in known:
                        continue
                    u = usage(per_day.get(d, []))
                    rows.append({"vehicle_id": v.id, "day": d, "km": round(u.distance_km, 1),
                                 "engine_hours": round(u.engine_hours, 2) if u.engine_hours is not None else None,
                                 "messages": len(per_day.get(d, []))})
                first = chunk_end + timedelta(days=1)
            store.save_vehicle_days(tenant.id, rows)
            saved += len(rows)
        except Exception:
            log.exception("Utilisation Wialon non relevée (%s, %s)", tenant.slug, v.label)
    return saved


def missing_yesterday(store, tenant, today: date) -> bool:
    """Vrai si un véhicule équipé d'une balise n'a pas encore son kilométrage d'hier."""
    yesterday = today - timedelta(days=1)
    known = store.vehicle_days_known(tenant.id, yesterday)
    return any((v.id, yesterday) not in known for v in store.list_vehicles(tenant.id) if v.wialon_unit_id)


_running: set = set()
_running_lock = threading.Lock()


def page_collect(store, client, tenant, today: date, memo: dict) -> bool:
    """Relevé de secours lancé à l'ouverture de l'espace client quand le relevé du matin n'a pas eu lieu.
    Le relevé tourne en arrière-plan (Wialon peut prendre une minute) ; renvoie True tant qu'il est en cours
    ou vient d'être lancé, pour que la page l'annonce."""
    if client is None or not hasattr(store, "vehicle_days_known"):
        return False
    with _running_lock:
        if tenant.id in _running:
            return True
    if not missing_yesterday(store, tenant, today):
        return False
    with _running_lock:
        if tenant.id in _running or clock.monotonic() - memo.get(tenant.id, -PAGE_RETRY_S) < PAGE_RETRY_S:
            return tenant.id in _running
        _running.add(tenant.id)
        memo[tenant.id] = clock.monotonic()

    def run():
        try:
            n = collect(store, client, tenant, today, PAGE_BACKFILL_DAYS)
            log.info("Utilisation : %d jours relevés depuis l'espace client (%s)", n, tenant.slug)
        except Exception:
            log.exception("Relevé d'utilisation depuis l'espace client en échec (%s)", tenant.slug)
        finally:
            with _running_lock:
                _running.discard(tenant.id)

    threading.Thread(target=run, name=f"utilisation-{tenant.slug}", daemon=True).start()
    return True


# -- véhicule stationné : au garage ? ----------------------------------------------------------------

ANSWERS = {"p": "panne", "e": "entretien", "a": "accident", "o": "autre", "n": None}


def idle_streak(by_day: dict, yesterday: date, rules, lookback: int = 31) -> tuple[date | None, int]:
    """Arrêt en cours : premier jour ouvré de l'arrêt et nombre de jours ouvrés sans rouler, en remontant
    depuis hier. Un jour non relevé ou roulé interrompt l'arrêt ; un dimanche à l'arrêt ne compte pas."""
    first, streak, d = None, 0, yesterday
    for _ in range(lookback):
        r = by_day.get(d)
        if r is None or float(r["km"]) >= rules.utilization_min_km:
            break
        if d.weekday() in rules.utilization_workdays:
            first, streak = d, streak + 1
        d -= timedelta(days=1)
    return first, streak


def question(label: str, first: date, streak: int, check_id) -> tuple[str, list]:
    text = (f"🅿️ {label} n'a pas roulé depuis le {first:%d/%m/%Y} ({streak} jours ouvrés). "
            "Est-il au garage ? Choisissez le motif, ou indiquez qu'il est disponible.")
    ref = check_id.hex
    return text, [[("🔧 Panne", f"ga:p:{ref}"), ("🛠 Entretien", f"ga:e:{ref}")],
                  [("💥 Accident", f"ga:a:{ref}"), ("Autre motif", f"ga:o:{ref}")],
                  [("Non, il est disponible", f"ga:n:{ref}")]]


def detect_idle(store, tenant, today: date, sender=None) -> list[str]:
    """Pose la question « au garage ? » aux référents pour chaque véhicule resté à l'arrêt
    rules.garage_idle_workdays jours ouvrés de suite (une seule fois par arrêt). Renvoie les véhicules
    concernés."""
    rules = tenant.rules
    if rules.garage_idle_workdays <= 0:
        return []
    yesterday = today - timedelta(days=1)
    rows = store.vehicle_days_since(tenant.id, yesterday - timedelta(days=31))
    by_vehicle: dict = defaultdict(dict)
    for r in rows:
        by_vehicle[r["vehicle_id"]][r["day"]] = r
    at_garage = store.open_garage_vehicle_ids(tenant.id)
    asked = []
    for v in store.list_vehicles(tenant.id):
        if not v.wialon_unit_id or v.id in at_garage:
            continue
        first, streak = idle_streak(by_vehicle.get(v.id, {}), yesterday, rules)
        if first is None or streak < rules.garage_idle_workdays:
            continue
        check_id = store.garage_check_create(tenant.id, v.id, first, streak)
        if check_id is None:
            continue
        asked.append(v.label)
        text, buttons = question(v.label, first, streak, check_id)
        send = getattr(sender, "send_alert", None) if sender else None
        for chat_id in tenant.referent_chat_ids if sender else []:
            try:
                if send:
                    send(chat_id, text, buttons)
                else:
                    sender.send_message(chat_id, text + " Répondez dans l'espace en ligne, page Garage.")
                store.record_message(tenant.id, channel="telegram", direction="out", chat_id=chat_id,
                                     external_id=None, body=text)
            except Exception:
                log.exception("Question garage non envoyée (%s, %s)", tenant.slug, v.label)
    return asked


def answer(store, tenant, check_id, code: str, actor: str) -> str:
    """Réponse du référent (Telegram ou espace client). Renvoie le message de résultat."""
    if code not in ANSWERS:
        raise ValueError(f"Réponse inconnue : {code}")
    reason = ANSWERS[code]
    chk = store.garage_check_answer(tenant.id, check_id, reason, actor)
    if chk is None:
        return "Cette question a déjà reçu une réponse."
    store.audit(tenant.id, actor, "garage_confirme" if reason else "garage_refuse", "vehicle", chk["vehicle_id"],
                {"depuis": chk["idle_since"].isoformat(), "motif": reason})
    if reason:
        return (f"{chk['vehicle_label']} est enregistré au garage depuis le {chk['idle_since']:%d/%m/%Y} "
                f"({GARAGE_REASONS[reason].lower()}). Pensez à indiquer sa sortie dans l'espace en ligne, page Garage.")
    return f"Noté : {chk['vehicle_label']} est disponible. Je ne redemanderai pas pour cet arrêt."
