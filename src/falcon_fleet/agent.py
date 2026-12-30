"""Traitement d'un message de chauffeur : identification, lecture de la pièce, enregistrement, réponse.

L'orchestration est volontairement déterministe : le modèle d'IA lit les images, le code décide
de ce qui est enregistré, de ce qui part au référent et de ce qui est répondu. Aucune dépense
n'est engagée ici : l'agent enregistre et signale, le référent valide.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time as clock
import unicodedata
import uuid
from dataclasses import dataclass, replace
from types import SimpleNamespace
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Protocol

from . import (changement_vehicule, compteur_wialon, config, erreurs, recap_pleins, releves, sinistres, stations,
               utilisation)
from .controls import Anomaly, advance_balance, check_receipt, check_telemetry, usage
from .deadlines import DOC_LABELS, document_status
from .extraction import QUOTA_STAGES, Extraction, ExtractionRefused, quota_of
from .files import FileStore, compress_image, media_type_for
from .maintenance import maintenance_due, maintenance_next_text
from .models import Driver, Expense, Incident, Tenant, estimated_liters
from .store import DuplicateReceipt, Store, expense_ref
from .telegram import IncomingCallback, IncomingMessage
from .wialon import Telemetry

if TYPE_CHECKING:
    from .assistant import FleetAssistant

log = logging.getLogger("falcon_fleet")

CATEGORY_BY_KIND = {
    "recu_carburant": "carburant",
    "recu_peage": "peage",
    "facture_reparation": "reparation",
    "amende": "amende",
    "recu_autre": "autre",
}
KIND_LABELS = {
    "recu_carburant": "Reçu carburant",
    "recu_peage": "Reçu de péage",
    "facture_reparation": "Facture de réparation",
    "amende": "Amende",
    "recu_autre": "Autre dépense",
}
INCIDENT_WORDS = {
    "accident": "accident", "accroch": "accident", "choc": "accident",
    "panne": "panne", "crevaison": "panne", "voyant": "panne", "batterie": "panne", "fumée": "panne",
    "amende": "amende", "contravention": "amende", "pv ": "amende",
}
FIELD_LABELS = {"date": "la date", "amount_fcfa": "le montant", "liters": "les litres",
                "odometer_km": "le kilométrage", "doc_type": "le type de document",
                "expires_on": "la date d'échéance", "fuel_level_pct": "le niveau de carburant"}

HELP = (
    "Je suis l'assistant flotte. Envoyez-moi ici :\n"
    "• la photo de chaque reçu (carburant, péage, réparation, hébergement…), le jour même ; si vous l'avez "
    "payé avec votre avance carburant, dites-le avec les boutons et le référent le déduira de l'avance ;\n"
    "• la photo du tableau de bord (compteur et jauge visibles) avant et après chaque plein ;\n"
    "• tout incident (panne, accident, amende), avec une photo et le lieu ;\n"
    "• la photo d'un document renouvelé (assurance, visite technique…).\n\n"
    "Chaque jour, à la prise du véhicule, appuyez sur « Je prends le véhicule » et envoyez la photo du "
    "tableau de bord. À la remise des clés, appuyez sur « Je remets le véhicule » et envoyez de nouveau la "
    "photo. Tant que la remise n'est pas déclarée, le véhicule reste sous votre responsabilité.\n\n"
    "Autres boutons : « Mes échéances » pour les échéances de votre véhicule, "
    "« Mon solde » pour vos avances carburant (et rendre la monnaie au référent), « Aide » pour ce message."
)

REFERENT_HELP = (
    "Utilisez les boutons en bas de l'écran :\n"
    "• « Donner une avance » : enregistrer en quelques appuis une avance carburant remise à un chauffeur ;\n"
    "• « Soldes des avances » : avances reçues, justifiées et restant à justifier, par chauffeur ;\n"
    "• « Reçus à vérifier » : les reçus en attente, avec la photo et les boutons Valider / Rejeter ;\n"
    "• « Pleins du jour » : les pleins reçus aujourd'hui (le récapitulatif de la veille arrive chaque matin) ;\n"
    "• « Déclarer un accident » : à la place d'un chauffeur qui ne peut pas le faire (blessé, téléphone "
    "cassé) ; vous répondez aux questions et envoyez les photos.\n"
    "Les alertes qui demandent une décision arrivent avec leurs boutons.\n\n"
    "Vous pouvez aussi poser vos questions sur la flotte en écrivant simplement, par exemple : "
    "« où est le DOKKER ? », « combien de carburant ce mois-ci ? », « quels documents expirent bientôt ? »."
)
REFERENT_MENU = [["💰 Donner une avance", "📊 Soldes des avances"], ["🧾 Reçus à vérifier", "⛽ Pleins du jour"],
                 ["🚨 Déclarer un accident", "❓ Aide"]]
DRIVER_MENU = [["🔑 Je prends le véhicule", "🔑 Je remets le véhicule"], ["📅 Mes échéances", "💰 Mon solde"],
               ["❓ Aide"]]
MENU_CHOICES = {"donner une avance": "avance", "soldes des avances": "soldes", "recus a verifier": "a_verifier",
                "pleins du jour": "pleins",
                "declarer un accident": "accident",
                "aide": "aide", "mes echeances": "echeances", "mon solde": "solde",
                "je prends le vehicule": "prise", "je remets le vehicule": "remise"}
DRIVER_BUTTONS = ("vq", "aq", "sq", "gr", "km", "vy", "pl", "rd", "ap")   # réponses du chauffeur (changement de
#                         véhicule, avance, sinistre, remise des clés, kilométrage à confirmer, voyants au contact, plein
#                         complet, monnaie rendue au référent, autre dépense payée avec l'avance)
UNAVAILABLE_TEXT = ("Le service est momentanément indisponible : votre message n'a pas pu être enregistré. "
                    "Merci de le renvoyer plus tard.")
UNAVAILABLE_WARN_S = 1800   # au plus un avertissement par conversation et par demi-heure
_UNAVAILABLE_WARNED: dict[tuple, float] = {}
_UNAVAILABLE_LOCK = threading.Lock()
CUSTODY_STATE_MINUTES = 30   # après « Je prends / Je remets », la photo du tableau de bord doit suivre
LIGHTS_QUESTION = ("Démarrez le moteur et desserrez le frein à main : les voyants s'éteignent-ils tous ?")
FULL_TANK_QUESTION = "Avez-vous fait le plein complet du réservoir ?"
KM_STATE_MINUTES = 120   # kilométrage proposé au chauffeur : sa réponse (bouton ou chiffre tapé) doit suivre
ADVANCE_STATE_MINUTES = 15   # « Autre montant » : le montant tapé doit suivre dans ce délai
METHODS = {"especes": "especes", "espèces": "especes", "cash": "especes", "mobile": "mobile_money",
           "wave": "mobile_money", "om": "mobile_money", "orange": "mobile_money", "momo": "mobile_money",
           "mtn": "mobile_money", "moov": "mobile_money"}
METHOD_LABELS = {"especes": "en espèces", "mobile_money": "par Mobile Money", "autre": ""}
ANOMALY_TITLES = {"doublon": "Doublon", "capacite": "Capacité du réservoir", "prix": "Prix au litre",
                  "position": "Position GPS", "sonde": "Sonde carburant",
                  "station_hors_reseau": "Station hors réseau", "station_inconnue": "Station non lue",
                  "jauge": "Jauge avant / après le plein",
                  "jauge_avant_manquante": "Photo de la jauge avant le plein",
                  "jauge_apres_attendue": "Photo de la jauge après le plein"}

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


def _return_question(name: str, amount, row: dict | None = None) -> str:
    """Question au référent sur un justificatif d'avance : monnaie rendue, ou autre dépense (`row` kind depense)."""
    if row and row.get("kind") == "depense":
        return (f"🧾 {name} déclare avoir payé {fcfa(amount)} avec son avance carburant : {row.get('label') or 'dépense'}"
                ". D'accord pour le déduire de son avance ?")
    return (f"↩️ {name} déclare vous avoir rendu {fcfa(amount)} de monnaie sur ses avances carburant. "
            "L'avez-vous bien reçue ?")


def _return_actions(return_id) -> list:
    """Boutons du référent sur un justificatif d'avance : oui, non, ou la somme réellement admise."""
    return [[("✅ Oui, reçue", f"rm:o:{return_id.hex}"), ("❌ Non", f"rm:n:{return_id.hex}")],
            [("✏️ Autre montant", f"rm:a:{return_id.hex}")]]


CATEGORY_LABELS = {"peage": "Péage", "reparation": "Réparation", "entretien": "Entretien", "amende": "Amende",
                   "autre": "Autre dépense"}


def _category_label(category: str) -> str:
    return CATEGORY_LABELS.get(category, "Dépense")


def _expense_label(e: Expense) -> str:
    """Nature de la dépense pour le référent : « Péage – Grand-Bassam », « Autre dépense – Hôtel du Lac »…"""
    nature = _category_label(e.category)
    vendor = (e.vendor or "").strip()[:60]
    return f"{nature} – {vendor}" if vendor else nature


def _spend_actions(return_id) -> list:
    return [[("✅ Oui, déduire", f"rm:o:{return_id.hex}"), ("❌ Non", f"rm:n:{return_id.hex}")],
            [("✏️ Autre montant", f"rm:a:{return_id.hex}")]]


def _actions_for(row: dict) -> list:
    return _spend_actions(row["id"]) if row.get("kind") == "depense" else _return_actions(row["id"])


@dataclass
class Agent:
    store: Store
    messenger: Messenger
    reader: Reader
    files: FileStore
    channel: str = "telegram"
    telemetry: Telemetry | None = None
    assistant: "FleetAssistant | None" = None   # questions de la direction sur la flotte

    # -- envoi ------------------------------------------------------------------------------------

    @property
    def has_buttons(self) -> bool:
        """La messagerie sait poser des boutons : pas besoin de faire taper des commandes."""
        return hasattr(self.messenger, "send_alert")

    def reply(self, tenant: Tenant, chat_id: int, text: str, driver: Driver | None = None,
              menu: list[list[str]] | None = None, buttons: list | None = None) -> None:
        """Message simple ; « menu » : boutons permanents en bas de l'écran ; « buttons » : boutons sous le
        message (ligne de (libellé, code) ou plusieurs lignes)."""
        send_alert = getattr(self.messenger, "send_alert", None)
        if send_alert and (menu or buttons):
            send_alert(chat_id, text, buttons, None, menu=menu)
        else:
            self.messenger.send_message(chat_id, text)
        self.store.record_message(tenant.id, channel=self.channel, direction="out", chat_id=chat_id,
                                  external_id=None, body=text, driver_id=driver.id if driver else None)

    def notify_referents(self, tenant: Tenant, text: str, actions: list[tuple[str, str]] | None = None,
                         photo_key: str | None = None) -> None:
        """Prévient les référents. « actions » : boutons (libellé, code) sous le message, pour traiter
        l'alerte depuis Telegram ; « photo_key » : la photo du chauffeur est jointe. Sans bouton, le
        message rappelle le menu du référent."""
        for chat_id in tenant.referent_chat_ids:
            try:
                self._alert(tenant, chat_id, text, actions, photo_key)
            except Exception as err:
                erreurs.record(f"alerte au référent ({tenant.slug})", err)
                # Un référent injoignable (bot bloqué, conversation introuvable, Telegram indisponible) ne doit
                # jamais bloquer le chauffeur qui a déclenché l'alerte : on journalise et on passe au suivant.
                log.exception("Alerte non remise au référent %s (%s)", chat_id, tenant.slug)
                self._audit_quiet(tenant, "agent", "alerte_referent_echec", "message", None,
                                  {"chat_id": chat_id, "erreur": _error_text(err), "texte": text[:200]})

    def _audit_quiet(self, tenant, *args) -> None:
        """Trace d'audit qui ne fait jamais échouer le traitement en cours."""
        try:
            self.store.audit(tenant.id, *args)
        except Exception as err:
            erreurs.record(f"journal d'audit ({tenant.slug})", err)
            log.exception("Trace d'audit non enregistrée (%s)", tenant.slug)

    def _alert(self, tenant: Tenant, chat_id: int, text: str, actions=None, photo_key: str | None = None) -> None:
        send_alert = getattr(self.messenger, "send_alert", None)
        if not send_alert or not (actions or photo_key):
            return self.reply(tenant, chat_id, text, menu=REFERENT_MENU)
        photo = None
        if photo_key:
            try:
                photo = self.files.load(tenant.slug, photo_key)
            except Exception:
                log.exception("Photo %s non jointe à l'alerte", photo_key)
        try:
            send_alert(chat_id, text, actions, photo)
        except Exception:
            # Photo refusée par Telegram, par exemple : l'alerte part quand même, sans la photo.
            log.exception("Alerte avec boutons non envoyée, envoi du texte seul")
            send_alert(chat_id, text, actions, None)
        self.store.record_message(tenant.id, channel=self.channel, direction="out", chat_id=chat_id,
                                  external_id=None, body=text, driver_id=None)

    # -- boutons sous les alertes ------------------------------------------------------------------

    def handle_callback(self, tenant: Tenant, cb: IncomingCallback) -> None:
        """Appui sur un bouton sous un message du bot. Référent : traiter une alerte (même effet que la
        rubrique Alertes de l'espace client) ou donner une avance ; seuls les référents du client peuvent
        agir. Chauffeur : répondre Oui / Non à une question qui lui est posée."""
        answer = getattr(self.messenger, "answer_callback", None)
        kind, _, rest = cb.data.partition(":")
        try:
            driver = self.store.find_driver_by_telegram(tenant.id, cb.user_id) if kind in DRIVER_BUTTONS else None
        except Exception:
            # Base indisponible : le bouton reçoit une réponse et le chauffeur est prévenu.
            self._warn_unavailable(tenant, cb.chat_id)
            if answer:
                try:
                    answer(cb.callback_id, "Service momentanément indisponible. Réessayez plus tard.")
                except Exception:
                    log.exception("Réponse au bouton non envoyée")
            raise
        referent = cb.chat_id in tenant.referent_chat_ids and cb.user_id == cb.chat_id
        if not (referent or (driver and driver.telegram_chat_id == cb.chat_id)):
            if answer:
                answer(cb.callback_id, "Seul un référent flotte de ce client peut traiter cette alerte."
                       if kind not in DRIVER_BUTTONS else "Cette question ne vous est pas adressée.")
            return
        failed = False
        try:
            verb, _, ref = rest.partition(":")
            outcome = (self._driver_answer(tenant, driver, cb.chat_id, kind, verb, ref) if kind in DRIVER_BUTTONS
                       else self._act(tenant, cb.chat_id, kind, verb, ref, cb.message_id))
        except Exception:
            log.exception("Bouton %s non traité (%s)", cb.data, tenant.slug)
            outcome, failed = "Je n'ai pas pu traiter cette demande. Réessayez dans un instant.", True
        if answer:
            try:
                answer(cb.callback_id, outcome or "")
            except Exception:
                log.exception("Réponse au bouton non envoyée")
        clear = getattr(self.messenger, "clear_buttons", None)
        if clear and cb.message_id and not failed:
            try:
                clear(cb.chat_id, cb.message_id)
            except Exception:
                log.exception("Boutons non retirés")
        if outcome:
            self.reply(tenant, cb.chat_id, outcome, driver if kind in DRIVER_BUTTONS else None,
                       menu=None if kind in DRIVER_BUTTONS else REFERENT_MENU)

    def _act(self, tenant, chat_id, kind: str, verb: str, ref: str, message_id: int | None = None) -> str | None:
        actor = f"referent:{chat_id}"
        if kind == "av":
            return self._advance_step(tenant, chat_id, verb, ref, message_id)
        if kind == "rm":
            return self._return_decision(tenant, chat_id, verb, ref)
        if kind == "dep" and verb in ("v", "r"):
            return self._review(tenant, chat_id, ref, verb == "v", quiet=True)
        if kind == "ga":
            return utilisation.answer(self.store, tenant, uuid.UUID(hex=ref), verb, actor)
        if kind == "sr":
            return self._referent_accident(tenant, chat_id, verb, ref)
        reading_id = uuid.UUID(hex=ref)
        if kind == "cw" and verb == "v":
            return compteur_wialon.MESSAGES[compteur_wialon.validate(self.store, self.telemetry, tenant.id,
                                                                     reading_id, actor)]
        if kind == "cw" and verb == "i":
            return compteur_wialon.MESSAGES[compteur_wialon.ignore(self.store, tenant.id, reading_id, actor)]
        notify = lambda t, chat, text: self.reply(t, chat, text)   # noqa: E731
        if kind == "cv" and verb == "v":
            return changement_vehicule.MESSAGES[changement_vehicule.confirm(self.store, tenant, reading_id, actor,
                                                                            notify, self.telemetry)]
        if kind == "cv" and verb == "r":
            return changement_vehicule.MESSAGES[changement_vehicule.refuse(self.store, tenant, reading_id, actor,
                                                                           notify)]
        raise ValueError(f"Bouton inconnu : {kind}:{verb}")

    def _driver_answer(self, tenant, driver, chat_id, kind: str, verb: str, ref: str) -> str | None:
        """Réponse du chauffeur : changement de véhicule (vq), avance reçue (aq), questions du sinistre (sq)."""
        if kind == "sq":
            return self._claim_answer(tenant, driver, chat_id, verb, ref)
        if kind == "gr":
            return self._custody_recipient(tenant, driver, chat_id, verb, ref)
        if kind == "km":
            return self._km_answer(tenant, driver, chat_id, verb, ref)
        if kind == "vy":
            return self._lights_answer(tenant, driver, verb, ref)
        if kind == "pl":
            return self._full_tank_answer(tenant, driver, verb, ref)
        if kind == "rd":
            return self._return_step(tenant, driver, chat_id, verb, ref)
        if kind == "ap":
            return self._spend_step(tenant, driver, chat_id, verb, ref)
        yes = verb == "o"
        if kind == "vq":
            change = self.store.pending_vehicle_change(
                tenant.id, driver.id, datetime.now(timezone.utc) - timedelta(hours=tenant.rules.vehicle_change_answer_hours))
            if not change or change["id"].hex != ref:
                return "Cette question a déjà reçu une réponse ou n'est plus d'actualité."
            self._answer_vehicle_change(tenant, driver, chat_id, change, yes)
            return None
        advance = next((a for a in self.store.advances(tenant.id, driver.id)
                        if a.id.hex == ref and a.status == "en_attente"), None)
        if advance is None:
            return "Vous avez déjà répondu pour cette avance."
        self._confirm_advance(tenant, driver, chat_id, advance, yes)
        return None

    # -- sinistre : questions au chauffeur après un accident ---------------------------------------------

    def _claim_answer(self, tenant, driver, chat_id, code: str, ref: str) -> str | None:
        if code not in sinistres.ANSWERS or not hasattr(self.store, "claim_driver_answer"):
            raise ValueError(f"Réponse inconnue : {code}")
        field, value, next_step = sinistres.ANSWERS[code]
        state = self._referent_claim(tenant, chat_id)
        if state and state["claim"] == ref:
            # Accident déclaré par un référent à la place du chauffeur.
            claim_id, who, veh = uuid.UUID(hex=ref), state.get("chauffeur") or "chauffeur non identifié", state["vehicule"]
            notify = lambda text: self._notify_other_referents(tenant, chat_id, text)  # noqa: E731
        else:
            claim = self.store.driver_open_claim(
                tenant.id, driver.id, sinistres.photo_window(datetime.now(timezone.utc))) if driver else None
            if not claim or claim["id"].hex != ref:
                return "Ce signalement n'est plus en cours. Écrivez au référent si besoin."
            vehicle = self._current_vehicle(tenant, driver)
            claim_id, who, veh = claim["id"], driver.full_name, vehicle.label if vehicle else "sans véhicule"
            notify = lambda text: self.notify_referents(tenant, text)  # noqa: E731
        updated = self.store.claim_driver_answer(tenant.id, claim_id, sinistres.STEP_OF_FIELD[field], field,
                                                 value, next_step)
        if updated is None:
            return "Vous avez déjà répondu à cette question."
        if field == "injuries" and value:
            notify(f"🚑 BLESSÉS dans l'accident de {who} ({veh}). Appelez le chauffeur et les secours si nécessaire.")
        if next_step == "photos":
            self.reply(tenant, chat_id, sinistres.PHOTOS_TEXT, driver)
            summary = sinistres.driver_summary(updated)
            if summary:
                notify(f"Accident de {who} ({veh}) : {summary}. Dossier à compléter : {_claims_link(tenant, claim_id)}")
        else:
            self._claim_question(tenant, driver, chat_id, next_step, claim_id)
        return None

    # -- accident déclaré par un référent (chauffeur dans l'incapacité) -----------------------------------

    def _referent_claim(self, tenant, chat_id) -> dict | None:
        if chat_id not in tenant.referent_chat_ids:
            return None
        state = self.store.chat_state(tenant.id, chat_id, sinistres.photo_window(datetime.now(timezone.utc)))
        return state if state and state.get("etape") == "sinistre" else None

    def _notify_other_referents(self, tenant, chat_id, text: str) -> None:
        for other in tenant.referent_chat_ids:
            if other != chat_id:
                self._alert(tenant, other, text)

    def _accident_start(self, tenant, chat_id) -> None:
        if not hasattr(self.store, "open_claim"):
            return self.reply(tenant, chat_id, "Les sinistres ne sont pas disponibles.", menu=REFERENT_MENU)
        vehicles = self.store.list_vehicles(tenant.id)
        if not vehicles:
            return self.reply(tenant, chat_id, "Aucun véhicule n'est enregistré.", menu=REFERENT_MENU)
        rows = [[(v.label, f"sr:v:{v.id.hex}") for v in vehicles[i:i + 2]] for i in range(0, len(vehicles), 2)]
        rows.append([("Annuler", "sr:x:")])
        self.reply(tenant, chat_id, "Déclaration d'un accident à la place du chauffeur. Quel véhicule est "
                                    "accidenté ?", buttons=rows)

    def _referent_accident(self, tenant, chat_id, verb: str, ref: str) -> str | None:
        if verb == "x":
            return "Déclaration annulée : rien n'a été enregistré."
        vehicle = next((v for v in self.store.list_vehicles(tenant.id) if v.id.hex == ref), None)
        if vehicle is None:
            return "Ce véhicule n'est plus actif : rien n'a été enregistré."
        driver = next((d for d in self.store.list_drivers(tenant.id) if d.vehicle_id == vehicle.id), None)
        now = datetime.now(timezone.utc)
        text = (f"Accident déclaré par le référent pour {driver.full_name if driver else 'le chauffeur'}, "
                "dans l'incapacité de le signaler.")
        incident = Incident("accident", vehicle.id, driver.id if driver else None, now, text)
        incident_id = self.store.open_incident(tenant.id, incident)
        claim_id = self.store.open_claim(tenant.id, incident_id, incident, created_by=f"referent:{chat_id}")
        self.store.audit(tenant.id, f"referent:{chat_id}", "sinistre_ouvert", "claim", claim_id,
                         {"incident": str(incident_id), "par": "referent"})
        self.store.set_chat_state(tenant.id, chat_id, {"etape": "sinistre", "claim": claim_id.hex,
                                                       "vehicule": vehicle.label,
                                                       "chauffeur": driver.full_name if driver else None})
        self.reply(tenant, chat_id, f"Dossier ouvert pour {vehicle.label}"
                                    f"{f' ({driver.full_name})' if driver else ''}. Trois questions rapides :")
        self._claim_question(tenant, None, chat_id, "tiers", claim_id)
        self._notify_other_referents(tenant, chat_id, f"🚨 Accident de {vehicle.label}"
                                     f"{f' ({driver.full_name})' if driver else ''} déclaré par un référent : "
                                     "le chauffeur ne peut pas le signaler.")
        return None

    def _referent_claim_message(self, tenant, msg, text: str) -> bool:
        """Photos et lieu envoyés par le référent après les questions. True si le message est pris en charge."""
        state = self._referent_claim(tenant, msg.chat_id)
        if not state:
            return False
        claim_id = uuid.UUID(hex=state["claim"])
        claim = self.store.claim_brief(tenant.id, claim_id)
        if claim is None:
            self.store.set_chat_state(tenant.id, msg.chat_id, None)
            return False
        if msg.photo_file_id or msg.document_file_id:
            content, path = self.messenger.download_file(msg.photo_file_id or msg.document_file_id)
            stored, media_type = compress_image(content, media_type_for(path, msg.document_mime))
            key = self.files.save(tenant.slug, stored, media_type)
            vehicle_id = claim["vehicle_id"]
            kind = "constat" if "constat" in text.lower() else "photo_sinistre"
            self.store.add_claim_piece(tenant.id, claim_id, vehicle_id, kind=kind, title=sinistres.PIECE_KINDS[kind],
                                       file_key=key, media_type=media_type, added_by=f"referent:{msg.chat_id}",
                                       note=text[:300] or None)
            self.store.set_chat_state(tenant.id, msg.chat_id, state)   # le délai repart de cette photo
            self.reply(tenant, msg.chat_id, "Photo rangée dans le dossier de l'accident. Envoyez les autres, puis "
                                            "écrivez le lieu de l'accident.")
            return True
        if claim["driver_step"] == "photos" and text and not text.startswith("/") and MENU_CHOICES.get(_fold(re.sub(r"^\W+", "", text))) is None:
            self.store.claim_location(tenant.id, claim_id, text[:300])
            self.store.set_chat_state(tenant.id, msg.chat_id, None)
            self.reply(tenant, msg.chat_id, "Lieu noté. Le dossier est à compléter dans l'espace client : "
                                            f"{_claims_link(tenant, claim_id)}", menu=REFERENT_MENU)
            return True
        return False

    def _claim_question(self, tenant, driver, chat_id, step: str, claim_id) -> None:
        text, buttons = sinistres.question(step, claim_id)
        self.reply(tenant, chat_id, text, driver, buttons=buttons)

    def _open_claim(self, tenant, driver, msg, incident_id, text: str) -> bool:
        """Accident : le dossier sinistre s'ouvre et la première question part au chauffeur, par boutons."""
        if not (hasattr(self.store, "open_claim") and self.has_buttons):
            return False
        try:
            claim_id = self.store.open_claim(tenant.id, incident_id,
                                             Incident("accident", driver.vehicle_id, driver.id, msg.sent_at, text))
        except Exception:
            log.exception("Dossier sinistre non ouvert (%s)", tenant.slug)
            return False
        if claim_id is None:
            return False
        self.store.audit(tenant.id, "agent", "sinistre_ouvert", "claim", claim_id, {"incident": str(incident_id)})
        self.reply(tenant, msg.chat_id, "Accident enregistré, le référent est prévenu. Si quelqu'un est blessé, "
                                        "appelez d'abord les secours. Trois questions rapides :", driver)
        self._claim_question(tenant, driver, msg.chat_id, "tiers", claim_id)
        return True

    def _claim_for_photo(self, tenant, driver):
        if not hasattr(self.store, "driver_open_claim"):
            return None
        claim = self.store.driver_open_claim(tenant.id, driver.id, sinistres.photo_window(datetime.now(timezone.utc)))
        return claim if claim and claim.get("vehicle_id") else None

    # -- avance carburant donnée par boutons ------------------------------------------------------------

    def _advance_start(self, tenant, chat_id) -> None:
        drivers = self.store.list_drivers(tenant.id)
        if not drivers:
            return self.reply(tenant, chat_id, "Aucun chauffeur n'est enregistré.", menu=REFERENT_MENU)
        self.store.set_chat_state(tenant.id, chat_id, None)
        rows = [[(d.full_name, f"av:d:{d.id.hex}") for d in drivers[i:i + 2]] for i in range(0, len(drivers), 2)]
        rows.append([("Annuler", "av:x:")])
        self.reply(tenant, chat_id, "À quel chauffeur remettez-vous l'avance carburant ?", buttons=rows)

    def _advance_driver(self, tenant, ref: str):
        return next((d for d in self.store.list_drivers(tenant.id) if d.id.hex == ref), None)

    def _advance_amounts(self, tenant, chat_id, driver) -> None:
        amounts = tenant.rules.advance_amounts_fcfa
        rows = [[(fcfa(a), f"av:m:{driver.id.hex}:{a}") for a in amounts[i:i + 2]] for i in range(0, len(amounts), 2)]
        rows.append([("Autre montant", f"av:a:{driver.id.hex}"), ("Annuler", "av:x:")])
        self.reply(tenant, chat_id, f"Quel montant remettez-vous à {driver.full_name} ?", buttons=rows)

    def _advance_method(self, tenant, chat_id, driver, amount: int) -> None:
        key = f"{driver.id.hex}:{amount}"
        self.reply(tenant, chat_id, f"Avance de {fcfa(amount)} à {driver.full_name}. Comment l'avez-vous remise ?",
                   buttons=[[("💵 En espèces", f"av:e:{key}"), ("📱 Par Mobile Money", f"av:w:{key}")],
                            [("Annuler", "av:x:")]])

    def _advance_step(self, tenant, chat_id, verb: str, ref: str, message_id) -> str | None:
        if verb == "x":
            self.store.set_chat_state(tenant.id, chat_id, None)
            return "Avance annulée : rien n'a été enregistré."
        driver_ref, _, amount = ref.partition(":")
        driver = self._advance_driver(tenant, driver_ref)
        if driver is None:
            return "Ce chauffeur n'est plus actif : rien n'a été enregistré."
        if verb == "d":
            return self._advance_amounts(tenant, chat_id, driver)
        if verb == "a":
            self.store.set_chat_state(tenant.id, chat_id, {"etape": "avance_montant", "chauffeur": driver.id.hex})
            return self.reply(tenant, chat_id, f"Écrivez le montant remis à {driver.full_name}, en FCFA "
                                               "(par exemple 35000).")
        if verb == "m":
            return self._advance_method(tenant, chat_id, driver, int(amount))
        if verb in ("e", "w"):
            # Un seul enregistrement par message, même si le bouton est touché deux fois.
            marker = None
            if message_id:
                marker = self.store.record_message(tenant.id, channel=self.channel, direction="in", chat_id=chat_id,
                                                   external_id=f"avance:{message_id}", body=f"avance {amount}")
                if marker is None:
                    return "Cette avance est déjà enregistrée."
            today = datetime.now(tenant.tz).date()
            self._give_advance(tenant, chat_id, driver, int(amount), "especes" if verb == "e" else "mobile_money",
                               today, marker=marker)
            return None
        raise ValueError(f"Étape d'avance inconnue : {verb}")

    def _typed_amount(self, tenant, msg, text: str) -> bool:
        """Montant tapé après « Autre montant ». True si le message a été pris en charge."""
        state = self.store.chat_state(tenant.id, msg.chat_id,
                                      datetime.now(timezone.utc) - timedelta(minutes=ADVANCE_STATE_MINUTES))
        if not state or state.get("etape") != "avance_montant":
            return False
        self.store.set_chat_state(tenant.id, msg.chat_id, None)
        m = re.fullmatch(r"(\d[\d .]*)\s*(?:f|fcfa|francs?)?", text.strip(), flags=re.IGNORECASE)
        if not m:
            return False   # autre message : l'avance en cours est abandonnée
        amount = int(re.sub(r"\D", "", m[1]))
        driver = self._advance_driver(tenant, state.get("chauffeur", ""))
        if driver is None:
            self.reply(tenant, msg.chat_id, "Ce chauffeur n'est plus actif : rien n'a été enregistré.",
                       menu=REFERENT_MENU)
        elif not 0 < amount <= 10_000_000:
            self.store.set_chat_state(tenant.id, msg.chat_id, state)
            self.reply(tenant, msg.chat_id, "Ce montant n'est pas valable. Écrivez-le en chiffres, par exemple 35000.")
        else:
            self._advance_method(tenant, msg.chat_id, driver, amount)
        return True

    def _pending_receipts(self, tenant, chat_id) -> None:
        rows, total = self.store.expenses_to_review(tenant.id)
        if not rows:
            return self.reply(tenant, chat_id, "Aucun reçu à vérifier.", menu=REFERENT_MENU)
        names = {d.id: d.full_name for d in self.store.list_drivers(tenant.id, with_inactive=True)}
        labels = {v.id: v.label for v in self.store.list_vehicles(tenant.id)}
        head = f"{total} reçu{'s' if total > 1 else ''} à vérifier"
        self.reply(tenant, chat_id, head + (f", voici les {len(rows)} plus anciens :" if total > len(rows) else " :"),
                   menu=REFERENT_MENU)
        for expense_id, e in rows:
            ref = expense_ref(expense_id)
            details = ", ".join(x for x in (fcfa(e.amount_fcfa) if e.amount_fcfa is not None else None,
                                            f"{num(e.liters)} L" if e.liters else None,
                                            f"le {e.spent_on:%d/%m/%Y}" if e.spent_on else None) if x)
            who = names.get(e.driver_id, "chauffeur inconnu")
            veh = labels.get(e.vehicle_id, "sans véhicule")
            lines = [f"Reçu {e.category} de {who} ({veh}) : {details or 'montant illisible'}."]
            lines += [f"• {ANOMALY_TITLES.get(a.get('code'), a.get('code'))} : {a.get('texte')}"
                      for a in e.anomalies if a.get("texte")]
            self._alert(tenant, chat_id, "\n".join(lines), [("✅ Valider", f"dep:v:{ref}"), ("❌ Rejeter", f"dep:r:{ref}")],
                        e.receipt_file_key)

    # -- point d'entrée ---------------------------------------------------------------------------

    def handle(self, tenant: Tenant, msg: IncomingMessage, today: date | None = None) -> None:
        today = today or date.today()
        try:
            driver = self.store.find_driver_by_telegram(tenant.id, msg.user_id)
            first_time = self.store.record_message(
                tenant.id, channel=self.channel, direction="in", chat_id=msg.chat_id,
                external_id=str(msg.message_id), body=msg.text, driver_id=driver.id if driver else None)
        except Exception:
            # Base de données indisponible (quota de l'hébergeur épuisé, stockage plein, coupure) : rien ne
            # peut être enregistré, mais le chauffeur doit le savoir plutôt que de parler à un bot muet.
            self._warn_unavailable(tenant, msg.chat_id)
            raise
        if first_time is None:
            return  # mise à jour déjà traitée (renvoi Telegram)
        try:
            self._dispatch(tenant, msg, driver, today)
        except Exception as err:
            # Le message est déjà marqué comme reçu : on demande au chauffeur de le renvoyer
            # plutôt que de le perdre en silence. L'erreur reste journalisée par l'appelant, et sa cause
            # est gardée dans le journal d'audit (lisible sans accès aux journaux de l'hébergeur).
            self._audit_quiet(tenant, "agent", "traitement_echec", "message", first_time,
                              {"erreur": _error_text(err), "photo": bool(msg.photo_file_id or msg.document_file_id)})
            try:
                self.reply(tenant, msg.chat_id, "Je n'ai pas pu traiter ce message à cause d'un problème "
                                                "technique. Merci de le renvoyer dans quelques minutes.", driver)
            except Exception:
                pass
            raise

    def _warn_unavailable(self, tenant: Tenant, chat_id: int) -> None:
        """Message direct, sans passer par la base, au plus une fois par conversation et par demi-heure."""
        key = (tenant.id, chat_id)
        with _UNAVAILABLE_LOCK:
            now = clock.monotonic()
            if now < _UNAVAILABLE_WARNED.get(key, 0.0):
                return
            _UNAVAILABLE_WARNED[key] = now + UNAVAILABLE_WARN_S
        try:
            self.messenger.send_message(chat_id, UNAVAILABLE_TEXT)
        except Exception:
            with _UNAVAILABLE_LOCK:
                _UNAVAILABLE_WARNED.pop(key, None)   # pas remis : le prochain message réessaiera
            log.exception("Avertissement « service indisponible » non envoyé")

    def _dispatch(self, tenant: Tenant, msg: IncomingMessage, driver: Driver | None, today: date) -> None:
        text = (msg.text or "").strip()
        if text.startswith("/start"):
            return self._start(tenant, msg, text.removeprefix("/start").strip())

        command = text.split()[0].lower() if text else ""
        choice = MENU_CHOICES.get(_fold(re.sub(r"^\W+", "", text))) if 0 < len(text) < 40 else None
        if msg.chat_id in tenant.referent_chat_ids:
            if text and (self._typed_amount(tenant, msg, text) or self._typed_received(tenant, msg, text)):
                return
            if choice == "accident":
                return self._accident_start(tenant, msg.chat_id)
            if self._referent_claim_message(tenant, msg, text):
                return
            if choice == "avance":
                return self._advance_start(tenant, msg.chat_id)
            if choice == "soldes":
                return self._all_balances(tenant, msg.chat_id)
            if choice == "a_verifier":
                return self._pending_receipts(tenant, msg.chat_id)
            if choice == "pleins":
                day = msg.sent_at.astimezone(tenant.tz).date()
                return self.reply(tenant, msg.chat_id, recap_pleins.text(self.store, tenant.id, day, "Pleins du jour",
                                                                  str(tenant.tz))
                                  or "Aucun plein reçu aujourd'hui.", menu=REFERENT_MENU)
            if choice == "aide" and driver is None:
                return self.reply(tenant, msg.chat_id, REFERENT_HELP, menu=REFERENT_MENU)
            if command in ("/avance", "/solde", "/valider", "/rejeter", "/referent"):
                return self._referent_command(tenant, msg, command, text, today)

        manager = msg.chat_id in tenant.referent_chat_ids or msg.chat_id in tenant.direction_chat_ids
        if manager and self.assistant is not None and text:
            if command in ("/q", "/question"):
                rest = text.split(maxsplit=1)[1:]
                if rest:
                    return self._question(tenant, msg.chat_id, rest[0])
                return self.reply(tenant, msg.chat_id, "Écrivez votre question après /q. Exemple : "
                                                       "/q quel véhicule consomme le plus ce mois-ci ?")
            if driver is None and not text.startswith("/"):
                return self._question(tenant, msg.chat_id, text)

        if driver is None and msg.chat_id in tenant.referent_chat_ids:
            # Référent sans compte chauffeur : il est reconnu, on lui rappelle ses commandes.
            return self.reply(tenant, msg.chat_id,
                              f"Bonjour. Vous êtes enregistré comme référent flotte de {tenant.name} : "
                              "vous recevez les alertes et les reçus à vérifier.\n\n" + REFERENT_HELP, menu=REFERENT_MENU)

        if driver is None:
            return self.reply(tenant, msg.chat_id,
                              "Bonjour. Je ne vous reconnais pas encore : demandez votre lien "
                              "d'activation au référent flotte, puis ouvrez-le.\n\n"
                              f"Votre identifiant Telegram : {msg.user_id}")

        if text.lower() in ("/aide", "/help", "aide") or choice == "aide":
            return self.reply(tenant, msg.chat_id, HELP, driver, menu=DRIVER_MENU)
        if text.lower().startswith("/echeances") or choice == "echeances":
            return self._deadlines(tenant, driver, msg.chat_id, today)
        if command == "/solde" or choice == "solde":
            return self._driver_balance(tenant, driver, msg.chat_id)
        if choice == "prise":
            return self._custody_take_start(tenant, driver, msg.chat_id)
        if choice == "remise":
            return self._custody_return_start(tenant, driver, msg.chat_id)
        if text and not (msg.photo_file_id or msg.document_file_id) and (
                self._typed_return(tenant, driver, msg, text) or self._typed_spend(tenant, driver, msg, text)):
            return
        if text and not (msg.photo_file_id or msg.document_file_id) and self._typed_km(tenant, driver, msg, text):
            return
        answer = re.fullmatch(r"(oui|non)\W*(\d[\d .]*)?\W*", text.lower())
        if answer:
            change = None if answer[2] else self.store.pending_vehicle_change(
                tenant.id, driver.id, msg.sent_at - timedelta(hours=tenant.rules.vehicle_change_answer_hours))
            if change:
                return self._answer_vehicle_change(tenant, driver, msg.chat_id, change, answer[1] == "oui")
            pending = [a for a in self.store.advances(tenant.id, driver.id) if a.status == "en_attente"]
            if answer[2]:
                amount = int(re.sub(r"\D", "", answer[2]))
                pending = [a for a in pending if a.amount_fcfa == amount]
            if len(pending) == 1:
                return self._confirm_advance(tenant, driver, msg.chat_id, pending[0], answer[1] == "oui")
            if len(pending) > 1:
                listed = ", ".join(f"{fcfa(a.amount_fcfa)} du {a.given_on:%d/%m}" for a in pending)
                return self.reply(tenant, msg.chat_id, f"Plusieurs avances attendent votre réponse ({listed}). "
                                                       "Répondez avec le montant, par exemple « OUI "
                                                       f"{pending[0].amount_fcfa:.0f} ».", driver)
        if msg.photo_file_id or msg.document_file_id:
            return self._document(tenant, driver, msg)
        return self._text(tenant, driver, msg, text)

    # -- cas ----------------------------------------------------------------------------------------

    def _start(self, tenant: Tenant, msg: IncomingMessage, code: str) -> None:
        known = self.store.find_driver_by_telegram(tenant.id, msg.user_id)
        if known:
            return self.reply(tenant, msg.chat_id, f"Bonjour {known.full_name}, vous êtes déjà inscrit.\n\n{HELP}", known,
                              menu=DRIVER_MENU)
        driver = self.store.link_driver(tenant.id, code, msg.user_id, msg.chat_id) if code else None
        contact = self.store.link_contact(tenant.id, code, msg.chat_id) if code and driver is None else None
        if contact:
            # Utilisateur de l'espace client : il reçoit désormais les alertes sur ce compte Telegram.
            self.store.audit(tenant.id, "espace", "alertes_telegram", "client_user", None,
                             {"telegram_chat_id": msg.chat_id, "role": contact["role"]})
            if contact["role"] == "gestion":
                return self.reply(tenant, msg.chat_id, f"Bonjour {contact['full_name']}. Vous recevrez ici les "
                                  f"alertes de la flotte {tenant.name} et les reçus à vérifier.\n\n" + REFERENT_HELP,
                                  menu=REFERENT_MENU)
            return self.reply(tenant, msg.chat_id, f"Bonjour {contact['full_name']}. Vous recevrez ici les alertes "
                              f"importantes de la flotte {tenant.name} (documents à moins de 7 jours ou expirés).")
        if driver is None:
            return self.reply(tenant, msg.chat_id,
                              "Ce lien d'activation n'est pas valable. Demandez-en un nouveau au référent flotte.")
        self.store.audit(tenant.id, "chauffeur", "liaison_telegram", "driver", driver.id,
                         {"telegram_user_id": msg.user_id})
        vehicle = self.store.get_vehicle(tenant.id, driver.vehicle_id) if driver.vehicle_id else None
        veh = f" Véhicule affecté : {vehicle.label}." if vehicle else " Aucun véhicule ne vous est affecté pour l'instant."
        self.reply(tenant, msg.chat_id, f"Bienvenue {driver.full_name}.{veh}\n\n{HELP}", driver, menu=DRIVER_MENU)
        self.notify_referents(tenant, f"{driver.full_name} a activé l'assistant flotte sur Telegram.")

    def _deadlines(self, tenant: Tenant, driver: Driver, chat_id: int, today: date) -> None:
        if not driver.vehicle_id:
            return self.reply(tenant, chat_id, "Aucun véhicule ne vous est affecté.", driver)
        docs = self.store.current_documents(tenant.id, driver.vehicle_id)
        plans = [p for p in self.store.maintenance_plans(tenant.id) if p.vehicle_id == driver.vehicle_id]
        if not docs and not plans:
            return self.reply(tenant, chat_id, "Aucune échéance n'est encore enregistrée pour votre véhicule.", driver)
        label = docs[0].vehicle_label if docs else plans[0].vehicle_label
        lines = [f"Échéances de {label} :"]
        if docs:
            lines.append("Documents")
        for d in docs:
            when = d.expires_on.strftime("%d/%m/%Y") if d.expires_on else "date à saisir"
            lines.append(f"• {DOC_LABELS.get(d.doc_type, d.doc_type).capitalize()} : {when} "
                         f"({document_status(d.expires_on, today).value})")
        if plans:
            lines.append("Entretiens")
        for p in plans:
            due = maintenance_due(interval_km=p.interval_km, interval_months=p.interval_months,
                                  last_done_km=p.last_done_km, last_done_on=p.last_done_on,
                                  current_km=p.current_km, today=today, rules=tenant.rules)
            lines.append(f"• {p.operation} : {maintenance_next_text(due) or 'dernière intervention à saisir'} "
                         f"({due.status.value})")
        self.reply(tenant, chat_id, "\n".join(lines), driver)

    def _document(self, tenant: Tenant, driver: Driver, msg: IncomingMessage) -> None:
        file_id = msg.photo_file_id or msg.document_file_id
        content, path = self.messenger.download_file(file_id)
        media_type = media_type_for(path, msg.document_mime)
        # L'agent lit la photo d'origine ; seule une version allégée est rangée, et seulement quand elle sert
        # après la lecture (reçu, document, sinistre, photo illisible). La photo du tableau de bord n'est pas
        # gardée : kilométrage, carburant et voyants lus suffisent, et le stockage de la base est limité.
        stored, media_type_out = compress_image(content, media_type)
        vehicle = self._current_vehicle(tenant, driver)
        custody = self._custody_state(tenant, driver, msg)
        if custody and custody.get("garde") == "remise":
            # Remise des clés : la photo est celle du véhicule sous la garde du chauffeur.
            held = self._held(tenant, driver)
            if held:
                vehicle = self.store.get_vehicle(tenant.id, held["vehicle_id"]) or vehicle
        context = f"Véhicule du chauffeur : {vehicle.label} ({vehicle.plate or 'immatriculation inconnue'})." if vehicle else ""
        if msg.text:
            context += f" Légende du chauffeur : {msg.text}"

        try:
            ex = self.reader.extract(content, media_type, context)
        except Exception as err:   # lecture refusée, réponse illisible, ou service de lecture indisponible
            if not (custody and vehicle) and not isinstance(err, (ExtractionRefused, ValueError, KeyError)):
                raise   # service momentanément indisponible : le chauffeur est invité à renvoyer la photo
            self._record_usage(tenant, getattr(err, "usage", None), ok=False)
            key = self._store(tenant, stored, media_type_out)
            log.warning("Lecture de photo impossible (%s, pièce %s) : %s", tenant.slug, key, _error_text(err))
            self._audit_quiet(tenant, "agent", "lecture_echec", "file", None, {"key": key, "err": _error_text(err)})
            if custody and vehicle:
                # Prise ou remise des clés : elle est enregistrée avec la photo, sans le kilométrage, plutôt
                # que de faire renvoyer la photo au chauffeur.
                return self._custody_unread(tenant, driver, msg, custody, vehicle, key, hashlib.sha256(content).hexdigest())
            self.reply(tenant, msg.chat_id, "Je n'ai pas réussi à lire cette photo. Je la transmets au référent.", driver)
            self.notify_referents(tenant, f"Photo illisible envoyée par {driver.full_name} (pièce {key}).")
            return

        self._record_usage(tenant, ex.usage, ok=True, kind=ex.kind)
        key = None if ex.kind == "tableau_de_bord" else self._store(tenant, stored, media_type_out)
        self.store.audit(tenant.id, "agent", "lecture", "file", None,
                         {"key": key, "kind": ex.kind, "confidence": ex.confidence})
        log.info("Photo lue (%s) : %s %s, confiance %.2f, manquants %s", tenant.slug, ex.kind,
                 ex.doc_type or "", ex.confidence, ex.missing_required())
        rules = tenant.rules
        sure = ex.confidence >= rules.min_extraction_confidence and not ex.missing_required()
        vehicle = self._vehicle_by_plate(tenant, driver, vehicle, ex)

        if ex.kind in CATEGORY_BY_KIND:
            return self._expense(tenant, driver, vehicle, msg, ex, key, sure, hashlib.sha256(content).hexdigest())
        if ex.kind == "tableau_de_bord":
            sha256 = hashlib.sha256(content).hexdigest()
            if not custody:
                self._dashboard(tenant, driver, vehicle, msg, ex, sure, key, sha256)
                return
            try:
                reading_id, shown = self._dashboard(tenant, driver, vehicle, msg, ex, sure, key, sha256,
                                                    propose=False)
            except Exception as err:
                # Les contrôles du relevé (carburant, Wialon, alertes) ne doivent jamais empêcher la prise ou
                # la remise des clés : la garde est enregistrée sur le relevé brut.
                log.exception("Relevé du tableau de bord en échec pendant une %s (%s)", custody["garde"], tenant.slug)
                self._audit_quiet(tenant, "agent", "releve_echec", "file", None, {"key": key, "err": _error_text(err)})
                reading_id, shown = self._raw_reading(tenant, driver, vehicle, msg, ex, key, sha256), vehicle
            self._custody_photo(tenant, driver, msg, custody, reading_id, shown, ex, sure)
            return
        if custody:
            self.reply(tenant, msg.chat_id, "Pour la prise ou la remise du véhicule, j'attends la photo du tableau "
                                            "de bord (compteur et jauge visibles).", driver)
        if ex.kind == "document_vehicule":
            return self._vehicle_document(tenant, driver, vehicle, msg, ex, key, sure)
        claim = self._claim_for_photo(tenant, driver)
        if claim and key:
            kind = "constat" if "constat" in f"{ex.summary or ''} {msg.text or ''}".lower() else "photo_sinistre"
            self.store.add_claim_piece(tenant.id, claim["id"], claim["vehicle_id"], kind=kind,
                                       title=sinistres.PIECE_KINDS[kind], file_key=key, media_type=media_type_out,
                                       added_by=f"chauffeur:{driver.id}", note=ex.summary or None)
            self.reply(tenant, msg.chat_id, "Photo rangée dans le dossier de l'accident. Envoyez les autres photos, "
                                            "puis écrivez le lieu de l'accident.", driver)
            self.notify_referents(tenant, f"📷 Photo de l'accident envoyée par {driver.full_name} : {ex.summary}. "
                                          f"Dossier : {_claims_link(tenant, claim['id'])}", photo_key=key)
            return
        self.reply(tenant, msg.chat_id, "Photo bien reçue, je la transmets au référent.", driver)
        self.notify_referents(tenant, f"Photo de {driver.full_name} : {ex.summary} (pièce {key}).")

    def _store(self, tenant: Tenant, content: bytes, media_type: str) -> str | None:
        """Range une pièce ; None si le stockage échoue (base pleine, par exemple) : la lecture et
        l'enregistrement des informations continuent sans la photo."""
        try:
            return self.files.save(tenant.slug, content, media_type)
        except Exception as err:
            erreurs.record(f"rangement d'une pièce ({tenant.slug})", err)
            log.exception("Pièce non rangée (%s)", tenant.slug)
            self._audit_quiet(tenant, "agent", "stockage_echec", "file", None, {"erreur": _error_text(err)})
            return None

    def _question(self, tenant: Tenant, chat_id: int, question: str) -> None:
        """Question de la direction : réponse calculée sur les données du client, lecture seule."""
        try:
            answer = self.assistant.ask(tenant, chat_id, question, telemetry=self.telemetry)
        except Exception as err:
            erreurs.record(f"question de la direction ({tenant.slug})", err)
            log.exception("Assistant direction en échec (%s)", tenant.slug)
            return self.reply(tenant, chat_id, "Je n'arrive pas à répondre pour le moment. "
                                               "Réessayez dans quelques minutes.")
        self._record_usage(tenant, answer.usage, ok=True, kind="question_direction")
        self.store.audit(tenant.id, "agent", "question_direction", "message", None,
                         {"chat_id": chat_id, "outils": answer.tools_used})
        self.reply(tenant, chat_id, answer.text)

    def _record_usage(self, tenant: Tenant, usage, *, ok: bool, kind: str | None = None) -> None:
        """Jetons consommés par la lecture : un échec d'enregistrement ne bloque jamais le chauffeur."""
        if usage is None:
            return
        try:
            self.store.record_ai_usage(tenant.id, usage, purpose=kind or "lecture", ok=ok)
            self._check_quota(tenant)
        except Exception:
            log.exception("Consommation Claude non enregistrée (%s)", tenant.slug)

    def _check_quota(self, tenant: Tenant) -> None:
        """Quota mensuel de lectures attribué par FALCON : le bot continue de lire au-delà, mais les
        référents sont prévenus une fois à 80 % et une fois à 100 % (le dépassement est facturé)."""
        quota = quota_of(tenant)
        if not quota:
            return
        now = datetime.now(tenant.tz)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        used = self.store.count_ai_usage(tenant.id, month_start)
        ref = uuid.uuid5(uuid.NAMESPACE_URL, f"falcon-fleet/quota-claude/{tenant.id}/{now:%Y-%m}")
        sent = self.store.alerts_sent(tenant.id, "quota_claude", ref)
        stage = next((s for s in sorted(QUOTA_STAGES, reverse=True) if used * 100 >= s * quota), None)
        if stage is None or str(stage) in sent:
            return
        for s in QUOTA_STAGES:  # 100 % atteint d'un coup : on n'envoie pas l'alerte 80 % après coup
            if s <= stage:
                self.store.mark_alert_sent(tenant.id, "quota_claude", ref, str(s))
        self.store.audit(tenant.id, "agent", "quota_claude", "tenant", tenant.id, {"utilise": used, "quota": quota})
        if stage >= 100:
            text = (f"Quota de lectures de photos du mois atteint : {used} sur {quota}. L'assistant continue de lire "
                    "les photos ; le dépassement sera facturé par FALCON.")
        else:
            text = f"{stage} % du quota de lectures de photos du mois utilisés : {used} sur {quota}."
        self.notify_referents(tenant, text)

    # -- garde du véhicule : prise et remise des clés ------------------------------------------------

    def _manager_label(self, tenant) -> str:
        name = (tenant.settings.get("vehicle_manager") or "").strip()
        return f"Au gestionnaire ({name})" if name else "Au gestionnaire des véhicules"

    def _to_manager(self, tenant) -> str:
        name = (tenant.settings.get("vehicle_manager") or "").strip()
        return f"à {name}" if name else "au gestionnaire des véhicules"

    def _current_vehicle(self, tenant, driver):
        """Véhicule que le chauffeur a en main : celui de sa garde en cours (« Je prends le véhicule »),
        sinon celui qui lui est affecté. Une prise déclarée vaut affectation pour les reçus et signalements."""
        held = self._held(tenant, driver)
        if held:
            vehicle = self.store.get_vehicle(tenant.id, held["vehicle_id"])
            if vehicle:
                return vehicle
        return self.store.get_vehicle(tenant.id, driver.vehicle_id) if driver.vehicle_id else None

    def _held(self, tenant, driver) -> dict | None:
        """Garde en cours du chauffeur (la plus récente)."""
        mine = [k for k in self.store.open_custodies(tenant.id) if k["driver_id"] == driver.id]
        return mine[-1] if mine else None

    def _custody_state(self, tenant, driver, msg) -> dict | None:
        state = self.store.chat_state(tenant.id, msg.chat_id, msg.sent_at - timedelta(minutes=CUSTODY_STATE_MINUTES))
        return state if state and state.get("garde") else None

    def _custody_take_start(self, tenant, driver, chat_id) -> None:
        held = self._held(tenant, driver)
        if held:
            v = self.store.get_vehicle(tenant.id, held["vehicle_id"])
            when = held["taken_at"].astimezone(tenant.tz)
            note = (f"Le {v.label if v else 'véhicule'} est déjà sous votre garde depuis le {when:%d/%m à %H:%M}. "
                    "Si vous prenez un autre véhicule, sa photo clôt cette garde. ")
        else:
            note = ""
        self.store.set_chat_state(tenant.id, chat_id, {"garde": "prise"})
        self.reply(tenant, chat_id, note + "Envoyez maintenant la photo du tableau de bord du véhicule que vous "
                                           "prenez (compteur et jauge visibles).", driver, menu=DRIVER_MENU)

    def _custody_return_start(self, tenant, driver, chat_id) -> None:
        held = self._held(tenant, driver)
        if not held:
            return self.reply(tenant, chat_id, "Aucune prise de véhicule n'est enregistrée à votre nom. À la prise "
                                               "d'un véhicule, appuyez sur « Je prends le véhicule ».", driver,
                              menu=DRIVER_MENU)
        v = self.store.get_vehicle(tenant.id, held["vehicle_id"])
        others = [d for d in self.store.list_drivers(tenant.id) if d.id != driver.id]
        rows = [[(self._manager_label(tenant), "gr:g:")]]
        rows += [[(d.full_name, f"gr:d:{d.id.hex}") for d in others[i:i + 2]] for i in range(0, len(others), 2)]
        rows.append([("Annuler", "gr:x:")])
        self.reply(tenant, chat_id, f"À qui remettez-vous les clés du {v.label if v else 'véhicule'} ?", driver,
                   buttons=rows)

    def _custody_recipient(self, tenant, driver, chat_id, verb: str, ref: str) -> str | None:
        if verb == "x":
            self.store.set_chat_state(tenant.id, chat_id, None)
            return "Remise annulée : le véhicule reste sous votre garde."
        held = self._held(tenant, driver)
        if not held:
            return "Aucune prise de véhicule n'est enregistrée à votre nom."
        if verb == "d":
            to = next((d for d in self.store.list_drivers(tenant.id) if d.id.hex == ref), None)
            if to is None:
                return "Ce chauffeur n'est plus actif."
            state, to_whom = {"garde": "remise", "to": "chauffeur", "to_driver": ref}, f"à {to.full_name}"
        elif verb == "g":
            state, to_whom = {"garde": "remise", "to": "gestionnaire"}, self._to_manager(tenant)
        else:
            raise ValueError(f"Remise inconnue : {verb}")
        self.store.set_chat_state(tenant.id, chat_id, state)
        return (f"Remise {to_whom}. Envoyez maintenant la photo du tableau de bord (compteur et jauge visibles) "
                "pour la terminer.")

    def _custody_photo(self, tenant, driver, msg, state, reading_id, vehicle, ex: Extraction, sure) -> None:
        """Photo du tableau de bord qui suit « Je prends » ou « Je remets » : ouvre ou clôt la garde."""
        at = msg.sent_at
        when = at.astimezone(tenant.tz)
        km = ex.odometer_km if sure else None
        km_text = f", compteur {num(km)} km" if km else ""
        point = {"reading_id": reading_id, "km": km, "fuel_pct": ex.fuel_level_pct if sure else None}
        if vehicle is None:
            return self.reply(tenant, msg.chat_id, "Je n'ai pas reconnu le véhicule sur cette photo : la "
                                                   f"{'prise' if state['garde'] == 'prise' else 'remise'} n'est pas "
                                                   "encore enregistrée. Renvoyez une photo où le compteur est bien "
                                                   "lisible.", driver)
        opens = self.store.open_custodies(tenant.id)
        if state["garde"] == "remise":
            held = next((k for k in reversed(opens) if k["driver_id"] == driver.id), None)
            if held is None:
                self.store.set_chat_state(tenant.id, msg.chat_id, None)
                return self.reply(tenant, msg.chat_id, "Aucune prise de véhicule n'est enregistrée à votre nom.",
                                  driver, menu=DRIVER_MENU)
            if held["vehicle_id"] != vehicle.id:
                kept = self.store.get_vehicle(tenant.id, held["vehicle_id"])
                return self.reply(tenant, msg.chat_id, f"Cette photo semble être celle du {vehicle.label}, alors "
                                                       f"que vous remettez le {kept.label if kept else 'véhicule'}. "
                                                       "Envoyez la photo du bon tableau de bord.", driver)
            to_driver = uuid.UUID(hex=state["to_driver"]) if state.get("to_driver") else None
            self.store.close_custody(tenant.id, held["id"], {"returned_at": at, "to": state["to"],
                                                              "to_driver_id": to_driver, **point})
            self.store.set_chat_state(tenant.id, msg.chat_id, None)
            self.store.audit(tenant.id, "chauffeur", "remise_vehicule", "vehicle", vehicle.id,
                             {"chauffeur": driver.full_name, "a": state["to"], "km": km})
            receiver = next((d for d in self.store.list_drivers(tenant.id) if d.id == to_driver), None)
            to_whom = f"à {receiver.full_name}" if receiver else self._to_manager(tenant)
            self.reply(tenant, msg.chat_id, f"Remise du {vehicle.label} {to_whom} enregistrée le {when:%d/%m/%Y} à "
                                            f"{when:%H:%M}{km_text}. Le véhicule n'est plus sous votre garde.",
                       driver, menu=DRIVER_MENU)
            if receiver and receiver.telegram_chat_id:
                try:
                    self.reply(tenant, receiver.telegram_chat_id,
                               f"{driver.full_name} vous remet les clés du {vehicle.label}. Appuyez sur « Je prends "
                               "le véhicule » et envoyez la photo du tableau de bord.", receiver, menu=DRIVER_MENU)
                except Exception:   # chauffeur qui reçoit injoignable : la remise reste enregistrée
                    log.exception("Chauffeur %s non prévenu de la remise (%s)", receiver.full_name, tenant.slug)
            return
        # Prise du véhicule
        self.store.set_chat_state(tenant.id, msg.chat_id, None)
        if any(k["vehicle_id"] == vehicle.id and k["driver_id"] == driver.id for k in opens):
            self._assign_on_take(tenant, driver, vehicle, at, when)
            return self.reply(tenant, msg.chat_id, f"Le {vehicle.label} est déjà sous votre garde : photo "
                                                   "enregistrée.", driver, menu=DRIVER_MENU)
        for k in opens:
            if k["vehicle_id"] == vehicle.id or k["driver_id"] == driver.id:
                other = next((d for d in self.store.list_drivers(tenant.id, with_inactive=True)
                              if d.id == k["driver_id"]), None)
                kept = self.store.get_vehicle(tenant.id, k["vehicle_id"])
                same = k["vehicle_id"] == vehicle.id
                note = (f"remise non déclarée : {driver.full_name} a pris le véhicule" if same else
                        f"remise non déclarée : le chauffeur a pris le {vehicle.label}")
                self.store.close_custody(tenant.id, k["id"], {"returned_at": at, "to": "automatique",
                                                              "to_driver_id": driver.id if same else None,
                                                              "note": note})
                self.notify_referents(tenant, f"🔑 {other.full_name if other else 'Un chauffeur'} n'a pas déclaré la "
                                              f"remise du {kept.label if kept else 'véhicule'} : "
                                              + (f"{driver.full_name} l'a pris le {when:%d/%m à %H:%M}." if same else
                                                 f"il a pris le {vehicle.label} le {when:%d/%m à %H:%M}.")
                                              + " Garde close automatiquement.")
        self.store.add_custody(tenant.id, {"vehicle_id": vehicle.id, "driver_id": driver.id, "taken_at": at,
                                           **point})
        self.store.audit(tenant.id, "chauffeur", "prise_vehicule", "vehicle", vehicle.id,
                         {"chauffeur": driver.full_name, "km": km})
        self._assign_on_take(tenant, driver, vehicle, at, when)
        self.reply(tenant, msg.chat_id, f"Prise du {vehicle.label} enregistrée le {when:%d/%m/%Y} à {when:%H:%M}"
                                        f"{km_text}. Le véhicule est sous votre responsabilité jusqu'à ce que vous "
                                        "appuyiez sur « Je remets le véhicule ».", driver, menu=DRIVER_MENU)

    def _raw_reading(self, tenant, driver, vehicle, msg, ex: Extraction | None, key, sha256):
        """Relevé gardé tel quel (non retenu pour le compteur) : la photo reste rattachée à la garde."""
        return self.store.add_dashboard_reading(tenant.id, {
            "vehicle_id": vehicle.id if vehicle else None, "driver_id": driver.id, "read_at": msg.sent_at,
            "odometer_km": ex.odometer_km if ex else None, "fuel_level_pct": ex.fuel_level_pct if ex else None,
            "warning_lights": list(ex.warning_lights) if ex else [], "file_key": key, "recorded": False,
            "file_sha256": sha256, "anomalies": [], "proposed_vehicle_id": None, "change_status": None})

    def _custody_unread(self, tenant, driver, msg, state, vehicle, key, sha256) -> None:
        """Photo de prise ou de remise que l'agent n'a pas pu lire : la garde est enregistrée sans le
        kilométrage, la photo est gardée et le référent la vérifie."""
        if state["garde"] == "remise":
            held = self._held(tenant, driver)
            vehicle = (self.store.get_vehicle(tenant.id, held["vehicle_id"]) if held else None) or vehicle
        reading_id = self._raw_reading(tenant, driver, vehicle, msg, None, key, sha256)
        self._custody_photo(tenant, driver, msg, state, reading_id, vehicle, Extraction(kind="tableau_de_bord", confidence=0.0, summary=""),
                            False)
        verb = "remise" if state["garde"] == "remise" else "prise"
        self.notify_referents(tenant, f"🔑 {verb.capitalize()} du {vehicle.label} par {driver.full_name} enregistrée, "
                                      "mais la photo du tableau de bord n'a pas pu être lue : kilométrage et "
                                      "carburant à vérifier sur la photo.", photo_key=key)

    def _assign_on_take(self, tenant, driver, vehicle, at, when) -> None:
        """La prise vaut affectation : durée, kilomètres et carburant de la période vont à ce chauffeur."""
        removed = self.store.custody_assign(tenant.id, driver.id, vehicle.id, at, actor=f"telegram:{driver.full_name}")
        if removed is None:
            return
        driver.vehicle_id = vehicle.id
        names = [d.full_name for d in self.store.list_drivers(tenant.id, with_inactive=True) if d.id in removed]
        self.notify_referents(tenant, f"🚗 {driver.full_name} est désormais affecté au {vehicle.label} "
                                      f"(prise du {when:%d/%m à %H:%M})"
                                      + (f" ; {', '.join(names)} n'y est plus affecté." if names else "."))

    def _vehicle_by_plate(self, tenant: Tenant, driver: Driver, vehicle, ex: Extraction):
        """Véhicule partagé ou remplacement : la plaque lue sur la pièce désigne le véhicule, quand elle
        correspond à un véhicule actif de la flotte ; sinon on garde le véhicule affecté au chauffeur."""
        seen = _norm(ex.plate_seen or "")
        if len(seen) < 5 or (vehicle and vehicle.plate and _plate_close(vehicle.plate, seen)):
            return vehicle
        fleet = self.store.list_vehicles(tenant.id)
        matches = [v for v in fleet
                   if (v.plate and _norm(v.plate) == seen) or (not v.plate and _norm(v.label).startswith(seen))]
        if not matches:
            # Plaque manuscrite : une lettre mal lue (U lu J, O lu D…) ne doit pas faire perdre le véhicule.
            matches = [v for v in fleet if v.plate and _plate_close(v.plate, seen)]
        if len(matches) != 1 or (vehicle and matches[0].id == vehicle.id):
            return vehicle
        found = matches[0]
        self.store.audit(tenant.id, "agent", "vehicule_par_plaque", "vehicle", found.id,
                         {"chauffeur": driver.full_name, "affecte": vehicle.label if vehicle else None,
                          "plaque": ex.plate_seen})
        log.info("Pièce de %s rattachée à %s d'après la plaque lue (%s)", driver.full_name, found.label, ex.plate_seen)
        return found

    def _ask_back(self, ex: Extraction) -> str:
        # Le niveau de carburant n'est jamais exigé : un compteur bien lu ne doit pas être redemandé pour lui.
        missing = [FIELD_LABELS.get(f, f) for f in (ex.missing_required() or [
            f for f in ex.unreadable_fields if not (ex.kind == "tableau_de_bord" and "carburant" in f.lower()
                                                       or f == "fuel_level_pct")])]
        if missing:
            return f"Je n'arrive pas à lire {', '.join(missing)}. Pouvez-vous renvoyer une photo plus nette, à plat et bien éclairée ?"
        return "La photo est difficile à lire. Pouvez-vous en renvoyer une plus nette, à plat et bien éclairée ?"

    def _expense(self, tenant, driver, vehicle, msg, ex: Extraction, key, sure, sha256: str | None = None) -> None:
        """Reçu de dépense. Carburant : le plein devient un point du suivi plein à plein (kilométrage repris
        de la photo du tableau de bord ou de Wialon si le reçu ne le porte pas ; plein complet ou appoint)."""
        category = CATEGORY_BY_KIND[ex.kind]
        if category == "carburant" and vehicle and ex.date and ex.receipt_time is None:
            ex = self._fill_time_from_late_photos(tenant, vehicle, msg, ex)
        fill = self._fill_facts(tenant, vehicle, ex, msg.sent_at) if category == "carburant" and vehicle \
            else (None, None)
        expense_id = self._record_expense(tenant, driver, vehicle, msg, ex, key, sure, sha256, fill)
        if category != "carburant" and expense_id:
            self._ask_paid_by_advance(tenant, driver, msg.chat_id, expense_id, ex)
            return
        if not vehicle or not expense_id:
            return
        km = ex.odometer_km if ex.odometer_km is not None else fill[0]
        if fill[1] is True:
            self.reply(tenant, msg.chat_id, _fill_text(vehicle, km, True), driver)
        elif self.has_buttons:
            self.reply(tenant, msg.chat_id, FULL_TANK_QUESTION, driver,
                       buttons=[("⛽ Plein complet", f"pl:o:{expense_id}"), ("Appoint seulement", f"pl:n:{expense_id}")])

    def _fill_time_from_late_photos(self, tenant, vehicle, msg, ex: Extraction) -> Extraction:
        """Reçu sans heure (reçu manuscrit) envoyé après des photos du tableau de bord datées par le GPS :
        le plein a eu lieu au moment de ces photos."""
        rules = tenant.rules
        late = timedelta(minutes=rules.receipt_window_minutes)
        try:
            rows = [r for r in self.store.dashboard_readings(
                        tenant.id, vehicle.id, msg.sent_at - timedelta(hours=rules.late_photo_max_hours), msg.sent_at)
                    if r.get("sent_at") and r["sent_at"] - r["read_at"] > late
                    and msg.sent_at - r["sent_at"] <= timedelta(hours=rules.fill_photo_window_hours)
                    and r["read_at"].astimezone(tenant.tz).date() == ex.date]
        except Exception:
            log.exception("Relevés introuvables pour %s", vehicle.label)
            return ex
        if not rows:
            return ex
        group = [r for r in rows if rows[-1]["read_at"] - r["read_at"] <= timedelta(minutes=30)]
        # Entre la photo d'avant et celle d'après (deux minutes d'écart) ; une seule photo : celle d'après.
        step = timedelta(minutes=1) if len(group) > 1 else -timedelta(minutes=1)
        at = (group[0]["read_at"] + step).astimezone(tenant.tz)
        self._audit_quiet(tenant, "agent", "heure_plein_retrouvee", "vehicle", vehicle.id,
                          {"heure": f"{at:%H:%M}", "photos": len(group)})
        return replace(ex, receipt_time=at.time().replace(second=0, microsecond=0))

    def _fill_facts(self, tenant, vehicle, ex: Extraction, sent_at) -> tuple[float | None, bool | None]:
        """Kilométrage et plein complet d'un reçu de carburant, d'après les relevés autour du plein :
        compteur de la photo du tableau de bord la plus proche (sinon compteur Wialon à l'heure du ticket),
        plein complet si la jauge de la photo d'après le plein est au moins à full_tank_pct."""
        rules = tenant.rules
        at = datetime.combine(ex.date, ex.receipt_time, tenant.tz) if ex.date and ex.receipt_time else sent_at
        window = timedelta(hours=rules.fill_photo_window_hours)
        km = full = None
        try:
            near = self.store.dashboard_readings(tenant.id, vehicle.id, at - window, at + window)
        except Exception:
            log.exception("Relevés introuvables pour %s", vehicle.label)
            near = []
        with_km = [r for r in near if r["odometer_km"] is not None]
        if with_km:
            km = float(min(with_km, key=lambda r: abs((r["read_at"] - at).total_seconds()))["odometer_km"])
        # Heure du ticket connue : la première photo qui suit ; sinon la dernière photo autour de l'envoi
        # (la photo d'après le plein précède souvent l'envoi du reçu).
        gauges = [r for r in near if r["fuel_level_pct"] is not None]
        after = [r for r in gauges if r["read_at"] >= at] if ex.receipt_time else gauges[-1:]
        if after and float(after[0]["fuel_level_pct"]) >= rules.full_tank_pct:
            full = True
        if km is None and self.telemetry and vehicle.wialon_unit_id:
            span = timedelta(minutes=rules.receipt_window_minutes)
            try:
                miles = [s for s in self.telemetry.samples(vehicle.wialon_unit_id, at - span, at + span)
                         if s.mileage_km is not None]
                if miles:
                    km = float(min(miles, key=lambda s: abs((s.at - at).total_seconds())).mileage_km)
            except Exception:  # Wialon indisponible : le plein garde le kilométrage du reçu
                log.exception("Lecture Wialon impossible pour %s", vehicle.label)
        return km, full

    def _complete_fills(self, tenant, vehicle, msg, ex: Extraction) -> bool:
        """Relevé retenu juste après un plein : il donne le kilométrage du plein s'il manquait, et le plein
        complet si la jauge est pleine. Renvoie True si un plein complet devient point de départ."""
        window = timedelta(hours=tenant.rules.fill_photo_window_hours)
        full = True if (ex.fuel_level_pct is not None and ex.fuel_level_pct >= tenant.rules.full_tank_pct) else None
        anchored = False
        for f in self.store.fuel_expenses_between(tenant.id, vehicle.id, msg.sent_at - window, msg.sent_at):
            if f.get("odometer_km") is not None and (full is None or f.get("full_tank") is True):
                continue
            self.store.complete_fill(tenant.id, f["id"], odometer_km=ex.odometer_km, full_tank=full)
            self.store.audit(tenant.id, "agent", "plein_complete", "expense", f["id"],
                             {"km": ex.odometer_km, "plein_complet": full})
            anchored = anchored or full is True or f.get("full_tank") is True
        return anchored

    def _receipt_expected(self, tenant, vehicle, msg, ex: Extraction) -> str:
        """La jauge a nettement monté depuis la photo précédente sans aucun reçu de carburant : le plein
        n'existe pas encore pour le suivi de consommation, on demande le reçu."""
        rules, now = tenant.rules, msg.sent_at
        prev = [r for r in self.store.dashboard_readings(tenant.id, vehicle.id,
                                                         now - timedelta(days=rules.gps_check_max_days), now)
                if r["fuel_level_pct"] is not None and r["read_at"] < now]
        if not prev or ex.fuel_level_pct - float(prev[-1]["fuel_level_pct"]) < rules.fill_detect_pct:
            return ""
        window = timedelta(hours=rules.fill_photo_window_hours)
        if self.store.fuel_expenses_between(tenant.id, vehicle.id, prev[-1]["read_at"] - window, now + window):
            return ""
        return (f" La jauge est passée de {float(prev[-1]['fuel_level_pct']):.0f} % à {ex.fuel_level_pct:.0f} % : "
                "envoyez la photo du reçu de carburant pour que ce plein soit enregistré.")

    def _full_tank_answer(self, tenant, driver, verb: str, ref: str) -> str:
        """Réponse du chauffeur : plein complet (o) ou appoint (n) pour le reçu de carburant."""
        found = self.store.find_expense(tenant.id, ref)
        if not found or verb not in ("o", "n"):
            return "Cette question n'est plus d'actualité."
        expense_id, e = found
        if e.driver_id != driver.id or e.category != "carburant":
            return "Cette question ne vous est pas adressée."
        full = verb == "o"
        self.store.complete_fill(tenant.id, expense_id, full_tank=full)
        self.store.audit(tenant.id, "chauffeur", "plein_complet" if full else "plein_appoint", "expense",
                         expense_id, None)
        vehicle = self.store.get_vehicle(tenant.id, e.vehicle_id) if e.vehicle_id else None
        if not full:
            return "Noté : appoint. Ces litres compteront dans le calcul de consommation au prochain plein complet."
        return _fill_text(vehicle, e.odometer_km, True)

    def _record_expense(self, tenant, driver, vehicle, msg, ex: Extraction, key, sure, sha256: str | None = None,
                        fill: tuple = (None, None)):
        plate_mismatch = _plate_mismatch(vehicle, ex)
        category = CATEGORY_BY_KIND[ex.kind]
        anomalies = self._receipt_anomalies(tenant, vehicle, ex, category, sha256, msg.sent_at)
        # Seule la photo d'après le plein manque : le reçu sera compté à sa réception.
        waiting_after = [a.code for a in anomalies] == ["jauge_apres_attendue"] and sure and vehicle \
            and not plate_mismatch
        point, located = self._station_position(tenant, vehicle, ex, msg.sent_at) if category == "carburant" \
            else (None, None)
        def save(anomalies):
            status = "enregistre" if (sure and vehicle and not plate_mismatch and not anomalies) else "a_verifier"
            duplicate = any(a.code == "doublon" for a in anomalies)
            flagged = [{"code": a.code, "texte": a.text} for a in anomalies]
            if waiting_after and len(flagged) == 1:
                flagged[0]["seul"] = True
            return status, self.store.add_expense(tenant.id, Expense(
                category=category, vehicle_id=vehicle.id if vehicle else None,
                driver_id=driver.id, spent_on=ex.date, amount_fcfa=ex.amount_fcfa, liters=ex.liters,
                odometer_km=ex.odometer_km if ex.odometer_km is not None else fill[0],
                vendor=ex.vendor, receipt_file_key=key,
                extraction_confidence=ex.confidence, status=status, receipt_number=ex.receipt_number,
                receipt_time=ex.receipt_time, file_sha256=None if duplicate else sha256,
                anomalies=flagged, full_tank=fill[1], station_brand=ex.station_brand,
                station_place=ex.station_place, station_lat=point[0] if point else None,
                station_lon=point[1] if point else None, station_located=located))
        try:
            status, expense_id = save(anomalies)
        except DuplicateReceipt:  # même photo enregistrée à l'instant par un envoi simultané
            anomalies = [Anomaly("doublon", "reçu envoyé deux fois en même temps"), *anomalies]
            status, expense_id = save(anomalies)
        ref = expense_ref(expense_id)
        review = ("Validez ou rejetez avec les boutons ci-dessous." if self.has_buttons
                  else f"Pour trancher : /valider {ref} ou /rejeter {ref}")
        buttons = {"actions": [("✅ Valider", f"dep:v:{ref}"), ("❌ Rejeter", f"dep:r:{ref}")], "photo_key": key}
        self.store.audit(tenant.id, "agent", "depense_creee", "expense", expense_id,
                         {"status": status, "anomalies": [a.code for a in anomalies]})

        details = [fcfa(ex.amount_fcfa) if ex.amount_fcfa is not None else None,
                   f"{num(ex.liters)} L" if ex.liters else None,
                   f"le {ex.date:%d/%m/%Y}" if ex.date else None]
        summary = ", ".join(d for d in details if d)
        if status == "enregistre":
            text = f"C'est enregistré. {KIND_LABELS[ex.kind]} : {summary}, véhicule {vehicle.label}. Merci."
            if category == "carburant":
                balance = self._balance(tenant, driver.id)
                if balance and balance.advanced:
                    text += f" Reste à justifier sur vos avances : {fcfa(balance.remaining)}."
            self.reply(tenant, msg.chat_id, text, driver)
            return expense_id

        if plate_mismatch:
            self.reply(tenant, msg.chat_id,
                       f"Ce reçu mentionne le véhicule {ex.plate_seen}, alors que vous êtes affecté à "
                       f"{vehicle.label}. Je le transmets au référent pour vérification.", driver)
            extra = "".join(f"\n• {ANOMALY_TITLES.get(a.code, a.code)} : {a.text}" for a in anomalies)
            self.notify_referents(tenant, f"Reçu de {driver.full_name} au nom de {ex.plate_seen} "
                                          f"(affecté à {vehicle.label}). À vérifier, pièce {key}.{extra}\n{review}", **buttons)
            return expense_id
        if vehicle is None:
            self.reply(tenant, msg.chat_id, "Reçu bien reçu. Aucun véhicule ne vous étant affecté, "
                                            "le référent va le rattacher.", driver)
            self.notify_referents(tenant, f"Reçu de {driver.full_name}, sans véhicule affecté : {ex.summary} "
                                          f"(pièce {key}).\n{review}", **buttons)
            return expense_id
        if waiting_after and [a.code for a in anomalies] == ["jauge_apres_attendue"]:
            self.reply(tenant, msg.chat_id, f"Reçu bien reçu ({summary}). Envoyez maintenant la photo du tableau de "
                                            "bord après le plein : le reçu sera comptabilisé dès sa réception.", driver)
            return expense_id
        if anomalies:
            # Le chauffeur n'est pas mis en cause : le référent tranche.
            missing_before = any(a.code == "jauge_avant_manquante" for a in anomalies)
            self.reply(tenant, msg.chat_id, f"Reçu bien reçu ({summary}). Il est transmis au référent "
                                            "pour vérification avant d'être comptabilisé."
                                            + (" Pensez à envoyer la photo du tableau de bord avant chaque plein, "
                                               "puis après." if missing_before else ""), driver)
            when = f" à {ex.receipt_time:%H:%M}" if ex.receipt_time else ""
            lines = [f"⚠️ {KIND_LABELS[ex.kind]} de {driver.full_name} ({vehicle.label}) : {summary}{when}.",
                     "À vérifier :"]
            lines += [f"• {ANOMALY_TITLES.get(a.code, a.code)} : {a.text}" for a in anomalies]
            lines.append(f"Pièce {key}. {review}")
            self.notify_referents(tenant, "\n".join(lines), **buttons)
            return expense_id
        # Lecture incertaine : le reçu est enregistré « à vérifier » ; le référent doit le savoir.
        doubt = f"lecture incertaine (confiance {round(ex.confidence * 100)} %)"
        if ex.missing_required():
            self.reply(tenant, msg.chat_id, self._ask_back(ex), driver)
            self.notify_referents(tenant, f"{KIND_LABELS[ex.kind]} de {driver.full_name} ({vehicle.label}) : "
                                          f"{summary or ex.summary}, {doubt}. Le chauffeur doit renvoyer une "
                                          f"photo plus nette. Pièce {key}. {review}", **buttons)
            return expense_id
        self.reply(tenant, msg.chat_id, f"Reçu bien reçu ({summary}). Il est transmis au référent "
                                        "pour vérification avant d'être comptabilisé.", driver)
        self.notify_referents(tenant, f"🔎 {KIND_LABELS[ex.kind]} de {driver.full_name} ({vehicle.label}) : "
                                      f"{summary}, {doubt}. À confirmer sur la photo, pièce {key}.\n{review}", **buttons)
        return expense_id

    def _receipt_anomalies(self, tenant, vehicle, ex: Extraction, category: str, sha256: str | None,
                           sent_at: datetime | None = None) -> list[Anomaly]:
        rules = tenant.rules
        dup = self.store.find_duplicate_expense(tenant.id, file_sha256=sha256, receipt_number=ex.receipt_number,
                                                vendor=ex.vendor, spent_on=ex.date)
        duplicate_of = f"première réception le {dup:%d/%m/%Y}" if dup else None
        if category != "carburant":
            return [Anomaly("doublon", f"reçu déjà envoyé ({duplicate_of})")] if dup else []
        anomalies = check_receipt(liters=ex.liters, amount_fcfa=ex.amount_fcfa, spent_on=ex.date,
                                  tank_capacity_l=vehicle.tank_capacity_l if vehicle else None,
                                  fuel_type=vehicle.fuel_type if vehicle else None,
                                  settings=tenant.settings, rules=rules, duplicate_of=duplicate_of)
        anomalies += stations.check_network(tenant.settings, ex.station_brand, ex.vendor)
        if self.telemetry and vehicle and vehicle.wialon_unit_id and ex.date and ex.receipt_time:
            at = datetime.combine(ex.date, ex.receipt_time, tenant.tz)
            window = timedelta(minutes=rules.receipt_window_minutes)
            try:
                samples = self.telemetry.samples(vehicle.wialon_unit_id, at - window, at + window)
                anomalies += check_telemetry(samples, at, ex.liters, rules)
            except Exception:  # Wialon indisponible : le reçu suit son cours sans ce contrôle
                log.exception("Lecture Wialon impossible pour %s", vehicle.label)
        if vehicle and vehicle.tank_capacity_l and ex.liters and ex.date and ex.receipt_time:
            # Photos du tableau de bord avant et après le plein déjà reçues (reçu envoyé en dernier).
            at = datetime.combine(ex.date, ex.receipt_time, tenant.tz)
            window = timedelta(hours=rules.fill_photo_window_hours)
            near = [r for r in self.store.dashboard_readings(tenant.id, vehicle.id, at - window, at + window)
                    if r["fuel_level_pct"] is not None]
            before = [r for r in near if r["read_at"] <= at]
            after = [r for r in near if r["read_at"] > at]
            if before and after and (a := releves.fill_gap(float(before[-1]["fuel_level_pct"]),
                                                            float(after[0]["fuel_level_pct"]),
                                                            vehicle.tank_capacity_l, ex.liters, rules)):
                anomalies.append(a)
        if rules.fuel_gauge_photos_required and vehicle and sent_at:
            anomalies += self._gauge_photos(tenant, vehicle, ex, sent_at)
        return anomalies

    def _station_position(self, tenant, vehicle, ex: Extraction, sent_at):
        """Où le véhicule était au moment du plein (Wialon) : à l'heure du reçu, sinon au dernier arrêt
        avant l'envoi de la photo. ((lat, lon), « recu » | « envoi ») ou (None, None)."""
        if not (self.telemetry and vehicle and vehicle.wialon_unit_id):
            return None, None
        try:
            return stations.position_for(self.telemetry, vehicle.wialon_unit_id, tenant.tz, ex.date,
                                         ex.receipt_time, sent_at, tenant.rules.receipt_window_minutes)
        except Exception:  # Wialon indisponible : le reçu est enregistré sans position
            log.exception("Position du plein impossible pour %s", vehicle.label)
            return None, None

    def _gauge_photos(self, tenant, vehicle, ex: Extraction, sent_at) -> list[Anomaly]:
        """Option du client : un plein n'est compté qu'avec la photo de la jauge avant et après."""
        window = timedelta(hours=tenant.rules.fill_photo_window_hours)
        timed = bool(ex.date and ex.receipt_time)
        at = datetime.combine(ex.date, ex.receipt_time, tenant.tz) if timed else sent_at
        photos = [r for r in self.store.dashboard_readings(tenant.id, vehicle.id, at - window, max(at, sent_at))
                  if r["fuel_level_pct"] is not None]
        before = [r for r in photos if r["read_at"] <= at]
        after = [r for r in photos if r["read_at"] > at]
        if not timed and len(before) >= 2:   # heure du reçu illisible : deux photos avant l'envoi suffisent
            before, after = before[:1], before[1:]
        if not before:
            return [Anomaly("jauge_avant_manquante", "pas de photo de la jauge avant le plein")]
        if not after:
            return [Anomaly("jauge_apres_attendue", "photo de la jauge après le plein pas encore reçue")]
        return []

    # -- avances de carburant ---------------------------------------------------------------------

    def _balance(self, tenant, driver_id):
        advances = self.store.advances(tenant.id, driver_id)
        counted = [a for a in advances if a.status in ("en_attente", "confirmee")]
        if not counted:
            return None
        since = min(a.given_on for a in counted)
        return advance_balance(advances, self.store.justified_fuel_fcfa(tenant.id, driver_id, since))

    def _driver_balance(self, tenant, driver, chat_id) -> None:
        b = self._balance(tenant, driver.id)
        if b is None:
            return self.reply(tenant, chat_id, "Aucune avance carburant n'est enregistrée à votre nom.", driver)
        since = self._advance_since(tenant, driver.id)
        returned = self.store.returned_fcfa(tenant.id, driver.id, since, kind="monnaie")
        spent = self.store.returned_fcfa(tenant.id, driver.id, since, kind="depense")
        pending = self.store.returned_fcfa(tenant.id, driver.id, since, "en_attente", kind="monnaie")
        pending_spent = self.store.returned_fcfa(tenant.id, driver.id, since, "en_attente", kind="depense")
        receipts = min(b.justified, b.advanced) - min(returned + spent, b.advanced)
        text = (f"Vos avances carburant : {fcfa(b.advanced)} reçus, {fcfa(max(receipts, 0))} justifiés par des reçus"
                + (f", {fcfa(spent)} d'autres dépenses acceptées par le référent" if spent else "")
                + (f", {fcfa(returned)} de monnaie rendue" if returned else "")
                + f", {fcfa(b.remaining)} restant à justifier.")
        if pending:
            text += f" Monnaie rendue en attente de confirmation du référent : {fcfa(pending)}."
        if pending_spent:
            text += f" Autres dépenses en attente d'accord du référent : {fcfa(pending_spent)}."
        pending += pending_spent
        if b.open_items:
            text += f" Plus ancienne avance non justifiée : celle du {b.open_items[0][0].given_on:%d/%m/%Y}."
        if b.remaining - pending > 0 and self.has_buttons:
            text += " S'il vous reste de l'argent sur l'avance, rendez-le au référent puis touchez le bouton ci-dessous."
            return self.reply(tenant, chat_id, text, driver, buttons=[("↩️ Rendre la monnaie", "rd:s:")])
        self.reply(tenant, chat_id, text, driver)

    # -- monnaie rendue au référent ---------------------------------------------------------------------

    def _advance_since(self, tenant, driver_id):
        """Début du rapprochement : la plus ancienne avance comptée (même règle que _balance)."""
        return min(a.given_on for a in self.store.advances(tenant.id, driver_id)
                   if a.status in ("en_attente", "confirmee"))

    def _returnable(self, tenant, driver) -> int:
        """Ce que le chauffeur peut encore déclarer rendre : reste à justifier, moins les retours en attente."""
        b = self._balance(tenant, driver.id)
        if b is None:
            return 0
        since = self._advance_since(tenant, driver.id)
        return int(max(b.remaining - self.store.returned_fcfa(tenant.id, driver.id, since, "en_attente"), 0))

    def _return_step(self, tenant, driver, chat_id, verb: str, ref: str) -> str | None:
        """Chauffeur : « Rendre la monnaie » (s), tout le reste ou un montant (m), autre montant (a), annuler (x)."""
        if verb == "x":
            self.store.set_chat_state(tenant.id, chat_id, None)
            return "C'est annulé : rien n'a été enregistré."
        left = self._returnable(tenant, driver)
        if left <= 0:
            return "Il ne vous reste rien à rendre sur vos avances carburant."
        if verb == "s":
            return self.reply(tenant, chat_id, f"Il vous reste {fcfa(left)} à justifier. Combien rendez-vous au "
                                               "référent ?", driver,
                              buttons=[[(f"Tout : {fcfa(left)}", f"rd:m:{left}")],
                                       [("Autre montant", "rd:a:"), ("Annuler", "rd:x:")]])
        if verb == "a":
            self.store.set_chat_state(tenant.id, chat_id, {"etape": "monnaie_montant"})
            return self.reply(tenant, chat_id, "Écrivez le montant rendu au référent, en FCFA (par exemple 5000).",
                              driver)
        if verb == "m":
            return self._declare_return(tenant, driver, chat_id, int(ref), left)
        raise ValueError(f"Étape de monnaie rendue inconnue : {verb}")

    def _typed_return(self, tenant, driver, msg, text: str) -> bool:
        """Montant tapé après « Autre montant » (monnaie rendue). True si le message a été pris en charge."""
        state = self.store.chat_state(tenant.id, msg.chat_id,
                                      datetime.now(timezone.utc) - timedelta(minutes=ADVANCE_STATE_MINUTES))
        if not state or state.get("etape") != "monnaie_montant":
            return False
        m = re.fullmatch(r"(\d[\d .\u202f\u00a0]*)\s*(?:f|fcfa|francs?)?", text.strip(), flags=re.IGNORECASE)
        if not m:
            self.store.set_chat_state(tenant.id, msg.chat_id, None)
            return False   # autre message : la déclaration est abandonnée
        left = self._returnable(tenant, driver)
        self.store.set_chat_state(tenant.id, msg.chat_id, None)   # après les lectures : un échec laisse l'étape ouverte
        reply = self._declare_return(tenant, driver, msg.chat_id, int(re.sub(r"\D", "", m[1])), left)
        if reply:
            self.reply(tenant, msg.chat_id, reply, driver)
        return True

    def _declare_return(self, tenant, driver, chat_id, amount: int, left: int) -> str | None:
        if not 0 < amount <= left:
            if left > 0:
                self.store.set_chat_state(tenant.id, chat_id, {"etape": "monnaie_montant"})
            return (f"Ce montant n'est pas valable : vous pouvez rendre au plus {fcfa(left)}. Écrivez-le en "
                    "chiffres, par exemple 5000." if left > 0 else "Il ne vous reste rien à rendre.")
        today = datetime.now(tenant.tz).date()
        return_id = self.store.add_advance_return(tenant.id, driver.id, amount, today)
        self._audit_quiet(tenant, "chauffeur", "monnaie_declaree", "advance_return", return_id, {"montant": amount})
        self.notify_referents(tenant, _return_question(driver.full_name, amount), actions=_return_actions(return_id))
        self.reply(tenant, chat_id, f"C'est noté : {fcfa(amount)} rendus au référent. Je lui demande de confirmer "
                                    "la réception ; le montant sera alors déduit de votre reste à justifier.", driver)
        return None

    # -- autres dépenses payées avec l'avance (hébergement, péage, réparation…) --------------------------

    def _ask_paid_by_advance(self, tenant, driver, chat_id, expense_id, ex: Extraction) -> None:
        """Reçu hors carburant : le chauffeur dit s'il l'a payé (en tout ou en partie) avec son avance carburant.
        Rien n'est demandé sans avance à justifier."""
        if not self.has_buttons or not ex.amount_fcfa or ex.amount_fcfa <= 0:
            return
        try:
            left = self._returnable(tenant, driver)
        except Exception:
            log.exception("Solde d'avance introuvable pour %s", driver.full_name)
            return
        if left <= 0:
            return
        whole = int(min(ex.amount_fcfa, left))
        self.reply(tenant, chat_id, f"Avez-vous payé cette dépense avec votre avance carburant ? Il vous reste "
                                    f"{fcfa(left)} à justifier.", driver,
                   buttons=[[(f"Tout : {fcfa(whole)}", f"ap:t:{expense_id}"), ("Une partie", f"ap:p:{expense_id}")],
                            [("Non", f"ap:n:{expense_id}")]])

    def _spend_expense(self, tenant, driver, ref: str):
        found = self.store.find_expense(tenant.id, ref)
        if not found or found[1].driver_id != driver.id or found[1].category == "carburant":
            return None
        return found

    def _spend_step(self, tenant, driver, chat_id, verb: str, ref: str) -> str | None:
        """Chauffeur : reçu payé avec l'avance en entier (t), en partie (p, puis montant tapé), ou pas (n)."""
        found = self._spend_expense(tenant, driver, ref)
        if found is None or verb not in ("t", "p", "n"):
            return "Cette question n'est plus d'actualité."
        expense_id, e = found
        if self.store.spend_for_expense(tenant.id, expense_id):
            return "Cette dépense est déjà déclarée sur votre avance."
        if verb == "n":
            self.store.set_chat_state(tenant.id, chat_id, None)
            return "Noté : cette dépense n'est pas payée avec l'avance carburant."
        left = self._returnable(tenant, driver)
        if left <= 0:
            return "Il ne vous reste rien à justifier sur vos avances carburant."
        label = _expense_label(e)
        if verb == "p":
            self.store.set_chat_state(tenant.id, chat_id, {"etape": "depense_montant", "depense": str(expense_id)})
            return self.reply(tenant, chat_id, f"Écrivez la part payée avec l'avance, en FCFA (au plus "
                                               f"{fcfa(min(e.amount_fcfa or left, left))}, par exemple 3000).", driver)
        self.store.set_chat_state(tenant.id, chat_id, None)
        return self._declare_spend(tenant, driver, chat_id, expense_id, e, label, int(min(e.amount_fcfa or 0, left)),
                                   left)

    def _typed_spend(self, tenant, driver, msg, text: str) -> bool:
        """Part tapée après « Une partie ». True si le message a été pris en charge."""
        state = self.store.chat_state(tenant.id, msg.chat_id,
                                      datetime.now(timezone.utc) - timedelta(minutes=ADVANCE_STATE_MINUTES))
        if not state or state.get("etape") != "depense_montant":
            return False
        m = re.fullmatch(r"(\d[\d .\u202f\u00a0]*)\s*(?:f|fcfa|francs?)?", text.strip(), flags=re.IGNORECASE)
        found = self._spend_expense(tenant, driver, state.get("depense", ""))
        if not m or found is None:
            self.store.set_chat_state(tenant.id, msg.chat_id, None)
            return False   # autre message : la déclaration est abandonnée
        expense_id, e = found
        left = self._returnable(tenant, driver)
        self.store.set_chat_state(tenant.id, msg.chat_id, None)
        if self.store.spend_for_expense(tenant.id, expense_id):
            self.reply(tenant, msg.chat_id, "Cette dépense est déjà déclarée sur votre avance.", driver)
            return True
        reply = self._declare_spend(tenant, driver, msg.chat_id, expense_id, e, _expense_label(e),
                                    int(re.sub(r"\D", "", m[1])), left, retry=state)
        if reply:
            self.reply(tenant, msg.chat_id, reply, driver)
        return True

    def _declare_spend(self, tenant, driver, chat_id, expense_id, e, label: str, amount: int, left: int,
                       retry: dict | None = None) -> str | None:
        top = int(min(e.amount_fcfa or left, left))
        if not 0 < amount <= top:
            if retry and top > 0:
                self.store.set_chat_state(tenant.id, chat_id, retry)
            return (f"Ce montant n'est pas valable : au plus {fcfa(top)} (montant du reçu et reste à justifier). "
                    "Écrivez-le en chiffres, par exemple 3000." if top > 0 else
                    "Il ne vous reste rien à justifier sur vos avances carburant.")
        today = datetime.now(tenant.tz).date()
        detail = f"{label}, reçu de {fcfa(e.amount_fcfa)}" + (f" du {e.spent_on:%d/%m/%Y}" if e.spent_on else "")
        return_id = self.store.add_advance_return(tenant.id, driver.id, amount, today, kind="depense",
                                                  expense_id=expense_id, label=detail[:200])
        self._audit_quiet(tenant, "chauffeur", "depense_sur_avance_declaree", "advance_return", return_id,
                          {"montant": amount, "depense": str(expense_id)})
        row = self.store.advance_return(tenant.id, return_id)
        self.notify_referents(tenant, _return_question(driver.full_name, amount, row), actions=_spend_actions(return_id),
                              photo_key=e.receipt_file_key)
        self.reply(tenant, chat_id, f"C'est noté : {fcfa(amount)} payés avec l'avance ({label}). Je demande l'accord "
                                    "du référent ; le montant sera alors déduit de votre reste à justifier.", driver)
        return None

    # -- décision du référent sur un justificatif d'avance (monnaie rendue ou autre dépense) ------------

    def _return_blocked(self, tenant, chat_id, row, amount: float | None) -> str | None:
        """Raison de refuser la décision du référent sur un justificatif en attente, sinon None.
        `amount` : somme à déduire (None pour un refus)."""
        own = next((d for d in self.store.list_drivers(tenant.id, with_inactive=True)
                    if d.id == row["driver_id"]), None)
        if own and own.telegram_chat_id == chat_id:
            return "Vous ne pouvez pas confirmer votre propre déclaration : un autre référent doit le faire."
        if amount is not None:
            b = self._balance(tenant, row["driver_id"])
            if b is None or amount > b.remaining:
                # Des reçus comptés depuis la déclaration ont réduit le reste : le retour dépasserait l'avance.
                left = fcfa(b.remaining) if b else fcfa(0)
                what = "Cette dépense" if row.get("kind") == "depense" else "Ce retour"
                return (f"{what} de {fcfa(amount)} dépasse ce qui reste à justifier ({left}) : "
                        "non enregistré. Le chauffeur peut déclarer à nouveau le bon montant.")
        return None

    def _return_decision(self, tenant, chat_id, verb: str, ref: str, received: int | None = None) -> str | None:
        """Référent : monnaie bien reçue ou dépense acceptée (o), refusée (n), ou autre montant (a, puis montant
        tapé). Seuls les montants confirmés justifient l'avance."""
        return_id = uuid.UUID(hex=ref)
        row = self.store.advance_return(tenant.id, return_id)
        spend = bool(row) and row.get("kind") == "depense"
        done = "Cette dépense a déjà été traitée." if spend else "Ce retour de monnaie a déjà été traité."
        if verb == "a" and received is None:
            if row is None or row["status"] != "en_attente":
                return done
            blocked = self._return_blocked(tenant, chat_id, row, None)
            if blocked:
                return blocked
            self.store.set_chat_state(tenant.id, chat_id, {"etape": "monnaie_recue", "retour": return_id.hex})
            ask = ("Écrivez le montant à déduire de l'avance, en FCFA" if spend else
                   "Écrivez le montant que vous avez réellement reçu, en FCFA")
            return self.reply(tenant, chat_id, f"{ask} (déclaré : {fcfa(row['amount_fcfa'])}). Écrivez 0 pour "
                                               f"{'ne rien déduire' if spend else 'rien reçu'}.")
        if verb == "a" and received == 0:
            verb = "n"
        yes = verb in ("o", "a")
        declared = row["amount_fcfa"] if row else 0
        amount = (received if verb == "a" else declared) if yes else None
        if row and row["status"] == "en_attente":
            blocked = self._return_blocked(tenant, chat_id, row, amount)
            if blocked:
                return blocked
        if row is None or not self.store.decide_advance_return(
                tenant.id, return_id, "confirmee" if yes else "contestee", chat_id,
                amount=amount if verb == "a" else None):
            return done
        gap = yes and amount != declared
        action = ("depense_sur_avance_acceptee" if yes else "depense_sur_avance_refusee") if spend else \
            ("monnaie_confirmee" if yes else "monnaie_contestee")
        self._audit_quiet(tenant, f"referent:{chat_id}", action, "advance_return", return_id,
                          {"montant": amount if yes else declared, **({"declare": declared} if gap else {})})
        driver = next((d for d in self.store.list_drivers(tenant.id, with_inactive=True) if d.id == row["driver_id"]),
                      None)
        name = driver.full_name if driver else "le chauffeur"
        what = row.get("label") or "dépense"
        if driver and driver.telegram_chat_id:
            try:
                if yes:
                    b = self._balance(tenant, driver.id)
                    rest = f" Reste à justifier : {fcfa(b.remaining)}." if b else ""
                    if spend:
                        said = (f"Le référent accepte de déduire {fcfa(amount)} de votre avance sur les "
                                f"{fcfa(declared)} déclarés ({what})." if gap else
                                f"Le référent accepte de déduire {fcfa(amount)} de votre avance ({what}).")
                    else:
                        said = (f"Le référent indique avoir reçu {fcfa(amount)} sur les {fcfa(declared)} que vous "
                                f"avez déclaré rendre : {fcfa(amount)} sont déduits." if gap else
                                f"Le référent confirme avoir reçu les {fcfa(amount)} que vous avez rendus.")
                    self.reply(tenant, driver.telegram_chat_id, said + rest, driver)
                elif spend:
                    self.reply(tenant, driver.telegram_chat_id, f"Le référent refuse de déduire {fcfa(declared)} de "
                                                                f"votre avance ({what}) : ils restent à justifier. "
                                                                "Voyez-le directement.", driver)
                else:
                    self.reply(tenant, driver.telegram_chat_id, f"Le référent dit ne pas avoir reçu les "
                                                                f"{fcfa(declared)} de monnaie : ils restent "
                                                                "à justifier. Voyez-le directement.", driver)
            except Exception as err:
                erreurs.record(f"justificatif d'avance ({tenant.slug})", err)
                log.exception("Chauffeur non prévenu de la décision du référent sur son avance")
        if spend:
            if gap:
                return (f"Merci : {fcfa(amount)} déduits de l'avance de {name} (déclaré : {fcfa(declared)}). "
                        "Je le préviens de l'écart.")
            if yes:
                return f"Merci : {fcfa(amount)} déduits de l'avance de {name} ({what})."
            return f"C'est noté : les {fcfa(declared)} restent à justifier par {name}. Je l'en informe."
        if gap:
            return (f"Merci : {fcfa(amount)} reçus de {name} (déclaré : {fcfa(declared)}), déduits de son reste "
                    "à justifier. Je le préviens de l'écart.")
        if yes:
            return f"Merci : {fcfa(amount)} rendus par {name}, déduits de son reste à justifier."
        return f"C'est noté : les {fcfa(declared)} de {name} restent à justifier. Je l'en informe."

    def _typed_received(self, tenant, msg, text: str) -> bool:
        """Montant tapé par le référent après « Autre montant » sur un justificatif d'avance."""
        state = self.store.chat_state(tenant.id, msg.chat_id,
                                      datetime.now(timezone.utc) - timedelta(minutes=ADVANCE_STATE_MINUTES))
        if not state or state.get("etape") != "monnaie_recue":
            return False
        m = re.fullmatch(r"(\d[\d .\u202f\u00a0]*)\s*(?:f|fcfa|francs?)?", text.strip(), flags=re.IGNORECASE)
        self.store.set_chat_state(tenant.id, msg.chat_id, None)
        if not m:
            # Autre message : la saisie est abandonnée ; la question revient avec ses boutons (retirés à l'appui).
            row = self.store.advance_return(tenant.id, uuid.UUID(hex=state.get("retour", "")))
            if row and row["status"] == "en_attente":
                name = next((d.full_name for d in self.store.list_drivers(tenant.id, with_inactive=True)
                             if d.id == row["driver_id"]), "Le chauffeur")
                self.reply(tenant, msg.chat_id, _return_question(name, row["amount_fcfa"], row),
                           buttons=_actions_for(row))
            return False
        amount = int(re.sub(r"\D", "", m[1]))
        if amount > 10_000_000:
            self.store.set_chat_state(tenant.id, msg.chat_id, state)
            self.reply(tenant, msg.chat_id, "Ce montant n'est pas valable. Écrivez-le en chiffres, par exemple 4000.")
            return True
        answer = self._return_decision(tenant, msg.chat_id, "a", state.get("retour", ""), received=amount)
        if answer:
            self.reply(tenant, msg.chat_id, answer, menu=REFERENT_MENU)
        return True

    def _confirm_advance(self, tenant, driver, chat_id, advance, yes: bool) -> None:
        self.store.set_advance_status(tenant.id, advance.id, "confirmee" if yes else "contestee")
        self.store.audit(tenant.id, "chauffeur", "avance_confirmee" if yes else "avance_contestee",
                         "fuel_advance", advance.id, None)
        if yes:
            self.reply(tenant, chat_id, f"Merci, avance de {fcfa(advance.amount_fcfa)} confirmée. Envoyez-moi "
                                        "la photo de chaque reçu de carburant le jour même.", driver)
        else:
            self.reply(tenant, chat_id, "C'est noté, je préviens le référent.", driver)
            self.notify_referents(tenant, f"⚠️ {driver.full_name} dit ne pas avoir reçu l'avance de "
                                          f"{fcfa(advance.amount_fcfa)} du {advance.given_on:%d/%m/%Y}. "
                                          "Elle n'est plus comptée dans son solde.")

    # -- commandes du référent ----------------------------------------------------------------------

    def _referent_command(self, tenant, msg, command, text, today) -> None:
        args = text[len(command):].strip()
        if command == "/avance":
            return self._record_advance(tenant, msg.chat_id, args, today)
        if command == "/solde":
            return self._all_balances(tenant, msg.chat_id)
        if command in ("/valider", "/rejeter"):
            return self._review(tenant, msg.chat_id, args, command == "/valider")
        self.reply(tenant, msg.chat_id, REFERENT_HELP)

    def _record_advance(self, tenant, chat_id, args, today) -> None:
        m = re.fullmatch(r"(?P<name>.+?)\s+(?P<amount>\d[\d .]*?)\s*(?:f|fcfa)?"
                         r"(?:\s+(?P<method>[^\s\d]+))?", args, flags=re.IGNORECASE)
        if not m:
            return self.reply(tenant, chat_id, "Format : /avance NOM MONTANT [especes|mobile]\n"
                                               "Exemple : /avance KOUAKOU 50000 especes")
        amount = int(re.sub(r"\D", "", m["amount"]))
        method = METHODS.get((m["method"] or "especes").lower(), "autre")
        wanted = _fold(m["name"])
        matches = [d for d in self.store.list_drivers(tenant.id) if wanted in _fold(d.full_name)]
        if len(matches) != 1:
            names = ", ".join(d.full_name for d in matches[:8])
            return self.reply(tenant, chat_id, f"Plusieurs chauffeurs correspondent : {names}. Précisez le nom."
                              if matches else f"Aucun chauffeur ne correspond à « {m['name']} ».")
        driver = matches[0]
        if amount <= 0:
            return self.reply(tenant, chat_id, "Le montant doit être positif.")
        self._give_advance(tenant, chat_id, driver, amount, method, today)

    def _give_advance(self, tenant, chat_id, driver, amount: int, method: str, today, marker=None) -> None:
        """Enregistre l'avance remise par le référent et demande au chauffeur d'en confirmer la réception.
        `marker` : trace « bouton déjà traité » ; retirée si l'avance n'a pas pu être enregistrée, pour que
        Telegram (ou le référent) puisse renvoyer le même appui."""
        try:
            advance_id = self.store.add_advance(tenant.id, driver.id, amount, today, method, chat_id)
        except Exception:
            if marker is not None:
                self.store.forget_message(tenant.id, marker)
            raise
        self.store.audit(tenant.id, "referent", "avance_creee", "fuel_advance", advance_id,
                         {"montant": amount, "mode": method})
        how = METHOD_LABELS.get(method, "")
        text = f"Avance de {fcfa(amount)} {how} enregistrée pour {driver.full_name}.".replace("  ", " ")
        if driver.telegram_chat_id:
            try:
                ask = f"Le référent a enregistré une avance carburant de {fcfa(amount)} {how} le {today:%d/%m/%Y}. " \
                      "L'avez-vous bien reçue ?" + ("" if self.has_buttons else " Répondez OUI ou NON.")
                self.reply(tenant, driver.telegram_chat_id, ask.replace("  ", " "), driver,
                           buttons=[("✅ Oui, reçue", f"aq:o:{advance_id.hex}"), ("❌ Non", f"aq:n:{advance_id.hex}")])
                text += " Je lui demande de confirmer la réception."
            except Exception:
                # L'avance est enregistrée : ne pas inviter le référent à la ressaisir.
                log.exception("Demande de confirmation d'avance non envoyée")
                text += (" Je n'ai pas pu prévenir le chauffeur (problème technique) : l'avance est bien "
                         "enregistrée, ne la ressaisissez pas.")
        else:
            text += " Ce chauffeur n'a pas encore activé l'assistant : il ne peut pas confirmer."
        self.reply(tenant, chat_id, text, menu=REFERENT_MENU)

    def _all_balances(self, tenant, chat_id) -> None:
        lines = []
        for d in self.store.list_drivers(tenant.id, with_inactive=True):
            b = self._balance(tenant, d.id)
            if b is None:
                continue
            line = f"• {d.full_name} : {fcfa(b.advanced)} avancés, {fcfa(b.remaining)} à justifier"
            if b.open_items:
                line += f" (depuis le {b.open_items[0][0].given_on:%d/%m/%Y})"
            lines.append(line)
        if not lines:
            return self.reply(tenant, chat_id, "Aucune avance carburant en cours.", menu=REFERENT_MENU)
        self.reply(tenant, chat_id, "Avances carburant :\n" + "\n".join(lines), menu=REFERENT_MENU)

    def _review(self, tenant, chat_id, ref, accept: bool, quiet: bool = False) -> str | None:
        """/valider, /rejeter ou bouton sous l'alerte. « quiet » : le texte du résultat est rendu au lieu
        d'être envoyé (bouton)."""
        say = (lambda text: text) if quiet else (lambda text: self.reply(tenant, chat_id, text))
        found = self.store.find_expense(tenant.id, ref)
        if found is None:
            return say(f"Je ne trouve pas le reçu « {ref} ». Recopiez la référence "
                       "indiquée dans l'alerte (8 caractères).")
        expense_id, e = found
        status = "valide" if accept else "rejete"
        if not self.store.set_expense_status(tenant.id, expense_id, status):
            current = {"valide": "déjà validé", "rejete": "déjà rejeté"}.get(e.status, "pas à vérifier")
            return say(f"Ce reçu est {current} : rien n'a été changé.")
        self.store.audit(tenant.id, f"referent:{chat_id}" if quiet else "referent", f"depense_{status}", "expense",
                         expense_id, None)
        what = f"{fcfa(e.amount_fcfa) if e.amount_fcfa else 'montant inconnu'}" + (
            f" du {e.spent_on:%d/%m/%Y}" if e.spent_on else "")
        result = say(f"Reçu {what} {'validé' if accept else 'rejeté'}.")
        if not accept and e.driver_id:
            driver = next((d for d in self.store.list_drivers(tenant.id) if d.id == e.driver_id), None)
            if driver and driver.telegram_chat_id:
                self.reply(tenant, driver.telegram_chat_id, f"Votre reçu {what} n'a pas été accepté par le "
                                                            "référent. Rapprochez-vous de lui si besoin.", driver)
        return result

    def _dashboard(self, tenant, driver, vehicle, msg, ex: Extraction, sure, key=None, sha256=None,
                   propose: bool = True):
        if propose and not sure and vehicle and ex.odometer_km and not ex.missing_required():
            # Lecture incertaine mais un chiffre est lu : le chauffeur confirme ou corrige d'un appui, plutôt
            # que de renvoyer une photo qui ne sera pas meilleure. (Pas pendant une prise ou remise de véhicule,
            # qui attend sa photo dans la même conversation.)
            self._propose_km(tenant, driver, vehicle, msg, ex, key, sha256)
            return None, vehicle
        recorded = False
        rules = tenant.rules
        sent_at, late = msg.sent_at, False
        if propose and sure and vehicle and ex.odometer_km:
            # Photo prise plus tôt (plein du matin envoyé à midi) : le GPS dit quand le véhicule affichait ce
            # compteur, et le relevé est daté de ce moment-là au lieu d'être pris pour une photo ancienne.
            moment = self._photo_moment(tenant, vehicle, ex.odometer_km, sent_at)
            if moment is not None:
                msg, late = replace(msg, sent_at=moment), True
        blocking: list[Anomaly] = []      # relevé non retenu, le référent tranche
        notes: list[Anomaly] = []         # relevé retenu, le référent est prévenu
        change, jump = None, False   # autre véhicule du parc qui correspond au compteur ; saut inexpliqué
        if sure and ex.odometer_km and rules.vehicle_change_check and len(_norm(ex.plate_seen or "")) < 5:
            if not self._fits(vehicle, ex.odometer_km, msg.sent_at, rules):
                change = self._matching_vehicle(tenant, vehicle, ex.odometer_km, msg.sent_at, rules)
                jump = change is None and vehicle is not None and vehicle.odometer_km is not None \
                    and ex.odometer_km >= float(vehicle.odometer_km)
        frozen = None   # compteur bloqué : (première photo au même kilométrage, km GPS depuis, ou None)
        if vehicle and sure and ex.odometer_km and not change and not jump:
            frozen = self._frozen_odometer(tenant, vehicle, ex.odometer_km, msg.sent_at, sha256)
        if vehicle and sure and ex.odometer_km and not change and not frozen:
            blocking, notes = self._reading_checks(tenant, vehicle, msg, ex, sha256)
        if change:
            candidate, reference = change
            known = (f"à {vehicle.label} ({num(float(vehicle.odometer_km))} km)" if vehicle and vehicle.odometer_km
                     else f"à {vehicle.label}" if vehicle else "au véhicule qui vous est affecté")
            text = (f"Ce compteur ({num(ex.odometer_km)} km) ne correspond pas {known}, mais à {candidate.label} "
                    f"({num(reference)} km). Avez-vous changé de véhicule ?"
                    + ("" if self.has_buttons else " Répondez OUI ou NON."))
        elif jump:
            text = (f"Ce relevé ({num(ex.odometer_km)} km) est très au-dessus du dernier connu pour {vehicle.label} "
                    f"({num(float(vehicle.odometer_km))} km). Je le transmets au référent pour vérification.")
            self.notify_referents(tenant, f"{vehicle.label} : relevé de {num(ex.odometer_km)} km envoyé par "
                                          f"{driver.full_name}, alors que le dernier connu est de "
                                          f"{num(float(vehicle.odometer_km))} km, et aucun véhicule du parc ne "
                                          "correspond. Non enregistré, à vérifier (autre véhicule ?).")
        elif frozen:
            text = self._report_frozen(tenant, vehicle, driver, msg, ex.odometer_km, *frozen)
            blocking.append(Anomaly("compteur_bloque", f"compteur bloqué à {num(ex.odometer_km)} km"))
        elif vehicle is None and sure and ex.odometer_km:
            text = "Aucun véhicule ne vous est affecté : je transmets ce relevé au référent."
            self.notify_referents(tenant, f"Relevé de {num(ex.odometer_km)} km envoyé par {driver.full_name}, qui "
                                          "n'a aucun véhicule affecté et dont le compteur ne correspond à aucun "
                                          "véhicule du parc. Non enregistré.")
        elif vehicle and sure and ex.odometer_km and _plate_mismatch(vehicle, ex):
            text = (f"Ce tableau de bord semble être celui du véhicule {ex.plate_seen}, alors que vous êtes "
                    f"affecté à {vehicle.label}. Je le transmets au référent pour vérification.")
            self.notify_referents(tenant, f"Relevé de {num(ex.odometer_km)} km envoyé par {driver.full_name} "
                                          f"pour {ex.plate_seen} (affecté à {vehicle.label}). Non enregistré, à vérifier.")
        elif vehicle and sure and ex.odometer_km and vehicle.odometer_km and ex.odometer_km < float(vehicle.odometer_km) \
                and vehicle.odometer_source != "gps":   # kilométrage GPS d'un compteur en panne : la photo reprend la main
            # Un compteur ne recule pas : photo ancienne ou lecture erronée.
            text = (f"Ce relevé ({num(ex.odometer_km)} km) est inférieur au dernier connu pour {vehicle.label} "
                    f"({num(float(vehicle.odometer_km))} km). Je le transmets au référent pour vérification.")
            self.notify_referents(tenant, f"{vehicle.label} : relevé de {num(ex.odometer_km)} km envoyé par "
                                          f"{driver.full_name}, inférieur au dernier connu "
                                          f"({num(float(vehicle.odometer_km))} km). Non enregistré, à vérifier.")
        elif vehicle and sure and ex.odometer_km and blocking:
            text = "Photo du tableau de bord reçue. Je la transmets au référent pour vérification."
            self.notify_referents(tenant, f"{vehicle.label} : relevé de {num(ex.odometer_km)} km envoyé par "
                                          f"{driver.full_name}, non enregistré :"
                                          + "".join(f"\n• {a.text}" for a in blocking))
        elif vehicle and sure and ex.odometer_km:
            if not (late and vehicle.odometer_km and ex.odometer_km < float(vehicle.odometer_km)):
                self.store.update_odometer(tenant.id, vehicle.id, ex.odometer_km, "photo")
            self.store.audit(tenant.id, "agent", "releve_compteur", "vehicle", vehicle.id,
                             {"km": ex.odometer_km, "carburant_pct": ex.fuel_level_pct})
            recorded = True
            when = msg.sent_at.astimezone(tenant.tz)
            text = (f"Relevé du {when:%d/%m/%Y} à {when:%H:%M} enregistré pour {vehicle.label} : "
                    f"{num(ex.odometer_km)} km" + _fuel_text(ex.fuel_level_pct, vehicle.tank_capacity_l) + ".")
            if late:
                text += " Photo envoyée après coup : son heure a été retrouvée grâce au GPS du véhicule."
                self.store.audit(tenant.id, "agent", "photo_tardive", "vehicle", vehicle.id,
                                 {"km": ex.odometer_km, "date_retrouvee": msg.sent_at.isoformat(),
                                  "envoyee_le": sent_at.isoformat()})
        elif not (vehicle and sure):
            text = self._ask_back(ex)
        else:
            text = "Photo du tableau de bord reçue."
        if recorded and self._complete_fills(tenant, vehicle, msg, ex):
            text += " Plein enregistré comme point de départ du suivi de consommation."
        if recorded and ex.fuel_level_pct is not None:
            text += self._receipt_expected(tenant, vehicle, msg, ex)
            checks, counted = self._fuel_checks(tenant, vehicle, msg, ex)
            notes += checks
            if counted:
                text += (" Votre reçu de carburant est maintenant comptabilisé." if counted == 1 else
                         f" Vos {counted} reçus de carburant sont maintenant comptabilisés.")
            if ex.fuel_level_pct <= rules.low_fuel_pct:
                notes.append(Anomaly("niveau_bas", f"niveau de carburant bas ({ex.fuel_level_pct:.0f} %)"))
        reading_id = self.store.add_dashboard_reading(tenant.id, {
            "vehicle_id": vehicle.id if vehicle else None, "driver_id": driver.id, "read_at": msg.sent_at,
            "sent_at": sent_at, "odometer_km": ex.odometer_km, "fuel_level_pct": ex.fuel_level_pct,
            "warning_lights": ex.warning_lights, "file_key": key, "recorded": recorded, "file_sha256": sha256,
            "anomalies": [{"code": a.code, "texte": a.text} for a in blocking + notes],
            "proposed_vehicle_id": change[0].id if change else None, "change_status": "question" if change else None})
        if recorded and notes:
            self.notify_referents(tenant, f"{vehicle.label} : relevé de {driver.full_name} enregistré, à surveiller :"
                                          + "".join(f"\n• {a.text}" for a in notes))
        if recorded and not late:   # compteur Wialon déjà plus loin : ne pas le ramener à la photo du matin
            self._sync_wialon(tenant, vehicle, driver, reading_id, ex.odometer_km, key)
        lights_question = None
        if late:
            pass                    # voyants d'un moment passé : rien à faire constater maintenant
        elif ex.warning_lights and _lights_to_confirm(ex, rules, self.has_buttons):
            # Contact mis, moteur à l'arrêt (ou moteur non lu) : les voyants s'allument pour le test des ampoules.
            # Ils sont relevés, et le chauffeur dit d'un appui s'ils s'éteignent au démarrage ; le référent n'est
            # prévenu que si un voyant reste allumé.
            text += (f" Voyants allumés au contact : {', '.join(ex.warning_lights)}. C'est normal moteur à l'arrêt "
                     "(test des voyants).")
            if self.has_buttons:
                lights_question = (LIGHTS_QUESTION, [("✅ Tous éteints", f"vy:e:{reading_id.hex}"),
                                                     ("⚠️ Un voyant reste allumé", f"vy:a:{reading_id.hex}")])
            else:
                text += " Si un voyant reste allumé moteur démarré, renvoyez une photo moteur en marche."
        elif ex.warning_lights:
            text += self._report_lights(tenant, driver, change[0] if change else vehicle, msg.sent_at,
                                        ex.warning_lights, key)
        question = [("Oui", f"vq:o:{reading_id.hex}"), ("Non", f"vq:n:{reading_id.hex}")] if change else None
        if lights_question and not question:
            self.reply(tenant, msg.chat_id, f"{text}\n\n{lights_question[0]}", driver, buttons=lights_question[1])
            return reading_id, (change[0] if change else vehicle)
        self.reply(tenant, msg.chat_id, text, driver, buttons=question)
        if lights_question:
            self.reply(tenant, msg.chat_id, lights_question[0], driver, buttons=lights_question[1])
        return reading_id, (change[0] if change else vehicle)

    def _report_lights(self, tenant, driver, vehicle, when, lights: list[str], key=None) -> str:
        """Voyants allumés moteur en marche : incident ouvert et référents prévenus."""
        listed = ", ".join(lights)
        self.store.open_incident(tenant.id, Incident("panne", vehicle.id if vehicle else None, driver.id,
                                                     when, f"Voyants allumés : {listed}"))
        self.notify_referents(tenant, f"{driver.full_name} ({vehicle.label if vehicle else 'sans véhicule'}) : "
                                      f"voyant(s) allumé(s) — {listed}.")
        return f" Voyant(s) allumé(s) : {listed}. Le référent est prévenu."

    def _lights_answer(self, tenant, driver, verb: str, ref: str) -> str | None:
        """Réponse du chauffeur après le démarrage : les voyants vus au contact se sont-ils éteints ?"""
        reading_id = uuid.UUID(hex=ref)
        reading = self.store.reading_lights(tenant.id, reading_id)
        if not reading or reading["driver_id"] != driver.id or verb not in ("e", "a"):
            return "Cette question n'est plus d'actualité."
        if self.store.alerts_sent(tenant.id, "voyants_contact", reading_id):
            return "Vous avez déjà répondu pour ces voyants."
        self.store.mark_alert_sent(tenant.id, "voyants_contact", reading_id, verb)
        if verb == "e":
            self.store.audit(tenant.id, "chauffeur", "voyants_eteints", "dashboard_reading", reading_id, None)
            return "Merci, aucun voyant à signaler."
        # Photo d'un autre véhicule du parc (compteur) : le voyant est celui du véhicule proposé.
        vehicle_id = reading.get("proposed_vehicle_id") or reading["vehicle_id"]
        vehicle = self.store.get_vehicle(tenant.id, vehicle_id) if vehicle_id else None
        lights = list(reading["warning_lights"] or [])
        listed = ", ".join(lights) or "voyant non précisé"
        self.store.open_incident(tenant.id, Incident("panne", vehicle.id if vehicle else None, driver.id,
                                                     datetime.now(timezone.utc),
                                                     f"Voyant resté allumé moteur démarré (au contact : {listed})"))
        self.notify_referents(tenant, f"⚠️ {driver.full_name} ({vehicle.label if vehicle else 'sans véhicule'}) : "
                                      f"un voyant reste allumé moteur démarré. Voyants vus au contact : {listed}.",
                              photo_key=reading["file_key"])
        return ("Le référent est prévenu. Envoyez une photo du tableau de bord moteur en marche, "
                "pour montrer le voyant resté allumé.")

    # -- kilométrage lu avec un doute : confirmation du chauffeur --------------------------------------------

    def _propose_km(self, tenant, driver, vehicle, msg, ex: Extraction, key, sha256) -> None:
        ref = uuid.uuid4().hex
        lights = list(ex.warning_lights)
        lights_text = ""
        if lights and not _lights_to_confirm(ex, tenant.rules, self.has_buttons):
            # Voyant allumé moteur en marche : signalé tout de suite, même si le kilométrage n'est jamais confirmé.
            lights_text = self._report_lights(tenant, driver, vehicle, msg.sent_at, lights, key)
            lights = []
        self.store.audit(tenant.id, "agent", "releve_a_confirmer", "vehicle", vehicle.id,
                         {"km": ex.odometer_km, "confidence": ex.confidence, "key": key})
        fuel = f" et un niveau de carburant d'environ {ex.fuel_level_pct:.0f} %" if ex.fuel_level_pct is not None else ""
        text = f"J'ai lu {num(ex.odometer_km)} km au compteur{fuel}. Est-ce bien le kilométrage affiché ?"
        if self.has_buttons:
            self.reply(tenant, msg.chat_id, text + lights_text, driver,
                       buttons=[("✅ Oui, c'est juste", f"km:o:{ref}"), ("✏️ Non, je corrige", f"km:c:{ref}")])
        else:
            self.reply(tenant, msg.chat_id, text + " Répondez OUI, ou écrivez le bon kilométrage en chiffres."
                       + lights_text, driver)
        # Question posée : la réponse est attendue (une question non reçue ne doit pas pouvoir être confirmée).
        self.store.set_chat_state(tenant.id, msg.chat_id, {
            "etape": "km_confirmer", "ref": ref, "chauffeur": driver.id.hex, "vehicule": vehicle.id.hex,
            "km": ex.odometer_km, "carburant": ex.fuel_level_pct, "voyants": lights, "moteur": ex.engine_running,
            "heure": ex.display_time.isoformat(timespec="minutes") if ex.display_time else None,
            "plaque": ex.plate_seen, "resume": ex.summary, "confiance": ex.confidence,
            "piece": key, "sha256": sha256, "envoye_le": msg.sent_at.isoformat()})

    def _km_state(self, tenant, chat_id, driver) -> dict | None:
        state = self.store.chat_state(tenant.id, chat_id,
                                      datetime.now(timezone.utc) - timedelta(minutes=KM_STATE_MINUTES))
        ok = state and state.get("etape") == "km_confirmer" and state.get("chauffeur") == driver.id.hex
        return state if ok else None

    def _km_answer(self, tenant, driver, chat_id, verb: str, ref: str) -> str | None:
        state = self._km_state(tenant, chat_id, driver)
        if not state or state.get("ref") != ref:
            return "Ce relevé a déjà reçu une réponse ou n'est plus d'actualité. Renvoyez une photo si besoin."
        if verb == "o":
            self._confirm_km(tenant, driver, chat_id, state, None)
            return None
        if verb == "c":
            return "Écrivez le kilométrage affiché au compteur, en chiffres (par exemple 121411)."
        raise ValueError(f"Réponse inconnue : km:{verb}")

    def _typed_km(self, tenant, driver, msg, text: str) -> bool:
        """Réponse tapée au kilométrage proposé : « oui », ou le bon chiffre. True si elle est prise en charge."""
        state = self._km_state(tenant, msg.chat_id, driver)
        if not state:
            return False
        folded = _fold(text).strip(" .!")
        if folded in ("oui", "ok", "c'est juste", "juste"):
            self._confirm_km(tenant, driver, msg.chat_id, state, None)
            return True
        if folded == "non":
            self.reply(tenant, msg.chat_id, "Écrivez le kilométrage affiché au compteur, en chiffres "
                                            "(par exemple 121411).", driver)
            return True
        m = re.fullmatch(r"(\d[\d .\u202f\u00a0]*)\s*(?:km)?", text.strip(), flags=re.IGNORECASE)
        if not m:
            return False   # autre message : la question reste ouverte jusqu'à son expiration
        km = int(re.sub(r"\D", "", m[1]))
        if not 0 < km < 3_000_000:
            self.reply(tenant, msg.chat_id, "Ce kilométrage n'est pas valable. Écrivez les chiffres du compteur, "
                                            "par exemple 121411.", driver)
            return True
        self._confirm_km(tenant, driver, msg.chat_id, state, float(km))
        return True

    def _confirm_km(self, tenant, driver, chat_id, state: dict, typed: float | None) -> None:
        """Kilométrage confirmé (ou corrigé) par le chauffeur : le relevé suit le chemin d'une lecture sûre,
        avec tous ses contrôles (recul du compteur, écart GPS, autre véhicule...)."""
        self.store.set_chat_state(tenant.id, chat_id, None)
        vehicle = self.store.get_vehicle(tenant.id, uuid.UUID(hex=state["vehicule"]))
        km = typed if typed is not None else float(state["km"])
        self.store.audit(tenant.id, "chauffeur", "releve_corrige" if typed is not None and typed != state["km"]
                         else "releve_confirme", "vehicle", vehicle.id if vehicle else None,
                         {"lu": state["km"], "retenu": km, "confidence": state.get("confiance")})
        ex = Extraction(kind="tableau_de_bord", confidence=1.0, summary=state.get("resume") or "",
                        odometer_km=km, fuel_level_pct=state.get("carburant"),
                        display_time=_as_time(state.get("heure")), plate_seen=state.get("plaque"),
                        warning_lights=list(state.get("voyants") or []), engine_running=state.get("moteur"))
        msg = SimpleNamespace(chat_id=chat_id, sent_at=datetime.fromisoformat(state["envoye_le"]), text=None)
        self._dashboard(tenant, driver, vehicle, msg, ex, True, state.get("piece"), state.get("sha256"))
        if typed is not None and typed != state["km"]:
            label = vehicle.label if vehicle else "sans véhicule"
            self.store.audit(tenant.id, "agent", "releve_saisi", "vehicle", vehicle.id if vehicle else None,
                             {"km": km})
            self.notify_referents(tenant, f"{label} : kilométrage corrigé à la main par {driver.full_name} : "
                                          f"{num(km)} km (photo lue {num(state['km'])} km).",
                                  photo_key=state.get("piece"))

    def _wialon_km(self, vehicle) -> float | None:
        """Compteur Wialon du véhicule, None s'il n'est pas lisible."""
        if not (vehicle and vehicle.wialon_unit_id and compteur_wialon.can_write(self.telemetry)):
            return None
        try:
            return self.telemetry.mileage_counter(vehicle.wialon_unit_id)
        except Exception:
            log.exception("Compteur Wialon illisible pour %s", vehicle.label)
            return None

    def _photo_moment(self, tenant, vehicle, km: float, now: datetime) -> datetime | None:
        """Photo du tableau de bord envoyée après coup : le moment, d'après le GPS, où le véhicule affichait
        ce compteur (arrêt le plus proche), s'il date de moins de late_photo_max_hours. None si la photo est
        cohérente avec l'heure d'envoi, ou si rien ne permet de la dater (elle suit alors les contrôles)."""
        rules = tenant.rules
        if not (self.telemetry and vehicle.wialon_unit_id) or vehicle.odometer_source == "gps":
            return None
        try:
            previous = [r for r in self.store.dashboard_readings(tenant.id, vehicle.id,
                                                                 now - timedelta(days=rules.gps_check_max_days), now)
                        if r["odometer_km"] is not None]
            if not previous:
                return None
            last = previous[-1]
            delta = km - float(last["odometer_km"])
            if delta < 0:
                return None
            samples = sorted(self.telemetry.samples(vehicle.wialon_unit_id, last["read_at"], now), key=lambda s: s.at)
        except Exception:  # Wialon indisponible : la photo suit les contrôles habituels
            log.exception("Lecture Wialon impossible pour %s", vehicle.label)
            return None
        if len(samples) < 2:
            return None
        travelled = releves.cumulative_km(samples)
        if not releves.gps_gap(km, float(last["odometer_km"]), travelled[-1], last["read_at"], rules):
            return None   # compteur cohérent avec l'heure d'envoi
        tolerance = max(rules.gps_km_tolerance / 3, 2.0)
        close = [(abs(d - delta), s) for d, s in zip(travelled, samples) if abs(d - delta) <= tolerance]
        stopped = [c for c in close if (c[1].speed_kmh or 0) <= 3]
        if not (stopped or close):
            return None
        moment = min(stopped or close, key=lambda c: (c[0], -c[1].at.timestamp()))[1].at.replace(second=0, microsecond=0)
        if moment < now - timedelta(hours=rules.late_photo_max_hours):
            return None
        # Photos d'avant et d'après le plein : même compteur, même arrêt ; on garde leur ordre d'envoi.
        taken = [r["read_at"] for r in self.store.dashboard_readings(tenant.id, vehicle.id, moment,
                                                                    moment + timedelta(minutes=10))]
        if taken:
            moment = max(taken) + timedelta(minutes=2)
        return moment

    def _fits(self, vehicle, km: float, now, rules) -> bool:
        """Le compteur photographié peut-il être celui de ce véhicule ? Un compteur inconnu ne permet pas
        d'en douter ; le compteur Wialon tranche quand le dernier relevé connu ne colle pas."""
        if vehicle is None:
            return False
        if vehicle.odometer_source == "gps":   # compteur en panne suivi au GPS : réparé, il repart d'en dessous
            return True
        if releves.odometer_fits(km, vehicle.odometer_km, vehicle.odometer_at, now, rules) is not False:
            return True
        wialon_km = self._wialon_km(vehicle)
        return wialon_km is not None and abs(km - wialon_km) <= rules.vehicle_change_wialon_km

    def _matching_vehicle(self, tenant, vehicle, km: float, now, rules):
        """Autre véhicule actif du parc dont le compteur (Wialon, sinon dernier relevé) correspond à la photo :
        (véhicule, compteur de référence), le plus proche, ou None."""
        best = None
        for v in self.store.list_vehicles(tenant.id):
            if vehicle and v.id == vehicle.id:
                continue
            wialon_km = self._wialon_km(v)
            if wialon_km is not None and abs(km - wialon_km) <= rules.vehicle_change_wialon_km:
                ref = wialon_km
            elif releves.odometer_fits(km, v.odometer_km, v.odometer_at, now, rules):
                ref = v.odometer_km
            else:
                continue
            if best is None or abs(km - ref) < abs(km - best[1]):
                best = (v, ref)
        return best

    def _frozen_odometer(self, tenant, vehicle, km: float, now, sha256):
        """Compteur bloqué : la même valeur sur plusieurs photos alors que le véhicule roule (GPS, ou pleins
        de carburant sans GPS). Renvoie (date de la première photo, km GPS depuis ou None), ou None."""
        rules = tenant.rules
        if sha256 and self.store.find_duplicate_reading(tenant.id, sha256):
            return None   # même photo renvoyée : autre contrôle
        rows = [r for r in self.store.recent_readings(tenant.id, vehicle.id, now - timedelta(days=rules.frozen_odometer_days))
                if r["odometer_km"] is not None and r["read_at"] < now
                and not any(a.get("code") == "photo_deja_envoyee" for a in (r["anomalies"] or []))]
        same = []
        for r in reversed(rows):
            if abs(float(r["odometer_km"]) - km) > 1:
                break
            same.append(r)
        if len(same) + 1 < rules.frozen_odometer_readings:
            return None
        first = same[-1]["read_at"]
        if self.telemetry and vehicle.wialon_unit_id:
            try:
                samples = self.telemetry.samples(vehicle.wialon_unit_id, first, now)
            except Exception:
                log.exception("Lecture Wialon impossible pour %s", vehicle.label)
                return None
            gps = usage(samples).distance_km if len(samples) >= 2 else 0.0
            return (first, gps) if gps >= rules.frozen_odometer_min_gps_km else None
        if now - first >= timedelta(days=1) and self.store.fuel_expenses_between(tenant.id, vehicle.id, first, now):
            return (first, None)
        return None

    def _report_frozen(self, tenant, vehicle, driver, msg, km: float, first, gps_km) -> str:
        """Compteur en panne : incident et référent prévenus une fois ; le kilométrage GPS fait avancer le
        compteur du véhicule (entretiens) jusqu'à ce qu'une photo montre un compteur qui repart."""
        since = first.astimezone(tenant.tz)
        if gps_km is not None:
            estimate = km + gps_km
            if vehicle.odometer_km is None or estimate > float(vehicle.odometer_km):
                self.store.update_odometer(tenant.id, vehicle.id, estimate, "gps")
            why = (f"le GPS compte {num(gps_km)} km depuis. Le kilométrage GPS ({num(estimate)} km) sert aux "
                   "entretiens jusqu'à la réparation.")
        else:
            why = "des pleins de carburant ont été faits entre-temps (pas de GPS pour suivre le kilométrage)."
        ref = uuid.uuid5(uuid.NAMESPACE_URL, f"falcon-fleet/compteur-bloque/{vehicle.id}/{round(km)}")
        if "signale" not in self.store.alerts_sent(tenant.id, "compteur_bloque", ref):
            self.store.mark_alert_sent(tenant.id, "compteur_bloque", ref, "signale")
            self.store.open_incident(tenant.id, Incident("panne", vehicle.id, driver.id, msg.sent_at,
                                                         f"Compteur kilométrique probablement en panne : bloqué à "
                                                         f"{num(km)} km depuis le {since:%d/%m/%Y}"))
            self.notify_referents(tenant, f"{vehicle.label} : compteur kilométrique probablement en panne, bloqué à "
                                          f"{num(km)} km sur les photos depuis le {since:%d/%m/%Y}, alors que {why} "
                                          "Un incident est ouvert.")
        elif gps_km is not None:
            self.store.audit(tenant.id, "agent", "compteur_bloque_gps", "vehicle", vehicle.id,
                             {"photo": km, "gps": gps_km})
        return (f"Votre compteur semble bloqué à {num(km)} km alors que le véhicule roule. Le référent est prévenu ; "
                "continuez à envoyer vos photos du tableau de bord.")

    def _answer_vehicle_change(self, tenant, driver, chat_id, change: dict, yes: bool) -> None:
        km, proposed = change["odometer_km"], change["proposed_label"]
        if yes:
            if not self.store.set_vehicle_change(tenant.id, change["id"], "a_confirmer", "question"):
                return
            self.store.audit(tenant.id, "chauffeur", "changement_vehicule", "dashboard_reading", change["id"],
                             {"avant": change["vehicle_label"], "apres": proposed})
            self.reply(tenant, chat_id, f"Merci. Le référent va confirmer votre affectation à {proposed} ; votre "
                                        f"relevé de {num(km)} km y sera alors enregistré.", driver)
            self.notify_referents(tenant, f"{driver.full_name} indique avoir changé de véhicule : "
                                          f"{change['vehicle_label'] or 'aucun véhicule'} → {proposed} (compteur "
                                          f"photographié à {num(km)} km). À confirmer : {_alerts_link(tenant)}",
                                  actions=[("✅ Confirmer", f"cv:v:{change['id'].hex}"),
                                           ("❌ Refuser", f"cv:r:{change['id'].hex}")], photo_key=change["file_key"])
            return
        if not self.store.set_vehicle_change(tenant.id, change["id"], "non", "question"):
            return
        self.reply(tenant, chat_id, "D'accord. Ce relevé n'est pas enregistré : je le transmets au référent "
                                    "pour vérification.", driver)
        self.notify_referents(tenant, f"Relevé de {num(km)} km envoyé par {driver.full_name} : il ne correspond pas "
                                      f"à {change['vehicle_label'] or 'son véhicule'}"
                                      + (f" ({num(change['vehicle_km'])} km)" if change["vehicle_km"] else "")
                                      + f", mais le chauffeur dit ne pas avoir changé de véhicule ({proposed} "
                                        "correspondait). Non enregistré, à vérifier.")

    def _sync_wialon(self, tenant, vehicle, driver, reading_id, km: float, key: str | None = None) -> None:
        """Relevé retenu : le compteur kilométrique Wialon est recalé sur la photo, ou soumis au référent
        quand l'écart est trop grand."""
        rules, client = tenant.rules, self.telemetry
        if not (rules.wialon_odometer_sync and vehicle.wialon_unit_id and compteur_wialon.can_write(client)):
            return
        try:
            current = client.mileage_counter(vehicle.wialon_unit_id)
        except Exception:
            log.exception("Compteur Wialon illisible pour %s", vehicle.label)
            return
        decision = compteur_wialon.decide(km, current, rules)
        if decision is None:
            return
        if decision == "a_valider":
            self.store.set_reading_wialon(tenant.id, reading_id, "a_valider", current)
            gap = "illisible dans Wialon" if current is None else \
                f"écart de {num(abs(km - current))} km avec Wialon ({num(current)} km)"
            where = _alerts_link(tenant)
            self.notify_referents(tenant, f"{vehicle.label} : compteur photographié par {driver.full_name} à "
                                          f"{num(km)} km, {gap}. Mise à jour du compteur Wialon à valider : {where}",
                                  actions=[("✅ Mettre à jour Wialon", f"cw:v:{reading_id.hex}"),
                                           ("Ignorer", f"cw:i:{reading_id.hex}")], photo_key=key)
            return
        if compteur_wialon.apply(self.store, client, tenant.id, reading_id, vehicle.wialon_unit_id, km, current):
            self.store.audit(tenant.id, "agent", "compteur_wialon", "dashboard_reading", reading_id,
                             {"km": km, "avant": current})
        else:
            self.notify_referents(tenant, f"{vehicle.label} : Wialon a refusé la mise à jour du compteur à "
                                          f"{num(km)} km. Vérifiez que l'accès Wialon a le droit de modifier "
                                          "les compteurs.")

    def _reading_checks(self, tenant, vehicle, msg, ex: Extraction, sha256) -> tuple[list[Anomaly], list[Anomaly]]:
        """Photo ancienne ou déjà envoyée : (contrôles bloquants, remarques)."""
        rules, now = tenant.rules, msg.sent_at
        blocking, notes = [], []
        if sha256 and (first := self.store.find_duplicate_reading(tenant.id, sha256)):
            blocking.append(Anomaly("photo_deja_envoyee", f"photo déjà envoyée le "
                                                          f"{first.astimezone(tenant.tz):%d/%m/%Y à %H:%M}"))
        gap = releves.clock_gap_minutes(ex.display_time, now.astimezone(tenant.tz))
        if gap is not None and gap > rules.dashboard_clock_tolerance_minutes:
            # Horloge souvent mal réglée : simple remarque, le GPS tranche quand il est là.
            notes.append(Anomaly("heure_affichee", f"le tableau de bord affiche {ex.display_time:%H:%M}, photo "
                                                   f"envoyée à {now.astimezone(tenant.tz):%H:%M}"))
        if self.telemetry and vehicle.wialon_unit_id:
            previous = self.store.dashboard_readings(tenant.id, vehicle.id,
                                                     now - timedelta(days=rules.gps_check_max_days), now)
            previous = [r for r in previous if r["odometer_km"] is not None]
            try:
                if previous and vehicle.odometer_source != "gps":   # compteur réparé : il a « perdu » des km
                    last = previous[-1]
                    samples = self.telemetry.samples(vehicle.wialon_unit_id, last["read_at"], now)
                    if len(samples) >= 2 and (a := releves.gps_gap(ex.odometer_km, float(last["odometer_km"]),
                                                                   usage(samples).distance_km,
                                                                   last["read_at"].astimezone(tenant.tz), rules)):
                        blocking.append(a)
                if ex.fuel_level_pct is not None and vehicle.tank_capacity_l:
                    recent = [s for s in self.telemetry.samples(vehicle.wialon_unit_id, now - timedelta(minutes=30), now)
                              if s.fuel_l is not None]
                    if recent and (a := releves.sensor_gap(ex.fuel_level_pct, recent[-1].fuel_l,
                                                           vehicle.tank_capacity_l, rules)):
                        notes.append(a)
            except Exception:  # Wialon indisponible : le relevé suit son cours sans ce contrôle
                log.exception("Lecture Wialon impossible pour %s", vehicle.label)
        return blocking, notes

    def _fuel_checks(self, tenant, vehicle, msg, ex: Extraction) -> tuple[list[Anomaly], int]:
        """Relevé retenu avec un niveau de carburant : plein contrôlé par la photo d'avant, consommation
        depuis le relevé précédent, et reçus qui n'attendaient que cette photo d'après le plein.
        Renvoie (contrôles en échec, nombre de reçus désormais comptés)."""
        out, counted = self._fuel_checks_by_gauge(tenant, vehicle, msg, ex), 0
        window = timedelta(hours=tenant.rules.fill_photo_window_hours)
        for fill in self.store.fuel_expenses_between(tenant.id, vehicle.id, msg.sent_at - window, msg.sent_at):
            if self.store.clear_expense_anomaly(tenant.id, fill["id"], "jauge_apres_attendue") == "enregistre":
                counted += 1
                self.store.audit(tenant.id, "agent", "jauge_apres_recue", "expense", fill["id"], None)
        return out, counted

    def _fuel_checks_by_gauge(self, tenant, vehicle, msg, ex: Extraction) -> list[Anomaly]:
        rules, now, out = tenant.rules, msg.sent_at, []
        window = timedelta(hours=rules.fill_photo_window_hours)
        cap = vehicle.tank_capacity_l
        if not cap:
            return out
        with_fuel = [r for r in self.store.dashboard_readings(tenant.id, vehicle.id,
                                                              now - timedelta(days=rules.gps_check_max_days), now)
                     if r["fuel_level_pct"] is not None and r["read_at"] < now]
        fills = self.store.fuel_expenses_between(tenant.id, vehicle.id, now - window, now)
        for fill in fills:   # photo d'après le plein : on cherche la photo d'avant
            before = [r for r in with_fuel if fill["at"] - window <= r["read_at"] <= fill["at"]]
            if before and (a := releves.fill_gap(float(before[-1]["fuel_level_pct"]), ex.fuel_level_pct, cap,
                                                  fill["liters"], rules)):
                status = self.store.flag_expense(tenant.id, fill["id"], {"code": a.code, "texte": a.text})
                self.store.audit(tenant.id, "agent", "controle_jauge", "expense", fill["id"], {"texte": a.text})
                ref = expense_ref(fill["id"])
                out.append(Anomaly(a.code, f"reçu {ref} : {a.text}"
                                   + ((". Reçu repassé à vérifier (menu « Reçus à vérifier »)" if self.has_buttons
                                       else f". Reçu repassé à vérifier : /valider {ref} ou /rejeter {ref}")
                                      if status == "a_verifier" else "")))
        if with_fuel and with_fuel[-1]["odometer_km"] is not None:
            prev = with_fuel[-1]
            purchased = sum(f["liters"] or 0 for f in self.store.fuel_expenses_between(
                tenant.id, vehicle.id, prev["read_at"], now))
            _, a = releves.consumption_gap(km=ex.odometer_km - float(prev["odometer_km"]),
                                           before_pct=float(prev["fuel_level_pct"]), after_pct=ex.fuel_level_pct,
                                           purchased_l=purchased, capacity_l=cap,
                                           reference_l_100km=vehicle.fuel_reference_l_100km, rules=rules)
            if a:
                out.append(a)
        return out

    def _vehicle_document(self, tenant, driver, vehicle, msg, ex: Extraction, key, sure) -> None:
        if vehicle is None or ex.doc_type not in DOC_LABELS:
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
        if ex.missing_required():
            self.reply(tenant, msg.chat_id, f"J'ai reconnu la {label}, mais je n'arrive pas à lire sa date d'échéance. "
                                            "Pouvez-vous renvoyer une photo plus nette, à plat, où la date est visible ?", driver)
            self.notify_referents(tenant, f"{vehicle.label} : {label} envoyée par {driver.full_name}, date d'échéance "
                                          f"illisible. Non enregistrée, pièce {key}.")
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
                         {"doc_type": ex.doc_type, "expires_on": ex.expires_on, "confidence": ex.confidence})
        until = f"valable jusqu'au {ex.expires_on:%d/%m/%Y}" if ex.expires_on else "sans date d'échéance"
        if sure:
            self.reply(tenant, msg.chat_id, f"{label.capitalize()} enregistrée pour {vehicle.label}, {until}. Merci.", driver)
            self.notify_referents(tenant, f"{vehicle.label} : nouvelle {label} reçue, {until}."
                                          + (" Les relances sur l'ancienne s'arrêtent." if current else ""))
            return
        # Lecture incertaine : on enregistre quand même (une échéance non suivie est le pire cas)
        # et le référent contrôle la date sur la photo.
        self.reply(tenant, msg.chat_id, f"{label.capitalize()} enregistrée pour {vehicle.label}, {until}. "
                                        "Le référent va vérifier la date.", driver)
        self.notify_referents(tenant, f"🔎 {vehicle.label} : {label} envoyée par {driver.full_name}, {until}. "
                                      f"Lecture incertaine (confiance {round(ex.confidence * 100)} %) : "
                                      f"vérifiez la date sur la pièce {key}.")

    def _text(self, tenant: Tenant, driver: Driver, msg: IncomingMessage, text: str) -> None:
        lowered = f"{text.lower()} "
        kind = next((k for word, k in INCIDENT_WORDS.items() if word in lowered), None)
        vehicle = self._current_vehicle(tenant, driver)
        veh = vehicle.label if vehicle else "sans véhicule"
        claim = None if kind else self._claim_for_photo(tenant, driver)
        if claim and claim.get("driver_step") == "photos" and hasattr(self.store, "claim_location"):
            self.store.claim_location(tenant.id, claim["id"], text[:300])
            self.reply(tenant, msg.chat_id, "Lieu noté dans le dossier de l'accident. Merci, le référent suit le "
                                            "dossier avec l'assureur.", driver)
            self.notify_referents(tenant, f"Lieu de l'accident de {driver.full_name} : {text[:300]}")
            return
        if kind:
            incident_id = self.store.open_incident(tenant.id, Incident(kind, vehicle.id if vehicle else driver.vehicle_id,
                                                                       driver.id, msg.sent_at, text))
            self.store.audit(tenant.id, "agent", "incident_ouvert", "incident", incident_id, {"kind": kind})
            if kind == "accident" and self._open_claim(tenant, driver, msg, incident_id, text):
                self.notify_referents(tenant, f"🚨 Accident signalé par {driver.full_name} ({veh}) : {text}\n"
                                              "Le dossier sinistre est ouvert ; le chauffeur répond aux questions.")
                return
            self.reply(tenant, msg.chat_id, f"Signalement enregistré ({kind}). Le référent est prévenu. "
                                            "Si ce n'est pas déjà fait, envoyez une photo et le lieu.", driver)
            label = INCIDENT_LABELS.get(kind, "Incident signalé")
            self.notify_referents(tenant, f"🚨 {label} par {driver.full_name} ({veh}) : {text}")
            return
        self.reply(tenant, msg.chat_id, "Message bien reçu, je le transmets au référent.", driver)
        self.notify_referents(tenant, f"Message de {driver.full_name} ({veh}) : {text}")


def _claims_link(tenant, claim_id) -> str:
    url = config.public_url()
    return (f"{url.rstrip('/')}/espace/{tenant.slug}/sinistres/{claim_id}" if url
            else "l'espace client, rubrique Sinistres")


def _alerts_link(tenant) -> str:
    url = config.public_url()
    return f"{url.rstrip('/')}/espace/{tenant.slug}/alertes" if url else "l'espace client, rubrique Alertes"


def _plate_mismatch(vehicle, ex: Extraction) -> bool:
    return bool(vehicle and vehicle.plate and ex.plate_seen and not _plate_close(vehicle.plate, ex.plate_seen))



def _fill_text(vehicle, km, full: bool) -> str:
    """Confirmation au chauffeur : le plein complet sert de point de départ du calcul plein à plein."""
    at = f" à {num(float(km))} km" if km is not None else ""
    label = f" du {vehicle.label}" if vehicle else ""
    if km is None:
        return (f"Plein complet{label} noté. Envoyez la photo du tableau de bord (compteur visible) pour qu'il "
                "serve de départ au calcul de consommation.")
    return (f"Plein complet{label} enregistré{at} : point de départ du calcul de consommation au prochain "
            "plein complet.")


def _plate_close(plate: str, seen: str) -> bool:
    """Même plaque, à une lettre près : les chiffres doivent être identiques et à la même place,
    une seule lettre peut différer (lecture d'une plaque manuscrite sur un reçu)."""
    a, b = _norm(plate), _norm(seen)
    if a == b:
        return True
    if len(a) != len(b) or len(a) < 5:
        return False
    diff = [(x, y) for x, y in zip(a, b) if x != y]
    return len(diff) == 1 and diff[0][0].isalpha() and diff[0][1].isalpha()


def _fold(text: str) -> str:
    """Nom sans accents, en minuscules, pour une recherche tolérante."""
    return "".join(c for c in unicodedata.normalize("NFD", text.lower()) if unicodedata.category(c) != "Mn").strip()


def _norm(plate: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", plate.upper())


# Voyants du test des ampoules : contact mis, moteur à l'arrêt, ils s'allument ensemble quelques secondes.
BULB_CHECK_LIGHTS = ("moteur", "engine", "abs", "frein", "airbag", "batterie", "charge", "huile",
                     "pression", "prechauffage", "bougie", "esp", "direction")
# Voyants normaux véhicule à l'arrêt : frein à main serré, rappel d'entretien (clé), ceinture, portière.
# Le voyant « frein » seul n'en fait pas partie : il peut aussi dire niveau de liquide de frein bas.
AT_REST_LIGHTS = ("entretien", "cle", "service", "vidange", "ceinture", "porte", "portiere")


def _lights_to_confirm(ex: Extraction, rules, buttons: bool = True) -> bool:
    """Voyants à faire confirmer par le chauffeur (boutons) plutôt qu'à signaler tout de suite au référent.

    Seul un moteur vu en marche sur la photo (compte-tours au-dessus de 0 ou vitesse affichée) donne une alerte
    immédiate. Moteur à l'arrêt ou non lu, c'est le test des ampoules : photo de prise ou de remise des clés
    prise contact mis. Même moteur « en marche », plusieurs voyants du test allumés ensemble, ou seulement des
    voyants normaux à l'arrêt (frein à main, rappel d'entretien), font plutôt penser à une lecture du moteur
    erronée : le chauffeur confirme. S'il répond qu'un voyant reste allumé, le référent est prévenu.
    Sans boutons (le chauffeur devrait renvoyer une photo), un moteur non lu avec un ou deux voyants sérieux
    reste signalé tout de suite."""
    if ex.engine_running is False:
        return True
    if not buttons:   # pas de question possible : règle d'origine (moteur non lu et 6 voyants ou plus)
        return ex.engine_running is None and len(ex.warning_lights) >= rules.bulb_check_min_lights
    if ex.engine_running is None:
        return True
    words = [re.findall(r"[a-z]+", _fold(light)) for light in ex.warning_lights]
    def has(ws, keys):
        return any(w.startswith(k) for w in ws for k in keys)
    if sum(has(ws, BULB_CHECK_LIGHTS) for ws in words) >= rules.bulb_check_core_lights:
        return True
    return all(has(ws, AT_REST_LIGHTS) or _handbrake(ws) for ws in words)


def _handbrake(words: list[str]) -> bool:
    """Voyant du frein à main (ou de stationnement), pas un voyant de frein sans précision."""
    return any(w.startswith("frein") for w in words) and any(w in ("main", "stationnement", "parking")
                                                             for w in words)


def _as_time(value):
    try:
        return datetime.strptime(value, "%H:%M").time() if value else None
    except ValueError:
        return None


def _fuel_text(pct, capacity) -> str:
    if pct is None:
        return " (niveau de carburant non lu : cadrez bien la jauge E-F la prochaine fois)"
    liters = estimated_liters(pct, capacity)
    return f", carburant {pct:.0f} %" + (f" (environ {liters:.0f} L sur {float(capacity):g} L)" if liters is not None else "")


def _error_text(err: BaseException) -> str:
    """Cause d'un échec, courte, pour le journal d'audit (jamais de jeton : les erreurs Telegram n'ont pas l'URL)."""
    return f"{type(err).__name__}: {err}"[:300]
