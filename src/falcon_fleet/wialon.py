"""Lecture seule des données Wialon (position, vitesse, niveau de carburant, contact, compteur).

Utilise l'API distante Wialon Hosting avec un jeton en lecture seule propre à chaque client
(variable WIALON_TOKEN__<SLUG>). Rien n'est jamais écrit dans Wialon.

Les capteurs sont repérés par leur type tel que configuré dans Wialon : « fuel level »,
« engine operation », « mileage ». Un capteur absent ou muet donne des valeurs None, et les
contrôles correspondants sont simplement sautés.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol

import httpx

from .controls import Sample

log = logging.getLogger("falcon_fleet")

DEFAULT_HOST = "https://hst-api.wialon.com"


class Telemetry(Protocol):
    def group_units(self, group_name: str) -> list[tuple[int, str]]:
        """Unités (identifiant, nom) d'un groupe Wialon désigné par son nom exact."""
        ...

    def samples(self, unit_id: int, start: datetime, end: datetime) -> list[Sample]: ...


class WialonError(RuntimeError):
    pass


@dataclass(frozen=True)
class Position:
    """Dernière position connue d'une unité."""
    lat: float
    lon: float
    speed_kmh: float
    course: int
    at: datetime


class WialonClient:
    def __init__(self, token: str, host: str = DEFAULT_HOST, http: httpx.Client | None = None):
        self._token = token
        self._url = host.rstrip("/") + "/wialon/ajax.html"
        self._http = http or httpx.Client(timeout=30)
        self._sid: str | None = None
        self._sensors: dict[int, dict[str, int]] = {}

    def _call(self, svc: str, params: dict, *, login: bool = False) -> dict | list:
        data = {"svc": svc, "params": json.dumps(params)}
        if not login:
            data["sid"] = self._session()
        r = self._http.post(self._url, data=data)
        r.raise_for_status()
        body = r.json()
        if isinstance(body, dict) and "error" in body and body["error"]:
            if body["error"] == 1 and not login:  # session expirée : une seule reconnexion
                self._sid = None
                data["sid"] = self._session()
                body = self._http.post(self._url, data=data).json()
                if not (isinstance(body, dict) and body.get("error")):
                    return body
            raise WialonError(f"Wialon {svc} : erreur {body['error']}")
        return body

    def _session(self) -> str:
        if self._sid is None:
            self._sid = self._call("token/login", {"token": self._token}, login=True)["eid"]
        return self._sid

    def _sensor_ids(self, unit_id: int) -> dict[str, list[int]]:
        """Identifiants des capteurs utiles de l'unité, par type, dans l'ordre de Wialon."""
        if unit_id not in self._sensors:
            item = self._call("core/search_item", {"id": unit_id, "flags": 0x1 | 0x1000})["item"]
            by_type: dict[str, list[int]] = {}
            for sid, s in sorted((item.get("sens") or {}).items(), key=lambda kv: int(kv[0])):
                by_type.setdefault(s.get("t", ""), []).append(int(sid))
            self._sensors[unit_id] = by_type
        return self._sensors[unit_id]

    def group_units(self, group_name: str) -> list[tuple[int, str]]:
        """Unités (identifiant, nom) d'un groupe Wialon désigné par son nom exact."""
        found = self._call("core/search_items", {
            "spec": {"itemsType": "avl_unit_group", "propName": "sys_name", "propValueMask": group_name,
                     "sortType": "sys_name"},
            "force": 1, "flags": 0x1, "from": 0, "to": 0})
        groups = found.get("items") or []
        if not groups:
            raise WialonError(f"Aucun groupe Wialon nommé « {group_name} »")
        if len(groups) > 1:
            raise WialonError(f"Plusieurs groupes Wialon correspondent à « {group_name} »")
        units = []
        for uid in groups[0].get("u") or []:
            item = self._call("core/search_item", {"id": uid, "flags": 0x1}).get("item") or {}
            units.append((int(uid), item.get("nm") or str(uid)))
        return units

    def positions(self, unit_ids: list[int]) -> dict[int, Position]:
        """Dernière position de chaque unité demandée (un seul appel groupé). Une unité inconnue,
        inaccessible ou sans position est simplement absente du résultat."""
        ids = [int(u) for u in unit_ids]
        if not ids:
            return {}
        answers = self._call("core/batch", {"params": [
            {"svc": "core/search_item", "params": {"id": uid, "flags": 0x1 | 0x400}} for uid in ids],
            "flags": 0})
        out = {}
        for uid, a in zip(ids, answers if isinstance(answers, list) else []):
            pos = (a.get("item") or {}).get("pos") if isinstance(a, dict) else None
            if not pos or pos.get("y") is None or pos.get("x") is None or not pos.get("t"):
                continue
            out[uid] = Position(lat=float(pos["y"]), lon=float(pos["x"]), speed_kmh=float(pos.get("s") or 0),
                                course=int(pos.get("c") or 0), at=datetime.fromtimestamp(pos["t"], tz=timezone.utc))
        return out

    def samples(self, unit_id: int, start: datetime, end: datetime) -> list[Sample]:
        loaded = self._call("messages/load_interval", {
            "itemId": unit_id, "timeFrom": int(start.timestamp()), "timeTo": int(end.timestamp()),
            "flags": 0, "flagsMask": 0xFF00, "loadCount": 0xFFFFFFFF})
        messages = loaded.get("messages") or []
        if not messages:
            return []
        sensors = self._sensor_ids(unit_id)
        values: list[dict] = []
        if any(sensors.get(t) for t in ("fuel level", "engine operation", "mileage")):
            values = self._call("unit/calc_sensors", {"source": "", "indexFrom": 0,
                                                      "indexTo": len(messages) - 1,
                                                      "unitId": unit_id, "sensorId": 0}) or []
        out = []
        for i, m in enumerate(messages):
            pos = m.get("pos") or {}
            v = values[i] if i < len(values) and isinstance(values[i], dict) else {}
            out.append(Sample(
                at=datetime.fromtimestamp(m["t"], tz=timezone.utc),
                lat=pos.get("y"), lon=pos.get("x"), speed_kmh=pos.get("s"),
                fuel_l=_first(v, sensors.get("fuel level")),
                engine_on=_bool(_first(v, sensors.get("engine operation"))),
                mileage_km=_first(v, sensors.get("mileage")),
            ))
        return out


def _first(values: dict, ids: list[int] | None) -> float | None:
    """Valeur du premier capteur de ce type qui en donne une (Wialon renvoie -348201.3876 pour
    « pas de valeur »)."""
    for sid in ids or []:
        x = values.get(str(sid))
        if isinstance(x, (int, float)) and x > -348000:
            return float(x)
    return None


def _bool(x: float | None) -> bool | None:
    return None if x is None else x > 0
