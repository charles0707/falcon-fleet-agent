"""Tâches planifiées : alertes documentaires et de maintenance, à lancer chaque matin (8 h)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from .controls import advance_balance, advance_reminder_stage, check_consumption, usage
from .deadlines import document_alert_text, next_document_alert
from .maintenance import MaintenanceStatus, maintenance_due
from .models import Tenant
from . import badges_wialon, erreurs, geocode, stations, utilisation
from .store import Store


@dataclass
class SentAlert:
    tenant: str
    kind: str
    ref: str
    stage: str
    recipients: int


log = logging.getLogger("falcon_fleet")


class Sender:
    def send_message(self, chat_id: int, text: str) -> dict: ...


def _send(store: Store, sender: Sender, tenant: Tenant, chat_id: int, text: str) -> None:
    sender.send_message(chat_id, text)
    store.record_message(tenant.id, channel="telegram", direction="out", chat_id=chat_id,
                         external_id=None, body=text)


def workdays_between(start: date, end: date) -> int:
    """Nombre de jours ouvrés (lundi-vendredi) après `start`, jusqu'à `end` inclus."""
    n, d = 0, start
    while d < end:
        d += timedelta(days=1)
        n += d.weekday() < 5
    return n


DAILY_HOUR = 8   # heure locale du client à partir de laquelle la tournée du jour peut partir


def in_daily_window(tenant: Tenant, now: datetime) -> bool:
    """La tournée part à partir de 8 h et dans les heures où l'on peut écrire aux chauffeurs
    (rules.driver_contact_start / driver_contact_end) : jamais de relance chauffeur la nuit."""
    rules = tenant.rules
    start = max(time(DAILY_HOUR), rules.driver_contact_start)
    return start <= now.time().replace(tzinfo=None) < rules.driver_contact_end


def _tour(store: Store, senders: dict[str, Sender], tenant: Tenant, today: date,
          telemetry: dict | None) -> list[SentAlert]:
    """Tournée du jour d'un client : relevés Wialon, alertes, relances, bilans, question « au garage ? »."""
    report: list[SentAlert] = []
    source = (telemetry or {}).get(tenant.slug)
    if source is not None and hasattr(store, "vehicle_days_known"):
        # Taux d'utilisation : kilométrage des jours écoulés, même sans canal d'alerte configuré.
        try:
            utilisation.collect(store, source, tenant, today)
        except Exception as err:
            erreurs.record("tournée du jour", err)
            log.exception("Relevé d'utilisation en échec pour le client %s", tenant.slug)
        if hasattr(source, "driver_bindings") and hasattr(store, "badge_links"):
            try:
                badges_wialon.sync(store, source, tenant)
            except Exception as err:
                erreurs.record("tournée du jour", err)
                log.exception("Badges Wialon non synchronisés pour le client %s", tenant.slug)
    if hasattr(store, "fuel_to_locate"):
        # Lieu des pleins : position Wialon des pleins qui n'en ont pas, adresse OpenStreetMap (aussi sans Wialon).
        try:
            stations.locate_pending(store, source, geocode.default(), tenant)
        except Exception as err:
            erreurs.record("tournée du jour", err)
            log.exception("Lieu des pleins non complété pour le client %s", tenant.slug)
    sender = senders.get(tenant.slug)
    if sender is None:
        return report
    try:
        report += _tenant_alerts(store, sender, tenant, today)
    except Exception as err:
        erreurs.record("tournée du jour", err)
        log.exception("Alertes du jour en échec pour le client %s", tenant.slug)
    try:
        report += _advance_reminders(store, sender, tenant, today)
    except Exception as err:
        erreurs.record("tournée du jour", err)
        log.exception("Relances des avances en échec pour le client %s", tenant.slug)
    try:
        report += _fuel_recap(store, sender, tenant, today)
    except Exception as err:
        erreurs.record("tournée du jour", err)
        log.exception("Récapitulatif des pleins en échec pour le client %s", tenant.slug)
    try:
        report += _monthly_consumption(store, sender, tenant, today)
    except Exception as err:
        erreurs.record("tournée du jour", err)
        log.exception("Bilan mensuel de consommation en échec pour le client %s", tenant.slug)
    if source is not None and hasattr(store, "garage_checks_pending"):
        try:
            for label in utilisation.detect_idle(store, tenant, today, sender):
                report.append(SentAlert(tenant.slug, "garage", label, "question", len(tenant.referent_chat_ids)))
        except Exception as err:
            erreurs.record("tournée du jour", err)
            log.exception("Détection des véhicules à l'arrêt en échec pour le client %s", tenant.slug)
    if source is not None:
        try:
            report += _consumption_review(store, sender, tenant, today, source)
        except Exception as err:
            erreurs.record("tournée du jour", err)
            log.exception("Bilan de consommation en échec pour le client %s", tenant.slug)
    return report


def run_daily_alerts(store: Store, senders: dict[str, Sender], today: date | None = None,
                     telemetry: dict | None = None, once: str | None = None) -> list[SentAlert]:
    """Envoie les alertes du jour pour chaque client disposant d'un canal configuré.

    Sans date imposée, chaque client est traité à sa date locale (son fuseau horaire).
    Une alerte ou un client en échec est journalisé et n'empêche pas les suivants.
    Avec `once` (origine du déclenchement), chaque client n'a qu'une tournée par jour, dans la plage
    in_daily_window : tâche planifiée, commande `daily` et rattrapage à la première visite ne se doublent pas.
    """
    report: list[SentAlert] = []
    forced = today
    for tenant in store.list_tenants():
        now = datetime.now(tenant.tz)
        today = forced or now.date()
        claimed = once is not None and hasattr(store, "claim_daily_run")
        if claimed:
            if forced is None and not in_daily_window(tenant, now):
                continue
            if not store.claim_daily_run(tenant.id, today, once):
                continue
            log.info("Tournée du jour lancée pour %s (%s)", tenant.slug, once)
        report += _tour(store, senders, tenant, today, telemetry)
        if claimed:
            # Une tournée interrompue (service arrêté en cours de route) reste « commencée » : elle sera
            # relancée au bout d'une heure ; chaque alerte est déjà marquée envoyée, rien n'est doublé.
            store.finish_daily_run(tenant.id, today)
    return report


def _tenant_alerts(store: Store, sender: Sender, tenant: Tenant, today: date) -> list[SentAlert]:
    report: list[SentAlert] = []
    rules = tenant.rules

    for doc in store.current_documents(tenant.id):
        try:
            decision = next_document_alert(doc.expires_on, today,
                                           store.alerts_sent(tenant.id, "document", doc.id), rules)
            if decision is None:
                continue
            text = document_alert_text(doc.doc_type, doc.vehicle_label, doc.expires_on, today)
            recipients = list(tenant.referent_chat_ids)
            if decision.escalate:
                recipients += tenant.direction_chat_ids
                # Les chauffeurs ne reçoivent pas plus de N messages d'initiative par jour.
                recipients += [c for c in doc.driver_chat_ids
                               if store.count_messages_out_today(tenant.id, c, today)
                               < rules.max_driver_messages_per_day]
            recipients = list(dict.fromkeys(recipients))
            if not recipients:
                log.warning("Alerte %s non envoyée (%s) : aucun destinataire configuré", doc.vehicle_label, tenant.slug)
                continue  # non marquée : elle partira dès qu'un contact sera configuré
            for chat_id in recipients:
                _send(store, sender, tenant, chat_id, text)
            store.mark_alert_sent(tenant.id, "document", doc.id, decision.stage)
            store.audit(tenant.id, "agent", "alerte_document", "vehicle_document", doc.id,
                        {"stage": decision.stage, "destinataires": len(recipients)})
            report.append(SentAlert(tenant.slug, "document", doc.vehicle_label, decision.stage, len(recipients)))
        except Exception as err:
            erreurs.record("tournée du jour", err)
            log.exception("Alerte document en échec (%s, %s)", tenant.slug, doc.vehicle_label)

    for plan in store.maintenance_plans(tenant.id):
        try:
            alert = _maintenance_alert(store, tenant, plan, today)
            if alert is None:
                continue
            stage, text = alert
            if not tenant.referent_chat_ids:
                log.warning("Alerte entretien non envoyée (%s) : aucun référent configuré", tenant.slug)
                continue
            for chat_id in tenant.referent_chat_ids:
                _send(store, sender, tenant, chat_id, text)
            store.mark_alert_sent(tenant.id, "maintenance", plan.id, stage)
            store.audit(tenant.id, "agent", "alerte_maintenance", "maintenance_plan", plan.id, {"stage": stage})
            report.append(SentAlert(tenant.slug, "maintenance", plan.vehicle_label, stage, len(tenant.referent_chat_ids)))
        except Exception as err:
            erreurs.record("tournée du jour", err)
            log.exception("Alerte entretien en échec (%s, %s)", tenant.slug, plan.vehicle_label)
    return report


def _maintenance_alert(store: Store, tenant: Tenant, plan, today: date) -> tuple[str, str] | None:
    rules = tenant.rules
    due = maintenance_due(interval_km=plan.interval_km, interval_months=plan.interval_months,
                          last_done_km=plan.last_done_km, last_done_on=plan.last_done_on,
                          current_km=plan.current_km, today=today, rules=rules)
    # Les étapes portent le cycle d'entretien : après une intervention, le cycle suivant repart à zéro.
    cycle = f"{plan.last_done_km or ''}|{plan.last_done_on or ''}"
    sent = store.alerts_sent(tenant.id, "maintenance", plan.id)
    if due.status == MaintenanceStatus.A_PLANIFIER:
        stage = f"a_planifier:{cycle}"
        if stage in sent:
            return None
        state = "à planifier"
    elif due.status == MaintenanceStatus.EN_RETARD:
        if today.weekday() >= 5:
            return None
        prefix = f"retard:{cycle}:"
        previous = sorted(date.fromisoformat(s.removeprefix(prefix)) for s in sent if s.startswith(prefix))
        if previous and workdays_between(previous[-1], today) < rules.maintenance_reminder_every_workdays:
            return None  # relance selon la cadence du client (par défaut tous les 2 jours ouvrés)
        stage = f"{prefix}{today.isoformat()}"
        state = "en retard"
    else:
        return None
    where = []
    if due.km_left is not None:
        where.append(f"{abs(due.km_left):,.0f} km".replace(",", " ")
                     + (" de dépassement" if due.km_left < 0 else " restants"))
    if due.due_on is not None:
        where.append(f"échéance du {due.due_on:%d/%m/%Y}")
    text = (f"🔧 {plan.vehicle_label} : {plan.operation} {state} ({', '.join(where)}). "
            "Merci de prendre rendez-vous et de me confirmer la date.")
    return stage, text


def _fcfa(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ") + " FCFA"


def _advance_reminders(store: Store, sender: Sender, tenant: Tenant, today: date) -> list[SentAlert]:
    """Relance chauffeur et référent quand une avance n'est pas justifiée par des reçus à temps."""
    report: list[SentAlert] = []
    rules = tenant.rules
    for driver in store.list_drivers(tenant.id, with_inactive=True):
        advances = store.advances(tenant.id, driver.id)
        counted = [a for a in advances if a.status in ("en_attente", "confirmee")]
        if not counted:
            continue
        since = min(a.given_on for a in counted)
        balance = advance_balance(advances, store.justified_fuel_fcfa(tenant.id, driver.id, since))
        for advance, left in balance.open_items:
            stage = advance_reminder_stage(advance, today, rules)
            if stage is None or stage in store.alerts_sent(tenant.id, "avance", advance.id):
                continue
            days = (today - advance.given_on).days
            recipients = list(tenant.referent_chat_ids)
            to_driver = driver.telegram_chat_id if driver.active else None
            if not recipients and not to_driver:
                continue  # non marquée : elle partira dès qu'un contact sera configuré
            recipients_driver = 0
            if to_driver:
                _send(store, sender, tenant, to_driver,
                      f"Rappel : sur l'avance carburant du {advance.given_on:%d/%m/%Y}, {_fcfa(left)} ne sont "
                      "pas encore justifiés. Envoyez-moi les photos des reçus correspondants.")
                recipients_driver = 1
            for chat_id in recipients:
                _send(store, sender, tenant, chat_id,
                      f"💰 {driver.full_name} : {_fcfa(left)} non justifiés sur l'avance du "
                      f"{advance.given_on:%d/%m/%Y} ({days} jours).")
            store.mark_alert_sent(tenant.id, "avance", advance.id, stage)
            report.append(SentAlert(tenant.slug, "avance", driver.full_name, stage,
                                    len(recipients) + recipients_driver))
    return report


def _consumption_review(store: Store, sender: Sender, tenant: Tenant, today: date, source) -> list[SentAlert]:
    """Bilan hebdomadaire : carburant déclaré contre carburant attendu d'après les km et les heures
    moteur relevés par Wialon, véhicule par véhicule. Il porte sur les jours précédant le lundi de
    la semaine ; s'il échoue (Wialon indisponible), il est retenté les jours suivants."""
    from datetime import datetime, time
    report: list[SentAlert] = []
    rules = tenant.rules
    monday = today - timedelta(days=today.weekday())
    start_day = monday - timedelta(days=rules.consumption_window_days)
    tz = tenant.tz
    start, end = datetime.combine(start_day, time(0), tz), datetime.combine(monday, time(0), tz)
    for v in store.list_vehicles(tenant.id):
        if not v.wialon_unit_id:
            continue
        try:
            done = f"bilan:{monday.isoformat()}"
            stage = f"conso:{monday.isoformat()}"
            if done in store.alerts_sent(tenant.id, "carburant", v.id):
                continue
            declared = store.declared_fuel_liters(tenant.id, v.id, start_day, monday - timedelta(days=1))
            u = usage(source.samples(v.wialon_unit_id, start, end))
            result = check_consumption(u, declared, mode=v.fuel_control, l_100km=v.fuel_reference_l_100km,
                                       l_h=v.fuel_reference_l_h, rules=rules)
            if result is not None and not tenant.referent_chat_ids:
                continue  # non marqué : partira dès qu'un référent sera configuré
            if result is None:
                store.mark_alert_sent(tenant.id, "carburant", v.id, done)
                continue
            text = (f"⛽ {v.label}, du {start_day:%d/%m} au {monday - timedelta(days=1):%d/%m} : "
                    f"{result.used_l:.0f} L consommés pour {result.expected_l:.0f} L attendus "
                    f"({result.basis}), soit {result.ratio:.0%} de plus. Merci de vérifier les reçus "
                    "de la période.").replace("%", " %")
            for chat_id in tenant.referent_chat_ids:
                _send(store, sender, tenant, chat_id, text)
            store.mark_alert_sent(tenant.id, "carburant", v.id, stage)
            store.mark_alert_sent(tenant.id, "carburant", v.id, done)
            report.append(SentAlert(tenant.slug, "carburant", v.label, stage, len(tenant.referent_chat_ids)))
        except Exception as err:
            erreurs.record("tournée du jour", err)
            log.exception("Bilan de consommation en échec (%s, %s)", tenant.slug, v.label)
    return report


MONTH_NAMES = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
               "octobre", "novembre", "décembre"]


def _fuel_recap(store: Store, sender: Sender, tenant: Tenant, today: date) -> list[SentAlert]:
    """Pleins de la veille, envoyés une fois aux référents (rien s'il n'y en a pas eu)."""
    import uuid

    from . import recap_pleins

    if not tenant.rules.daily_fuel_recap or not tenant.referent_chat_ids:
        return []
    day = today - timedelta(days=1)
    ref = uuid.uuid5(uuid.NAMESPACE_URL, f"falcon-fleet/recap-pleins/{tenant.id}")
    stage = f"pleins:{day:%Y-%m-%d}"
    if stage in store.alerts_sent(tenant.id, "carburant", ref):
        return []
    text = recap_pleins.text(store, tenant.id, day, "Pleins d'hier", str(tenant.tz))
    for chat_id in tenant.referent_chat_ids if text else []:
        _send(store, sender, tenant, chat_id, text)
    store.mark_alert_sent(tenant.id, "carburant", ref, stage)
    return [SentAlert(tenant.slug, "carburant", "pleins de la veille", stage, len(tenant.referent_chat_ids))] if text else []


def _monthly_consumption(store: Store, sender: Sender, tenant: Tenant, today: date) -> list[SentAlert]:
    """Option du client : début de mois, bilan de la consommation du mois précédent, chaque véhicule comparé
    à sa référence et aux véhicules du même modèle. Envoyé une fois aux référents (retenté jusqu'au 7)."""
    import uuid

    from .bilan_conso import alert_text, review
    from .dashboard import consumption_of

    rules = tenant.rules
    if not rules.monthly_consumption_review or today.day > 7:
        return []
    end = today.replace(day=1) - timedelta(days=1)
    start = end.replace(day=1)
    ref = uuid.uuid5(uuid.NAMESPACE_URL, f"falcon-fleet/bilan-mensuel/{tenant.id}")
    stage = f"mensuel:{start:%Y-%m}"
    if stage in store.alerts_sent(tenant.id, "carburant", ref):
        return []
    fills = store.fuel_fills(tenant.id, start, end)
    vehicles = [{"id": v.id, "label": v.label, "model": v.model, "fuel_reference_l_100km": v.fuel_reference_l_100km}
                for v in store.list_vehicles(tenant.id)]
    before = store.fuel_fills(tenant.id, start - timedelta(days=62), start - timedelta(days=1))
    consumption = {v["id"]: consumption_of([f for f in fills if f["vehicle_id"] == v["id"]],
                                           [f for f in before if f["vehicle_id"] == v["id"]]) for v in vehicles}
    text = alert_text(f"{MONTH_NAMES[start.month - 1]} {start.year}", review(vehicles, consumption, rules))
    if text and not tenant.referent_chat_ids:
        return []   # non marqué : partira dès qu'un référent sera configuré
    for chat_id in tenant.referent_chat_ids if text else []:
        _send(store, sender, tenant, chat_id, text)
    store.mark_alert_sent(tenant.id, "carburant", ref, stage)
    store.audit(tenant.id, "agent", "bilan_conso_mensuel", "tenant", tenant.id, {"mois": f"{start:%Y-%m}",
                                                                                  "alerte": bool(text)})
    return [SentAlert(tenant.slug, "carburant", "bilan mensuel", stage, len(tenant.referent_chat_ids))] if text else []
