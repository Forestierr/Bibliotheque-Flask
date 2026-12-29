# auth.py

import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import requests
import stripe
from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_babel import gettext as _
from flask_login import (
    current_user,
    login_required,
    login_user,
    logout_user,
    user_loaded_from_cookie,
)
from werkzeug.security import check_password_hash, generate_password_hash

from . import csrf, db
from .config_plans import (
    FREE_HISTORY_MONTHS,
    MAX_FREE_BOOKS,
    MAX_FREE_SCANS,
    MAX_FREE_STUDENTS,
    RETENTION_PROMO_CODE,
    TRIAL_PERIOD_DAYS,
)
from .email import (
    send_email_reset_password,
    send_email_verification,
)
from .models import AcademicYearArchive, Book, Loan, User
from .query import delete_user_account, get_students_count

auth = Blueprint("auth", __name__)

_SCHOOL_ORDER_PATHS = ("/ecole/commander", "/school/order", "/schule/bestellen")


def _safe_next_url(target: str | None) -> str | None:
    """Valide une URL de redirection interne (anti open-redirect)."""
    if not target:
        return None
    cleaned = str(target).strip()
    if not cleaned or not cleaned.startswith("/") or cleaned.startswith("//"):
        return None
    if "\\" in cleaned or any(ord(c) < 32 for c in cleaned):
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme or parsed.netloc:
        return None
    return cleaned


def _is_school_order_next(next_url: str | None) -> bool:
    if not next_url:
        return False
    return any(p in next_url for p in _SCHOOL_ORDER_PATHS)


@user_loaded_from_cookie.connect
def on_user_loaded_from_cookie(sender, user):
    session.permanent = True


@auth.route("/login")
def login():
    next_arg = _safe_next_url(request.args.get("next"))
    if next_arg:
        session["post_auth_next"] = next_arg
    next_url = _safe_next_url(session.get("post_auth_next"))

    if current_user.is_authenticated:
        if next_url:
            session.pop("post_auth_next", None)
            return redirect(next_url)
        if getattr(current_user, "is_school_manager_only", False) is True:
            return redirect(url_for("school.dashboard"))
        return redirect(url_for("main.dashboard"))
    email = session.pop("login_email", "")
    return render_template(
        "auth/login.html",
        email=email,
        next_url=next_url or "",
        is_school_order_flow=_is_school_order_next(next_url),
        hcaptcha_site_key=os.getenv("HCAPTCHA_SITE_KEY", ""),
    )


@auth.route("/login", methods=["POST"])
def login_post():
    form_next = _safe_next_url(request.form.get("next"))
    if form_next:
        session["post_auth_next"] = form_next

    if current_user.is_authenticated:
        target = _safe_next_url(session.pop("post_auth_next", None))
        return redirect(target or url_for("main.dashboard"))

    email = request.form.get("email", "")
    password = request.form.get("password", "")
    remember = bool(request.form.get("remember"))

    # Vérification hCaptcha (ignorée si la clé n'est pas configurée)
    hcaptcha_secret = os.getenv("HCAPTCHA_SECRET_KEY", "")
    if hcaptcha_secret:
        captcha_token = request.form.get("h-captcha-response", "")
        if not captcha_token:
            flash(_("Veuillez compléter le CAPTCHA."), "error")
            session["login_email"] = email
            return redirect(url_for("auth.login"))
        verify_response = requests.post(
            "https://api.hcaptcha.com/siteverify",
            data={"secret": hcaptcha_secret, "response": captcha_token},
            timeout=5,
        )
        if not verify_response.json().get("success", False):
            flash(_("CAPTCHA invalide. Veuillez réessayer."), "error")
            session["login_email"] = email
            return redirect(url_for("auth.login"))

    user = User.query.filter_by(email=email).first()

    # check if user actually exists
    # take the user supplied password, hash it, and compare it to the hashed password in database
    if not user or not check_password_hash(user.password, password):
        flash(_("Vérifier si votre email et votre mot de passe sont correcte."))
        session["login_email"] = email
        return redirect(
            url_for("auth.login")
        )  # if user doesn't exist or password is wrong, reload the page

    if not user.is_verified:
        flash(_("Veuillez vérifier votre adresse e-mail avant de vous connecter."))
        session["login_email"] = email
        return redirect(url_for("auth.login"))

    # if the above check passes, then we know the user has the right credentials
    session.permanent = True
    session.pop("login_email", None)
    pref = getattr(user, "preferred_language", None)
    if isinstance(pref, str) and pref:
        session["lang"] = pref
    login_user(user, remember=remember)
    pending_school_token = session.get("pending_school_invitation_token")
    if pending_school_token:
        return redirect(
            url_for("school.accept_invitation", token=pending_school_token)
        )
    post_auth_next = _safe_next_url(session.pop("post_auth_next", None))
    if post_auth_next:
        return redirect(post_auth_next)
    if getattr(user, "is_school_manager_only", False) is True:
        return redirect(url_for("school.dashboard"))
    return redirect(url_for("main.dashboard"))


@auth.route("/signup")
def signup():
    next_arg = _safe_next_url(request.args.get("next"))
    if next_arg:
        session["post_auth_next"] = next_arg
    next_url = _safe_next_url(session.get("post_auth_next"))

    if current_user.is_authenticated:
        if next_url:
            session.pop("post_auth_next", None)
            return redirect(next_url)
        return redirect(url_for("main.dashboard"))
    email = session.pop("signup_email", "")
    name = session.pop("signup_name", "")
    return render_template(
        "auth/signup.html",
        email=email,
        name=name,
        next_url=next_url or "",
        is_school_order_flow=_is_school_order_next(next_url),
        hcaptcha_site_key=os.getenv("HCAPTCHA_SITE_KEY", ""),
        max_students=MAX_FREE_STUDENTS,
        max_books=MAX_FREE_BOOKS,
        max_scans=MAX_FREE_SCANS,
        history_months=FREE_HISTORY_MONTHS,
    )


@auth.route("/signup", methods=["POST"])
def signup_post():
    form_next = _safe_next_url(request.form.get("next"))
    if form_next:
        session["post_auth_next"] = form_next

    if current_user.is_authenticated:
        target = _safe_next_url(session.pop("post_auth_next", None))
        return redirect(target or url_for("main.dashboard"))

    email = request.form.get("email", "")
    name = request.form.get("name", "")
    password = request.form.get("password", "")

    # Vérification hCaptcha (ignorée si la clé n'est pas configurée)
    hcaptcha_secret = os.getenv("HCAPTCHA_SECRET_KEY", "")
    if hcaptcha_secret:
        captcha_token = request.form.get("h-captcha-response", "")
        if not captcha_token:
            flash(_("Veuillez compléter le CAPTCHA."), "error")
            session["signup_email"] = email
            session["signup_name"] = name
            return redirect(url_for("auth.signup"))
        verify_response = requests.post(
            "https://api.hcaptcha.com/siteverify",
            data={"secret": hcaptcha_secret, "response": captcha_token},
            timeout=5,
        )
        if not verify_response.json().get("success", False):
            flash(_("CAPTCHA invalide. Veuillez réessayer."), "error")
            session["signup_email"] = email
            session["signup_name"] = name
            return redirect(url_for("auth.signup"))

    user = User.query.filter_by(
        email=email
    ).first()  # if this returns a user, then the email already exists in database

    if user:  # if a user is found, we want to redirect back to signup page so user can try again
        flash(_("Cette email est déjà utilisé."))
        session["signup_email"] = email
        session["signup_name"] = name
        return redirect(url_for("auth.signup"))

    session.pop("signup_email", None)
    session.pop("signup_name", None)

    # create new user with the form data. Hash the password so plaintext version isn't saved.
    current_lang = session.get("lang")
    trial_ends = (
        datetime.now(UTC) + timedelta(days=TRIAL_PERIOD_DAYS)
        if TRIAL_PERIOD_DAYS > 0
        else None
    )
    new_user = User(
        email=email,
        name=name,
        password=generate_password_hash(password, method="pbkdf2:sha256"),
        preferred_language=current_lang if current_lang in ["fr", "en", "de"] else "fr",
        plan="free",
        trial_ends_at=trial_ends,
    )

    # add the new user to the database
    db.session.add(new_user)
    db.session.commit()

    # Notification Discord (#app-events)
    try:
        from .discord_notifications import notify_new_user_signup

        notify_new_user_signup(
            name=new_user.name,
            email=new_user.email,
            preferred_language=new_user.preferred_language,
        )
    except Exception:  # noqa: BLE001, S110
        pass

    # envoi d'un email de bienvenue à l'utilisateur
    # sans bloquer l'application
    send_email_verification(new_user)

    flash(
        _(
            "Un e-mail de vérification vous a été envoyé. Veuillez vérifier votre boîte de réception."
        ),
        "success",
    )
    post_auth_next = _safe_next_url(session.get("post_auth_next"))
    if post_auth_next:
        return redirect(url_for("auth.login", registered=1, next=post_auth_next))
    return redirect(url_for("auth.login", registered=1))


@auth.route("/verify_email/<token>/<int:user_id>")
def verify_email(token, user_id):
    user = User.validate_verification_token(token, user_id)
    if not user:
        flash(_("Le lien de vérification est invalide ou a expiré."), "error")
        return redirect(url_for("auth.login"))

    if user.is_verified:
        flash(_("Votre compte est déjà vérifié."), "info")
        return redirect(url_for("auth.login"))

    user.is_verified = True
    db.session.commit()
    flash(
        _(
            "Votre adresse e-mail a été vérifiée avec succès. Vous pouvez maintenant vous connecter."
        ),
        "success",
    )
    return redirect(url_for("auth.login", verified=1))


@auth.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("main.index"))


@auth.route("/reset_password", methods=["GET", "POST"])
def reset_password_request():
    if request.method == "POST":
        email = request.form.get("email")
        if not email:
            flash(_("Vous devez indiquer votre email."), "error")
            return redirect(url_for("auth.reset_password_request"))

        user = User.query.filter_by(email=email).first()

        if not user:
            flash(_("Aucun utilisateur trouvé avec cet email."), "error")
            return redirect(url_for("auth.reset_password_request"))

        flash(
            _(
                "Un email avec les instructions de réinitialisation de mot de passe a été envoyé."
            ),
            "success",
        )
        send_email_reset_password(user)

        return redirect(url_for("auth.reset_password_request"))

    return render_template("auth/reset_password_request.html")


@auth.route("/reset_password/<token>/<int:user_id>", methods=["GET", "POST"])
def reset_password(token, user_id):
    user = User.validate_reset_password_token(token, user_id)
    if not user:
        flash(
            _("Le lien de réinitialisation de mot de passe est invalide ou a expiré."),
            "error",
        )
        return redirect(url_for("auth.reset_password_request"))

    if request.method == "POST":
        password = request.form.get("password")
        password2 = request.form.get("password2")

        if not password or not password2:
            flash(_("Vous devez indiquer un nouveau mot de passe."), "error")
            return redirect(
                url_for("auth.reset_password", token=token, user_id=user_id)
            )

        if password != password2:
            flash(_("Les mots de passe ne correspondent pas."), "error")
            return redirect(
                url_for("auth.reset_password", token=token, user_id=user_id)
            )

        user.password = generate_password_hash(password, method="pbkdf2:sha256")
        db.session.commit()
        flash(_("Votre mot de passe a été réinitialisé avec succès."), "success")
        return redirect(url_for("auth.login"))

    return render_template("auth/reset_password.html")


@auth.route("/delete_account", methods=["POST"])
@login_required
def delete_account():
    user = db.session.get(User, current_user.id)
    if not user:
        return redirect(url_for("main.index"))

    # Protection B2B : empêcher la suppression du dernier administrateur d'une école ayant d'autres membres
    for membership in getattr(user, "school_memberships", []) or []:
        school = getattr(membership, "school", None)
        if (
            school is not None
            and membership.is_admin_role
            and school.admins_count <= 1
            and len(school.members) > 1
        ):
            flash(
                _(
                    "Impossible de supprimer votre compte : vous êtes le seul administrateur de « %(school)s ». Nommez d'abord un autre directeur ou gestionnaire dans Mon École.",
                    school=school.name,
                ),
                "warning",
            )
            return redirect(url_for("school.dashboard", school_id=school.id))

    reason = request.form.get("deletion_reason", "").strip() or "non_specifie"
    details = request.form.get("deletion_details", "").strip()

    delete_user_account(user, reason=reason, details=details)
    logout_user()
    flash(
        _("Votre compte et vos données personnelles ont été supprimés avec succès."),
        "info",
    )
    return redirect(url_for("main.index"))


@auth.route("/reglage", methods=["GET", "POST"])
@login_required
def reglage():
    if request.method == "POST":
        name = request.form.get("name")
        email = request.form.get("email")
        password = request.form.get("password")
        new_password = request.form.get("new_password")
        newsletter_subscribed = "newsletter_subscribed" in request.form

        user = db.session.query(User).filter(User.id == current_user.id).first()

        if not name:
            flash(_("Vous devez indiquer votre nom."), "error")
            return redirect(url_for("auth.reglage"))

        if not email:
            flash(_("Vous devez indiquer votre email."), "error")
            return redirect(url_for("auth.reglage"))

        if user.email != email:
            existing_user = User.query.filter_by(email=email).first()
            if existing_user:
                flash(_("Cette adresse email est déjà utilisée."), "error")
                return redirect(url_for("auth.reglage"))
            user.email = email
            user.is_verified = False
            send_email_verification(user)
            flash(
                _("Un e-mail de vérification a été envoyé à votre nouvelle adresse."),
                "info",
            )

        if user.name != name:
            user.name = name

        user.newsletter_subscribed = newsletter_subscribed
        user.show_book_covers = "show_book_covers" in request.form

        loan_duration_str = request.form.get("default_loan_duration_days")
        if loan_duration_str:
            try:
                duration_val = int(loan_duration_str)
                if 1 <= duration_val <= 365:
                    user.default_loan_duration_days = duration_val
            except ValueError:
                pass

        preferred_language = request.form.get("preferred_language")
        if preferred_language in ["fr", "en", "de"]:
            user.preferred_language = preferred_language
            session["lang"] = preferred_language

        if password:
            if not check_password_hash(user.password, password):
                flash(_("Votre mot de passe est incorrect."), "error")
                return redirect(url_for("auth.reglage"))
            if not new_password:
                flash(_("Vous devez indiquer un nouveau mot de passe."), "error")
                return redirect(url_for("auth.reglage"))
            user.password = generate_password_hash(new_password, method="pbkdf2:sha256")
        else:
            if new_password:
                flash(_("Vous devez indiquer votre mot de passe actuel."), "error")
                return redirect(url_for("auth.reglage"))

        db.session.commit()
        flash(_("Vos informations ont été mises à jour."), "success")

        next_url = request.form.get("next")
        if next_url and next_url.startswith("/") and not next_url.startswith("//"):
            return redirect(next_url)

    user = db.session.get(User, current_user.id)

    # Synchronisation immédiate avec Stripe (utile quand l'utilisateur revient du portail client après résiliation)
    stripe_key = os.getenv("STRIPE_SECRET_KEY")
    if (
        user
        and user.plan == "premium"
        and user.stripe_subscription_id
        and stripe_key
        and not current_app.config.get("TESTING")
    ):
        try:
            stripe.api_key = stripe_key
            sub = stripe.Subscription.retrieve(user.stripe_subscription_id)
            # Une résiliation programmée peut être signalée par cancel_at ou par cancel_at_period_end
            cancel_ts = getattr(sub, "cancel_at", None)
            if not cancel_ts and getattr(sub, "cancel_at_period_end", False):
                cancel_ts = getattr(sub, "current_period_end", None)

            if cancel_ts:
                user.subscription_end_at = datetime.fromtimestamp(cancel_ts, tz=UTC)
            else:
                user.subscription_end_at = None
            db.session.commit()
        except Exception as e:  # noqa: BLE001
            current_app.logger.debug("Sync Stripe reglage : %s", e)

    # Synchronisation immédiate de la facture école si une facture est en attente
    if (
        user
        and user.active_pending_school_invoice
        and stripe_key
        and not current_app.config.get("TESTING")
    ):
        pending_school_inv = user.active_pending_school_invoice
        if pending_school_inv.stripe_invoice_id:
            try:
                from .subscription import (
                    _handle_invoice_paid,
                    _handle_invoice_voided,
                )

                stripe.api_key = stripe_key
                st_inv = stripe.Invoice.retrieve(pending_school_inv.stripe_invoice_id)
                inv_status = getattr(st_inv, "status", None)
                if inv_status == "paid":
                    _handle_invoice_paid(st_inv)
                elif inv_status in ("void", "uncollectible"):
                    _handle_invoice_voided(st_inv)
            except Exception as e:  # noqa: BLE001
                current_app.logger.debug("Sync Stripe school invoice reglage : %s", e)

    archives = (
        AcademicYearArchive.query.filter_by(user_id=current_user.id)
        .order_by(AcademicYearArchive.end_date.desc(), AcademicYearArchive.id.desc())
        .all()
    )
    active_students_count = get_students_count(current_user.id)
    active_loans_count = (
        Loan.query.join(Book)
        .filter(Book.user_id == current_user.id, Loan.date_return.is_(None))
        .count()
    )

    return render_template(
        "user/reglage.html",
        user=user,
        archives=archives,
        active_students_count=active_students_count,
        active_loans_count=active_loans_count,
        retention_promo_code=RETENTION_PROMO_CODE,
    )


@auth.route("/unsubscribe/<token>/<int:user_id>", methods=["GET", "POST"])
@csrf.exempt
def unsubscribe(token, user_id):
    user = User.validate_unsubscribe_token(token, user_id)
    if not user:
        return render_template("auth/unsubscribe.html", status="invalid", user=None)

    if request.method == "POST":
        user.newsletter_subscribed = False
        db.session.commit()
        return render_template(
            "auth/unsubscribe.html", status="unsubscribed", user=user, token=token
        )

    # GET request
    if not user.newsletter_subscribed:
        return render_template(
            "auth/unsubscribe.html",
            status="already_unsubscribed",
            user=user,
            token=token,
        )

    return render_template(
        "auth/unsubscribe.html", status="confirm", user=user, token=token
    )


@auth.route("/resubscribe/<token>/<int:user_id>", methods=["POST"])
@csrf.exempt
def resubscribe(token, user_id):
    user = User.validate_unsubscribe_token(token, user_id)
    if not user:
        return render_template("auth/unsubscribe.html", status="invalid", user=None)

    user.newsletter_subscribed = True
    db.session.commit()
    return render_template(
        "auth/unsubscribe.html", status="resubscribed", user=user, token=token
    )
