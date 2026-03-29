"""
Cifrado AES-256-GCM con derivación de clave PBKDF2-SHA256.

Flujo
-----
1. La clave AES se deriva de RAW_SECRET usando PBKDF2 (100 000 iteraciones).
2. Cada payload cifrado = base64( IV[12 bytes] + ciphertext + GCM tag[16 bytes] ).
3. El header HTTP X-Client-Secret = hex(SHA-256(RAW_SECRET)).
   El servidor valida ese hash antes de procesar cualquier solicitud.
"""

import base64
import hashlib
import hmac
import json
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

_RAW_SECRET = "1003.Pazw"
_SALT = b"videy-cliente-v1-salt"


def _derive_key() -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_SALT,
        iterations=100_000,
    )
    return kdf.derive(_RAW_SECRET.encode())


_AES_KEY: bytes = _derive_key()

# Valor que debe enviar el cliente en el header X-Client-Secret
CLIENT_SECRET_HASH: str = hashlib.sha256(_RAW_SECRET.encode()).hexdigest()


def verify_header(value: str | None) -> bool:
    """Valida el header X-Client-Secret de forma segura (timing-safe)."""
    if not value:
        return False
    return hmac.compare_digest(value, CLIENT_SECRET_HASH)


def encrypt_json(data: dict | list) -> str:
    """
    Cifra un objeto Python a JSON → AES-256-GCM.
    Retorna base64(IV + ciphertext_con_tag).
    """
    plaintext = json.dumps(data, ensure_ascii=False).encode("utf-8")
    aesgcm = AESGCM(_AES_KEY)
    iv = os.urandom(12)
    ciphertext = aesgcm.encrypt(iv, plaintext, None)
    return base64.b64encode(iv + ciphertext).decode("ascii")


def decrypt_json(token: str) -> dict | list:
    """
    Descifra base64(IV + ciphertext_con_tag) → objeto Python.
    Lanza InvalidTag si el payload fue alterado.
    """
    raw = base64.b64decode(token)
    iv, ciphertext = raw[:12], raw[12:]
    aesgcm = AESGCM(_AES_KEY)
    plaintext = aesgcm.decrypt(iv, ciphertext, None)
    return json.loads(plaintext.decode("utf-8"))
