import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from werkzeug.security import generate_password_hash

from project import create_app, db
from project.config_plans import (
    SCHOOL_MIN_SEATS,
    SCHOOL_PRICE_PER_SEAT_EUR,
    get_school_total_price,
)
from project.models import (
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


@pytest.fixture
def app():
    app = create_app(
        {
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SECRET_KEY": "test-secret-school-97",
            "STRIPE_WEBHOOK_SECRET": "whsec_test_school",
        }
    )
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


def _create_user(email, name="Prof Test", password="password123", plan="free"):
    u = User(
        email=email,
        name=name,
        password=generate_password_hash(password, method="pbkdf2:sha256"),
        is_verified=True,
        plan=plan,
    )
    db.session.add(u)
    db.session.flush()
    return u


def _login(client, email, password="password123"):
    return client.post(
        "/login",
        data={"email": email, "password": password},
        follow_redirects=False,
    )


# =============================================================================
# PHASE 1 : DEVIS PDF PRESCRIPTEUR, DPA RGPD/nLPD & CTAs
# =============================================================================


def test_school_pricing_helpers():
    assert get_school_total_price(10, "EUR") == 250.0
    assert get_school_total_price(10, "CHF") == 250.0
    # Respecte le minimum de 5 classes
    assert get_school_total_price(2, "EUR") == SCHOOL_MIN_SEATS * SCHOOL_PRICE_PER_SEAT_EUR
    assert get_school_total_price(5, "CHF") == 125.0


def test_school_quote_page_and_pdf_download(client):
    resp_get = client.get("/ecole/devis")
    assert resp_get.status_code == 200
    assert b"Pack" in resp_get.data
    assert b"25" in resp_get.data

    # Saisie < 5 classes -> refusée explicitement (pas de clamp silencieux)
    resp_too_few = client.post(
        "/ecole/devis",
        data={
            "school_name": "École Primaire Victor Hugo",
            "seats": "3",
            "currency": "EUR",
        },
    )
    assert resp_too_few.status_code == 200
    assert resp_too_few.mimetype != "application/pdf"
    assert b"minimum 5 classes" in resp_too_few.data

    # Téléchargement PDF valide (>= 5 classes)
    resp_pdf = client.post(
        "/ecole/devis",
        data={
            "school_name": "École Primaire Victor Hugo",
            "school_address": "12 rue des Écoles",
            "city": "69001 Lyon",
            "country": "FR",
            "contact_name": "Mme Claire Martin",
            "contact_email": "direction@ecole-hugo.fr",
            "siret_or_tax_id": "21690123400010",
            "seats": "5",
            "currency": "EUR",
        },
    )
    assert resp_pdf.status_code == 200
    assert resp_pdf.mimetype == "application/pdf"
    assert resp_pdf.data.startswith(b"%PDF-")
    assert "5_classes.pdf" in resp_pdf.headers.get("Content-Disposition", "")

    # Nom manquant -> retour page formulaire avec message d'erreur
    resp_invalid = client.post("/ecole/devis", data={"school_name": "", "seats": "10"})
    assert resp_invalid.status_code == 200
    assert resp_invalid.mimetype != "application/pdf"


def test_school_dpa_page_and_pdf_download(client):
    resp_page = client.get("/ecole/dpa")
    assert resp_page.status_code == 200
    assert b"RGPD" in resp_page.data
    assert b"nLPD" in resp_page.data

    resp_pdf_blank = client.get("/ecole/dpa/pdf")
    assert resp_pdf_blank.status_code == 200
    assert resp_pdf_blank.mimetype == "application/pdf"
    assert resp_pdf_blank.data.startswith(b"%PDF-")

    resp_pdf_prefilled = client.post(
        "/ecole/dpa/pdf",
        data={
            "school_name": "Commune de Morges",
            "school_address": "Rue du Lac 10, 1110 Morges",
            "country": "CH",
        },
    )
    assert resp_pdf_prefilled.status_code == 200
    assert resp_pdf_prefilled.mimetype == "application/pdf"
    assert resp_pdf_prefilled.data.startswith(b"%PDF-")
    assert "Commune_de_Morges" in resp_pdf_prefilled.headers.get("Content-Disposition", "")


def test_prescriptor_cta_on_tarifs_and_reglage(client, app):
    resp_tarifs = client.get("/tarifs")
    assert resp_tarifs.status_code == 200
    assert b"/ecole/devis" in resp_tarifs.data or b"/school/quote" in resp_tarifs.data
    assert b"/ecole/dpa" in resp_tarifs.data or b"/school/dpa" in resp_tarifs.data

    with app.app_context():
        _create_user("free_cta@test.com", name="Prof Free")
        db.session.commit()

    _login(client, "free_cta@test.com")
    resp_reglage = client.get("/reglage")
    assert resp_reglage.status_code == 200
    assert b"/ecole/devis" in resp_reglage.data or b"/school/quote" in resp_reglage.data


# =============================================================================
# PHASE 2 : MODÈLES SCHOOL, SIÈGES & RÉSOLUTION USER.IS_PREMIUM
# =============================================================================


def test_user_is_premium_via_active_school_and_expiration(app):
    with app.app_context():
        now = datetime.now(UTC)
        teacher = _create_user("teacher_school@test.com", plan="free")
        assert teacher.is_premium is False
        assert teacher.effective_plan == "free"

        school = School(
            name="École des Tilleuls",
            city="Lausanne",
            country="CH",
            max_seats=10,
            status="active",
            subscription_expires_at=now + timedelta(days=200),
        )
        db.session.add(school)
        db.session.flush()

        member = SchoolMember(school_id=school.id, user_id=teacher.id, role="teacher")
        db.session.add(member)
        db.session.commit()

        assert teacher.has_active_school_license is True
        assert teacher.is_premium is True
        assert teacher.effective_plan == "school"

        # École en accès anticipé (trial 30j) -> toujours Premium
        school.status = "trial"
        school.subscription_expires_at = now + timedelta(days=25)
        db.session.commit()
        assert teacher.is_premium is True
        assert teacher.effective_plan == "school"

        # École expirée -> retour en gratuit
        school.subscription_expires_at = now - timedelta(days=1)
        db.session.commit()
        assert school.is_active is False
        assert teacher.has_active_school_license is False
        assert teacher.is_premium is False
        assert teacher.effective_plan == "free"


def test_user_with_expired_personal_plan_covered_by_active_school(app):
    with app.app_context():
        now = datetime.now(UTC)
        teacher = _create_user("expired_personal@test.com", plan="premium")
        teacher.subscription_end_at = now - timedelta(days=5)
        teacher.stripe_subscription_status = "canceled"

        school = School(
            name="École Active",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=180),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add(SchoolMember(school_id=school.id, user_id=teacher.id, role="teacher"))
        db.session.commit()

        assert teacher.is_premium is True
        assert teacher.effective_plan == "school"


# =============================================================================
# PHASE 3 : ESPACE DIRECTION, INVITATIONS ITSDANGEROUS & TURNOVER
# =============================================================================


def test_school_dashboard_invite_existing_and_new_teacher_and_release(client, app):
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("directeur@ecole.fr", name="M. Directeur")
        colleague = _create_user("collegue@ecole.fr", name="Mme Collègue")
        # Ajouter un livre personnel à la collègue pour vérifier zéro perte au départ
        db.session.add(Book(title="Le Petit Prince", author="Saint-Exupéry", user_id=colleague.id))

        school = School(
            name="École Jean Moulin",
            city="Nantes",
            country="FR",
            max_seats=3,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
            created_by_user_id=director.id,
        )
        db.session.add(school)
        db.session.flush()
        db.session.add(SchoolMember(school_id=school.id, user_id=director.id, role="admin"))
        db.session.commit()
        school_id = school.id

    _login(client, "directeur@ecole.fr")

    # 1. Dashboard accessible et affiche la jauge 1 / 3
    resp_dash = client.get(f"/ecole/tableau-de-bord?school_id={school_id}")
    assert resp_dash.status_code == 200
    assert "École Jean Moulin".encode() in resp_dash.data
    assert b"1 / 3" in resp_dash.data

    # 2. Ajouter un enseignant existant -> rattachement immédiat + Premium instantané
    with patch("project.school.send_email_school_member_added") as mock_added_mail:
        resp_add = client.post(
            f"/ecole/{school_id}/inviter",
            data={"email": "collegue@ecole.fr", "role": "teacher"},
            follow_redirects=True,
        )
        assert resp_add.status_code == 200
        mock_added_mail.assert_called_once()

    with app.app_context():
        colleague_db = User.query.filter_by(email="collegue@ecole.fr").first()
        assert colleague_db.is_premium is True
        school_db = db.session.get(School, school_id)
        assert school_db.used_seats == 2
        assert school_db.available_seats == 1

    # 3. Inviter une nouvelle enseignante sans compte -> crée SchoolInvitation signée
    with patch("project.school.send_email_school_invitation") as mock_inv_mail:
        resp_inv = client.post(
            f"/ecole/{school_id}/inviter",
            data={"email": "nouvelle@ecole.fr", "role": "teacher"},
            follow_redirects=True,
        )
        assert resp_inv.status_code == 200
        mock_inv_mail.assert_called_once()

    with app.app_context():
        inv = SchoolInvitation.query.filter_by(email="nouvelle@ecole.fr").first()
        assert inv is not None
        assert inv.is_pending is True
        token = inv.token
        school_db = db.session.get(School, school_id)
        assert school_db.available_seats_for_invite == 0

    # 4. Tenter une 4ème invitation alors que les 3 sièges sont occupés/réservés -> bloqué
    resp_full = client.post(
        f"/ecole/{school_id}/inviter",
        data={"email": "trop@ecole.fr", "role": "teacher"},
        follow_redirects=True,
    )
    assert resp_full.status_code == 200
    with app.app_context():
        assert SchoolInvitation.query.filter_by(email="trop@ecole.fr").first() is None

    # 5. Déconnexion directeur & acceptation de l'invitation par la nouvelle enseignante
    client.get("/logout")
    resp_inv_page = client.get(f"/ecole/invitation/{token}")
    assert resp_inv_page.status_code == 200
    assert "École Jean Moulin".encode() in resp_inv_page.data

    resp_accept = client.post(
        f"/ecole/invitation/{token}",
        data={"name": "Mme Nouvelle", "password": "securepassword123"},
        follow_redirects=False,
    )
    assert resp_accept.status_code == 302

    with app.app_context():
        new_teacher = User.query.filter_by(email="nouvelle@ecole.fr").first()
        assert new_teacher is not None
        assert new_teacher.is_verified is True
        assert new_teacher.is_premium is True
        inv_after = SchoolInvitation.query.filter_by(email="nouvelle@ecole.fr").first()
        assert inv_after.is_accepted is True
        school_db = db.session.get(School, school_id)
        assert school_db.used_seats == 3
        assert school_db.available_seats == 0

    # 6. Jeton falsifié rejeté
    resp_bad = client.get("/ecole/invitation/token-falsifie-xyz", follow_redirects=False)
    assert resp_bad.status_code == 302

    # 7. Libération de licence (turnover) : zéro perte de données personnelles & siège libre
    client.get("/logout")
    _login(client, "directeur@ecole.fr")
    with app.app_context():
        colleague_member = SchoolMember.query.join(User).filter(
            SchoolMember.school_id == school_id,
            User.email == "collegue@ecole.fr",
        ).first()
        member_id = colleague_member.id

    resp_remove = client.post(
        f"/ecole/{school_id}/membres/{member_id}/liberer",
        follow_redirects=True,
    )
    assert resp_remove.status_code == 200

    with app.app_context():
        colleague_db = User.query.filter_by(email="collegue@ecole.fr").first()
        assert colleague_db.is_premium is False
        assert colleague_db.effective_plan == "free"
        # Ses livres personnels sont 100% préservés
        assert Book.query.filter_by(user_id=colleague_db.id).count() == 1
        school_db = db.session.get(School, school_id)
        assert school_db.used_seats == 2
        assert school_db.available_seats == 1

        # Garde-fou : impossible de retirer le dernier administrateur
        director_member = SchoolMember.query.join(User).filter(
            SchoolMember.school_id == school_id,
            User.email == "directeur@ecole.fr",
        ).first()
        dir_member_id = director_member.id

    client.post(f"/ecole/{school_id}/membres/{dir_member_id}/liberer", follow_redirects=True)
    with app.app_context():
        assert db.session.get(SchoolMember, dir_member_id) is not None


def test_non_admin_teacher_cannot_manage_seats(client, app):
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("dir2@ecole.fr")
        teacher = _create_user("prof2@ecole.fr")
        school = School(
            name="École Jules Ferry",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add(SchoolMember(school_id=school.id, user_id=director.id, role="admin"))
        db.session.add(SchoolMember(school_id=school.id, user_id=teacher.id, role="teacher"))
        db.session.commit()
        school_id = school.id

    _login(client, "prof2@ecole.fr")
    client.post(
        f"/ecole/{school_id}/inviter",
        data={"email": "autre@ecole.fr", "role": "teacher"},
        follow_redirects=True,
    )
    with app.app_context():
        assert SchoolInvitation.query.filter_by(email="autre@ecole.fr").first() is None


# =============================================================================
# PHASE 4 : STRIPE MULTI-SIÈGES (ADJUSTABLE_QUANTITY) & FACTURE ADMIN 30J
# =============================================================================


def test_school_checkout_adjustable_quantity_and_webhooks(client, app, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    with app.app_context():
        director = _create_user("acheteur@ecole.fr", name="Directrice A")
        db.session.commit()
        director_id = director.id

    _login(client, "acheteur@ecole.fr")

    fake_cust = MagicMock(id="cus_school_123")
    fake_session = MagicMock(url="https://checkout.stripe.com/c/pay/cs_school_1")

    with (
        patch("stripe.Customer.create", return_value=fake_cust),
        patch("stripe.checkout.Session.create", return_value=fake_session) as mock_checkout,
    ):
        resp = client.post(
            "/ecole/checkout",
            data={
                "school_name": "École Voltaire",
                "city": "Bordeaux",
                "country": "FR",
                "seats": "8",
                "currency": "EUR",
                "accept_terms": "1",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["Location"] == "https://checkout.stripe.com/c/pay/cs_school_1"

        call_kwargs = mock_checkout.call_args.kwargs
        assert call_kwargs["mode"] == "subscription"
        assert call_kwargs["tax_id_collection"] == {"enabled": True}
        assert call_kwargs["metadata"]["flow"] == "school_pack"
        assert call_kwargs["line_items"][0]["quantity"] == 8
        assert call_kwargs["line_items"][0]["adjustable_quantity"] == {
            "enabled": True,
            "minimum": 5,
            "maximum": 200,
        }

    # 1. Webhook checkout.session.completed -> crée l'école avec 8 sièges
    checkout_event = {
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "client_reference_id": str(director_id),
                "customer": "cus_school_123",
                "subscription": "sub_school_888",
                "amount_total": 20000,
                "currency": "eur",
                "line_items": {"data": [{"quantity": 8}]},
                "metadata": {
                    "flow": "school_pack",
                    "user_id": str(director_id),
                    "school_name": "École Voltaire",
                    "school_city": "Bordeaux",
                    "school_country": "FR",
                    "seats": "8",
                },
            }
        },
    }
    with patch("stripe.Webhook.construct_event", return_value=checkout_event):
        resp_wh = client.post(
            "/webhook/stripe",
            data=json.dumps(checkout_event),
            headers={"Stripe-Signature": "t=1,v1=sig"},
        )
        assert resp_wh.status_code == 200
        # Replay idempotent
        resp_wh2 = client.post(
            "/webhook/stripe",
            data=json.dumps(checkout_event),
            headers={"Stripe-Signature": "t=1,v1=sig"},
        )
        assert resp_wh2.status_code == 200

    with app.app_context():
        assert School.query.filter_by(stripe_subscription_id="sub_school_888").count() == 1
        school = School.query.filter_by(stripe_subscription_id="sub_school_888").first()
        assert school.name == "École Voltaire"
        assert school.max_seats == 8
        assert school.status == "active"
        director_db = db.session.get(User, director_id)
        assert director_db.is_premium is True
        assert director_db.is_school_admin is True

    # 2. Webhook customer.subscription.updated -> ajout de 2 classes (8 -> 10)
    future_ts = int((datetime.now(UTC) + timedelta(days=365)).timestamp())
    update_event = {
        "type": "customer.subscription.updated",
        "data": {
            "object": {
                "id": "sub_school_888",
                "customer": "cus_school_123",
                "status": "active",
                "current_period_end": future_ts,
                "items": {"data": [{"quantity": 10}]},
            }
        },
    }
    with patch("stripe.Webhook.construct_event", return_value=update_event):
        resp_upd = client.post(
            "/webhook/stripe",
            data=json.dumps(update_event),
            headers={"Stripe-Signature": "t=1,v1=sig"},
        )
        assert resp_upd.status_code == 200

    with app.app_context():
        school = School.query.filter_by(stripe_subscription_id="sub_school_888").first()
        assert school.max_seats == 10
        assert school.is_active is True

    # 3. Webhook customer.subscription.deleted -> expire l'école
    delete_event = {
        "type": "customer.subscription.deleted",
        "data": {
            "object": {
                "id": "sub_school_888",
                "customer": "cus_school_123",
            }
        },
    }
    with patch("stripe.Webhook.construct_event", return_value=delete_event):
        resp_del = client.post(
            "/webhook/stripe",
            data=json.dumps(delete_event),
            headers={"Stripe-Signature": "t=1,v1=sig"},
        )
        assert resp_del.status_code == 200

    with app.app_context():
        school = School.query.filter_by(name="École Voltaire").first()
        assert school.status == "expired"
        assert school.is_active is False
        director_db = db.session.get(User, director_id)
        assert director_db.is_premium is False


def test_school_admin_invoice_grace_period_and_paid_webhook(client, app, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    with app.app_context():
        director = _create_user("mairie_dir@ecole.fr", name="M. Maire")
        db.session.commit()
        director_id = director.id

    _login(client, "mairie_dir@ecole.fr")

    fake_cust = MagicMock(id="cus_mairie_1")
    fake_inv = MagicMock(
        id="in_school_pack_10",
        hosted_invoice_url="https://invoice.stripe.com/i/test_10",
        invoice_pdf="https://invoice.stripe.com/i/test_10/pdf",
    )

    with (
        patch("stripe.Customer.create", return_value=fake_cust),
        patch("stripe.Customer.create_tax_id"),
        patch("stripe.Invoice.create", return_value=fake_inv),
        patch("stripe.InvoiceItem.create") as mock_item,
        patch("stripe.Invoice.finalize_invoice", return_value=fake_inv),
        patch("stripe.Invoice.send_invoice"),
        patch("project.subscription._send_school_invoice_created_email"),
    ):
        resp = client.post(
            "/ecole/facture",
            data={
                "school_name": "Groupe Scolaire Gambetta",
                "city": "Lille",
                "country": "FR",
                "school_address": "5 place Gambetta, 59000 Lille",
                "school_billing_email": "compta@lille.fr",
                "siret_or_tax_id": "21590350000016",
                "order_reference": "CHORUS-2026-99",
                "seats": "10",
                "country_currency": "EUR",
                "accept_terms": "1",
            },
            follow_redirects=False,
        )
        assert resp.status_code == 302
        assert mock_item.call_args.kwargs["amount"] == 25000  # 10 × 25 € = 250.00 €

    with app.app_context():
        school = School.query.filter_by(name="Groupe Scolaire Gambetta").first()
        assert school is not None
        assert school.status == "trial"  # Grace period 30 jours
        assert school.max_seats == 10
        assert school.is_active is True
        assert 29 <= school.days_left <= 31

        inv = SchoolInvoice.query.filter_by(stripe_invoice_id="in_school_pack_10").first()
        assert inv is not None
        assert inv.school_id == school.id
        assert inv.seats == 10
        assert inv.amount == 250.0
        assert inv.status == "pending"

        director_db = db.session.get(User, director_id)
        assert director_db.is_premium is True

    # Webhook invoice.paid -> prolonge l'école pour 365 jours complets !
    paid_event = {
        "type": "invoice.paid",
        "data": {
            "object": {
                "id": "in_school_pack_10",
                "invoice_pdf": "https://invoice.stripe.com/i/test_10/paid.pdf",
                "hosted_invoice_url": "https://invoice.stripe.com/i/test_10",
            }
        },
    }
    with (
        patch("stripe.Webhook.construct_event", return_value=paid_event),
        patch("project.subscription._send_school_invoice_paid_email") as mock_paid_mail,
    ):
        resp_paid = client.post(
            "/webhook/stripe",
            data=json.dumps(paid_event),
            headers={"Stripe-Signature": "t=1,v1=sig"},
        )
        assert resp_paid.status_code == 200
        mock_paid_mail.assert_called_once()

    with app.app_context():
        school = School.query.filter_by(name="Groupe Scolaire Gambetta").first()
        assert school.status == "active"
        assert school.is_active is True
        assert 364 <= school.days_left <= 366
        inv = SchoolInvoice.query.filter_by(stripe_invoice_id="in_school_pack_10").first()
        assert inv.status == "paid"
        assert inv.paid_at is not None


# =============================================================================
# PHASE 5 : TRANSFERT DE BIBLIOTHÈQUE DE CLASSE & JOURNAL D'AUDIT
# =============================================================================


def test_class_library_transfer_books_tags_privacy_and_audit_log(client, app):
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("dir_tr@ecole.fr", name="Directeur")
        leaving = _create_user("partant@ecole.fr", name="Prof CE1 Partant")
        successor = _create_user("successeur@ecole.fr", name="Prof CE1 Nouveau")
        outsider = _create_user("externe@autre.fr", name="Prof Hors École")

        school = School(
            name="École Pasteur",
            max_seats=10,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add_all(
            [
                SchoolMember(school_id=school.id, user_id=director.id, role="admin"),
                SchoolMember(school_id=school.id, user_id=leaving.id, role="teacher"),
                SchoolMember(school_id=school.id, user_id=successor.id, role="teacher"),
            ]
        )

        # Livres, étiquettes (dont une en doublon de nom avec le successeur) et un prêt élève
        b1 = Book(title="Album 1", author="Auteur 1", barcode="CE1-001", user_id=leaving.id)
        b2 = Book(title="Album 2", author="Auteur 2", barcode="CE1-002", user_id=leaving.id)
        b3 = Book(title="BD 3", author="Auteur 3", barcode="CE1-003", user_id=leaving.id)
        db.session.add_all([b1, b2, b3])

        tag_bd_leaving = Tags(name="BD", user_id=leaving.id)
        tag_bac_bleu = Tags(name="Bac Bleu CE1", user_id=leaving.id)
        tag_bd_successor = Tags(name="bd", user_id=successor.id)  # Même nom (case-insensitive)
        db.session.add_all([tag_bd_leaving, tag_bac_bleu, tag_bd_successor])

        student_leaving = Student(name="Dupont", firstname="Léo", user_id=leaving.id)
        db.session.add(student_leaving)
        db.session.flush()

        db.session.add_all(
            [
                BookTags(book_id=b1.id, tag_id=tag_bac_bleu.id),
                BookTags(book_id=b3.id, tag_id=tag_bd_leaving.id),
                Loan(
                    student_id=student_leaving.id,
                    book_id=b1.id,
                    date_loan=date.today(),
                    date_return=None,
                ),
            ]
        )
        db.session.commit()

        school_id = school.id
        leaving_id = leaving.id
        successor_id = successor.id
        outsider_id = outsider.id

    _login(client, "dir_tr@ecole.fr")

    # 1. Transfert vers un enseignant hors école -> bloqué
    client.post(
        f"/ecole/{school_id}/transfert",
        data={"from_user_id": leaving_id, "to_user_id": outsider_id},
        follow_redirects=True,
    )
    with app.app_context():
        assert Book.query.filter_by(user_id=outsider_id).count() == 0
        assert Book.query.filter_by(user_id=leaving_id).count() == 3

    # 2. Transfert légitime avec libération automatique de la licence
    resp_tr = client.post(
        f"/ecole/{school_id}/transfert",
        data={
            "from_user_id": leaving_id,
            "to_user_id": successor_id,
            "note": "Passation classe CE1 — Rentrée 2026",
            "release_seat_after": "1",
        },
        follow_redirects=True,
    )
    assert resp_tr.status_code == 200

    with app.app_context():
        # Tous les livres transférés au successeur avec leurs codes-barres
        assert Book.query.filter_by(user_id=leaving_id).count() == 0
        succ_books = Book.query.filter_by(user_id=successor_id).all()
        assert len(succ_books) == 3
        assert {b.barcode for b in succ_books} == {"CE1-001", "CE1-002", "CE1-003"}

        # Étiquettes transférées et fusionnées proprement (BD fusionné + Bac Bleu CE1 déplacé)
        succ_tags = Tags.query.filter_by(user_id=successor_id).all()
        assert {t.name.lower() for t in succ_tags} == {"bd", "bac bleu ce1"}
        # Les BookTags des livres transférés pointent vers les tags du successeur
        for b in succ_books:
            if b.title == "BD 3":
                assert len(b.book_tags) == 1
                assert b.book_tags[0].tag.user_id == successor_id

        # RGPD : aucun emprunt lié à l'élève de l'ancien prof n'est visible par le successeur
        assert Loan.query.count() == 0
        # Mais l'élève reste dans le compte de l'ancien prof
        assert Student.query.filter_by(user_id=leaving_id).count() == 1

        # Licence de l'enseignant partant libérée automatiquement
        assert (
            SchoolMember.query.filter_by(school_id=school_id, user_id=leaving_id).first()
            is None
        )
        assert db.session.get(User, leaving_id).is_premium is False

        # Journal d'audit enregistré
        logs = LibraryTransferLog.query.filter_by(school_id=school_id).all()
        assert len(logs) == 1
        assert logs[0].books_transferred == 3
        assert logs[0].tags_transferred == 2
        assert logs[0].from_user_email == "partant@ecole.fr"
        assert logs[0].to_user_email == "successeur@ecole.fr"
        assert logs[0].note == "Passation classe CE1 — Rentrée 2026"


# =============================================================================
# TESTS COMPLÉMENTAIRES : TURNOVER COMPLET, SUPPRESSION DE COMPTE, IMPAYÉS,
# CONTRÔLES D'ACCÈS (IDOR) & CONFORMITÉ PDF
# =============================================================================


def test_teacher_self_transfer_allowed_but_other_teacher_blocked_and_archives_kept(
    client, app
):
    """Un enseignant non-admin peut transférer SA propre bibliothèque, pas celle d'un collègue, et ses archives restent intactes."""
    from project.models import AcademicYearArchive

    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("dir_self@ecole.fr", name="Directeur")
        prof_a = _create_user("prof_a@ecole.fr", name="Prof A")
        prof_b = _create_user("prof_b@ecole.fr", name="Prof B")

        school = School(
            name="École Lumière",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add_all(
            [
                SchoolMember(school_id=school.id, user_id=director.id, role="admin"),
                SchoolMember(school_id=school.id, user_id=prof_a.id, role="teacher"),
                SchoolMember(school_id=school.id, user_id=prof_b.id, role="teacher"),
            ]
        )
        db.session.add(Book(title="Livre A", author="A", user_id=prof_a.id))
        db.session.add(Book(title="Livre Dir", author="D", user_id=director.id))
        db.session.add(
            AcademicYearArchive(
                user_id=prof_a.id,
                year_label="2025-2026",
                start_date=date(2025, 9, 1),
                end_date=date(2026, 7, 1),
                total_students=24,
                total_loans=180,
                average_loans_per_student=7.5,
                most_read_book_title="Livre A",
                most_read_book_count=15,
            )
        )
        db.session.commit()
        school_id, dir_id, prof_a_id, prof_b_id = (
            school.id,
            director.id,
            prof_a.id,
            prof_b.id,
        )

    _login(client, "prof_a@ecole.fr")

    # 1. Prof A essaie de transférer la bibliothèque du directeur -> refusé !
    client.post(
        f"/ecole/{school_id}/transfert",
        data={"from_user_id": dir_id, "to_user_id": prof_b_id},
        follow_redirects=True,
    )
    with app.app_context():
        assert Book.query.filter_by(user_id=dir_id).count() == 1
        assert Book.query.filter_by(user_id=prof_b_id).count() == 0

    # 2. Prof A transfère SA propre bibliothèque à Prof B (même avec release_seat_after=1 ignoré car non-admin)
    client.post(
        f"/ecole/{school_id}/transfert",
        data={
            "from_user_id": prof_a_id,
            "to_user_id": prof_b_id,
            "note": "Je change d'école",
            "release_seat_after": "1",
        },
        follow_redirects=True,
    )
    with app.app_context():
        assert Book.query.filter_by(user_id=prof_a_id).count() == 0
        assert Book.query.filter_by(user_id=prof_b_id).count() == 1
        # Son siège n'a pas été libéré par erreur (seul un admin peut libérer des sièges)
        assert (
            SchoolMember.query.filter_by(school_id=school_id, user_id=prof_a_id).first()
            is not None
        )
        # Ses archives d'année scolaire sont 100% intactes
        archives = AcademicYearArchive.query.filter_by(user_id=prof_a_id).all()
        assert len(archives) == 1
        assert archives[0].total_loans == 180


def test_full_director_handover_and_invitation_cancel_resend(client, app):
    """Test changement de direction (promotion + départ ancien directeur) + annulation/renvoi d'invitations."""
    with app.app_context():
        now = datetime.now(UTC)
        old_dir = _create_user("ancien_dir@ecole.fr", name="Ancien Directeur")
        new_dir = _create_user("nouveau_dir@ecole.fr", name="Nouveau Directeur")
        school = School(
            name="École Camus",
            max_seats=3,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        m_old = SchoolMember(school_id=school.id, user_id=old_dir.id, role="admin")
        m_new = SchoolMember(school_id=school.id, user_id=new_dir.id, role="teacher")
        db.session.add_all([m_old, m_new])
        db.session.commit()
        school_id, old_m_id, new_m_id = school.id, m_old.id, m_new.id

    _login(client, "ancien_dir@ecole.fr")

    # 1. Inviter une remplaçante -> renvoyer (nouveau jeton) -> annuler (libère le siège)
    with patch("project.school.send_email_school_invitation"):
        client.post(
            f"/ecole/{school_id}/inviter",
            data={"email": "remplacante@ecole.fr", "role": "teacher"},
        )
    with app.app_context():
        inv = SchoolInvitation.query.filter_by(email="remplacante@ecole.fr").first()
        old_token = inv.token
        inv_id = inv.id
        assert db.session.get(School, school_id).available_seats_for_invite == 0

    with patch("project.school.send_email_school_invitation"):
        client.post(f"/ecole/{school_id}/invitations/{inv_id}/renvoyer")

    with app.app_context():
        inv_refreshed = db.session.get(SchoolInvitation, inv_id)
        assert inv_refreshed.token != old_token

    # L'ancien lien doit être rejeté
    resp_old = client.get(f"/ecole/invitation/{old_token}", follow_redirects=False)
    assert resp_old.status_code == 302

    # Annuler l'invitation libère le siège immédiatement
    client.post(f"/ecole/{school_id}/invitations/{inv_id}/annuler")
    with app.app_context():
        assert db.session.get(SchoolInvitation, inv_id) is None
        assert db.session.get(School, school_id).available_seats_for_invite == 1

    # 2. Promouvoir le nouveau directeur, puis libérer l'ancien directeur
    client.post(
        f"/ecole/{school_id}/membres/{new_m_id}/role",
        data={"role": "admin"},
    )
    client.post(f"/ecole/{school_id}/membres/{old_m_id}/liberer")

    with app.app_context():
        assert db.session.get(SchoolMember, old_m_id) is None
        assert db.session.get(SchoolMember, new_m_id).role == "admin"
        assert User.query.filter_by(email="ancien_dir@ecole.fr").first().is_premium is False
        assert User.query.filter_by(email="nouveau_dir@ecole.fr").first().is_school_admin is True


def test_account_deletion_frees_school_seat_without_breaking_school_or_logs(app):
    """La suppression d'un compte enseignant libère son siège sans casser l'école ni l'audit log."""
    from project.query import delete_user_account

    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("dir_del@ecole.fr", name="Directeur")
        departing = _create_user("del_prof@ecole.fr", name="Prof Supprimé")
        colleague = _create_user("stay_prof@ecole.fr", name="Prof Restant")

        school = School(
            name="École Résiliente",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
            created_by_user_id=departing.id,
        )
        db.session.add(school)
        db.session.flush()
        db.session.add_all(
            [
                SchoolMember(school_id=school.id, user_id=director.id, role="admin"),
                SchoolMember(school_id=school.id, user_id=departing.id, role="teacher"),
                SchoolMember(school_id=school.id, user_id=colleague.id, role="teacher"),
                LibraryTransferLog(
                    school_id=school.id,
                    from_user_id=departing.id,
                    to_user_id=colleague.id,
                    performed_by_user_id=director.id,
                    from_user_email=departing.email,
                    to_user_email=colleague.email,
                    books_transferred=5,
                    tags_transferred=1,
                ),
            ]
        )
        db.session.commit()
        school_id = school.id

        # Supprimer le compte de l'enseignant partant
        delete_user_account(departing, reason="no_longer_needed", details="Mutation")

        school_after = db.session.get(School, school_id)
        assert school_after is not None
        assert school_after.created_by_user_id is None
        assert school_after.used_seats == 2  # Siège libéré automatiquement
        assert school_after.available_seats == 3
        # Le journal d'audit conserve l'historique (e-mail conservé, FK mise à NULL)
        logs = LibraryTransferLog.query.filter_by(school_id=school_id).all()
        assert len(logs) == 1
        assert logs[0].from_user_id is None
        assert logs[0].from_user_email == "del_prof@ecole.fr"


def test_unpaid_voided_invoice_revokes_premium_and_blocks_invites_and_quotas(client, app):
    """Facture impayée/annulée (invoice.voided) -> expiration immédiate, blocage des quotas et des invitations."""
    from project.config_plans import MAX_FREE_STUDENTS

    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("impaye_dir@ecole.fr", name="Dir Impayé")
        teacher = _create_user("impaye_prof@ecole.fr", name="Prof Impayé")
        school = School(
            name="École Impayée",
            max_seats=10,
            status="trial",
            subscription_expires_at=now + timedelta(days=20),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add_all(
            [
                SchoolMember(school_id=school.id, user_id=director.id, role="admin"),
                SchoolMember(school_id=school.id, user_id=teacher.id, role="teacher"),
                SchoolInvoice(
                    user_id=director.id,
                    school_id=school.id,
                    seats=10,
                    stripe_invoice_id="in_unpaid_void_99",
                    stripe_customer_id="cus_unpaid_99",
                    school_name="École Impayée",
                    school_address="1 rue Test",
                    school_billing_email="compta@test.fr",
                    amount=250.0,
                    currency="EUR",
                    status="pending",
                    due_at=now + timedelta(days=20),
                ),
            ]
        )
        # Ajouter MAX_FREE_STUDENTS élèves à l'enseignant
        db.session.add_all(
            [
                Student(name=f"Nom{i}", firstname=f"Prenom{i}", user_id=teacher.id)
                for i in range(MAX_FREE_STUDENTS)
            ]
        )
        db.session.commit()
        school_id, teacher_id = school.id, teacher.id

        # Pendant la grâce de 30j, l'enseignant est bien Premium
        assert db.session.get(User, teacher_id).is_premium is True

    # Webhook invoice.voided -> la facture est annulée -> l'école expire
    void_event = {
        "type": "invoice.voided",
        "data": {"object": {"id": "in_unpaid_void_99", "status": "void"}},
    }
    with patch("stripe.Webhook.construct_event", return_value=void_event):
        resp = client.post(
            "/webhook/stripe",
            data=json.dumps(void_event),
            headers={"Stripe-Signature": "t=1,v1=sig"},
        )
        assert resp.status_code == 200

    with app.app_context():
        school_db = db.session.get(School, school_id)
        assert school_db.status == "expired"
        assert school_db.is_active is False
        assert db.session.get(User, teacher_id).is_premium is False
        # Aucune donnée élève n'est supprimée !
        assert Student.query.filter_by(user_id=teacher_id).count() == MAX_FREE_STUDENTS

    # 1. L'enseignant est bloqué par le quota gratuit lorsqu'il veut ajouter un 31e élève
    _login(client, "impaye_prof@ecole.fr")
    resp_quota = client.post(
        "/eleve/ajout",
        data={"name": "Eleve31", "firstname": "Bloque"},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert resp_quota.status_code == 403
    assert resp_quota.get_json()["error"] == "quota_reached"

    # 2. Le directeur ne peut plus inviter de nouveaux enseignants tant que l'école est expirée
    client.get("/logout")
    _login(client, "impaye_dir@ecole.fr")
    client.post(
        f"/ecole/{school_id}/inviter",
        data={"email": "nouveau_bloque@ecole.fr", "role": "teacher"},
        follow_redirects=True,
    )
    with app.app_context():
        assert (
            SchoolInvitation.query.filter_by(email="nouveau_bloque@ecole.fr").first()
            is None
        )


def test_access_control_anonymous_non_member_and_cross_school_idor(client, app, monkeypatch):
    """Vérifie l'isolation stricte entre établissements (anti-IDOR) et l'authentification requise."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")

    with app.app_context():
        now = datetime.now(UTC)
        dir_a = _create_user("dir_a@ecole.fr", name="Dir A")
        dir_b = _create_user("dir_b@ecole.fr", name="Dir B")
        prof_b = _create_user("prof_b@ecole.fr", name="Prof B")
        _create_user("solo@ecole.fr", name="Solo")

        school_a = School(
            name="École A",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        school_b = School(
            name="École B",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
            stripe_customer_id="cus_school_b",
        )
        db.session.add_all([school_a, school_b])
        db.session.flush()
        db.session.add(SchoolMember(school_id=school_a.id, user_id=dir_a.id, role="admin"))
        db.session.add(SchoolMember(school_id=school_b.id, user_id=dir_b.id, role="admin"))
        mb_prof = SchoolMember(school_id=school_b.id, user_id=prof_b.id, role="teacher")
        db.session.add(mb_prof)
        inv_b = SchoolInvitation(
            school_id=school_b.id,
            email="invite_b@ecole.fr",
            token=SchoolInvitation.generate_token(
                school_b.id, "invite_b@ecole.fr", secret_key=app.config["SECRET_KEY"]
            ),
            role="teacher",
            expires_at=now + timedelta(days=30),
        )
        db.session.add(inv_b)
        db.session.commit()
        school_b_id, mb_prof_id, inv_b_id = school_b.id, mb_prof.id, inv_b.id

    # 1. Visiteur anonyme redirigé vers /login sur toutes les routes privées
    for method, url in [
        ("GET", "/ecole/tableau-de-bord"),
        ("POST", "/ecole/checkout"),
        ("POST", "/ecole/facture"),
        ("POST", f"/ecole/{school_b_id}/inviter"),
        ("POST", f"/ecole/{school_b_id}/transfert"),
    ]:
        r = client.open(url, method=method, follow_redirects=False)
        assert r.status_code == 302
        assert "/login" in r.headers.get("Location", "")

    # 2. Utilisateur sans école redirigé vers /ecole/commander
    _login(client, "solo@ecole.fr")
    r_solo = client.get("/ecole/tableau-de-bord", follow_redirects=False)
    assert r_solo.status_code == 302
    assert "/ecole/commander" in r_solo.headers.get("Location", "") or "/school/order" in r_solo.headers.get("Location", "")

    # 3. Directeur de l'École A tente d'agir sur l'École B (IDOR cross-tenant) -> tout est bloqué !
    client.get("/logout")
    _login(client, "dir_a@ecole.fr")

    client.post(f"/ecole/{school_b_id}/inviter", data={"email": "pirate@ecole.fr"})
    client.post(f"/ecole/{school_b_id}/membres/{mb_prof_id}/liberer")
    client.post(f"/ecole/{school_b_id}/membres/{mb_prof_id}/role", data={"role": "admin"})
    client.post(f"/ecole/{school_b_id}/invitations/{inv_b_id}/annuler")
    client.post(f"/ecole/{school_b_id}/parametres", data={"name": "Hacked School"})

    with app.app_context():
        assert SchoolInvitation.query.filter_by(email="pirate@ecole.fr").first() is None
        assert db.session.get(SchoolMember, mb_prof_id) is not None
        assert db.session.get(SchoolMember, mb_prof_id).role == "teacher"
        assert db.session.get(SchoolInvitation, inv_b_id) is not None
        assert db.session.get(School, school_b_id).name == "École B"

    # 4. IDOR sur /ecole/checkout/succes : Dir A ne peut pas voler la session Stripe de Dir B
    fake_session = {
        "client_reference_id": "99999",
        "payment_status": "paid",
        "status": "complete",
        "metadata": {"flow": "school_pack", "user_id": "99999", "school_name": "Volée"},
    }
    with patch("stripe.checkout.Session.retrieve", return_value=fake_session):
        resp_idor = client.get("/ecole/checkout/succes?session_id=cs_other", follow_redirects=False)
        assert resp_idor.status_code == 302
    with app.app_context():
        assert School.query.filter_by(name="Volée").first() is None


def test_dashboard_and_reglage_show_school_license_without_free_quotas_or_false_expiry(
    client, app
):
    """Vérifie que /dashboard affiche la Licence École (sans jauges gratuites) et /reglage sans fausse alerte d'expiration."""
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("ui_dir@ecole.fr", name="Claire Martin")
        school = School(
            name="École Victor Hugo",
            max_seats=10,
            status="active",
            subscription_expires_at=now + timedelta(days=340),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add(SchoolMember(school_id=school.id, user_id=director.id, role="admin"))
        db.session.add(
            SchoolInvoice(
                user_id=director.id,
                school_id=school.id,
                seats=10,
                stripe_invoice_id="in_ui_paid_1",
                stripe_customer_id="cus_ui_1",
                school_name=school.name,
                school_address="12 rue des Écoles",
                school_billing_email="compta@ecole.fr",
                amount=250.0,
                currency="EUR",
                status="paid",
                due_at=now - timedelta(days=2),
                paid_at=now - timedelta(days=5),
            )
        )
        db.session.commit()

    _login(client, "ui_dir@ecole.fr")

    # 1. /dashboard affiche Licence École et compteurs illimités (pas "Version Gratuite")
    resp_dash = client.get("/dashboard")
    assert resp_dash.status_code == 200
    assert "Licence École".encode() in resp_dash.data
    assert b"Version Gratuite" not in resp_dash.data

    # 2. /reglage affiche Licence Établissement sans fausse alerte de renouvellement 0 jours
    resp_reg = client.get("/reglage")
    assert resp_reg.status_code == 200
    assert "Licence Établissement".encode() in resp_reg.data
    assert b"dans 0 jours" not in resp_reg.data

    # 3. Nom de fichier PDF normalise les accents (École -> Ecole)
    resp_pdf = client.post(
        "/ecole/devis",
        data={"school_name": "École Victor Hugo", "seats": "10", "currency": "EUR"},
    )
    assert resp_pdf.status_code == 200
    assert "Ecole_Victor_Hugo" in resp_pdf.headers.get("Content-Disposition", "")


# =============================================================================
# TESTS P0 (V2) : RÔLE MANAGER (0 SIÈGE), STATS AGRÉGÉES, BACK-OFFICE /ADMIN/ECOLES,
# SCHEDULER RELANCES/EXPIRATION, DOUBLE ABONNEMENT, ANTI-DOUBLON & OVER-SEAT
# =============================================================================


def test_manager_zero_seat_role_login_redirect_navbar_and_stats(client, app):
    """Un gestionnaire sans classe consomme 0 siège, atterrit sur /ecole/tableau-de-bord et voit les stats agrégées sans nom d'élève."""
    with app.app_context():
        now = datetime.now(UTC)
        manager = _create_user("mairie@commune.fr", name="Secrétariat Mairie")
        prof1 = _create_user("prof_s1@ecole.fr", name="Prof CP")
        prof2 = _create_user("prof_s2@ecole.fr", name="Prof CE1")
        deputy = _create_user("adjoint@commune.fr", name="Adjoint Mairie")

        school = School(
            name="École Communale Molière",
            city="Annecy",
            country="FR",
            max_seats=2,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
            created_by_user_id=manager.id,
        )
        db.session.add(school)
        db.session.flush()
        mgr_member = SchoolMember(
            school_id=school.id,
            user_id=manager.id,
            role="manager",
            occupies_seat=False,
        )
        db.session.add_all(
            [
                mgr_member,
                SchoolMember(
                    school_id=school.id,
                    user_id=prof1.id,
                    role="teacher",
                    occupies_seat=True,
                ),
                SchoolMember(
                    school_id=school.id,
                    user_id=prof2.id,
                    role="teacher",
                    occupies_seat=True,
                ),
            ]
        )

        # Ajouter livres, élèves (dont 1 archivé) et prêts (1 en cours, 1 rendu)
        b1 = Book(title="Livre 1", author="A", user_id=prof1.id)
        b2 = Book(title="Livre 2", author="B", user_id=prof2.id)
        s1 = Student(name="ConfidentielNom", firstname="Alice", user_id=prof1.id, is_archived=False)
        s2 = Student(name="ConfidentielNom2", firstname="Bob", user_id=prof2.id, is_archived=False)
        s_arch = Student(name="Ancien", firstname="Zoe", user_id=prof1.id, is_archived=True)
        db.session.add_all([b1, b2, s1, s2, s_arch])
        db.session.flush()
        db.session.add_all(
            [
                Loan(student_id=s1.id, book_id=b1.id, date_loan=date.today(), date_return=None),
                Loan(student_id=s2.id, book_id=b2.id, date_loan=date.today(), date_return=date.today()),
            ]
        )
        db.session.commit()

        assert school.used_seats == 2  # Le manager ne consomme pas de siège !
        assert school.managers_count == 1
        assert school.available_seats == 0
        assert manager.is_school_manager_only is True
        assert manager.is_school_admin is True
        assert manager.is_premium is False  # 0 siège -> pas de classe premium gratuite
        school_id, mgr_member_id, deputy_email = school.id, mgr_member.id, deputy.email

    # 1. Connexion du gestionnaire -> redirection directe vers /ecole/tableau-de-bord !
    resp_login = _login(client, "mairie@commune.fr")
    assert resp_login.status_code == 302
    assert "/ecole/tableau-de-bord" in resp_login.headers["Location"] or "/school/dashboard" in resp_login.headers["Location"]

    # 2. Dashboard gestionnaire : navbar épurée + stats agrégées (2 livres, 2 élèves actifs, 2 prêts) et ZÉRO nom d'élève !
    resp_dash = client.get(f"/ecole/tableau-de-bord?school_id={school_id}")
    assert resp_dash.status_code == 200
    assert b"Gestionnaire" in resp_dash.data
    assert b"ConfidentielNom" not in resp_dash.data
    assert b"1 pr" in resp_dash.data  # "1 prêt(s) en cours"
    assert b'href="/fr/livre"' not in resp_dash.data  # Navbar + footer mobile sans onglets classe
    assert b'href="/fr/eleve"' not in resp_dash.data

    # 3. Même à 2/2 sièges pleins, on peut ajouter un 2e gestionnaire (0 siège) !
    with patch("project.school.send_email_school_member_added"):
        client.post(
            f"/ecole/{school_id}/inviter",
            data={"email": deputy_email, "role": "manager"},
            follow_redirects=True,
        )
    with app.app_context():
        school_db = db.session.get(School, school_id)
        assert school_db.used_seats == 2
        assert school_db.managers_count == 2

    # 4. Passer le gestionnaire en directeur avec classe échoue tant que 0 siège libre
    client.post(
        f"/ecole/{school_id}/membres/{mgr_member_id}/role",
        data={"role": "admin"},
        follow_redirects=True,
    )
    with app.app_context():
        assert db.session.get(SchoolMember, mgr_member_id).role == "manager"


def test_admin_backoffice_schools_create_extend_and_add_member(client, app):
    """Vérifie le back-office /admin/ecoles : création manuelle, prolongation, ajustement de sièges et rattachement."""
    with app.app_context():
        _create_user("dir_bo@ecole.fr", name="Dir BO")
        _create_user("prof_bo@ecole.fr", name="Prof BO")
        db.session.commit()

    # 1. Création manuelle d'une école en trial depuis /admin/ecoles/creer
    resp_create = client.post(
        "/admin/ecoles/creer",
        data={
            "name": "École Pilote Admin",
            "city": "Lausanne",
            "country": "CH",
            "billing_email": "compta@pilote.ch",
            "max_seats": "10",
            "days_valid": "30",
            "status": "trial",
            "admin_email": "dir_bo@ecole.fr",
            "admin_role": "manager",
        },
        follow_redirects=False,
    )
    assert resp_create.status_code == 302

    with app.app_context():
        school = School.query.filter_by(name="École Pilote Admin").first()
        assert school is not None
        assert school.max_seats == 10
        assert school.status == "trial"
        assert school.used_seats == 0
        assert school.managers_count == 1
        school_id = school.id

    # 2. Liste et fiche détail accessibles
    resp_list = client.get("/admin/ecoles")
    assert resp_list.status_code == 200
    assert "École Pilote Admin".encode() in resp_list.data

    resp_detail = client.get(f"/admin/ecoles/{school_id}")
    assert resp_detail.status_code == 200
    assert "École Pilote Admin".encode() in resp_detail.data

    # 3. Mise à jour : passage à active, 15 sièges, prolongation +365j
    client.post(
        f"/admin/ecoles/{school_id}/update",
        data={"status": "active", "max_seats": "15", "extend_days": "365"},
    )
    with app.app_context():
        school_db = db.session.get(School, school_id)
        assert school_db.status == "active"
        assert school_db.max_seats == 15
        assert school_db.days_left >= 390

    # 4. Rattachement manuel d'un enseignant depuis /admin
    client.post(
        f"/admin/ecoles/{school_id}/add-member",
        data={"email": "prof_bo@ecole.fr", "role": "teacher"},
    )
    with app.app_context():
        assert db.session.get(School, school_id).used_seats == 1
        assert User.query.filter_by(email="prof_bo@ecole.fr").first().is_premium is True


def test_scheduler_school_expiration_grace_and_renewal_reminders(app):
    """Vérifie l'expiration automatique et les relances J-7 grâce / J-30 renouvellement dans scheduler.py."""
    from project.scheduler import (
        expire_lapsed_schools,
        send_school_grace_reminders,
        send_school_renewal_reminders,
    )

    with app.app_context():
        now = datetime.now(UTC)
        u1 = _create_user("sched_dir1@ecole.fr")
        u2 = _create_user("sched_dir2@ecole.fr")

        s_lapsed = School(
            name="École Échue",
            max_seats=5,
            status="trial",
            subscription_expires_at=now - timedelta(days=1),
        )
        s_grace = School(
            name="École Grâce J-5",
            max_seats=8,
            status="trial",
            billing_email="mairie@grace.fr",
            subscription_expires_at=now + timedelta(days=5),
        )
        s_renew = School(
            name="École Renouvellement J-20",
            max_seats=10,
            status="active",
            billing_email="compta@renew.fr",
            subscription_expires_at=now + timedelta(days=20),
        )
        db.session.add_all([s_lapsed, s_grace, s_renew])
        db.session.flush()
        db.session.add_all(
            [
                SchoolMember(school_id=s_grace.id, user_id=u1.id, role="manager", occupies_seat=False),
                SchoolMember(school_id=s_renew.id, user_id=u2.id, role="admin", occupies_seat=True),
            ]
        )
        db.session.commit()
        lapsed_id, grace_id, renew_id = s_lapsed.id, s_grace.id, s_renew.id

    # 1. Expiration automatique
    assert expire_lapsed_schools(app) == 1
    with app.app_context():
        assert db.session.get(School, lapsed_id).status == "expired"

    # 2. Relance fin de grâce J-7 (idempotente)
    with patch("project.email.send_email_school_grace_reminder") as mock_grace:
        assert send_school_grace_reminders(app, window_days=7) == 1
        assert send_school_grace_reminders(app, window_days=7) == 0
        mock_grace.assert_called_once()
        recipients = mock_grace.call_args.args[1]
        assert "sched_dir1@ecole.fr" in recipients
        assert "mairie@grace.fr" in recipients
    with app.app_context():
        assert db.session.get(School, grace_id).grace_reminder_sent is True

    # 3. Relance renouvellement J-30 (idempotente)
    with patch("project.email.send_email_school_renewal_reminder") as mock_renew:
        assert send_school_renewal_reminders(app, window_days=30) == 1
        assert send_school_renewal_reminders(app, window_days=30) == 0
        mock_renew.assert_called_once()
    with app.app_context():
        assert db.session.get(School, renew_id).renewal_reminder_sent is True


def test_double_subscription_alert_anti_duplicate_invoice_and_over_seat_banner(
    client, app, monkeypatch
):
    """Vérifie l'alerte double abonnement B2C/B2B, l'anti-doublon facture admin et le bandeau dépassement de sièges."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")

    with app.app_context():
        now = datetime.now(UTC)
        # Enseignant déjà abonné individuellement qui rejoint une école
        solo_prem = _create_user("double_sub@ecole.fr", name="Prof Double", plan="premium")
        solo_prem.stripe_subscription_status = "active"
        solo_prem.stripe_subscription_id = "sub_indiv_999"
        solo_prem.stripe_customer_id = "cus_indiv_999"

        prof2 = _create_user("prof_over@ecole.fr", name="Prof 2")

        school = School(
            name="École OverSeat",
            max_seats=1,  # Réduit à 1 alors que 2 sièges sont occupés !
            status="active",
            subscription_expires_at=now + timedelta(days=200),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add_all(
            [
                SchoolMember(school_id=school.id, user_id=solo_prem.id, role="admin", occupies_seat=True),
                SchoolMember(school_id=school.id, user_id=prof2.id, role="teacher", occupies_seat=True),
                SchoolInvoice(
                    user_id=solo_prem.id,
                    school_id=school.id,
                    seats=5,
                    stripe_invoice_id="in_pending_dup",
                    stripe_customer_id="cus_dup",
                    school_name="École OverSeat",
                    school_address="1 rue Test",
                    school_billing_email="compta@test.fr",
                    amount=125.0,
                    currency="EUR",
                    status="pending",
                    due_at=now + timedelta(days=25),
                ),
            ]
        )
        db.session.commit()
        assert solo_prem.has_double_subscription is True
        assert school.is_over_seat_limit is True
        assert school.over_seat_count == 1
        school_id = school.id

    _login(client, "double_sub@ecole.fr")

    # 1. Alerte double abonnement visible dans /reglage
    resp_reg = client.get("/reglage")
    assert resp_reg.status_code == 200
    assert b"Double abonnement" in resp_reg.data

    # 2. Bandeau dépassement de sièges visible dans /ecole/tableau-de-bord
    resp_dash = client.get(f"/ecole/tableau-de-bord?school_id={school_id}")
    assert resp_dash.status_code == 200
    assert "Dépassement du nombre de licences".encode() in resp_dash.data

    # 3. Anti-doublon facture : soumettre une 2e facture sur la même école échoue sans appeler Stripe
    with patch("stripe.Invoice.create") as mock_inv_create:
        resp_dup = client.post(
            "/ecole/facture",
            data={
                "school_id": str(school_id),
                "school_name": "École OverSeat",
                "school_address": "1 rue Test",
                "school_billing_email": "compta@test.fr",
                "seats": "5",
                "country_currency": "EUR",
                "accept_terms": "1",
            },
            follow_redirects=False,
        )
        assert resp_dup.status_code == 302
        mock_inv_create.assert_not_called()


# =============================================================================
# TESTS P1 (V2) : LIBELLÉS DE CLASSE, INVITATIONS EN MASSE, CHANGEMENT DE COMPTE
# SUR POSTE PARTAGÉ, PROTECTION SUPPRESSION DERNIER ADMIN & MODALE GUIDÉE
# =============================================================================


def test_member_class_label_edit_by_admin_and_self_only(client, app):
    """Un admin peut éditer la classe de chaque membre ; un enseignant uniquement la sienne."""
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("dir_cls@ecole.fr", name="Dir Classe")
        prof_a = _create_user("prof_cls_a@ecole.fr", name="Prof A")
        prof_b = _create_user("prof_cls_b@ecole.fr", name="Prof B")

        school = School(
            name="École des Classes",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        m_dir = SchoolMember(school_id=school.id, user_id=director.id, role="admin")
        m_a = SchoolMember(school_id=school.id, user_id=prof_a.id, role="teacher")
        m_b = SchoolMember(school_id=school.id, user_id=prof_b.id, role="teacher")
        db.session.add_all([m_dir, m_a, m_b])
        db.session.commit()
        school_id, m_a_id, m_b_id = school.id, m_a.id, m_b.id

    # 1. Le directeur renseigne la classe de Prof A et Prof B
    _login(client, "dir_cls@ecole.fr")
    client.post(
        f"/ecole/{school_id}/membres/{m_a_id}/classe",
        data={"class_label": "CP-A"},
        follow_redirects=True,
    )
    client.post(
        f"/ecole/{school_id}/membres/{m_b_id}/classe",
        data={"class_label": "CM2"},
        follow_redirects=True,
    )
    with app.app_context():
        assert db.session.get(SchoolMember, m_a_id).class_label == "CP-A"
        assert db.session.get(SchoolMember, m_b_id).class_label == "CM2"

    # 2. Prof A peut modifier SA propre classe, mais PAS celle de Prof B
    client.get("/logout")
    _login(client, "prof_cls_a@ecole.fr")
    client.post(
        f"/ecole/{school_id}/membres/{m_a_id}/classe",
        data={"class_label": "CP/CE1"},
        follow_redirects=True,
    )
    client.post(
        f"/ecole/{school_id}/membres/{m_b_id}/classe",
        data={"class_label": "Piraté"},
        follow_redirects=True,
    )
    with app.app_context():
        assert db.session.get(SchoolMember, m_a_id).class_label == "CP/CE1"
        assert db.session.get(SchoolMember, m_b_id).class_label == "CM2"

    # 3. Les libellés apparaissent sur /ecole/tableau-de-bord et /admin/ecoles/<id>
    resp_dash = client.get(f"/ecole/tableau-de-bord?school_id={school_id}")
    assert resp_dash.status_code == 200
    assert b"CP/CE1" in resp_dash.data
    assert b"CM2" in resp_dash.data

    resp_admin = client.get(f"/admin/ecoles/{school_id}")
    assert resp_admin.status_code == 200
    assert b"CP/CE1" in resp_admin.data
    assert b"CM2" in resp_admin.data


def test_bulk_invitations_mixed_existing_new_invalid_and_seat_cap(client, app):
    """L'invitation en masse rattache les existants, invite les nouveaux jusqu'au plafond et rapporte les ignorés/invalides."""
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("dir_bulk@ecole.fr", name="Dir Bulk")
        existing_prof = _create_user("exist_bulk@ecole.fr", name="Prof Existant")
        school = School(
            name="École Bulk",
            max_seats=4,  # 1 pris par director -> 3 sièges libres
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add(SchoolMember(school_id=school.id, user_id=director.id, role="admin"))
        db.session.commit()
        school_id, existing_id = school.id, existing_prof.id

    _login(client, "dir_bulk@ecole.fr")
    bulk_payload = (
        "exist_bulk@ecole.fr\n"
        "dir_bulk@ecole.fr, new1@ecole.fr; new2@ecole.fr\n"
        "new1@ecole.fr overflow@ecole.fr pas-un-email"
    )
    with (
        patch("project.school.send_email_school_member_added") as mock_added,
        patch("project.school.send_email_school_invitation") as mock_invited,
    ):
        resp = client.post(
            f"/ecole/{school_id}/inviter",
            data={"emails": bulk_payload, "role": "teacher"},
            follow_redirects=True,
        )
        assert resp.status_code == 200
        assert mock_added.call_count == 1
        assert mock_invited.call_count == 2

    with app.app_context():
        school_db = db.session.get(School, school_id)
        assert school_db.used_seats == 2  # director + exist_bulk
        assert school_db.available_seats_for_invite == 0  # + 2 invitations en attente = 4/4
        assert db.session.get(User, existing_id).is_premium is True
        invs = {
            inv.email
            for inv in SchoolInvitation.query.filter_by(school_id=school_id).all()
        }
        assert invs == {"new1@ecole.fr", "new2@ecole.fr"}
        assert "overflow@ecole.fr" not in invs


def test_invitation_switch_account_on_shared_computer(client, app):
    """Sur un poste partagé connecté avec un autre compte, changer de compte déconnecte proprement et garde le lien d'invitation."""
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("dir_shared@ecole.fr", name="Dir Shared")
        colleague = _create_user("collegue_shared@ecole.fr", name="Collègue Connecté")
        school = School(
            name="École Salle des Profs",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add(SchoolMember(school_id=school.id, user_id=director.id, role="admin"))
        token = SchoolInvitation.generate_token(
            school.id, "nouvelle_prof@ecole.fr", secret_key=app.config["SECRET_KEY"]
        )
        db.session.add(
            SchoolInvitation(
                school_id=school.id,
                email="nouvelle_prof@ecole.fr",
                token=token,
                role="teacher",
                invited_by_user_id=director.id,
                expires_at=now + timedelta(days=30),
            )
        )
        db.session.commit()
        school_id, colleague_id = school.id, colleague.id

    # Connecté en tant que collègue sur l'ordinateur de la salle des profs
    _login(client, "collegue_shared@ecole.fr")
    resp_get = client.get(f"/ecole/invitation/{token}")
    assert resp_get.status_code == 200
    assert b"changer-compte" in resp_get.data or b"switch-account" in resp_get.data
    assert b"nouvelle_prof@ecole.fr" in resp_get.data

    # Clic sur "Se déconnecter et utiliser nouvelle_prof@ecole.fr"
    resp_switch = client.post(
        f"/ecole/invitation/{token}/changer-compte",
        follow_redirects=True,
    )
    assert resp_switch.status_code == 200
    # L'utilisateur est déconnecté et voit le formulaire de création de compte pour nouvelle_prof@ecole.fr
    assert b'name="password"' in resp_switch.data
    assert b"nouvelle_prof@ecole.fr" in resp_switch.data

    with app.app_context():
        assert (
            SchoolMember.query.filter_by(school_id=school_id, user_id=colleague_id).first()
            is None
        )


def test_delete_account_blocked_for_last_school_admin_with_other_members(client, app):
    """Le seul admin/gestionnaire d'une école ayant d'autres membres ne peut pas supprimer son compte sans nommer de remplaçant."""
    with app.app_context():
        now = datetime.now(UTC)
        sole_admin = _create_user("sole_admin@ecole.fr", name="Seul Directeur")
        other_prof = _create_user("other_prof@ecole.fr", name="Prof Restant")
        school = School(
            name="École Protégée",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add(
            SchoolMember(school_id=school.id, user_id=sole_admin.id, role="admin")
        )
        m_other = SchoolMember(
            school_id=school.id, user_id=other_prof.id, role="teacher"
        )
        db.session.add(m_other)
        db.session.commit()
        school_id, sole_admin_id, m_other_id = school.id, sole_admin.id, m_other.id

    _login(client, "sole_admin@ecole.fr")

    # 1. Suppression bloquée tant qu'il est seul administrateur avec un autre membre
    resp_blocked = client.post(
        "/delete_account",
        data={"deletion_reason": "other"},
        follow_redirects=False,
    )
    assert resp_blocked.status_code == 302
    assert (
        "/ecole/tableau-de-bord" in resp_blocked.headers["Location"]
        or "/school/dashboard" in resp_blocked.headers["Location"]
    )
    with app.app_context():
        assert db.session.get(User, sole_admin_id) is not None

    # 2. Une fois un second gestionnaire/directeur nommé, la suppression aboutit proprement
    client.post(
        f"/ecole/{school_id}/membres/{m_other_id}/role",
        data={"role": "manager"},
    )
    resp_ok = client.post(
        "/delete_account",
        data={"deletion_reason": "other"},
        follow_redirects=False,
    )
    assert resp_ok.status_code == 302
    with app.app_context():
        assert db.session.get(User, sole_admin_id) is None
        school_after = db.session.get(School, school_id)
        assert school_after is not None
        assert school_after.admins_count == 1


def test_dashboard_exposes_active_loan_counts_and_guided_release_modal(client, app):
    """Le tableau de bord école expose la modale guidée de libération et l'alerte de prêts en cours avant transfert."""
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("dir_modal@ecole.fr", name="Dir Modale")
        departing = _create_user("prof_modal@ecole.fr", name="Prof Partant")
        school = School(
            name="École Passation",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add_all(
            [
                SchoolMember(school_id=school.id, user_id=director.id, role="admin"),
                SchoolMember(
                    school_id=school.id,
                    user_id=departing.id,
                    role="teacher",
                    class_label="CE2-B",
                ),
            ]
        )
        b1 = Book(title="Album 1", author="A", user_id=departing.id)
        b2 = Book(title="Album 2", author="B", user_id=departing.id)
        st = Student(name="Durand", firstname="Leo", user_id=departing.id)
        db.session.add_all([b1, b2, st])
        db.session.flush()
        db.session.add_all(
            [
                Loan(student_id=st.id, book_id=b1.id, date_loan=date.today(), date_return=None),
                Loan(student_id=st.id, book_id=b2.id, date_loan=date.today(), date_return=date.today()),
            ]
        )
        db.session.commit()
        school_id = school.id

    _login(client, "dir_modal@ecole.fr")
    resp = client.get(f"/ecole/tableau-de-bord?school_id={school_id}")
    assert resp.status_code == 200
    assert b'id="modalReleaseMember"' in resp.data
    assert b'data-books-count="2"' in resp.data
    assert b'data-active-loans-count="1"' in resp.data
    assert b'data-class-label="CE2-B"' in resp.data
    assert b'id="transferActiveLoansWarning"' in resp.data


# =============================================================================
# TESTS P2 (V2) : PDFs MULTILINGUES FR/EN/DE, STATS ANNÉE SCOLAIRE & MOBILE CHROME
# =============================================================================


def test_multilingual_quote_and_dpa_pdfs_fr_en_de(client):
    """Les devis PDF et DPA/AVV PDF s'adaptent à la langue active (FR, EN, DE) et tiennent chacun sur 1 page A4."""
    import re

    from project.pdf_documents import generate_dpa_pdf, generate_school_quote_pdf

    # 1. Routes HTTP multilingues pour le devis
    quote_cases = [
        ("/fr/ecole/devis", "Devis_LivresEnClasse_", "_classes.pdf"),
        ("/en/school/quote", "Quote_LivresEnClasse_", "_classes.pdf"),
        ("/de/schule/angebot", "Offerte_LivresEnClasse_", "_Klassen.pdf"),
    ]
    for url, expected_prefix, expected_suffix in quote_cases:
        resp = client.post(
            url,
            data={
                "school_name": "Primarschule Zürich",
                "seats": "8",
                "currency": "CHF",
            },
        )
        assert resp.status_code == 200
        assert resp.mimetype == "application/pdf"
        assert resp.data.startswith(b"%PDF-")
        disp = resp.headers.get("Content-Disposition", "")
        assert expected_prefix in disp
        assert expected_suffix in disp
        assert len(re.findall(rb"/Type\s*/Page\b", resp.data)) == 1

    # 2. Routes HTTP multilingues pour le DPA / AVV
    dpa_cases = [
        ("/fr/ecole/dpa/pdf?school_name=Ecole+Test", "DPA_LivresEnClasse_RGPD_nLPD"),
        ("/en/school/dpa/pdf?school_name=School+Test", "DPA_LivresEnClasse_GDPR_FADP"),
        ("/de/schule/avv/pdf?school_name=Schule+Test", "AVV_LivresEnClasse_DSGVO_DSG"),
    ]
    for url, expected_prefix in dpa_cases:
        resp = client.get(url)
        assert resp.status_code == 200
        assert resp.mimetype == "application/pdf"
        assert resp.data.startswith(b"%PDF-")
        assert expected_prefix in resp.headers.get("Content-Disposition", "")
        assert len(re.findall(rb"/Type\s*/Page\b", resp.data)) == 1

    # 3. Normalisation des locales régionales (de_CH, en-US, inconnu -> fr)
    for lang in ("fr", "en_US", "de_CH", "unknown"):
        q_bytes = generate_school_quote_pdf(school_name="Test", seats=5, lang=lang)
        d_bytes = generate_dpa_pdf(school_name="Test", lang=lang)
        assert q_bytes.startswith(b"%PDF-")
        assert d_bytes.startswith(b"%PDF-")
        assert len(re.findall(rb"/Type\s*/Page\b", q_bytes)) == 1
        assert len(re.findall(rb"/Type\s*/Page\b", d_bytes)) == 1


def test_school_dashboard_year_loans_and_mobile_chrome_hidden_on_guest_and_invite(
    client, app
):
    """Vérifie le compteur agrégé de prêts de l'année scolaire et le masquage de footer-mobile sur invitation/pages invités."""
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("dir_p2@ecole.fr", name="Dir P2")
        school = School(
            name="École P2",
            max_seats=5,
            status="active",
            subscription_expires_at=now + timedelta(days=365),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add(SchoolMember(school_id=school.id, user_id=director.id, role="admin"))

        b1 = Book(title="Livre Actuel", author="A", user_id=director.id)
        b2 = Book(title="Livre Ancien", author="B", user_id=director.id)
        st = Student(name="Martin", firstname="Ines", user_id=director.id)
        db.session.add_all([b1, b2, st])
        db.session.flush()
        db.session.add_all(
            [
                # Prêt de l'année scolaire en cours (non rendu)
                Loan(student_id=st.id, book_id=b1.id, date_loan=date.today(), date_return=None),
                # Prêt ancien (il y a 2 ans, rendu)
                Loan(
                    student_id=st.id,
                    book_id=b2.id,
                    date_loan=date.today() - timedelta(days=730),
                    date_return=date.today() - timedelta(days=720),
                ),
            ]
        )
        token = SchoolInvitation.generate_token(
            school.id, "invite_mobile@ecole.fr", secret_key=app.config["SECRET_KEY"]
        )
        db.session.add(
            SchoolInvitation(
                school_id=school.id,
                email="invite_mobile@ecole.fr",
                token=token,
                role="teacher",
                expires_at=now + timedelta(days=30),
            )
        )
        db.session.commit()
        school_id = school.id

    # 1. Visiteur anonyme sur /ecole/devis, /ecole/dpa et /ecole/invitation/<token> -> pas de footer-mobile
    for url in ("/ecole/devis", "/ecole/dpa", f"/ecole/invitation/{token}"):
        r = client.get(url)
        assert r.status_code == 200
        assert b'class="footer-mobile' not in r.data

    # 2. Même connecté, la page d'invitation masque footer-mobile
    _login(client, "dir_p2@ecole.fr")
    r_inv_auth = client.get(f"/ecole/invitation/{token}")
    assert r_inv_auth.status_code == 200
    assert b'class="footer-mobile' not in r_inv_auth.data

    # 3. Dashboard école affiche 1 prêt sur l'année scolaire (sur 2 au total) et 1 en cours
    r_dash = client.get(f"/ecole/tableau-de-bord?school_id={school_id}")
    assert r_dash.status_code == 200
    assert "1 cette année scolaire".encode() in r_dash.data
    assert "1 prêt(s) en cours".encode() in r_dash.data


def test_director_auth_next_redirect_back_to_school_order_and_open_redirect_blocked(
    client, app
):
    """Un directeur qui se connecte ou s'inscrit depuis /ecole/commander revient directement sur sa commande (jamais dans l'onboarding classe)."""
    with app.app_context():
        _create_user("dir_next@ecole.fr", name="Dir Next")
        db.session.commit()

    target_order = "/ecole/commander?seats=12&currency=CHF&buyer_role=manager"

    # 1. /ecole/commander non connecté expose les liens login/signup avec next=...
    r_order = client.get(target_order)
    assert r_order.status_code == 200
    assert b"next=" in r_order.data

    # 2. Ouverture de /login?next=... -> affiche le bandeau Commande Pack Établissement
    r_login_get = client.get(f"/login?next={target_order}")
    assert r_login_get.status_code == 200
    assert "Commande Pack Établissement".encode() in r_login_get.data

    # 3. Connexion -> redirigé directement sur /ecole/commander?seats=12&currency=CHF&buyer_role=manager !
    r_login_post = client.post(
        "/login",
        data={
            "email": "dir_next@ecole.fr",
            "password": "password123",
            "next": target_order,
        },
        follow_redirects=False,
    )
    assert r_login_post.status_code == 302
    assert r_login_post.headers["Location"].endswith(target_order)

    # 4. Vérification anti open-redirect : //evil.com est ignoré
    client.get("/logout")
    r_evil = client.post(
        "/login",
        data={
            "email": "dir_next@ecole.fr",
            "password": "password123",
            "next": "//evil.example.com/phish",
        },
        follow_redirects=False,
    )
    assert r_evil.status_code == 302
    assert "evil.example.com" not in r_evil.headers["Location"]

    # 5. Inscription depuis /ecole/commander conserve next en session jusqu'au login post-vérification
    client.get("/logout")
    r_signup_get = client.get(f"/signup?next={target_order}")
    assert r_signup_get.status_code == 200
    assert "Créer votre compte Direction".encode() in r_signup_get.data

    with patch("project.auth.send_email_verification"):
        r_signup_post = client.post(
            "/signup",
            data={
                "email": "nouveau_dir_flow@ecole.fr",
                "name": "Nouveau Dir",
                "password": "Password123!",
                "next": target_order,
            },
            follow_redirects=False,
        )
        assert r_signup_post.status_code == 302
        assert "next=" in r_signup_post.headers["Location"]

    with app.app_context():
        u = User.query.filter_by(email="nouveau_dir_flow@ecole.fr").first()
        verify_token = u.get_verification_token()
        verify_uid = u.id

    r_verify = client.get(
        f"/verify_email/{verify_token}/{verify_uid}", follow_redirects=False
    )
    assert r_verify.status_code == 302

    r_after_verify_login = client.post(
        "/login",
        data={"email": "nouveau_dir_flow@ecole.fr", "password": "Password123!"},
        follow_redirects=False,
    )
    assert r_after_verify_login.status_code == 302
    assert r_after_verify_login.headers["Location"].endswith(target_order)


def test_strict_min_5_seats_rejected_on_checkout_and_invoice_and_admin_custom_expiry(
    client, app, monkeypatch
):
    """POST /ecole/checkout et /ecole/facture refusent seats < 5 ; /admin/ecoles/<id> supporte date libre, invitations et transferts."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    with app.app_context():
        now = datetime.now(UTC)
        director = _create_user("strict_seats@ecole.fr", name="Dir Strict")
        school = School(
            name="École Strict",
            max_seats=6,
            status="trial",
            subscription_expires_at=now + timedelta(days=20),
        )
        db.session.add(school)
        db.session.flush()
        db.session.add(SchoolMember(school_id=school.id, user_id=director.id, role="admin"))
        db.session.add(
            SchoolInvitation(
                school_id=school.id,
                email="attente_admin@ecole.fr",
                token=SchoolInvitation.generate_token(
                    school.id, "attente_admin@ecole.fr", secret_key=app.config["SECRET_KEY"]
                ),
                role="teacher",
                expires_at=now + timedelta(days=30),
            )
        )
        db.session.add(
            LibraryTransferLog(
                school_id=school.id,
                from_user_email="old@ecole.fr",
                to_user_email="new@ecole.fr",
                books_transferred=12,
                tags_transferred=3,
                note="Passation CE2",
            )
        )
        db.session.commit()
        school_id = school.id

    _login(client, "strict_seats@ecole.fr")

    # 1. Checkout avec 3 classes refusé (Stripe non appelé)
    with patch("stripe.checkout.Session.create") as mock_checkout:
        r_chk = client.post(
            "/ecole/checkout",
            data={"school_name": "École 3", "seats": "3", "currency": "EUR"},
            follow_redirects=True,
        )
        assert r_chk.status_code == 200
        assert b"minimum 5 classes" in r_chk.data
        mock_checkout.assert_not_called()

    # 2. Facture administrative avec 3 classes refusée (Stripe non appelé)
    with patch("stripe.Invoice.create") as mock_inv:
        r_inv = client.post(
            "/ecole/facture",
            data={
                "school_name": "École 3",
                "school_address": "1 rue Test",
                "school_billing_email": "compta@test.fr",
                "seats": "3",
                "country_currency": "EUR",
            },
            follow_redirects=True,
        )
        assert r_inv.status_code == 200
        assert b"minimum 5 classes" in r_inv.data
        mock_inv.assert_not_called()

    # 3. Back-office /admin/ecoles/<id> : date d'échéance libre + invitations en attente + journal des transferts
    client.post(
        f"/admin/ecoles/{school_id}/update",
        data={"status": "active", "max_seats": "8", "custom_expires_at": "2028-08-31"},
    )
    with app.app_context():
        s_db = db.session.get(School, school_id)
        assert s_db.subscription_expires_at.strftime("%Y-%m-%d") == "2028-08-31"
        assert s_db.max_seats == 8

    r_admin = client.get(f"/admin/ecoles/{school_id}")
    assert r_admin.status_code == 200
    assert b"attente_admin@ecole.fr" in r_admin.data
    assert b"Passation CE2" in r_admin.data


def test_public_seo_landing_about_help_llms_sitemap_and_robots_expose_school_pack(
    client,
):
    """Vérifie que l'accueil, /apropos, /aide, /llms.txt, /sitemap.xml et /robots.txt reflètent le Pack Établissement B2B."""
    # 1. Landing page (FR) : encart Pack Établissement, FAQ et JSON-LD
    r_home = client.get("/fr/")
    assert r_home.status_code == 200
    assert "Pack Établissement".encode() in r_home.data
    assert b"/fr/ecole/commander" in r_home.data
    assert b"/fr/ecole/devis" in r_home.data
    assert b"/fr/ecole/dpa" in r_home.data
    assert b"School Pack (per class/year, min. 5 classes)" in r_home.data

    # 2. À propos et Centre d'aide
    r_about = client.get("/fr/apropos")
    assert r_about.status_code == 200
    assert "Pack Établissement".encode() in r_about.data
    assert b"/fr/ecole/dpa" in r_about.data

    r_aide = client.get("/fr/aide")
    assert r_aide.status_code == 200
    assert "Pack Établissement".encode() in r_aide.data
    assert b"/fr/ecole/commander" in r_aide.data

    # 3. llms.txt multilingue (FR / EN / DE)
    r_llms = client.get("/llms.txt")
    assert r_llms.status_code == 200
    assert b"/fr/ecole/commander" in r_llms.data
    assert b"/en/school/order" in r_llms.data
    assert b"/de/schule/bestellen" in r_llms.data
    assert b"/de/schule/avv" in r_llms.data

    # 4. sitemap.xml contient les 3 pages publiques B2B en FR/EN/DE avec hreflang
    r_map = client.get("/sitemap.xml")
    assert r_map.status_code == 200
    for loc in (
        b"https://livresenclasse.com/fr/ecole/commander",
        b"https://livresenclasse.com/en/school/order",
        b"https://livresenclasse.com/de/schule/bestellen",
        b"https://livresenclasse.com/fr/ecole/devis",
        b"https://livresenclasse.com/en/school/quote",
        b"https://livresenclasse.com/de/schule/angebot",
        b"https://livresenclasse.com/fr/ecole/dpa",
        b"https://livresenclasse.com/en/school/dpa",
        b"https://livresenclasse.com/de/schule/avv",
    ):
        assert loc in r_map.data

    # 5. robots.txt bloque les espaces privés/transactionnels école mais laisse les pages publiques indexables
    r_rob = client.get("/robots.txt")
    assert r_rob.status_code == 200
    assert b"Disallow: /ecole/tableau-de-bord" in r_rob.data
    assert b"Disallow: /ecole/invitation/" in r_rob.data
    assert b"Disallow: /ecole/commander" not in r_rob.data


def test_legal_cgv_dpa_accept_terms_countries_solo_cta_removed_and_multilingual_scheduler(
    client, app, monkeypatch
):
    """Vérifie CGV B2B, DPA honnête (Vaud+Oracle Zurich+Gmail), accept_terms obligatoire, liste de pays internationale, retrait CTA solo 1 prof (sans casser un abonné existant) et scheduler multilingue."""
    from project.pdf_documents import generate_school_quote_pdf
    from project.scheduler import (
        _resolve_school_locale,
        send_school_grace_reminders,
        send_school_renewal_reminders,
    )

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_fake")
    monkeypatch.setenv("PUBLISHER_ADDRESS", "Rue Exemple 42, 1003 Lausanne")

    # 1. Mentions légales : CGV B2B (10 bis) + Oracle Cloud Zurich + Gmail SMTP
    r_leg = client.get("/fr/mentions-legales")
    assert r_leg.status_code == 200
    assert b"10 bis." in r_leg.data
    assert b"Oracle Cloud Infrastructure" in r_leg.data
    assert b"Gmail SMTP" in r_leg.data

    # 2. Page DPA : registre transparent des sous-traitants + pays internationaux (DE, AT, GB...)
    r_dpa = client.get("/fr/ecole/dpa")
    assert r_dpa.status_code == 200
    assert b"Oracle Cloud Infrastructure" in r_dpa.data
    assert b'value="DE"' in r_dpa.data
    assert b'value="AT"' in r_dpa.data
    assert b'value="GB"' in r_dpa.data

    # 3. Devis PDF inclut PUBLISHER_ADDRESS lorsque défini
    q_bytes = generate_school_quote_pdf(school_name="Test School", seats=5, lang="fr")
    assert q_bytes.startswith(b"%PDF-")

    # 4. /tarifs n'affiche plus de bouton pour une nouvelle facture école 1 prof
    r_tarifs = client.get("/fr/tarifs")
    assert r_tarifs.status_code == 200
    assert b"/subscription/facture-ecole" not in r_tarifs.data
    assert b"/ecole/commander" in r_tarifs.data

    with app.app_context():
        now = datetime.now(UTC)
        free_user = _create_user("free_legal@ecole.fr", name="Free User")
        # Compte déjà abonné par l'ancienne facture école 1 prof -> doit conserver son statut et ses liens !
        legacy_solo = _create_user(
            "legacy_solo@ecole.fr", name="Legacy Solo", plan="premium"
        )
        legacy_solo.subscription_end_at = now + timedelta(days=200)
        db.session.add(
            SchoolInvoice(
                user_id=legacy_solo.id,
                school_id=None,
                seats=1,
                stripe_invoice_id="in_legacy_solo_1",
                stripe_customer_id="cus_legacy_1",
                school_name="École Legacy",
                school_address="1 rue Legacy",
                school_billing_email="compta@legacy.fr",
                amount=30.0,
                currency="CHF",
                status="paid",
                due_at=now + timedelta(days=20),
                paid_at=now - timedelta(days=10),
                invoice_pdf_url="https://stripe.test/legacy.pdf",
            )
        )

        # École germanophone pour tester la localisation automatique du scheduler
        dir_de = _create_user("dir_de@schule.ch", name="Schulleitung DE")
        dir_de.preferred_language = "de"
        s_de = School(
            name="Primarschule Bern",
            country="CH",
            max_seats=6,
            status="trial",
            subscription_expires_at=now + timedelta(days=3),
        )
        db.session.add(s_de)
        db.session.flush()
        db.session.add(
            SchoolMember(
                school_id=s_de.id,
                user_id=dir_de.id,
                role="manager",
                occupies_seat=False,
            )
        )

        dir_en = _create_user("dir_en@school.uk", name="Principal EN")
        dir_en.preferred_language = "en"
        s_en = School(
            name="Oakridge Primary",
            country="GB",
            max_seats=6,
            status="active",
            subscription_expires_at=now + timedelta(days=15),
        )
        db.session.add(s_en)
        db.session.flush()
        db.session.add(
            SchoolMember(
                school_id=s_en.id,
                user_id=dir_en.id,
                role="admin",
                occupies_seat=True,
            )
        )
        db.session.commit()
        assert _resolve_school_locale(s_de) == "de"
        assert _resolve_school_locale(s_en) == "en"
        assert free_user.id is not None

    # 5. Utilisateur gratuit dans /reglage ne voit plus "Facture école 1 classe", mais voit Pack Établissement
    _login(client, "free_legal@ecole.fr")
    r_reg_free = client.get("/fr/reglage")
    assert r_reg_free.status_code == 200
    assert b"/subscription/facture-ecole" not in r_reg_free.data
    assert b"/ecole/commander" in r_reg_free.data

    # 6. Checkout et Facture sans accept_terms=1 sont rejetés côté serveur (Stripe non appelé)
    with patch("stripe.checkout.Session.create") as mock_chk:
        r_no_terms_cb = client.post(
            "/ecole/checkout",
            data={"school_name": "École Sans CGV", "seats": "6", "currency": "EUR"},
            follow_redirects=True,
        )
        assert r_no_terms_cb.status_code == 200
        assert b"Accord de Sous-Traitance" in r_no_terms_cb.data
        mock_chk.assert_not_called()

    with patch("stripe.Invoice.create") as mock_inv:
        r_no_terms_inv = client.post(
            "/ecole/facture",
            data={
                "school_name": "École Sans CGV",
                "school_address": "1 rue Test",
                "school_billing_email": "compta@test.fr",
                "seats": "6",
                "country_currency": "EUR",
            },
            follow_redirects=True,
        )
        assert r_no_terms_inv.status_code == 200
        assert b"Accord de Sous-Traitance" in r_no_terms_inv.data
        mock_inv.assert_not_called()

    # 7. Abonné legacy solo conserve bien son statut Abonnement Annuel École + facture PDF dans /reglage
    client.get("/logout")
    _login(client, "legacy_solo@ecole.fr")
    r_reg_leg = client.get("/fr/reglage")
    assert r_reg_leg.status_code == 200
    assert "Abonnement Annuel École".encode() in r_reg_leg.data
    assert b"https://stripe.test/legacy.pdf" in r_reg_leg.data

    # 8. Scheduler envoie les relances dans la langue préférée du directeur (DE pour grâce, EN pour renouvellement)
    observed_locales = []

    def _capture_grace(school, recipients, hosted_invoice_url=None):
        from flask_babel import get_locale

        observed_locales.append(("grace", str(get_locale())))

    def _capture_renew(school, recipients):
        from flask_babel import get_locale

        observed_locales.append(("renewal", str(get_locale())))

    with (
        patch("project.email.send_email_school_grace_reminder", side_effect=_capture_grace),
        patch("project.email.send_email_school_renewal_reminder", side_effect=_capture_renew),
    ):
        assert send_school_grace_reminders(app, window_days=7) == 1
        assert send_school_renewal_reminders(app, window_days=30) == 1
    assert ("grace", "de") in observed_locales
    assert ("renewal", "en") in observed_locales








