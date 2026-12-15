"""Règles métier d'un client.

Les valeurs par défaut sont celles proposées au cadrage (tâche T08). Chaque client peut les
surcharger dans tenants.settings["rules"] sans modifier le code.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from datetime import time


@dataclass(frozen=True)
class Rules:
    # Paliers d'alerte documentaire, en jours avant l'échéance (puis alerte quotidienne après).
    document_alert_days: tuple[int, ...] = (30, 15, 7)
    # À partir de ce palier, l'alerte part aussi au chauffeur et à la Direction.
    document_escalation_days: int = 7

    oil_change_km_light: int = 10_000
    oil_change_km_heavy: int = 15_000
    oil_change_months: int = 6
    maintenance_alert_km: int = 1_000
    maintenance_alert_days: int = 30
    maintenance_reminder_every_workdays: int = 2

    # Écart toléré entre la consommation constatée et la référence du véhicule.
    fuel_gap_ratio: float = 0.15
    # Contrôles des reçus de carburant (controls.py).
    fuel_price_tolerance_ratio: float = 0.03
    tank_tolerance_ratio: float = 0.05
    receipt_window_minutes: int = 45
    sensor_gap_min_l: float = 5.0
    sensor_gap_ratio: float = 0.15
    # Relevés du tableau de bord (releves.py).
    gps_km_tolerance: float = 15.0          # km d'écart tolérés entre compteur photographié et GPS
    gps_km_ratio: float = 0.10
    gps_check_max_days: int = 7             # relevé précédent pris en compte pour la comparaison GPS
    dashboard_clock_tolerance_minutes: int = 30
    fill_photo_window_hours: int = 3        # photo « avant » et « après » le plein
    late_photo_max_hours: int = 12          # photo du tableau de bord envoyée après coup, datée par le GPS
    gauge_gap_min_l: float = 10.0
    gauge_gap_ratio: float = 0.25
    gauge_consumption_min_km: float = 100.0
    gauge_consumption_gap_ratio: float = 0.40
    gauge_sensor_gap_pct: float = 20.0
    low_fuel_pct: float = 15.0
    fill_detect_pct: float = 25.0           # hausse de la jauge entre deux photos = plein, reçu attendu
    full_tank_pct: float = 90.0             # jauge après le plein à partir de laquelle le réservoir est plein
    # Options anti-fraude carburant, activées client par client (désactivées par défaut) :
    # - reçu de carburant compté seulement avec les photos de la jauge avant et après le plein ;
    # - bilan mensuel de la consommation de chaque véhicule, comparée à sa référence et à la moyenne
    #   des véhicules du même modèle (écart au-delà de fuel_gap_ratio, resp. model_gap_ratio).
    fuel_gauge_photos_required: bool = False
    monthly_consumption_review: bool = False
    daily_fuel_recap: bool = True           # récapitulatif des pleins de la veille aux référents, le matin
    model_gap_ratio: float = 0.20
    # Montants proposés en boutons quand le référent donne une avance depuis Telegram (FCFA).
    advance_amounts_fcfa: tuple[int, ...] = (10_000, 20_000, 30_000, 50_000)
    # Contact mis, moteur à l'arrêt, presque tous les voyants s'allument (test des ampoules) : au-delà de ce
    # nombre de voyants, sans compte-tours lisible, on ne les traite pas comme une panne.
    bulb_check_min_lights: int = 6
    # Voyants du test des ampoules (moteur, ABS, frein, airbag, batterie, huile...) allumés ensemble à partir de
    # ce nombre : même si le moteur paraît tourner, le chauffeur confirme d'un appui avant toute alerte.
    bulb_check_core_lights: int = 3
    # Compteur kilométrique Wialon recalé sur le relevé photographié (relevé retenu seulement) : sous
    # min_gap rien à faire, au-delà de validation_km le référent valide dans l'espace client.
    wialon_odometer_sync: bool = True
    wialon_odometer_min_gap_km: float = 2.0
    wialon_odometer_validation_km: float = 500.0
    # Changement de véhicule : un compteur qui recule ou avance de plus que ce qu'un véhicule roule depuis
    # son dernier relevé (vehicle_max_km_per_day par jour, au moins vehicle_change_min_jump_km) n'est pas
    # celui du véhicule affecté ; le bot cherche alors dans le parc le véhicule dont le compteur correspond.
    vehicle_change_check: bool = True
    vehicle_max_km_per_day: float = 800.0
    vehicle_change_min_jump_km: float = 1500.0
    vehicle_change_unknown_days: float = 30.0
    vehicle_change_wialon_km: float = 300.0
    vehicle_change_answer_hours: float = 24.0
    # Compteur en panne : frozen_odometer_readings photos au même kilométrage (à 1 km près) sur
    # frozen_odometer_days jours, alors que le GPS compte au moins frozen_odometer_min_gps_km depuis la première
    # (sans GPS : un plein de carburant entre-temps et au moins un jour d'écart).
    frozen_odometer_readings: int = 3
    frozen_odometer_days: float = 30.0
    frozen_odometer_min_gps_km: float = 30.0
    # Bilan de consommation par km et par heure moteur, le lundi, sur les N derniers jours.
    consumption_window_days: int = 14
    consumption_min_l: float = 20.0
    # Avances de carburant : justification attendue sous N jours, puis relance tous les M jours.
    advance_justify_days: int = 7
    advance_reminder_every_days: int = 3

    # Taux d'utilisation : un jour compte comme roulé au-delà de utilization_min_km (kilométrage Wialon) ;
    # jours ouvrés du client (0 = lundi … 6 = dimanche).
    utilization_min_km: float = 5.0
    utilization_workdays: tuple[int, ...] = (0, 1, 2, 3, 4, 5)
    # Véhicule resté stationné ce nombre de jours ouvrés de suite : le référent confirme s'il est au garage
    # (0 : pas de question).
    garage_idle_workdays: int = 2

    missing_receipt_driver_hours: int = 24
    missing_receipt_referent_hours: int = 72

    max_driver_messages_per_day: int = 3
    driver_contact_start: time = time(7, 0)
    driver_contact_end: time = time(19, 0)

    # En dessous de ce niveau de confiance, l'agent pose une question au lieu d'enregistrer.
    min_extraction_confidence: float = 0.90

    extra: dict = field(default_factory=dict)

    @classmethod
    def from_settings(cls, settings: dict | None) -> "Rules":
        """Construit les règles d'un client à partir de tenants.settings["rules"]."""
        overrides = dict((settings or {}).get("rules", {}))
        known = {f.name for f in fields(cls)} - {"extra"}
        values: dict = {}
        for key, raw in overrides.items():
            if key not in known:
                continue
            if key == "document_alert_days":
                raw = tuple(sorted({int(d) for d in raw}, reverse=True))
            elif key == "utilization_workdays":
                try:
                    raw = tuple(sorted({int(d) for d in raw if 0 <= int(d) <= 6})) or cls.utilization_workdays
                except (TypeError, ValueError):
                    continue
            elif key == "advance_amounts_fcfa":
                try:
                    raw = tuple(sorted({int(a) for a in raw if int(a) > 0}))[:8] or cls.advance_amounts_fcfa
                except (TypeError, ValueError):
                    continue
            elif key in ("driver_contact_start", "driver_contact_end") and isinstance(raw, str):
                raw = time.fromisoformat(raw)
            elif isinstance(getattr(cls, key, None), (int, float)) and not isinstance(getattr(cls, key), bool):
                # Une valeur saisie en texte (« 0.05 ») est convertie ; une valeur invalide est ignorée
                # plutôt que de bloquer le traitement des reçus.
                try:
                    raw = type(getattr(cls, key))(float(raw))
                except (TypeError, ValueError):
                    continue
            values[key] = raw
        unknown = {k: v for k, v in overrides.items() if k not in known}
        return replace(cls(), **values, extra=unknown)

    def oil_change_km(self, category: str) -> int:
        return self.oil_change_km_heavy if category == "PL" else self.oil_change_km_light
