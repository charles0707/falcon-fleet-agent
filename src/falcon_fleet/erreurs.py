"""Dernières erreurs du service, gardées en mémoire : visibles dans /admin/erreurs même quand la base
refuse d'écrire (base pleine, par exemple) et sans accès aux journaux de l'hébergeur."""

from __future__ import annotations

import threading
import traceback
from collections import deque
from datetime import datetime, timezone

_LOCK = threading.Lock()
_RECENT: deque = deque(maxlen=50)


def record(where: str, err: BaseException) -> None:
    """Note une erreur (lieu, type, message, fin de la pile d'appels). Ne lève jamais."""
    try:
        tail = traceback.format_exception(type(err), err, err.__traceback__)
        frames = [line.strip() for line in "".join(tail).splitlines() if line.strip().startswith("File ")][-4:]
        with _LOCK:
            _RECENT.appendleft({"at": datetime.now(timezone.utc), "where": where,
                                "error": f"{type(err).__name__}: {err}"[:500], "trace": frames})
    except Exception:
        pass


def recent() -> list[dict]:
    with _LOCK:
        return list(_RECENT)
