"""Service éveillé aux heures de travail, sans outil extérieur.

L'offre gratuite de Render endort le service après 15 minutes sans visite. Au réveil, le premier message
Telegram attend le redémarrage et Telegram, qui ne patiente pas assez, réessaie plus tard en espaçant ses
tentatives : le chauffeur n'a pas de réponse avant plusieurs minutes. Le service s'appelle donc lui-même
par son adresse publique toutes les 10 minutes dans la plage KEEPALIVE_HOURS (heure d'Abidjan, par défaut
06:00-21:00 ; « 00:00-00:00 » = toute la journée ; « off » = jamais). En dehors de la plage, il dort : l'offre gratuite donne 750 heures par mois pour tout le compte
Render, et la plage par défaut en consomme environ 465.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, time
from zoneinfo import ZoneInfo

import httpx

log = logging.getLogger("falcon_fleet")
EVERY_S = 600          # 10 minutes : sous le délai de mise en veille de Render (15 minutes)
DEFAULT_WINDOW = "06:00-21:00"
TZ = ZoneInfo("Africa/Abidjan")


def window(raw: str | None) -> tuple[time, time] | None:
    """« 06:00-21:00 » → (6 h, 21 h) ; « off » ou valeur illisible → None (désactivé)."""
    raw = (raw or DEFAULT_WINDOW).strip().lower()
    if raw in ("off", "non", "0", ""):
        return None
    try:
        start, end = (time.fromisoformat(p.strip()) for p in raw.split("-"))
    except ValueError:
        log.warning("KEEPALIVE_HOURS illisible (%r) : service laissé en veille normale", raw)
        return None
    return start, end


def in_window(now: datetime, w: tuple[time, time]) -> bool:
    t = now.astimezone(TZ).time()
    start, end = w
    if start == end:   # « 00:00-00:00 » : toute la journée
        return True
    return start <= t < end if start <= end else (t >= start or t < end)


def start(public_url: str | None, raw_window: str | None = None) -> threading.Thread | None:
    w = window(raw_window if raw_window is not None else os.environ.get("KEEPALIVE_HOURS"))
    if not public_url or w is None:
        return None
    url = f"{public_url.rstrip('/')}/health"
    stop = threading.Event()

    def loop():
        with httpx.Client(timeout=30) as http:
            while not stop.wait(EVERY_S):
                if not in_window(datetime.now(TZ), w):
                    continue
                try:
                    http.get(url)
                except Exception as err:   # un appel raté ne doit jamais arrêter la boucle
                    log.warning("Maintien en éveil : %s injoignable (%s)", url, type(err).__name__)

    th = threading.Thread(target=loop, name="maintien-eveil", daemon=True)
    th.stop = stop
    th.start()
    log.info("Maintien en éveil actif de %s à %s (heure d'Abidjan)", w[0].strftime("%H:%M"), w[1].strftime("%H:%M"))
    return th
