"""
Routes d'administration `/admin/pinterest*` pour la gestion complète de
l'automatisation Pinterest multilingue (FR / EN / DE).

Toutes les routes sont enregistrées sur le blueprint `admin` et héritent donc
automatiquement de la protection Authelia (`require_authelia_auth`) et CSRF.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import uuid
from datetime import UTC, datetime
from pathlib import Path

from flask import (
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from PIL import Image, UnidentifiedImageError

from .. import db
from ..models import PinterestBatch, PinterestPin
from .api_client import (
    PinterestAPIError,
    build_oauth_authorize_url,
    exchange_code_for_tokens,
    get_user_account,
    list_boards,
    store_oauth_tokens,
)
from .catalog import (
    BASE_SITE_URL,
    EDITORIAL_CATALOG,
    get_available_target_paths,
    get_next_publish_slots,
)
from .gemini_client import DEFAULT_IMAGE_MODEL, DEFAULT_TEXT_MODEL, GeminiError
from .rss import get_due_rss_pins
from .visual_generator import (
    AI_HYBRID_STYLES,
    TEMPLATE_STYLES,
    get_media_dir,
    safe_delete_media,
)
from .workflow import (
    create_batch_with_ai,
    get_or_create_config,
    publish_batch_pins,
    publish_single_pin,
    regenerate_pin_copy_and_visual,
    regenerate_pin_visual,
)

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 Mo


def _resolve_oauth_redirect_uri() -> str:
    configured = (os.getenv("PINTEREST_REDIRECT_URI") or "").strip()
    if configured:
        return configured
    return url_for("admin.pinterest_oauth_callback", _external=True)


def _parse_iso_datetime(raw: str | None) -> datetime | None:
    if not raw or not raw.strip():
        return None
    text = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


def register_pinterest_admin_routes(admin_bp) -> None:
    """Enregistre toutes les routes Pinterest sur le blueprint `admin`."""

    @admin_bp.route("/admin/pinterest")
    def pinterest():
        cfg = get_or_create_config()
        status_filter = (request.args.get("status") or "all").strip().lower()

        query = PinterestBatch.query.order_by(PinterestBatch.scheduled_for.desc())
        if status_filter in ("draft", "approved", "published", "partial", "failed"):
            query = query.filter(PinterestBatch.status == status_filter)
        else:
            status_filter = "all"

        batches = query.limit(40).all()

        # Décoder les boards en cache
        try:
            boards = json.loads(cfg.boards_cache_json or "[]")
            if not isinstance(boards, list):
                boards = []
        except json.JSONDecodeError:
            boards = []

        # Statistiques globales
        draft_batches_count = PinterestBatch.query.filter_by(status="draft").count()
        approved_batches_count = PinterestBatch.query.filter_by(
            status="approved"
        ).count()
        published_pins_count = PinterestPin.query.filter_by(status="published").count()
        failed_pins_count = PinterestPin.query.filter_by(status="failed").count()

        now_utc = datetime.now(UTC)
        now_utc_naive = now_utc.replace(tzinfo=None)
        rss_feeds = [
            {
                "lang": code,
                "flag": flag,
                "label": label,
                "prod_url": f"{BASE_SITE_URL}/pinterest/feed/{code}.xml",
                "local_path": f"/pinterest/feed/{code}.xml",
                "live_count": len(get_due_rss_pins(code, now_utc=now_utc)),
            }
            for code, flag, label in (
                ("fr", "🇫🇷", "Flux Français (FR)"),
                ("en", "🇬🇧", "Flux Anglais (EN)"),
                ("de", "🇩🇪", "Flux Allemand (DE)"),
            )
        ]
        rss_live_total = sum(f["live_count"] for f in rss_feeds)

        next_slots = get_next_publish_slots(
            count=6, publish_hour_utc=cfg.publish_hour_utc
        )

        # Pré-parser les bullets JSON de chaque épingle pour le template
        pin_bullets: dict[int, str] = {}
        for b in batches:
            for p in b.pins:
                try:
                    items = json.loads(p.overlay_bullets_json or "[]")
                    pin_bullets[p.id] = "\n".join(
                        str(x) for x in items if str(x).strip()
                    )
                except json.JSONDecodeError:
                    pin_bullets[p.id] = ""

        env_status = {
            "gemini_configured": bool((os.getenv("GEMINI_API_KEY") or "").strip()),
            "gemini_text_model": (
                os.getenv("GEMINI_TEXT_MODEL") or DEFAULT_TEXT_MODEL
            ).strip(),
            "gemini_image_model": (
                os.getenv("GEMINI_IMAGE_MODEL") or DEFAULT_IMAGE_MODEL
            ).strip(),
            "pinterest_oauth_configured": bool(
                (os.getenv("PINTEREST_CLIENT_ID") or "").strip()
                and (os.getenv("PINTEREST_CLIENT_SECRET") or "").strip()
            ),
            "redirect_uri": _resolve_oauth_redirect_uri(),
        }

        return render_template(
            "admin/pinterest.html",
            active_page="pinterest",
            cfg=cfg,
            batches=batches,
            boards=boards,
            pin_bullets=pin_bullets,
            status_filter=status_filter,
            draft_batches_count=draft_batches_count,
            approved_batches_count=approved_batches_count,
            published_pins_count=published_pins_count,
            failed_pins_count=failed_pins_count,
            rss_feeds=rss_feeds,
            rss_live_total=rss_live_total,
            now_utc_naive=now_utc_naive,
            next_slots=next_slots,
            target_paths=get_available_target_paths(),
            editorial_catalog=EDITORIAL_CATALOG,
            template_styles=TEMPLATE_STYLES,
            ai_hybrid_styles=AI_HYBRID_STYLES,
            env_status=env_status,
        )

    @admin_bp.route("/admin/pinterest/media/<path:filename>")
    def pinterest_media(filename):
        """Sert en toute sécurité les visuels générés depuis `instance/pinterest_media/`."""
        clean_name = os.path.basename(filename)
        if not clean_name or clean_name != filename:
            abort(404)
        media_dir = get_media_dir(current_app.instance_path)
        target = media_dir / clean_name
        if not target.exists():
            abort(404)
        return send_from_directory(str(media_dir), clean_name)

    @admin_bp.route("/admin/pinterest/config", methods=["POST"])
    def pinterest_config():
        cfg = get_or_create_config()
        cfg.use_sandbox = request.form.get("use_sandbox") == "1"
        cfg.auto_generate_enabled = request.form.get("auto_generate_enabled") == "1"
        cfg.auto_publish_enabled = request.form.get("auto_publish_enabled") == "1"
        cfg.board_id_fr = (request.form.get("board_id_fr") or "").strip() or None
        cfg.board_id_en = (request.form.get("board_id_en") or "").strip() or None
        cfg.board_id_de = (request.form.get("board_id_de") or "").strip() or None

        try:
            hour = int(request.form.get("publish_hour_utc", cfg.publish_hour_utc))
            cfg.publish_hour_utc = max(0, min(23, hour))
        except ValueError:
            pass

        try:
            lead = int(request.form.get("lead_time_hours", cfg.lead_time_hours))
            cfg.lead_time_hours = max(1, min(168, lead))
        except ValueError:
            pass

        next_mode = (request.form.get("next_visual_mode") or "").strip()
        if next_mode in ("template", "ai_hybrid"):
            cfg.next_visual_mode = next_mode

        cfg.updated_at = datetime.now(UTC)
        db.session.commit()
        flash("Configuration Pinterest enregistrée.", "success")
        return redirect(url_for("admin.pinterest"))

    @admin_bp.route("/admin/pinterest/oauth/start")
    def pinterest_oauth_start():
        state = secrets.token_urlsafe(24)
        session["pinterest_oauth_state"] = state
        redirect_uri = _resolve_oauth_redirect_uri()
        try:
            auth_url = build_oauth_authorize_url(redirect_uri=redirect_uri, state=state)
        except PinterestAPIError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("admin.pinterest"))
        return redirect(auth_url)

    @admin_bp.route("/admin/pinterest/oauth/callback")
    def pinterest_oauth_callback():
        err = request.args.get("error")
        if err:
            flash(
                f"Autorisation Pinterest refusée : {request.args.get('error_description') or err}",
                "danger",
            )
            return redirect(url_for("admin.pinterest"))

        state = request.args.get("state") or ""
        expected_state = session.pop("pinterest_oauth_state", None)
        if not expected_state or not secrets.compare_digest(state, expected_state):
            flash("Échec de vérification de sécurité OAuth (state invalide).", "danger")
            return redirect(url_for("admin.pinterest"))

        code = (request.args.get("code") or "").strip()
        if not code:
            flash("Code d'autorisation Pinterest manquant.", "danger")
            return redirect(url_for("admin.pinterest"))

        cfg = get_or_create_config()
        try:
            tokens = exchange_code_for_tokens(
                code=code,
                redirect_uri=_resolve_oauth_redirect_uri(),
                use_sandbox=cfg.use_sandbox,
            )
            store_oauth_tokens(
                cfg, tokens, app_secret_key=current_app.config.get("SECRET_KEY")
            )
            db.session.commit()

            # Récupérer le nom du compte et la liste des tableaux immédiatement
            try:
                account = get_user_account(
                    cfg, app_secret_key=current_app.config.get("SECRET_KEY")
                )
                cfg.account_name = (
                    account.get("username")
                    or account.get("business_name")
                    or "Compte Pinterest"
                )
            except PinterestAPIError as acc_exc:
                logger.warning(
                    "Pinterest /user_account ignoré après OAuth : %s", acc_exc
                )

            try:
                boards = list_boards(
                    cfg, app_secret_key=current_app.config.get("SECRET_KEY")
                )
                cfg.boards_cache_json = json.dumps(boards, ensure_ascii=False)
            except PinterestAPIError as brd_exc:
                logger.warning("Pinterest /boards ignoré après OAuth : %s", brd_exc)

            db.session.commit()
            flash(
                "Compte Pinterest connecté avec succès ! Sélectionne maintenant tes tableaux FR, EN et DE.",
                "success",
            )
        except PinterestAPIError as exc:
            flash(str(exc), "danger")

        return redirect(url_for("admin.pinterest"))

    @admin_bp.route("/admin/pinterest/oauth/disconnect", methods=["POST"])
    def pinterest_oauth_disconnect():
        cfg = get_or_create_config()
        cfg.access_token_enc = None
        cfg.refresh_token_enc = None
        cfg.token_expires_at = None
        cfg.account_name = None
        cfg.updated_at = datetime.now(UTC)
        db.session.commit()
        flash("Compte Pinterest déconnecté.", "info")
        return redirect(url_for("admin.pinterest"))

    @admin_bp.route("/admin/pinterest/boards/sync", methods=["POST"])
    def pinterest_sync_boards():
        cfg = get_or_create_config()
        try:
            boards = list_boards(
                cfg, app_secret_key=current_app.config.get("SECRET_KEY")
            )
            cfg.boards_cache_json = json.dumps(boards, ensure_ascii=False)
            try:
                account = get_user_account(
                    cfg, app_secret_key=current_app.config.get("SECRET_KEY")
                )
                cfg.account_name = (
                    account.get("username")
                    or account.get("business_name")
                    or cfg.account_name
                )
            except PinterestAPIError:
                pass
            db.session.commit()
            flash(f"{len(boards)} tableau(x) Pinterest synchronisé(s).", "success")
        except PinterestAPIError as exc:
            flash(str(exc), "danger")
        return redirect(url_for("admin.pinterest"))

    @admin_bp.route("/admin/pinterest/generate", methods=["POST"])
    def pinterest_generate():
        topic = (request.form.get("topic") or "").strip() or None
        pillar = (request.form.get("pillar") or "").strip() or None
        target_path = (request.form.get("target_path") or "").strip() or None
        visual_mode = (request.form.get("visual_mode") or "auto").strip()
        template_style = (request.form.get("template_style") or "auto").strip()
        scheduled_for = _parse_iso_datetime(request.form.get("scheduled_for"))

        try:
            batch = create_batch_with_ai(
                instance_path=current_app.instance_path,
                topic=topic,
                pillar=pillar,
                target_path=target_path,
                visual_mode=visual_mode,
                template_style=template_style,
                scheduled_for=scheduled_for,
                notify_discord=False,  # L'admin est déjà devant l'écran
            )
            flash(
                f"Lot #{batch.id} généré en brouillon (FR / EN / DE) pour le "
                f"{batch.scheduled_for.strftime('%d/%m/%Y à %H:%M UTC')}. Vérifie et approuve avant publication.",
                "success",
            )
        except GeminiError as exc:
            flash(f"Erreur Gemini : {exc}", "danger")
        except Exception as exc:
            logger.exception("Erreur lors de la génération d'un lot Pinterest")
            flash(f"Erreur inattendue lors de la génération : {exc}", "danger")
        return redirect(url_for("admin.pinterest", status="draft"))

    @admin_bp.route("/admin/pinterest/batch/<int:batch_id>/approve", methods=["POST"])
    def pinterest_batch_approve(batch_id: int):
        batch = db.get_or_404(PinterestBatch, batch_id)
        updated = 0
        for pin in batch.pins:
            if pin.status in ("draft", "failed"):
                pin.status = "approved"
                pin.error_message = None
                updated += 1
        batch.sync_status()
        db.session.commit()
        flash(
            f"Lot #{batch.id} approuvé ({updated} épingle(s) planifiée(s) pour le "
            f"{batch.scheduled_for.strftime('%d/%m/%Y à %H:%M UTC')}).",
            "success",
        )
        return redirect(url_for("admin.pinterest"))

    @admin_bp.route("/admin/pinterest/batch/<int:batch_id>/schedule", methods=["POST"])
    def pinterest_batch_schedule(batch_id: int):
        batch = db.get_or_404(PinterestBatch, batch_id)
        new_dt = _parse_iso_datetime(request.form.get("scheduled_for"))
        if not new_dt:
            flash("Date de planification invalide.", "warning")
            return redirect(url_for("admin.pinterest"))
        batch.scheduled_for = new_dt
        batch.updated_at = datetime.now(UTC)
        db.session.commit()
        flash(
            f"Date du lot #{batch.id} mise à jour : {new_dt.strftime('%d/%m/%Y à %H:%M UTC')}.",
            "success",
        )
        return redirect(url_for("admin.pinterest"))

    @admin_bp.route("/admin/pinterest/batch/<int:batch_id>/publish", methods=["POST"])
    def pinterest_batch_publish(batch_id: int):
        batch = db.get_or_404(PinterestBatch, batch_id)
        only_approved = request.form.get("include_drafts") != "1"
        res = publish_batch_pins(
            batch,
            instance_path=current_app.instance_path,
            app_secret_key=current_app.config.get("SECRET_KEY"),
            only_approved=only_approved,
            notify_discord=True,
        )
        if res["failed"] == 0 and res["published"] > 0:
            flash(
                f"Lot #{batch.id} publié avec succès ({res['published']} épingle(s)).",
                "success",
            )
        elif res["published"] > 0:
            flash(
                f"Lot #{batch.id} partiellement publié ({res['published']} OK, {res['failed']} erreur(s)).",
                "warning",
            )
        elif res["failed"] > 0:
            flash(
                f"Échec de publication du lot #{batch.id} ({res['failed']} erreur(s)). Consulte les messages ci-dessous.",
                "danger",
            )
        else:
            flash(
                "Aucune épingle approuvée à publier dans ce lot. Approuve d'abord le lot.",
                "info",
            )
        return redirect(url_for("admin.pinterest"))

    @admin_bp.route("/admin/pinterest/batch/<int:batch_id>/delete", methods=["POST"])
    def pinterest_batch_delete(batch_id: int):
        batch = db.get_or_404(PinterestBatch, batch_id)
        files_to_delete: set[str] = set()
        for pin in batch.pins:
            if pin.image_filename:
                files_to_delete.add(pin.image_filename)
            if pin.bg_image_filename:
                files_to_delete.add(pin.bg_image_filename)
        db.session.delete(batch)
        db.session.commit()
        for fname in files_to_delete:
            safe_delete_media(current_app.instance_path, fname)
        flash(f"Lot #{batch_id} supprimé.", "info")
        return redirect(url_for("admin.pinterest"))

    @admin_bp.route("/admin/pinterest/pin/<int:pin_id>/update", methods=["POST"])
    def pinterest_pin_update(pin_id: int):
        pin = db.get_or_404(PinterestPin, pin_id)
        prev_overlay = (
            pin.overlay_badge,
            pin.overlay_headline,
            pin.overlay_subheadline,
            pin.overlay_bullets_json,
        )

        title = (request.form.get("title") or "").strip()
        description = (request.form.get("description") or "").strip()
        alt_text = (request.form.get("alt_text") or "").strip()
        destination_url = (request.form.get("destination_url") or "").strip()
        board_id = (request.form.get("board_id") or "").strip() or None
        overlay_badge = (request.form.get("overlay_badge") or "").strip()
        overlay_headline = (request.form.get("overlay_headline") or "").strip()
        overlay_subheadline = (request.form.get("overlay_subheadline") or "").strip()
        bullets_raw = request.form.get("overlay_bullets") or ""
        bullets = [
            line.strip()[:90] for line in bullets_raw.splitlines() if line.strip()
        ][:3]
        new_status = (request.form.get("status") or pin.status).strip()

        if title:
            pin.title = title[:100]
        if description:
            pin.description = description[:500]
        pin.alt_text = alt_text[:500] if alt_text else None
        if destination_url:
            pin.destination_url = destination_url[:500]
        pin.board_id = board_id
        pin.overlay_badge = overlay_badge[:80] if overlay_badge else None
        pin.overlay_headline = overlay_headline[:140] if overlay_headline else None
        pin.overlay_subheadline = (
            overlay_subheadline[:220] if overlay_subheadline else None
        )
        pin.overlay_bullets_json = json.dumps(bullets, ensure_ascii=False)

        if new_status in ("draft", "approved", "skipped") and pin.status != "published":
            pin.status = new_status
            if new_status in ("draft", "approved"):
                pin.error_message = None

        pin.updated_at = datetime.now(UTC)
        pin.batch.sync_status()
        db.session.commit()

        new_overlay = (
            pin.overlay_badge,
            pin.overlay_headline,
            pin.overlay_subheadline,
            pin.overlay_bullets_json,
        )
        rerender_requested = request.form.get("rerender_visual") == "1"
        if rerender_requested or (
            new_overlay != prev_overlay and pin.status != "published"
        ):
            try:
                regenerate_pin_visual(pin, instance_path=current_app.instance_path)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Re-rendu visuel échoué pour pin #%s : %s", pin.id, exc)

        flash(f"Épingle {pin.lang.upper()} enregistrée.", "success")
        return redirect(url_for("admin.pinterest", _anchor=f"batch-{pin.batch_id}"))

    @admin_bp.route(
        "/admin/pinterest/pin/<int:pin_id>/regenerate-copy", methods=["POST"]
    )
    def pinterest_pin_regenerate_copy(pin_id: int):
        pin = db.get_or_404(PinterestPin, pin_id)
        feedback = (request.form.get("feedback") or "").strip()
        try:
            regenerate_pin_copy_and_visual(
                pin,
                instance_path=current_app.instance_path,
                custom_feedback=feedback,
            )
            flash(
                f"Texte et visuel {pin.lang.upper()} régénérés par Gemini.", "success"
            )
        except GeminiError as exc:
            flash(f"Erreur Gemini : {exc}", "danger")
        return redirect(url_for("admin.pinterest", _anchor=f"batch-{pin.batch_id}"))

    @admin_bp.route(
        "/admin/pinterest/pin/<int:pin_id>/regenerate-visual", methods=["POST"]
    )
    def pinterest_pin_regenerate_visual(pin_id: int):
        pin = db.get_or_404(PinterestPin, pin_id)
        style = (request.form.get("template_style") or "").strip() or None
        regenerate_ai_bg = request.form.get("regenerate_ai_bg") == "1"
        visual_mode = None
        if style in AI_HYBRID_STYLES or regenerate_ai_bg:
            visual_mode = "ai_hybrid"
        elif style in TEMPLATE_STYLES:
            visual_mode = "template"

        try:
            regenerate_pin_visual(
                pin,
                instance_path=current_app.instance_path,
                visual_mode=visual_mode,
                template_style=style,
                regenerate_ai_bg=regenerate_ai_bg,
            )
            flash(f"Visuel {pin.lang.upper()} régénéré.", "success")
        except GeminiError as exc:
            flash(f"Erreur génération d'image Gemini : {exc}", "danger")
        except Exception as exc:  # noqa: BLE001
            flash(f"Erreur lors du rendu visuel : {exc}", "danger")
        return redirect(url_for("admin.pinterest", _anchor=f"batch-{pin.batch_id}"))

    @admin_bp.route("/admin/pinterest/pin/<int:pin_id>/upload-image", methods=["POST"])
    def pinterest_pin_upload_image(pin_id: int):
        pin = db.get_or_404(PinterestPin, pin_id)
        uploaded = request.files.get("custom_image")
        if not uploaded or not uploaded.filename:
            flash("Aucun fichier sélectionné.", "warning")
            return redirect(url_for("admin.pinterest", _anchor=f"batch-{pin.batch_id}"))

        raw = uploaded.read(MAX_UPLOAD_BYTES + 1)
        if len(raw) > MAX_UPLOAD_BYTES:
            flash("Image trop volumineuse (max 10 Mo).", "danger")
            return redirect(url_for("admin.pinterest", _anchor=f"batch-{pin.batch_id}"))

        from io import BytesIO

        try:
            with Image.open(BytesIO(raw)) as img:
                img.verify()
            with Image.open(BytesIO(raw)) as img:
                rgb = img.convert("RGB")
                media_dir = get_media_dir(current_app.instance_path)
                new_name = f"custom_{pin.lang}_{uuid.uuid4().hex[:12]}.png"
                out_path: Path = media_dir / new_name
                rgb.save(out_path, format="PNG", optimize=True)
        except (UnidentifiedImageError, OSError):
            flash("Format d'image invalide (PNG, JPG ou WebP requis).", "danger")
            return redirect(url_for("admin.pinterest", _anchor=f"batch-{pin.batch_id}"))

        old_name = pin.image_filename
        pin.image_filename = new_name
        pin.updated_at = datetime.now(UTC)
        db.session.commit()
        if old_name and old_name != new_name:
            safe_delete_media(current_app.instance_path, old_name)

        flash(
            f"Image personnalisée appliquée à l'épingle {pin.lang.upper()}.", "success"
        )
        return redirect(url_for("admin.pinterest", _anchor=f"batch-{pin.batch_id}"))

    @admin_bp.route("/admin/pinterest/pin/<int:pin_id>/publish", methods=["POST"])
    def pinterest_pin_publish(pin_id: int):
        pin = db.get_or_404(PinterestPin, pin_id)
        ok, detail = publish_single_pin(
            pin,
            instance_path=current_app.instance_path,
            app_secret_key=current_app.config.get("SECRET_KEY"),
        )
        if ok:
            flash(
                f"Épingle {pin.lang.upper()} publiée sur Pinterest (ID: {detail}).",
                "success",
            )
        else:
            flash(f"Erreur publication {pin.lang.upper()} : {detail}", "danger")
        return redirect(url_for("admin.pinterest", _anchor=f"batch-{pin.batch_id}"))
