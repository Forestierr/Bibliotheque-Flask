import json
import logging
import os
import urllib.request
from threading import Thread

logger = logging.getLogger(__name__)

DISCORD_ROLE_CRITICAL = os.getenv("DISCORD_ROLE_CRITICAL", "")
DISCORD_ROLE_INFO = os.getenv("DISCORD_ROLE_INFO", "")

WEBHOOK_APP_EVENTS = os.getenv("DISCORD_WEBHOOK_APP_EVENTS", "")
WEBHOOK_APP_ERRORS = os.getenv("DISCORD_WEBHOOK_APP_ERRORS", "")


def _send_discord_payload_async(webhook_url, payload):
    """Envoie un payload JSON à un webhook Discord de manière asynchrone (thread)."""
    if not webhook_url:
        return

    def _worker():
        try:
            req = urllib.request.Request(
                webhook_url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "LivresEnClasse-Notifier/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read()
        except Exception as e:  # noqa: BLE001
            logger.debug(f"Impossible d'expédier le webhook Discord : {e}")

    Thread(target=_worker, daemon=True).start()


def notify_new_user_signup(name, email, preferred_language="fr"):
    """Notifie dans #app-event qu'un nouvel enseignant s'est inscrit."""
    if not WEBHOOK_APP_EVENTS:
        return
    flag = (
        "🇫🇷"
        if preferred_language == "fr"
        else ("🇬🇧" if preferred_language == "en" else "🇩🇪")
    )
    mention = f"<@&{DISCORD_ROLE_INFO}>" if DISCORD_ROLE_INFO else ""
    payload = {
        "username": "Livres en Classe (Événements)",
        "avatar_url": "https://livresenclasse.com/static/img/logo.png",
        "content": mention,
        "embeds": [
            {
                "title": f"🎉 Nouvel enseignant inscrit {flag}",
                "description": "Un nouvel utilisateur a créé son compte sur **livresenclasse.com**.",
                "color": 5793266,  # Bleu Discord
                "fields": [
                    {"name": "Nom", "value": name or "(Non renseigné)", "inline": True},
                    {"name": "Email", "value": email, "inline": True},
                    {
                        "name": "Langue",
                        "value": preferred_language.upper(),
                        "inline": True,
                    },
                ],
                "footer": {"text": "Modèle SaaS Freemium · Essai 14 jours"},
            }
        ],
    }
    _send_discord_payload_async(WEBHOOK_APP_EVENTS, payload)


def notify_stripe_subscription_activated(customer_email, plan_name, amount_str):
    """Notifie dans #app-event d'un nouvel abonnement Premium payant."""
    if not WEBHOOK_APP_EVENTS:
        return
    mention = f"<@&{DISCORD_ROLE_INFO}>" if DISCORD_ROLE_INFO else ""
    payload = {
        "username": "Livres en Classe (Stripe)",
        "avatar_url": "https://livresenclasse.com/static/img/logo.png",
        "content": mention,
        "embeds": [
            {
                "title": "💳 Nouvel Abonnement Premium Activé !",
                "description": f"L'enseignant **{customer_email}** a souscrit à la formule **{plan_name}**.",
                "color": 5763719,  # Vert Discord
                "fields": [
                    {"name": "Formule", "value": plan_name, "inline": True},
                    {"name": "Tarif", "value": amount_str, "inline": True},
                    {
                        "name": "Statut Stripe",
                        "value": "Actif (Paiement validé)",
                        "inline": True,
                    },
                ],
                "footer": {"text": "Stripe Webhook checkout.session.completed"},
            }
        ],
    }
    _send_discord_payload_async(WEBHOOK_APP_EVENTS, payload)


def notify_app_exception(error_name, route, method="GET", user_email=None):
    """Notifie dans #app-errors d'une erreur 500 ou exception critique."""
    if not WEBHOOK_APP_ERRORS:
        return
    mention = f"<@&{DISCORD_ROLE_CRITICAL}>" if DISCORD_ROLE_CRITICAL else ""
    payload = {
        "username": "Livres en Classe (Erreurs)",
        "avatar_url": "https://livresenclasse.com/static/img/logo.png",
        "content": mention,
        "embeds": [
            {
                "title": "🚨 Erreur HTTP 500 / Exception Backend",
                "description": "Une exception non interceptée s'est produite lors d'une requête.",
                "color": 15158332,  # Rouge Discord
                "fields": [
                    {"name": "Route", "value": f"`{method} {route}`", "inline": True},
                    {
                        "name": "Utilisateur",
                        "value": user_email or "Anonyme",
                        "inline": True,
                    },
                    {
                        "name": "Détails",
                        "value": f"```{str(error_name)[:500]}```",
                        "inline": False,
                    },
                ],
                "footer": {"text": "Alerte critique application"},
            }
        ],
    }
    _send_discord_payload_async(WEBHOOK_APP_ERRORS, payload)


def _get_pinterest_webhook_url() -> str:
    return (
        os.getenv("DISCORD_WEBHOOK_PINTEREST")
        or os.getenv("DISCORD_WEBHOOK_APP_EVENTS")
        or WEBHOOK_APP_EVENTS
        or ""
    ).strip()


def notify_pinterest_drafts_ready(
    batch, admin_url="https://livresenclasse.com/fr/admin/pinterest"
):
    """Notifie sur Discord qu'un nouveau lot Pinterest (FR/EN/DE) attend validation."""
    webhook_url = _get_pinterest_webhook_url()
    if not webhook_url:
        return
    mention = f"<@&{DISCORD_ROLE_INFO}>" if DISCORD_ROLE_INFO else ""
    sched_str = (
        batch.scheduled_for.strftime("%d/%m/%Y à %H:%M UTC")
        if getattr(batch, "scheduled_for", None)
        else "À définir"
    )
    mode_label = (
        "IA Hybride (Gemini Imagen)"
        if getattr(batch, "visual_mode", "") == "ai_hybrid"
        else "Template Graphique"
    )
    payload = {
        "username": "Livres en Classe (Pinterest)",
        "avatar_url": "https://livresenclasse.com/static/image/icons/logo-w-512x512.png",
        "content": mention,
        "embeds": [
            {
                "title": "📌 Nouveaux brouillons Pinterest prêts à valider (FR / EN / DE)",
                "description": (
                    f"**Sujet :** {batch.topic}\n\n"
                    f"Valide ou corrige les 3 épingles avant publication automatique : {admin_url}"
                ),
                "color": 15105570,  # Ambre
                "fields": [
                    {"name": "Créneau prévu", "value": sched_str, "inline": True},
                    {"name": "Mode visuel", "value": mode_label, "inline": True},
                    {
                        "name": "Langues",
                        "value": "🇫🇷 FR · 🇬🇧 EN · 🇩🇪 DE",
                        "inline": True,
                    },
                ],
                "footer": {
                    "text": f"Lot #{batch.id} · Validation requise avant publication"
                },
            }
        ],
    }
    _send_discord_payload_async(webhook_url, payload)


def notify_pinterest_published(batch, published_count: int, failed_count: int):
    """Notifie sur Discord du résultat de la publication automatique Pinterest."""
    webhook_url = _get_pinterest_webhook_url()
    if not webhook_url:
        return
    is_error = failed_count > 0
    color = (
        15158332
        if (is_error and published_count == 0)
        else (15105570 if is_error else 5763719)
    )
    icon = "✅" if not is_error else ("⚠️" if published_count > 0 else "❌")
    payload = {
        "username": "Livres en Classe (Pinterest)",
        "avatar_url": "https://livresenclasse.com/static/image/icons/logo-w-512x512.png",
        "embeds": [
            {
                "title": f"{icon} Publication Pinterest — Lot #{batch.id}",
                "description": f"**Sujet :** {batch.topic}",
                "color": color,
                "fields": [
                    {"name": "Publiées", "value": str(published_count), "inline": True},
                    {"name": "Erreurs", "value": str(failed_count), "inline": True},
                    {"name": "Statut lot", "value": batch.status, "inline": True},
                ],
                "footer": {"text": "Pinterest API v5 · Livres en Classe"},
            }
        ],
    }
    _send_discord_payload_async(webhook_url, payload)
