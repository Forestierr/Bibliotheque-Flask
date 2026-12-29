# school.py
"""
Blueprint B2B Établissements (Issue #97) :
- Phase 1 : Génération de Devis / Bon de commande officiel PDF & DPA RGPD/nLPD
- Phase 3 : Tableau de bord directeur (/school/dashboard), gestion des sièges & invitations itsdangerous
- Phase 4 : Commande Pack Établissement (Stripe Checkout adjustable_quantity & Facture administrative 30j)
- Phase 5 : Transfert de bibliothèque de classe entre enseignants d'un même établissement + journal d'audit
"""

import logging
import os
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta

import stripe
from flask import (
    Blueprint,
    Response,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_babel import get_locale
from flask_babel import gettext as _
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy import func
from werkzeug.security import generate_password_hash

from . import db
from .config_plans import (
    DEFAULT_CURRENCY,
    SCHOOL_COUNTRIES,
    SCHOOL_DEFAULT_SEATS,
    SCHOOL_GRACE_PERIOD_DAYS,
    SCHOOL_INVITATION_EXPIRY_DAYS,
    SCHOOL_MAX_SEATS,
    SCHOOL_MIN_SEATS,
    SCHOOL_PRICE_PER_SEAT_CHF,
    SCHOOL_PRICE_PER_SEAT_EUR,
    get_default_country_for_locale,
    get_school_seat_price,
    get_school_total_price,
    get_stripe_tax_notice,
)
from .email import send_email_school_invitation, send_email_school_member_added
from .models import (
    Book,
    BookTags,
    LibraryTransferLog,
    Loan,
    School,
    SchoolInvitation,
    SchoolInvoice,
    SchoolMember,
    Student,
    Tags,
    User,
)
from .pdf_documents import (
    generate_dpa_pdf,
    generate_school_quote_pdf,
    normalize_pdf_lang,
)

logger = logging.getLogger(__name__)

school_bp = Blueprint("school", __name__)

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _slugify_filename(name: str, fallback: str = "etablissement") -> str:
    normalized = (
        unicodedata.normalize("NFKD", (name or "").strip())
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", normalized).strip("_")
    return cleaned[:48] or fallback


def _parse_seats(raw_value, default=SCHOOL_DEFAULT_SEATS) -> int:
    try:
        val = int(raw_value)
    except (TypeError, ValueError):
        return default
    return max(SCHOOL_MIN_SEATS, min(SCHOOL_MAX_SEATS, val))


def _validate_seats_strict(raw_value) -> tuple[int | None, str | None]:
    """Valide strictement le nombre de classes demandé (entre SCHOOL_MIN_SEATS et SCHOOL_MAX_SEATS)."""
    try:
        val = int(str(raw_value).strip())
    except (TypeError, ValueError):
        return None, _(
            "Veuillez saisir un nombre entier de classes compris entre %(min)d et %(max)d.",
            min=SCHOOL_MIN_SEATS,
            max=SCHOOL_MAX_SEATS,
        )
    if val < SCHOOL_MIN_SEATS:
        return None, _(
            "Le Pack Établissement nécessite au minimum %(min)d classes (vous avez saisi %(val)d). Pour moins de %(min)d classes, utilisez la formule individuelle sur la page Tarifs.",
            min=SCHOOL_MIN_SEATS,
            val=val,
        )
    if val > SCHOOL_MAX_SEATS:
        return None, _(
            "Le maximum en ligne est de %(max)d classes. Contactez-nous pour un déploiement académique sur mesure.",
            max=SCHOOL_MAX_SEATS,
        )
    return val, None


def _get_user_membership_for_school(user_id: int, school_id: int) -> SchoolMember | None:
    return SchoolMember.query.filter_by(school_id=school_id, user_id=user_id).first()


def _activate_school_from_checkout_session(session_data: dict, user: User) -> School | None:
    """
    Crée ou met à jour l'entité School à partir d'une Checkout Session Stripe payée (Mode A).
    Idempotent : réutilise l'école si stripe_subscription_id ou school_id est déjà connu.
    """
    metadata = session_data.get("metadata") or {}
    if metadata.get("flow") != "school_pack":
        return None

    customer_id = str(session_data.get("customer")) if session_data.get("customer") else None
    subscription_id = (
        str(session_data.get("subscription")) if session_data.get("subscription") else None
    )

    # Déterminer la quantité de sièges (line_items Stripe prioritaire car adjustable_quantity)
    seats = None
    line_items = session_data.get("line_items")
    if isinstance(line_items, dict):
        items_data = line_items.get("data") or []
        if items_data and items_data[0].get("quantity"):
            seats = int(items_data[0]["quantity"])
    if seats is None and session_data.get("quantity"):
        seats = int(session_data["quantity"])
    if seats is None and metadata.get("seats"):
        seats = _parse_seats(metadata.get("seats"), SCHOOL_MIN_SEATS)
    seats = max(SCHOOL_MIN_SEATS, int(seats or SCHOOL_MIN_SEATS))

    school = None
    if subscription_id:
        school = School.query.filter_by(stripe_subscription_id=subscription_id).first()
    if not school and metadata.get("school_id"):
        try:
            school = db.session.get(School, int(metadata["school_id"]))
        except (ValueError, TypeError):
            school = None

    now = datetime.now(UTC)
    expires_at = now + timedelta(days=365)

    if school is None:
        school = School(
            name=(metadata.get("school_name") or "").strip()
            or f"École de {user.name or user.email}",
            city=(metadata.get("school_city") or "").strip() or None,
            country=(metadata.get("school_country") or "FR").strip().upper()[:10],
            address=(metadata.get("school_address") or "").strip() or None,
            billing_email=(metadata.get("billing_email") or user.email).strip(),
            siret_or_tax_id=(metadata.get("siret_or_tax_id") or "").strip() or None,
            max_seats=seats,
            subscription_expires_at=expires_at,
            stripe_customer_id=customer_id,
            stripe_subscription_id=subscription_id,
            status="active",
            created_by_user_id=user.id,
        )
        db.session.add(school)
        db.session.flush()
    else:
        school.max_seats = seats
        school.status = "active"
        if not school.subscription_expires_at or not school.is_active:
            school.subscription_expires_at = expires_at
        if customer_id:
            school.stripe_customer_id = customer_id
        if subscription_id:
            school.stripe_subscription_id = subscription_id

    # S'assurer que l'acheteur est administrateur/gestionnaire de l'école
    buyer_has_class = str(metadata.get("buyer_has_class", "1")).lower() not in (
        "0",
        "false",
        "no",
    )
    desired_role = "admin" if buyer_has_class else "manager"
    desired_seat = buyer_has_class

    membership = SchoolMember.query.filter_by(
        school_id=school.id, user_id=user.id
    ).first()
    if not membership:
        membership = SchoolMember(
            school_id=school.id,
            user_id=user.id,
            role=desired_role,
            occupies_seat=desired_seat,
            joined_at=now,
        )
        db.session.add(membership)
    elif not membership.is_admin_role:
        membership.role = desired_role
        membership.occupies_seat = desired_seat

    school.grace_reminder_sent = False
    school.renewal_reminder_sent = False
    db.session.commit()
    return school


def transfer_class_library(
    school: School,
    from_user: User,
    to_user: User,
    performed_by: User,
    note: str = "",
) -> dict:
    """
    Transfère les livres (et leurs étiquettes/bacs) de from_user vers to_user
    au sein d'un même établissement, sans transférer aucune donnée personnelle d'élève.
    Enregistre une entrée dans LibraryTransferLog.
    """
    books = Book.query.filter_by(user_id=from_user.id).all()
    if not books:
        return {"books_transferred": 0, "tags_transferred": 0, "log": None}

    book_ids = [b.id for b in books]

    # 1. Nettoyer les emprunts liés aux livres transférés afin qu'aucune donnée
    # d'élève de l'enseignant partant ne fuite vers le compte du successeur.
    Loan.query.filter(Loan.book_id.in_(book_ids)).delete(synchronize_session=False)

    # 2. Réattribuer la propriété des livres au successeur
    for book in books:
        book.user_id = to_user.id

    # 3. Transférer ou fusionner les étiquettes / bacs utilisés sur les livres transférés
    from_tags = Tags.query.filter_by(user_id=from_user.id).all()
    to_tags_by_name = {
        (t.name or "").strip().lower(): t
        for t in Tags.query.filter_by(user_id=to_user.id).all()
    }

    tags_transferred = 0
    for old_tag in from_tags:
        tag_key = (old_tag.name or "").strip().lower()
        existing_dest_tag = to_tags_by_name.get(tag_key)
        if existing_dest_tag is not None:
            # Fusionner vers l'étiquette existante du destinataire sans doublon PK
            links = BookTags.query.filter_by(tag_id=old_tag.id).all()
            for link in links:
                already_linked = BookTags.query.filter_by(
                    book_id=link.book_id, tag_id=existing_dest_tag.id
                ).first()
                if already_linked:
                    db.session.delete(link)
                else:
                    link.tag_id = existing_dest_tag.id
            db.session.flush()
            db.session.delete(old_tag)
            tags_transferred += 1
        else:
            old_tag.user_id = to_user.id
            to_tags_by_name[tag_key] = old_tag
            tags_transferred += 1

    # 4. Journal d'audit de passation de classe
    log_entry = LibraryTransferLog(
        school_id=school.id,
        from_user_id=from_user.id,
        to_user_id=to_user.id,
        performed_by_user_id=performed_by.id,
        from_user_email=from_user.email,
        to_user_email=to_user.email,
        books_transferred=len(books),
        tags_transferred=tags_transferred,
        note=(note or "").strip()[:255] or None,
        transferred_at=datetime.now(UTC),
    )
    db.session.add(log_entry)
    db.session.flush()

    return {
        "books_transferred": len(books),
        "tags_transferred": tags_transferred,
        "log": log_entry,
    }


# =============================================================================
# PHASE 1 : DEVIS / BON DE COMMANDE PDF & DPA RGPD/nLPD
# =============================================================================


@school_bp.route("/school/quote", methods=["GET", "POST"])
@school_bp.route("/schule/angebot", methods=["GET", "POST"])
@school_bp.route("/ecole/devis", methods=["GET", "POST"])
def quote():
    """Formulaire prescripteur générant en 1 clic un Devis / Bon de commande officiel PDF."""
    if request.method == "POST":
        school_name = (request.form.get("school_name") or "").strip()
        school_address = (request.form.get("school_address") or "").strip()
        city = (request.form.get("city") or "").strip()
        country = (request.form.get("country") or "FR").strip().upper()[:10]
        contact_name = (request.form.get("contact_name") or "").strip()
        contact_email = (request.form.get("contact_email") or "").strip()
        siret_or_tax_id = (request.form.get("siret_or_tax_id") or "").strip()
        order_reference = (request.form.get("order_reference") or "").strip()
        seats, seats_error = _validate_seats_strict(request.form.get("seats"))
        currency = "EUR" if (request.form.get("currency") or "EUR").upper() == "EUR" else "CHF"

        if seats_error:
            flash(seats_error, "error")
            return render_template(
                "school/quote.html",
                school_min_seats=SCHOOL_MIN_SEATS,
                school_default_seats=SCHOOL_DEFAULT_SEATS,
                school_max_seats=SCHOOL_MAX_SEATS,
                seat_price_chf=SCHOOL_PRICE_PER_SEAT_CHF,
                seat_price_eur=SCHOOL_PRICE_PER_SEAT_EUR,
                school_countries=SCHOOL_COUNTRIES,
                default_country=get_default_country_for_locale(str(get_locale() or "fr")),
                form_data=request.form,
            )

        if not school_name:
            flash(_("Veuillez renseigner le nom de votre établissement ou mairie."), "error")
            return render_template(
                "school/quote.html",
                school_min_seats=SCHOOL_MIN_SEATS,
                school_default_seats=seats,
                school_max_seats=SCHOOL_MAX_SEATS,
                seat_price_chf=SCHOOL_PRICE_PER_SEAT_CHF,
                seat_price_eur=SCHOOL_PRICE_PER_SEAT_EUR,
                school_countries=SCHOOL_COUNTRIES,
                default_country=get_default_country_for_locale(str(get_locale() or "fr")),
                form_data=request.form,
            )

        requester_name = current_user.name if current_user.is_authenticated else ""
        requester_email = current_user.email if current_user.is_authenticated else ""
        pdf_lang = normalize_pdf_lang(request.form.get("lang") or str(get_locale() or "fr"))

        pdf_bytes = generate_school_quote_pdf(
            school_name=school_name,
            seats=seats,
            currency=currency,
            school_address=school_address,
            city=city,
            country=country,
            contact_name=contact_name,
            contact_email=contact_email,
            siret_or_tax_id=siret_or_tax_id,
            order_reference=order_reference,
            requester_name=requester_name,
            requester_email=requester_email,
            lang=pdf_lang,
        )

        quote_prefix = {"fr": "Devis", "en": "Quote", "de": "Offerte"}[pdf_lang]
        classes_unit = {"fr": "classes", "en": "classes", "de": "Klassen"}[pdf_lang]
        filename = (
            f"{quote_prefix}_LivresEnClasse_{_slugify_filename(school_name)}_{seats}_{classes_unit}.pdf"
        )
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Cache-Control": "no-store",
            },
        )

    default_seats = _parse_seats(request.args.get("seats"), SCHOOL_DEFAULT_SEATS)
    return render_template(
        "school/quote.html",
        school_min_seats=SCHOOL_MIN_SEATS,
        school_default_seats=default_seats,
        school_max_seats=SCHOOL_MAX_SEATS,
        seat_price_chf=SCHOOL_PRICE_PER_SEAT_CHF,
        seat_price_eur=SCHOOL_PRICE_PER_SEAT_EUR,
        school_countries=SCHOOL_COUNTRIES,
        default_country=get_default_country_for_locale(str(get_locale() or "fr")),
        form_data={},
    )


@school_bp.route("/school/dpa", methods=["GET"])
@school_bp.route("/schule/avv", methods=["GET"])
@school_bp.route("/ecole/dpa", methods=["GET"])
def dpa():
    """Page de réassurance institutionnelle RGPD & nLPD avec téléchargement du DPA PDF."""
    return render_template(
        "school/dpa.html",
        school_countries=SCHOOL_COUNTRIES,
        default_country=get_default_country_for_locale(str(get_locale() or "fr")),
    )


@school_bp.route("/school/dpa/pdf", methods=["GET", "POST"])
@school_bp.route("/schule/avv/pdf", methods=["GET", "POST"])
@school_bp.route("/ecole/dpa/pdf", methods=["GET", "POST"])
def dpa_pdf():
    """Télécharge l'Accord de Sous-Traitance (DPA) conforme RGPD & nLPD au format PDF."""
    source = request.form if request.method == "POST" else request.args
    school_name = (source.get("school_name") or "").strip()
    school_address = (source.get("school_address") or "").strip()
    country = (source.get("country") or "FR").strip().upper()[:10]
    pdf_lang = normalize_pdf_lang(source.get("lang") or str(get_locale() or "fr"))

    pdf_bytes = generate_dpa_pdf(
        school_name=school_name,
        school_address=school_address,
        country=country,
        lang=pdf_lang,
    )
    suffix = f"_{_slugify_filename(school_name)}" if school_name else ""
    dpa_prefix = {
        "fr": "DPA_LivresEnClasse_RGPD_nLPD",
        "en": "DPA_LivresEnClasse_GDPR_FADP",
        "de": "AVV_LivresEnClasse_DSGVO_DSG",
    }[pdf_lang]
    filename = f"{dpa_prefix}{suffix}.pdf"
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


# =============================================================================
# PHASE 4 : COMMANDE PACK ÉTABLISSEMENT (CB ADJUSTABLE_QUANTITY & FACTURE 30J)
# =============================================================================


@school_bp.route("/school/order", methods=["GET"])
@school_bp.route("/schule/bestellen", methods=["GET"])
@school_bp.route("/ecole/commander", methods=["GET"])
def order():
    """Page de commande Pack Établissement : Mode A (CB) ou Mode B (Facture administrative 30j)."""
    default_seats = _parse_seats(request.args.get("seats"), SCHOOL_DEFAULT_SEATS)
    selected_currency = (
        "CHF" if (request.args.get("currency") or "").upper() == "CHF" else "EUR"
    )
    selected_buyer_role = (
        "manager"
        if (request.args.get("buyer_role") or "").strip().lower() == "manager"
        else "admin"
    )
    existing_school = None
    if current_user.is_authenticated:
        membership = current_user.primary_school_membership
        if membership and membership.is_admin_role:
            existing_school = membership.school

    return render_template(
        "school/order.html",
        school_min_seats=SCHOOL_MIN_SEATS,
        school_default_seats=default_seats,
        school_max_seats=SCHOOL_MAX_SEATS,
        selected_currency=selected_currency,
        selected_buyer_role=selected_buyer_role,
        seat_price_chf=SCHOOL_PRICE_PER_SEAT_CHF,
        seat_price_eur=SCHOOL_PRICE_PER_SEAT_EUR,
        grace_days=SCHOOL_GRACE_PERIOD_DAYS,
        school_countries=SCHOOL_COUNTRIES,
        default_country=get_default_country_for_locale(str(get_locale() or "fr")),
        existing_school=existing_school,
    )


@school_bp.route("/school/checkout", methods=["POST"])
@school_bp.route("/ecole/checkout", methods=["POST"])
@login_required
def checkout():
    """Mode A : Crée une session Stripe Checkout multi-classes avec adjustable_quantity."""
    school_name = (request.form.get("school_name") or "").strip()
    city = (request.form.get("city") or "").strip()
    country = (request.form.get("country") or "FR").strip().upper()[:10]
    school_address = (request.form.get("school_address") or "").strip()
    seats, seats_error = _validate_seats_strict(request.form.get("seats"))
    currency = (
        "eur"
        if (request.form.get("currency") or DEFAULT_CURRENCY).upper() == "EUR"
        else "chf"
    )
    buyer_role_choice = (request.form.get("buyer_role") or "admin").strip().lower()
    buyer_has_class = buyer_role_choice != "manager"
    school_id_raw = request.form.get("school_id")
    accept_terms = request.form.get("accept_terms") == "1"

    if seats_error:
        flash(seats_error, "error")
        return redirect(
            url_for(
                "school.order",
                seats=SCHOOL_MIN_SEATS,
                currency=currency.upper(),
                buyer_role=buyer_role_choice,
            )
        )

    if not accept_terms:
        flash(
            _(
                "Veuillez confirmer votre habilitation et accepter les CGV ainsi que l'Accord de Sous-Traitance (DPA) avant de continuer."
            ),
            "error",
        )
        return redirect(
            url_for(
                "school.order",
                seats=seats,
                currency=currency.upper(),
                buyer_role=buyer_role_choice,
            )
        )

    if not school_name:
        flash(_("Veuillez renseigner le nom de votre établissement."), "error")
        return redirect(url_for("school.order", seats=seats))

    stripe_secret = os.getenv("STRIPE_SECRET_KEY")
    if not stripe_secret:
        logger.warning("STRIPE_SECRET_KEY non configurée pour checkout Pack Établissement.")
        flash(
            _(
                "Le service de paiement Stripe est en cours de configuration. Contactez l'administrateur."
            ),
            "info",
        )
        return redirect(url_for("school.order", seats=seats))

    stripe.api_key = stripe_secret
    unit_amount = int(get_school_seat_price(currency.upper()) * 100)

    price_id = (
        os.getenv(f"STRIPE_PRICE_ID_SCHOOL_SEAT_{currency.upper()}")
        or os.getenv("STRIPE_PRICE_ID_SCHOOL_SEAT")
    )

    metadata = {
        "flow": "school_pack",
        "user_id": str(current_user.id),
        "school_name": school_name,
        "school_city": city,
        "school_country": country,
        "school_address": school_address,
        "seats": str(seats),
        "currency": currency.upper(),
        "buyer_has_class": "1" if buyer_has_class else "0",
    }
    if school_id_raw:
        # Vérifier que l'utilisateur est bien admin/gestionnaire de l'école ciblée
        try:
            sid = int(school_id_raw)
            m = _get_user_membership_for_school(current_user.id, sid)
            if m and m.is_admin_role:
                metadata["school_id"] = str(sid)
        except (TypeError, ValueError):
            pass

    if price_id:
        line_item = {
            "price": price_id,
            "quantity": seats,
            "adjustable_quantity": {
                "enabled": True,
                "minimum": SCHOOL_MIN_SEATS,
                "maximum": SCHOOL_MAX_SEATS,
            },
        }
    else:
        line_item = {
            "price_data": {
                "currency": currency,
                "product_data": {
                    "name": "Licence Établissement — Livres en Classe (par classe / an)",
                    "description": f"Pack Établissement pour {school_name} — accès Premium illimité par classe.",
                },
                "unit_amount": unit_amount,
                "recurring": {"interval": "year"},
            },
            "quantity": seats,
            "adjustable_quantity": {
                "enabled": True,
                "minimum": SCHOOL_MIN_SEATS,
                "maximum": SCHOOL_MAX_SEATS,
            },
        }

    checkout_params = {
        "mode": "subscription",
        "allow_promotion_codes": True,
        "client_reference_id": str(current_user.id),
        "tax_id_collection": {"enabled": True},
        "line_items": [line_item],
        "metadata": metadata,
        "subscription_data": {
            "metadata": {
                "flow": "school_pack",
                "user_id": str(current_user.id),
                "school_name": school_name,
            }
        },
        "success_url": url_for("school.checkout_success", _external=True)
        + "?session_id={CHECKOUT_SESSION_ID}",
        "cancel_url": url_for("school.order", seats=seats, _external=True),
    }

    # Créer un client Stripe dédié à l'établissement pour isoler sa facturation
    try:
        cust = stripe.Customer.create(
            name=school_name,
            email=current_user.email,
            metadata={
                "flow": "school_pack",
                "user_id": str(current_user.id),
                "school_name": school_name,
            },
        )
        checkout_params["customer"] = cust.id
        checkout_params["customer_update"] = {"name": "auto", "address": "auto"}
    except Exception as cust_err:  # noqa: BLE001
        logger.warning("Erreur création client Stripe école : %s", cust_err)
        checkout_params["customer_email"] = current_user.email

    try:
        checkout_session = stripe.checkout.Session.create(**checkout_params)
        return redirect(checkout_session.url, code=303)
    except Exception as exc:
        if current_app.testing:
            logger.warning("Erreur simulée checkout Pack Établissement : %s", exc)
        else:
            logger.exception("Erreur création session Stripe Pack Établissement")
        flash(
            _(
                "Une erreur est survenue lors de l'accès au paiement Stripe. Veuillez réessayer."
            ),
            "error",
        )
        return redirect(url_for("school.order", seats=seats))


@school_bp.route("/school/checkout/success", methods=["GET"])
@school_bp.route("/ecole/checkout/succes", methods=["GET"])
@login_required
def checkout_success():
    """Synchronise la création de l'établissement au retour de Stripe Checkout."""
    session_id = request.args.get("session_id")
    if session_id and os.getenv("STRIPE_SECRET_KEY"):
        try:
            stripe.api_key = os.getenv("STRIPE_SECRET_KEY")
            st_session = stripe.checkout.Session.retrieve(
                session_id, expand=["line_items"]
            )
            session_data = (
                st_session.to_dict() if hasattr(st_session, "to_dict") else st_session
            )
            session_user_id = session_data.get("client_reference_id") or (
                session_data.get("metadata") or {}
            ).get("user_id")
            if str(session_user_id) != str(current_user.id):
                flash(_("Session de paiement invalide ou expirée."), "error")
                return redirect(url_for("main.dashboard"))

            if (
                session_data.get("payment_status") == "paid"
                or session_data.get("status") == "complete"
            ):
                school = _activate_school_from_checkout_session(
                    session_data, current_user
                )
                if school:
                    flash(
                        _(
                            "Félicitations ! Votre Pack Établissement « %(name)s » (%(seats)d licences) est actif.",
                            name=school.name,
                            seats=school.max_seats,
                        ),
                        "success",
                    )
                    return redirect(url_for("school.dashboard", school_id=school.id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Erreur sync checkout_success Pack Établissement : %s", exc)

    return redirect(url_for("school.dashboard"))


@school_bp.route("/school/invoice", methods=["POST"])
@school_bp.route("/ecole/facture", methods=["POST"])
@login_required
def create_invoice():
    """
    Mode B : Facturation administrative multi-classes (Virement SEPA / Mandat / Chorus Pro).
    Débloque immédiatement l'établissement et ses N licences pour 30 jours (Grace Period),
    puis prolonge pour 365 jours complets à réception du règlement (webhook invoice.paid).
    """
    school_name = (request.form.get("school_name") or "").strip()
    city = (request.form.get("city") or "").strip()
    country = (request.form.get("country") or "FR").strip().upper()[:10]
    school_address = (request.form.get("school_address") or "").strip()
    school_billing_email = (request.form.get("school_billing_email") or "").strip()
    siret_or_tax_id = (request.form.get("siret_or_tax_id") or "").strip()
    order_reference = (request.form.get("order_reference") or "").strip()
    seats, seats_error = _validate_seats_strict(request.form.get("seats"))
    currency_upper = (
        "EUR"
        if (request.form.get("country_currency") or "EUR").upper() == "EUR"
        else "CHF"
    )
    currency = currency_upper.lower()
    buyer_role_choice = (request.form.get("buyer_role") or "admin").strip().lower()
    buyer_has_class = buyer_role_choice != "manager"
    school_id_raw = request.form.get("school_id")
    accept_terms = request.form.get("accept_terms") == "1"

    if seats_error:
        flash(seats_error, "error")
        return redirect(
            url_for(
                "school.order",
                seats=SCHOOL_MIN_SEATS,
                currency=currency_upper,
                buyer_role=buyer_role_choice,
            )
        )

    if not accept_terms:
        flash(
            _(
                "Veuillez confirmer votre habilitation et accepter les CGV ainsi que l'Accord de Sous-Traitance (DPA) avant de continuer."
            ),
            "error",
        )
        return redirect(
            url_for(
                "school.order",
                seats=seats,
                currency=currency_upper,
                buyer_role=buyer_role_choice,
            )
        )

    if not school_name or not school_address or not school_billing_email:
        flash(
            _(
                "Veuillez renseigner le nom de l'établissement, son adresse complète et l'e-mail de facturation."
            ),
            "error",
        )
        return redirect(url_for("school.order", seats=seats))

    # Vérifier si on renouvelle / étend une école existante dont l'utilisateur est admin/gestionnaire
    school = None
    if school_id_raw:
        try:
            sid = int(school_id_raw)
            m = _get_user_membership_for_school(current_user.id, sid)
            if m and m.is_admin_role:
                school = db.session.get(School, sid)
        except (TypeError, ValueError):
            school = None

    # Anti-doublon : empêcher l'émission de 2 factures administratives en attente simultanées
    if school is not None:
        existing_pending_inv = SchoolInvoice.query.filter_by(
            school_id=school.id, status="pending"
        ).first()
        if existing_pending_inv:
            flash(
                _(
                    "Une facture administrative est déjà en attente de règlement pour cet établissement."
                ),
                "warning",
            )
            return redirect(url_for("school.dashboard", school_id=school.id))
    else:
        existing_user_pending = SchoolInvoice.query.filter(
            SchoolInvoice.user_id == current_user.id,
            SchoolInvoice.school_id.isnot(None),
            SchoolInvoice.status == "pending",
        ).first()
        if existing_user_pending:
            flash(
                _(
                    "Une facture Pack Établissement est déjà en cours de règlement pour votre compte."
                ),
                "warning",
            )
            return redirect(
                url_for("school.dashboard", school_id=existing_user_pending.school_id)
            )

    stripe_secret = os.getenv("STRIPE_SECRET_KEY")
    if not stripe_secret:
        logger.warning("STRIPE_SECRET_KEY non configurée pour facture Pack Établissement.")
        flash(
            _(
                "Le service de facturation Stripe est en cours de configuration. Contactez l'administrateur."
            ),
            "info",
        )
        return redirect(url_for("school.order", seats=seats))

    stripe.api_key = stripe_secret
    total_amount = get_school_total_price(seats, currency_upper)
    unit_amount_cents = round(total_amount * 100)

    try:
        # 1. Créer le client Stripe pour l'établissement
        customer = stripe.Customer.create(
            name=school_name,
            email=school_billing_email,
            address={"line1": school_address, "city": city, "country": country[:2]},
            metadata={
                "user_id": str(current_user.id),
                "school_name": school_name,
                "seats": str(seats),
                "flow": "school_pack_invoice",
                "siret_or_tax_id": siret_or_tax_id,
            },
        )

        if siret_or_tax_id:
            clean_tax = siret_or_tax_id.strip().replace(" ", "").upper()
            try:
                stripe.Customer.create_tax_id(customer.id, value=clean_tax)
            except Exception as tax_err:  # noqa: BLE001
                logger.info("Tax ID informel/SIRET pour école : %s", tax_err)

        # 2. Créer la facture Stripe Invoicing (échéance 30j)
        tax_footer = get_stripe_tax_notice(currency_upper)
        invoice_params = {
            "customer": customer.id,
            "currency": currency,
            "collection_method": "send_invoice",
            "days_until_due": SCHOOL_GRACE_PERIOD_DAYS,
            "auto_advance": True,
            "footer": tax_footer,
            "metadata": {
                "user_id": str(current_user.id),
                "school_name": school_name,
                "seats": str(seats),
                "flow": "school_pack_invoice",
            },
            "payment_settings": {
                "payment_method_types": ["card", "customer_balance"],
            },
        }
        custom_fields = []
        if siret_or_tax_id:
            custom_fields.append({"name": "SIRET / IDE / TVA", "value": siret_or_tax_id[:30]})
        if order_reference:
            custom_fields.append({"name": "Bon de commande", "value": order_reference[:30]})
        if custom_fields:
            invoice_params["custom_fields"] = custom_fields

        try:
            created_inv = stripe.Invoice.create(**invoice_params)
        except Exception as pay_err:  # noqa: BLE001
            logger.warning("Fallback facture Pack École sans payment_settings : %s", pay_err)
            invoice_params.pop("payment_settings", None)
            created_inv = stripe.Invoice.create(**invoice_params)

        # 3. Ligne de facture multi-classes
        seat_price = get_school_seat_price(currency_upper)
        item_description = (
            f"Pack Établissement Livres en Classe — {seats} licences annuelles "
            f"({seat_price:.2f} {currency_upper} HT / classe / an)"
        )
        if order_reference:
            item_description += f" [Réf: {order_reference}]"

        stripe.InvoiceItem.create(
            customer=customer.id,
            invoice=created_inv.id,
            amount=unit_amount_cents,
            currency=currency,
            description=item_description,
            metadata={
                "user_id": str(current_user.id),
                "school_name": school_name,
                "seats": str(seats),
            },
        )

        # 4. Finaliser & envoyer la facture
        try:
            finalized_inv = stripe.Invoice.finalize_invoice(created_inv.id)
        except Exception:  # noqa: BLE001
            finalized_inv = stripe.Invoice.retrieve(created_inv.id)

        try:
            stripe.Invoice.send_invoice(finalized_inv.id)
        except Exception as send_err:  # noqa: BLE001
            logger.warning("Envoi Stripe send_invoice Pack École échoué : %s", send_err)

        # 5. Créer ou mettre à jour l'entité School avec accès anticipé immédiat (30j)
        now = datetime.now(UTC)
        due_date = now + timedelta(days=SCHOOL_GRACE_PERIOD_DAYS)

        if school is None:
            school = School(
                name=school_name,
                city=city or None,
                country=country,
                address=school_address,
                billing_email=school_billing_email,
                siret_or_tax_id=siret_or_tax_id or None,
                max_seats=seats,
                subscription_expires_at=due_date,
                stripe_customer_id=customer.id,
                status="trial",
                created_by_user_id=current_user.id,
            )
            db.session.add(school)
            db.session.flush()
        else:
            school.name = school_name
            school.city = city or school.city
            school.country = country or school.country
            school.address = school_address
            school.billing_email = school_billing_email
            if siret_or_tax_id:
                school.siret_or_tax_id = siret_or_tax_id
            school.max_seats = max(school.max_seats, seats)
            school.stripe_customer_id = customer.id
            if not school.is_active:
                school.status = "trial"
                school.subscription_expires_at = due_date

        # Rattacher l'initiateur comme administrateur ou gestionnaire sans classe
        existing_member = SchoolMember.query.filter_by(
            school_id=school.id, user_id=current_user.id
        ).first()
        if not existing_member:
            db.session.add(
                SchoolMember(
                    school_id=school.id,
                    user_id=current_user.id,
                    role="admin" if buyer_has_class else "manager",
                    occupies_seat=buyer_has_class,
                    joined_at=now,
                )
            )

        # 6. Enregistrer SchoolInvoice liée à l'école
        hosted_url = getattr(finalized_inv, "hosted_invoice_url", None)
        pdf_url = getattr(finalized_inv, "invoice_pdf", None)

        school_inv = SchoolInvoice(
            user_id=current_user.id,
            school_id=school.id,
            seats=seats,
            stripe_invoice_id=finalized_inv.id,
            stripe_customer_id=customer.id,
            school_name=school_name,
            school_address=school_address,
            school_billing_email=school_billing_email,
            siret_or_tax_id=siret_or_tax_id,
            order_reference=order_reference,
            amount=total_amount,
            currency=currency_upper,
            status="pending",
            hosted_invoice_url=hosted_url,
            invoice_pdf_url=pdf_url,
            due_at=due_date,
            created_at=now,
        )
        db.session.add(school_inv)
        db.session.commit()

        # Email de confirmation (réutilise le flux existant de subscription.py)
        from .subscription import _send_school_invoice_created_email

        _send_school_invoice_created_email(current_user, school_inv)

        flash(
            _(
                "Facture administrative générée ! Votre établissement « %(name)s » et ses %(seats)d licences sont débloqués immédiatement pour 30 jours.",
                name=school.name,
                seats=school.max_seats,
            ),
            "success",
        )
        return redirect(url_for("school.dashboard", school_id=school.id))

    except Exception as exc:
        if current_app.testing:
            logger.warning("Erreur simulée facture Pack Établissement : %s", exc)
        else:
            logger.exception("Erreur création facture Pack Établissement Stripe")
        db.session.rollback()
        flash(
            _(
                "Une erreur est survenue lors de la génération de la facture établissement. Veuillez réessayer."
            ),
            "error",
        )
        return redirect(url_for("school.order", seats=seats))


@school_bp.route("/school/<int:school_id>/portal", methods=["POST"])
@school_bp.route("/ecole/<int:school_id>/portail", methods=["POST"])
@login_required
def portal(school_id: int):
    """Redirige le directeur vers le Stripe Customer Portal pour ajuster ses licences ou factures."""
    membership = _get_user_membership_for_school(current_user.id, school_id)
    if not membership or not membership.is_admin_role:
        flash(_("Accès réservé au directeur ou référent de l'établissement."), "error")
        return redirect(url_for("school.dashboard"))

    school = db.session.get(School, school_id)
    stripe_secret = os.getenv("STRIPE_SECRET_KEY")
    if not school or not school.stripe_customer_id or not stripe_secret:
        flash(
            _("Aucun portail de facturation Stripe n'est associé à cet établissement."),
            "info",
        )
        return redirect(url_for("school.dashboard", school_id=school_id))

    stripe.api_key = stripe_secret
    try:
        portal_session = stripe.billing_portal.Session.create(
            customer=school.stripe_customer_id,
            return_url=url_for("school.dashboard", school_id=school.id, _external=True),
        )
        return redirect(portal_session.url, code=303)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Erreur ouverture portail Stripe école %s : %s", school_id, exc)
        flash(
            _("Impossible d'ouvrir le portail de facturation pour le moment."),
            "error",
        )
        return redirect(url_for("school.dashboard", school_id=school_id))


# =============================================================================
# PHASE 3 : ESPACE "MON ÉCOLE & LICENCES" (DASHBOARD, SIÈGES & INVITATIONS)
# =============================================================================


@school_bp.route("/school/dashboard", methods=["GET"])
@school_bp.route("/schule/dashboard", methods=["GET"])
@school_bp.route("/ecole/tableau-de-bord", methods=["GET"])
@login_required
def dashboard():
    """Tableau de bord Mon École & Licences (complet pour les admins, simplifié pour les enseignants)."""
    memberships = SchoolMember.query.filter_by(user_id=current_user.id).all()
    if not memberships:
        flash(
            _(
                "Vous n'êtes rattaché(e) à aucun établissement pour le moment. Découvrez le Pack Établissement !"
            ),
            "info",
        )
        return redirect(url_for("school.order"))

    requested_school_id = request.args.get("school_id", type=int)
    active_membership = None
    if requested_school_id:
        active_membership = next(
            (m for m in memberships if m.school_id == requested_school_id), None
        )
    if active_membership is None:
        active_membership = current_user.primary_school_membership or memberships[0]

    school = active_membership.school
    is_admin = active_membership.is_admin_role

    # Statistiques agrégées de l'établissement (zéro donnée nominative d'élève — 100% RGPD)
    member_user_ids = [m.user_id for m in school.members]
    book_counts = {}
    student_counts = {}
    loan_counts = {}
    active_loan_counts = {}
    active_loans_total = 0
    year_loans_total = 0
    today = date.today()
    school_year_start = (
        date(today.year, 8, 1) if today.month >= 8 else date(today.year - 1, 8, 1)
    )
    if member_user_ids:
        book_counts = dict(
            db.session.query(Book.user_id, func.count(Book.id))
            .filter(Book.user_id.in_(member_user_ids))
            .group_by(Book.user_id)
            .all()
        )
        student_counts = dict(
            db.session.query(Student.user_id, func.count(Student.id))
            .filter(
                Student.user_id.in_(member_user_ids),
                Student.is_archived.is_(False),
            )
            .group_by(Student.user_id)
            .all()
        )
        loan_counts = dict(
            db.session.query(Book.user_id, func.count(Loan.id))
            .join(Loan, Loan.book_id == Book.id)
            .filter(Book.user_id.in_(member_user_ids))
            .group_by(Book.user_id)
            .all()
        )
        active_loan_counts = dict(
            db.session.query(Book.user_id, func.count(Loan.id))
            .join(Loan, Loan.book_id == Book.id)
            .filter(
                Book.user_id.in_(member_user_ids),
                Loan.date_return.is_(None),
            )
            .group_by(Book.user_id)
            .all()
        )
        active_loans_total = sum(active_loan_counts.values())
        year_loans_total = (
            db.session.query(func.count(Loan.id))
            .join(Book, Loan.book_id == Book.id)
            .filter(
                Book.user_id.in_(member_user_ids),
                Loan.date_loan >= school_year_start,
            )
            .scalar()
            or 0
        )

    school_stats = {
        "total_books": sum(book_counts.values()),
        "total_students": sum(student_counts.values()),
        "total_loans": sum(loan_counts.values()),
        "active_loans": active_loans_total,
        "year_loans": year_loans_total,
    }

    pending_invitations = school.pending_invitations
    transfer_logs = school.transfer_logs[:20]

    return render_template(
        "school/dashboard.html",
        school=school,
        membership=active_membership,
        all_memberships=memberships,
        is_admin=is_admin,
        book_counts=book_counts,
        student_counts=student_counts,
        loan_counts=loan_counts,
        active_loan_counts=active_loan_counts,
        school_stats=school_stats,
        pending_invitations=pending_invitations,
        transfer_logs=transfer_logs,
        seat_price_chf=SCHOOL_PRICE_PER_SEAT_CHF,
        seat_price_eur=SCHOOL_PRICE_PER_SEAT_EUR,
    )


@school_bp.route("/school/<int:school_id>/invite", methods=["POST"])
@school_bp.route("/ecole/<int:school_id>/inviter", methods=["POST"])
@login_required
def invite_member(school_id: int):
    """Rattache un ou plusieurs enseignants existants ou envoie des invitations sécurisées (unitaire ou en masse)."""
    membership = _get_user_membership_for_school(current_user.id, school_id)
    if not membership or not membership.is_admin_role:
        flash(_("Action réservée au directeur ou référent de l'établissement."), "error")
        return redirect(url_for("school.dashboard"))

    school = db.session.get(School, school_id)
    if not school:
        flash(_("Établissement introuvable."), "error")
        return redirect(url_for("school.dashboard"))

    if not school.is_active:
        flash(
            _(
                "La licence de l'établissement a expiré. Renouvelez votre abonnement pour attribuer de nouveaux sièges."
            ),
            "warning",
        )
        return redirect(url_for("school.dashboard", school_id=school.id))

    raw_input = request.form.get("emails") or request.form.get("email") or ""
    tokens = [tok.strip().lower() for tok in re.split(r"[,;\s\r\n]+", raw_input) if tok.strip()]
    # Dédupliquer tout en conservant l'ordre
    unique_emails = list(dict.fromkeys(tokens))

    role = (request.form.get("role") or "teacher").strip().lower()
    if role not in ("teacher", "admin", "manager"):
        role = "teacher"
    needs_seat = role != "manager"

    if not unique_emails:
        flash(_("Veuillez saisir une adresse e-mail valide."), "error")
        return redirect(url_for("school.dashboard", school_id=school.id))

    # --- Traitement unitaire (1 seul e-mail) : messages détaillés classiques ---
    if len(unique_emails) == 1:
        email = unique_emails[0]
        if not EMAIL_REGEX.match(email):
            flash(_("Veuillez saisir une adresse e-mail valide."), "error")
            return redirect(url_for("school.dashboard", school_id=school.id))

        existing_user = User.query.filter(func.lower(User.email) == email).first()
        if existing_user:
            already_member = SchoolMember.query.filter_by(
                school_id=school.id, user_id=existing_user.id
            ).first()
            if already_member:
                flash(
                    _("Cet enseignant fait déjà partie de votre établissement."),
                    "info",
                )
                return redirect(url_for("school.dashboard", school_id=school.id))

            matching_pending_inv = (
                SchoolInvitation.query.filter(
                    SchoolInvitation.school_id == school.id,
                    func.lower(SchoolInvitation.email) == email,
                    SchoolInvitation.accepted_at.is_(None),
                )
                .order_by(SchoolInvitation.created_at.desc())
                .first()
            )
            has_reserved_slot = bool(
                matching_pending_inv
                and matching_pending_inv.is_pending
                and matching_pending_inv.role != "manager"
            )

            if (
                needs_seat
                and not has_reserved_slot
                and school.available_seats_for_invite <= 0
            ):
                flash(
                    _(
                        "Toutes les licences disponibles (%(used)d/%(max)d) sont utilisées ou réservées par des invitations en attente. Libérez un siège ou ajoutez des classes.",
                        used=school.used_seats + school.pending_invitations_count,
                        max=school.max_seats,
                    ),
                    "warning",
                )
                return redirect(url_for("school.dashboard", school_id=school.id))

            if needs_seat and school.available_seats <= 0:
                flash(
                    _(
                        "Aucun siège libre disponible (%(used)d/%(max)d). Libérez une licence ou ajoutez des classes.",
                        used=school.used_seats,
                        max=school.max_seats,
                    ),
                    "warning",
                )
                return redirect(url_for("school.dashboard", school_id=school.id))

            now = datetime.now(UTC)
            db.session.add(
                SchoolMember(
                    school_id=school.id,
                    user_id=existing_user.id,
                    role=role,
                    occupies_seat=needs_seat,
                    joined_at=now,
                )
            )
            if matching_pending_inv and matching_pending_inv.accepted_at is None:
                matching_pending_inv.accepted_at = now
            db.session.commit()

            try:
                send_email_school_member_added(existing_user, school, current_user)
            except Exception as mail_err:  # noqa: BLE001
                logger.warning("Erreur envoi email ajout membre école : %s", mail_err)

            flash(
                _(
                    "%(email)s a été rattaché(e) à %(school)s et bénéficie immédiatement du statut Premium !",
                    email=existing_user.email,
                    school=school.name,
                ),
                "success",
            )
            return redirect(url_for("school.dashboard", school_id=school.id))

        existing_pending = next(
            (inv for inv in school.pending_invitations if inv.email.lower() == email),
            None,
        )
        if existing_pending:
            flash(
                _(
                    "Une invitation est déjà en attente pour %(email)s. Vous pouvez la renvoyer depuis la liste ci-dessous.",
                    email=email,
                ),
                "info",
            )
            return redirect(url_for("school.dashboard", school_id=school.id))

        if needs_seat and school.available_seats_for_invite <= 0:
            flash(
                _(
                    "Toutes vos licences (%(max)d) sont occupées ou réservées par des invitations en attente. Libérez un siège, annulez une invitation ou ajoutez des classes.",
                    max=school.max_seats,
                ),
                "warning",
            )
            return redirect(url_for("school.dashboard", school_id=school.id))

        now = datetime.now(UTC)
        token = SchoolInvitation.generate_token(
            school_id=school.id,
            email=email,
            secret_key=current_app.config.get("SECRET_KEY"),
        )
        invitation = SchoolInvitation(
            school_id=school.id,
            email=email,
            token=token,
            role=role,
            invited_by_user_id=current_user.id,
            expires_at=now + timedelta(days=SCHOOL_INVITATION_EXPIRY_DAYS),
            created_at=now,
        )
        db.session.add(invitation)
        db.session.commit()

        try:
            send_email_school_invitation(invitation, school, current_user)
        except Exception as mail_err:  # noqa: BLE001
            logger.warning("Erreur envoi email invitation école : %s", mail_err)

        flash(
            _(
                "Invitation envoyée à %(email)s. Son compte passera automatiquement en Premium dès l'inscription.",
                email=email,
            ),
            "success",
        )
        return redirect(url_for("school.dashboard", school_id=school.id))

    # --- Traitement en masse (multi-e-mails) ---
    now = datetime.now(UTC)
    attached_users = []
    created_invitations = []
    already_members = 0
    already_invited = 0
    skipped_no_seat = 0
    invalid_count = 0

    seats_left = school.available_seats
    invite_slots_left = school.available_seats_for_invite
    pending_emails = {inv.email.lower() for inv in school.pending_invitations}

    for email in unique_emails:
        if not EMAIL_REGEX.match(email):
            invalid_count += 1
            continue

        existing_user = User.query.filter(func.lower(User.email) == email).first()
        if existing_user:
            if SchoolMember.query.filter_by(
                school_id=school.id, user_id=existing_user.id
            ).first():
                already_members += 1
                continue

            matching_pending_inv = (
                SchoolInvitation.query.filter(
                    SchoolInvitation.school_id == school.id,
                    func.lower(SchoolInvitation.email) == email,
                    SchoolInvitation.accepted_at.is_(None),
                )
                .order_by(SchoolInvitation.created_at.desc())
                .first()
            )
            has_reserved_slot = bool(
                matching_pending_inv
                and matching_pending_inv.is_pending
                and matching_pending_inv.role != "manager"
            )
            if needs_seat and (
                seats_left <= 0
                or (not has_reserved_slot and invite_slots_left <= 0)
            ):
                skipped_no_seat += 1
                continue

            db.session.add(
                SchoolMember(
                    school_id=school.id,
                    user_id=existing_user.id,
                    role=role,
                    occupies_seat=needs_seat,
                    joined_at=now,
                )
            )
            if matching_pending_inv and matching_pending_inv.accepted_at is None:
                matching_pending_inv.accepted_at = now
            if needs_seat:
                seats_left -= 1
                if not has_reserved_slot:
                    invite_slots_left -= 1
            elif has_reserved_slot:
                invite_slots_left += 1
            pending_emails.discard(email)
            db.session.flush()
            attached_users.append(existing_user)
            continue

        if email in pending_emails:
            already_invited += 1
            continue

        if needs_seat and invite_slots_left <= 0:
            skipped_no_seat += 1
            continue

        token = SchoolInvitation.generate_token(
            school_id=school.id,
            email=email,
            secret_key=current_app.config.get("SECRET_KEY"),
        )
        inv = SchoolInvitation(
            school_id=school.id,
            email=email,
            token=token,
            role=role,
            invited_by_user_id=current_user.id,
            expires_at=now + timedelta(days=SCHOOL_INVITATION_EXPIRY_DAYS),
            created_at=now,
        )
        db.session.add(inv)
        if needs_seat:
            invite_slots_left -= 1
        pending_emails.add(email)
        db.session.flush()
        created_invitations.append(inv)

    db.session.commit()

    for u in attached_users:
        try:
            send_email_school_member_added(u, school, current_user)
        except Exception as mail_err:  # noqa: BLE001
            logger.warning("Erreur envoi email ajout en masse : %s", mail_err)

    for inv in created_invitations:
        try:
            send_email_school_invitation(inv, school, current_user)
        except Exception as mail_err:  # noqa: BLE001
            logger.warning("Erreur envoi email invitation en masse : %s", mail_err)

    summary_parts = []
    if attached_users:
        summary_parts.append(
            _("%(n)d compte(s) existant(s) rattaché(s)", n=len(attached_users))
        )
    if created_invitations:
        summary_parts.append(
            _("%(n)d invitation(s) envoyée(s)", n=len(created_invitations))
        )
    if already_members:
        summary_parts.append(_("%(n)d déjà membre(s)", n=already_members))
    if already_invited:
        summary_parts.append(_("%(n)d déjà invité(s)", n=already_invited))
    if skipped_no_seat:
        summary_parts.append(_("%(n)d ignoré(s) faute de siège", n=skipped_no_seat))
    if invalid_count:
        summary_parts.append(_("%(n)d adresse(s) invalide(s)", n=invalid_count))

    category = "success" if (attached_users or created_invitations) else "warning"
    flash(
        _("Import d'invitations terminé : %(summary)s.", summary=" • ".join(summary_parts)),
        category,
    )
    return redirect(url_for("school.dashboard", school_id=school.id))


@school_bp.route("/school/<int:school_id>/members/<int:member_id>/remove", methods=["POST"])
@school_bp.route("/ecole/<int:school_id>/membres/<int:member_id>/liberer", methods=["POST"])
@login_required
def remove_member(school_id: int, member_id: int):
    """Libère instantanément le siège d'un enseignant sans supprimer ses données personnelles."""
    membership = _get_user_membership_for_school(current_user.id, school_id)
    if not membership or not membership.is_admin_role:
        flash(_("Action réservée au directeur ou référent de l'établissement."), "error")
        return redirect(url_for("school.dashboard"))

    school = db.session.get(School, school_id)
    target = SchoolMember.query.filter_by(id=member_id, school_id=school_id).first()
    if not school or not target:
        flash(_("Membre introuvable dans cet établissement."), "error")
        return redirect(url_for("school.dashboard", school_id=school_id))

    if target.is_admin_role and school.admins_count <= 1:
        flash(
            _(
                "Impossible de libérer la licence du dernier administrateur de l'établissement. Nommez d'abord un autre directeur/référent."
            ),
            "warning",
        )
        return redirect(url_for("school.dashboard", school_id=school_id))

    removed_email = target.user.email if target.user else ""
    db.session.delete(target)
    db.session.commit()

    flash(
        _(
            "La licence de %(email)s a été libérée. Ses livres et élèves personnels restent intacts et le siège est immédiatement réutilisable.",
            email=removed_email,
        ),
        "success",
    )
    if target.user_id == current_user.id:
        return redirect(url_for("main.dashboard"))
    return redirect(url_for("school.dashboard", school_id=school_id))


@school_bp.route("/school/<int:school_id>/members/<int:member_id>/role", methods=["POST"])
@school_bp.route("/ecole/<int:school_id>/membres/<int:member_id>/role", methods=["POST"])
@login_required
def update_member_role(school_id: int, member_id: int):
    """Change le rôle d'un membre entre 'manager' (0 siège), 'admin' (1 siège) et 'teacher' (1 siège)."""
    membership = _get_user_membership_for_school(current_user.id, school_id)
    if not membership or not membership.is_admin_role:
        flash(_("Action réservée au directeur ou référent de l'établissement."), "error")
        return redirect(url_for("school.dashboard"))

    school = db.session.get(School, school_id)
    target = SchoolMember.query.filter_by(id=member_id, school_id=school_id).first()
    new_role = (request.form.get("role") or "").strip().lower()

    if not school or not target or new_role not in ("manager", "admin", "teacher"):
        flash(_("Paramètres invalides."), "error")
        return redirect(url_for("school.dashboard", school_id=school_id))

    if target.is_admin_role and new_role == "teacher" and school.admins_count <= 1:
        flash(
            _(
                "L'établissement doit conserver au moins un administrateur (directeur/référent)."
            ),
            "warning",
        )
        return redirect(url_for("school.dashboard", school_id=school_id))

    new_occupies_seat = new_role != "manager"
    if not target.occupies_seat and new_occupies_seat and school.available_seats <= 0:
        flash(
            _(
                "Aucun siège libre disponible (%(used)d/%(max)d). Libérez une licence ou ajoutez des classes.",
                used=school.used_seats,
                max=school.max_seats,
            ),
            "warning",
        )
        return redirect(url_for("school.dashboard", school_id=school_id))

    target.role = new_role
    target.occupies_seat = new_occupies_seat
    db.session.commit()
    flash(_("Le rôle du membre a été mis à jour."), "success")
    return redirect(url_for("school.dashboard", school_id=school_id))


@school_bp.route(
    "/school/<int:school_id>/members/<int:member_id>/class-label", methods=["POST"]
)
@school_bp.route(
    "/ecole/<int:school_id>/membres/<int:member_id>/classe", methods=["POST"]
)
@login_required
def update_member_class_label(school_id: int, member_id: int):
    """Met à jour le libellé de classe (ex: CP-A, CE1/CE2) d'un membre (admin ou soi-même)."""
    actor_membership = _get_user_membership_for_school(current_user.id, school_id)
    target = SchoolMember.query.filter_by(id=member_id, school_id=school_id).first()
    if not actor_membership or not target:
        flash(_("Membre introuvable dans cet établissement."), "error")
        return redirect(url_for("school.dashboard"))

    if not actor_membership.is_admin_role and target.user_id != current_user.id:
        flash(
            _("Vous ne pouvez modifier que le nom de votre propre classe."),
            "error",
        )
        return redirect(url_for("school.dashboard", school_id=school_id))

    class_label = (request.form.get("class_label") or "").strip()[:80] or None
    target.class_label = class_label
    db.session.commit()
    flash(_("Le nom de la classe a été enregistré."), "success")
    return redirect(url_for("school.dashboard", school_id=school_id))


@school_bp.route(
    "/school/<int:school_id>/invitations/<int:invitation_id>/cancel", methods=["POST"]
)
@school_bp.route(
    "/ecole/<int:school_id>/invitations/<int:invitation_id>/annuler", methods=["POST"]
)
@login_required
def cancel_invitation(school_id: int, invitation_id: int):
    """Annule une invitation en attente et libère le siège réservé."""
    membership = _get_user_membership_for_school(current_user.id, school_id)
    if not membership or not membership.is_admin_role:
        flash(_("Action réservée au directeur ou référent de l'établissement."), "error")
        return redirect(url_for("school.dashboard"))

    invitation = SchoolInvitation.query.filter_by(
        id=invitation_id, school_id=school_id
    ).first()
    if not invitation:
        flash(_("Invitation introuvable."), "error")
        return redirect(url_for("school.dashboard", school_id=school_id))

    email = invitation.email
    db.session.delete(invitation)
    db.session.commit()
    flash(
        _("L'invitation envoyée à %(email)s a été annulée.", email=email),
        "info",
    )
    return redirect(url_for("school.dashboard", school_id=school_id))


@school_bp.route(
    "/school/<int:school_id>/invitations/<int:invitation_id>/resend", methods=["POST"]
)
@school_bp.route(
    "/ecole/<int:school_id>/invitations/<int:invitation_id>/renvoyer", methods=["POST"]
)
@login_required
def resend_invitation(school_id: int, invitation_id: int):
    """Renouvelle le jeton et renvoie l'e-mail d'invitation."""
    membership = _get_user_membership_for_school(current_user.id, school_id)
    if not membership or not membership.is_admin_role:
        flash(_("Action réservée au directeur ou référent de l'établissement."), "error")
        return redirect(url_for("school.dashboard"))

    school = db.session.get(School, school_id)
    invitation = SchoolInvitation.query.filter_by(
        id=invitation_id, school_id=school_id
    ).first()
    if not school or not invitation or invitation.is_accepted:
        flash(_("Invitation introuvable ou déjà acceptée."), "error")
        return redirect(url_for("school.dashboard", school_id=school_id))

    invitation.token = SchoolInvitation.generate_token(
        school_id=school.id,
        email=invitation.email,
        secret_key=current_app.config.get("SECRET_KEY"),
    )
    invitation.expires_at = datetime.now(UTC) + timedelta(
        days=SCHOOL_INVITATION_EXPIRY_DAYS
    )
    db.session.commit()

    try:
        send_email_school_invitation(invitation, school, current_user)
    except Exception as mail_err:  # noqa: BLE001
        logger.warning("Erreur renvoi email invitation école : %s", mail_err)

    flash(
        _("Invitation renvoyée à %(email)s.", email=invitation.email),
        "success",
    )
    return redirect(url_for("school.dashboard", school_id=school_id))


@school_bp.route("/school/<int:school_id>/settings", methods=["POST"])
@school_bp.route("/ecole/<int:school_id>/parametres", methods=["POST"])
@login_required
def update_settings(school_id: int):
    """Met à jour les coordonnées administratives de l'établissement."""
    membership = _get_user_membership_for_school(current_user.id, school_id)
    if not membership or not membership.is_admin_role:
        flash(_("Action réservée au directeur ou référent de l'établissement."), "error")
        return redirect(url_for("school.dashboard"))

    school = db.session.get(School, school_id)
    if not school:
        flash(_("Établissement introuvable."), "error")
        return redirect(url_for("school.dashboard"))

    name = (request.form.get("name") or "").strip()
    if not name:
        flash(_("Le nom de l'établissement ne peut pas être vide."), "error")
        return redirect(url_for("school.dashboard", school_id=school.id))

    school.name = name
    school.city = (request.form.get("city") or "").strip() or None
    school.country = (request.form.get("country") or school.country or "FR").strip().upper()[:10]
    school.address = (request.form.get("address") or "").strip() or None
    school.billing_email = (request.form.get("billing_email") or "").strip() or None
    school.siret_or_tax_id = (request.form.get("siret_or_tax_id") or "").strip() or None
    db.session.commit()

    flash(_("Les informations de l'établissement ont été enregistrées."), "success")
    return redirect(url_for("school.dashboard", school_id=school.id))


# =============================================================================
# ACCEPTATION D'INVITATION (JETON SÉCURISÉ ITSDANGEROUS)
# =============================================================================


@school_bp.route("/school/invitation/<token>", methods=["GET", "POST"])
@school_bp.route("/ecole/invitation/<token>", methods=["GET", "POST"])
def accept_invitation(token: str):
    """Valide le jeton signé itsdangerous et rattache l'enseignant à l'établissement."""
    payload = SchoolInvitation.verify_token(
        token,
        max_age_days=SCHOOL_INVITATION_EXPIRY_DAYS,
        secret_key=current_app.config.get("SECRET_KEY"),
    )
    invitation = SchoolInvitation.query.filter_by(token=token).first()

    if (
        not payload
        or not invitation
        or int(payload.get("school_id", -1)) != invitation.school_id
        or (payload.get("email") or "").lower() != invitation.email.lower()
    ):
        flash(_("Ce lien d'invitation est invalide ou a expiré."), "error")
        return redirect(url_for("main.index"))

    if invitation.is_accepted:
        flash(_("Cette invitation a déjà été acceptée."), "info")
        if current_user.is_authenticated:
            return redirect(url_for("school.dashboard", school_id=invitation.school_id))
        return redirect(url_for("auth.login"))

    if invitation.is_expired:
        flash(
            _(
                "Cette invitation a expiré. Demandez au directeur de votre établissement de vous en renvoyer une nouvelle."
            ),
            "warning",
        )
        return redirect(url_for("main.index"))

    school = invitation.school
    if not school or not school.is_active:
        flash(
            _("La licence de cet établissement n'est actuellement pas active."),
            "warning",
        )
        return redirect(url_for("main.index"))

    needs_seat = invitation.role != "manager"
    if needs_seat and school.available_seats <= 0:
        flash(
            _(
                "Toutes les licences de l'établissement %(name)s sont actuellement occupées. Contactez la direction.",
                name=school.name,
            ),
            "warning",
        )
        return redirect(url_for("main.index"))

    existing_account = User.query.filter(
        func.lower(User.email) == invitation.email.lower()
    ).first()

    if request.method == "POST":
        now = datetime.now(UTC)
        if current_user.is_authenticated:
            target_user = db.session.get(User, current_user.id)
            already = SchoolMember.query.filter_by(
                school_id=school.id, user_id=target_user.id
            ).first()
            if not already:
                db.session.add(
                    SchoolMember(
                        school_id=school.id,
                        user_id=target_user.id,
                        role=invitation.role,
                        occupies_seat=needs_seat,
                        joined_at=now,
                    )
                )
            invitation.accepted_at = now
            session.pop("pending_school_invitation_token", None)
            db.session.commit()
            flash(
                _(
                    "Bienvenue dans l'établissement « %(name)s » ! Votre accès Premium est désormais actif.",
                    name=school.name,
                ),
                "success",
            )
            if not needs_seat:
                return redirect(url_for("school.dashboard", school_id=school.id))
            return redirect(url_for("main.dashboard"))

        # Visiteur non connecté sans compte existant : création express vérifiée par le jeton e-mail
        if existing_account is not None:
            session["pending_school_invitation_token"] = token
            flash(
                _(
                    "Un compte existe déjà pour %(email)s. Connectez-vous pour rejoindre l'établissement.",
                    email=invitation.email,
                ),
                "info",
            )
            return redirect(url_for("auth.login"))

        name = (request.form.get("name") or "").strip()
        password = request.form.get("password") or ""
        if not name or len(password) < 6:
            flash(
                _(
                    "Veuillez indiquer votre nom complet et choisir un mot de passe d'au moins 6 caractères."
                ),
                "error",
            )
            return render_template(
                "school/accept_invitation.html",
                invitation=invitation,
                school=school,
                existing_account=existing_account,
                token=token,
            )

        current_lang = session.get("lang")
        new_user = User(
            email=invitation.email.lower(),
            name=name,
            password=generate_password_hash(password, method="pbkdf2:sha256"),
            is_verified=True,  # L'e-mail est vérifié via le lien signé envoyé à cette adresse
            preferred_language=current_lang if current_lang in ["fr", "en", "de"] else "fr",
            plan="free",
        )
        db.session.add(new_user)
        db.session.flush()

        db.session.add(
            SchoolMember(
                school_id=school.id,
                user_id=new_user.id,
                role=invitation.role,
                occupies_seat=needs_seat,
                joined_at=now,
            )
        )
        invitation.accepted_at = now
        session.pop("pending_school_invitation_token", None)
        db.session.commit()

        session.permanent = True
        login_user(new_user, remember=True)
        flash(
            _(
                "Votre compte a été créé et rattaché à « %(name)s » avec accès Premium illimité !",
                name=school.name,
            ),
            "success",
        )
        if not needs_seat:
            return redirect(url_for("school.dashboard", school_id=school.id))
        return redirect(url_for("main.dashboard"))

    # GET : si visiteur non connecté avec compte existant, mémoriser le jeton pour le post-login
    if not current_user.is_authenticated and existing_account is not None:
        session["pending_school_invitation_token"] = token

    return render_template(
        "school/accept_invitation.html",
        invitation=invitation,
        school=school,
        existing_account=existing_account,
        token=token,
    )


@school_bp.route("/school/invitation/<token>/switch-account", methods=["POST"])
@school_bp.route("/ecole/invitation/<token>/changer-compte", methods=["POST"])
def switch_account_for_invitation(token: str):
    """Déconnecte le compte courant sur poste partagé et renvoie sur le lien d'invitation."""
    if current_user.is_authenticated:
        logout_user()
    session["pending_school_invitation_token"] = token
    return redirect(url_for("school.accept_invitation", token=token))


# =============================================================================
# PHASE 5 : TRANSFERT DE BIBLIOTHÈQUE DE CLASSE & JOURNAL D'AUDIT
# =============================================================================


@school_bp.route("/school/<int:school_id>/transfer", methods=["POST"])
@school_bp.route("/ecole/<int:school_id>/transfert", methods=["POST"])
@login_required
def transfer_library(school_id: int):
    """Transfère la bibliothèque (livres et étiquettes/bacs) d'un enseignant vers un collègue de la même école."""
    actor_membership = _get_user_membership_for_school(current_user.id, school_id)
    if not actor_membership:
        flash(_("Vous n'appartenez pas à cet établissement."), "error")
        return redirect(url_for("school.dashboard"))

    school = db.session.get(School, school_id)
    if not school:
        flash(_("Établissement introuvable."), "error")
        return redirect(url_for("school.dashboard"))

    from_user_id = request.form.get("from_user_id", type=int) or current_user.id
    to_user_id = request.form.get("to_user_id", type=int)
    note = (request.form.get("note") or "").strip()[:255]
    release_seat_after = request.form.get("release_seat_after") in ("1", "true", "on")

    is_admin = actor_membership.is_admin_role
    if not is_admin and from_user_id != current_user.id:
        flash(
            _(
                "Vous ne pouvez transférer que votre propre bibliothèque de classe."
            ),
            "error",
        )
        return redirect(url_for("school.dashboard", school_id=school.id))

    if not to_user_id or from_user_id == to_user_id:
        flash(
            _(
                "Veuillez sélectionner un collègue destinataire différent de l'enseignant d'origine."
            ),
            "error",
        )
        return redirect(url_for("school.dashboard", school_id=school.id))

    from_member = _get_user_membership_for_school(from_user_id, school.id)
    to_member = _get_user_membership_for_school(to_user_id, school.id)
    if not from_member or not to_member:
        flash(
            _(
                "Les deux enseignants doivent être membres actifs du même établissement."
            ),
            "error",
        )
        return redirect(url_for("school.dashboard", school_id=school.id))

    from_user = from_member.user
    to_user = to_member.user

    result = transfer_class_library(
        school=school,
        from_user=from_user,
        to_user=to_user,
        performed_by=current_user,
        note=note,
    )

    if result["books_transferred"] == 0:
        db.session.rollback()
        flash(
            _(
                "Aucun livre à transférer dans la bibliothèque de %(email)s.",
                email=from_user.email,
            ),
            "info",
        )
        return redirect(url_for("school.dashboard", school_id=school.id))

    seat_released = False
    if (
        release_seat_after
        and is_admin
        and not (from_member.is_admin_role and school.admins_count <= 1)
    ):
        db.session.delete(from_member)
        seat_released = True

    db.session.commit()

    if seat_released:
        flash(
            _(
                "%(books)d livre(s) et %(tags)d étiquette(s) transférés de %(src)s vers %(dst)s, et la licence a été libérée.",
                books=result["books_transferred"],
                tags=result["tags_transferred"],
                src=from_user.name or from_user.email,
                dst=to_user.name or to_user.email,
            ),
            "success",
        )
    else:
        flash(
            _(
                "%(books)d livre(s) et %(tags)d étiquette(s) transférés avec succès de %(src)s vers %(dst)s.",
                books=result["books_transferred"],
                tags=result["tags_transferred"],
                src=from_user.name or from_user.email,
                dst=to_user.name or to_user.email,
            ),
            "success",
        )

    return redirect(url_for("school.dashboard", school_id=school.id))
