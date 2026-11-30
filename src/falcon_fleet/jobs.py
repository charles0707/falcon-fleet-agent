"""Tâches planifiées : alertes documentaires et de maintenance, à lancer chaque matin (8 h)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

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


class Sender:
    def send_message(self, chat_id: int, text: str) -> dict: ...


def _send(store: Store, sender: Sender, tenant: Tenant, chat_id: int, text: str) -> None:
    sender.send_message(chat_id, text)
    store.record_message(tenant.id, channel="telegram", direction="out", chat_id=chat_id,
                         external_id=None, body=text)


def run_daily_alerts(store: Store, senders: dict[str, Sender], today: date) -> list[SentAlert]:
    """Envoie les alertes du jour pour chaque client disposant d'un canal configuré."""
    report: list[SentAlert] = []
    for tenant in store.list_tenants():
        sender = senders.get(tenant.slug)
        if sender is None:
            continue
        rules = tenant.rules

        for doc in store.current_documents(tenant.id):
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
            for chat_id in dict.fromkeys(recipients):
                _send(store, sender, tenant, chat_id, text)
            store.mark_alert_sent(tenant.id, "document", doc.id, decision.stage)
            store.audit(tenant.id, "agent", "alerte_document", "vehicle_document", doc.id,
                        {"stage": decision.stage, "destinataires": len(recipients)})
            report.append(SentAlert(tenant.slug, "document", doc.vehicle_label, decision.stage, len(recipients)))

        for plan in store.maintenance_plans(tenant.id):
            due = maintenance_due(interval_km=plan.interval_km, interval_months=plan.interval_months,
                                  last_done_km=plan.last_done_km, last_done_on=plan.last_done_on,
                                  current_km=plan.current_km, today=today, rules=rules)
            if due.status == MaintenanceStatus.A_PLANIFIER:
                stage = "a_planifier"
            elif due.status == MaintenanceStatus.EN_RETARD and today.weekday() in (0, 2, 4):
                stage = f"retard:{today.isoformat()}"  # relance lundi, mercredi, vendredi
            else:
                continue
            if stage in store.alerts_sent(tenant.id, "maintenance", plan.id):
                continue
            where = []
            if due.km_left is not None:
                where.append(f"{abs(due.km_left):,.0f} km".replace(",", " ")
                             + (" de dépassement" if due.km_left < 0 else " restants"))
            if due.due_on is not None:
                where.append(f"échéance du {due.due_on:%d/%m/%Y}")
            state = "en retard" if stage != "a_planifier" else "à planifier"
            text = (f"🔧 {plan.vehicle_label} : {plan.operation} {state} ({', '.join(where)}). "
                    "Merci de prendre rendez-vous et de me confirmer la date.")
            for chat_id in tenant.referent_chat_ids:
                _send(store, sender, tenant, chat_id, text)
            store.mark_alert_sent(tenant.id, "maintenance", plan.id, stage)
            store.audit(tenant.id, "agent", "alerte_maintenance", "maintenance_plan", plan.id, {"stage": stage})
            report.append(SentAlert(tenant.slug, "maintenance", plan.vehicle_label, stage, len(tenant.referent_chat_ids)))
    return report
