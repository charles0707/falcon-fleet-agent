"""Chiffrement des jetons des clients, mots de passe des administrateurs et sessions signées.

La clé maîtresse SECRETS_KEY vient de l'environnement (générée par l'hébergeur), jamais de la
base : une copie de la base seule ne permet pas de lire les jetons.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time

from cryptography.fernet import Fernet, InvalidToken

SCRYPT = {"n": 2**14, "r": 8, "p": 1}


class VaultError(RuntimeError):
    pass


def _derive(master: str, label: str) -> bytes:
    return hashlib.sha256(f"{label}:{master}".encode()).digest()


class Vault:
    def __init__(self, master_key: str):
        if not master_key or len(master_key) < 16:
            raise VaultError("SECRETS_KEY absente ou trop courte (16 caractères au moins)")
        self._fernet = Fernet(base64.urlsafe_b64encode(_derive(master_key, "jetons")))
        self._session_key = _derive(master_key, "sessions")

    @classmethod
    def from_env(cls) -> "Vault | None":
        key = os.environ.get("SECRETS_KEY")
        return cls(key) if key else None

    # -- jetons des clients ------------------------------------------------------------------------

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode()).decode()

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode()).decode()
        except InvalidToken as err:
            raise VaultError("Jeton illisible : SECRETS_KEY a-t-elle changé ?") from err

    # -- sessions de l'espace admin ----------------------------------------------------------------

    def sign(self, payload: dict, ttl_s: int) -> str:
        body = base64.urlsafe_b64encode(json.dumps({**payload, "exp": int(time.time()) + ttl_s}).encode()).decode()
        mac = hmac.new(self._session_key, body.encode(), hashlib.sha256).hexdigest()
        return f"{body}.{mac}"

    def unsign(self, token: str | None) -> dict | None:
        if not token or "." not in token:
            return None
        body, mac = token.rsplit(".", 1)
        expected = hmac.new(self._session_key, body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(mac, expected):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(body.encode()))
        except ValueError:
            return None
        return data if data.get("exp", 0) > time.time() else None

    def csrf(self, session_token: str) -> str:
        return hmac.new(self._session_key, f"csrf:{session_token}".encode(), hashlib.sha256).hexdigest()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, salt, digest = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), **SCRYPT)
    return hmac.compare_digest(candidate.hex(), digest)
