"""
config_plans.py: Configuration centralisée des quotas freemium, de la tarification et de la période d'essai.
Modifier ces constantes permet d'ajuster l'ensemble des règles de l'application en un seul endroit.
"""

# Quotas et limites du plan gratuit (Free)
MAX_FREE_STUDENTS = 30
MAX_FREE_BOOKS = 100
MAX_FREE_SCANS = (
    30  # 30 scans de codes-barres par semaine (remis à zéro chaque dimanche à 00:00:00)
)
FREE_HISTORY_MONTHS = 10
TRIAL_PERIOD_DAYS = 0

# Devise et tarification
DEFAULT_CURRENCY = "CHF"
PRICE_MONTHLY_AMOUNT = 3.0
PRICE_YEARLY_AMOUNT = 30.0
PRICE_YEARLY_EUR_AMOUNT = 30.0

# Tarification B2B Établissement (au siège ajustable dès 5 classes)
SCHOOL_MIN_SEATS = 5
SCHOOL_DEFAULT_SEATS = 10
SCHOOL_MAX_SEATS = 200
SCHOOL_PRICE_PER_SEAT_CHF = 25.0
SCHOOL_PRICE_PER_SEAT_EUR = 25.0
SCHOOL_GRACE_PERIOD_DAYS = 30
SCHOOL_INVITATION_EXPIRY_DAYS = 30


def get_school_seat_price(currency="CHF") -> float:
    """Retourne le prix unitaire annuel par classe/siège selon la devise."""
    if str(currency).upper() == "EUR":
        return SCHOOL_PRICE_PER_SEAT_EUR
    return SCHOOL_PRICE_PER_SEAT_CHF


def get_school_total_price(seats: int, currency="CHF") -> float:
    """Calcule le montant annuel total HT pour un établissement (minimum 5 classes)."""
    safe_seats = max(SCHOOL_MIN_SEATS, min(SCHOOL_MAX_SEATS, int(seats)))
    return round(safe_seats * get_school_seat_price(currency), 2)

# Mentions fiscales légales obligatoires (B2B Écoles & Mairies)
STRIPE_TAX_NOTICE_EU = (
    "Prestation de services de logiciel éducatif. "
    "Exonération de TVA – Autoliquidation par le preneur (art. 196 de la directive 2006/112/CE). "
    "Prix Hors Taxes (HT) : montant net identique au TTC."
)

STRIPE_TAX_NOTICE_CH = (
    "Prestation de services de logiciel éducatif. "
    "Non assujetti à la TVA (art. 10 LTVA). "
    "Montant net Hors Taxes (HT) à payer."
)

# Rétro-compatibilité
STRIPE_TAX_EXEMPTION_NOTICE = STRIPE_TAX_NOTICE_CH


def get_stripe_tax_notice(currency="CHF"):
    """Retourne la mention fiscale légale adaptée à la devise / juridiction."""
    if str(currency).upper() == "EUR":
        return STRIPE_TAX_NOTICE_EU
    return STRIPE_TAX_NOTICE_CH


# Pays proposés dans les formulaires B2B (Devis, Commande, DPA) — codes ISO-2
SCHOOL_COUNTRIES = [
    ("CH", "Suisse / Schweiz / Switzerland"),
    ("FR", "France"),
    ("BE", "Belgique / België / Belgium"),
    ("LU", "Luxembourg"),
    ("DE", "Deutschland / Allemagne / Germany"),
    ("AT", "Österreich / Autriche / Austria"),
    ("CA", "Canada"),
    ("GB", "United Kingdom / Royaume-Uni"),
    ("US", "United States / États-Unis"),
    ("ES", "España / Espagne / Spain"),
    ("IT", "Italia / Italie / Italy"),
    ("NL", "Nederland / Pays-Bas / Netherlands"),
    ("PT", "Portugal"),
    ("IE", "Ireland / Irlande"),
    ("OTHER", "Autre / Other / Andere"),
]


def get_default_country_for_locale(lang: str | None) -> str:
    """Retourne le code pays par défaut selon la langue active."""
    short = str(lang or "fr").strip().lower().split("_")[0].split("-")[0]
    if short == "de":
        return "CH"
    if short == "en":
        return "GB"
    return "FR"


# Seuil d'alerte pour les jauges visuelles (en pourcentage)
GAUGE_WARNING_PERCENT = 80

# Code promotionnel proposé lors d'une tentative de suppression de compte (rétention)
RETENTION_PROMO_CODE = "PROMO30"
