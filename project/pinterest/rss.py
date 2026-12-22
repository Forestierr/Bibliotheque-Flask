"""
Flux RSS 2.0 + Media RSS natifs pour la publication automatique Pinterest (FR / EN / DE)
sans dépendre de la validation API v5 (Trial / Standard Access).

Endpoints publics (exemptés de redirection de langue dans `project/__init__.py`) :
- GET /pinterest/feed/fr.xml
- GET /pinterest/feed/en.xml
- GET /pinterest/feed/de.xml
- GET /pinterest/media/<pin_id>/<token>.png  (réservé uniquement aux épingles approuvées & échues)
"""

from __future__ import annotations

import hashlib
import hmac
import os
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import format_datetime
from pathlib import Path

from flask import Blueprint, Response, abort, current_app, request, send_from_directory

from .. import db
from ..models import PinterestBatch, PinterestPin
from .catalog import BASE_SITE_URL, SUPPORTED_LANGS
from .visual_generator import PIN_HEIGHT, PIN_WIDTH, get_media_dir

pinterest_public = Blueprint("pinterest_public", __name__)

RSS_CHANNEL_META = {
    "fr": {
        "title": "Livres en Classe — Bibliothèque de classe & Ressources (FR)",
        "description": "Idées, conseils et ressources imprimables gratuites pour animer votre bibliothèque de classe en primaire et maternelle.",
        "language": "fr-fr",
    },
    "en": {
        "title": "Livres en Classe — Classroom Library & Printables (EN)",
        "description": "Free classroom library tools, reading passports, bookmarks and tips for elementary K-5 teachers.",
        "language": "en-us",
    },
    "de": {
        "title": "Livres en Classe — Klassenbibliothek & Druckvorlagen (DE)",
        "description": "Kostenlose Tools, Lesepässe, Urkunden und Tipps für Ihre Klassenbibliothek in der Grundschule.",
        "language": "de-de",
    },
}


def compute_media_token(
    pin_id: int, image_filename: str, secret_key: str | None = None
) -> str:
    """Signature HMAC déterministe et non devinable pour servir un visuel publié via RSS."""
    key = (secret_key or os.getenv("SECRET_KEY") or "dev-secret-key").encode("utf-8")
    msg = f"pinterest-rss-media-v1:{pin_id}:{os.path.basename(image_filename)}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()[:24]


def _resolve_public_base_url() -> str:
    configured = (os.getenv("PUBLIC_BASE_URL") or "").strip().rstrip("/")
    if configured:
        return configured
    if os.getenv("FLASK_ENV") == "production":
        return BASE_SITE_URL
    if request and request.url_root:
        return request.url_root.rstrip("/")
    return BASE_SITE_URL


def _as_naive_utc(dt: datetime | None = None) -> datetime:
    current = dt or datetime.now(UTC)
    if current.tzinfo is not None:
        return current.astimezone(UTC).replace(tzinfo=None)
    return current


def is_pin_live_in_rss(pin: PinterestPin, now_utc: datetime | None = None) -> bool:
    """Vérifie strictement si une épingle a le droit d'être exposée dans le flux RSS public."""
    if not pin or not pin.batch:
        return False
    if pin.status not in ("approved", "published"):
        return False
    if not pin.image_filename:
        return False
    if not pin.batch.scheduled_for:
        return False
    now_naive = _as_naive_utc(now_utc)
    sched_naive = _as_naive_utc(pin.batch.scheduled_for)
    return sched_naive <= now_naive


def get_due_rss_pins(
    lang: str,
    now_utc: datetime | None = None,
    limit: int = 50,
) -> list[PinterestPin]:
    """Retourne les épingles approuvées/publiées et arrivées à échéance pour une langue."""
    if lang not in SUPPORTED_LANGS:
        return []
    now_naive = _as_naive_utc(now_utc)
    return (
        PinterestPin.query.join(
            PinterestBatch, PinterestPin.batch_id == PinterestBatch.id
        )
        .filter(
            PinterestPin.lang == lang,
            PinterestPin.status.in_(("approved", "published")),
            PinterestPin.image_filename.isnot(None),
            PinterestBatch.scheduled_for <= now_naive,
        )
        .order_by(PinterestBatch.scheduled_for.desc(), PinterestPin.id.desc())
        .limit(limit)
        .all()
    )


def build_rss_xml(
    lang: str,
    *,
    instance_path: str | Path,
    base_url: str,
    secret_key: str | None = None,
    now_utc: datetime | None = None,
) -> bytes:
    """Construit un flux RSS 2.0 + Media RSS conforme à l'auto-publication Pinterest."""
    meta = RSS_CHANNEL_META[lang]
    pins = get_due_rss_pins(lang, now_utc=now_utc)
    media_dir = get_media_dir(instance_path)

    atom_ns = "http://www.w3.org/2005/Atom"
    media_ns = "http://search.yahoo.com/mrss/"
    ET.register_namespace("atom", atom_ns)
    ET.register_namespace("media", media_ns)

    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")

    ET.SubElement(channel, "title").text = meta["title"]
    ET.SubElement(channel, "link").text = f"{BASE_SITE_URL}/{lang}/"
    ET.SubElement(channel, "description").text = meta["description"]
    ET.SubElement(channel, "language").text = meta["language"]

    feed_url = f"{base_url}/pinterest/feed/{lang}.xml"
    ET.SubElement(
        channel,
        f"{{{atom_ns}}}link",
        {"href": feed_url, "rel": "self", "type": "application/rss+xml"},
    )

    # Collecter les épingles ayant effectivement leur fichier image présent
    valid_pins: list[tuple[PinterestPin, str]] = []
    for pin in pins:
        clean_img = os.path.basename(pin.image_filename or "")
        img_path = media_dir / clean_img
        if clean_img and img_path.exists():
            valid_pins.append((pin, clean_img))

    # lastBuildDate strictement statique (date du dernier item publié) afin que
    # Pinterest ne croie pas que le flux a changé à chaque crawl !
    if valid_pins:
        latest_dt = valid_pins[0][0].batch.scheduled_for
        if latest_dt.tzinfo is None:
            latest_dt = latest_dt.replace(tzinfo=UTC)
    else:
        latest_dt = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(latest_dt)

    for pin, clean_img in valid_pins:
        token = compute_media_token(pin.id, clean_img, secret_key=secret_key)
        image_url = f"{base_url}/pinterest/media/{pin.id}/{token}.png"

        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = pin.title
        ET.SubElement(item, "link").text = pin.destination_url
        ET.SubElement(
            item, "guid", {"isPermaLink": "false"}
        ).text = f"livresenclasse-pin-{pin.id}"

        pub_dt = pin.batch.scheduled_for
        if pub_dt.tzinfo is None:
            pub_dt = pub_dt.replace(tzinfo=UTC)
        ET.SubElement(item, "pubDate").text = format_datetime(pub_dt)
        ET.SubElement(item, "description").text = pin.description

        # Une SEULE balise média par item (<media:content>) : déclarer à la fois
        # <enclosure> ET <media:content> peut amener Pinterest à créer 2 épingles
        # pour le même article.
        ET.SubElement(
            item,
            f"{{{media_ns}}}content",
            {
                "url": image_url,
                "medium": "image",
                "type": "image/png",
                "width": str(PIN_WIDTH),
                "height": str(PIN_HEIGHT),
            },
        )
        ET.SubElement(item, f"{{{media_ns}}}description").text = (
            pin.alt_text or pin.title
        )

    xml_body = ET.tostring(rss, encoding="utf-8", xml_declaration=True)
    return xml_body


@pinterest_public.route("/pinterest/feed/<lang>.xml", methods=["GET", "HEAD"])
def pinterest_rss_feed(lang: str):
    """Flux RSS public dédié à un tableau Pinterest (fr, en ou de)."""
    clean_lang = (lang or "").strip().lower()
    if clean_lang not in SUPPORTED_LANGS:
        abort(404)

    xml_bytes = build_rss_xml(
        clean_lang,
        instance_path=current_app.instance_path,
        base_url=_resolve_public_base_url(),
        secret_key=current_app.config.get("SECRET_KEY"),
    )
    etag = hashlib.sha256(xml_bytes).hexdigest()[:24]
    resp = Response(xml_bytes, mimetype="application/rss+xml; charset=utf-8")
    resp.headers["Cache-Control"] = "public, max-age=300"
    resp.set_etag(etag)
    return resp.make_conditional(request)


@pinterest_public.route(
    "/pinterest/media/<int:pin_id>/<token>.png", methods=["GET", "HEAD"]
)
def pinterest_public_media(pin_id: int, token: str):
    """Sert publiquement l'image PNG d'une épingle approuvée et arrivée à échéance (signée HMAC)."""
    pin = db.session.get(PinterestPin, pin_id)
    if not pin or not is_pin_live_in_rss(pin):
        abort(404)

    clean_name = os.path.basename(pin.image_filename or "")
    expected = compute_media_token(
        pin.id, clean_name, secret_key=current_app.config.get("SECRET_KEY")
    )
    if not token or not hmac.compare_digest(token, expected):
        abort(404)

    media_dir = get_media_dir(current_app.instance_path)
    if not (media_dir / clean_name).exists():
        abort(404)

    resp = send_from_directory(str(media_dir), clean_name, mimetype="image/png")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp
