"""
Calendrier éditorial Livres en Classe & calcul des créneaux de publication
(2 fois par semaine : Mercredi et Dimanche).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

# Mercredi = 2, Dimanche = 6 (convention Python datetime.weekday())
PUBLISH_WEEKDAYS = (2, 6)
SUPPORTED_LANGS = ("fr", "en", "de")

BASE_SITE_URL = "https://livresenclasse.com"


@dataclass(frozen=True)
class EditorialTopic:
    slug: str
    topic: str
    pillar: str
    target_path: str
    preferred_screenshot: str | None = None
    suggested_visual_style: str | None = None


# Catalogue éditorial evergreen aligné sur les vraies pages & ressources de livresenclasse.com
EDITORIAL_CATALOG: tuple[EditorialTopic, ...] = (
    EditorialTopic(
        slug="passeport-lecture",
        topic="Passeport de lecture à imprimer gratuitement pour motiver les élèves toute l'année",
        pillar="ressource",
        target_path="/ressources/passeport-de-lecture-a-imprimer",
        preferred_screenshot="1_dashboard_desktop.png",
    ),
    EditorialTopic(
        slug="scan-isbn-smartphone",
        topic="Cataloguer 100 livres de classe en 15 minutes en scannant les codes-barres ISBN au smartphone",
        pillar="fonctionnalite",
        target_path="/",
        preferred_screenshot="2_livres_desktop.png",
    ),
    EditorialTopic(
        slug="diplome-lecture",
        topic="Diplôme de lecteur à imprimer et personnaliser pour célébrer les paliers de lecture en classe",
        pillar="ressource",
        target_path="/ressources/diplome-de-lecture-a-imprimer",
        preferred_screenshot="3_eleves_desktop.png",
    ),
    EditorialTopic(
        slug="bingo-lecture",
        topic="Défi Bingo Lecture à imprimer : 16 missions ludiques pour faire découvrir de nouveaux genres aux élèves",
        pillar="ressource",
        target_path="/ressources/defi-lecture-bingo-a-imprimer",
        preferred_screenshot="1_dashboard_desktop.png",
    ),
    EditorialTopic(
        slug="charte-coin-lecture",
        topic="Charte du coin lecture à afficher : 5 règles positives pour un espace lecture calme et autonome",
        pillar="ressource",
        target_path="/ressources/charte-coin-lecture-a-imprimer",
        preferred_screenshot="1_dashboard_desktop.png",
    ),
    EditorialTopic(
        slug="marque-pages-avis",
        topic="Marque-pages critiques littéraires à imprimer : les élèves notent leur livre et le recommandent à la classe",
        pillar="ressource",
        target_path="/ressources/marque-pages-a-imprimer",
        preferred_screenshot="2_livres_desktop.png",
    ),
    EditorialTopic(
        slug="fiche-de-lecture",
        topic="Fiches de lecture et avis d'élèves à imprimer pour garder une trace simple des lectures personnelles",
        pillar="ressource",
        target_path="/ressources/fiche-de-lecture-a-imprimer",
        preferred_screenshot="3_eleves_desktop.png",
    ),
    EditorialTopic(
        slug="fini-cahiers-emprunts",
        topic="Remplacer le cahier d'emprunt papier par une bibliothèque de classe numérique gratuite et sans douchette",
        pillar="fonctionnalite",
        target_path="/",
        preferred_screenshot="1_dashboard_desktop.png",
    ),
    EditorialTopic(
        slug="etiquettes-bacs-livres",
        topic="Organiser les bacs de livres par thèmes et niveaux grâce aux étiquettes de bibliothèque à imprimer",
        pillar="ressource",
        target_path="/ressources/etiquettes",
        preferred_screenshot="2_livres_desktop.png",
    ),
    EditorialTopic(
        slug="suivi-retards-emprunts",
        topic="Comment éviter les livres perdus en fin d'année scolaire grâce au suivi automatique des emprunts et retards",
        pillar="conseil_classe",
        target_path="/",
        preferred_screenshot="3_eleves_desktop.png",
    ),
    EditorialTopic(
        slug="convertisseur-livret-a5",
        topic="Créer facilement des petits livrets A5 imprimables recto-verso pour les carnets de lecture des élèves",
        pillar="ressource",
        target_path="/ressources/convertisseur-pdf-livret-a5-a-imprimer",
        preferred_screenshot="2_livres_desktop.png",
    ),
    EditorialTopic(
        slug="quart-heure-lecture",
        topic="Installer le quart d'heure de lecture quotidien en primaire : conseils pratiques et suivi des lectures",
        pillar="conseil_classe",
        target_path="/ressources",
        preferred_screenshot="1_dashboard_desktop.png",
    ),
    EditorialTopic(
        slug="autonomie-emprunts-eleves",
        topic="Rendre les élèves autonomes dans la gestion des prêts et retours de la bibliothèque de classe",
        pillar="conseil_classe",
        target_path="/enseignants",
        preferred_screenshot="3_eleves_desktop.png",
    ),
    EditorialTopic(
        slug="codes-barres-bibliotheque",
        topic="Imprimer ses propres planches de codes-barres pour équiper les livres sans ISBN et les albums jeunesse",
        pillar="ressource",
        target_path="/ressources/codes-barres",
        preferred_screenshot="2_livres_desktop.png",
    ),
)


def build_destination_url(
    target_path: str, lang: str, campaign_slug: str = "pinterest-auto"
) -> str:
    """Construit l'URL canonique localisée (/{lang}/...) avec paramètres UTM propres."""
    clean_lang = lang if lang in SUPPORTED_LANGS else "fr"
    clean_path = (target_path or "/").strip()
    if clean_path.startswith(("http://", "https://")):
        return clean_path
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    # Éviter de doubler le préfixe de langue si déjà présent
    for code in SUPPORTED_LANGS:
        if clean_path == f"/{code}" or clean_path.startswith(f"/{code}/"):
            clean_path = clean_path[len(code) + 1 :] or "/"
            break
    url = f"{BASE_SITE_URL}/{clean_lang}{clean_path}"
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}utm_source=pinterest&utm_medium=organic&utm_campaign={campaign_slug}"


def get_next_publish_slots(
    from_dt: datetime | None = None,
    count: int = 4,
    publish_hour_utc: int = 16,
) -> list[datetime]:
    """
    Retourne les `count` prochains créneaux Mercredi / Dimanche à `publish_hour_utc`:00 UTC.
    """
    now = from_dt or datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    hour = max(0, min(23, int(publish_hour_utc)))
    slots: list[datetime] = []
    candidate_day = now.date()

    while len(slots) < count:
        if candidate_day.weekday() in PUBLISH_WEEKDAYS:
            slot_dt = datetime(
                candidate_day.year,
                candidate_day.month,
                candidate_day.day,
                hour,
                0,
                0,
                tzinfo=UTC,
            )
            if slot_dt > now:
                slots.append(slot_dt)
        candidate_day += timedelta(days=1)

    return slots


def pick_next_editorial_topic(used_topics: list[str] | None = None) -> EditorialTopic:
    """
    Sélectionne le prochain sujet du catalogue éditorial en évitant les sujets récemment utilisés.
    """
    recent = {t.strip().lower() for t in (used_topics or []) if t}
    for item in EDITORIAL_CATALOG:
        if item.topic.strip().lower() not in recent:
            return item
    # Tous les sujets ont déjà été utilisés : on repart en rotation depuis le plus ancien
    if used_topics:
        idx = len(used_topics) % len(EDITORIAL_CATALOG)
        return EDITORIAL_CATALOG[idx]
    return EDITORIAL_CATALOG[0]


def get_available_target_paths() -> list[tuple[str, str]]:
    """Retourne les chemins de destination proposés dans le formulaire admin."""
    return [
        ("/", "Accueil — Livres en Classe"),
        ("/ressources", "Catalogue des ressources imprimables"),
        (
            "/ressources/passeport-de-lecture-a-imprimer",
            "Passeport de lecture à imprimer",
        ),
        ("/ressources/diplome-de-lecture-a-imprimer", "Diplôme de lecture à imprimer"),
        ("/ressources/defi-lecture-bingo-a-imprimer", "Défi Bingo Lecture à imprimer"),
        ("/ressources/charte-coin-lecture-a-imprimer", "Charte du coin lecture"),
        ("/ressources/marque-pages-a-imprimer", "Marque-pages avis & emprunt"),
        ("/ressources/fiche-de-lecture-a-imprimer", "Fiches de lecture & avis"),
        ("/ressources/etiquettes", "Étiquettes de bacs de livres"),
        ("/ressources/codes-barres", "Planches de codes-barres"),
        (
            "/ressources/convertisseur-pdf-livret-a5-a-imprimer",
            "Convertisseur PDF Livret A5",
        ),
        ("/enseignants", "Guides enseignants"),
        ("/blog", "Blog pédagogique"),
    ]
