"""
Chiffrement authentifié (Encrypt-then-MAC) basé uniquement sur la bibliothèque standard Python.
Utilisé pour protéger au repos les tokens OAuth2 Pinterest (access_token & refresh_token)
stockés dans SQLite.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets


def _derive_keys(secret: str) -> tuple[bytes, bytes]:
    """Dérive une clé de chiffrement (32 octets) et une clé MAC (32 octets) depuis le secret."""
    if not secret:
        raise ValueError("Une clé secrète est requise pour chiffrer les tokens.")
    master = hashlib.pbkdf2_hmac(
        "sha256",
        secret.encode("utf-8"),
        b"livresenclasse-pinterest-oauth-v1",
        100_000,
        dklen=64,
    )
    return master[:32], master[32:]


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    """Génère un flux pseudo-aléatoire déterministe en mode compteur SHA-256."""
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(8, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def get_encryption_secret(app_secret_key: str | None = None) -> str:
    """Retourne la clé de chiffrement dédiée ou la SECRET_KEY Flask."""
    return (
        os.getenv("PINTEREST_TOKEN_ENCRYPTION_KEY")
        or app_secret_key
        or os.getenv("SECRET_KEY")
        or "dev-secret-key"
    )


def encrypt_secret(plaintext: str | None, secret: str) -> str | None:
    """Chiffre une chaîne sensible et retourne un jeton encodé Base64 URL-safe."""
    if not plaintext:
        return None
    enc_key, mac_key = _derive_keys(secret)
    nonce = secrets.token_bytes(16)
    data = plaintext.encode("utf-8")
    stream = _keystream(enc_key, nonce, len(data))
    ciphertext = bytes(a ^ b for a, b in zip(data, stream, strict=True))
    tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    payload = b"v1" + nonce + tag + ciphertext
    return base64.urlsafe_b64encode(payload).decode("ascii")


def decrypt_secret(token: str | None, secret: str) -> str | None:
    """Déchiffre un jeton et vérifie son intégrité HMAC."""
    if not token:
        return None
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
    except Exception as exc:
        raise ValueError("Jeton chiffré invalide (Base64).") from exc

    if len(raw) < 2 + 16 + 32 or raw[:2] != b"v1":
        raise ValueError("Format de jeton chiffré non reconnu.")

    nonce = raw[2:18]
    tag = raw[18:50]
    ciphertext = raw[50:]

    enc_key, mac_key = _derive_keys(secret)
    expected_tag = hmac.new(
        mac_key, b"v1" + nonce + ciphertext, hashlib.sha256
    ).digest()
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Échec de vérification d'intégrité du token Pinterest.")

    stream = _keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream, strict=True))
    return plaintext.decode("utf-8")
