"""
Orchestration complète du pipeline Pinterest :
1. Génération IA d'un lot FR / EN / DE (Gemini + Pillow / Imagen hybride)
2. Régénération ciblée (texte ou visuel) lors de la validation humaine
3. Publication automatique Mercredi & Dimanche uniquement pour les épingles `approved`
4. Tick périodique appelé par `project/scheduler.py`
"""

from __future__ import annotations

import json
import logging
import os
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .. import db
from ..discord_notifications import (
    notify_pinterest_drafts_ready,
    notify_pinterest_published,
)
from ..models import PinterestBatch, PinterestConfig, PinterestPin
from .api_client import PinterestAPIError, create_pin
from .catalog import (
    EDITORIAL_CATALOG,
    SUPPORTED_LANGS,
    build_destination_url,
    get_next_publish_slots,
    pick_next_editorial_topic,
)
from .gemini_client import (
    GeminiError,
    generate_background_image,
    generate_multilingual_pin_copy,
    regenerate_single_pin_copy,
)
from .visual_generator import (
    AI_HYBRID_STYLES,
    TEMPLATE_STYLES,
    get_media_dir,
    pick_curated_background,
    render_pin_image,
    safe_delete_media,
    save_ai_background_bytes,
)

logger = logging.getLogger(__name__)

# Nombre d'échecs transitoires (503/timeout) consécutifs du scheduler avant d'émettre
# un `logger.error` (qui déclenche MailCriticalHandler), puis rappel toutes les 6 tentatives (~1h).
TRANSIENT_FAILURE_ALERT_THRESHOLD = 4
TRANSIENT_FAILURE_REMINDER_STEP = 6


def _failure_state_path(instance_path: str | Path) -> Path:
    return Path(instance_path) / ".pinterest_gen_failures.json"


def _record_transient_gen_failure(instance_path: str | Path) -> int:
    """Incrémente et persiste le compteur d'échecs transitoires (partagé entre workers Gunicorn)."""
    state_file = _failure_state_path(instance_path)
    count = 0
    try:
        if state_file.exists():
            data = json.loads(state_file.read_text(encoding="utf-8"))
            count = int(data.get("consecutive_transient_failures", 0))
    except Exception:  # noqa: BLE001
        count = 0

    count += 1
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        state_file.write_text(
            json.dumps(
                {
                    "consecutive_transient_failures": count,
                    "updated_at": datetime.now(UTC).isoformat(),
                }
            ),
            encoding="utf-8",
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug(
            "Pinterest Scheduler: impossible d'écrire %s : %s", state_file, exc
        )
    return count


def _reset_transient_gen_failures(instance_path: str | Path) -> None:
    """Réinitialise le compteur d'échecs transitoires dès qu'un lot est généré."""
    state_file = _failure_state_path(instance_path)
    try:
        if state_file.exists():
            state_file.unlink()
    except Exception:  # noqa: BLE001, S110
        pass


def _should_alert_transient_failure(consecutive_count: int) -> bool:
    if consecutive_count < TRANSIENT_FAILURE_ALERT_THRESHOLD:
        return False
    return (
        consecutive_count == TRANSIENT_FAILURE_ALERT_THRESHOLD
        or (consecutive_count - TRANSIENT_FAILURE_ALERT_THRESHOLD)
        % TRANSIENT_FAILURE_REMINDER_STEP
        == 0
    )


def get_or_create_config() -> PinterestConfig:
    """Retourne la configuration singleton (id=1), en la créant si nécessaire."""
    cfg = db.session.get(PinterestConfig, 1)
    if cfg is None:
        cfg = PinterestConfig(id=1)
        db.session.add(cfg)
        db.session.commit()
    return cfg


def _pick_template_style(
    visual_mode: str,
    preferred_style: str | None = None,
    pillar: str | None = None,
) -> str:
    if preferred_style and preferred_style != "auto":
        return preferred_style
    if visual_mode == "ai_hybrid":
        return random.choice(AI_HYBRID_STYLES)
    if pillar == "ressource":
        return random.choice(("editorial_card", "checklist"))
    if pillar == "fonctionnalite":
        return random.choice(("app_mockup", "editorial_card"))
    return random.choice(TEMPLATE_STYLES)


def _find_screenshot_for_path(target_path: str) -> str | None:
    for item in EDITORIAL_CATALOG:
        if item.target_path == target_path:
            return item.preferred_screenshot
    return "1_dashboard_desktop.png"


def _next_unscheduled_slot(
    publish_hour_utc: int = 16, from_dt: datetime | None = None
) -> datetime:
    """Trouve le prochain créneau Mercredi/Dimanche qui n'a pas encore de lot."""
    existing_dates = {
        b.scheduled_for.date()
        for b in PinterestBatch.query.filter(PinterestBatch.status != "archived").all()
        if b.scheduled_for
    }
    candidates = get_next_publish_slots(
        from_dt=from_dt, count=12, publish_hour_utc=publish_hour_utc
    )
    for slot in candidates:
        if slot.date() not in existing_dates:
            return slot
    return candidates[0]


def create_batch_with_ai(
    *,
    instance_path: str | Path,
    topic: str | None = None,
    pillar: str | None = None,
    target_path: str | None = None,
    visual_mode: str = "auto",
    template_style: str = "auto",
    scheduled_for: datetime | None = None,
    notify_discord: bool = True,
) -> PinterestBatch:
    """
    Génère un nouveau lot de 3 épingles (FR / EN / DE) via Gemini + rendu visuel,
    puis le sauvegarde au statut `draft` (en attente de validation humaine).
    """
    cfg = get_or_create_config()

    # 1. Sélection du sujet éditorial
    if not topic or not topic.strip():
        recent_topics = [
            b.topic
            for b in PinterestBatch.query.order_by(PinterestBatch.created_at.desc())
            .limit(len(EDITORIAL_CATALOG))
            .all()
        ]
        chosen = pick_next_editorial_topic(recent_topics)
        final_topic = chosen.topic
        final_pillar = pillar or chosen.pillar
        final_path = target_path or chosen.target_path
        screenshot_name = chosen.preferred_screenshot
        campaign_slug = chosen.slug
    else:
        final_topic = topic.strip()
        final_pillar = (pillar or "ressource").strip()
        final_path = (target_path or "/").strip()
        screenshot_name = _find_screenshot_for_path(final_path)
        campaign_slug = "custom"

    # 2. Alternance automatique `template` <-> `ai_hybrid` pour la variété visuelle
    if visual_mode == "auto":
        effective_mode = (
            cfg.next_visual_mode
            if cfg.next_visual_mode in ("template", "ai_hybrid")
            else "template"
        )
        cfg.next_visual_mode = (
            "ai_hybrid" if effective_mode == "template" else "template"
        )
    else:
        effective_mode = (
            visual_mode if visual_mode in ("template", "ai_hybrid") else "template"
        )

    effective_style = _pick_template_style(
        effective_mode, template_style, pillar=final_pillar
    )

    # 3. Créneau de publication Mercredi / Dimanche
    slot_dt = scheduled_for or _next_unscheduled_slot(
        publish_hour_utc=cfg.publish_hour_utc
    )
    if slot_dt.tzinfo is not None:
        slot_dt = slot_dt.astimezone(UTC).replace(tzinfo=None)

    # 4. Génération de la copie multilingue (FR / EN / DE) par Gemini
    generated = generate_multilingual_pin_copy(
        topic=final_topic,
        pillar=final_pillar,
        target_path=final_path,
        visual_mode=effective_mode,
    )
    image_prompt = generated["image_prompt"]

    # 5. Si mode `ai_hybrid`, tenter Gemini Image sinon utiliser la banque studio intégrée (0 €)
    bg_filename: str | None = None
    if effective_mode == "ai_hybrid":
        try:
            bg_bytes = generate_background_image(image_prompt)
            bg_filename = save_ai_background_bytes(bg_bytes, instance_path)
        except GeminiError as exc:
            curated = pick_curated_background(seed_text=final_topic)
            if curated is not None:
                logger.info(
                    "Génération de fond Gemini Image indisponible (%s) — utilisation du fond studio '%s'.",
                    exc,
                    curated.name,
                )
                bg_filename = curated.name
            else:
                logger.warning(
                    "Génération de fond IA indisponible (%s) — repli sur template graphique.",
                    exc,
                )
                effective_mode = "template"
                effective_style = _pick_template_style("template", pillar=final_pillar)

    batch = PinterestBatch(
        topic=final_topic,
        pillar=final_pillar,
        visual_mode=effective_mode,
        template_style=effective_style,
        target_path=final_path,
        scheduled_for=slot_dt,
        status="draft",
    )
    db.session.add(batch)
    db.session.flush()

    # 6. Création et rendu des 3 épingles FR / EN / DE
    for lang in SUPPORTED_LANGS:
        copy = generated[lang]
        bullets = copy.get("overlay_bullets") or []
        pin_filename = render_pin_image(
            instance_path=instance_path,
            lang=lang,
            visual_mode=effective_mode,
            template_style=effective_style,
            badge=copy["overlay_badge"],
            headline=copy["overlay_headline"],
            subheadline=copy["overlay_subheadline"],
            bullets=bullets,
            bg_image_filename=bg_filename,
            screenshot_name=screenshot_name,
        )

        pin = PinterestPin(
            batch_id=batch.id,
            lang=lang,
            board_id=cfg.get_board_id(lang),
            title=copy["title"],
            description=copy["description"],
            alt_text=copy["alt_text"],
            overlay_badge=copy["overlay_badge"],
            overlay_headline=copy["overlay_headline"],
            overlay_subheadline=copy["overlay_subheadline"],
            overlay_bullets_json=json.dumps(bullets, ensure_ascii=False),
            image_prompt=image_prompt,
            destination_url=build_destination_url(final_path, lang, campaign_slug),
            image_filename=pin_filename,
            bg_image_filename=bg_filename,
            status="draft",
        )
        db.session.add(pin)

    if notify_discord:
        batch.notified_for_review_at = datetime.now(UTC).replace(tzinfo=None)

    db.session.commit()

    if notify_discord:
        try:
            notify_pinterest_drafts_ready(batch)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Notification Discord Pinterest ignorée : %s", exc)

    return batch


def regenerate_pin_visual(
    pin: PinterestPin,
    *,
    instance_path: str | Path,
    visual_mode: str | None = None,
    template_style: str | None = None,
    regenerate_ai_bg: bool = False,
) -> PinterestPin:
    """Re-rend l'image PNG 1000x1500 d'une épingle (avec ou sans nouveau fond IA / studio)."""
    batch = pin.batch
    mode = visual_mode or batch.visual_mode
    style = template_style or batch.template_style

    bg_filename = pin.bg_image_filename
    if mode == "ai_hybrid" and (regenerate_ai_bg or not bg_filename):
        prompt = pin.image_prompt or (
            "Warm modern editorial illustration of a primary school classroom reading corner, "
            "cozy bookshelves, soft daylight, no text, no letters, no watermark"
        )
        try:
            bg_bytes = generate_background_image(prompt)
            new_bg = save_ai_background_bytes(bg_bytes, instance_path)
            bg_filename = new_bg
            pin.bg_image_filename = new_bg
        except GeminiError as exc:
            curated = pick_curated_background(exclude_name=bg_filename)
            if curated is not None:
                logger.info(
                    "Fond Gemini Image indisponible (%s) — rotation vers fond studio '%s'.",
                    exc,
                    curated.name,
                )
                bg_filename = curated.name
                pin.bg_image_filename = curated.name
            else:
                raise
        if style not in AI_HYBRID_STYLES:
            style = AI_HYBRID_STYLES[0]
    elif mode == "template" and style not in TEMPLATE_STYLES:
        style = TEMPLATE_STYLES[0]

    try:
        bullets = json.loads(pin.overlay_bullets_json or "[]")
    except json.JSONDecodeError:
        bullets = []

    old_filename = pin.image_filename
    new_filename = render_pin_image(
        instance_path=instance_path,
        lang=pin.lang,
        visual_mode=mode,
        template_style=style,
        badge=pin.overlay_badge or "LIVRES EN CLASSE",
        headline=pin.overlay_headline or pin.title,
        subheadline=pin.overlay_subheadline or "",
        bullets=bullets,
        bg_image_filename=bg_filename,
        screenshot_name=_find_screenshot_for_path(batch.target_path),
    )

    pin.image_filename = new_filename
    pin.updated_at = datetime.now(UTC)
    db.session.commit()

    if old_filename and old_filename != new_filename:
        safe_delete_media(instance_path, old_filename)
    return pin


def regenerate_pin_copy_and_visual(
    pin: PinterestPin,
    *,
    instance_path: str | Path,
    custom_feedback: str = "",
) -> PinterestPin:
    """Régénère le texte d'une seule langue via Gemini puis re-rend le visuel."""
    batch = pin.batch
    copy = regenerate_single_pin_copy(
        topic=batch.topic,
        pillar=batch.pillar,
        target_path=batch.target_path,
        lang=pin.lang,
        custom_feedback=custom_feedback,
    )
    pin.title = copy["title"]
    pin.description = copy["description"]
    pin.alt_text = copy["alt_text"]
    pin.overlay_badge = copy["overlay_badge"]
    pin.overlay_headline = copy["overlay_headline"]
    pin.overlay_subheadline = copy["overlay_subheadline"]
    pin.overlay_bullets_json = json.dumps(
        copy.get("overlay_bullets") or [], ensure_ascii=False
    )
    pin.error_message = None
    if pin.status == "failed":
        pin.status = "draft"
    db.session.commit()

    return regenerate_pin_visual(pin, instance_path=instance_path)


def publish_single_pin(
    pin: PinterestPin,
    *,
    instance_path: str | Path,
    app_secret_key: str | None = None,
) -> tuple[bool, str]:
    """Publie une épingle sur Pinterest API v5 et met à jour son statut en base."""
    cfg = get_or_create_config()
    board_id = (pin.board_id or cfg.get_board_id(pin.lang) or "").strip()
    if not board_id:
        msg = f"Tableau Pinterest non configuré pour la langue '{pin.lang.upper()}'."
        pin.status = "failed"
        pin.error_message = msg
        pin.batch.sync_status()
        db.session.commit()
        return False, msg

    if not pin.image_filename:
        msg = "Aucun visuel généré pour cette épingle."
        pin.status = "failed"
        pin.error_message = msg
        pin.batch.sync_status()
        db.session.commit()
        return False, msg

    image_path = get_media_dir(instance_path) / os.path.basename(pin.image_filename)
    try:
        resp = create_pin(
            cfg,
            board_id=board_id,
            title=pin.title,
            description=pin.description,
            link=pin.destination_url,
            image_path=image_path,
            alt_text=pin.alt_text,
            app_secret_key=app_secret_key,
        )
    except PinterestAPIError as exc:
        pin.status = "failed"
        pin.error_message = str(exc)
        pin.batch.sync_status()
        db.session.commit()
        logger.error(
            "Pinterest: échec publication pin #%s (%s) : %s", pin.id, pin.lang, exc
        )
        return False, str(exc)

    pin_id = str(resp.get("id") or "")
    pin.board_id = board_id
    pin.pinterest_pin_id = pin_id
    pin.pinterest_pin_url = (
        f"https://www.pinterest.com/pin/{pin_id}/" if pin_id else None
    )
    pin.status = "published"
    pin.published_at = datetime.now(UTC).replace(tzinfo=None)
    pin.error_message = None
    pin.batch.sync_status()
    db.session.commit()
    return True, pin_id


def publish_batch_pins(
    batch: PinterestBatch,
    *,
    instance_path: str | Path,
    app_secret_key: str | None = None,
    only_approved: bool = True,
    notify_discord: bool = True,
) -> dict[str, int]:
    """Publie les épingles éligibles d'un lot et notifie Discord."""
    published = 0
    failed = 0

    for pin in batch.pins:
        if pin.status in ("published", "skipped"):
            continue
        if only_approved and pin.status != "approved":
            continue
        ok, _ = publish_single_pin(
            pin,
            instance_path=instance_path,
            app_secret_key=app_secret_key,
        )
        if ok:
            published += 1
        else:
            failed += 1

    batch.sync_status()
    db.session.commit()

    if notify_discord and (published > 0 or failed > 0):
        try:
            notify_pinterest_published(batch, published, failed)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Notification Discord publication Pinterest ignorée : %s", exc)

    return {"published": published, "failed": failed}


def run_pinterest_automation_tick(app, now: datetime | None = None) -> dict[str, Any]:
    """
    Exécuté périodiquement par `project/scheduler.py` :
    1. Si `auto_generate_enabled` + `GEMINI_API_KEY` présent :
       Vérifie si le prochain créneau Mercredi/Dimanche est dans moins de `lead_time_hours` (défaut 48h)
       et n'a pas encore de lot → génère les brouillons FR/EN/DE + ping Discord.
    2. Si `auto_publish_enabled` + compte Pinterest connecté :
       Publie tous les lots dont `scheduled_for <= now` contenant au moins une épingle `approved`.
       Ne publie JAMAIS une épingle encore en `draft`.
    """
    summary: dict[str, Any] = {
        "generated_batch_id": None,
        "published_pins": 0,
        "failed_pins": 0,
    }

    with app.app_context():
        current_utc = now or datetime.now(UTC)
        if current_utc.tzinfo is None:
            current_utc = current_utc.replace(tzinfo=UTC)
        current_naive = current_utc.astimezone(UTC).replace(tzinfo=None)

        cfg = get_or_create_config()

        # 1. Auto-génération en avance (Mercredi/Dimanche - lead_time_hours)
        if cfg.auto_generate_enabled and (os.getenv("GEMINI_API_KEY") or "").strip():
            upcoming = get_next_publish_slots(
                from_dt=current_utc,
                count=2,
                publish_hour_utc=cfg.publish_hour_utc,
            )
            horizon = current_utc + timedelta(
                hours=max(1, int(cfg.lead_time_hours or 48))
            )
            for slot in upcoming:
                if slot > horizon:
                    continue
                slot_day_start = datetime(slot.year, slot.month, slot.day, 0, 0, 0)
                slot_day_end = slot_day_start + timedelta(days=1)
                already_exists = (
                    PinterestBatch.query.filter(
                        PinterestBatch.scheduled_for >= slot_day_start,
                        PinterestBatch.scheduled_for < slot_day_end,
                        PinterestBatch.status != "archived",
                    ).first()
                    is not None
                )
                if not already_exists:
                    try:
                        batch = create_batch_with_ai(
                            instance_path=app.instance_path,
                            visual_mode="auto",
                            scheduled_for=slot,
                            notify_discord=True,
                        )
                        _reset_transient_gen_failures(app.instance_path)
                        summary["generated_batch_id"] = batch.id
                        logger.info(
                            "Pinterest Scheduler: lot #%s généré en brouillon pour le %s.",
                            batch.id,
                            slot.isoformat(),
                        )
                    except GeminiError as exc:
                        if exc.is_transient:
                            failures = _record_transient_gen_failure(app.instance_path)
                            if _should_alert_transient_failure(failures):
                                logger.error(
                                    "Pinterest Scheduler: échec génération automatique persistant "
                                    "(%d tentatives consécutives) : %s",
                                    failures,
                                    exc,
                                )
                            else:
                                logger.warning(
                                    "Pinterest Scheduler: surcharge/timeout Gemini temporaire "
                                    "(tentative #%d, nouvelle tentative au prochain cycle) : %s",
                                    failures,
                                    exc,
                                )
                        else:
                            logger.error(
                                "Pinterest Scheduler: échec génération automatique : %s",
                                exc,
                            )
                    except Exception as exc:  # noqa: BLE001
                        logger.error(
                            "Pinterest Scheduler: échec génération automatique : %s",
                            exc,
                        )
                    break  # Max 1 lot généré par tick

        # 2. Auto-publication des épingles APPROUVÉES échues
        if cfg.auto_publish_enabled and cfg.is_connected:
            due_batches = (
                PinterestBatch.query.filter(
                    PinterestBatch.scheduled_for <= current_naive,
                    PinterestBatch.status.in_(("approved", "partial")),
                )
                .order_by(PinterestBatch.scheduled_for.asc())
                .all()
            )
            for batch in due_batches:
                res = publish_batch_pins(
                    batch,
                    instance_path=app.instance_path,
                    app_secret_key=app.config.get("SECRET_KEY"),
                    only_approved=True,
                    notify_discord=True,
                )
                summary["published_pins"] += res["published"]
                summary["failed_pins"] += res["failed"]

        db.session.remove()

    return summary
