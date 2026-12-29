"""
pdf_documents.py : Génération serveur (fpdf2) de documents PDF institutionnels :
- Devis / Bon de commande officiel pour Pack Établissement (B2B multi-classes)
- Accord de Sous-Traitance des Données Personnelles (DPA) conforme RGPD (UE) & nLPD (Suisse)
"""

import logging
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from .config_plans import (
    SCHOOL_MIN_SEATS,
    get_school_seat_price,
    get_school_total_price,
    get_stripe_tax_notice,
)

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
FONTS_DIR = STATIC_DIR / "fonts"
LOGO_PATH = STATIC_DIR / "image" / "icons" / "favicon-96x96.png"

PRIMARY_RGB = (37, 99, 235)  # #2563eb
DARK_BLUE_RGB = (30, 58, 138)  # #1e3a8a
TEXT_RGB = (30, 41, 59)  # #1e293b
MUTED_RGB = (100, 116, 139)  # #64748b
LIGHT_BG_RGB = (241, 245, 249)  # #f1f5f9
BORDER_RGB = (203, 213, 225)  # #cbd5e1


class _InstitutionalPDF(FPDF):
    """Classe de base FPDF configurée avec police Unicode Carlito et pied de page institutionnel."""

    def __init__(self, doc_title: str, doc_ref: str = ""):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.doc_title = doc_title
        self.doc_ref = doc_ref
        self.set_auto_page_break(auto=True, margin=18)
        self.set_margins(15, 14, 15)
        self._font_family = "Helvetica"
        self._register_unicode_fonts()

    def _register_unicode_fonts(self) -> None:
        reg = FONTS_DIR / "Carlito-Regular.ttf"
        bold = FONTS_DIR / "Carlito-Bold.ttf"
        italic = FONTS_DIR / "Carlito-Italic.ttf"
        if reg.exists() and bold.exists() and italic.exists():
            self.add_font("Carlito", "", str(reg))
            self.add_font("Carlito", "B", str(bold))
            self.add_font("Carlito", "I", str(italic))
            self._font_family = "Carlito"

    def font(self, style: str = "", size: float = 10) -> None:
        self.set_font(self._font_family, style, size)

    def line_cell(self, w: float, h: float, text: str, **kwargs) -> None:
        """Écrit une cellule suivie d'un saut de ligne sans paramètre déprécié ln=True."""
        self.cell(
            w,
            h,
            text,
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
            **kwargs,
        )

    def footer(self) -> None:
        self.set_y(-13)
        self.set_draw_color(*BORDER_RGB)
        self.line(15, self.get_y(), 195, self.get_y())
        self.ln(2)
        self.set_text_color(*MUTED_RGB)
        self.font("", 7.5)
        left_text = (
            "Livres en Classe — Robin Forestier (Canton de Vaud, Suisse) | "
            "livresenclasse@gmail.com | https://livresenclasse.com"
        )
        if self.doc_ref:
            left_text = f"{self.doc_ref} — {left_text}"
        self.cell(150, 5, left_text, align="L")
        self.cell(30, 5, f"Page {self.page_no()}/{{nb}}", align="R")


def _clean_text(value: str | None, fallback: str = "") -> str:
    if not value:
        return fallback
    return " ".join(str(value).replace("\r", "\n").split())


def _clean_multiline(value: str | None, fallback: str = "") -> str:
    if not value:
        return fallback
    lines = [line.strip() for line in str(value).replace("\r", "").split("\n")]
    return "\n".join(line for line in lines if line)


def generate_school_quote_pdf(
    school_name: str,
    seats: int = 10,
    currency: str = "CHF",
    school_address: str = "",
    city: str = "",
    country: str = "FR",
    contact_name: str = "",
    contact_email: str = "",
    siret_or_tax_id: str = "",
    order_reference: str = "",
    requester_name: str = "",
    requester_email: str = "",
    quote_number: str | None = None,
) -> bytes:
    """
    Génère un Devis / Bon de commande officiel PDF (A4) pour un Pack Établissement.
    Retourne les octets bruts du PDF prêts à être envoyés en pièce jointe HTTP.
    """
    safe_seats = max(SCHOOL_MIN_SEATS, int(seats))
    curr = "EUR" if str(currency).upper() == "EUR" else "CHF"
    curr_symbol = "€" if curr == "EUR" else "CHF"
    unit_price = get_school_seat_price(curr)
    total_price = get_school_total_price(safe_seats, curr)

    now = datetime.now(UTC)
    valid_until = now + timedelta(days=60)
    ref = quote_number or f"DEV-{now.strftime('%Y%m%d')}-{secrets.token_hex(2).upper()}"

    pdf = _InstitutionalPDF(doc_title="Devis / Bon de Commande", doc_ref=ref)
    pdf.alias_nb_pages()
    pdf.add_page()

    # --- Bandeau supérieur ---
    y_top = pdf.get_y()
    if LOGO_PATH.exists():
        try:
            pdf.image(str(LOGO_PATH), x=15, y=y_top, w=14)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Logo PDF devis ignoré : %s", exc)
    pdf.set_xy(32, y_top)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 16)
    pdf.line_cell(90, 7, "Livres en Classe")
    pdf.set_x(32)
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 9)
    pdf.line_cell(90, 5, "Gestion de bibliothèque scolaire et de classe")

    # Bloc titre à droite
    pdf.set_xy(120, y_top)
    pdf.set_fill_color(*PRIMARY_RGB)
    pdf.set_text_color(255, 255, 255)
    pdf.font("B", 11.5)
    pdf.line_cell(75, 8.5, "DEVIS / BON DE COMMANDE", align="C", fill=True)
    pdf.set_x(120)
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9)
    pdf.line_cell(75, 5.5, f"Référence : {ref}", align="R")
    pdf.set_x(120)
    pdf.font("", 8.5)
    pdf.set_text_color(*MUTED_RGB)
    pdf.line_cell(
        75,
        4.5,
        f"Émis le {now.strftime('%d/%m/%Y')}  •  Valable jusqu'au {valid_until.strftime('%d/%m/%Y')}",
        align="R",
    )

    pdf.ln(6)

    # --- Bloc Éditeur (gauche) & Établissement (droite) ---
    box_y = pdf.get_y()
    box_h = 38

    # Éditeur
    pdf.set_fill_color(*LIGHT_BG_RGB)
    pdf.set_draw_color(*BORDER_RGB)
    pdf.rect(15, box_y, 86, box_h, style="DF")
    pdf.set_xy(18, box_y + 3)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 9)
    pdf.line_cell(80, 5, "PRESTATAIRE / ÉDITEUR")
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9.5)
    pdf.set_x(18)
    pdf.line_cell(80, 5, "Robin Forestier — Livres en Classe")
    pdf.font("", 8.5)
    for line in [
        "Éditeur indépendant de logiciel éducatif",
        "Canton de Vaud, Suisse",
        "E-mail : livresenclasse@gmail.com",
        "Web : https://livresenclasse.com",
        "Statut TVA : Non assujetti (art. 10 LTVA)",
    ]:
        pdf.set_x(18)
        pdf.line_cell(80, 4.4, line)

    # Établissement destinataire
    pdf.set_fill_color(255, 255, 255)
    pdf.rect(105, box_y, 90, box_h, style="DF")
    pdf.set_xy(108, box_y + 3)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 9)
    pdf.line_cell(84, 5, "ÉTABLISSEMENT / ORGANISME PAYEUR")
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9.5)
    pdf.set_x(108)
    pdf.line_cell(84, 5, _clean_text(school_name, "Établissement scolaire")[:60])
    pdf.font("", 8.5)

    dest_lines = []
    addr_clean = _clean_multiline(school_address)
    if addr_clean:
        for part in addr_clean.split("\n")[:2]:
            dest_lines.append(part[:62])
    city_country = " ".join(p for p in [_clean_text(city), _clean_text(country)] if p)
    if city_country:
        dest_lines.append(city_country[:62])
    if siret_or_tax_id:
        dest_lines.append(f"SIRET / IDE / TVA : {_clean_text(siret_or_tax_id)[:40]}")
    if contact_name or contact_email:
        contact_str = " — ".join(
            p for p in [_clean_text(contact_name), _clean_text(contact_email)] if p
        )
        dest_lines.append(f"Contact : {contact_str[:55]}")
    if order_reference:
        dest_lines.append(f"Réf. interne / Engagement : {_clean_text(order_reference)[:40]}")

    for line in dest_lines[:5]:
        pdf.set_x(108)
        pdf.line_cell(84, 4.4, line)

    pdf.set_y(box_y + box_h + 6)

    # Demandeur si renseigné
    if requester_name or requester_email:
        pdf.set_text_color(*MUTED_RGB)
        pdf.font("I", 8.5)
        req_str = " — ".join(
            p for p in [_clean_text(requester_name), _clean_text(requester_email)] if p
        )
        pdf.line_cell(
            180,
            5,
            f"Devis demandé par : {req_str}",
        )
        pdf.ln(2)

    # --- Objet ---
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 10.5)
    pdf.line_cell(
        180,
        6,
        f"Objet : Licence annuelle « Pack Établissement » ({safe_seats} classes / enseignants)",
    )
    pdf.ln(2)

    # --- Tableau des prestations ---
    pdf.set_fill_color(*DARK_BLUE_RGB)
    pdf.set_text_color(255, 255, 255)
    pdf.font("B", 9)
    pdf.cell(102, 8, "  Désignation", border=1, fill=True)
    pdf.cell(22, 8, "Quantité", border=1, align="C", fill=True)
    pdf.cell(28, 8, f"Prix unit. HT ({curr_symbol})", border=1, align="R", fill=True)
    pdf.cell(28, 8, f"Total HT ({curr_symbol})", border=1, align="R", fill=True)
    pdf.ln()

    # Ligne principale
    row_y = pdf.get_y()
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9.5)
    pdf.set_xy(17, row_y + 2.5)
    pdf.multi_cell(
        98,
        4.6,
        "Pack Établissement Livres en Classe — Abonnement annuel (12 mois)",
        align="L",
    )
    pdf.set_x(17)
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 8.4)
    pdf.multi_cell(
        98,
        4.2,
        "Accès Premium illimité par classe : élèves, livres et scans ISBN illimités, "
        "exports Excel, planches d'étiquettes & codes-barres, archives d'années scolaires.\n"
        "Inclus : espace de gestion centralisé pour la direction (attribution et libération "
        "instantanée des licences lors des remplacements/mutations) et transfert de bibliothèque "
        "de classe en 1 clic.",
        align="L",
    )
    row_end_y = pdf.get_y() + 2.5
    row_h = max(26, row_end_y - row_y)

    # Bordures et colonnes chiffrées
    pdf.set_draw_color(*BORDER_RGB)
    pdf.rect(15, row_y, 102, row_h)
    pdf.rect(117, row_y, 22, row_h)
    pdf.rect(139, row_y, 28, row_h)
    pdf.rect(167, row_y, 28, row_h)

    pdf.font("", 9.5)
    pdf.set_xy(117, row_y + 4)
    pdf.cell(22, 6, f"{safe_seats} classes", align="C")
    pdf.set_xy(139, row_y + 4)
    pdf.cell(26, 6, f"{unit_price:.2f} {curr_symbol}", align="R")
    pdf.font("B", 10)
    pdf.set_xy(167, row_y + 4)
    pdf.cell(26, 6, f"{total_price:.2f} {curr_symbol}", align="R")

    pdf.set_y(row_y + row_h)

    # --- Totaux ---
    pdf.ln(3)
    tot_x = 120
    pdf.set_x(tot_x)
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 9)
    pdf.cell(47, 6, "Sous-total Hors Taxes (HT)", align="R")
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9.5)
    pdf.line_cell(28, 6, f"{total_price:.2f} {curr_symbol}", align="R")

    pdf.set_x(tot_x)
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 9)
    pdf.cell(47, 6, "TVA (0 % — Exonéré)", align="R")
    pdf.set_text_color(*TEXT_RGB)
    pdf.line_cell(28, 6, f"0.00 {curr_symbol}", align="R")

    pdf.set_x(tot_x)
    pdf.set_fill_color(*LIGHT_BG_RGB)
    pdf.set_draw_color(*PRIMARY_RGB)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 11)
    pdf.cell(47, 8.5, "TOTAL NET À PAYER", border="LTB", align="R", fill=True)
    pdf.line_cell(
        28, 8.5, f"{total_price:.2f} {curr_symbol}", border="RTB", align="R", fill=True
    )

    pdf.ln(4)

    # --- Mention fiscale & Conditions de règlement ---
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(*BORDER_RGB)
    tax_notice = get_stripe_tax_notice(curr)
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9)
    pdf.line_cell(180, 5.5, "Conditions de règlement, fiscalité & conformité")
    pdf.font("", 8.3)
    pdf.set_text_color(*MUTED_RGB)
    pdf.multi_cell(
        180,
        4.3,
        f"• Mention fiscale : {tax_notice}\n"
        "• Modalités de paiement : Règlement annuel par virement bancaire SEPA (IBAN dédié fourni sur la "
        "facture officielle Stripe), mandat administratif (mairie / coopérative OCCE / Sou des écoles) ou "
        "carte bancaire d'établissement. Échéance à 30 jours net.\n"
        "• Accès anticipé immédiat (30 jours) : Dès validation de la commande en ligne sur "
        "https://livresenclasse.com/ecole/commander, l'établissement et ses licences sont débloqués "
        "immédiatement pendant 30 jours le temps du traitement comptable, puis prolongés pour 365 jours "
        "à réception du virement. Zéro reconduction tacite pour les factures administratives.\n"
        "• Protection des données (RGPD / nLPD) : Données hébergées en Europe / Suisse, aucune revente de "
        "données ni publicité, pseudonymisation des élèves acceptée, sauvegardes chiffrées quotidiennes. "
        "Accord DPA téléchargeable sur https://livresenclasse.com/ecole/dpa.",
        align="L",
    )

    pdf.ln(5)

    # --- Cadre Bon pour accord / Signature ---
    sig_y = pdf.get_y()
    if sig_y > 236:
        pdf.add_page()
        sig_y = pdf.get_y()
    sig_h = 38
    pdf.set_draw_color(*BORDER_RGB)
    pdf.set_fill_color(255, 255, 255)
    pdf.rect(15, sig_y, 180, sig_h, style="DF")

    pdf.set_xy(19, sig_y + 3)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 9)
    pdf.line_cell(
        172,
        5,
        "BON POUR ACCORD — VALIDATION PAR LA DIRECTION / MAIRIE / COOPÉRATIVE",
    )
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 8.3)
    pdf.set_x(19)
    pdf.cell(
        85,
        5.5,
        "Date : ____ / ____ / 20____      Lieu : _______________________",
    )
    pdf.line_cell(87, 5.5, "Signature et cachet de l'établissement :")
    pdf.set_x(19)
    pdf.line_cell(
        85,
        5.5,
        "Nom et qualité du signataire : _______________________________",
    )
    pdf.set_x(19)
    pdf.font("I", 8)
    pdf.cell(
        172,
        5,
        "Mention manuscrite « Bon pour accord » — Ou activez directement en ligne sur livresenclasse.com/ecole/commander",
    )

    return bytes(pdf.output())


def generate_dpa_pdf(
    school_name: str = "",
    school_address: str = "",
    country: str = "FR",
) -> bytes:
    """
    Génère l'Accord de Sous-Traitance des Données Personnelles (DPA) au format PDF (A4),
    conforme au RGPD (UE 2016/679, art. 28) et à la nLPD suisse (art. 9).
    """
    now = datetime.now(UTC)
    pdf = _InstitutionalPDF(
        doc_title="Accord de Sous-Traitance (DPA)",
        doc_ref="DPA-RGPD-nLPD-v1",
    )
    pdf.alias_nb_pages()
    pdf.add_page()

    # --- En-tête ---
    y_top = pdf.get_y()
    if LOGO_PATH.exists():
        try:
            pdf.image(str(LOGO_PATH), x=15, y=y_top, w=13)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Logo PDF DPA ignoré : %s", exc)
    pdf.set_xy(31, y_top)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 14)
    pdf.line_cell(160, 6.5, "ACCORD DE SOUS-TRAITANCE DES DONNÉES (DPA)")
    pdf.set_x(31)
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 9)
    pdf.line_cell(
        160,
        5,
        "Conforme au RGPD (Règlement UE 2016/679, art. 28) et à la loi fédérale suisse sur la protection des données (nLPD, art. 9)",
    )
    pdf.ln(5)

    # --- Encadré garanties clés ---
    pdf.set_fill_color(239, 246, 255)
    pdf.set_draw_color(*PRIMARY_RGB)
    box_y = pdf.get_y()
    pdf.rect(15, box_y, 180, 19.5, style="DF")
    pdf.set_xy(19, box_y + 2)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 8.6)
    pdf.line_cell(172, 4.5, "SYNTHÈSE DES GARANTIES INSTITUTIONNELLES LIVRES EN CLASSE")
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("", 8.0)
    pdf.set_x(19)
    pdf.multi_cell(
        172,
        3.9,
        "• Données hébergées exclusivement en Europe / Suisse  •  Zéro revente de données d'élèves, zéro publicité, zéro profilage\n"
        "• Prénoms d'élèves pseudonymisables (ou initiales) acceptés  •  Sauvegardes chiffrées quotidiennes automatiques\n"
        "• Chiffrement TLS/HTTPS en transit et export/suppression intégrale des données en 1 clic.",
        align="L",
    )
    pdf.set_y(box_y + 22)

    # --- Parties ---
    def section_title(title: str) -> None:
        pdf.ln(1.4)
        pdf.set_text_color(*DARK_BLUE_RGB)
        pdf.font("B", 9.2)
        pdf.line_cell(180, 5.0, title)
        pdf.set_text_color(*TEXT_RGB)
        pdf.font("", 8.1)

    school_label = _clean_text(
        school_name, "________________________________________________________"
    )
    addr_label = _clean_text(
        school_address, "________________________________________________________"
    )

    section_title("1. Parties à l'accord")
    pdf.multi_cell(
        180,
        3.9,
        f"Responsable de traitement (l'Établissement / la Commune) : {school_label} — "
        f"{addr_label} ({_clean_text(country, 'FR/CH/BE')})\n"
        "Sous-traitant : Robin Forestier — Éditeur indépendant de « Livres en Classe », "
        "Canton de Vaud, Suisse — Contact DPO / Protection des données : livresenclasse@gmail.com",
        align="L",
    )

    section_title("2. Objet, durée et finalité du traitement")
    pdf.multi_cell(
        180,
        3.9,
        "Le présent accord encadre le traitement de données personnelles réalisé par le Sous-traitant "
        "pour le compte du Responsable de traitement dans le cadre de l'application SaaS « Livres en Classe » "
        "(catalogue de livres, gestion des prêts/retours, statistiques de lecture et impressions d'étiquettes). "
        "Il prend effet dès la création d'un compte ou l'activation d'un Pack Établissement pour toute la durée du service.",
        align="L",
    )

    section_title("3. Catégories de données traitées et principe de minimisation")
    pdf.multi_cell(
        180,
        3.9,
        "• Comptes enseignants / direction : nom d'affichage, e-mail professionnel, mot de passe haché (PBKDF2-SHA256), langue.\n"
        "• Élèves (minimisation stricte) : prénom et nom (ou initiales / pseudonymes choisis par l'enseignant), dates d'emprunt et de retour.\n"
        "• Aucune donnée sensible (art. 9 RGPD / art. 5 nLPD : santé, notes, date de naissance, adresse ou coordonnées familiales) n'est collectée.",
        align="L",
    )

    section_title("4. Hébergement, souveraineté et absence d'exploitation commerciale")
    pdf.multi_cell(
        180,
        3.9,
        "• Les bases de données et sauvegardes applicatives sont hébergées exclusivement en Europe / Suisse.\n"
        "• Le Sous-traitant s'interdit toute vente, location, cession ou partage des données d'élèves ou d'enseignants à des fins commerciales, "
        "publicitaires ou de profilage. Aucun traceur publicitaire tiers n'est intégré dans l'espace connecté.",
        align="L",
    )

    section_title("5. Mesures techniques et organisationnelles de sécurité (art. 32 RGPD / art. 8 nLPD)")
    pdf.multi_cell(
        180,
        3.9,
        "• Chiffrement systématique en transit (HTTPS / TLS avec HSTS), protection CSRF, cookies HttpOnly/Secure/SameSite.\n"
        "• Isolation logique stricte par compte enseignant et sauvegardes chiffrées quotidiennes automatiques.\n"
        "• Lors d'un transfert de bibliothèque de classe entre collègues, seuls les livres et étiquettes/bacs sont transférés ; "
        "aucune donnée personnelle d'élève ne transite entre comptes enseignants.",
        align="L",
    )

    section_title("6. Sous-traitants ultérieurs")
    pdf.multi_cell(
        180,
        3.9,
        "• Hébergement serveur & sauvegardes : prestataire d'infrastructure situé en Europe / Suisse.\n"
        "• Facturation & paiements (Stripe Payments Europe, Ltd.) : traite uniquement les coordonnées administratives de facturation ; "
        "n'a aucun accès aux listes d'élèves ni aux données pédagogiques.",
        align="L",
    )

    section_title("7. Droits des personnes, notification de violation et fin de contrat")
    pdf.multi_cell(
        180,
        3.9,
        "• Portabilité & effacement : export Excel (.xlsx) et suppression définitive du compte et des élèves en 1 clic depuis les Réglages.\n"
        "• Notification de violation : information par e-mail du Responsable de traitement sous 72 heures maximum.\n"
        "• Fin de contrat : effacement définitif de l'ensemble des données personnelles (élèves, prêts, comptes) sur clôture ou demande à livresenclasse@gmail.com.",
        align="L",
    )

    pdf.ln(3.5)

    # --- Cadre double signature ---
    if pdf.get_y() > 246:
        pdf.add_page()
    sig_y = pdf.get_y()
    sig_h = 31
    pdf.set_draw_color(*BORDER_RGB)
    pdf.set_fill_color(255, 255, 255)
    pdf.rect(15, sig_y, 88, sig_h, style="DF")
    pdf.rect(107, sig_y, 88, sig_h, style="DF")

    # Gauche : Sous-traitant
    pdf.set_xy(18, sig_y + 3)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 8.8)
    pdf.line_cell(82, 5, "Pour le Sous-traitant (Livres en Classe)")
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("", 8.3)
    pdf.set_x(18)
    pdf.line_cell(82, 4.8, "Robin Forestier — Éditeur")
    pdf.set_x(18)
    pdf.line_cell(82, 4.8, f"Date : {now.strftime('%d/%m/%Y')} (Canton de Vaud, Suisse)")
    pdf.set_x(18)
    pdf.font("I", 8.5)
    pdf.set_text_color(*PRIMARY_RGB)
    pdf.line_cell(82, 9, "Signé électroniquement — Robin Forestier")

    # Droite : Responsable de traitement
    pdf.set_xy(110, sig_y + 3)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 8.8)
    pdf.line_cell(82, 5, "Pour le Responsable de traitement (Établissement)")
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 8.3)
    pdf.set_x(110)
    pdf.line_cell(82, 4.8, "Nom et fonction : ___________________________")
    pdf.set_x(110)
    pdf.line_cell(82, 4.8, "Date : ____ / ____ / 20____")
    pdf.set_x(110)
    pdf.line_cell(82, 6, "Signature & cachet :")

    return bytes(pdf.output())
