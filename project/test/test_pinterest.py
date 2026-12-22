"""
Tests unitaires et d'intégration pour l'automatisation Pinterest multilingue (FR / EN / DE).
"""

from __future__ import annotations

import base64
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from project import create_app, db
from project.models import PinterestBatch, PinterestPin
from project.pinterest.api_client import (
    PINTEREST_API_PROD,
    PINTEREST_API_SANDBOX,
    build_oauth_authorize_url,
    create_pin,
    get_api_base,
    get_valid_access_token,
    list_boards,
    store_oauth_tokens,
)
from project.pinterest.catalog import (
    build_destination_url,
    get_next_publish_slots,
    pick_next_editorial_topic,
)
from project.pinterest.crypto import decrypt_secret, encrypt_secret
from project.pinterest.gemini_client import (
    generate_background_image,
    generate_multilingual_pin_copy,
    regenerate_single_pin_copy,
)
from project.pinterest.visual_generator import (
    PIN_HEIGHT,
    PIN_WIDTH,
    get_media_dir,
    render_pin_image,
    save_ai_background_bytes,
)
from project.pinterest.workflow import (
    create_batch_with_ai,
    get_or_create_config,
    run_pinterest_automation_tick,
)


def _make_sample_png_bytes(color=(120, 160, 210), size=(600, 900)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


SAMPLE_GEMINI_RESPONSE = {
    "image_prompt": "Cozy primary school reading corner illustration, warm light, no text",
    "fr": {
        "title": "Passeport de lecture gratuit à imprimer pour votre classe",
        "description": "Motivez vos élèves du CP au CM2 avec ce passeport de lecture gratuit à imprimer. Idéal pour animer votre bibliothèque de classe ! #bibliothequedeclasse #cycle2 #lecture",
        "alt_text": "Passeport de lecture imprimable Livres en Classe",
        "overlay_badge": "RESSOURCE GRATUITE",
        "overlay_headline": "Passeport de lecture à imprimer",
        "overlay_subheadline": "Motivez vos élèves toute l'année scolaire",
        "overlay_bullets": [
            "Prêt à imprimer en format livret A5",
            "Suivi visuel des paliers de lecture",
            "100% gratuit sur livresenclasse.com",
        ],
    },
    "en": {
        "title": "Free Printable Reading Passport for Elementary Classrooms",
        "description": "Motivate K-5 students to read more with this free printable classroom reading passport. Easy to fold, track milestones, and pair with Livres en Classe! #classroomlibrary #elementaryteacher",
        "alt_text": "Free printable reading passport for elementary students",
        "overlay_badge": "FREE PRINTABLE",
        "overlay_headline": "Classroom Reading Passport",
        "overlay_subheadline": "Keep elementary readers excited all year long",
        "overlay_bullets": [
            "Print-ready booklet for K-5 classes",
            "Track books read and reading milestones",
            "Free classroom library tools included",
        ],
    },
    "de": {
        "title": "Kostenloser Lesepass zum Ausdrucken für die Grundschule",
        "description": "Fördern Sie die Lesemotivation in der Grundschule mit diesem kostenlosen Lesepass für Ihre Klassenbibliothek. Sofort druckbereit für Klasse 1 bis 4! #grundschule #klassenbibliothek",
        "alt_text": "Druckbarer Lesepass für die Klassenbibliothek in der Grundschule",
        "overlay_badge": "KOSTENLOSE VORLAGE",
        "overlay_headline": "Lesepass für die Grundschule",
        "overlay_subheadline": "Spielerisch mehr lesen in Klasse 1 bis 4",
        "overlay_bullets": [
            "Sofort druckbereit für Ihre Klasse",
            "Übersichtliche Lesefortschritte für Kinder",
            "Perfekt für jede Klassenbibliothek",
        ],
    },
}


@pytest.fixture()
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "WTF_CSRF_ENABLED": False,
            "SECRET_KEY": "test-pinterest-secret-key",
        }
    )
    app.instance_path = str(tmp_path / "instance")
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)
    with app.app_context():
        db.create_all()
    yield app


@pytest.fixture()
def client(app):
    return app.test_client()


# ---------------------------------------------------------------------------
# 1. Chiffrement des tokens OAuth2
# ---------------------------------------------------------------------------
def test_crypto_roundtrip_and_tamper_detection():
    secret = "super-secret-flask-key"
    token = "pina_live_token_1234567890_abcdef"
    encrypted = encrypt_secret(token, secret)
    assert encrypted is not None
    assert token not in encrypted
    assert decrypt_secret(encrypted, secret) == token

    # Falsification détectée
    tampered = encrypted[:-2] + ("AA" if not encrypted.endswith("AA") else "BB")
    with pytest.raises(ValueError):
        decrypt_secret(tampered, secret)

    # Mauvaise clé détectée
    with pytest.raises(ValueError):
        decrypt_secret(encrypted, "wrong-secret")


# ---------------------------------------------------------------------------
# 2. Calendrier éditorial & créneaux Mercredi / Dimanche
# ---------------------------------------------------------------------------
def test_next_publish_slots_are_wednesday_and_sunday():
    # Lundi 14 décembre 2026 à 10:00 UTC
    monday = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
    slots = get_next_publish_slots(from_dt=monday, count=4, publish_hour_utc=16)
    assert len(slots) == 4
    assert [s.weekday() for s in slots] == [2, 6, 2, 6]  # Mer, Dim, Mer, Dim
    assert slots[0] == datetime(2026, 12, 16, 16, 0, tzinfo=UTC)
    assert slots[1] == datetime(2026, 12, 20, 16, 0, tzinfo=UTC)


def test_build_destination_url_localizes_cleanly():
    url_fr = build_destination_url(
        "/ressources/diplome-de-lecture-a-imprimer", "fr", "diplome"
    )
    url_de = build_destination_url(
        "/fr/ressources/diplome-de-lecture-a-imprimer", "de", "diplome"
    )
    assert url_fr.startswith(
        "https://livresenclasse.com/fr/ressources/diplome-de-lecture-a-imprimer?"
    )
    assert url_de.startswith(
        "https://livresenclasse.com/de/ressources/diplome-de-lecture-a-imprimer?"
    )
    assert "utm_source=pinterest" in url_de


def test_pick_next_editorial_topic_avoids_recent():
    first = pick_next_editorial_topic([])
    second = pick_next_editorial_topic([first.topic])
    assert second.topic != first.topic


# ---------------------------------------------------------------------------
# 3. Client Gemini (Texte + Image)
# ---------------------------------------------------------------------------
def test_gemini_multilingual_copy_parses_json_response():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [
            {"content": {"parts": [{"text": json.dumps(SAMPLE_GEMINI_RESPONSE)}]}}
        ]
    }

    with patch(
        "project.pinterest.gemini_client.requests.post", return_value=mock_resp
    ) as m_post:
        result = generate_multilingual_pin_copy(
            topic="Passeport de lecture",
            pillar="ressource",
            target_path="/ressources/passeport-de-lecture-a-imprimer",
            api_key="fake-gemini-key",
        )

    assert m_post.called
    assert set(result.keys()) == {"fr", "en", "de", "image_prompt"}
    assert len(result["fr"]["title"]) <= 100
    assert len(result["de"]["description"]) <= 500
    assert len(result["en"]["overlay_bullets"]) == 3


def test_gemini_regenerate_single_language():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "candidates": [
            {"content": {"parts": [{"text": json.dumps(SAMPLE_GEMINI_RESPONSE["de"])}]}}
        ]
    }
    with patch("project.pinterest.gemini_client.requests.post", return_value=mock_resp):
        res = regenerate_single_pin_copy(
            topic="Lesepass",
            pillar="ressource",
            target_path="/ressources/passeport-de-lecture-a-imprimer",
            lang="de",
            custom_feedback="Plus court",
            api_key="fake-key",
        )
    assert "Grundschule" in res["title"]


def test_gemini_background_image_imagen_and_native_modes():
    png_bytes = _make_sample_png_bytes()
    b64_png = base64.b64encode(png_bytes).decode("ascii")

    # Mode Imagen (:predict)
    mock_imagen = MagicMock()
    mock_imagen.status_code = 200
    mock_imagen.json.return_value = {"predictions": [{"bytesBase64Encoded": b64_png}]}
    with patch(
        "project.pinterest.gemini_client.requests.post", return_value=mock_imagen
    ):
        out = generate_background_image(
            "Cozy classroom reading corner",
            api_key="fake-key",
            model="imagen-3.0-generate-002",
        )
    assert out == png_bytes

    # Mode Gemini Image natif (:generateContent)
    mock_native = MagicMock()
    mock_native.status_code = 200
    mock_native.json.return_value = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"inlineData": {"mimeType": "image/png", "data": b64_png}}
                    ]
                }
            }
        ]
    }
    with patch(
        "project.pinterest.gemini_client.requests.post", return_value=mock_native
    ):
        out2 = generate_background_image(
            "Cozy classroom reading corner",
            api_key="fake-key",
            model="gemini-2.5-flash-image",
        )
    assert out2 == png_bytes


# ---------------------------------------------------------------------------
# 4. Générateur visuel Pillow (Templates + IA Hybride)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("mode", "style"),
    [
        ("template", "editorial_card"),
        ("template", "app_mockup"),
        ("template", "checklist"),
        ("ai_hybrid", "ai_editorial"),
        ("ai_hybrid", "ai_split"),
    ],
)
@pytest.mark.parametrize("lang", ["fr", "en", "de"])
def test_visual_generator_renders_all_styles_and_languages(tmp_path, mode, style, lang):
    bg_file = None
    if mode == "ai_hybrid":
        bg_file = save_ai_background_bytes(_make_sample_png_bytes(), tmp_path)

    copy = SAMPLE_GEMINI_RESPONSE[lang]
    filename = render_pin_image(
        instance_path=tmp_path,
        lang=lang,
        visual_mode=mode,
        template_style=style,
        badge=copy["overlay_badge"],
        headline=copy["overlay_headline"],
        subheadline=copy["overlay_subheadline"],
        bullets=copy["overlay_bullets"],
        bg_image_filename=bg_file,
    )
    out_path = get_media_dir(tmp_path) / filename
    assert out_path.exists()
    with Image.open(out_path) as img:
        assert img.size == (PIN_WIDTH, PIN_HEIGHT)
        assert img.format == "PNG"


# ---------------------------------------------------------------------------
# 5. Client API Pinterest v5
# ---------------------------------------------------------------------------
def test_pinterest_api_client_sandbox_prod_refresh_and_create_pin(
    app, tmp_path, monkeypatch
):
    monkeypatch.setenv("PINTEREST_CLIENT_ID", "cid_123")
    monkeypatch.setenv("PINTEREST_CLIENT_SECRET", "csec_456")

    assert get_api_base(True) == PINTEREST_API_SANDBOX
    assert get_api_base(False) == PINTEREST_API_PROD

    auth_url = build_oauth_authorize_url(
        "https://livresenclasse.com/fr/admin/pinterest/oauth/callback", "st123"
    )
    assert "client_id=cid_123" in auth_url
    assert "pins%3Awrite" in auth_url
    assert "state=st123" in auth_url

    with app.app_context():
        cfg = get_or_create_config()
        cfg.use_sandbox = True
        # Token déjà expiré pour tester l'auto-refresh
        store_oauth_tokens(
            cfg,
            {
                "access_token": "old_access",
                "refresh_token": "refresh_xyz",
                "expires_in": -60,
            },
            app_secret_key=app.config["SECRET_KEY"],
        )
        db.session.commit()

        refresh_resp = MagicMock()
        refresh_resp.status_code = 200
        refresh_resp.json.return_value = {
            "access_token": "fresh_access_token",
            "refresh_token": "refresh_xyz_2",
            "expires_in": 3600,
        }
        with patch(
            "project.pinterest.api_client.requests.post", return_value=refresh_resp
        ):
            tok = get_valid_access_token(cfg, app_secret_key=app.config["SECRET_KEY"])
        assert tok == "fresh_access_token"

        # Liste des tableaux
        boards_resp = MagicMock()
        boards_resp.status_code = 200
        boards_resp.json.return_value = {
            "items": [
                {"id": "b_fr", "name": "Bibliothèque de classe", "privacy": "PUBLIC"}
            ]
        }
        with patch(
            "project.pinterest.api_client.requests.get", return_value=boards_resp
        ):
            boards = list_boards(cfg, app_secret_key=app.config["SECRET_KEY"])
        assert len(boards) == 1
        assert boards[0]["id"] == "b_fr"

        # Création d'épingle via image_base64
        img_file = tmp_path / "pin.png"
        img_file.write_bytes(_make_sample_png_bytes())
        pin_resp = MagicMock()
        pin_resp.status_code = 201
        pin_resp.json.return_value = {"id": "99887766"}
        with patch(
            "project.pinterest.api_client.requests.post", return_value=pin_resp
        ) as m_post:
            created = create_pin(
                cfg,
                board_id="b_fr",
                title="Test Pin",
                description="Description test",
                link="https://livresenclasse.com/fr/",
                image_path=img_file,
                alt_text="Alt test",
                app_secret_key=app.config["SECRET_KEY"],
            )
        assert created["id"] == "99887766"
        sent_json = m_post.call_args.kwargs["json"]
        assert sent_json["media_source"]["source_type"] == "image_base64"
        assert sent_json["board_id"] == "b_fr"


# ---------------------------------------------------------------------------
# 6. Workflow complet & Scheduler (Garde-fou validation humaine)
# ---------------------------------------------------------------------------
def test_scheduler_generates_48h_before_and_never_publishes_unapproved_drafts(
    app, monkeypatch
):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")

    with app.app_context():
        cfg = get_or_create_config()
        cfg.board_id_fr = "board_fr"
        cfg.board_id_en = "board_en"
        cfg.board_id_de = "board_de"
        store_oauth_tokens(
            cfg,
            {
                "access_token": "live_tok",
                "refresh_token": "ref_tok",
                "expires_in": 36000,
            },
            app_secret_key=app.config["SECRET_KEY"],
        )
        db.session.commit()

    # Lundi 14 déc 2026 à 18h UTC -> Mercredi 16 déc 16h UTC est dans 46h (< 48h)
    monday_evening = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)

    with (
        patch(
            "project.pinterest.workflow.generate_multilingual_pin_copy",
            return_value=SAMPLE_GEMINI_RESPONSE,
        ),
        patch("project.pinterest.workflow.notify_pinterest_drafts_ready"),
    ):
        res1 = run_pinterest_automation_tick(app, now=monday_evening)
        # Un deuxième tick ne doit pas créer de doublon
        res2 = run_pinterest_automation_tick(
            app, now=monday_evening + timedelta(hours=1)
        )

    assert res1["generated_batch_id"] is not None
    assert res2["generated_batch_id"] is None

    with app.app_context():
        batch = db.session.get(PinterestBatch, res1["generated_batch_id"])
        assert batch is not None
        assert batch.status == "draft"
        assert len(batch.pins) == 3
        assert {p.lang for p in batch.pins} == {"fr", "en", "de"}
        # L'alternance a bien basculé le prochain mode vers ai_hybrid
        cfg = get_or_create_config()
        assert cfg.next_visual_mode == "ai_hybrid"

    # Mercredi 16 déc à 16h05 UTC : le lot est encore en DRAFT -> NE DOIT PAS ÊTRE PUBLIÉ
    wednesday_due = datetime(2026, 12, 16, 16, 5, tzinfo=UTC)
    with patch("project.pinterest.workflow.create_pin") as m_create:
        res_draft = run_pinterest_automation_tick(app, now=wednesday_due)
    assert res_draft["published_pins"] == 0
    assert not m_create.called

    # Validation humaine : on approuve le lot
    with app.app_context():
        batch = db.session.get(PinterestBatch, res1["generated_batch_id"])
        for p in batch.pins:
            p.status = "approved"
        batch.sync_status()
        db.session.commit()

    # Maintenant le scheduler publie automatiquement les 3 épingles approuvées !
    with (
        patch(
            "project.pinterest.workflow.create_pin", return_value={"id": "pin_42"}
        ) as m_create,
        patch("project.pinterest.workflow.notify_pinterest_published") as m_notify,
    ):
        res_pub = run_pinterest_automation_tick(app, now=wednesday_due)

    assert res_pub["published_pins"] == 3
    assert res_pub["failed_pins"] == 0
    assert m_create.call_count == 3
    assert m_notify.called

    with app.app_context():
        batch = db.session.get(PinterestBatch, res1["generated_batch_id"])
        assert batch.status == "published"
        assert all(
            p.status == "published" and p.pinterest_pin_id == "pin_42"
            for p in batch.pins
        )


def test_ai_hybrid_fallback_to_template_when_imagen_fails(app):
    from project.pinterest.gemini_client import GeminiError

    with app.app_context():
        with (
            patch(
                "project.pinterest.workflow.generate_multilingual_pin_copy",
                return_value=SAMPLE_GEMINI_RESPONSE,
            ),
            patch(
                "project.pinterest.workflow.generate_background_image",
                side_effect=GeminiError("Quota Imagen dépassé"),
            ),
        ):
            batch = create_batch_with_ai(
                instance_path=app.instance_path,
                visual_mode="ai_hybrid",
                notify_discord=False,
            )
        # Doit basculer gracieusement sur la banque de fonds studio sans planter
        assert batch.visual_mode == "ai_hybrid"
        assert len(batch.pins) == 3
        for pin in batch.pins:
            assert pin.bg_image_filename is not None
            assert (get_media_dir(app.instance_path) / pin.image_filename).exists()


# ---------------------------------------------------------------------------
# 7. Routes Admin (/admin/pinterest*)
# ---------------------------------------------------------------------------
def test_admin_pinterest_full_ui_workflow(app, client, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key")

    # 1. Page principale accessible
    r = client.get("/admin/pinterest")
    assert r.status_code == 200
    assert "Automatisation Pinterest" in r.get_data(as_text=True)

    # 2. Enregistrement configuration
    r_cfg = client.post(
        "/admin/pinterest/config",
        data={
            "use_sandbox": "1",
            "auto_generate_enabled": "1",
            "auto_publish_enabled": "1",
            "board_id_fr": "brd_fr_1",
            "board_id_en": "brd_en_1",
            "board_id_de": "brd_de_1",
            "publish_hour_utc": "17",
            "lead_time_hours": "48",
            "next_visual_mode": "ai_hybrid",
        },
        follow_redirects=True,
    )
    assert r_cfg.status_code == 200
    with app.app_context():
        cfg = get_or_create_config()
        assert cfg.board_id_fr == "brd_fr_1"
        assert cfg.publish_hour_utc == 17
        assert cfg.next_visual_mode == "ai_hybrid"

    # 3. Génération manuelle d'un lot IA depuis l'admin
    with (
        patch(
            "project.pinterest.workflow.generate_multilingual_pin_copy",
            return_value=SAMPLE_GEMINI_RESPONSE,
        ),
        patch(
            "project.pinterest.workflow.generate_background_image",
            return_value=_make_sample_png_bytes(),
        ),
    ):
        r_gen = client.post(
            "/admin/pinterest/generate",
            data={
                "topic": "Passeport de lecture gratuit",
                "target_path": "/ressources/passeport-de-lecture-a-imprimer",
                "visual_mode": "ai_hybrid",
                "template_style": "ai_split",
            },
            follow_redirects=True,
        )
    assert r_gen.status_code == 200

    with app.app_context():
        batch = PinterestBatch.query.first()
        assert batch is not None
        assert batch.visual_mode == "ai_hybrid"
        batch_id = batch.id
        fr_pin = next(p for p in batch.pins if p.lang == "fr")
        fr_pin_id = fr_pin.id
        fr_img = fr_pin.image_filename

    # 4. Vérifier que le visuel est servi proprement
    r_media = client.get(f"/admin/pinterest/media/{fr_img}")
    assert r_media.status_code == 200
    assert r_media.mimetype == "image/png"

    # 5. Édition humaine d'une épingle FR
    r_upd = client.post(
        f"/admin/pinterest/pin/{fr_pin_id}/update",
        data={
            "title": "Titre corrigé par l'humain",
            "description": "Description améliorée pour les enseignants de primaire.",
            "destination_url": "https://livresenclasse.com/fr/ressources/passeport-de-lecture-a-imprimer",
            "overlay_badge": "NOUVEAU",
            "overlay_headline": "Mon passeport corrigé",
            "overlay_subheadline": "Sous-titre corrigé",
            "overlay_bullets": "Point 1\nPoint 2\nPoint 3",
            "status": "approved",
        },
        follow_redirects=True,
    )
    assert r_upd.status_code == 200
    with app.app_context():
        p = db.session.get(PinterestPin, fr_pin_id)
        assert p.title == "Titre corrigé par l'humain"
        assert p.status == "approved"

    # 6. Upload d'une image personnalisée
    r_up = client.post(
        f"/admin/pinterest/pin/{fr_pin_id}/upload-image",
        data={
            "custom_image": (
                io.BytesIO(_make_sample_png_bytes((20, 40, 80))),
                "mon_visuel.png",
            )
        },
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert r_up.status_code == 200
    with app.app_context():
        p = db.session.get(PinterestPin, fr_pin_id)
        assert p.image_filename.startswith("custom_fr_")

    # 7. Approbation de tout le lot
    r_app = client.post(
        f"/admin/pinterest/batch/{batch_id}/approve", follow_redirects=True
    )
    assert r_app.status_code == 200
    with app.app_context():
        batch = db.session.get(PinterestBatch, batch_id)
        assert batch.status == "approved"

    # 8. OAuth callback refuse un state invalide (CSRF)
    r_bad_oauth = client.get(
        "/admin/pinterest/oauth/callback?code=abc&state=invalid_state",
        follow_redirects=True,
    )
    assert r_bad_oauth.status_code == 200
    assert "state invalide" in r_bad_oauth.get_data(as_text=True)

    # 9. Suppression du lot + nettoyage des fichiers
    r_del = client.post(
        f"/admin/pinterest/batch/{batch_id}/delete", follow_redirects=True
    )
    assert r_del.status_code == 200
    with app.app_context():
        assert db.session.get(PinterestBatch, batch_id) is None


# ---------------------------------------------------------------------------
# 8. Flux RSS natifs Pinterest (FR / EN / DE) & média public signé HMAC
# ---------------------------------------------------------------------------
def test_pinterest_rss_feeds_privacy_xml_and_signed_media(app, client):
    import xml.etree.ElementTree as ET

    from project.pinterest.rss import compute_media_token

    past_dt = datetime.now(UTC) - timedelta(hours=2)
    future_dt = datetime.now(UTC) + timedelta(days=3)

    with (
        app.app_context(),
        patch(
            "project.pinterest.workflow.generate_multilingual_pin_copy",
            return_value=SAMPLE_GEMINI_RESPONSE,
        ),
    ):
        # Lot 1 : échu mais encore en DRAFT -> ne doit PAS apparaître dans le RSS
        draft_batch = create_batch_with_ai(
            instance_path=app.instance_path,
            visual_mode="template",
            scheduled_for=past_dt,
            notify_discord=False,
        )
        # Lot 2 : approuvé mais FUTUR -> ne doit PAS apparaître dans le RSS
        future_batch = create_batch_with_ai(
            instance_path=app.instance_path,
            visual_mode="template",
            scheduled_for=future_dt,
            notify_discord=False,
        )
        for p in future_batch.pins:
            p.status = "approved"
        future_batch.sync_status()

        # Lot 3 : approuvé ET échu -> DOIT apparaître dans fr.xml, en.xml, de.xml
        live_batch = create_batch_with_ai(
            instance_path=app.instance_path,
            visual_mode="template",
            scheduled_for=past_dt,
            notify_discord=False,
        )
        for p in live_batch.pins:
            p.status = "approved"
        live_batch.sync_status()
        db.session.commit()

        draft_fr = next(p for p in draft_batch.pins if p.lang == "fr")
        future_fr = next(p for p in future_batch.pins if p.lang == "fr")
        live_pins = {p.lang: (p.id, p.image_filename, p.title) for p in live_batch.pins}
        draft_fr_info = (draft_fr.id, draft_fr.image_filename)
        future_fr_info = (future_fr.id, future_fr.image_filename)

    # Langue non supportée -> 404
    assert client.get("/pinterest/feed/es.xml").status_code == 404

    # Vérifier chaque flux FR / EN / DE
    for lang in ("fr", "en", "de"):
        resp = client.get(f"/pinterest/feed/{lang}.xml")
        assert resp.status_code == 200
        assert "application/rss+xml" in resp.content_type

        root = ET.fromstring(resp.data)
        items = root.findall("./channel/item")
        # Un seul item (uniquement le lot approuvé + échu, ni draft ni futur)
        assert len(items) == 1
        item = items[0]
        pin_id, _img_name, expected_title = live_pins[lang]
        assert item.findtext("title") == expected_title
        assert item.findtext("guid") == f"livresenclasse-pin-{pin_id}"
        assert f"/{lang}/" in (item.findtext("link") or "")

        # Vérifie qu'il n'y a PAS de doublon <enclosure> + <media:content> (source de doublons Pinterest)
        assert item.find("enclosure") is None
        media_el = item.find("{http://search.yahoo.com/mrss/}content")
        assert media_el is not None
        assert media_el.attrib["type"] == "image/png"
        media_url = media_el.attrib["url"]
        assert f"/pinterest/media/{pin_id}/" in media_url

        # Vérifie que lastBuildDate et ETag restent strictement stables entre deux crawls
        etag = resp.headers.get("ETag")
        assert etag
        resp_cached = client.get(
            f"/pinterest/feed/{lang}.xml", headers={"If-None-Match": etag}
        )
        assert resp_cached.status_code == 304

        # Le média public signé retourne bien le PNG
        path_only = media_url[media_url.index("/pinterest/media/") :]
        r_img = client.get(path_only)
        assert r_img.status_code == 200
        assert r_img.mimetype == "image/png"

        # Un token falsifié est refusé (404)
        assert (
            client.get(
                f"/pinterest/media/{pin_id}/deadbeef0000000000000000.png"
            ).status_code
            == 404
        )

    # Même avec un token valide, un brouillon ou un lot futur n'est JAMAIS servi publiquement
    secret = app.config["SECRET_KEY"]
    draft_tok = compute_media_token(
        draft_fr_info[0], draft_fr_info[1], secret_key=secret
    )
    future_tok = compute_media_token(
        future_fr_info[0], future_fr_info[1], secret_key=secret
    )
    assert (
        client.get(f"/pinterest/media/{draft_fr_info[0]}/{draft_tok}.png").status_code
        == 404
    )
    assert (
        client.get(f"/pinterest/media/{future_fr_info[0]}/{future_tok}.png").status_code
        == 404
    )


def test_pinterest_rss_exempt_from_language_redirect(tmp_path):
    app_redir = create_app(
        {
            "TESTING": True,
            "TEST_REDIRECTS": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
        }
    )
    app_redir.instance_path = str(tmp_path / "instance_redir")
    Path(app_redir.instance_path).mkdir(parents=True, exist_ok=True)
    with app_redir.app_context():
        db.create_all()

    c = app_redir.test_client()
    r = c.get("/pinterest/feed/fr.xml", follow_redirects=False)
    assert r.status_code == 200
    assert "application/rss+xml" in r.content_type


# ---------------------------------------------------------------------------
# 9. Résilience Gemini (fallback complet, thinkingConfig, backoff, anti-spam)
# ---------------------------------------------------------------------------
def test_gemini_fallback_reports_all_models_and_classifies_transient():
    import requests as req

    from project.pinterest.gemini_client import (
        FALLBACK_TEXT_MODELS,
        GeminiError,
        _post_text_generate_content,
    )

    resp_404 = MagicMock(status_code=404, text='{"error":{"message":"not found"}}')
    resp_503 = MagicMock(status_code=503, text='{"error":{"message":"high demand"}}')

    def fake_post(url, **kwargs):
        if "gemini-3.5-flash-lite" in url:
            return resp_404
        if "gemini-3.1-flash-lite" in url:
            return resp_503
        raise req.ReadTimeout("Read timed out. (read timeout=90)")

    with (
        patch("project.pinterest.gemini_client.requests.post", side_effect=fake_post),
        patch("project.pinterest.gemini_client.time.sleep"),
        pytest.raises(GeminiError) as exc_info,
    ):
        _post_text_generate_content(
            payload={"contents": [], "generationConfig": {}},
            primary_model="gemini-3.5-flash-lite",
            api_key="fake-key",
            timeout=90,
            retry_backoff_seconds=0.1,
        )

    err = exc_info.value
    assert err.is_transient is True
    for model_name in FALLBACK_TEXT_MODELS:
        assert model_name in str(err)
    assert "HTTP 404" in str(err)
    assert "HTTP 503" in str(err)
    assert "Read timed out" in str(err)


def test_gemini_thinking_config_per_generation_and_400_fallback():
    from project.pinterest.gemini_client import (
        _build_payload_for_model,
        _post_text_generate_content,
    )

    p3, inj3 = _build_payload_for_model(
        {"contents": [], "generationConfig": {"temperature": 0.7}},
        "gemini-3.5-flash-lite",
    )
    assert inj3 is True
    assert p3["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}

    p25, inj25 = _build_payload_for_model(
        {"contents": [], "generationConfig": {"temperature": 0.7}},
        "gemini-2.5-flash-lite",
    )
    assert inj25 is True
    assert p25["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}

    platest, inj_latest = _build_payload_for_model(
        {"contents": [], "generationConfig": {"temperature": 0.7}},
        "gemini-flash-latest",
    )
    assert inj_latest is False
    assert "thinkingConfig" not in platest["generationConfig"]

    # Si un modèle rejette thinkingConfig en HTTP 400, nouvelle tentative immédiate sans thinkingConfig
    resp_400 = MagicMock(
        status_code=400, text='{"error":"Unknown field thinkingConfig"}'
    )
    resp_200 = MagicMock(status_code=200)
    resp_200.json.return_value = {"candidates": []}

    seen_payloads = []

    def fake_post(url, **kwargs):
        seen_payloads.append(kwargs["json"])
        return resp_400 if len(seen_payloads) == 1 else resp_200

    with patch("project.pinterest.gemini_client.requests.post", side_effect=fake_post):
        out = _post_text_generate_content(
            payload={"contents": [], "generationConfig": {}},
            primary_model="gemini-3.5-flash-lite",
            api_key="fake-key",
        )

    assert out == {"candidates": []}
    assert len(seen_payloads) == 2
    assert "thinkingConfig" in seen_payloads[0]["generationConfig"]
    assert "thinkingConfig" not in seen_payloads[1]["generationConfig"]


def test_gemini_second_pass_recovers_after_transient_503():
    from project.pinterest.gemini_client import (
        FALLBACK_TEXT_MODELS,
        _post_text_generate_content,
    )

    resp_503 = MagicMock(status_code=503, text="overloaded")
    resp_200 = MagicMock(status_code=200)
    resp_200.json.return_value = {"candidates": [{"ok": True}]}

    calls = 0

    def fake_post(url, **kwargs):
        nonlocal calls
        calls += 1
        # Passe 1 complète en 503, puis Passe 2 réussit sur le 1er appel retry
        if calls <= len(FALLBACK_TEXT_MODELS):
            return resp_503
        return resp_200

    with (
        patch("project.pinterest.gemini_client.requests.post", side_effect=fake_post),
        patch("project.pinterest.gemini_client.time.sleep") as m_sleep,
    ):
        res = _post_text_generate_content(
            payload={"contents": [], "generationConfig": {}},
            primary_model="gemini-3.5-flash-lite",
            api_key="fake-key",
            retry_backoff_seconds=2.0,
        )

    assert res == {"candidates": [{"ok": True}]}
    assert calls == len(FALLBACK_TEXT_MODELS) + 1
    assert any(c.args == (2.0,) for c in m_sleep.call_args_list)


def test_gemini_list_available_models():
    from project.pinterest.gemini_client import list_available_models

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "models": [
            {
                "name": "models/gemini-3.5-flash-lite",
                "displayName": "Gemini 3.5 Flash-Lite",
                "supportedGenerationMethods": ["generateContent"],
            },
            {
                "name": "models/text-embedding-004",
                "displayName": "Embedding",
                "supportedGenerationMethods": ["embedContent"],
            },
        ]
    }
    with patch("project.pinterest.gemini_client.requests.get", return_value=mock_resp):
        models = list_available_models(api_key="fake-key")

    assert len(models) == 1
    assert models[0]["id"] == "gemini-3.5-flash-lite"


def test_scheduler_throttles_transient_gemini_error_alerts(app, monkeypatch, caplog):
    import logging

    from project.pinterest.gemini_client import GeminiError

    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")
    monday_evening = datetime(2026, 12, 14, 18, 0, tzinfo=UTC)

    # 3 premiers échecs transitoires -> WARNING uniquement (pas de spam mail ERROR)
    with (
        caplog.at_level(logging.WARNING, logger="project.pinterest.workflow"),
        patch(
            "project.pinterest.workflow.create_batch_with_ai",
            side_effect=GeminiError("HTTP 503 overload", is_transient=True),
        ),
    ):
        for _ in range(3):
            run_pinterest_automation_tick(app, now=monday_evening)
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 3

        # 4e échec consécutif -> escalade en ERROR
        run_pinterest_automation_tick(app, now=monday_evening)
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
        assert len(errors) == 1
        assert "4 tentatives consécutives" in errors[0].message

    # Une erreur non transitoire (ex: clé invalide) alerte immédiatement en ERROR
    caplog.clear()
    with (
        caplog.at_level(logging.WARNING, logger="project.pinterest.workflow"),
        patch(
            "project.pinterest.workflow.create_batch_with_ai",
            side_effect=GeminiError("HTTP 403 API key invalid", is_transient=False),
        ),
    ):
        run_pinterest_automation_tick(app, now=monday_evening)
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1
