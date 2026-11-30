"""Traitement d'un message de chauffeur : identification, lecture de la pièce, enregistrement, réponse.

L'orchestration est volontairement déterministe : le modèle d'IA lit les images, le code décide
de ce qui est enregistré, de ce qui part au référent et de ce qui est répondu. Aucune dépense
n'est engagée ici : l'agent enregistre et signale, le référent valide.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Protocol

from .deadlines import DOC_LABELS, document_status
from .extraction import Extraction, ExtractionRefused
from .files import FileStore, media_type_for
from .models import Driver, Expense, Incident, Tenant
from .store import Store
from .telegram import IncomingMessage

CATEGORY_BY_KIND = {
    "recu_carburant": "carburant",
    "recu_peage": "peage",
    "facture_reparation": "reparation",
    "amende": "amende",
}
KIND_LABELS = {
    "recu_carburant": "Reçu carburant",
    "recu_peage": "Reçu de péage",
    "facture_reparation": "Facture de réparation",
    "amende": "Amende",
}
INCIDENT_WORDS = {
    "accident": "accident", "accroch": "accident", "choc": "accident",
    "panne": "panne", "crevaison": "panne", "voyant": "panne", "batterie": "panne", "fumée": "panne",
    "amende": "amende", "contravention": "amende", "pv ": "amende",
}
FIELD_LABELS = {"date": "la date", "amount_fcfa": "le montant", "liters": "les litres",
                "odometer_km": "le kilométrage", "doc_type": "le type de document",
                "expires_on": "la date d'échéance"}

HELP = (
    "Je suis l'assistant flotte. Envoyez-moi ici :\n"
    "• la photo de chaque reçu (carburant, péage, réparation), le jour même ;\n"
    "• la photo du tableau de bord quand je vous la demande ;\n"
    "• tout incident (panne, accident, amende), avec une photo et le lieu ;\n"
    "• la photo d'un document renouvelé (assurance, visite technique…).\n\n"
    "Commandes : /echeances pour voir les échéances de votre véhicule, /aide pour ce message."
)

# Accord en genre : « panne signalée », « accident signalé ».
INCIDENT_LABELS = {"panne": "Panne signalée", "accident": "Accident signalé",
                   "amende": "Amende signalée", "autre": "Incident signalé"}


class Messenger(Protocol):
    def send_message(self, chat_id: int, text: str) -> dict: ...
    def download_file(self, file_id: str) -> tuple[bytes, str]: ...


class Reader(Protocol):
    def extract(self, image: bytes, media_type: str, context: str = "") -> Extraction: ...


def fcfa(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ") + " FCFA"


def num(x: float) -> str:
    return f"{x:,.1f}".replace(",", " ").replace(".", ",").removesuffix(",0")


@dataclass
class Agent:
    store: Store
    messenger: Messenger
    reader: Reader
    files: FileStore
    channel: str = "telegram"

    # -- envoi ------------------------------------------------------------------------------------

    def reply(self, tenant: Tenant, chat_id: int, text: str, driver: Driver | None = None) -> None:
        self.messenger.send_message(chat_id, text)
        self.store.record_message(tenant.id, channel=self.channel, direction="out", chat_id=chat_id,
                                  external_id=None, body=text, driver_id=driver.id if driver else None)

    def notify_referents(self, tenant: Tenant, text: str) -> None:
        for chat_id in tenant.referent_chat_ids:
            self.reply(tenant, chat_id, text)

    # -- point d'entrée ---------------------------------------------------------------------------

    def handle(self, tenant: Tenant, msg: IncomingMessage, today: date | None = None) -> None:
        today = today or date.today()
        driver = self.store.find_driver_by_telegram(tenant.id, msg.user_id)
        first_time = self.store.record_message(
            tenant.id, channel=self.channel, direction="in", chat_id=msg.chat_id,
            external_id=str(msg.message_id), body=msg.text, driver_id=driver.id if driver else None)
        if first_time is None:
            return  # mise à jour déjà traitée (renvoi Telegram)
        try:
            self._dispatch(tenant, msg, driver, today)
        except Exception:
            # Le message est déjà marqué comme reçu : on demande au chauffeur de le renvoyer
            # plutôt que de le perdre en silence. L'erreur reste journalisée par l'appelant.
            self.store.audit(tenant.id, "agent", "traitement_echec", "message", first_time, None)
            try:
                self.reply(tenant, msg.chat_id, "Je n'ai pas pu traiter ce message à cause d'un problème "
                                                "technique. Merci de le renvoyer dans quelques minutes.", driver)
            except Exception:
                pass
            raise

    def _dispatch(self, tenant: Tenant, msg: IncomingMessage, driver: Driver | None, today: date) -> None:
        text = (msg.text or "").strip()
        if text.startswith("/start"):
            return self._start(tenant, msg, text.removeprefix("/start").strip())

        if driver is None:
            return self.reply(tenant, msg.chat_id,
                              "Bonjour. Je ne vous reconnais pas encore : demandez votre lien "
                              "d'activation au référent flotte, puis ouvrez-le.\n\n"
                              f"Votre identifiant Telegram : {msg.user_id}")

        if text.lower() in ("/aide", "/help", "aide"):
            return self.reply(tenant, msg.chat_id, HELP, driver)
        if text.lower().startswith("/echeances"):
            return self._deadlines(tenant, driver, msg.chat_id, today)
        if msg.photo_file_id or msg.document_file_id:
            return self._document(tenant, driver, msg)
        return self._text(tenant, driver, msg, text)

    # -- cas ----------------------------------------------------------------------------------------

    def _start(self, tenant: Tenant, msg: IncomingMessage, code: str) -> None:
        known = self.store.find_driver_by_telegram(tenant.id, msg.user_id)
        if known:
            return self.reply(tenant, msg.chat_id, f"Bonjour {known.full_name}, vous êtes déjà inscrit.\n\n{HELP}", known)
        driver = self.store.link_driver(tenant.id, code, msg.user_id, msg.chat_id) if code else None
        if driver is None:
            return self.reply(tenant, msg.chat_id,
                              "Ce lien d'activation n'est pas valable. Demandez-en un nouveau au référent flotte.")
        self.store.audit(tenant.id, "chauffeur", "liaison_telegram", "driver", driver.id,
                         {"telegram_user_id": msg.user_id})
        vehicle = self.store.get_vehicle(tenant.id, driver.vehicle_id) if driver.vehicle_id else None
        veh = f" Véhicule affecté : {vehicle.label}." if vehicle else " Aucun véhicule ne vous est affecté pour l'instant."
        self.reply(tenant, msg.chat_id, f"Bienvenue {driver.full_name}.{veh}\n\n{HELP}", driver)
        self.notify_referents(tenant, f"{driver.full_name} a activé l'assistant flotte sur Telegram.")

    def _deadlines(self, tenant: Tenant, driver: Driver, chat_id: int, today: date) -> None:
        if not driver.vehicle_id:
            return self.reply(tenant, chat_id, "Aucun véhicule ne vous est affecté.", driver)
        docs = self.store.current_documents(tenant.id, driver.vehicle_id)
        if not docs:
            return self.reply(tenant, chat_id, "Aucun document n'est encore enregistré pour votre véhicule.", driver)
        lines = [f"Échéances de {docs[0].vehicle_label} :"]
        for d in docs:
            when = d.expires_on.strftime("%d/%m/%Y") if d.expires_on else "date à saisir"
            lines.append(f"• {DOC_LABELS.get(d.doc_type, d.doc_type).capitalize()} : {when} "
                         f"({document_status(d.expires_on, today).value})")
        self.reply(tenant, chat_id, "\n".join(lines), driver)

    def _document(self, tenant: Tenant, driver: Driver, msg: IncomingMessage) -> None:
        file_id = msg.photo_file_id or msg.document_file_id
        content, path = self.messenger.download_file(file_id)
        media_type = media_type_for(path, msg.document_mime)
        key = self.files.save(tenant.slug, content, media_type)
        vehicle = self.store.get_vehicle(tenant.id, driver.vehicle_id) if driver.vehicle_id else None
        context = f"Véhicule du chauffeur : {vehicle.label} ({vehicle.plate or 'immatriculation inconnue'})." if vehicle else ""
        if msg.text:
            context += f" Légende du chauffeur : {msg.text}"

        try:
            ex = self.reader.extract(content, media_type, context)
        except (ExtractionRefused, ValueError, KeyError) as err:
            self.store.audit(tenant.id, "agent", "lecture_echec", "file", None, {"key": key, "err": str(err)})
            self.reply(tenant, msg.chat_id, "Je n'ai pas réussi à lire cette photo. Je la transmets au référent.", driver)
            self.notify_referents(tenant, f"Photo illisible envoyée par {driver.full_name} (pièce {key}).")
            return

        self.store.audit(tenant.id, "agent", "lecture", "file", None,
                         {"key": key, "kind": ex.kind, "confidence": ex.confidence})
        rules = tenant.rules
        sure = ex.confidence >= rules.min_extraction_confidence and not ex.missing_required()

        if ex.kind in CATEGORY_BY_KIND:
            return self._expense(tenant, driver, vehicle, msg, ex, key, sure)
        if ex.kind == "tableau_de_bord":
            return self._dashboard(tenant, driver, vehicle, msg, ex, sure)
        if ex.kind == "document_vehicule":
            return self._vehicle_document(tenant, driver, vehicle, msg, ex, key, sure)
        self.reply(tenant, msg.chat_id, "Photo bien reçue, je la transmets au référent.", driver)
        self.notify_referents(tenant, f"Photo de {driver.full_name} : {ex.summary} (pièce {key}).")

    def _ask_back(self, ex: Extraction) -> str:
        missing = [FIELD_LABELS.get(f, f) for f in (ex.missing_required() or ex.unreadable_fields)]
        if missing:
            return f"Je n'arrive pas à lire {', '.join(missing)}. Pouvez-vous renvoyer une photo plus nette, à plat et bien éclairée ?"
        return "La photo est difficile à lire. Pouvez-vous en renvoyer une plus nette, à plat et bien éclairée ?"

    def _expense(self, tenant, driver, vehicle, msg, ex: Extraction, key, sure) -> None:
        plate_mismatch = _plate_mismatch(vehicle, ex)
        status = "enregistre" if (sure and vehicle and not plate_mismatch) else "a_verifier"
        expense_id = self.store.add_expense(tenant.id, Expense(
            category=CATEGORY_BY_KIND[ex.kind], vehicle_id=vehicle.id if vehicle else None,
            driver_id=driver.id, spent_on=ex.date, amount_fcfa=ex.amount_fcfa, liters=ex.liters,
            odometer_km=ex.odometer_km, vendor=ex.vendor, receipt_file_key=key,
            extraction_confidence=ex.confidence, status=status))
        self.store.audit(tenant.id, "agent", "depense_creee", "expense", expense_id, {"status": status})

        if status == "enregistre":
            details = [fcfa(ex.amount_fcfa) if ex.amount_fcfa is not None else None,
                       f"{num(ex.liters)} L" if ex.liters else None,
                       f"le {ex.date:%d/%m/%Y}" if ex.date else None]
            summary = ", ".join(d for d in details if d)
            self.reply(tenant, msg.chat_id, f"C'est enregistré. {KIND_LABELS[ex.kind]} : {summary}, "
                                            f"véhicule {vehicle.label}. Merci.", driver)
            return

        if plate_mismatch:
            self.reply(tenant, msg.chat_id,
                       f"Ce reçu mentionne le véhicule {ex.plate_seen}, alors que vous êtes affecté à "
                       f"{vehicle.label}. Je le transmets au référent pour vérification.", driver)
            self.notify_referents(tenant, f"Reçu de {driver.full_name} au nom de {ex.plate_seen} "
                                          f"(affecté à {vehicle.label}). À vérifier, pièce {key}.")
            return
        if vehicle is None:
            self.reply(tenant, msg.chat_id, "Reçu bien reçu. Aucun véhicule ne vous étant affecté, "
                                            "le référent va le rattacher.", driver)
            self.notify_referents(tenant, f"Reçu de {driver.full_name}, sans véhicule affecté : {ex.summary} (pièce {key}).")
            return
        self.reply(tenant, msg.chat_id, self._ask_back(ex), driver)

    def _dashboard(self, tenant, driver, vehicle, msg, ex: Extraction, sure) -> None:
        if vehicle and sure and ex.odometer_km and _plate_mismatch(vehicle, ex):
            text = (f"Ce tableau de bord semble être celui du véhicule {ex.plate_seen}, alors que vous êtes "
                    f"affecté à {vehicle.label}. Je le transmets au référent pour vérification.")
            self.notify_referents(tenant, f"Relevé de {num(ex.odometer_km)} km envoyé par {driver.full_name} "
                                          f"pour {ex.plate_seen} (affecté à {vehicle.label}). Non enregistré, à vérifier.")
        elif vehicle and sure and ex.odometer_km and vehicle.odometer_km and ex.odometer_km < float(vehicle.odometer_km):
            # Un compteur ne recule pas : photo ancienne ou lecture erronée.
            text = (f"Ce relevé ({num(ex.odometer_km)} km) est inférieur au dernier connu pour {vehicle.label} "
                    f"({num(float(vehicle.odometer_km))} km). Je le transmets au référent pour vérification.")
            self.notify_referents(tenant, f"{vehicle.label} : relevé de {num(ex.odometer_km)} km envoyé par "
                                          f"{driver.full_name}, inférieur au dernier connu "
                                          f"({num(float(vehicle.odometer_km))} km). Non enregistré, à vérifier.")
        elif vehicle and sure and ex.odometer_km:
            self.store.update_odometer(tenant.id, vehicle.id, ex.odometer_km, "photo")
            self.store.audit(tenant.id, "agent", "releve_compteur", "vehicle", vehicle.id, {"km": ex.odometer_km})
            text = f"Kilométrage enregistré pour {vehicle.label} : {num(ex.odometer_km)} km."
        elif not (vehicle and sure):
            text = self._ask_back(ex)
        else:
            text = "Photo du tableau de bord reçue."
        if ex.warning_lights:
            lights = ", ".join(ex.warning_lights)
            self.store.open_incident(tenant.id, Incident("panne", vehicle.id if vehicle else None, driver.id,
                                                         msg.sent_at, f"Voyants allumés : {lights}"))
            text += f" Voyant(s) allumé(s) : {lights}. Le référent est prévenu."
            self.notify_referents(tenant, f"{driver.full_name} ({vehicle.label if vehicle else 'sans véhicule'}) : "
                                          f"voyant(s) allumé(s) — {lights}.")
        self.reply(tenant, msg.chat_id, text, driver)

    def _vehicle_document(self, tenant, driver, vehicle, msg, ex: Extraction, key, sure) -> None:
        if not (vehicle and sure):
            self.reply(tenant, msg.chat_id, "Document bien reçu. Je le transmets au référent pour vérification.", driver)
            self.notify_referents(tenant, f"Document envoyé par {driver.full_name} à vérifier : {ex.summary} (pièce {key}).")
            return
        label = DOC_LABELS[ex.doc_type]
        if _plate_mismatch(vehicle, ex):
            self.reply(tenant, msg.chat_id, f"Ce document mentionne le véhicule {ex.plate_seen}, alors que vous êtes "
                                            f"affecté à {vehicle.label}. Je le transmets au référent pour vérification.", driver)
            self.notify_referents(tenant, f"{label.capitalize()} envoyée par {driver.full_name} au nom de "
                                          f"{ex.plate_seen} (affecté à {vehicle.label}). Non enregistrée, pièce {key}.")
            return
        current = next((d for d in self.store.current_documents(tenant.id, vehicle.id)
                        if d.doc_type == ex.doc_type), None)
        if current and current.expires_on and ex.expires_on and ex.expires_on < current.expires_on:
            self.reply(tenant, msg.chat_id, f"Cette {label} expire le {ex.expires_on:%d/%m/%Y}, avant celle déjà "
                                            f"enregistrée (le {current.expires_on:%d/%m/%Y}). Je garde la plus récente "
                                            "et je préviens le référent.", driver)
            self.notify_referents(tenant, f"{vehicle.label} : {label} plus ancienne reçue de {driver.full_name} "
                                          f"(expire le {ex.expires_on:%d/%m/%Y}). Non enregistrée, pièce {key}.")
            return
        doc_id = self.store.add_document(tenant.id, vehicle.id, doc_type=ex.doc_type, number=ex.doc_number,
                                         expires_on=ex.expires_on, file_key=key)
        self.store.audit(tenant.id, "agent", "document_enregistre", "vehicle_document", doc_id,
                         {"doc_type": ex.doc_type, "expires_on": ex.expires_on})
        self.reply(tenant, msg.chat_id, f"Nouvelle {label} enregistrée pour {vehicle.label}, "
                                        f"valable jusqu'au {ex.expires_on:%d/%m/%Y}. Merci.", driver)
        self.notify_referents(tenant, f"{vehicle.label} : nouvelle {label} reçue, valable jusqu'au "
                                      f"{ex.expires_on:%d/%m/%Y}. Les relances sur l'ancienne s'arrêtent.")

    def _text(self, tenant: Tenant, driver: Driver, msg: IncomingMessage, text: str) -> None:
        lowered = f"{text.lower()} "
        kind = next((k for word, k in INCIDENT_WORDS.items() if word in lowered), None)
        vehicle = self.store.get_vehicle(tenant.id, driver.vehicle_id) if driver.vehicle_id else None
        veh = vehicle.label if vehicle else "sans véhicule"
        if kind:
            incident_id = self.store.open_incident(tenant.id, Incident(kind, driver.vehicle_id, driver.id, msg.sent_at, text))
            self.store.audit(tenant.id, "agent", "incident_ouvert", "incident", incident_id, {"kind": kind})
            self.reply(tenant, msg.chat_id, f"Signalement enregistré ({kind}). Le référent est prévenu. "
                                            "Si ce n'est pas déjà fait, envoyez une photo et le lieu.", driver)
            label = INCIDENT_LABELS.get(kind, "Incident signalé")
            self.notify_referents(tenant, f"🚨 {label} par {driver.full_name} ({veh}) : {text}")
            return
        self.reply(tenant, msg.chat_id, "Message bien reçu, je le transmets au référent.", driver)
        self.notify_referents(tenant, f"Message de {driver.full_name} ({veh}) : {text}")


def _plate_mismatch(vehicle, ex: Extraction) -> bool:
    return bool(vehicle and vehicle.plate and ex.plate_seen and _norm(ex.plate_seen) != _norm(vehicle.plate))


def _norm(plate: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", plate.upper())
