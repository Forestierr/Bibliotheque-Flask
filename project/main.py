import os
import subprocess
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from threading import Thread

import jinja2
import requests
from flask import (
    Blueprint,
    Response,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)
from flask_babel import get_locale
from flask_babel import gettext as _
from flask_login import current_user, login_required
from flask_mail import Message
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException

from . import db
from .config_plans import (
    FREE_HISTORY_MONTHS,
    MAX_FREE_BOOKS,
    MAX_FREE_SCANS,
    MAX_FREE_STUDENTS,
    PRICE_MONTHLY_AMOUNT,
    PRICE_YEARLY_AMOUNT,
)
from .email import send_email_async, send_email_confirmation, send_email_to_me
from .models import Book, Feedback, Loan, NewsletterDelivery, Student
from .query import (
    get_app_infos,
    get_books_count,
    get_books_most_borrowed,
    get_books_read_by_students,
    get_last_book_loan,
    get_loans_count,
    get_loans_over_the_year,
    get_students_count,
    get_students_most_borrowed,
    get_user,
)

main = Blueprint("main", __name__)
core = Blueprint("core", __name__)


@main.route("/set-lang/<lang>")
def set_language(lang):
    """Change la langue de l'interface et redirige vers la page précédente."""
    from . import LANGUAGES, db

    if lang in LANGUAGES:
        session["lang"] = lang
        if current_user.is_authenticated:
            current_user.preferred_language = lang
            db.session.commit()
    ref = request.referrer
    if ref:
        from urllib.parse import urlparse, urlunparse

        parsed = urlparse(ref)
        if parsed.netloc == request.host or not parsed.netloc:
            parts = parsed.path.strip("/").split("/")
            if parts and parts[0] in LANGUAGES:
                parts[0] = lang
                new_path = "/" + "/".join(parts)
            else:
                new_path = f"/{lang}{parsed.path}"
            return redirect(
                urlunparse(
                    (
                        parsed.scheme,
                        parsed.netloc,
                        new_path,
                        parsed.params,
                        parsed.query,
                        parsed.fragment,
                    )
                )
            )
    return redirect(url_for("main.index", lang_code=lang))


@main.route("/")
def index():
    if current_user.is_authenticated and not request.args.get("home"):
        return redirect(url_for("main.dashboard"))
    infos = get_app_infos()

    return render_template(
        "index.html",
        infos=infos,
        max_students=MAX_FREE_STUDENTS,
        max_books=MAX_FREE_BOOKS,
        max_scans=MAX_FREE_SCANS,
        history_months=FREE_HISTORY_MONTHS,
        price_monthly=PRICE_MONTHLY_AMOUNT,
        price_yearly=PRICE_YEARLY_AMOUNT,
    )


@main.route("/dashboard")
@login_required
def dashboard():
    if not current_user.is_premium:
        current_user.check_and_reset_weekly_scans()

    n_books = get_books_count(current_user.id)
    n_students = get_students_count(current_user.id)
    n_loans = get_loans_count(current_user.id)

    # get the 5 books most borrowed
    books = get_books_most_borrowed(current_user.id)

    # get the 5 students who borrowed the most
    students = get_students_most_borrowed(current_user.id)

    # get the 5 list books loaned or returned
    books_loaned = get_last_book_loan(current_user.id)

    # get the loan and returns of each day for the last 365 days (max 371 day)
    loans = get_loans_over_the_year(current_user.id)

    # Calculate month spans based on the weeks in `loans`.
    # A contribution graph has columns representing weeks.
    months = []
    if loans:
        current_month_key = None
        current_date = None
        current_span = 0
        for w in range(0, len(loans), 7):
            # We take the first day of the week to determine the month of this column
            week_date = loans[w][0]
            month_key = (week_date.year, week_date.month)

            if month_key == current_month_key:
                current_span += 1
            else:
                if current_date is not None:
                    months.append((current_date, current_span))
                current_month_key = month_key
                current_date = week_date
                current_span = 1

        if current_date is not None:
            months.append((current_date, current_span))

    today = datetime.now(UTC).date()
    late_loans = (
        db.session.query(Loan, Book, Student)
        .join(Book, Loan.book_id == Book.id)
        .join(Student, Loan.student_id == Student.id)
        .filter(
            Book.user_id == current_user.id,
            Loan.date_return.is_(None),
            Loan.expected_return_date.is_not(None),
            Loan.expected_return_date < today,
        )
        .order_by(Loan.expected_return_date.asc())
        .all()
    )

    from .config_plans import (
        GAUGE_WARNING_PERCENT,
        MAX_FREE_BOOKS,
        MAX_FREE_SCANS,
        MAX_FREE_STUDENTS,
    )

    return render_template(
        "user/dashboard.html",
        n_books=n_books,
        n_students=n_students,
        n_loans=n_loans,
        books=books,
        students=students,
        books_loaned=books_loaned,
        months=months,
        loans=loans,
        max_students=MAX_FREE_STUDENTS,
        max_books=MAX_FREE_BOOKS,
        max_scans=MAX_FREE_SCANS,
        warning_percent=GAUGE_WARNING_PERCENT,
        late_loans=late_loans,
    )


_REPO_ROOT = Path(__file__).resolve().parent.parent
_TEMPLATES_ROOT = Path(__file__).resolve().parent / "templates"

_SITEMAP_BASELINE_LASTMOD = {
    "index.html": "2026-12-29",
    "subscription/tarifs.html": "2026-12-29",
    "school/order.html": "2026-12-29",
    "school/quote.html": "2026-12-29",
    "school/dpa.html": "2026-12-29",
    "aide.html": "2026-12-29",
    "apropos.html": "2026-12-29",
    "mentions-legales.html": "2026-10-16",
    "contact.html": "2026-10-13",
    "enseignants/index.html": "2026-11-25",
    "ressources/index.html": "2026-11-25",
    "ressources/marque_pages.html": "2026-11-25",
    "ressources/diplome.html": "2026-11-27",
    "ressources/fiches_avis.html": "2026-11-25",
    "ressources/charte.html": "2026-11-25",
    "ressources/bingo.html": "2026-11-25",
    "ressources/passeport.html": "2026-11-25",
    "ressources/livret_pdf.html": "2026-11-25",
    "blog/index.html": "2026-12-22",
    "utils/app_install.html": "2026-11-25",
    "utils/llms.txt": "2026-12-29",
    "blog/application-scan-code-barre-livre.html": "2026-11-24",
    "blog/archivage-classe-fin-annee.html": "2026-11-24",
    "blog/bilan-2026-livres-en-classe.html": "2026-12-22",
    "blog/cap-100-classes.html": "2026-10-20",
    "blog/comment-classer-livres.html": "2026-11-25",
    "blog/donner-envie-lire.html": "2026-11-25",
    "blog/gestion-bibliotheque-classe.html": "2026-11-25",
    "blog/logiciel-bcd-ecole.html": "2026-11-25",
    "blog/meilleurs-livres-cp.html": "2026-11-25",
    "blog/suivi-emprunts-livres-eleves.html": "2026-11-25",
    "blog/de/application-scan-code-barre-livre.html": "2026-09-13",
    "blog/de/archivage-classe-fin-annee.html": "2026-11-27",
    "blog/de/bilan-2026-livres-en-classe.html": "2026-12-22",
    "blog/de/comment-classer-livres.html": "2026-11-27",
    "blog/de/gestion-bibliotheque-classe.html": "2026-11-27",
    "blog/de/logiciel-bcd-ecole.html": "2026-11-27",
    "blog/de/meilleurs-livres-cp.html": "2026-11-27",
    "blog/de/suivi-emprunts-livres-eleves.html": "2026-11-27",
    "blog/en/application-scan-code-barre-livre.html": "2026-09-13",
    "blog/en/archivage-classe-fin-annee.html": "2026-11-27",
    "blog/en/bilan-2026-livres-en-classe.html": "2026-12-22",
    "blog/en/comment-classer-livres.html": "2026-11-27",
    "blog/en/gestion-bibliotheque-classe.html": "2026-11-27",
    "blog/en/logiciel-bcd-ecole.html": "2026-11-27",
    "blog/en/suivi-emprunts-livres-eleves.html": "2026-11-27",
}

_SITEMAP_PAGE_TEMPLATES = {
    "index": "index.html",
    "tarifs": "subscription/tarifs.html",
    "school/order": "school/order.html",
    "school/quote": "school/quote.html",
    "school/dpa": "school/dpa.html",
    "aide": "aide.html",
    "apropos": "apropos.html",
    "mentions-legales": "mentions-legales.html",
    "contact": "contact.html",
    "enseignants": "enseignants/index.html",
    "ressources": "ressources/index.html",
    "ressources/marque-pages-a-imprimer": "ressources/marque_pages.html",
    "ressources/diplome-de-lecture-a-imprimer": "ressources/diplome.html",
    "ressources/fiche-de-lecture-a-imprimer": "ressources/fiches_avis.html",
    "ressources/charte-coin-lecture-a-imprimer": "ressources/charte.html",
    "ressources/defi-lecture-bingo-a-imprimer": "ressources/bingo.html",
    "ressources/passeport-de-lecture-a-imprimer": "ressources/passeport.html",
    "ressources/convertisseur-pdf-livret-a5-a-imprimer": "ressources/livret_pdf.html",
    "blog": "blog/index.html",
    "install": "utils/app_install.html",
    "llms.txt": "utils/llms.txt",
}


@lru_cache(maxsize=1)
def _has_full_git_history() -> bool:
    """Vérifie que l'historique Git complet est disponible (excluant les clones shallow CI)."""
    if not (_REPO_ROOT / ".git").exists():
        return False
    try:
        is_shallow = subprocess.check_output(
            ["git", "rev-parse", "--is-shallow-repository"],
            cwd=_REPO_ROOT,
            text=True,
            timeout=2,
        ).strip()
        return is_shallow.lower() == "false"
    except (OSError, subprocess.SubprocessError):
        return False


@lru_cache(maxsize=128)
def _get_template_lastmod(rel_path: str) -> str:
    """Retourne la date ISO (YYYY-MM-DD) de dernière modification réelle d'un template."""
    if _has_full_git_history():
        try:
            out = subprocess.check_output(
                [
                    "git",
                    "log",
                    "-n",
                    "1",
                    "--format=%cs",
                    "--",
                    f"project/templates/{rel_path}",
                ],
                cwd=_REPO_ROOT,
                text=True,
                timeout=2,
            ).strip()
            if out:
                return out
        except (OSError, subprocess.SubprocessError):
            pass

    if rel_path in _SITEMAP_BASELINE_LASTMOD:
        return _SITEMAP_BASELINE_LASTMOD[rel_path]

    target = _TEMPLATES_ROOT / rel_path
    if target.exists():
        return datetime.fromtimestamp(target.stat().st_mtime, UTC).strftime("%Y-%m-%d")
    return "2026-11-25"


@core.app_template_global("sitemap_lastmod")
def sitemap_lastmod(page_key: str, lang: str = "fr") -> str:
    """Résout le template associé à une entrée de sitemap et retourne sa date de modification."""
    if page_key.startswith("blog/"):
        slug = page_key[len("blog/") :]
        if lang in ("en", "de"):
            localized = f"blog/{lang}/{slug}.html"
            if (_TEMPLATES_ROOT / localized).exists():
                return _get_template_lastmod(localized)
        return _get_template_lastmod(f"blog/{slug}.html")

    rel_path = _SITEMAP_PAGE_TEMPLATES.get(page_key, "index.html")
    return _get_template_lastmod(rel_path)


@core.route("/sitemap")
@core.route("/sitemap.xml")
def sitemap():
    return (
        render_template("utils/sitemap.xml"),
        200,
        {"Content-Type": "application/xml; charset=utf-8"},
    )


@main.route("/sitemap")
@main.route("/sitemap.xml")
def sitemap_redirect():
    """Redirige les anciennes URLs localisées de sitemap vers l'unique /sitemap.xml."""
    return redirect(url_for("core.sitemap"), code=301)


@core.route("/robots.txt")
@core.route("/robot.txt")
@core.route("/robots")
@core.route("/robot")
@main.route("/robots.txt")
@main.route("/robot.txt")
@main.route("/robots")
@main.route("/robot")
def robots():
    return (
        render_template("utils/robots.txt"),
        200,
        {"Content-Type": "text/plain; charset=utf-8"},
    )


@core.route("/.well-known/assetlinks.json")
@main.route("/.well-known/assetlinks.json")
def assetlinks():
    """Digital Asset Links pour la verification TWA Android (Google Play)."""
    return send_file("static/.well-known/assetlinks.json", mimetype="application/json")


@core.route("/.well-known/apple-app-site-association")
@main.route("/.well-known/apple-app-site-association")
def apple_app_site_association():
    """Apple App Site Association pour les Universal Links iOS."""
    return send_file(
        "static/.well-known/apple-app-site-association", mimetype="application/json"
    )


@core.route("/llms.txt")
@core.route("/llms")
@main.route("/llms.txt")
@main.route("/llms")
def llms():
    return (
        render_template("utils/llms.txt"),
        200,
        {"Content-Type": "text/plain; charset=utf-8"},
    )


@core.route("/healthy")
@core.route("/healthz")
@main.route("/healthy")
@main.route("/healthz")
def healthy():
    """Health check technique pour sentinelle de surveillance et load balancer."""
    try:
        db.session.execute(text("SELECT 1")).scalar()
        return (
            jsonify(
                {
                    "status": "ok",
                    "server": os.getenv("SERVER_NODE", "local"),
                    "database": "healthy",
                    "timestamp": datetime.now(UTC).isoformat(),
                }
            ),
            200,
            {"Content-Type": "application/json; charset=utf-8"},
        )
    except Exception as e:  # noqa: BLE001
        current_app.logger.error(f"Health check failed: {e}")
        return (
            jsonify(
                {
                    "status": "error",
                    "database": "unhealthy",
                    "error": str(e),
                    "timestamp": datetime.now(UTC).isoformat(),
                }
            ),
            503,
            {"Content-Type": "application/json; charset=utf-8"},
        )


INDEXNOW_KEY = os.getenv("INDEXNOW_KEY", "744d589148a54a93bfd6c066fce258a6")
KNOWN_INDEXNOW_KEYS = {
    "1452be41003e41c59435f150f75f55d8",
    "744d589148a54a93bfd6c066fce258a6",
    INDEXNOW_KEY,
}


@core.route(f"/{INDEXNOW_KEY}.txt")
@main.route(f"/{INDEXNOW_KEY}.txt")
@core.route("/<key>.txt")
@main.route("/<key>.txt")
def indexnow_key(key=None):
    valid_key = os.getenv("INDEXNOW_KEY", INDEXNOW_KEY)
    valid_keys = KNOWN_INDEXNOW_KEYS | {valid_key}
    requested = key or INDEXNOW_KEY
    if requested in valid_keys:
        return (
            requested,
            200,
            {"Content-Type": "text/plain; charset=utf-8"},
        )
    abort(404)


@core.route("/favicon.ico")
@main.route("/favicon.ico")
def favicon():
    return send_from_directory(
        os.path.join(main.root_path, "static/image"),
        "favicon.ico",
        mimetype="image/vnd.microsoft.icon",
    )


@main.route("/contact", methods=["GET", "POST"])
def contact():
    if request.method == "POST":
        name = request.form.get("name")
        firstname = request.form.get("firstname")
        email = request.form.get("email")
        message = request.form.get("message")

        # Vérification hCaptcha (ignorée si la clé secrète n'est pas configurée)
        hcaptcha_secret = os.getenv("HCAPTCHA_SECRET_KEY", "")
        if hcaptcha_secret:
            captcha_token = request.form.get("h-captcha-response", "")
            if not captcha_token:
                flash(_("Veuillez compléter le CAPTCHA."), "error")
                return redirect(url_for("main.contact"))
            try:
                r = requests.post(
                    "https://api.hcaptcha.com/siteverify",
                    data={"secret": hcaptcha_secret, "response": captcha_token},
                    timeout=5,
                )
                if not r.json().get("success"):
                    flash(_("CAPTCHA invalide. Veuillez réessayer."), "error")
                    return redirect(url_for("main.contact"))
            except Exception:  # noqa: BLE001, S110
                pass

        if not name or not firstname or not email or not message:
            flash(_("Veuillez remplir tous les champs."), "danger")
            return redirect(url_for("main.contact"))

        # envoi d'un email à l'administrateur
        send_email_to_me(
            "Contact de " + name + " " + firstname,
            "Email: "
            + email
            + "\n"
            + "Nom: "
            + name
            + " "
            + firstname
            + "\n\n"
            + message,
        )

        # envoi d'un email de confirmation à l'utilisateur
        send_email_confirmation(name, firstname, email)

        flash(
            _(
                "Votre message a été envoyé avec succès. Vous avez reçu un email de confirmation."
            ),
            "success",
        )

        return redirect(url_for("main.contact"))

    user = get_user(current_user.id) if current_user.is_authenticated else None

    return render_template(
        "contact.html",
        user=user,
        hcaptcha_site_key=os.getenv("HCAPTCHA_SITE_KEY", ""),
    )


def send_feedback_notification(user, feedback_obj):
    admin_email = os.getenv("MAIL_USERNAME")
    if not admin_email:
        return

    category_labels = {
        "suggestion": "Suggestion d'amélioration",
        "bug": "Signalement de bug",
        "general": "Avis général",
    }
    cat_label = category_labels.get(feedback_obj.category, feedback_obj.category)

    subject = f"[Retour - {cat_label}] {feedback_obj.subject}"
    body = (
        f"Nouveau retour utilisateur sur LivresEnClasse :\n\n"
        f"Auteur : {user.name or 'Non renseigné'} ({user.email})\n"
        f"ID Utilisateur : {user.id}\n"
        f"Type : {cat_label}\n"
        f"Sujet : {feedback_obj.subject}\n"
        f"Page indiquée : {feedback_obj.page_url or 'Non spécifiée'}\n"
        f"Navigateur : {feedback_obj.user_agent or 'Non spécifié'}\n"
        f"Date : {feedback_obj.created_at.strftime('%d/%m/%Y à %H:%M')}\n\n"
        f"Message :\n{feedback_obj.message}\n\n"
        f"---\n"
        f"Vous pouvez répondre directement à cet email pour échanger avec l'utilisateur."
    )

    app = current_app._get_current_object()
    msg = Message(
        subject,
        sender=admin_email,
        recipients=[admin_email],
        reply_to=user.email,
    )
    msg.body = body
    thr = Thread(target=send_email_async, args=[app, msg])
    thr.start()


@main.route("/feedback", methods=["GET", "POST"])
@login_required
def feedback():
    if request.method == "POST":
        category = request.form.get("category", "suggestion").strip()
        subject = request.form.get("subject", "").strip()
        message = request.form.get("message", "").strip()
        page_url = request.form.get("page_url", "").strip()

        if not subject or not message:
            flash(
                _("Veuillez renseigner l'objet et la description de votre retour."),
                "danger",
            )
            return redirect(url_for("main.feedback", type=category))

        valid_categories = {"suggestion", "bug", "general"}
        if category not in valid_categories:
            category = "suggestion"

        user_agent_str = request.user_agent.string if request.user_agent else None
        if user_agent_str and len(user_agent_str) > 255:
            user_agent_str = user_agent_str[:255]

        new_feedback = Feedback(
            user_id=current_user.id,
            author_name=current_user.name,
            author_email=current_user.email,
            category=category,
            subject=subject[:200],
            message=message,
            page_url=page_url[:255] if page_url else None,
            user_agent=user_agent_str,
            status="nouveau",
        )
        db.session.add(new_feedback)
        db.session.commit()

        # Envoi de la notification par courriel à l'administrateur
        try:
            send_feedback_notification(current_user, new_feedback)
        except Exception:
            current_app.logger.exception(
                "Erreur lors de l'envoi de la notification de feedback"
            )

        flash(
            _(
                "Votre retour a été transmis avec succès. Merci pour votre aide précieuse !"
            ),
            "success",
        )
        return redirect(url_for("main.feedback"))

    initial_type = request.args.get("type", "suggestion")
    initial_url = request.args.get("url", "")
    return render_template(
        "feedback.html",
        initial_type=initial_type,
        initial_url=initial_url,
    )


@main.route("/legal")
@main.route("/impressum")
@main.route("/mentions_legales")
@main.route("/mentions-legales")
def mentions_legales():
    return render_template("mentions-legales.html")


@main.route("/about")
@main.route("/ueber-uns")
@main.route("/apropos")
def apropos():
    return render_template("apropos.html")


@main.route("/help")
@main.route("/hilfe")
@main.route("/aide")
def aide():
    return render_template("aide.html")


# SEO Dynamic Routes
def render_editorial_template(folder, slug, error_msg):
    lang = str(get_locale())
    templates_to_try = [
        f"{folder}/{lang}/{slug}.html",
        f"{folder}/fr/{slug}.html",
        f"{folder}/{slug}.html",
    ]
    for tmpl in templates_to_try:
        try:
            return render_template(tmpl)
        except jinja2.TemplateNotFound:
            continue
    return render_template("error.html", error=error_msg), 404


@main.route("/blog")
def blog_index():
    return render_template("blog/index.html")


@main.route("/blog/<path:article_slug>")
def blog_article(article_slug):
    return render_editorial_template("blog", article_slug, _("Article non trouvé"))


@main.route("/teachers")
@main.route("/lehrkraefte")
@main.route("/enseignants")
def enseignants_index():
    return render_template("enseignants/index.html")


@main.route("/teachers/<path:guide_slug>")
@main.route("/lehrkraefte/<path:guide_slug>")
@main.route("/enseignants/<path:guide_slug>")
def enseignants_guide(guide_slug):
    return render_editorial_template("enseignants", guide_slug, _("Guide non trouvé"))


@main.route("/install")
def install():
    return render_template("utils/app_install.html")


# Error handling
@main.app_errorhandler(HTTPException)
def page_not_found(e):
    if e.code and e.code >= 500:
        try:
            from flask_login import current_user

            from .discord_notifications import notify_app_exception

            user_mail = current_user.email if current_user.is_authenticated else None
            notify_app_exception(
                error_name=str(e),
                route=request.path,
                method=request.method,
                user_email=user_mail,
            )
        except Exception:  # noqa: BLE001, S110
            pass
    return render_template("error.html", error=e), e.code


# PWA code
@core.route("/manifest.json")
@main.route("/manifest.json")
def serve_manifest():
    return send_file("manifest.json", mimetype="application/manifest+json")


@core.route("/sw.js")
@main.route("/sw.js")
def serve_sw():
    response = send_file("static/javascript/sw.js", mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Service-Worker-Allowed"] = "/"
    return response


@core.route("/offline")
@main.route("/offline")
def offline():
    """Page de fallback affichee par le Service Worker quand hors ligne."""
    return render_template("offline.html"), 200


@core.route("/api/student_books_read")
@main.route("/api/student_books_read")
@login_required
def api_student_books_read():
    date_from = request.args.get("from")
    date_to = request.args.get("to")
    if not date_from or not date_to:
        return jsonify({"labels": [], "data": []})
    results = get_books_read_by_students(current_user.id, date_from, date_to)
    labels = [r[0] for r in results]
    data = [r[1] for r in results]
    return jsonify({"labels": labels, "data": data})


# 1x1 transparent PNG pixel for email open tracking
TRACKING_PIXEL_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x00\x00"
    b"\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


@core.route("/email/track/<token>.png", methods=["GET", "HEAD"])
@core.route("/email/track/<token>", methods=["GET", "HEAD"])
@main.route("/email/track/<token>.png", methods=["GET", "HEAD"])
@main.route("/email/track/<token>", methods=["GET", "HEAD"])
def email_track(token):
    delivery = NewsletterDelivery.query.filter_by(tracking_token=token).first()
    if delivery:
        now = datetime.now(UTC)
        if delivery.opened_at is None:
            delivery.opened_at = now
            if delivery.campaign:
                delivery.campaign.open_count = (delivery.campaign.open_count or 0) + 1
        delivery.open_count = (delivery.open_count or 0) + 1
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()

    response = Response(TRACKING_PIXEL_PNG, mimetype="image/png")
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response
