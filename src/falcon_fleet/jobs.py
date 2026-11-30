"""Tâches planifiées : alertes documentaires et de maintenance, à lancer chaque matin (8 h)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta

from .deadlines import document_alert_text, next_document_alert
from .maintenance import MaintenanceStatus, maintenance_due
from .models import Tenant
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


def run_daily_alerts(store: Store, senders: dict[str, Sender], today: date) -> list[SentAlert]:
    """Envoie les alertes du jour pour chaque client disposant d'un canal configuré.

    Une alerte ou un client en échec est journalisé et n'empêche pas les suivants.
    """
    report: list[SentAlert] = []
    for tenant in store.list_tenants():
        sender = senders.get(tenant.slug)
        if sender is None:
            continue
        try:
            report += _tenant_alerts(store, sender, tenant, today)
        except Exception:
            log.exception("Alertes du jour en échec pour le client %s", tenant.slug)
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
        except Exception:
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
        except Exception:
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
