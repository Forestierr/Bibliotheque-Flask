"""
scheduler.py - Thread d'arrière-plan pour les tâches de maintenance serveur.
Remplace les tâches cron externes pour :
1. La réinitialisation hebdomadaire des scans le dimanche à 00:00:00 UTC.
2. La rétrogradation en mode gratuit des abonnements résiliés dont l'échéance est passée.
"""

import json
import logging
import os
import random
import threading
import time
from datetime import UTC, datetime

from . import db
from .models import School, User, get_current_scan_period_start

logger = logging.getLogger(__name__)

_scheduler_lock = threading.Lock()
_scheduler_started = False


def reset_weekly_scans(app) -> int:
    """
    Réinitialise le compteur de scans à 0 pour les comptes gratuits
    si la période courante a changé (chaque dimanche à 00:00:00 UTC).
    Retourne le nombre d'utilisateurs réinitialisés.
    """
    with app.app_context():
        now = datetime.now(UTC)
        period_start = get_current_scan_period_start(now)

        query = User.query.filter(
            User.plan == "free",
            User.free_scans_used > 0,
            db.or_(
                db.and_(
                    User.last_scan_reset_at.is_(None),
                    User.created_at < period_start,
                ),
                User.last_scan_reset_at < period_start,
            ),
        )

        candidates = query.all()
        if not candidates:
            return 0

        for u in candidates:
            u.free_scans_used = 0
            u.last_scan_reset_at = now

        try:
            db.session.commit()
            logger.info(
                "Scheduler: %d compte(s) gratuit(s) réinitialisé(s) à 0 scans.",
                len(candidates),
            )
            return len(candidates)
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            logger.error(
                "Scheduler: Erreur lors de la réinitialisation des scans : %s", e
            )
            return 0
        finally:
            db.session.remove()


def downgrade_expired_subscriptions(app) -> int:
    """
    Bascule automatiquement sur le plan gratuit ('free') les utilisateurs premium
    dont la date de fin d'abonnement est échue (subscription_end_at <= now).
    Ne dégrade JAMAIS un Membre Fondateur.
    Retourne le nombre d'utilisateurs rétrogradés.
    """
    with app.app_context():
        now = datetime.now(UTC)

        # Les utilisateurs premium non-fondateurs dont l'accès est arrivé à échéance
        expired_users = User.query.filter(
            User.plan == "premium",
            User.plan != "founder",
            User.subscription_end_at.isnot(None),
            User.subscription_end_at <= now,
        ).all()

        if not expired_users:
            return 0

        for u in expired_users:
            u.plan = "free"
            u.stripe_subscription_status = "canceled"
            u.subscription_end_at = None
            u.trial_ends_at = None

        try:
            db.session.commit()
            logger.info(
                "Scheduler: %d compte(s) premium échu(s) basculé(s) en mode gratuit.",
                len(expired_users),
            )
            return len(expired_users)
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            logger.error(
                "Scheduler: Erreur lors de la rétrogradation des abonnements échus : %s",
                e,
            )
            return 0
        finally:
            db.session.remove()


def send_renewal_reminders(app, window_days: int = 30) -> int:
    """
    Envoie l'e-mail de rappel de renouvellement aux utilisateurs premium non-fondateurs
    dont l'abonnement annuel arrive à échéance sous 30 jours (subscription_end_at <= now + 30 days)
    et n'ayant pas encore reçu le rappel (renewal_reminder_sent is False).
    Retourne le nombre d'e-mails envoyés.
    """
    from datetime import timedelta

    with app.app_context():
        now = datetime.now(UTC)
        threshold = now + timedelta(days=window_days)

        candidates = User.query.filter(
            User.plan == "premium",
            User.plan != "founder",
            User.subscription_end_at.isnot(None),
            User.subscription_end_at > now,
            User.subscription_end_at <= threshold,
            User.renewal_reminder_sent.is_(False),
        ).all()

        if not candidates:
            return 0

        sent_count = 0
        from .email import send_email_subscription_renewal_reminder

        for u in candidates:
            try:
                send_email_subscription_renewal_reminder(u)
                u.renewal_reminder_sent = True
                sent_count += 1
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "Scheduler: Échec d'envoi du rappel de renouvellement à %s : %s",
                    u.email,
                    e,
                )

        try:
            db.session.commit()
            logger.info(
                "Scheduler: %d rappel(s) de renouvellement envoyé(s).",
                sent_count,
            )
            return sent_count
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            logger.error(
                "Scheduler: Erreur commit rappels de renouvellement : %s",
                e,
            )
            return 0
        finally:
            db.session.remove()


def _collect_school_admin_recipients(school: School) -> list[str]:
    """Retourne les e-mails uniques des administrateurs/gestionnaires + billing_email d'une école."""
    recipients: list[str] = []
    for m in school.members:
        if m.is_admin_role and m.user and m.user.email:
            email = m.user.email.strip()
            if email and email not in recipients:
                recipients.append(email)
    if school.billing_email:
        be = school.billing_email.strip()
        if be and be not in recipients:
            recipients.append(be)
    return recipients


def _resolve_school_locale(school: School) -> str:
    """Détermine la langue préférée pour les e-mails automatiques d'un établissement (fr/en/de)."""
    for m in school.members:
        if m.is_admin_role and m.user:
            pref = getattr(m.user, "preferred_language", None)
            if isinstance(pref, str) and pref.lower() in ("fr", "en", "de"):
                return pref.lower()
    country = (school.country or "").strip().upper()
    if country in ("DE", "AT"):
        return "de"
    if country in ("GB", "UK", "US", "IE", "AU", "NZ"):
        return "en"
    return "fr"


def expire_lapsed_schools(app) -> int:
    """Bascule en statut 'expired' les établissements dont l'échéance est dépassée."""
    with app.app_context():
        now = datetime.now(UTC)
        lapsed = School.query.filter(
            School.status.in_(("active", "trial")),
            School.subscription_expires_at.isnot(None),
            School.subscription_expires_at <= now,
        ).all()
        if not lapsed:
            return 0
        for school in lapsed:
            school.status = "expired"
        try:
            db.session.commit()
            logger.info(
                "Scheduler: %d établissement(s) échu(s) basculé(s) en statut expired.",
                len(lapsed),
            )
            return len(lapsed)
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            logger.error("Scheduler: Erreur expiration établissements : %s", e)
            return 0
        finally:
            db.session.remove()


def send_school_grace_reminders(app, window_days: int = 7) -> int:
    """Envoie un rappel à J-7 avant la fin de la période de grâce 30j des écoles en statut 'trial'."""
    from datetime import timedelta

    with app.app_context():
        now = datetime.now(UTC)
        threshold = now + timedelta(days=window_days)
        candidates = School.query.filter(
            School.status == "trial",
            School.subscription_expires_at.isnot(None),
            School.subscription_expires_at > now,
            School.subscription_expires_at <= threshold,
            School.grace_reminder_sent.is_(False),
        ).all()
        if not candidates:
            return 0

        from flask_babel import force_locale

        from .email import send_email_school_grace_reminder

        sent = 0
        for school in candidates:
            recipients = _collect_school_admin_recipients(school)
            if not recipients:
                continue
            pending_inv = next(
                (inv for inv in school.invoices if inv.status == "pending"), None
            )
            hosted_url = pending_inv.hosted_invoice_url if pending_inv else None
            school_lang = _resolve_school_locale(school)
            try:
                with force_locale(school_lang):
                    send_email_school_grace_reminder(
                        school, recipients, hosted_invoice_url=hosted_url
                    )
                school.grace_reminder_sent = True
                sent += 1
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "Scheduler: Échec rappel fin de grâce école %s : %s",
                    school.id,
                    e,
                )
        try:
            db.session.commit()
            return sent
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            logger.error("Scheduler: Erreur commit rappels grâce école : %s", e)
            return 0
        finally:
            db.session.remove()


def send_school_renewal_reminders(app, window_days: int = 30) -> int:
    """Envoie un rappel annuel à J-30 avant l'échéance des établissements actifs."""
    from datetime import timedelta

    with app.app_context():
        now = datetime.now(UTC)
        threshold = now + timedelta(days=window_days)
        candidates = School.query.filter(
            School.status == "active",
            School.subscription_expires_at.isnot(None),
            School.subscription_expires_at > now,
            School.subscription_expires_at <= threshold,
            School.renewal_reminder_sent.is_(False),
        ).all()
        if not candidates:
            return 0

        from flask_babel import force_locale

        from .email import send_email_school_renewal_reminder

        sent = 0
        for school in candidates:
            recipients = _collect_school_admin_recipients(school)
            if not recipients:
                continue
            school_lang = _resolve_school_locale(school)
            try:
                with force_locale(school_lang):
                    send_email_school_renewal_reminder(school, recipients)
                school.renewal_reminder_sent = True
                sent += 1
            except Exception as e:  # noqa: BLE001
                logger.warning(
                    "Scheduler: Échec rappel renouvellement école %s : %s",
                    school.id,
                    e,
                )
        try:
            db.session.commit()
            return sent
        except Exception as e:  # noqa: BLE001
            db.session.rollback()
            logger.error("Scheduler: Erreur commit rappels renouvellement école : %s", e)
            return 0
        finally:
            db.session.remove()


def _should_run_tasks(app, min_interval_seconds: int) -> bool:
    """
    Coordination multi-workers (Gunicorn -w 4) via un fichier horodaté dans instance/.
    Permet d'éviter que plusieurs workers n'exécutent simultanément les mêmes requêtes.
    """
    lock_file = os.path.join(app.instance_path, ".scheduler_last_run.json")
    now_ts = time.time()

    try:
        os.makedirs(app.instance_path, exist_ok=True)
        if os.path.exists(lock_file):
            try:
                with open(lock_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    last_run = data.get("last_run", 0)
                    if now_ts - last_run < min_interval_seconds:
                        return False
            except Exception:  # noqa: BLE001, S110
                pass

        # Écriture du nouvel horodatage
        with open(lock_file, "w", encoding="utf-8") as f:
            json.dump({"last_run": now_ts}, f)
        return True
    except Exception as e:  # noqa: BLE001
        logger.debug("Scheduler: Impossible de vérifier le lock multi-workers : %s", e)
        return True


def run_maintenance_tasks(app, min_interval_seconds: int = 600) -> dict:
    """
    Exécute toutes les tâches de maintenance serveur si l'intervalle est respecté.
    Retourne un résumé d'exécution.
    """
    if not _should_run_tasks(app, min_interval_seconds):
        return {"executed": False, "reason": "rate_limited"}

    scans_reset = reset_weekly_scans(app)
    downgraded = downgrade_expired_subscriptions(app)
    renewals_sent = send_renewal_reminders(app)
    schools_expired = expire_lapsed_schools(app)
    school_grace_reminders = send_school_grace_reminders(app)
    school_renewal_reminders = send_school_renewal_reminders(app)

    pinterest_result = {}
    try:
        from .pinterest.workflow import run_pinterest_automation_tick

        pinterest_result = run_pinterest_automation_tick(app)
    except Exception as e:  # noqa: BLE001
        logger.error("Scheduler: Erreur lors du cycle Pinterest : %s", e)

    return {
        "executed": True,
        "scans_reset": scans_reset,
        "downgraded_subscriptions": downgraded,
        "renewals_sent": renewals_sent,
        "schools_expired": schools_expired,
        "school_grace_reminders": school_grace_reminders,
        "school_renewal_reminders": school_renewal_reminders,
        "pinterest": pinterest_result,
    }


def start_background_scheduler(app, interval_seconds: int = 600):
    """
    Démarre un thread d'arrière-plan (daemon) dans le processus Flask
    pour exécuter périodiquement les tâches de maintenance.
    Ignoré si l'application est en mode TESTING.
    """
    global _scheduler_started

    if app.config.get("TESTING"):
        return None

    with _scheduler_lock:
        if _scheduler_started:
            return None
        _scheduler_started = True

    def _worker():
        logger.info(
            "Scheduler d'arrière-plan démarré (intervalle: %d secondes).",
            interval_seconds,
        )
        # Attente initiale étalée (5-10 secondes) pour éviter les accès simultanés entre workers Gunicorn
        time.sleep(5 + random.uniform(0, 5))

        while True:
            try:
                run_maintenance_tasks(app, min_interval_seconds=interval_seconds - 30)
            except Exception as e:  # noqa: BLE001
                logger.error(
                    "Erreur inattendue dans le scheduler d'arrière-plan : %s", e
                )

            time.sleep(interval_seconds)

    thread = threading.Thread(
        target=_worker, name="server-maintenance-scheduler", daemon=True
    )
    thread.start()
    return thread
