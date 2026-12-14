"""Instance PostgreSQL jetable partagée par les tests qui en ont besoin."""

from __future__ import annotations

import glob
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

import pytest

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrations"


def _pg_bin() -> str | None:
    if shutil.which("initdb"):
        return str(Path(shutil.which("initdb")).parent)
    found = sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"))
    return str(Path(found[-1]).parent) if found else None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def pg():
    bindir = _pg_bin()
    pytest.importorskip("psycopg")
    from falcon_fleet.migrate import apply_migrations
    if bindir is None:
        pytest.skip("PostgreSQL non installé")
    # Dossier hors de l'arborescence pytest (souvent en 0700) pour rester lisible par postgres.
    data = Path(tempfile.mkdtemp(prefix="falcon-pg-"))
    port = _free_port()
    prefix: list[str] = []
    if os.geteuid() == 0:  # initdb refuse root : on passe par le compte système postgres s'il existe
        try:
            import pwd
            pw = pwd.getpwnam("postgres")
        except KeyError:
            pytest.skip("initdb refuse de tourner en root et aucun compte postgres n'existe")
        os.chown(data, pw.pw_uid, pw.pw_gid)
        prefix = ["runuser", "-u", "postgres", "--"]
    subprocess.run(prefix + [f"{bindir}/initdb", "-D", str(data), "-U", "postgres", "-A", "trust"],
                   check=True, capture_output=True)
    subprocess.run(prefix + [f"{bindir}/pg_ctl", "-D", str(data), "-l", str(data / "log"), "-o",
                    f"-p {port} -k {data} -c listen_addresses=127.0.0.1", "-w", "start"],
                   check=True, capture_output=True)
    try:
        admin = f"postgresql://postgres@127.0.0.1:{port}/postgres"
        applied = apply_migrations(admin, app_password="secret-test", tenants=[("falcon", "Falcon")],
                                   directory=MIGRATIONS)
        assert applied == sorted(p.name for p in MIGRATIONS.glob("*.sql"))
        # Un second démarrage n'applique rien de nouveau.
        assert apply_migrations(admin, app_password="secret-test", directory=MIGRATIONS) == []
        yield admin, f"postgresql://falcon_app@127.0.0.1:{port}/postgres"
    finally:
        subprocess.run(prefix + [f"{bindir}/pg_ctl", "-D", str(data), "-m", "fast", "stop"], capture_output=True)
        shutil.rmtree(data, ignore_errors=True)




@pytest.fixture(autouse=True)
def _sans_geocodage(monkeypatch):
    """Aucun appel à OpenStreetMap pendant les tests : chaque test fournit son géocodeur."""
    monkeypatch.setenv("GEOCODE_URL", "off")
