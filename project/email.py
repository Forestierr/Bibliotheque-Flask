import logging
import os
from threading import Thread

from flask import current_app, render_template, url_for
from flask_babel import force_locale
from flask_babel import gettext as _
from flask_mail import Message

from . import mail

logger = logging.getLogger(__name__)


def send_email_async(app, msg):
    with app.app_context():
        try:
            mail.send(msg)
        except Exception:
            logger.exception("Erreur lors de l'envoi d'email async")


def send_email(subject, sender, recipients, text_body):
    app = current_app._get_current_object()
    msg = Message(subject, sender=sender, recipients=recipients)
    msg.body = text_body
    thr = Thread(target=send_email_async, args=[app, msg])
    thr.start()
    return thr


def send_email_to_me(subject, text_body):
    sender = os.getenv("MAIL_USERNAME")
    recipients = [os.getenv("MAIL_USERNAME")]
    send_email(subject, sender, recipients, text_body)


def send_html_email(subject, sender, recipients, html_body):
    app = current_app._get_current_object()
    msg = Message(subject, sender=sender, recipients=recipients)
    msg.html = html_body
    thr = Thread(target=send_email_async, args=[app, msg])
    thr.start()
    return thr


def send_email_with_attachment(subject, sender, recipients, text_body, attachment):
    app = current_app._get_current_object()
    msg = Message(subject, sender=sender, recipients=recipients)
    msg.body = text_body
    msg.attach(attachment)
    thr = Thread(target=send_email_async, args=[app, msg])
    thr.start()
    return thr


def send_email_confirmation(name, firstname, email):
    subject = "Confirmation de votre message"
    sender = os.getenv("MAIL_USERNAME")
    recipients = [email]
    html_body = render_template(
        "email/email_confirmation.html", name=name, firstname=firstname
    )
    send_html_email(subject, sender, recipients, html_body)


def send_email_bienvenue(name, email):
    subject = "Bienvenue sur LivresEnClasse"
    sender = os.getenv("MAIL_USERNAME")
    recipients = [email]
    html_body = render_template("email/email_bienvenue.html", name=name)
    send_html_email(subject, sender, recipients, html_body)


def send_email_verification(user):
    subject = "Vérification de votre compte LivresEnClasse"
    sender = os.getenv("MAIL_USERNAME")
    recipients = [user.email]

    verification_url = url_for(
        "auth.verify_email",
        token=user.get_verification_token(),
        user_id=user.id,
        _external=True,
    )

    html_body = render_template(
        "email/email_verification.html", user=user, verification_url=verification_url
    )
    send_html_email(subject, sender, recipients, html_body)
    logger.info(f"Email de vérification envoyé à {user.email}")


def send_email_reset_password(user):
    subject = "Réinitialisation de votre mot de passe"
    sender = os.getenv("MAIL_USERNAME")
    recipients = [user.email]

    reset_password_url = url_for(
        "auth.reset_password",
        token=user.get_reset_password_token(),
        user_id=user.id,
        _external=True,
    )

    html_body = render_template(
        "email/email_reset_password.html", reset_password_url=reset_password_url
    )
    send_html_email(subject, sender, recipients, html_body)
    logger.info(f"Email de réinitialisation de mot de passe envoyé à {user.email}")


def send_email_scan_limit_reached(user):
    """Envoie l'e-mail de remerciement et offre promo (-30%) lorsque l'utilisateur atteint 30 scans pour la première fois."""
    user_lang = getattr(user, "preferred_language", "fr") or "fr"
    with force_locale(user_lang):
        subject = _(
            "Merci ! Votre bibliothèque de classe tourne à plein régime (+ un cadeau)"
        )
        sender = os.getenv("MAIL_USERNAME")
        recipients = [user.email]

        firstname = (
            user.name.strip().split()[0] if user.name and user.name.strip() else None
        )

        try:
            tarifs_url = url_for("subscription.tarifs", _external=True)
        except RuntimeError:
            tarifs_url = "https://livresenclasse.com/tarifs"

        html_body = render_template(
            "email/email_scan_limit_reached.html",
            user=user,
            firstname=firstname,
            tarifs_url=tarifs_url,
        )
        send_html_email(subject, sender, recipients, html_body)
        logger.info(
            f"Email offre promo premier scan limit (30 scans) envoyé à {user.email}"
        )


def send_email_book_milestone(user, book_count=80):
    """Envoie l'e-mail de félicitations et offre promo lorsque la bibliothèque atteint le palier des 80 livres."""
    user_lang = getattr(user, "preferred_language", "fr") or "fr"
    with force_locale(user_lang):
        subject = _(
            "Votre bibliothèque de classe compte déjà plus de 80 livres — Livres en Classe"
        )
        sender = os.getenv("MAIL_USERNAME")
        recipients = [user.email]

        firstname = (
            user.name.strip().split()[0] if user.name and user.name.strip() else None
        )

        try:
            tarifs_url = url_for("subscription.tarifs", _external=True)
        except RuntimeError:
            tarifs_url = "https://livresenclasse.com/tarifs"

        html_body = render_template(
            "email/email_book_milestone.html",
            user=user,
            firstname=firstname,
            book_count=book_count,
            tarifs_url=tarifs_url,
        )
        send_html_email(subject, sender, recipients, html_body)
        logger.info(
            f"Email palier 80 livres ({book_count} livres) envoyé à {user.email}"
        )


def send_email_subscription_renewal_reminder(user, days_left=None):
    """Envoie l'e-mail de rappel de renouvellement à J-30 avant l'échéance des 365 jours."""
    user_lang = getattr(user, "preferred_language", "fr") or "fr"
    with force_locale(user_lang):
        days = days_left if days_left is not None else user.subscription_days_left
        subject = _(
            "Renouvellement annuel de votre abonnement Livres en Classe (échéance dans %(days)s jours)",
            days=days,
        )
        sender = os.getenv("MAIL_USERNAME")
        recipients = [user.email]

        end_date_str = ""
        if user.subscription_end_at:
            end_date_str = user.subscription_end_at.strftime("%d/%m/%Y")

        try:
            tarifs_url = url_for("subscription.tarifs", _external=True)
        except RuntimeError:
            tarifs_url = "https://livresenclasse.com/tarifs"

        try:
            facture_ecole_url = url_for("subscription.facture_ecole", _external=True)
        except RuntimeError:
            facture_ecole_url = "https://livresenclasse.com/subscription/facture-ecole"

        html_body = render_template(
            "email/email_subscription_renewal_reminder.html",
            user=user,
            days_left=days,
            end_date_str=end_date_str,
            tarifs_url=tarifs_url,
            facture_ecole_url=facture_ecole_url,
        )
        send_html_email(subject, sender, recipients, html_body)
        logger.info(
            f"Email rappel renouvellement (échéance sous {days} jours) envoyé à {user.email}"
        )


def send_email_school_invitation(invitation, school, invited_by):
    """Envoie un e-mail d'invitation sécurisée pour rejoindre un Pack Établissement."""
    subject = _(
        "Invitation à rejoindre %(school)s sur Livres en Classe (Accès Premium inclus)",
        school=school.name,
    )
    sender = os.getenv("MAIL_USERNAME")
    recipients = [invitation.email]

    try:
        accept_url = url_for(
            "school.accept_invitation", token=invitation.token, _external=True
        )
    except RuntimeError:
        base_url = os.getenv("BASE_URL", "https://livresenclasse.com").rstrip("/")
        accept_url = f"{base_url}/ecole/invitation/{invitation.token}"

    html_body = render_template(
        "email/email_school_invitation.html",
        invitation=invitation,
        school=school,
        invited_by=invited_by,
        accept_url=accept_url,
    )
    send_html_email(subject, sender, recipients, html_body)
    logger.info(
        "Email d'invitation établissement envoyé à %s pour %s",
        invitation.email,
        school.name,
    )


def send_email_school_member_added(user, school, added_by):
    """Informe un enseignant existant qu'il a été rattaché au Pack Établissement de son école."""
    user_lang = getattr(user, "preferred_language", "fr") or "fr"
    with force_locale(user_lang):
        subject = _(
            "Votre compte est désormais couvert par la licence de %(school)s — Livres en Classe",
            school=school.name,
        )
        sender = os.getenv("MAIL_USERNAME")
        recipients = [user.email]

        try:
            dashboard_url = url_for("main.dashboard", _external=True)
        except RuntimeError:
            dashboard_url = "https://livresenclasse.com/dashboard"

        html_body = render_template(
            "email/email_school_member_added.html",
            user=user,
            school=school,
            added_by=added_by,
            dashboard_url=dashboard_url,
        )
        send_html_email(subject, sender, recipients, html_body)
        logger.info(
            "Email de rattachement établissement envoyé à %s pour %s",
            user.email,
            school.name,
        )


def send_email_school_grace_reminder(school, recipients: list[str], hosted_invoice_url: str | None = None):
    """Rappel automatique à J-7 avant la fin des 30 jours d'accès anticipé d'un établissement."""
    if not recipients:
        return
    days_left = school.days_left
    end_date_str = (
        school.subscription_expires_at.strftime("%d/%m/%Y")
        if school.subscription_expires_at
        else ""
    )
    subject = _(
        "Rappel facture école — Fin de l'accès anticipé dans %(days)s jour(s) — %(school)s",
        days=days_left,
        school=school.name,
    )
    sender = os.getenv("MAIL_USERNAME")
    base_url = os.getenv("BASE_URL", "https://livresenclasse.com").rstrip("/")
    dashboard_url = f"{base_url}/ecole/tableau-de-bord?school_id={school.id}"

    html_body = render_template(
        "email/email_school_grace_reminder.html",
        school=school,
        days_left=days_left,
        end_date_str=end_date_str,
        hosted_invoice_url=hosted_invoice_url,
        dashboard_url=dashboard_url,
    )
    send_html_email(subject, sender, recipients, html_body)
    logger.info(
        "Rappel fin période de grâce envoyé pour l'école %s à %s",
        school.name,
        ", ".join(recipients),
    )


def send_email_school_renewal_reminder(school, recipients: list[str]):
    """Rappel automatique à J-30 avant l'échéance annuelle d'un Pack Établissement."""
    if not recipients:
        return
    days_left = school.days_left
    end_date_str = (
        school.subscription_expires_at.strftime("%d/%m/%Y")
        if school.subscription_expires_at
        else ""
    )
    subject = _(
        "Renouvellement annuel de %(school)s (échéance dans %(days)s jours) — Livres en Classe",
        school=school.name,
        days=days_left,
    )
    sender = os.getenv("MAIL_USERNAME")
    base_url = os.getenv("BASE_URL", "https://livresenclasse.com").rstrip("/")
    order_url = f"{base_url}/ecole/commander?seats={school.max_seats}"
    quote_url = f"{base_url}/ecole/devis?seats={school.max_seats}"

    html_body = render_template(
        "email/email_school_renewal_reminder.html",
        school=school,
        days_left=days_left,
        end_date_str=end_date_str,
        order_url=order_url,
        quote_url=quote_url,
    )
    send_html_email(subject, sender, recipients, html_body)
    logger.info(
        "Rappel renouvellement annuel envoyé pour l'école %s à %s",
        school.name,
        ", ".join(recipients),
    )
