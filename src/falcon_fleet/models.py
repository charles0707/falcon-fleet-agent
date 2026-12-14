from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from uuid import UUID

from .rules import Rules


@dataclass
class Tenant:
    id: UUID
    slug: str
    name: str
    settings: dict = field(default_factory=dict)
    timezone: str = "Africa/Abidjan"

    @property
    def tz(self):
        """Fuseau du client ; une valeur invalide retombe sur Abidjan au lieu de bloquer."""
        from zoneinfo import ZoneInfo
        try:
            return ZoneInfo(self.timezone)
        except Exception:
            return ZoneInfo("Africa/Abidjan")

    @property
    def rules(self) -> Rules:
        return Rules.from_settings(self.settings)

    @property
    def referent_chat_ids(self) -> list[int]:
        return [int(c) for c in self.settings.get("referent_telegram_chat_ids", [])]

    @property
    def direction_chat_ids(self) -> list[int]:
        return [int(c) for c in self.settings.get("direction_telegram_chat_ids", [])]


@dataclass
class Vehicle:
    id: UUID
    tenant_id: UUID
    label: str
    category: str = "VL"
    plate: str | None = None
    odometer_km: float | None = None
    fuel_reference_l_100km: float | None = None
    fuel_reference_l_h: float | None = None
    fuel_control: str = "km"
    fuel_type: str | None = None
    tank_capacity_l: float | None = None
    wialon_unit_id: int | None = None
    odometer_at: datetime | None = None
    odometer_source: str | None = None   # photo, wialon, gps (compteur en panne : kilométrage GPS)…
    model: str | None = None   # modèle saisi (sinon déduit du libellé, voir bilan_conso.vehicle_model)


@dataclass
class Driver:
    id: UUID
    tenant_id: UUID
    full_name: str
    vehicle_id: UUID | None = None
    telegram_user_id: int | None = None
    telegram_chat_id: int | None = None
    link_code: str | None = None
    active: bool = True


@dataclass
class Expense:
    category: str
    vehicle_id: UUID | None
    driver_id: UUID | None
    spent_on: date | None
    amount_fcfa: float | None
    liters: float | None = None
    odometer_km: float | None = None
    vendor: str | None = None
    receipt_file_key: str | None = None
    extraction_confidence: float | None = None
    status: str = "enregistre"
    source_message_id: UUID | None = None
    receipt_number: str | None = None
    receipt_time: time | None = None
    file_sha256: str | None = None
    anomalies: list[dict] = field(default_factory=list)
    full_tank: bool | None = None   # plein complet (True), appoint (False), non précisé (None)
    station_brand: str | None = None     # réseau de la station (TotalEnergies, Afriq'Oil…)
    station_place: str | None = None     # lieu écrit sur le reçu
    station_lat: float | None = None     # position du véhicule au moment du plein (Wialon)
    station_lon: float | None = None
    station_located: str | None = None   # recu (heure du reçu) | envoi (dernier arrêt avant l'envoi)


@dataclass
class VehicleDocument:
    id: UUID
    vehicle_id: UUID
    vehicle_label: str
    doc_type: str
    expires_on: date | None
    driver_chat_ids: list[int] = field(default_factory=list)


@dataclass
class MaintenancePlan:
    id: UUID
    vehicle_id: UUID
    vehicle_label: str
    category: str
    operation: str
    interval_km: int | None
    interval_months: int | None
    last_done_km: float | None
    last_done_on: date | None
    current_km: float | None


@dataclass
class Incident:
    kind: str
    vehicle_id: UUID | None
    driver_id: UUID | None
    occurred_at: datetime | None
    description: str


def estimated_liters(fuel_level_pct, tank_capacity_l) -> float | None:
    """Litres restants estimés d'après la jauge et la capacité du réservoir (arrondis au litre)."""
    if fuel_level_pct is None or not tank_capacity_l:
        return None
    return round(float(fuel_level_pct) * float(tank_capacity_l) / 100)
