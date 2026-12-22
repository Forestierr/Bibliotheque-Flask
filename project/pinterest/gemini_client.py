"""
Client REST Gemini pour la génération de contenus Pinterest multilingues (FR / EN / DE)
et d'illustrations de fond sans texte (mode IA Hybride).

Utilise directement `requests` contre l'API officielle Google Gemini (aucune dépendance SDK lourde).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import time
from typing import Any

import requests

logger = logging.getLogger(__name__)

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_TEXT_MODEL = "gemini-3.5-flash-lite"
FALLBACK_TEXT_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
    "gemini-flash-latest",
)
DEFAULT_IMAGE_MODEL = "gemini-3.1-flash-image"

TRANSIENT_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
FALLBACK_HTTP_STATUSES = frozenset({404, 429, 500, 502, 503, 504})

SUPPORTED_LANGS = ("fr", "en", "de")


class GeminiError(RuntimeError):
    """Erreur levée lors d'un appel à l'API Gemini."""

    def __init__(self, message: str, *, is_transient: bool = False):
        super().__init__(message)
        self.is_transient = is_transient


def _get_api_key(api_key: str | None = None) -> str:
    key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        raise GeminiError(
            "GEMINI_API_KEY n'est pas configurée dans l'environnement (.env)."
        )
    return key


def _get_text_model(model: str | None = None) -> str:
    return (model or os.getenv("GEMINI_TEXT_MODEL") or DEFAULT_TEXT_MODEL).strip()


def _get_image_model(model: str | None = None) -> str:
    return (model or os.getenv("GEMINI_IMAGE_MODEL") or DEFAULT_IMAGE_MODEL).strip()


def _extract_candidate_text(data: dict[str, Any]) -> str:
    """Extrait le texte final de la réponse Gemini en ignorant d'éventuelles parties `thought`."""
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError) as exc:
        raise GeminiError(f"Structure de réponse Gemini inattendue : {data}") from exc

    non_thought = [
        p["text"]
        for p in parts
        if isinstance(p, dict) and p.get("text") and not p.get("thought")
    ]
    if non_thought:
        return "\n".join(non_thought)

    fallback = [p["text"] for p in parts if isinstance(p, dict) and p.get("text")]
    if fallback:
        return "\n".join(fallback)

    raise GeminiError("Réponse Gemini sans contenu texte exploitable.")


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Extrait proprement un objet JSON même si le modèle entoure la sortie de balises Markdown."""
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            raise GeminiError("Réponse Gemini illisible (JSON introuvable).")
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise GeminiError(f"JSON Gemini invalide : {exc}") from exc
    if not isinstance(parsed, dict):
        raise GeminiError("La réponse JSON Gemini n'est pas un objet.")
    return parsed


def _normalize_lang_entry(
    entry: dict[str, Any], lang: str, fallback_topic: str
) -> dict[str, Any]:
    """Garantit le respect strict des limites Pinterest et la structure attendue."""
    title = str(entry.get("title") or fallback_topic).strip()[:100]
    description = str(entry.get("description") or "").strip()[:500]
    alt_text = str(entry.get("alt_text") or title).strip()[:500]
    overlay_badge = str(entry.get("overlay_badge") or "LIVRES EN CLASSE").strip()[:50]
    overlay_headline = str(entry.get("overlay_headline") or title).strip()[:110]
    overlay_subheadline = str(entry.get("overlay_subheadline") or "").strip()[:170]
    raw_bullets = entry.get("overlay_bullets") or []
    if not isinstance(raw_bullets, list):
        raw_bullets = []
    bullets = [str(b).strip()[:90] for b in raw_bullets if str(b).strip()][:3]

    if not description:
        defaults = {
            "fr": "Découvrez nos outils gratuits pour organiser votre bibliothèque de classe sur livresenclasse.com.",
            "en": "Discover free classroom library tools and printables for primary teachers on livresenclasse.com.",
            "de": "Entdecken Sie kostenlose Tools und Druckvorlagen für Ihre Klassenbibliothek auf livresenclasse.com.",
        }
        description = defaults.get(lang, defaults["fr"])

    return {
        "title": title,
        "description": description,
        "alt_text": alt_text,
        "overlay_badge": overlay_badge,
        "overlay_headline": overlay_headline,
        "overlay_subheadline": overlay_subheadline,
        "overlay_bullets": bullets,
    }


def generate_multilingual_pin_copy(
    topic: str,
    pillar: str,
    target_path: str,
    visual_mode: str = "template",
    *,
    api_key: str | None = None,
    model: str | None = None,
    timeout: int = 90,
) -> dict[str, Any]:
    """
    Génère en un seul appel Gemini les contenus Pinterest adaptés culturellement
    en français (fr), anglais (en) et allemand (de), ainsi qu'un prompt d'illustration
    sans texte (en anglais) pour le mode IA Hybride.

    Retourne un dictionnaire :
    {
        "fr": {...},
        "en": {...},
        "de": {...},
        "image_prompt": "..."
    }
    """
    key = _get_api_key(api_key)
    model_name = _get_text_model(model)

    system_instruction = (
        "Tu es un expert en marketing Pinterest et en pédagogie d'école primaire/maternelle "
        "pour la plateforme 'Livres en Classe' (livresenclasse.com), un logiciel gratuit "
        "et des ressources imprimables permettant aux enseignants de gérer leur bibliothèque de classe "
        "(scan ISBN au smartphone, suivi des emprunts, fiches/passeports/diplômes de lecture). "
        "Tu produis uniquement du JSON valide, sans commentaire hors JSON. "
        "Ne fais JAMAIS de traduction littérale mot à mot : adapte culturellement le vocabulaire scolaire "
        "(FR : primaire/maternelle/cycle 2-3/HarmoS ; EN : elementary/primary classroom K-5 ; "
        "DE : Grundschule/Volksschule/Klassenbibliothek Klasse 1-4)."
    )

    user_prompt = f"""
Crée une campagne Pinterest complète en 3 langues (fr, en, de) sur ce sujet :
- Sujet : {topic}
- Pilier éditorial : {pillar}
- Page cible du site : {target_path}
- Mode visuel prévu : {visual_mode}

Contraintes strictes par langue (`fr`, `en`, `de`) :
- `title` : accrocheur, riche en mots-clés recherchés sur Pinterest, MAX 95 caractères.
- `description` : naturelle, utile pour un enseignant, incluant des mots-clés SEO Pinterest et un appel à l'action doux, entre 220 et 460 caractères (MAX 500, pas de spam de hashtags, 2 à 4 hashtags pertinents maximum à la fin).
- `alt_text` : description accessible claire de l'épingle (MAX 220 caractères).
- `overlay_badge` : courte étiquette en majuscules sur l'image (ex: "RESSOURCE GRATUITE", "FREE PRINTABLE", "KOSTENLOSE VORLAGE"), MAX 28 caractères.
- `overlay_headline` : grand titre court et percutant pour le visuel Pinterest (4 à 8 mots, MAX 65 caractères).
- `overlay_subheadline` : sous-titre complémentaire clair (1 phrase courte, MAX 110 caractères).
- `overlay_bullets` : tableau de EXACTEMENT 3 points clés très courts (MAX 55 caractères chacun), utiles et concrets pour un enseignant.

Et au niveau racine :
- `image_prompt` : prompt en anglais très soigné pour générer une illustration éditoriale chaleureuse en format vertical 2:3 (style illustration éditoriale moderne / papeterie scolaire chaleureuse, lumière douce, tons crème, bleu nuit, ambre, terracotta). IMPORTANT : préciser explicitement "no text, no letters, no numbers, no watermark, no typography, clean composition with calm visual space".

Format JSON exact attendu :
{{
  "image_prompt": "...",
  "fr": {{
    "title": "...",
    "description": "...",
    "alt_text": "...",
    "overlay_badge": "...",
    "overlay_headline": "...",
    "overlay_subheadline": "...",
    "overlay_bullets": ["...", "...", "..."]
  }},
  "en": {{ ... }},
  "de": {{ ... }}
}}
""".strip()

    payload = {
        "system_instruction": {"parts": [{"text": system_instruction}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "temperature": 0.75,
            "responseMimeType": "application/json",
        },
    }

    data = _post_text_generate_content(
        payload=payload,
        primary_model=model_name,
        api_key=key,
        timeout=timeout,
    )
    raw_text = _extract_candidate_text(data)

    parsed = _extract_json_object(raw_text)
    result: dict[str, Any] = {
        "image_prompt": str(
            parsed.get("image_prompt")
            or (
                "Warm modern editorial illustration of a cozy primary school classroom "
                "reading corner with colorful children's books in wooden crates, soft sunlit "
                "windows, pastel warm palette, minimalist Scandinavian style, no text, "
                "no letters, no words, no watermark"
            )
        ).strip()
    }
    for lang in SUPPORTED_LANGS:
        lang_data = parsed.get(lang)
        if not isinstance(lang_data, dict):
            raise GeminiError(f"Langue '{lang}' manquante dans la réponse Gemini.")
        result[lang] = _normalize_lang_entry(lang_data, lang, topic)
    return result


def _build_payload_for_model(
    base_payload: dict[str, Any],
    model_name: str,
    *,
    include_thinking_config: bool = True,
) -> tuple[dict[str, Any], bool]:
    """
    Adapte `generationConfig.thinkingConfig` selon la génération du modèle afin
    de limiter la latence (et éviter les timeouts sur une tâche JSON marketing)
    sans provoquer d'erreur 400 de paramètre incompatible.

    Retourne `(payload_adapté, thinking_config_injecté)`.
    """
    payload = dict(base_payload)
    gen_cfg = dict(base_payload.get("generationConfig") or {})
    payload["generationConfig"] = gen_cfg

    if not include_thinking_config or "thinkingConfig" in gen_cfg:
        return payload, False

    lower = model_name.lower()
    if lower.startswith(("gemini-3.", "gemini-4")):
        gen_cfg["thinkingConfig"] = {"thinkingLevel": "LOW"}
        return payload, True
    if lower.startswith("gemini-2.5-"):
        gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        return payload, True

    # Alias dynamiques (ex: gemini-flash-latest, gemini-flash-lite-latest) :
    # ne pas injecter de paramètre spécifique à une génération pour éviter un HTTP 400.
    return payload, False


def _compact_error_detail(text: str, limit: int = 180) -> str:
    """Nettoie un extrait de réponse HTTP Gemini pour un résumé lisible sur une ligne."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    return cleaned[:limit]


def _post_text_generate_content(
    *,
    payload: dict[str, Any],
    primary_model: str,
    api_key: str,
    timeout: int = 90,
    retry_backoff_seconds: float = 4.0,
) -> dict[str, Any]:
    """
    Appelle `:generateContent` avec tolérance aux pannes transitoires :
    - Adapte `thinkingConfig` par génération de modèle pour réduire la latence.
    - En cas de 404/429/500/502/503/504 ou timeout, bascule sur les modèles de secours.
    - Effectue une 2e passe avec backoff sur les modèles ayant répondu par erreur
      serveur transitoire (500/502/503/504) pour absorber les pics de charge brefs.
    - Conserve le détail complet de chaque modèle tenté dans l'erreur finale.
    """
    candidates = [primary_model]
    for fb in FALLBACK_TEXT_MODELS:
        if fb not in candidates:
            candidates.append(fb)

    attempt_errors: list[str] = []
    retryable_models: list[str] = []
    had_transient_failure = False

    def _call_model(
        candidate_model: str, *, include_thinking: bool = True
    ) -> tuple[dict[str, Any] | None, str | None, int | None, bool]:
        """
        Retourne `(json_data, error_summary, status_code, is_transient)`.
        """
        url = f"{GEMINI_API_BASE}/models/{candidate_model}:generateContent"
        req_payload, injected_thinking = _build_payload_for_model(
            payload, candidate_model, include_thinking_config=include_thinking
        )
        try:
            resp = requests.post(
                url,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": api_key,
                },
                json=req_payload,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            return None, f"{candidate_model} (réseau/timeout : {exc})", None, True

        if resp.status_code < 400:
            if candidate_model != primary_model:
                logger.info(
                    "Gemini: bascule réussie de %s vers %s.",
                    primary_model,
                    candidate_model,
                )
            return resp.json(), None, resp.status_code, False

        # Sécurité : si `thinkingConfig` est rejeté en 400 par un modèle, réessayer sans.
        if resp.status_code == 400 and injected_thinking:
            logger.warning(
                "Gemini %s a rejeté thinkingConfig (HTTP 400), nouvelle tentative sans thinkingConfig.",
                candidate_model,
            )
            return _call_model(candidate_model, include_thinking=False)

        detail = _compact_error_detail(resp.text)
        err_msg = f"{candidate_model} (HTTP {resp.status_code} : {detail})"
        is_transient = resp.status_code in TRANSIENT_HTTP_STATUSES
        return None, err_msg, resp.status_code, is_transient

    # Passe 1 : parcours des modèles candidats
    for idx, candidate_model in enumerate(candidates):
        data, err_msg, status_code, is_transient = _call_model(candidate_model)
        if data is not None:
            return data

        assert err_msg is not None
        attempt_errors.append(err_msg)
        if is_transient:
            had_transient_failure = True
            if status_code in (500, 502, 503, 504):
                retryable_models.append(candidate_model)

        # Erreur fatale non contournable (ex: 401/403 clé invalide, 400 payload)
        if status_code is not None and status_code not in FALLBACK_HTTP_STATUSES:
            raise GeminiError(
                f"API Gemini erreur fatale : {err_msg}",
                is_transient=False,
            )

        logger.warning(
            "Gemini %s indisponible (%s), essai suivant...",
            candidate_model,
            f"HTTP {status_code}" if status_code is not None else "réseau/timeout",
        )
        if idx < len(candidates) - 1 and status_code != 404:
            time.sleep(1.5)

    # Passe 2 : un nouvel essai après backoff sur les 2 premiers modèles en surcharge 5xx
    if retryable_models and retry_backoff_seconds > 0:
        time.sleep(retry_backoff_seconds)
        for candidate_model in retryable_models[:2]:
            data, err_msg, status_code, is_transient = _call_model(candidate_model)
            if data is not None:
                return data
            assert err_msg is not None
            attempt_errors.append(f"retry {err_msg}")
            if is_transient:
                had_transient_failure = True

    summary = " | ".join(attempt_errors)
    raise GeminiError(
        f"Échec Gemini après {len(candidates)} modèle(s) : {summary}",
        is_transient=had_transient_failure,
    )


def list_available_models(
    *, api_key: str | None = None, timeout: int = 20
) -> list[dict[str, Any]]:
    """
    Interroge `GET /v1beta/models` pour lister les modèles Gemini réellement
    accessibles avec la clé API configurée (utile en diagnostic CLI/shell).
    """
    key = _get_api_key(api_key)
    url = f"{GEMINI_API_BASE}/models"
    try:
        resp = requests.get(
            url,
            headers={"x-goog-api-key": key},
            params={"pageSize": 100},
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise GeminiError(
            f"Erreur réseau lors du listing des modèles Gemini : {exc}",
            is_transient=True,
        ) from exc

    if resp.status_code >= 400:
        raise GeminiError(
            f"API Gemini erreur HTTP {resp.status_code} lors du listing des modèles : "
            f"{_compact_error_detail(resp.text, 250)}",
            is_transient=resp.status_code in TRANSIENT_HTTP_STATUSES,
        )

    models = resp.json().get("models") or []
    result: list[dict[str, Any]] = []
    for item in models:
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("name") or "")
        short_name = raw_name.removeprefix("models/")
        methods = item.get("supportedGenerationMethods") or []
        if "generateContent" in methods or "predict" in methods:
            result.append(
                {
                    "id": short_name,
                    "display_name": item.get("displayName") or short_name,
                    "methods": methods,
                }
            )
    return result


def regenerate_single_pin_copy(
    topic: str,
    pillar: str,
    target_path: str,
    lang: str,
    custom_feedback: str = "",
    *,
    api_key: str | None = None,
    model: str | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    """Régénère uniquement la copie d'une langue donnée (fr, en ou de) avec angle frais."""
    key = _get_api_key(api_key)
    model_name = _get_text_model(model)
    lang_names = {"fr": "français", "en": "anglais", "de": "allemand"}
    lang_label = lang_names.get(lang, "français")

    extra = (
        f"\nConsigne spécifique de l'éditeur : {custom_feedback.strip()}"
        if custom_feedback.strip()
        else ""
    )
    prompt = f"""
Rédige une nouvelle proposition d'épingle Pinterest uniquement en {lang_label} ({lang}) pour Livres en Classe (livresenclasse.com).
- Sujet : {topic}
- Pilier : {pillar}
- Page cible : {target_path}{extra}

Retourne STRICTEMENT un objet JSON avec ces clés :
`title` (<= 95 car.), `description` (220-460 car., max 500), `alt_text` (<= 220 car.),
`overlay_badge` (<= 28 car., majuscules), `overlay_headline` (<= 65 car.),
`overlay_subheadline` (<= 110 car.), `overlay_bullets` (liste de 3 points <= 55 car. chacun).
""".strip()

    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.9,
            "responseMimeType": "application/json",
        },
    }

    data = _post_text_generate_content(
        payload=payload,
        primary_model=model_name,
        api_key=key,
        timeout=timeout,
    )
    raw_text = _extract_candidate_text(data)

    parsed = _extract_json_object(raw_text)
    if lang in parsed and isinstance(parsed[lang], dict):
        parsed = parsed[lang]
    return _normalize_lang_entry(parsed, lang, topic)


def generate_background_image(
    image_prompt: str,
    *,
    api_key: str | None = None,
    model: str | None = None,
    timeout: int = 60,
) -> bytes:
    """
    Génère un visuel d'illustration sans texte (ratio vertical 2:3) via Google Gemini/Imagen.
    Supporte automatiquement :
    - Les modèles `imagen-*` (endpoint `:predict`)
    - Les modèles `gemini-*-image*` (endpoint `:generateContent` avec `responseModalities: ["IMAGE"]`)
    """
    key = _get_api_key(api_key)
    model_name = _get_image_model(model)

    safe_prompt = (
        f"{image_prompt.strip()}. "
        "Strictly NO text, NO letters, NO words, NO numbers, NO logos, NO watermark. "
        "Clean editorial illustration suitable for a Pinterest vertical pin background."
    )

    if model_name.startswith("imagen"):
        url = f"{GEMINI_API_BASE}/models/{model_name}:predict"
        payload = {
            "instances": [{"prompt": safe_prompt}],
            "parameters": {
                "sampleCount": 1,
                "aspectRatio": "3:4",
                "personGeneration": "dont_allow",
            },
        }
        try:
            resp = requests.post(
                url,
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": key,
                },
                json=payload,
                timeout=timeout,
            )
        except requests.RequestException as exc:
            raise GeminiError(
                f"Erreur réseau Imagen : {exc}", is_transient=True
            ) from exc

        if resp.status_code >= 400:
            raise GeminiError(
                f"API Imagen erreur HTTP {resp.status_code} ({model_name}) : {resp.text[:350]}",
                is_transient=resp.status_code in TRANSIENT_HTTP_STATUSES,
            )
        data = resp.json()
        predictions = data.get("predictions") or []
        if not predictions or "bytesBase64Encoded" not in predictions[0]:
            raise GeminiError("Imagen n'a retourné aucune image exploitable.")
        return base64.b64decode(predictions[0]["bytesBase64Encoded"])

    # Modèle natif Gemini Image (ex: gemini-3.1-flash-image)
    url = f"{GEMINI_API_BASE}/models/{model_name}:generateContent"
    payload = {
        "contents": [{"role": "user", "parts": [{"text": safe_prompt}]}],
        "generationConfig": {
            "responseModalities": ["IMAGE"],
            "imageConfig": {"aspectRatio": "2:3"},
        },
    }
    try:
        resp = requests.post(
            url,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": key,
            },
            json=payload,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise GeminiError(
            f"Erreur réseau Gemini Image : {exc}", is_transient=True
        ) from exc

    if resp.status_code >= 400:
        raise GeminiError(
            f"API Gemini Image erreur HTTP {resp.status_code} ({model_name}) : {resp.text[:350]}",
            is_transient=resp.status_code in TRANSIENT_HTTP_STATUSES,
        )

    data = resp.json()
    try:
        parts = data["candidates"][0]["content"]["parts"]
        for part in parts:
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                return base64.b64decode(inline["data"])
    except (KeyError, IndexError, TypeError) as exc:
        raise GeminiError("Réponse Gemini Image invalide.") from exc

    raise GeminiError("Aucune donnée image trouvée dans la réponse Gemini.")
