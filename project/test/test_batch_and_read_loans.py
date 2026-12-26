from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy.exc import OperationalError

from project import create_app, db
from project.archive import compute_archive_stats
from project.config_plans import MAX_FREE_SCANS
from project.models import Book, Loan, Student, User


@pytest.fixture
def app():
    app = create_app(
        {
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "LOGIN_DISABLED": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SECRET_KEY": "test-batch-secret",
        }
    )
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def teacher_data(app):
    with app.app_context():
        teacher = User(
            email="prof1@ecole.fr",
            password="hash",
            name="Mme Martin",
            is_verified=True,
            plan="free",
            free_scans_used=0,
            default_loan_duration_days=14,
        )
        other_teacher = User(
            email="prof2@ecole.fr",
            password="hash",
            name="M. Durand",
            is_verified=True,
            plan="free",
        )
        db.session.add_all([teacher, other_teacher])
        db.session.commit()

        s1 = Student(name="Dupont", firstname="Alice", user_id=teacher.id)
        s2 = Student(name="Martin", firstname="Lucas", user_id=teacher.id)
        s_archived = Student(
            name="Ancien",
            firstname="Paul",
            user_id=teacher.id,
            is_archived=True,
        )
        s_other = Student(name="Autre", firstname="Eva", user_id=other_teacher.id)

        b1 = Book(
            title="Le Petit Prince",
            author="Saint-Exupéry",
            isbn="9782070612758",
            barcode="BAC-A-001",
            user_id=teacher.id,
        )
        b2 = Book(
            title="Harry Potter",
            author="J.K. Rowling",
            isbn="9782070584628",
            barcode="BAC-A-002",
            user_id=teacher.id,
        )
        b3 = Book(
            title="Astérix le Gaulois",
            author="Goscinny",
            isbn="9782012101333",
            barcode="BAC-B-001",
            user_id=teacher.id,
        )
        b_other = Book(
            title="Livre Autre Classe",
            isbn="9780000000999",
            user_id=other_teacher.id,
        )

        db.session.add_all([s1, s2, s_archived, s_other, b1, b2, b3, b_other])
        db.session.commit()

        return {
            "teacher_id": teacher.id,
            "other_teacher_id": other_teacher.id,
            "s1_id": s1.id,
            "s2_id": s2.id,
            "s_archived_id": s_archived.id,
            "s_other_id": s_other.id,
            "b1_id": b1.id,
            "b2_id": b2.id,
            "b3_id": b3.id,
            "b_other_id": b_other.id,
        }


def test_batch_loan_multiple_books_success(app, client, teacher_data):
    """Prêt groupé de 3 livres pour un élève avec date de retour prévue."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        with (
            patch("project.emprunt.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
        ):
            resp = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s1_id"],
                    "book_ids": [
                        teacher_data["b1_id"],
                        teacher_data["b2_id"],
                        teacher_data["b3_id"],
                    ],
                    "mode": "loan",
                    "expected_return_date": "2026-12-31",
                },
            )
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["success"] is True
            assert data["mode"] == "loan"
            assert data["count"] == 3
            assert len(data["loan_ids"]) == 3

            loans = Loan.query.filter_by(student_id=teacher_data["s1_id"]).all()
            assert len(loans) == 3
            for loan in loans:
                assert loan.date_loan == datetime.now(tz=UTC).date()
                assert loan.date_return is None
                assert str(loan.expected_return_date) == "2026-12-31"
                assert loan.notes is None


def test_batch_loan_default_duration_fallback(app, client, teacher_data):
    """Sans date explicite, le prêt groupé utilise default_loan_duration_days."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        teacher.default_loan_duration_days = 21
        db.session.commit()

        today = datetime.now(tz=UTC).date()
        with (
            patch("project.emprunt.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
        ):
            resp = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s1_id"],
                    "book_ids": [teacher_data["b1_id"]],
                    "mode": "loan",
                },
            )
            assert resp.status_code == 200
            loan = Loan.query.filter_by(book_id=teacher_data["b1_id"]).first()
            assert loan is not None
            assert loan.expected_return_date == today + timedelta(days=21)


def test_batch_loan_mark_as_read_and_stats_integration(app, client, teacher_data):
    """Mode 'read' crée des emprunts immédiatement rendus, sans distinction et intégrés partout."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        today = datetime.now(tz=UTC).date()

        with (
            patch("project.emprunt.current_user", teacher),
            patch("project.main.current_user", teacher),
            patch("project.eleve.current_user", teacher),
            patch("project.archive.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
        ):
            resp = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s1_id"],
                    "book_ids": [teacher_data["b1_id"], teacher_data["b2_id"]],
                    "mode": "read",
                },
            )
            assert resp.status_code == 200
            data = resp.get_json()
            assert data["success"] is True
            assert data["mode"] == "read"
            assert data["count"] == 2

            loans = Loan.query.filter_by(student_id=teacher_data["s1_id"]).all()
            assert len(loans) == 2
            for loan in loans:
                assert loan.date_loan == today
                assert loan.date_return == today
                assert loan.expected_return_date is None
                assert loan.notes is None
                assert loan.is_late is False

            # N'apparaît pas dans les emprunts actifs, apparaît dans tous les emprunts
            res_active = client.get("/emprunt?active_loan=1")
            assert res_active.status_code == 200
            assert "Le Petit Prince" not in res_active.get_data(as_text=True)

            res_all = client.get("/emprunt?active_loan=0")
            assert res_all.status_code == 200
            all_html = res_all.get_data(as_text=True)
            assert "Le Petit Prince" in all_html
            assert "Harry Potter" in all_html

            # Compté dans la fiche élève
            res_student = client.get(f"/eleve/{teacher_data['s1_id']}")
            assert res_student.status_code == 200
            st_html = res_student.get_data(as_text=True)
            assert "Le Petit Prince" in st_html
            assert "Scanner des livres" in st_html

            # Compté dans le graphique dashboard
            res_api = client.get(
                f"/api/student_books_read?from={(today - timedelta(days=1)).isoformat()}&to={(today + timedelta(days=1)).isoformat()}"
            )
            assert res_api.status_code == 200
            api_json = res_api.get_json()
            idx = api_json["labels"].index("Dupont Alice")
            assert api_json["data"][idx] == 2

            # Compté dans les stats d'archivage et ne bloque pas le wizard
            stats = compute_archive_stats(
                teacher.id,
                today - timedelta(days=1),
                today + timedelta(days=1),
            )
            assert stats["total_loans"] == 2


def test_batch_loan_deduplicates_book_ids(app, client, teacher_data):
    """Des IDs de livres dupliqués dans la requête ne créent qu'un seul prêt par livre."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        with (
            patch("project.emprunt.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
        ):
            resp = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s1_id"],
                    "book_ids": [
                        teacher_data["b1_id"],
                        teacher_data["b1_id"],
                        teacher_data["b2_id"],
                    ],
                    "mode": "loan",
                },
            )
            assert resp.status_code == 200
            assert resp.get_json()["count"] == 2
            assert Loan.query.count() == 2


def test_batch_loan_rejects_already_loaned_book_for_loan_and_read(
    app, client, teacher_data
):
    """Un livre déjà emprunté bloque aussi bien le prêt groupé que 'livre lu' (atomique)."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        existing = Loan(
            book_id=teacher_data["b1_id"],
            student_id=teacher_data["s2_id"],
            date_loan=datetime.now(tz=UTC).date(),
            date_return=None,
        )
        db.session.add(existing)
        db.session.commit()

        with (
            patch("project.emprunt.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
        ):
            for mode in ("loan", "read"):
                resp = client.post(
                    "/emprunt/batch",
                    json={
                        "student_id": teacher_data["s1_id"],
                        "book_ids": [teacher_data["b1_id"], teacher_data["b2_id"]],
                        "mode": mode,
                    },
                )
                assert resp.status_code == 409
                payload = resp.get_json()
                assert payload["error"] == "book_already_loaned"
                assert payload["conflict_book_ids"] == [teacher_data["b1_id"]]

            # Aucun prêt partiel n'a été créé pour b2
            assert Loan.query.count() == 1


def test_batch_loan_validation_and_multi_tenant_isolation(app, client, teacher_data):
    """Validation des entrées et isolation stricte entre enseignants."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        with (
            patch("project.emprunt.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
        ):
            # Mode invalide
            r1 = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s1_id"],
                    "book_ids": [teacher_data["b1_id"]],
                    "mode": "invalid",
                },
            )
            assert r1.status_code == 400

            # Liste de livres vide
            r2 = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s1_id"],
                    "book_ids": [],
                    "mode": "loan",
                },
            )
            assert r2.status_code == 400

            # Élève archivé refusé
            r3 = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s_archived_id"],
                    "book_ids": [teacher_data["b1_id"]],
                    "mode": "loan",
                },
            )
            assert r3.status_code == 404

            # Élève d'un autre enseignant refusé
            r4 = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s_other_id"],
                    "book_ids": [teacher_data["b1_id"]],
                    "mode": "loan",
                },
            )
            assert r4.status_code == 404

            # Livre d'un autre enseignant refusé (atomique : 0 prêt créé)
            r5 = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s1_id"],
                    "book_ids": [teacher_data["b1_id"], teacher_data["b_other_id"]],
                    "mode": "loan",
                },
            )
            assert r5.status_code == 404
            assert Loan.query.count() == 0


def test_batch_loan_retry_on_locked(app, client, teacher_data):
    """Vérifie la résilience de /emprunt/batch en cas de verrou SQLite temporaire."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        counter = {"calls": 0}
        real_commit = db.session.commit

        def fake_commit():
            counter["calls"] += 1
            if counter["calls"] == 1:
                raise OperationalError(
                    "INSERT INTO loan", {}, Exception("database is locked")
                )
            return real_commit()

        with (
            patch("project.emprunt.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
            patch.object(db.session, "commit", side_effect=fake_commit),
            patch("project.emprunt.time.sleep") as mock_sleep,
        ):
            resp = client.post(
                "/emprunt/batch",
                json={
                    "student_id": teacher_data["s1_id"],
                    "book_ids": [teacher_data["b1_id"], teacher_data["b2_id"]],
                    "mode": "loan",
                },
            )
            assert resp.status_code == 200
            assert counter["calls"] == 2
            mock_sleep.assert_called_once()
            assert Loan.query.count() == 2


def test_livre_edit_student_mark_as_read_and_already_loaned_guard(
    app, client, teacher_data
):
    """Depuis la fiche livre : 'Livre lu' crée un emprunt rendu, et est refusé si le livre est déjà prêté."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        today = datetime.now(tz=UTC).date()

        with (
            patch("project.livre.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
        ):
            # 1. Livre disponible -> Marquer comme lu
            resp = client.post(
                f"/livre/{teacher_data['b1_id']}/edit-student",
                data={
                    "student_id": str(teacher_data["s1_id"]),
                    "loan_mode": "read",
                },
            )
            assert resp.status_code == 302

            loan = Loan.query.filter_by(book_id=teacher_data["b1_id"]).first()
            assert loan is not None
            assert loan.date_loan == today
            assert loan.date_return == today
            assert loan.expected_return_date is None
            assert loan.notes is None

            # La fiche livre affiche toujours le livre comme Disponible avec le bouton Livre lu
            page = client.get(f"/livre/{teacher_data['b1_id']}")
            assert page.status_code == 200
            html = page.get_data(as_text=True)
            assert "Disponible" in html
            assert "Livre lu" in html

            # 2. Prêter le livre -> puis tenter 'Livre lu' dessus doit être refusé
            resp_loan = client.post(
                f"/livre/{teacher_data['b1_id']}/edit-student",
                data={
                    "student_id": str(teacher_data["s2_id"]),
                    "loan_mode": "loan",
                },
            )
            assert resp_loan.status_code == 302
            assert Loan.query.filter_by(book_id=teacher_data["b1_id"]).count() == 2

            resp_blocked = client.post(
                f"/livre/{teacher_data['b1_id']}/edit-student",
                data={
                    "student_id": str(teacher_data["s1_id"]),
                    "loan_mode": "read",
                },
            )
            assert resp_blocked.status_code == 302
            # Toujours seulement 2 prêts (le refus n'en a pas créé un 3e)
            assert Loan.query.filter_by(book_id=teacher_data["b1_id"]).count() == 2


def test_livre_scann_student_preselection_and_multi_tenant(app, client, teacher_data):
    """/livre/scann?student_id=... pré-sélectionne l'élève de l'enseignant et ignore celui d'un autre."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        with (
            patch("project.livre.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
        ):
            res_own = client.get(f"/livre/scann?student_id={teacher_data['s1_id']}")
            assert res_own.status_code == 200
            html_own = res_own.get_data(as_text=True)
            assert f'value="{teacher_data["s1_id"]}" selected' in html_own
            assert "Dupont Alice" in html_own
            assert "Autre Eva" not in html_own

            res_other = client.get(
                f"/livre/scann?student_id={teacher_data['s_other_id']}"
            )
            assert res_other.status_code == 200
            html_other = res_other.get_data(as_text=True)
            assert f'value="{teacher_data["s_other_id"]}" selected' not in html_other


def test_livre_exist_student_card_and_multiple_copies(app, client, teacher_data):
    """Scan de carte ELEVE-<id> (0 quota consommé, multi-tenant) et réponse enrichie pour exemplaires multiples."""
    with app.app_context():
        teacher = db.session.get(User, teacher_data["teacher_id"])
        # Mettre l'utilisateur au plafond de scans gratuits pour vérifier que ELEVE-<id> passe quand même
        teacher.free_scans_used = MAX_FREE_SCANS
        db.session.commit()

        with (
            patch("project.livre.current_user", teacher),
            patch("flask_login.utils._get_user", return_value=teacher),
        ):
            # 1. Carte élève valide de la classe
            res_st = client.get(f"/livre/ELEVE-{teacher_data['s1_id']}/exist")
            assert res_st.status_code == 200
            st_data = res_st.get_json()
            assert st_data["is_student"] is True
            assert st_data["student_id"] == teacher_data["s1_id"]
            assert st_data["student_display_name"] == "Alice Dupont"
            assert teacher.free_scans_used == MAX_FREE_SCANS

            # 2. Carte élève d'un autre enseignant -> 404
            res_other = client.get(f"/livre/ELEVE-{teacher_data['s_other_id']}/exist")
            assert res_other.status_code == 404
            assert res_other.get_json()["is_student"] is True

            # 3. Exemplaires multiples (1 emprunté, 1 disponible)
            teacher.free_scans_used = 0
            copy2 = Book(
                title="Le Petit Prince",
                author="Saint-Exupéry",
                isbn="9782070612758",
                barcode="BAC-A-009",
                user_id=teacher.id,
            )
            db.session.add(copy2)
            db.session.commit()

            active_loan = Loan(
                book_id=teacher_data["b1_id"],
                student_id=teacher_data["s2_id"],
                date_loan=datetime.now(tz=UTC).date(),
            )
            db.session.add(active_loan)
            db.session.commit()

            res_multi = client.get("/livre/9782070612758/exist")
            assert res_multi.status_code == 200
            multi_data = res_multi.get_json()
            assert multi_data["multiple"] is True
            assert len(multi_data["books"]) == 2
            assert multi_data["scans_used"] == 1
            assert multi_data["max_scans"] == MAX_FREE_SCANS
            loaned_flags = {b["id"]: b["is_loaned"] for b in multi_data["books"]}
            assert loaned_flags[teacher_data["b1_id"]] is True
            assert loaned_flags[copy2.id] is False


def test_aide_scanner_grouped_loan_section_multilingual(client):
    """Vérifie la section d'aide sur le prêt groupé & livre lu sur /aide#scanner en FR/EN/DE."""
    expected = {
        "fr": "Scanner plusieurs livres pour un même élève (prêt groupé &amp; livre lu)",
        "en": "Scan multiple books for the same student (group loan &amp; book read)",
        "de": "Mehrere Bücher für eine/n Schüler/in scannen (Sammelausleihe &amp; Buch gelesen)",
    }
    for lang, heading in expected.items():
        res = client.get(f"/{lang}/aide")
        assert res.status_code == 200
        html = res.get_data(as_text=True)
        assert 'id="pret-groupe"' in html
        assert heading in html or heading.replace("&amp;", "&") in html
