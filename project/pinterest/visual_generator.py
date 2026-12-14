"""
Générateur de visuels Pinterest haute résolution (1000 x 1500 px, ratio 2:3)
de qualité éditoriale « Designer / Magazine » pour Livres en Classe (FR / EN / DE).

5 mises en page distinctes combinant typographie Serif (Caladea) + Sans-Serif (Carlito),
autocollants inclinés, mockups réalistes (feuille imprimable, desktop + smartphone),
et banque de scènes illustrées/photo chaleureuses (0 € ou fond Gemini Image) :

Mode `template` :
1. `editorial_card` : Bureau en bois lumineux + carte titre flottante + aperçu fiche inclinée + bandeau CTA
2. `app_mockup`     : En-tête color-block + écran desktop + smartphone flottant superposé (vraies captures)
3. `checklist`      : Scène livres ouverts + fiche papeterie avec washi-tape, tampon gratuit et 3 cartes pastel

Mode `ai_hybrid` (fond Gemini Image OU pack studio `project/static/image/pinterest_bgs/`) :
4. `ai_editorial`   : Illustration plein cadre + carte magazine flottante haute lisibilité + autocollant incliné
5. `ai_split`       : Bandeau titre magazine (haut) + scène bibliothèque/classe plein cadre (bas) + badge central
"""

from __future__ import annotations

import hashlib
import logging
import os
import random
import uuid
from collections.abc import Iterable
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

logger = logging.getLogger(__name__)

PIN_WIDTH = 1000
PIN_HEIGHT = 1500

TEMPLATE_STYLES = ("editorial_card", "app_mockup", "checklist")
AI_HYBRID_STYLES = ("ai_editorial", "ai_split")
ALL_STYLES = TEMPLATE_STYLES + AI_HYBRID_STYLES

PROJECT_DIR = Path(__file__).resolve().parent.parent
FONTS_DIR = PROJECT_DIR / "static" / "fonts"
SCREENSHOTS_DIR = PROJECT_DIR / "static" / "image" / "store" / "play_store"
TRANSPARENT_PHONES_DIR = PROJECT_DIR / "static" / "image" / "screenshots"
CURATED_BGS_DIR = PROJECT_DIR / "static" / "image" / "pinterest_bgs"
LOGO_PATH = PROJECT_DIR / "static" / "image" / "icons" / "logo-w-512x512.png"

CURATED_BG_FILES = (
    "bg_reading_corner.jpg",
    "bg_wooden_desk.jpg",
    "bg_books_flatlay.jpg",
    "bg_library_shelves.jpg",
)

# Palettes riches, contrastées et chaleureuses adaptées par langue
PALETTES = {
    "fr": {
        "primary": (15, 39, 71),  # Bleu marine profond
        "accent": (14, 165, 198),  # Turquoise lumineux (façon référence Passeport)
        "accent_alt": (245, 158, 11),  # Ambre chaud
        "accent_soft": (224, 242, 254),
        "paper": (253, 250, 245),
        "ink": (15, 23, 42),
        "muted": (71, 85, 105),
        "sticker_top": "GRATUIT",
        "sticker_sub": "À IMPRIMER",
        "level_tag": "CYCLE 2 & 3 · PRIMAIRE",
        "footer_text": "livresenclasse.com  |  Gratuit pour les enseignants",
    },
    "en": {
        "primary": (17, 54, 43),  # Vert forêt profond
        "accent": (16, 152, 104),  # Émeraude vif
        "accent_alt": (245, 158, 11),  # Ambre
        "accent_soft": (209, 250, 229),
        "paper": (253, 251, 246),
        "ink": (15, 23, 42),
        "muted": (71, 85, 105),
        "sticker_top": "FREE",
        "sticker_sub": "PRINTABLE",
        "level_tag": "ELEMENTARY · K–5",
        "footer_text": "livresenclasse.com/en  |  Free Classroom Library Tool",
    },
    "de": {
        "primary": (67, 30, 18),  # Terracotta / espresso profond
        "accent": (217, 119, 6),  # Ambre doré soutenu
        "accent_alt": (14, 165, 198),  # Turquoise contraste
        "accent_soft": (254, 243, 199),
        "paper": (254, 251, 245),
        "ink": (28, 25, 23),
        "muted": (87, 83, 78),
        "sticker_top": "KOSTENLOS",
        "sticker_sub": "ZUM DRUCKEN",
        "level_tag": "GRUNDSCHULE · KL. 1–4",
        "footer_text": "livresenclasse.com/de  |  Kostenlos für Lehrkräfte",
    },
}

PASTEL_RIBBONS = (
    ((254, 226, 226), (185, 28, 28)),  # Rose corail doux
    ((209, 250, 229), (4, 120, 87)),  # Menthe douce
    ((254, 243, 199), (180, 83, 9)),  # Jaune beurre chaud
    ((224, 242, 254), (3, 105, 161)),  # Bleu ciel doux
)

DESKTOP_TO_MOBILE = {
    "1_dashboard_desktop.png": "dashboard_phone.webp",
    "2_livres_desktop.png": "livre_phone.webp",
    "3_eleves_desktop.png": "eleve_phone.webp",
}


def get_media_dir(instance_path: str | Path) -> Path:
    media_dir = Path(instance_path) / "pinterest_media"
    media_dir.mkdir(parents=True, exist_ok=True)
    return media_dir


def list_curated_backgrounds() -> list[Path]:
    """Retourne la liste des fonds studio disponibles dans `project/static/image/pinterest_bgs/`."""
    if not CURATED_BGS_DIR.exists():
        return []
    found: list[Path] = []
    for name in CURATED_BG_FILES:
        p = CURATED_BGS_DIR / name
        if p.exists():
            found.append(p)
    for p in sorted(CURATED_BGS_DIR.glob("*.[jp][pn]g")):
        if p not in found:
            found.append(p)
    return found


def pick_curated_background(
    preferred_name: str | None = None,
    seed_text: str | None = None,
    exclude_name: str | None = None,
) -> Path | None:
    """Sélectionne un fond studio pertinent (ou en choisit un nouveau différent de l'actuel)."""
    bgs = list_curated_backgrounds()
    if not bgs:
        return None
    if preferred_name:
        for p in bgs:
            if p.name == preferred_name:
                return p
    pool = [p for p in bgs if p.name != exclude_name] or bgs
    if seed_text:
        idx = int(hashlib.md5(seed_text.encode("utf-8")).hexdigest(), 16) % len(pool)
        return pool[idx]
    return random.choice(pool)


def get_font(
    size: int,
    bold: bool = False,
    italic: bool = False,
    serif: bool = False,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Charge Caladea (Serif éditorial) ou Carlito (Sans-Serif moderne) embarquées dans static/fonts/."""
    candidates: list[Path] = []
    if serif:
        if bold:
            candidates.append(FONTS_DIR / "Caladea-Bold.ttf")
        elif italic:
            candidates.append(FONTS_DIR / "Caladea-Italic.ttf")
        else:
            candidates.append(FONTS_DIR / "Caladea-Regular.ttf")

    if bold:
        candidates.append(FONTS_DIR / "Carlito-Bold.ttf")
    elif italic:
        candidates.append(FONTS_DIR / "Carlito-Italic.ttf")
    else:
        candidates.append(FONTS_DIR / "Carlito-Regular.ttf")

    system_fallbacks = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"
            if serif
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/google-crosextra-caladea-fonts/Caladea-Bold.ttf",
            "/usr/share/fonts/google-carlito-fonts/Carlito-Bold.ttf",
            "C:/Windows/Fonts/georgiab.ttf"
            if serif
            else "C:/Windows/Fonts/segoeuib.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf"
            if serif
            else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/google-crosextra-caladea-fonts/Caladea-Regular.ttf",
            "/usr/share/fonts/google-carlito-fonts/Carlito-Regular.ttf",
            "C:/Windows/Fonts/georgia.ttf" if serif else "C:/Windows/Fonts/segoeui.ttf",
        ]
    )
    candidates.extend(Path(p) for p in system_fallbacks)

    for path in candidates:
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size)
            except (OSError, ValueError):
                continue
    return ImageFont.load_default()


def _text_size(font, text: str) -> tuple[int, int]:
    bbox = font.getbbox(text or " ")
    return int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1])


def _wrap_text(text: str, font, max_width: int, max_lines: int = 3) -> list[str]:
    """Découpe proprement un texte (y compris longs mots allemands) dans une largeur maximale."""
    words = (text or "").split()
    if not words:
        return []

    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        w, _ = _text_size(font, candidate)
        if w <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = word
            if len(lines) >= max_lines - 1:
                break
    if current and len(lines) < max_lines:
        lines.append(current)

    consumed = sum(len(line.split()) for line in lines)
    if consumed < len(words) and lines:
        last = lines[-1]
        while last and _text_size(font, last + "…")[0] > max_width:
            last = last[:-1].rstrip()
        lines[-1] = (last + "…") if last else "…"
    return lines


def _fit_headline_font(
    text: str,
    max_width: int,
    max_lines: int = 3,
    start_size: int = 76,
    min_size: int = 48,
    serif: bool = True,
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, list[str]]:
    """Choisit automatiquement la plus grande taille de titre qui tient sans troncature."""
    clean = (text or "").strip()
    for sz in range(start_size, min_size - 1, -4):
        f = get_font(sz, bold=True, serif=serif)
        lines = _wrap_text(clean, f, max_width, max_lines=max_lines)
        if (
            lines
            and not lines[-1].endswith("…")
            and all(_text_size(f, ln)[0] <= max_width for ln in lines)
        ):
            return f, lines
    f = get_font(min_size, bold=True, serif=serif)
    return f, _wrap_text(clean, f, max_width, max_lines=max_lines)


def _draw_vertical_gradient(
    width: int,
    height: int,
    top_rgb: tuple[int, int, int],
    bottom_rgb: tuple[int, int, int],
) -> Image.Image:
    base = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(base)
    for y in range(height):
        ratio = y / max(1, height - 1)
        r = int(top_rgb[0] + (bottom_rgb[0] - top_rgb[0]) * ratio)
        g = int(top_rgb[1] + (bottom_rgb[1] - top_rgb[1]) * ratio)
        b = int(top_rgb[2] + (bottom_rgb[2] - top_rgb[2]) * ratio)
        draw.line([(0, y), (width, y)], fill=(r, g, b, 255))
    return base


def _draw_shadowed_box(
    img: Image.Image,
    xy: tuple[int, int, int, int],
    radius: int = 28,
    fill: tuple[int, int, int, int] = (255, 255, 255, 255),
    outline: tuple[int, int, int, int] | None = None,
    outline_width: int = 2,
    shadow_alpha: int = 55,
    blur: int = 26,
    offset_y: int = 16,
) -> None:
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    s_draw = ImageDraw.Draw(shadow)
    x0, y0, x1, y1 = xy
    s_draw.rounded_rectangle(
        [x0, y0 + offset_y, x1, y1 + offset_y],
        radius=radius,
        fill=(15, 23, 42, shadow_alpha),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(blur))
    img.alpha_composite(shadow)

    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle(
        xy,
        radius=radius,
        fill=fill,
        outline=outline,
        width=outline_width if outline else 0,
    )


def _draw_centered_lines(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    font,
    start_y: int,
    fill: tuple[int, int, int, int],
    center_x: int = PIN_WIDTH // 2,
    line_gap: int = 12,
) -> int:
    y = start_y
    for line in lines:
        tw, th = _text_size(font, line)
        draw.text((center_x - tw // 2, y), line, fill=fill, font=font)
        y += th + line_gap
    return y


def _paste_tilted_sticker(
    img: Image.Image,
    top_text: str,
    bottom_text: str,
    pos: tuple[int, int],
    bg_rgb: tuple[int, int, int],
    angle: float = -7.0,
    highlight_rgb: tuple[int, int, int] = (254, 240, 138),
) -> None:
    """Colle un autocollant rectangulaire arrondi incliné façon référence Passeport Pinterest."""
    sw, sh = 278, 128
    sticker = Image.new("RGBA", (sw + 40, sh + 40), (0, 0, 0, 0))
    # Ombre
    sh_img = Image.new("RGBA", sticker.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh_img).rounded_rectangle(
        [20, 26, 20 + sw, 26 + sh], radius=28, fill=(15, 23, 42, 70)
    )
    sh_img = sh_img.filter(ImageFilter.GaussianBlur(10))
    sticker.alpha_composite(sh_img)

    d = ImageDraw.Draw(sticker)
    d.rounded_rectangle(
        [20, 18, 20 + sw, 18 + sh],
        radius=28,
        fill=(*bg_rgb, 255),
        outline=(255, 255, 255, 220),
        width=4,
    )
    f_top = get_font(34, bold=True)
    f_sub = get_font(23, bold=True)
    t1 = top_text.upper().strip()[:14]
    t2 = bottom_text.upper().strip()[:16]
    w1, h1 = _text_size(f_top, t1)
    w2, h2 = _text_size(f_sub, t2)
    cx = 20 + sw // 2
    gap = 10
    total_h = h1 + gap + h2
    start_y = 18 + (sh - total_h) // 2 - 2
    d.text((cx - w1 // 2, start_y), t1, fill=(*highlight_rgb, 255), font=f_top)
    d.text(
        (cx - w2 // 2, start_y + h1 + gap), t2, fill=(255, 255, 255, 255), font=f_sub
    )

    rotated = sticker.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    img.alpha_composite(rotated, pos)


def _paste_circular_seal(
    img: Image.Image,
    line1: str,
    line2: str,
    center: tuple[int, int],
    bg_rgb: tuple[int, int, int],
    radius: int = 86,
    angle: float = 9.0,
) -> None:
    """Colle un tampon/badge rond incliné (ex: '100% GRATUIT') très visible sur Pinterest."""
    size = radius * 2 + 40
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    cx = cy = size // 2

    sh = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(sh).ellipse(
        [cx - radius, cy - radius + 8, cx + radius, cy + radius + 8],
        fill=(15, 23, 42, 75),
    )
    sh = sh.filter(ImageFilter.GaussianBlur(10))
    canvas.alpha_composite(sh)

    d = ImageDraw.Draw(canvas)
    d.ellipse(
        [cx - radius, cy - radius, cx + radius, cy + radius],
        fill=(*bg_rgb, 255),
        outline=(255, 255, 255, 240),
        width=5,
    )
    d.ellipse(
        [cx - radius + 12, cy - radius + 12, cx + radius - 12, cy + radius - 12],
        outline=(255, 255, 255, 160),
        width=2,
    )

    t1 = line1.upper().strip()[:12]
    t2 = line2.upper().strip()[:14]
    max_inner_w = int(radius * 1.56)

    def _fit_seal_font(txt: str, start_sz: int, min_sz: int):
        for sz in range(start_sz, min_sz - 1, -2):
            f = get_font(sz, bold=True)
            if _text_size(f, txt)[0] <= max_inner_w:
                return f
        return get_font(min_sz, bold=True)

    f1 = _fit_seal_font(t1, 30, 17)
    f2 = _fit_seal_font(t2, 20, 13)
    w1, h1 = _text_size(f1, t1)
    w2, h2 = _text_size(f2, t2)
    total_h = h1 + 8 + h2
    top_y = cy - total_h // 2 - 2
    d.text((cx - w1 // 2, top_y), t1, fill=(255, 255, 255, 255), font=f1)
    d.text((cx - w2 // 2, top_y + h1 + 8), t2, fill=(254, 243, 199, 255), font=f2)

    rot = canvas.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
    img.alpha_composite(rot, (center[0] - rot.width // 2, center[1] - rot.height // 2))


def _draw_vector_check(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    size: int,
    color: tuple[int, int, int, int],
    width: int = 5,
) -> None:
    """Dessine une coche vectorielle nette (indépendante des glyphes de police)."""
    p1 = (cx - int(size * 0.42), cy + int(size * 0.04))
    p2 = (cx - int(size * 0.10), cy + int(size * 0.36))
    p3 = (cx + int(size * 0.46), cy - int(size * 0.34))
    draw.line([p1, p2, p3], fill=color, width=width, joint="curve")


def _draw_vector_star(
    draw: ImageDraw.ImageDraw,
    cx: int,
    cy: int,
    outer_r: int,
    color: tuple[int, int, int, int],
) -> None:
    """Dessine une étoile vectorielle à 5 branches (indépendante des glyphes de police)."""
    import math

    inner_r = outer_r * 0.44
    pts: list[tuple[float, float]] = []
    for i in range(10):
        angle = math.radians(-90 + i * 36)
        r = outer_r if i % 2 == 0 else inner_r
        pts.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    draw.polygon(pts, fill=color)


def _draw_full_footer_bar(
    img: Image.Image,
    footer_text: str,
    bar_rgb: tuple[int, int, int],
    text_rgb: tuple[int, int, int] = (255, 255, 255),
) -> None:
    """Bandeau pied de page plein bord haute lisibilité (façon référence Livres en Classe)."""
    bar_h = 88
    y0 = PIN_HEIGHT - bar_h
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, y0, PIN_WIDTH, PIN_HEIGHT], fill=(*bar_rgb, 255))
    draw.rectangle([0, y0, PIN_WIDTH, y0 + 3], fill=(255, 255, 255, 90))

    font = get_font(28, bold=True)
    tw, th = _text_size(font, footer_text)

    if LOGO_PATH.exists():
        try:
            logo = (
                Image.open(LOGO_PATH)
                .convert("RGBA")
                .resize((46, 46), Image.Resampling.LANCZOS)
            )
            mask = Image.new("L", (46, 46), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, 46, 46], radius=11, fill=255)
            rounded_logo = Image.new("RGBA", (46, 46), (0, 0, 0, 0))
            rounded_logo.paste(logo, (0, 0), mask)

            logo_w = 60
            start_x = (PIN_WIDTH - (tw + logo_w)) // 2
            img.alpha_composite(rounded_logo, (start_x, y0 + (bar_h - 46) // 2))
            draw.text(
                (start_x + logo_w, y0 + (bar_h - th) // 2 - 2),
                footer_text,
                fill=(*text_rgb, 255),
                font=font,
            )
            return
        except OSError:
            pass

    draw.text(
        ((PIN_WIDTH - tw) // 2, y0 + (bar_h - th) // 2 - 2),
        footer_text,
        fill=(*text_rgb, 255),
        font=font,
    )


def _load_fitted_background(
    bg_path: Path | None, fallback_top, fallback_bottom
) -> Image.Image:
    if bg_path and bg_path.exists():
        try:
            raw = Image.open(bg_path).convert("RGBA")
            return ImageOps.fit(
                raw, (PIN_WIDTH, PIN_HEIGHT), method=Image.Resampling.LANCZOS
            )
        except OSError as exc:
            logger.warning("Impossible de charger le fond %s : %s", bg_path, exc)
    return _draw_vertical_gradient(PIN_WIDTH, PIN_HEIGHT, fallback_top, fallback_bottom)


def _build_tilted_printable_sheet(
    lang: str,
    badge: str,
    bullets: list[str],
    accent_rgb: tuple[int, int, int],
    primary_rgb: tuple[int, int, int],
    angle: float = -2.4,
) -> Image.Image:
    """
    Dessine une vraie feuille/carnet pédagogique réaliste (en-tête coloré, cases à cocher,
    étoiles de progression et les 3 points clés) avec ombre portée et légère inclinaison.
    """
    sw, sh = 770, 560
    pad = 50
    sheet = Image.new("RGBA", (sw + pad * 2, sh + pad * 2), (0, 0, 0, 0))

    # Double feuille empilée légèrement décalée derrière pour le réalisme
    back_layer = Image.new("RGBA", sheet.size, (0, 0, 0, 0))
    ImageDraw.Draw(back_layer).rounded_rectangle(
        [pad + 18, pad + 14, pad + sw + 18, pad + sh + 14],
        radius=26,
        fill=(241, 245, 249, 245),
        outline=(203, 213, 225, 255),
        width=2,
    )
    back_rot = back_layer.rotate(3.2, resample=Image.Resampling.BICUBIC)
    sheet.alpha_composite(back_rot)

    # Ombre réaliste sous la feuille principale
    shadow = Image.new("RGBA", sheet.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [pad, pad + 18, pad + sw, pad + sh + 18],
        radius=26,
        fill=(15, 23, 42, 95),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(22))
    sheet.alpha_composite(shadow)

    d = ImageDraw.Draw(sheet)
    d.rounded_rectangle(
        [pad, pad, pad + sw, pad + sh],
        radius=26,
        fill=(255, 255, 255, 255),
        outline=(226, 232, 240, 255),
        width=3,
    )

    header_h = 84
    d.rounded_rectangle(
        [pad, pad, pad + sw, pad + header_h + 18],
        radius=26,
        fill=(*primary_rgb, 255),
    )
    d.rectangle(
        [pad, pad + header_h - 6, pad + sw, pad + header_h + 18],
        fill=(*primary_rgb, 255),
    )

    for hx in range(pad + 64, pad + sw - 40, 68):
        d.ellipse([hx - 7, pad + 12, hx + 7, pad + 26], fill=(255, 255, 255, 190))

    sheet_title_font = get_font(26, bold=True)
    clean_badge = (badge or "LIVRES EN CLASSE").upper().strip()[:32]
    tw, _ = _text_size(sheet_title_font, clean_badge)
    d.text(
        (pad + (sw - tw) // 2, pad + 42),
        clean_badge,
        fill=(255, 255, 255, 255),
        font=sheet_title_font,
    )

    display_bullets = bullets[:3] if bullets else ["Prêt à imprimer en 1 clic"]
    row_y = pad + header_h + 44
    b_font = get_font(30, bold=True)

    for idx, text in enumerate(display_bullets):
        pill_bg, pill_fg = PASTEL_RIBBONS[idx % len(PASTEL_RIBBONS)]
        row_h = 98
        d.rounded_rectangle(
            [pad + 38, row_y, pad + sw - 120, row_y + row_h],
            radius=22,
            fill=(*pill_bg, 255),
        )
        d.ellipse(
            [pad + 58, row_y + 25, pad + 106, row_y + 73],
            fill=(*pill_fg, 255),
        )
        nf = get_font(26, bold=True)
        ns = str(idx + 1)
        nw, nh = _text_size(nf, ns)
        d.text(
            (pad + 82 - nw // 2, row_y + 49 - nh // 2 - 2),
            ns,
            fill=(255, 255, 255, 255),
            font=nf,
        )

        lines = _wrap_text(text, b_font, sw - 280, max_lines=2)
        ty = row_y + (32 if len(lines) == 1 else 14)
        for ln in lines:
            d.text((pad + 126, ty), ln, fill=(15, 23, 42, 255), font=b_font)
            ty += 36

        cb_x0 = pad + sw - 96
        cb_y0 = row_y + 24
        d.rounded_rectangle(
            [cb_x0, cb_y0, cb_x0 + 50, cb_y0 + 50],
            radius=10,
            fill=(255, 255, 255, 255),
            outline=(*primary_rgb, 255),
            width=4,
        )
        if idx == 0:
            _draw_vector_check(
                d, cb_x0 + 25, cb_y0 + 25, size=28, color=(*accent_rgb, 255), width=6
            )

        row_y += row_h + 24

    # 5 étoiles vectorielles dorées en bas de la fiche
    star_y = pad + sh - 38
    start_sx = pad + sw // 2 - 96
    for i in range(5):
        _draw_vector_star(
            d, start_sx + i * 48, star_y, outer_r=16, color=(245, 158, 11, 255)
        )

    return sheet.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)


# ---------------------------------------------------------------------------
# 1. Template `editorial_card` : Scène bureau bois + Carte titre + Fiche inclinée
# ---------------------------------------------------------------------------
def _render_editorial_card(
    lang: str,
    badge: str,
    headline: str,
    subheadline: str,
    bullets: list[str],
) -> Image.Image:
    pal = PALETTES.get(lang, PALETTES["fr"])
    desk_bg = pick_curated_background("bg_wooden_desk.jpg") or pick_curated_background()
    img = _load_fitted_background(desk_bg, (248, 245, 240), (235, 224, 210))

    top_veil = Image.new("RGBA", (PIN_WIDTH, PIN_HEIGHT), (0, 0, 0, 0))
    vd = ImageDraw.Draw(top_veil)
    for y in range(560):
        a = int(130 * (1 - y / 560))
        vd.line([(0, y), (PIN_WIDTH, y)], fill=(255, 252, 247, a))
    img.alpha_composite(top_veil)

    # Mesure dynamique pour que la carte titre épouse parfaitement le contenu sans vide blanc
    title_font, title_lines = _fit_headline_font(
        headline,
        max_width=PIN_WIDTH - 190,
        max_lines=3,
        start_size=76,
        min_size=50,
        serif=True,
    )
    sub_font = get_font(31, bold=False)
    sub_lines = (
        _wrap_text(subheadline, sub_font, PIN_WIDTH - 210, max_lines=2)
        if subheadline
        else []
    )

    card_top = 104
    content_y = card_top + 106
    for ln in title_lines:
        content_y += _text_size(title_font, ln)[1] + 16
    if sub_lines:
        content_y += 14
        for ln in sub_lines:
            content_y += _text_size(sub_font, ln)[1] + 10
    card_bottom = min(max(content_y + 44, 410), 590)

    _draw_shadowed_box(
        img,
        (56, card_top, PIN_WIDTH - 56, card_bottom),
        radius=36,
        fill=(255, 255, 255, 248),
        outline=(255, 255, 255, 255),
        shadow_alpha=65,
        blur=28,
    )
    draw = ImageDraw.Draw(img)

    lvl_font = get_font(24, bold=True)
    lvl_txt = pal["level_tag"]
    lw, _ = _text_size(lvl_font, lvl_txt)
    draw.text(
        (PIN_WIDTH - 96 - lw, card_top + 32),
        lvl_txt,
        fill=(*pal["accent"], 255),
        font=lvl_font,
    )

    ty = _draw_centered_lines(
        draw,
        title_lines,
        title_font,
        card_top + 104,
        (*pal["primary"], 255),
        line_gap=16,
    )

    if sub_lines:
        _draw_centered_lines(
            draw, sub_lines, sub_font, ty + 14, (*pal["muted"], 255), line_gap=10
        )

    _paste_tilted_sticker(
        img,
        top_text=pal["sticker_top"],
        bottom_text=pal["sticker_sub"],
        pos=(24, 18),
        bg_rgb=pal["accent"],
        angle=-7.5,
    )

    sheet = _build_tilted_printable_sheet(
        lang=lang,
        badge=badge,
        bullets=bullets,
        accent_rgb=pal["accent"],
        primary_rgb=pal["primary"],
        angle=-2.2,
    )
    sx = (PIN_WIDTH - sheet.width) // 2
    sy = max(card_bottom + 46, 610)
    if sy + sheet.height > PIN_HEIGHT - 96:
        sy = PIN_HEIGHT - 96 - sheet.height
    img.alpha_composite(sheet, (sx, sy))

    _draw_full_footer_bar(img, pal["footer_text"], pal["primary"])
    return img


# ---------------------------------------------------------------------------
# 2. Template `app_mockup` : En-tête Color-Block + Desktop + Smartphone 3D + Cartes
# ---------------------------------------------------------------------------
def _render_app_mockup(
    lang: str,
    badge: str,
    headline: str,
    subheadline: str,
    bullets: list[str],
    screenshot_name: str | None = None,
) -> Image.Image:
    pal = PALETTES.get(lang, PALETTES["fr"])
    img = _draw_vertical_gradient(PIN_WIDTH, PIN_HEIGHT, pal["paper"], (236, 241, 247))

    # Calcul dynamique de l'en-tête pour éliminer tout espace vide et éviter toute collision avec le tampon
    title_font, title_lines = _fit_headline_font(
        headline,
        max_width=PIN_WIDTH - 160,
        max_lines=3,
        start_size=68,
        min_size=46,
        serif=True,
    )
    sub_font = get_font(30, bold=False)
    sub_lines = (
        _wrap_text(subheadline, sub_font, PIN_WIDTH - 150, max_lines=2)
        if subheadline
        else []
    )

    title_start_y = 148
    calc_y = title_start_y
    for ln in title_lines:
        calc_y += _text_size(title_font, ln)[1] + 14
    if sub_lines:
        calc_y += 14
        for ln in sub_lines:
            calc_y += _text_size(sub_font, ln)[1] + 8
    header_h = min(max(calc_y + 92, 445), 515)

    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, PIN_WIDTH, header_h], fill=(*pal["primary"], 255))
    decor = Image.new("RGBA", (PIN_WIDTH, PIN_HEIGHT), (0, 0, 0, 0))
    dd = ImageDraw.Draw(decor)
    dd.ellipse([PIN_WIDTH - 260, -110, PIN_WIDTH + 140, 290], fill=(*pal["accent"], 42))
    dd.ellipse([-140, header_h - 240, 230, header_h + 100], fill=(255, 255, 255, 20))
    img.alpha_composite(decor)
    draw = ImageDraw.Draw(img)

    bf = get_font(23, bold=True)
    b_clean = (badge or "LIVRES EN CLASSE").upper().strip()[:32]
    bw, bh = _text_size(bf, b_clean)
    draw.rounded_rectangle(
        [(PIN_WIDTH - bw) // 2 - 28, 52, (PIN_WIDTH + bw) // 2 + 28, 52 + bh + 22],
        radius=999,
        fill=(*pal["accent"], 255),
    )
    draw.text(((PIN_WIDTH - bw) // 2, 61), b_clean, fill=(255, 255, 255, 255), font=bf)

    ty = _draw_centered_lines(
        draw, title_lines, title_font, title_start_y, (255, 255, 255, 255), line_gap=14
    )

    if sub_lines:
        _draw_centered_lines(
            draw, sub_lines, sub_font, ty + 14, (236, 242, 248, 255), line_gap=8
        )

    # Fenêtre navigateur Desktop
    desk_top = header_h - 62
    desk_bottom = desk_top + 485
    desk_box = (46, desk_top, PIN_WIDTH - 120, desk_bottom)
    _draw_shadowed_box(
        img,
        desk_box,
        radius=24,
        fill=(255, 255, 255, 255),
        outline=(203, 213, 225, 255),
        shadow_alpha=85,
        blur=28,
    )
    draw = ImageDraw.Draw(img)
    bar_h = 42
    draw.rounded_rectangle(
        [desk_box[0], desk_box[1], desk_box[2], desk_box[1] + bar_h + 14],
        radius=24,
        fill=(30, 41, 59, 255),
    )
    draw.rectangle(
        [desk_box[0], desk_box[1] + bar_h - 4, desk_box[2], desk_box[1] + bar_h + 14],
        fill=(30, 41, 59, 255),
    )
    for i, col in enumerate(((248, 113, 113), (251, 191, 36), (52, 211, 153))):
        dx = desk_box[0] + 26 + i * 24
        dy = desk_box[1] + 21
        draw.ellipse([dx - 7, dy - 7, dx + 7, dy + 7], fill=(*col, 255))
    draw.text(
        (desk_box[0] + 112, desk_box[1] + 10),
        f"livresenclasse.com/{lang}",
        fill=(148, 163, 184, 255),
        font=get_font(18),
    )

    chosen_desktop = (
        screenshot_name
        if screenshot_name and (SCREENSHOTS_DIR / screenshot_name).exists()
        else "1_dashboard_desktop.png"
    )
    if (SCREENSHOTS_DIR / chosen_desktop).exists():
        try:
            shot = Image.open(SCREENSHOTS_DIR / chosen_desktop).convert("RGBA")
            ix0, iy0 = desk_box[0] + 6, desk_box[1] + bar_h + 4
            iw = (desk_box[2] - 6) - ix0
            ih = (desk_box[3] - 6) - iy0
            fitted = ImageOps.fit(
                shot, (iw, ih), method=Image.Resampling.LANCZOS, centering=(0.5, 0.0)
            )
            # Masque arrondi en bas pour épouser parfaitement la fenêtre
            shot_mask = Image.new("L", (iw, ih), 0)
            smd = ImageDraw.Draw(shot_mask)
            smd.rounded_rectangle([0, 0, iw, ih], radius=18, fill=255)
            smd.rectangle([0, 0, iw, 20], fill=255)
            rounded_shot = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
            rounded_shot.paste(fitted, (0, 0), shot_mask)
            img.alpha_composite(rounded_shot, (ix0, iy0))
        except OSError:
            pass

    # Smartphone 3D natif (les captures *_phone.webp possèdent un vrai fond transparent RGBA)
    mockup_bottom = desk_bottom
    mobile_name = DESKTOP_TO_MOBILE.get(chosen_desktop, "dashboard_phone.webp")
    mobile_path = TRANSPARENT_PHONES_DIR / mobile_name
    if not mobile_path.exists():
        mobile_path = SCREENSHOTS_DIR / mobile_name
    if mobile_path.exists():
        try:
            mshot = Image.open(mobile_path).convert("RGBA")
            bbox = mshot.getbbox()
            if bbox:
                mshot = mshot.crop(bbox)
            mshot.thumbnail((355, 515), Image.Resampling.LANCZOS)

            # Ombre douce calquée sur le canal alpha du smartphone 3D (zéro boîte blanche, zéro double cadre)
            pad = 28
            phone_layer = Image.new(
                "RGBA", (mshot.width + pad * 2, mshot.height + pad * 2), (0, 0, 0, 0)
            )
            alpha_mask = mshot.getchannel("A")
            shadow_alpha = alpha_mask.point(lambda p: int(p * 0.42))
            shadow_img = Image.new("RGBA", mshot.size, (15, 23, 42, 0))
            shadow_img.putalpha(shadow_alpha)
            shadow_canvas = Image.new("RGBA", phone_layer.size, (0, 0, 0, 0))
            shadow_canvas.paste(shadow_img, (pad - 4, pad + 14))
            shadow_canvas = shadow_canvas.filter(ImageFilter.GaussianBlur(14))
            phone_layer.alpha_composite(shadow_canvas)
            phone_layer.alpha_composite(mshot, (pad, pad))

            px = PIN_WIDTH - mshot.width - 26 - pad
            py = desk_top + 36 - pad
            img.alpha_composite(phone_layer, (px, py))
            mockup_bottom = max(mockup_bottom, py + pad + mshot.height)
        except OSError:
            pass

    # 3 cartes pleine largeur bien aérées et très lisibles entre les mockups et le pied de page
    display_bullets = [b for b in (bullets or []) if b][:3]
    if display_bullets:
        footer_top = PIN_HEIGHT - 88
        avail_top = mockup_bottom + 24
        avail_h = footer_top - avail_top - 22
        n_items = len(display_bullets)
        gap = 16
        card_h = min(104, max(82, (avail_h - gap * (n_items - 1)) // n_items))
        total_block_h = n_items * card_h + (n_items - 1) * gap
        by = avail_top + max(0, (avail_h - total_block_h) // 2)

        b_font = get_font(30, bold=True)
        for idx, b in enumerate(display_bullets):
            pill_bg, pill_fg = PASTEL_RIBBONS[idx % len(PASTEL_RIBBONS)]
            _draw_shadowed_box(
                img,
                (52, by, PIN_WIDTH - 52, by + card_h),
                radius=22,
                fill=(255, 255, 255, 250),
                outline=(226, 232, 240, 255),
                outline_width=2,
                shadow_alpha=35,
                blur=14,
                offset_y=6,
            )
            draw = ImageDraw.Draw(img)
            # Pastille d'icône à gauche
            badge_r = 26
            cx = 98
            cy = by + card_h // 2
            draw.ellipse(
                [cx - badge_r, cy - badge_r, cx + badge_r, cy + badge_r],
                fill=(*pill_bg, 255),
            )
            _draw_vector_check(draw, cx, cy, size=24, color=(*pill_fg, 255), width=5)

            lines = _wrap_text(b, b_font, PIN_WIDTH - 225, max_lines=2)
            if lines:
                line_h = _text_size(b_font, lines[0])[1]
                text_block_h = len(lines) * line_h + (len(lines) - 1) * 6
                ly = by + (card_h - text_block_h) // 2 - 2
                for ln in lines:
                    draw.text((146, ly), ln, fill=(*pal["ink"], 255), font=b_font)
                    ly += line_h + 6
            by += card_h + gap

    # Tampon circulaire discret dans l'angle supérieur droit de l'en-tête (au-dessus du titre, zéro collision)
    _paste_circular_seal(
        img,
        line1=pal["sticker_top"],
        line2="WEB & APP",
        center=(PIN_WIDTH - 88, 76),
        bg_rgb=pal["accent_alt"],
        radius=64,
        angle=10.0,
    )

    _draw_full_footer_bar(img, pal["footer_text"], pal["primary"])
    return img


# ---------------------------------------------------------------------------
# 3. Template `checklist` : Flatlay livres ouverts + Fiche papeterie & Washi-tape
# ---------------------------------------------------------------------------
def _render_checklist(
    lang: str,
    badge: str,
    headline: str,
    subheadline: str,
    bullets: list[str],
) -> Image.Image:
    pal = PALETTES.get(lang, PALETTES["fr"])
    flatlay_bg = (
        pick_curated_background("bg_books_flatlay.jpg") or pick_curated_background()
    )
    img = _load_fitted_background(flatlay_bg, (249, 244, 236), (236, 224, 208))

    card_box = (66, 92, PIN_WIDTH - 66, 1110)
    _draw_shadowed_box(
        img,
        card_box,
        radius=34,
        fill=(255, 253, 249, 252),
        outline=(231, 223, 210, 255),
        outline_width=3,
        shadow_alpha=85,
        blur=30,
    )

    tape = Image.new("RGBA", (260, 74), (0, 0, 0, 0))
    td = ImageDraw.Draw(tape)
    td.rectangle([8, 12, 252, 62], fill=(*pal["accent"], 210))
    for tx in range(18, 250, 24):
        td.line([(tx, 12), (tx - 12, 62)], fill=(255, 255, 255, 95), width=4)
    rot_tape = tape.rotate(-3.5, resample=Image.Resampling.BICUBIC, expand=True)
    img.alpha_composite(rot_tape, ((PIN_WIDTH - rot_tape.width) // 2, 54))

    draw = ImageDraw.Draw(img)

    bf = get_font(22, bold=True)
    b_clean = (badge or pal["level_tag"]).upper().strip()[:32]
    bw, bh = _text_size(bf, b_clean)
    draw.rounded_rectangle(
        [(PIN_WIDTH - bw) // 2 - 22, 146, (PIN_WIDTH + bw) // 2 + 22, 146 + bh + 18],
        radius=999,
        fill=(*pal["accent_soft"], 255),
    )
    draw.text(
        ((PIN_WIDTH - bw) // 2, 153), b_clean, fill=(*pal["primary"], 255), font=bf
    )

    title_font, title_lines = _fit_headline_font(
        headline,
        max_width=PIN_WIDTH - 220,
        max_lines=3,
        start_size=70,
        min_size=48,
        serif=True,
    )
    ty = _draw_centered_lines(
        draw, title_lines, title_font, 212, (*pal["primary"], 255), line_gap=16
    )

    if subheadline:
        sub_font = get_font(30, italic=True, serif=True)
        sub_lines = _wrap_text(subheadline, sub_font, PIN_WIDTH - 220, max_lines=2)
        ty = _draw_centered_lines(
            draw, sub_lines, sub_font, ty + 16, (*pal["muted"], 255), line_gap=8
        )

    draw.rounded_rectangle(
        [PIN_WIDTH // 2 - 65, ty + 26, PIN_WIDTH // 2 + 65, ty + 34],
        radius=4,
        fill=(*pal["accent_alt"], 255),
    )

    item_y = max(ty + 72, 540)
    b_font = get_font(31, bold=True)
    for idx, bullet in enumerate((bullets or [headline])[:3]):
        pill_bg, pill_fg = PASTEL_RIBBONS[idx % len(PASTEL_RIBBONS)]
        bh_box = 144
        if item_y + bh_box > card_box[3] - 28:
            break
        draw.rounded_rectangle(
            [114, item_y, PIN_WIDTH - 114, item_y + bh_box],
            radius=24,
            fill=(*pill_bg, 255),
        )
        draw.ellipse([142, item_y + 40, 206, item_y + 104], fill=(255, 255, 255, 255))
        _draw_vector_check(
            draw, 174, item_y + 72, size=30, color=(*pill_fg, 255), width=6
        )

        lines = _wrap_text(bullet, b_font, PIN_WIDTH - 365, max_lines=2)
        ly = item_y + (50 if len(lines) == 1 else 30)
        for ln in lines:
            draw.text((232, ly), ln, fill=(15, 23, 42, 255), font=b_font)
            ly += 42
        item_y += bh_box + 24

    _paste_circular_seal(
        img,
        line1=pal["sticker_top"],
        line2=pal["sticker_sub"],
        center=(PIN_WIDTH - 102, 128),
        bg_rgb=pal["accent_alt"],
        radius=82,
        angle=11.0,
    )

    _draw_full_footer_bar(img, pal["footer_text"], pal["primary"])
    return img


# ---------------------------------------------------------------------------
# 4. Mode `ai_hybrid` (`ai_editorial`) : Illustration plein cadre + Carte Magazine
# ---------------------------------------------------------------------------
def _render_ai_editorial(
    lang: str,
    badge: str,
    headline: str,
    subheadline: str,
    bg_image_path: Path | None,
) -> Image.Image:
    """Format #1 Pinterest : illustration chaleureuse plein cadre + carte éditoriale ajustée au texte."""
    pal = PALETTES.get(lang, PALETTES["fr"])
    chosen_bg = (
        bg_image_path
        if bg_image_path and bg_image_path.exists()
        else pick_curated_background(seed_text=headline)
    )
    img = _load_fitted_background(chosen_bg, pal["primary"], pal["accent"])

    # Calcul dynamique de la hauteur de la carte pour laisser un maximum d'illustration visible !
    title_font, title_lines = _fit_headline_font(
        headline,
        max_width=PIN_WIDTH - 220,
        max_lines=3,
        start_size=76,
        min_size=50,
        serif=True,
    )
    sub_font = get_font(31, bold=False)
    sub_lines = (
        _wrap_text(subheadline, sub_font, PIN_WIDTH - 220, max_lines=2)
        if subheadline
        else []
    )

    card_top = 120
    calc_y = card_top + 118
    for ln in title_lines:
        calc_y += _text_size(title_font, ln)[1] + 16
    calc_y += 38  # barre d'accent + espace
    if sub_lines:
        for ln in sub_lines:
            calc_y += _text_size(sub_font, ln)[1] + 10
    card_bottom = min(max(calc_y + 52, 460), 660)

    _draw_shadowed_box(
        img,
        (64, card_top, PIN_WIDTH - 64, card_bottom),
        radius=36,
        fill=(255, 253, 248, 244),
        outline=(255, 255, 255, 255),
        outline_width=4,
        shadow_alpha=95,
        blur=32,
        offset_y=20,
    )
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle(
        [82, card_top + 18, PIN_WIDTH - 82, card_bottom - 18],
        radius=26,
        outline=(*pal["accent_soft"], 255),
        width=3,
    )

    lvl_font = get_font(22, bold=True)
    lvl_txt = pal["level_tag"]
    lw, _ = _text_size(lvl_font, lvl_txt)
    draw.text(
        (PIN_WIDTH - 110 - lw, card_top + 42),
        lvl_txt,
        fill=(*pal["accent"], 255),
        font=lvl_font,
    )

    ty = _draw_centered_lines(
        draw,
        title_lines,
        title_font,
        card_top + 118,
        (*pal["primary"], 255),
        line_gap=16,
    )

    # Trait d'accent avec respiration généreuse sous les jambages du titre
    draw.rounded_rectangle(
        [PIN_WIDTH // 2 - 60, ty + 24, PIN_WIDTH // 2 + 60, ty + 32],
        radius=4,
        fill=(*pal["accent"], 255),
    )

    if sub_lines:
        _draw_centered_lines(
            draw, sub_lines, sub_font, ty + 54, (*pal["muted"], 255), line_gap=10
        )

    _paste_tilted_sticker(
        img,
        top_text=pal["sticker_top"],
        bottom_text=pal["sticker_sub"],
        pos=(26, 36),
        bg_rgb=pal["accent"],
        angle=-7.0,
    )

    pill_font = get_font(25, bold=True)
    pill_txt = (badge or "LIVRES EN CLASSE").upper().strip()[:36]
    pw, ph = _text_size(pill_font, pill_txt)
    py0 = PIN_HEIGHT - 178
    _draw_shadowed_box(
        img,
        ((PIN_WIDTH - pw) // 2 - 36, py0, (PIN_WIDTH + pw) // 2 + 36, py0 + ph + 28),
        radius=999,
        fill=(*pal["primary"], 235),
        outline=(255, 255, 255, 180),
        shadow_alpha=75,
        blur=16,
        offset_y=8,
    )
    draw = ImageDraw.Draw(img)
    draw.text(
        ((PIN_WIDTH - pw) // 2, py0 + 12),
        pill_txt,
        fill=(255, 255, 255, 255),
        font=pill_font,
    )

    _draw_full_footer_bar(img, pal["footer_text"], pal["accent"])
    return img


# ---------------------------------------------------------------------------
# 5. Mode `ai_hybrid` (`ai_split`) : Bandeau Magazine (haut) + Scène pleine (bas)
# ---------------------------------------------------------------------------
def _render_ai_split(
    lang: str,
    badge: str,
    headline: str,
    subheadline: str,
    bg_image_path: Path | None,
) -> Image.Image:
    """Inspiré du visuel Diplôme : grand bandeau éditorial ajusté en haut + scène chaleureuse en bas."""
    pal = PALETTES.get(lang, PALETTES["fr"])
    chosen_bg = (
        bg_image_path
        if bg_image_path and bg_image_path.exists()
        else pick_curated_background("bg_library_shelves.jpg")
        or pick_curated_background()
    )

    title_font, title_lines = _fit_headline_font(
        headline,
        max_width=PIN_WIDTH - 120,
        max_lines=3,
        start_size=80,
        min_size=52,
        serif=True,
    )
    sub_font = get_font(33, bold=False)
    sub_lines = (
        _wrap_text(subheadline, sub_font, PIN_WIDTH - 140, max_lines=2)
        if subheadline
        else []
    )

    # Hauteur du bandeau haut ajustée dynamiquement pour éviter tout grand vide blanc !
    calc_y = 158
    for ln in title_lines:
        calc_y += _text_size(title_font, ln)[1] + 18
    if sub_lines:
        calc_y += 22
        for ln in sub_lines:
            calc_y += _text_size(sub_font, ln)[1] + 10
    split_y = min(max(calc_y + 64, 470), 625)

    img = Image.new("RGBA", (PIN_WIDTH, PIN_HEIGHT), (255, 255, 255, 255))

    bottom_h = PIN_HEIGHT - split_y - 88
    if chosen_bg and chosen_bg.exists():
        try:
            raw = Image.open(chosen_bg).convert("RGBA")
            fitted = ImageOps.fit(
                raw, (PIN_WIDTH, bottom_h), method=Image.Resampling.LANCZOS
            )
            img.alpha_composite(fitted, (0, split_y))
        except OSError:
            pass

    draw = ImageDraw.Draw(img)

    draw.rectangle([0, 0, PIN_WIDTH, 22], fill=(*pal["accent"], 255))

    bf = get_font(26, bold=True)
    b_clean = (badge or pal["sticker_top"]).upper().strip()[:26]
    bw, bh = _text_size(bf, b_clean)
    pill_x0 = 56
    pill_y0 = 54
    pill_x1 = pill_x0 + bw + 56
    pill_y1 = pill_y0 + bh + 28
    draw.rounded_rectangle(
        [pill_x0, pill_y0, pill_x1, pill_y1],
        radius=999,
        fill=(*pal["primary"], 255),
        outline=(*pal["accent"], 255),
        width=4,
    )
    draw.text((pill_x0 + 28, pill_y0 + 12), b_clean, fill=(255, 255, 255, 255), font=bf)

    lvl_font = get_font(25, bold=True)
    lvl_txt = pal["level_tag"].split("·")[0].strip()
    draw.text(
        (min(pill_x1 + 24, PIN_WIDTH - 250), pill_y0 + 14),
        lvl_txt,
        fill=(*pal["accent_alt"], 255),
        font=lvl_font,
    )

    ty = _draw_centered_lines(
        draw, title_lines, title_font, 158, (*pal["primary"], 255), line_gap=18
    )

    if sub_lines:
        _draw_centered_lines(
            draw, sub_lines, sub_font, ty + 24, (*pal["muted"], 255), line_gap=10
        )

    draw.rectangle([0, split_y - 4, PIN_WIDTH, split_y + 4], fill=(*pal["accent"], 255))

    _paste_circular_seal(
        img,
        line1=pal["sticker_top"],
        line2=pal["sticker_sub"],
        center=(PIN_WIDTH - 118, split_y + 72),
        bg_rgb=pal["accent_alt"],
        radius=82,
        angle=10.0,
    )

    _draw_full_footer_bar(img, pal["footer_text"], pal["primary"])
    return img


def save_ai_background_bytes(image_bytes: bytes, instance_path: str | Path) -> str:
    """Enregistre un fond généré par IA dans `instance/pinterest_media/` et retourne son nom de fichier."""
    media_dir = get_media_dir(instance_path)
    filename = f"bg_{uuid.uuid4().hex[:12]}.png"
    target = media_dir / filename
    with open(target, "wb") as fh:
        fh.write(image_bytes)
    return filename


def render_pin_image(
    *,
    instance_path: str | Path,
    lang: str,
    visual_mode: str,
    template_style: str,
    badge: str,
    headline: str,
    subheadline: str = "",
    bullets: Iterable[str] | None = None,
    bg_image_filename: str | None = None,
    screenshot_name: str | None = None,
) -> str:
    """
    Génère le PNG final 1000x1500 px dans `instance/pinterest_media/` et retourne son nom de fichier.
    En mode `ai_hybrid`, utilise l'illustration Gemini enregistrée si présente, sinon un fond
    de la banque studio intégrée (`project/static/image/pinterest_bgs/`).
    """
    media_dir = get_media_dir(instance_path)
    bullet_list = [str(b).strip() for b in (bullets or []) if str(b).strip()]

    # Résolution du fond (media généré par IA OU fond studio curaté)
    bg_path: Path | None = None
    if bg_image_filename:
        candidate = media_dir / os.path.basename(bg_image_filename)
        if candidate.exists():
            bg_path = candidate
        else:
            curated_cand = CURATED_BGS_DIR / os.path.basename(bg_image_filename)
            if curated_cand.exists():
                bg_path = curated_cand

    if visual_mode == "ai_hybrid" or template_style in AI_HYBRID_STYLES:
        if bg_path is None:
            bg_path = pick_curated_background(seed_text=f"{template_style}-{headline}")
        if template_style == "ai_split":
            img = _render_ai_split(lang, badge, headline, subheadline, bg_path)
        else:
            img = _render_ai_editorial(lang, badge, headline, subheadline, bg_path)
    else:
        if template_style == "app_mockup":
            img = _render_app_mockup(
                lang, badge, headline, subheadline, bullet_list, screenshot_name
            )
        elif template_style == "checklist":
            img = _render_checklist(lang, badge, headline, subheadline, bullet_list)
        else:
            img = _render_editorial_card(
                lang, badge, headline, subheadline, bullet_list
            )

    filename = f"pin_{lang}_{uuid.uuid4().hex[:12]}.png"
    out_path = media_dir / filename
    img.convert("RGB").save(out_path, format="PNG", optimize=True)
    return filename


def safe_delete_media(instance_path: str | Path, filename: str | None) -> None:
    """Supprime proprement un fichier média dans `instance/pinterest_media/`."""
    if not filename:
        return
    media_dir = get_media_dir(instance_path).resolve()
    candidate = (media_dir / os.path.basename(filename)).resolve()
    if candidate.parent == media_dir and candidate.exists():
        try:
            candidate.unlink()
        except OSError:
            pass
