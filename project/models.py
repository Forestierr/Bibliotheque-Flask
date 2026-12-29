# models.py
# look at the file docs/model.png

import logging
import os
import secrets
from datetime import UTC, datetime, timedelta

from flask_login import UserMixin
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import relationship

from . import db

logger = logging.getLogger(__name__)

# Table d'association pour la relation Many-to-Many entre Book et Tags


class BookTags(db.Model):
    __tablename__ = "book_tags"
    book_id = db.Column(db.Integer, db.ForeignKey("book.id"), primary_key=True)
    tag_id = db.Column(db.Integer, db.ForeignKey("tags.id"), primary_key=True)


def get_current_scan_period_start(now=None) -> datetime:
    """
    Retourne la date/heure de début de la période courante de scans :
    chaque dimanche à 00:00:00 UTC (nuit du samedi au dimanche).
    """
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    days_since_sunday = (now.weekday() + 1) % 7
    return (now - timedelta(days=days_since_sunday)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )


class User(UserMixin, db.Model):
    __tablename__ = "user"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(100), unique=True)
    password = db.Column(db.String(100))
    name = db.Column(db.String(1000))
    is_verified = db.Column(db.Boolean, default=False)
    newsletter_subscribed = db.Column(db.Boolean, default=True, nullable=False)
    preferred_language = db.Column(
        db.String(5), default="fr", nullable=False, server_default="fr"
    )
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )
    plan = db.Column(
        db.String(20), default="free", server_default="free", nullable=False
    )
    trial_ends_at = db.Column(db.DateTime, nullable=True)
    trial_reminder_sent = db.Column(
        db.Boolean, default=False, server_default="0", nullable=False
    )
    scan_limit_email_sent = db.Column(
        db.Boolean, default=False, server_default="0", nullable=False
    )
    book_limit_email_sent = db.Column(
        db.Boolean, default=False, server_default="0", nullable=False
    )
    renewal_reminder_sent = db.Column(
        db.Boolean, default=False, server_default="0", nullable=False
    )
    free_scans_used = db.Column(
        db.Integer, default=0, server_default="0", nullable=False
    )
    stripe_customer_id = db.Column(db.String(120), nullable=True, index=True)
    stripe_subscription_id = db.Column(db.String(120), nullable=True, index=True)
    stripe_subscription_status = db.Column(db.String(30), nullable=True)
    stripe_price_id = db.Column(db.String(120), nullable=True)
    stripe_latest_invoice_id = db.Column(db.String(120), nullable=True)
    stripe_latest_invoice_pdf = db.Column(db.String(500), nullable=True)
    subscription_end_at = db.Column(db.DateTime, nullable=True)
    last_scan_reset_at = db.Column(db.DateTime, nullable=True)
    show_book_covers = db.Column(
        db.Boolean, default=True, server_default="1", nullable=False
    )
    default_loan_duration_days = db.Column(
        db.Integer, default=14, server_default="14", nullable=False
    )
    is_test = db.Column(db.Boolean, default=False, server_default="0", nullable=False)

    def check_and_reset_weekly_scans(self) -> bool:
        """
        Vérifie si le dimanche à 00:00:00 UTC le plus récent est postérieur à la dernière
        réinitialisation de scans de l'utilisateur. Si oui, remet free_scans_used à 0.
        Retourne True si une réinitialisation a été effectuée.
        """
        now = datetime.now(UTC)
        period_start = get_current_scan_period_start(now)

        last_reset = self.last_scan_reset_at
        if last_reset is not None and last_reset.tzinfo is None:
            last_reset = last_reset.replace(tzinfo=UTC)

        if last_reset is None:
            user_created = self.created_at
            if user_created is not None and user_created.tzinfo is None:
                user_created = user_created.replace(tzinfo=UTC)

            if user_created is not None and user_created < period_start:
                self.free_scans_used = 0
                self.last_scan_reset_at = now
                try:
                    db.session.commit()
                except Exception:  # noqa: BLE001
                    db.session.rollback()
                return True
            else:
                self.last_scan_reset_at = user_created or now
                try:
                    db.session.commit()
                except Exception:  # noqa: BLE001
                    db.session.rollback()
                return False

        if last_reset < period_start:
            self.free_scans_used = 0
            self.last_scan_reset_at = now
            try:
                db.session.commit()
            except Exception:  # noqa: BLE001
                db.session.rollback()
            return True
        return False

    def check_and_trigger_scan_limit_email(self) -> bool:
        """
        Vérifie si l'utilisateur gratuit a atteint le quota hebdomadaire de scans
        et n'a jamais reçu l'e-mail d'offre promotionnelle (-30%).
        Si oui, envoie l'e-mail une seule fois et bascule scan_limit_email_sent à True.
        """
        from .config_plans import MAX_FREE_SCANS

        if self.is_premium or self.scan_limit_email_sent:
            return False
        if (self.free_scans_used or 0) >= MAX_FREE_SCANS:
            self.scan_limit_email_sent = True
            try:
                db.session.commit()
                from .email import send_email_scan_limit_reached

                send_email_scan_limit_reached(self)
                return True
            except Exception:
                logger.exception(
                    "Erreur lors de l'envoi de l'email de premier palier de scans"
                )
        return False

    def check_and_trigger_book_limit_email(self) -> bool:
        """
        Vérifie si l'utilisateur gratuit a atteint 80 livres (80% du quota)
        et n'a jamais reçu l'e-mail d'encouragement et offre promo.
        Si oui, envoie l'e-mail une seule fois et bascule book_limit_email_sent à True.
        """
        from sqlalchemy import func

        from .config_plans import GAUGE_WARNING_PERCENT, MAX_FREE_BOOKS

        if self.is_premium or self.book_limit_email_sent:
            return False

        threshold = int(MAX_FREE_BOOKS * (GAUGE_WARNING_PERCENT / 100.0))
        books_count = (
            db.session.query(func.count(Book.id))
            .filter(Book.user_id == self.id)
            .scalar()
            or 0
        )

        if books_count >= threshold:
            self.book_limit_email_sent = True
            try:
                db.session.commit()
                from .email import send_email_book_milestone

                send_email_book_milestone(self, books_count)
                return True
            except Exception:
                logger.exception(
                    "Erreur lors de l'envoi de l'email de palier de livres (80 livres)"
                )
        return False

    def check_and_trigger_renewal_reminder(self) -> bool:
        """
        Vérifie si l'abonnement annuel arrive à échéance dans 30 jours ou moins
        et n'a pas encore reçu l'e-mail de rappel de renouvellement.
        Si oui, envoie l'e-mail une seule fois et bascule renewal_reminder_sent à True.
        """
        if self.plan == "founder" or self.renewal_reminder_sent:
            return False
        if self.is_subscription_expiring_soon:
            self.renewal_reminder_sent = True
            try:
                db.session.commit()
                from .email import send_email_subscription_renewal_reminder

                send_email_subscription_renewal_reminder(self)
                return True
            except Exception:
                logger.exception(
                    "Erreur lors de l'envoi de l'email de rappel de renouvellement"
                )
        return False

    @property
    def weekly_scans_left(self) -> int:
        """Nombre de scans gratuits restants pour la semaine courante."""
        from .config_plans import MAX_FREE_SCANS

        if self.is_premium:
            return 999999
        return max(0, MAX_FREE_SCANS - (self.free_scans_used or 0))

    @property
    def subscription_type(self) -> str | None:
        """Retourne le type d'abonnement ('monthly', 'yearly') pour les comptes premium."""
        if self.plan != "premium":
            return None
        if self.stripe_price_id:
            val = self.stripe_price_id.strip()

            # 1. Correspondance avec les variables d'environnement configurées
            yearly_prices = {
                os.getenv("STRIPE_PRICE_ID_YEARLY"),
                os.getenv("STRIPE_PRICE_YEARLY"),
            } - {None, ""}
            monthly_prices = {
                os.getenv("STRIPE_PRICE_ID_MONTHLY"),
                os.getenv("STRIPE_PRICE_MONTHLY"),
            } - {None, ""}

            if val in yearly_prices:
                return "yearly"
            if val in monthly_prices:
                return "monthly"

            # 2. Valeurs explicites (provenant des métadonnées de checkout ou tests : 'yearly', 'monthly', etc.)
            val_lower = val.lower()
            if val_lower in ("yearly", "year", "annual", "annuel"):
                return "yearly"
            if val_lower in ("monthly", "month", "mensuel"):
                return "monthly"

            # 3. Heuristique pour libellés contenant 'year'/'month' mais sans faux-positifs sur ID Stripe (price_...)
            if not val_lower.startswith("price_"):
                if "year" in val_lower:
                    return "yearly"
                if "month" in val_lower:
                    return "monthly"

        return "monthly"

    @property
    def is_canceling(self) -> bool:
        """Indique si l'abonnement a été résilié mais bénéficie encore de ses accès jusqu'à échéance."""
        if self.plan == "founder":
            return False
        if self.plan == "free" and not self.is_in_trial:
            return False
        # Un abonnement école payé n'est pas une résiliation
        if self.has_paid_school_invoice:
            return False
        # Cas 1 : abonnement premium avec date de fin programmée dans le futur
        if self.plan == "premium" and self.subscription_end_at:
            end_dt = (
                self.subscription_end_at.replace(tzinfo=UTC)
                if self.subscription_end_at.tzinfo is None
                else self.subscription_end_at
            )
            if datetime.now(UTC) < end_dt:
                return True
        # Cas 2 : abonnement résilié sur Stripe mais dans le délai de grâce
        return bool(self.stripe_subscription_status == "canceled" and self.is_in_trial)

    @property
    def effective_cancellation_date(self):
        """Date effective jusqu'à laquelle l'utilisateur conserve son accès complet."""
        if self.plan == "premium" and self.subscription_end_at:
            return self.subscription_end_at
        if self.stripe_subscription_status == "canceled" and self.trial_ends_at:
            return self.trial_ends_at
        return None

    @property
    def is_in_trial(self) -> bool:
        if self.plan in ("founder", "premium"):
            return False
        if self.trial_ends_at:
            end_dt = (
                self.trial_ends_at.replace(tzinfo=UTC)
                if self.trial_ends_at.tzinfo is None
                else self.trial_ends_at
            )
            return datetime.now(UTC) < end_dt
        return False

    @property
    def trial_days_left(self) -> int:
        if not self.is_in_trial or not self.trial_ends_at:
            return 0
        end_dt = (
            self.trial_ends_at.replace(tzinfo=UTC)
            if self.trial_ends_at.tzinfo is None
            else self.trial_ends_at
        )
        delta = end_dt - datetime.now(UTC)
        return max(0, delta.days + (1 if delta.seconds > 0 else 0))

    @property
    def subscription_days_left(self) -> int:
        """Nombre de jours restants avant l'échéance de l'abonnement annuel."""
        if self.plan == "founder":
            return 9999
        if self.subscription_end_at:
            end_dt = (
                self.subscription_end_at.replace(tzinfo=UTC)
                if self.subscription_end_at.tzinfo is None
                else self.subscription_end_at
            )
            delta = end_dt - datetime.now(UTC)
            return max(0, delta.days + (1 if delta.seconds > 0 else 0))
        return 0

    @property
    def is_subscription_expiring_soon(self) -> bool:
        """Indique si l'abonnement payé arrive à échéance sous 30 jours."""
        if self.plan == "founder":
            return False
        return bool(self.subscription_end_at and 0 < self.subscription_days_left <= 30)

    @property
    def effective_plan(self) -> str:
        if self.plan == "founder":
            return "founder"
        # Si abonnement premium personnel actif et non expiré
        personal_premium_expired = False
        if self.plan == "premium" and self.subscription_end_at:
            end_dt = (
                self.subscription_end_at.replace(tzinfo=UTC)
                if self.subscription_end_at.tzinfo is None
                else self.subscription_end_at
            )
            if datetime.now(UTC) >= end_dt:
                personal_premium_expired = True
        if (
            not personal_premium_expired
            and self.plan == "premium"
            and self.stripe_subscription_status == "active"
        ):
            return "premium"
        # Abonnement établissement (Pack École multi-classes)
        if self.has_active_school_license:
            return "school"
        if personal_premium_expired:
            return "trial" if self.is_in_trial else "free"
        # Abonnement résilié mais encore dans la période payée (cancel_at_period_end)
        # L'accès est maintenu (is_premium=True) mais on retourne "premium" pour cohérence UI
        if self.is_canceling:
            return "premium"
        if self.is_in_trial:
            return "trial"
        return "free"

    @property
    def is_premium(self) -> bool:
        if self.plan == "founder":
            return True
        # Membre actif d'un établissement dont la licence est en cours de validité
        if self.has_active_school_license:
            return True
        # Si abonnement premium avec date de fin échue -> False (sauf si en trial)
        if self.plan == "premium" and self.subscription_end_at:
            end_dt = (
                self.subscription_end_at.replace(tzinfo=UTC)
                if self.subscription_end_at.tzinfo is None
                else self.subscription_end_at
            )
            if datetime.now(UTC) >= end_dt:
                return self.is_in_trial
        # "past_due" : Stripe tente de relancer le paiement pendant 3–7 jours (dunning period).
        # On conserve l'accès pendant cette période pour ne pas couper l'enseignant au premier échec.
        if self.plan == "premium" and self.stripe_subscription_status in (
            "active",
            "past_due",
        ):
            return True
        # Abonnement résilié mais période payée ou délai de grâce non échus
        if self.is_canceling:
            return True
        return self.is_in_trial

    # One-to-Many relationship with books
    books = relationship("Book", backref="user", lazy=True)  # User can have many books
    # One-to-Many relationship with students
    students = relationship(
        "Student", backref="user", lazy=True
    )  # User can have many students
    # One-to-Many relationship with tags
    tags = relationship("Tags", backref="user", lazy=True)  # User can have many tags
    # One-to-Many relationship with feedbacks
    feedbacks = relationship("Feedback", backref="user", lazy=True)
    # One-to-Many relationship with academic year archives
    academic_year_archives = relationship(
        "AcademicYearArchive",
        backref="user",
        lazy=True,
        cascade="all, delete-orphan",
        order_by="desc(AcademicYearArchive.end_date)",
    )
    # One-to-Many relationship with school invoices (Flux B)
    school_invoices = relationship(
        "SchoolInvoice",
        backref="user",
        lazy=True,
        cascade="all, delete-orphan",
        order_by="desc(SchoolInvoice.created_at)",
    )
    # Appartenance à un ou plusieurs établissements scolaires (Pack Établissement)
    school_memberships = relationship(
        "SchoolMember",
        backref="user",
        lazy=True,
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="desc(SchoolMember.joined_at)",
    )

    @property
    def active_school_membership(self):
        """Retourne le rattachement SchoolMember actif occupant un siège (couvrant le statut Premium)."""
        try:
            memberships = self.school_memberships
        except Exception:  # noqa: BLE001
            return None
        for membership in memberships:
            school = getattr(membership, "school", None)
            if (
                school is not None
                and getattr(school, "is_active", False)
                and getattr(membership, "occupies_seat", True)
            ):
                return membership
        return None

    @property
    def active_school(self):
        """Retourne l'établissement actif qui couvre l'accès Premium de l'utilisateur."""
        membership = self.active_school_membership
        return membership.school if membership else None

    @property
    def primary_school_membership(self):
        """Retourne le rattachement actif (siège ou gestionnaire) ou le dernier rattachement."""
        active = self.active_school_membership
        if active is not None:
            return active
        try:
            memberships = self.school_memberships
        except Exception:  # noqa: BLE001
            return None
        for membership in memberships:
            school = getattr(membership, "school", None)
            if school is not None and getattr(school, "is_active", False):
                return membership
        return memberships[0] if memberships else None

    @property
    def has_active_school_license(self) -> bool:
        """Indique si l'utilisateur bénéficie d'une licence classe via un établissement actif."""
        return self.active_school is not None

    @property
    def is_school_admin(self) -> bool:
        """Indique si l'utilisateur est directeur ou gestionnaire administrateur d'un établissement."""
        try:
            memberships = self.school_memberships
        except Exception:  # noqa: BLE001
            return False
        return any(
            getattr(m, "role", None) in ("admin", "manager") for m in memberships
        )

    @property
    def is_school_manager_only(self) -> bool:
        """Indique si l'utilisateur est uniquement gestionnaire/direction sans classe (0 siège consommé)."""
        try:
            memberships = self.school_memberships
        except Exception:  # noqa: BLE001
            return False
        if not memberships:
            return False
        return all(
            getattr(m, "role", None) == "manager"
            and not getattr(m, "occupies_seat", True)
            for m in memberships
        )

    @property
    def has_double_subscription(self) -> bool:
        """Détecte si un enseignant paie encore un abonnement Stripe individuel tout en étant couvert par son école."""
        return bool(
            self.has_active_school_license
            and self.plan == "premium"
            and self.stripe_subscription_status == "active"
            and self.stripe_subscription_id
        )

    @property
    def active_pending_school_invoice(self):
        """Retourne la facture école en attente de paiement (statut pending) si elle existe."""
        try:
            invoices = self.school_invoices
        except Exception:  # noqa: BLE001
            return None
        for inv in invoices:
            if (
                getattr(inv, "status", None) == "pending"
                and getattr(inv, "school_id", None) is None
            ):
                return inv
        return None

    @property
    def has_pending_school_invoice(self) -> bool:
        """Indique si l'utilisateur dispose d'une facture école en cours de traitement."""
        return self.active_pending_school_invoice is not None

    @property
    def latest_school_invoice(self):
        """Dernière facture école émise pour l'utilisateur."""
        try:
            return self.school_invoices[0] if self.school_invoices else None
        except Exception:  # noqa: BLE001
            return None

    @property
    def latest_paid_school_invoice(self):
        """Dernière facture école réglée pour l'utilisateur."""
        try:
            invoices = self.school_invoices
        except Exception:  # noqa: BLE001
            return None
        for inv in sorted(
            invoices, key=lambda x: getattr(x, "id", 0) or 0, reverse=True
        ):
            if (
                getattr(inv, "status", None) == "paid"
                and getattr(inv, "school_id", None) is None
            ):
                return inv
        return None

    @property
    def has_paid_school_invoice(self) -> bool:
        """Indique si l'utilisateur bénéficie d'une facture école validée."""
        return self.latest_paid_school_invoice is not None

    def get_verification_token(self):
        serializer = URLSafeTimedSerializer(os.getenv("SECRET_KEY"))
        return serializer.dumps(self.email, salt="email-verify-" + self.password)

    @staticmethod
    def validate_verification_token(token: str, user_id: int):
        user = db.session.get(User, user_id)

        if not user:
            return None

        serializer = URLSafeTimedSerializer(os.getenv("SECRET_KEY"))
        try:
            email = serializer.loads(
                token,
                salt="email-verify-" + user.password,
                max_age=86400,  # Token valid for 24 hours
            )
        except BadSignature:
            return None

        if email != user.email:
            return None

        return user

    def get_reset_password_token(self):
        serializer = URLSafeTimedSerializer(os.getenv("SECRET_KEY"))
        return serializer.dumps(self.email, salt=self.password)

    @staticmethod
    def validate_reset_password_token(token: str, user_id: int):
        user = db.session.get(User, user_id)

        if not user:
            return None

        serializer = URLSafeTimedSerializer(os.getenv("SECRET_KEY"))
        try:
            email = serializer.loads(
                token, salt=user.password, max_age=3600
            )  # Token valid for 1 hour
        except BadSignature:
            return None

        if email != user.email:
            return None

        return user

    def get_unsubscribe_token(self):
        serializer = URLSafeTimedSerializer(os.getenv("SECRET_KEY"))
        return serializer.dumps(self.email, salt="newsletter-unsubscribe")

    @staticmethod
    def validate_unsubscribe_token(token: str, user_id: int):
        user = db.session.get(User, user_id)

        if not user:
            return None

        serializer = URLSafeTimedSerializer(os.getenv("SECRET_KEY"))
        try:
            email = serializer.loads(
                token, salt="newsletter-unsubscribe", max_age=86400 * 30
            )
        except BadSignature:
            return None

        if email != user.email:
            return None

        return user


class Book(db.Model):
    __tablename__ = "book"
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(100))
    author = db.Column(db.String(100))
    editor = db.Column(db.String(100))
    year = db.Column(db.Integer)
    type = db.Column(db.String(100))
    isbn = db.Column(db.String(100), nullable=True)
    barcode = db.Column(db.String(100), nullable=True, index=True)
    image_url = db.Column(db.String(500), nullable=True)
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=True
    )

    user_id = db.Column(
        db.Integer, ForeignKey("user.id")
    )  # Each book belongs to a user
    loans = relationship(
        "Loan", backref="book", lazy=True, cascade="all, delete-orphan"
    )
    book_tags = relationship(
        "BookTags", backref="book", lazy=True, cascade="all, delete-orphan"
    )


class AcademicYearArchive(db.Model):
    __tablename__ = "academic_year_archive"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, ForeignKey("user.id"), nullable=False)
    year_label = db.Column(db.String(50), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    archived_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )
    total_students = db.Column(db.Integer, default=0, nullable=False)
    total_loans = db.Column(db.Integer, default=0, nullable=False)
    average_loans_per_student = db.Column(db.Float, default=0.0, nullable=False)
    most_read_book_title = db.Column(db.String(255), nullable=True)
    most_read_book_author = db.Column(db.String(255), nullable=True)
    most_read_book_count = db.Column(db.Integer, default=0, nullable=False)
    top_reader_name = db.Column(db.String(255), nullable=True)
    top_reader_count = db.Column(db.Integer, default=0, nullable=False)
    top_books_json = db.Column(db.Text, nullable=True)
    top_readers_json = db.Column(db.Text, nullable=True)

    students = relationship("Student", back_populates="archived_year", lazy=True)

    @property
    def top_books(self):
        import json

        if not self.top_books_json:
            return []
        try:
            return json.loads(self.top_books_json)
        except Exception:  # noqa: BLE001
            return []

    @property
    def top_readers(self):
        import json

        if not self.top_readers_json:
            return []
        try:
            return json.loads(self.top_readers_json)
        except Exception:  # noqa: BLE001
            return []


class Student(db.Model):
    __tablename__ = "student"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100))
    firstname = db.Column(db.String(100))

    # Many-to-One relationship with User
    user_id = db.Column(
        db.Integer, ForeignKey("user.id")
    )  # Each student belongs to a user

    # Soft-delete / Archivage fields
    is_archived = db.Column(
        db.Boolean, default=False, server_default="0", nullable=False, index=True
    )
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=True
    )
    archived_at = db.Column(db.DateTime, nullable=True)
    archived_year_id = db.Column(
        db.Integer,
        ForeignKey("academic_year_archive.id", ondelete="SET NULL"),
        nullable=True,
    )

    archived_year = relationship("AcademicYearArchive", back_populates="students")

    # Loan relationship: One student can have multiple loans
    loans = relationship(
        "Loan", backref="student", lazy=True, cascade="save-update, merge"
    )


class Loan(db.Model):
    __tablename__ = "loan"
    id = db.Column(db.Integer, primary_key=True)
    date_loan = db.Column(db.Date)
    date_return = db.Column(db.Date)
    expected_return_date = db.Column(db.Date, nullable=True)
    notes = db.Column(db.String(255), nullable=True)

    # Foreign keys to link Student and Book
    student_id = db.Column(db.Integer, ForeignKey("student.id"), nullable=False)
    book_id = db.Column(db.Integer, ForeignKey("book.id"), nullable=False)

    @property
    def is_late(self) -> bool:
        if self.date_return is not None or not self.expected_return_date:
            return False
        return self.expected_return_date < datetime.now(UTC).date()

    @property
    def days_late(self) -> int:
        if not self.is_late or not self.expected_return_date:
            return 0
        return (datetime.now(UTC).date() - self.expected_return_date).days

    @property
    def is_due_soon(self) -> bool:
        """Indique si l'emprunt doit être rendu dans les 3 jours (et non en retard)."""
        if (
            self.date_return is not None
            or not self.expected_return_date
            or self.is_late
        ):
            return False
        days_left = (self.expected_return_date - datetime.now(UTC).date()).days
        return 0 <= days_left <= 3


class Tags(db.Model):
    __tablename__ = "tags"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100))

    user_id = db.Column(db.Integer, ForeignKey("user.id"), nullable=False)
    book_tags = relationship(
        "BookTags", backref="tag", lazy=True, cascade="all, delete-orphan"
    )


class Feedback(db.Model):
    __tablename__ = "feedback"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    author_name = db.Column(db.String(100), nullable=True)
    author_email = db.Column(db.String(255), nullable=True)
    category = db.Column(
        db.String(50), nullable=False
    )  # "suggestion", "bug", "general", "depart"
    departure_reason = db.Column(db.String(50), nullable=True)
    subject = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)
    page_url = db.Column(db.String(255), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)
    status = db.Column(
        db.String(30), default="nouveau", nullable=False
    )  # "nouveau", "en_cours", "traite"
    admin_note = db.Column(db.Text, nullable=True)
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )


class NewsletterCampaign(db.Model):
    __tablename__ = "newsletter_campaign"
    id = db.Column(db.Integer, primary_key=True)
    subject = db.Column(db.String(255), nullable=False)
    content = db.Column(db.Text, nullable=False)
    template = db.Column(db.String(100), nullable=False)
    target = db.Column(db.String(50), nullable=False)
    target_lang = db.Column(
        db.String(10), default="all", nullable=False, server_default="all"
    )
    total_recipients = db.Column(db.Integer, default=0, nullable=False)
    sent_count = db.Column(db.Integer, default=0, nullable=False)
    open_count = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )

    deliveries = relationship(
        "NewsletterDelivery",
        backref="campaign",
        lazy=True,
        cascade="all, delete-orphan",
    )

    @property
    def open_rate(self) -> float:
        if self.sent_count > 0:
            return round((self.open_count / self.sent_count) * 100, 1)
        return 0.0


class NewsletterDelivery(db.Model):
    __tablename__ = "newsletter_delivery"
    id = db.Column(db.Integer, primary_key=True)
    campaign_id = db.Column(
        db.Integer,
        ForeignKey("newsletter_campaign.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = db.Column(
        db.Integer,
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    email = db.Column(db.String(255), nullable=False)
    tracking_token = db.Column(db.String(64), unique=True, index=True, nullable=False)
    status = db.Column(
        db.String(30), default="pending", nullable=False
    )  # "pending", "sent", "failed"
    sent_at = db.Column(db.DateTime, nullable=True)
    opened_at = db.Column(db.DateTime, nullable=True)
    open_count = db.Column(db.Integer, default=0, nullable=False)

    user = relationship("User", backref="newsletter_deliveries", lazy=True)


class School(db.Model):
    """Entité payeuse B2B représentant un établissement scolaire, un RPI ou une commune."""

    __tablename__ = "school"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    city = db.Column(db.String(120), nullable=True)
    country = db.Column(
        db.String(10), nullable=False, default="FR", server_default="FR"
    )
    address = db.Column(db.Text, nullable=True)
    billing_email = db.Column(db.String(120), nullable=True)
    siret_or_tax_id = db.Column(db.String(50), nullable=True)
    max_seats = db.Column(db.Integer, nullable=False, default=5, server_default="5")
    subscription_expires_at = db.Column(db.DateTime, nullable=True)
    stripe_customer_id = db.Column(db.String(120), nullable=True, index=True)
    stripe_subscription_id = db.Column(db.String(120), nullable=True, index=True)
    status = db.Column(
        db.String(30), nullable=False, default="active", server_default="active"
    )  # "active", "trial", "expired", "canceled"
    grace_reminder_sent = db.Column(
        db.Boolean, default=False, server_default="0", nullable=False
    )
    renewal_reminder_sent = db.Column(
        db.Boolean, default=False, server_default="0", nullable=False
    )
    created_by_user_id = db.Column(
        db.Integer,
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    members = relationship(
        "SchoolMember",
        backref="school",
        lazy=True,
        cascade="all, delete-orphan",
        order_by="SchoolMember.joined_at",
    )
    invitations = relationship(
        "SchoolInvitation",
        backref="school",
        lazy=True,
        cascade="all, delete-orphan",
        order_by="desc(SchoolInvitation.created_at)",
    )
    invoices = relationship(
        "SchoolInvoice",
        backref="school",
        lazy=True,
        order_by="desc(SchoolInvoice.created_at)",
    )
    transfer_logs = relationship(
        "LibraryTransferLog",
        backref="school",
        lazy=True,
        cascade="all, delete-orphan",
        order_by="desc(LibraryTransferLog.transferred_at)",
    )

    @property
    def is_active(self) -> bool:
        """Retourne True si l'établissement dispose d'une licence valide (active ou période de grâce)."""
        if self.status not in ("active", "trial"):
            return False
        if self.subscription_expires_at is None:
            return self.status == "active"
        exp = (
            self.subscription_expires_at.replace(tzinfo=UTC)
            if self.subscription_expires_at.tzinfo is None
            else self.subscription_expires_at
        )
        return exp > datetime.now(UTC)

    @property
    def days_left(self) -> int:
        if not self.subscription_expires_at:
            return 0
        exp = (
            self.subscription_expires_at.replace(tzinfo=UTC)
            if self.subscription_expires_at.tzinfo is None
            else self.subscription_expires_at
        )
        delta = exp - datetime.now(UTC)
        if delta.total_seconds() <= 0:
            return 0
        return max(0, delta.days + (1 if delta.seconds > 0 else 0))

    @property
    def used_seats(self) -> int:
        """Nombre de sièges classe occupés (exclut les gestionnaires/mairies sans classe)."""
        return sum(1 for m in self.members if getattr(m, "occupies_seat", True))

    @property
    def managers_count(self) -> int:
        """Nombre de gestionnaires sans classe (0 siège consommé)."""
        return sum(1 for m in self.members if not getattr(m, "occupies_seat", True))

    @property
    def pending_invitations(self) -> list:
        return [inv for inv in self.invitations if inv.is_pending]

    @property
    def pending_invitations_count(self) -> int:
        """Nombre d'invitations en attente consommant un siège (hors invitations gestionnaire 0 siège)."""
        return sum(1 for inv in self.pending_invitations if inv.role != "manager")

    @property
    def available_seats(self) -> int:
        return max(0, (self.max_seats or 0) - self.used_seats)

    @property
    def available_seats_for_invite(self) -> int:
        return max(
            0, (self.max_seats or 0) - self.used_seats - self.pending_invitations_count
        )

    @property
    def is_over_seat_limit(self) -> bool:
        return self.used_seats > (self.max_seats or 0)

    @property
    def over_seat_count(self) -> int:
        return max(0, self.used_seats - (self.max_seats or 0))

    @property
    def admins_count(self) -> int:
        return sum(1 for m in self.members if m.role in ("admin", "manager"))


class SchoolMember(db.Model):
    """Association entre un utilisateur (enseignant/directeur/gestionnaire) et un établissement."""

    __tablename__ = "school_member"
    __table_args__ = (
        UniqueConstraint("school_id", "user_id", name="uq_school_member_school_user"),
    )

    id = db.Column(db.Integer, primary_key=True)
    school_id = db.Column(
        db.Integer,
        ForeignKey("school.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = db.Column(
        db.Integer,
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role = db.Column(
        db.String(20), nullable=False, default="teacher", server_default="teacher"
    )  # "manager" (direction/mairie sans classe, 0 siège), "admin" (directeur avec classe, 1 siège), "teacher" (1 siège)
    occupies_seat = db.Column(
        db.Boolean, default=True, server_default="1", nullable=False
    )
    class_label = db.Column(db.String(80), nullable=True)
    joined_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )

    @property
    def is_admin_role(self) -> bool:
        return self.role in ("admin", "manager")


class SchoolInvitation(db.Model):
    """Invitation sécurisée par jeton itsdangerous pour rattacher un enseignant à une école."""

    __tablename__ = "school_invitation"
    id = db.Column(db.Integer, primary_key=True)
    school_id = db.Column(
        db.Integer,
        ForeignKey("school.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    email = db.Column(db.String(120), nullable=False, index=True)
    token = db.Column(db.String(255), unique=True, nullable=False, index=True)
    role = db.Column(
        db.String(20), nullable=False, default="teacher", server_default="teacher"
    )
    invited_by_user_id = db.Column(
        db.Integer,
        ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True,
    )
    expires_at = db.Column(db.DateTime, nullable=False)
    accepted_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )

    @property
    def is_accepted(self) -> bool:
        return self.accepted_at is not None

    @property
    def is_expired(self) -> bool:
        if not self.expires_at:
            return True
        exp = (
            self.expires_at.replace(tzinfo=UTC)
            if self.expires_at.tzinfo is None
            else self.expires_at
        )
        return datetime.now(UTC) >= exp

    @property
    def is_pending(self) -> bool:
        return not self.is_accepted and not self.is_expired

    @staticmethod
    def generate_token(school_id: int, email: str, secret_key: str | None = None) -> str:
        key = secret_key or os.getenv("SECRET_KEY") or "dev-secret-key"
        serializer = URLSafeTimedSerializer(key)
        payload = {
            "school_id": int(school_id),
            "email": email.strip().lower(),
            "nonce": secrets.token_hex(8),
        }
        return serializer.dumps(payload, salt="school-invitation")

    @staticmethod
    def verify_token(
        token: str,
        max_age_days: int = 30,
        secret_key: str | None = None,
    ) -> dict | None:
        key = secret_key or os.getenv("SECRET_KEY") or "dev-secret-key"
        serializer = URLSafeTimedSerializer(key)
        try:
            data = serializer.loads(
                token, salt="school-invitation", max_age=max_age_days * 86400
            )
            if isinstance(data, dict) and "school_id" in data and "email" in data:
                return data
            return None
        except (BadSignature, SignatureExpired):
            return None


class LibraryTransferLog(db.Model):
    """Journal d'audit traçant les passations de bibliothèque de classe entre enseignants d'une même école."""

    __tablename__ = "library_transfer_log"
    id = db.Column(db.Integer, primary_key=True)
    school_id = db.Column(
        db.Integer,
        ForeignKey("school.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    from_user_id = db.Column(
        db.Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    to_user_id = db.Column(
        db.Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    performed_by_user_id = db.Column(
        db.Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    from_user_email = db.Column(db.String(120), nullable=False)
    to_user_email = db.Column(db.String(120), nullable=False)
    books_transferred = db.Column(db.Integer, default=0, nullable=False)
    tags_transferred = db.Column(db.Integer, default=0, nullable=False)
    note = db.Column(db.String(255), nullable=True)
    transferred_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )


class SchoolInvoice(db.Model):
    __tablename__ = "school_invoice"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    school_id = db.Column(
        db.Integer,
        ForeignKey("school.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    seats = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    stripe_invoice_id = db.Column(
        db.String(120), unique=True, nullable=False, index=True
    )
    stripe_customer_id = db.Column(db.String(120), nullable=False)
    school_name = db.Column(db.String(255), nullable=False)
    school_address = db.Column(db.Text, nullable=False)
    school_billing_email = db.Column(db.String(120), nullable=False)
    siret_or_tax_id = db.Column(db.String(50), nullable=True)
    order_reference = db.Column(db.String(100), nullable=True)
    amount = db.Column(db.Float, nullable=False)
    currency = db.Column(db.String(10), nullable=False, default="eur")
    status = db.Column(
        db.String(30), default="pending", nullable=False
    )  # "pending", "paid", "void", "expired"
    hosted_invoice_url = db.Column(db.String(500), nullable=True)
    invoice_pdf_url = db.Column(db.String(500), nullable=True)
    due_at = db.Column(db.DateTime, nullable=False)
    paid_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )

    @property
    def is_paid(self) -> bool:
        return self.status == "paid"

    @property
    def is_pending(self) -> bool:
        return self.status == "pending"

    @property
    def is_overdue(self) -> bool:
        if self.status != "pending" or not self.due_at:
            return False
        due = (
            self.due_at.replace(tzinfo=UTC)
            if self.due_at.tzinfo is None
            else self.due_at
        )
        return datetime.now(UTC) > due


class PinterestConfig(db.Model):
    """Configuration singleton (id=1) pour le compte Pinterest Business unique (FR/EN/DE)."""

    __tablename__ = "pinterest_config"
    id = db.Column(db.Integer, primary_key=True)
    account_name = db.Column(db.String(120), nullable=True)
    access_token_enc = db.Column(db.Text, nullable=True)
    refresh_token_enc = db.Column(db.Text, nullable=True)
    token_expires_at = db.Column(db.DateTime, nullable=True)
    use_sandbox = db.Column(
        db.Boolean, default=True, server_default="1", nullable=False
    )
    board_id_fr = db.Column(db.String(120), nullable=True)
    board_id_en = db.Column(db.String(120), nullable=True)
    board_id_de = db.Column(db.String(120), nullable=True)
    boards_cache_json = db.Column(db.Text, nullable=True)
    auto_generate_enabled = db.Column(
        db.Boolean, default=True, server_default="1", nullable=False
    )
    auto_publish_enabled = db.Column(
        db.Boolean, default=True, server_default="1", nullable=False
    )
    publish_hour_utc = db.Column(
        db.Integer, default=16, server_default="16", nullable=False
    )
    lead_time_hours = db.Column(
        db.Integer, default=48, server_default="48", nullable=False
    )
    next_visual_mode = db.Column(
        db.String(20), default="template", server_default="template", nullable=False
    )
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    @property
    def is_connected(self) -> bool:
        return bool(self.access_token_enc)

    def get_board_id(self, lang: str) -> str | None:
        return {
            "fr": self.board_id_fr,
            "en": self.board_id_en,
            "de": self.board_id_de,
        }.get(lang)


class PinterestBatch(db.Model):
    """Un créneau éditorial (Mercredi ou Dimanche) regroupant les 3 épingles FR / EN / DE."""

    __tablename__ = "pinterest_batch"
    id = db.Column(db.Integer, primary_key=True)
    topic = db.Column(db.String(255), nullable=False)
    pillar = db.Column(
        db.String(80), default="ressource", server_default="ressource", nullable=False
    )
    visual_mode = db.Column(
        db.String(20), default="template", server_default="template", nullable=False
    )  # "template" | "ai_hybrid"
    template_style = db.Column(
        db.String(40),
        default="editorial_card",
        server_default="editorial_card",
        nullable=False,
    )
    target_path = db.Column(
        db.String(255), default="/", server_default="/", nullable=False
    )
    scheduled_for = db.Column(db.DateTime, nullable=False, index=True)
    status = db.Column(
        db.String(30), default="draft", server_default="draft", nullable=False
    )  # "draft" | "approved" | "partial" | "published" | "failed" | "archived"
    notified_for_review_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    pins = relationship(
        "PinterestPin",
        backref="batch",
        lazy=True,
        cascade="all, delete-orphan",
        order_by="PinterestPin.lang",
    )

    def sync_status(self) -> str:
        """Recalcule le statut global du lot à partir des statuts de ses 3 épingles."""
        if not self.pins:
            self.status = "draft"
            return self.status

        active_pins = [p for p in self.pins if p.status != "skipped"]
        if not active_pins:
            self.status = "archived"
            return self.status

        statuses = {p.status for p in active_pins}
        if statuses == {"published"}:
            self.status = "published"
        elif "published" in statuses:
            self.status = "partial"
        elif statuses == {"approved"}:
            self.status = "approved"
        elif (
            statuses == {"failed"}
            or "failed" in statuses
            and "approved" not in statuses
        ):
            self.status = "failed"
        else:
            self.status = "draft"
        return self.status


class PinterestPin(db.Model):
    """Épingle Pinterest individuelle dans une langue cible (fr, en, de)."""

    __tablename__ = "pinterest_pin"
    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(
        db.Integer,
        ForeignKey("pinterest_batch.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    lang = db.Column(db.String(5), nullable=False)  # "fr", "en", "de"
    board_id = db.Column(db.String(120), nullable=True)
    title = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text, nullable=False)
    alt_text = db.Column(db.String(500), nullable=True)
    overlay_badge = db.Column(db.String(80), nullable=True)
    overlay_headline = db.Column(db.String(140), nullable=True)
    overlay_subheadline = db.Column(db.String(220), nullable=True)
    overlay_bullets_json = db.Column(db.Text, nullable=True)
    image_prompt = db.Column(db.Text, nullable=True)
    destination_url = db.Column(db.String(500), nullable=False)
    image_filename = db.Column(db.String(255), nullable=True)
    bg_image_filename = db.Column(db.String(255), nullable=True)
    status = db.Column(
        db.String(30), default="draft", server_default="draft", nullable=False
    )  # "draft" | "approved" | "published" | "failed" | "skipped"
    pinterest_pin_id = db.Column(db.String(120), nullable=True)
    pinterest_pin_url = db.Column(db.String(500), nullable=True)
    published_at = db.Column(db.DateTime, nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    created_at = db.Column(
        db.DateTime, default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at = db.Column(
        db.DateTime,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )
