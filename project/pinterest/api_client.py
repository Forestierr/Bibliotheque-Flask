"""
Client OAuth2 & REST pour l'API Pinterest v5 (Sandbox et Production).

Points clés :
- Gère l'authentification OAuth2 (scopes boards:read, pins:read, pins:write, user_accounts:read)
- Rafraîchit automatiquement l'access_token avant expiration grâce au refresh_token continu
- Publie les visuels via `media_source.source_type = "image_base64"` afin d'éviter tout blocage
  par Authelia ou les pare-feux lors du crawl d'image par Pinterest.
"""

from __future__ import annotations

import base64
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from .. import db
from ..models import PinterestConfig
from .crypto import decrypt_secret, encrypt_secret, get_encryption_secret

logger = logging.getLogger(__name__)

PINTEREST_OAUTH_AUTHORIZE_URL = "https://www.pinterest.com/oauth/"
PINTEREST_API_PROD = "https://api.pinterest.com/v5"
PINTEREST_API_SANDBOX = "https://api-sandbox.pinterest.com/v5"

OAUTH_SCOPES = "boards:read,pins:read,pins:write,user_accounts:read"


class PinterestAPIError(RuntimeError):
    """Erreur retournée par l'API Pinterest v5."""


def get_api_base(use_sandbox: bool) -> str:
    return PINTEREST_API_SANDBOX if use_sandbox else PINTEREST_API_PROD


def get_oauth_credentials() -> tuple[str, str]:
    client_id = (os.getenv("PINTEREST_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("PINTEREST_CLIENT_SECRET") or "").strip()
    if not client_id or not client_secret:
        raise PinterestAPIError(
            "PINTEREST_CLIENT_ID et PINTEREST_CLIENT_SECRET doivent être configurés dans .env."
        )
    return client_id, client_secret


def _basic_auth_header(client_id: str, client_secret: str) -> str:
    encoded = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode("ascii")
    return f"Basic {encoded}"


def build_oauth_authorize_url(redirect_uri: str, state: str) -> str:
    """Construit l'URL de consentement OAuth2 Pinterest."""
    client_id, _ = get_oauth_credentials()
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": OAUTH_SCOPES,
        "state": state,
    }
    return f"{PINTEREST_OAUTH_AUTHORIZE_URL}?{urlencode(params)}"


def exchange_code_for_tokens(
    code: str,
    redirect_uri: str,
    *,
    use_sandbox: bool = True,
    timeout: int = 20,
) -> dict[str, Any]:
    """Échange le code OAuth2 contre un access_token et un refresh_token continu."""
    client_id, client_secret = get_oauth_credentials()
    # Le endpoint /oauth/token est toujours sur api.pinterest.com/v5
    url = f"{PINTEREST_API_PROD}/oauth/token"
    try:
        resp = requests.post(
            url,
            headers={
                "Authorization": _basic_auth_header(client_id, client_secret),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "continuous_refresh": "true",
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise PinterestAPIError(f"Erreur réseau OAuth Pinterest : {exc}") from exc

    if resp.status_code >= 400:
        raise PinterestAPIError(
            f"Échec échange code OAuth Pinterest ({resp.status_code}) : {resp.text[:350]}"
        )
    return resp.json()


def refresh_access_token(
    refresh_token: str,
    *,
    timeout: int = 20,
) -> dict[str, Any]:
    """Rafraîchit l'access_token Pinterest via le refresh_token."""
    client_id, client_secret = get_oauth_credentials()
    url = f"{PINTEREST_API_PROD}/oauth/token"
    try:
        resp = requests.post(
            url,
            headers={
                "Authorization": _basic_auth_header(client_id, client_secret),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise PinterestAPIError(
            f"Erreur réseau refresh token Pinterest : {exc}"
        ) from exc

    if resp.status_code >= 400:
        raise PinterestAPIError(
            f"Échec refresh token Pinterest ({resp.status_code}) : {resp.text[:350]}"
        )
    return resp.json()


def store_oauth_tokens(
    config: PinterestConfig,
    token_payload: dict[str, Any],
    app_secret_key: str | None = None,
) -> None:
    """Chiffre et enregistre les tokens OAuth2 dans PinterestConfig."""
    secret = get_encryption_secret(app_secret_key)
    access_token = token_payload.get("access_token")
    if not access_token:
        raise PinterestAPIError("Réponse OAuth Pinterest sans access_token.")

    config.access_token_enc = encrypt_secret(access_token, secret)
    if token_payload.get("refresh_token"):
        config.refresh_token_enc = encrypt_secret(
            token_payload["refresh_token"], secret
        )

    expires_in = int(token_payload.get("expires_in") or 2592000)
    config.token_expires_at = datetime.now(UTC) + timedelta(seconds=expires_in)
    config.updated_at = datetime.now(UTC)


def get_valid_access_token(
    config: PinterestConfig,
    app_secret_key: str | None = None,
) -> str:
    """
    Retourne un access_token valide, en le rafraîchissant automatiquement
    s'il expire dans moins de 5 minutes.
    """
    if not config or not config.access_token_enc:
        raise PinterestAPIError(
            "Aucun compte Pinterest connecté. Connecte ton compte dans /admin/pinterest."
        )

    secret = get_encryption_secret(app_secret_key)
    now = datetime.now(UTC)
    expires_at = config.token_expires_at
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)

    needs_refresh = bool(
        expires_at is not None and expires_at <= now + timedelta(minutes=5)
    )
    if needs_refresh and config.refresh_token_enc:
        refresh_tok = decrypt_secret(config.refresh_token_enc, secret)
        if refresh_tok:
            new_tokens = refresh_access_token(refresh_tok)
            store_oauth_tokens(config, new_tokens, app_secret_key=app_secret_key)
            db.session.commit()

    token = decrypt_secret(config.access_token_enc, secret)
    if not token:
        raise PinterestAPIError("Impossible de déchiffrer l'access_token Pinterest.")
    return token


def get_user_account(
    config: PinterestConfig,
    app_secret_key: str | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Récupère les informations du compte Pinterest Business connecté."""
    token = get_valid_access_token(config, app_secret_key=app_secret_key)
    url = f"{get_api_base(config.use_sandbox)}/user_account"
    try:
        resp = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise PinterestAPIError(f"Erreur réseau /user_account : {exc}") from exc

    if resp.status_code >= 400:
        raise PinterestAPIError(
            f"Erreur Pinterest /user_account ({resp.status_code}) : {resp.text[:300]}"
        )
    return resp.json()


def list_boards(
    config: PinterestConfig,
    app_secret_key: str | None = None,
    timeout: int = 15,
) -> list[dict[str, Any]]:
    """Liste les tableaux (boards) du compte Pinterest connecté."""
    token = get_valid_access_token(config, app_secret_key=app_secret_key)
    url = f"{get_api_base(config.use_sandbox)}/boards"
    boards: list[dict[str, Any]] = []
    bookmark: str | None = None

    for _ in range(5):
        params: dict[str, Any] = {"page_size": 100}
        if bookmark:
            params["bookmark"] = bookmark
        try:
            resp = requests.get(
                url,
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise PinterestAPIError(f"Erreur réseau /boards : {exc}") from exc

        if resp.status_code >= 400:
            raise PinterestAPIError(
                f"Erreur Pinterest /boards ({resp.status_code}) : {resp.text[:300]}"
            )
        data = resp.json()
        for item in data.get("items") or []:
            boards.append(
                {
                    "id": str(item.get("id", "")),
                    "name": str(item.get("name", "")),
                    "privacy": str(item.get("privacy", "PUBLIC")),
                }
            )
        bookmark = data.get("bookmark")
        if not bookmark:
            break

    return boards


def create_pin(
    config: PinterestConfig,
    *,
    board_id: str,
    title: str,
    description: str,
    link: str,
    image_path: Path,
    alt_text: str | None = None,
    app_secret_key: str | None = None,
    timeout: int = 35,
) -> dict[str, Any]:
    """
    Publie une épingle sur Pinterest API v5 via `image_base64`.
    Retourne le dictionnaire JSON retourné par Pinterest (contenant notamment `id`).
    """
    if not board_id:
        raise PinterestAPIError(
            "Aucun tableau (board_id) sélectionné pour cette épingle."
        )
    if not image_path.exists():
        raise PinterestAPIError(f"Fichier image introuvable : {image_path.name}")

    token = get_valid_access_token(config, app_secret_key=app_secret_key)
    raw_bytes = image_path.read_bytes()
    ext = image_path.suffix.lower()
    content_type = "image/jpeg" if ext in (".jpg", ".jpeg") else "image/png"
    b64_data = base64.b64encode(raw_bytes).decode("ascii")

    payload: dict[str, Any] = {
        "board_id": str(board_id),
        "title": title[:100],
        "description": description[:500],
        "link": link,
        "media_source": {
            "source_type": "image_base64",
            "content_type": content_type,
            "data": b64_data,
        },
    }
    if alt_text:
        payload["alt_text"] = alt_text[:500]

    url = f"{get_api_base(config.use_sandbox)}/pins"
    try:
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise PinterestAPIError(f"Erreur réseau POST /pins : {exc}") from exc

    if resp.status_code >= 400:
        raise PinterestAPIError(
            f"Échec publication Pinterest ({resp.status_code}) : {resp.text[:400]}"
        )
    return resp.json()
