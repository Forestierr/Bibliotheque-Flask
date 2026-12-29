"""
pdf_documents.py : Génération serveur (fpdf2) de documents PDF institutionnels multilingues (FR / EN / DE) :
- Devis / Bon de commande officiel pour Pack Établissement (B2B multi-classes)
- Accord de Sous-Traitance des Données Personnelles (DPA / AVV) conforme RGPD (UE) & nLPD / DSG (Suisse)
"""

import logging
import os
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


def normalize_pdf_lang(lang: str | None) -> str:
    """Normalise une locale Flask-Babel (ex: 'de_CH', 'en-US') en 'fr', 'en' ou 'de'."""
    if not lang:
        return "fr"
    short = str(lang).strip().lower().replace("-", "_").split("_")[0]
    return short if short in ("fr", "en", "de") else "fr"


def _localized_tax_notice(currency: str, lang: str) -> str:
    curr = "EUR" if str(currency).upper() == "EUR" else "CHF"
    if lang == "fr":
        return get_stripe_tax_notice(curr)
    if lang == "de":
        if curr == "EUR":
            return (
                "MwSt. nicht anwendbar (Art. 10 Schweizer MWSTG) — "
                "Exportleistung / Steuerschuldnerschaft des Leistungsempfängers (Reverse Charge)."
            )
        return "Von der MwSt. befreit gemäss Art. 10 Schweizer Mehrwertsteuergesetz (MWSTG)."
    # en
    if curr == "EUR":
        return (
            "VAT not applicable (Art. 10 Swiss VAT Act / LTVA) — "
            "Export of services / Reverse charge where applicable."
        )
    return "Exempt from VAT under Art. 10 of the Swiss Federal VAT Act (LTVA)."


_FOOTER_I18N = {
    "fr": {
        "origin": "Livres en Classe — Robin Forestier (Canton de Vaud, Suisse) | livresenclasse@gmail.com | https://livresenclasse.com",
        "page": "Page",
    },
    "en": {
        "origin": "Livres en Classe — Robin Forestier (Canton of Vaud, Switzerland) | livresenclasse@gmail.com | https://livresenclasse.com",
        "page": "Page",
    },
    "de": {
        "origin": "Livres en Classe — Robin Forestier (Kanton Waadt, Schweiz) | livresenclasse@gmail.com | https://livresenclasse.com",
        "page": "Seite",
    },
}

_QUOTE_I18N = {
    "fr": {
        "doc_title": "Devis / Bon de Commande",
        "tagline": "Gestion de bibliothèque scolaire et de classe",
        "banner": "DEVIS / BON DE COMMANDE",
        "ref_prefix": "DEV",
        "ref_label": "Référence : {ref}",
        "issued_valid": "Émis le {issued}  •  Valable jusqu'au {valid}",
        "provider_heading": "PRESTATAIRE / ÉDITEUR",
        "provider_lines": [
            "Éditeur indépendant de logiciel éducatif",
            "Canton de Vaud, Suisse",
            "E-mail : livresenclasse@gmail.com",
            "Web : https://livresenclasse.com",
            "Statut TVA : Non assujetti (art. 10 LTVA)",
        ],
        "client_heading": "ÉTABLISSEMENT / ORGANISME PAYEUR",
        "client_fallback": "Établissement scolaire",
        "tax_id_label": "SIRET / IDE / TVA : {val}",
        "contact_label": "Contact : {val}",
        "order_ref_label": "Réf. interne / Engagement : {val}",
        "requester_label": "Devis demandé par : {val}",
        "subject": "Objet : Licence annuelle « Pack Établissement » ({seats} classes / enseignants)",
        "col_desc": "  Désignation",
        "col_qty": "Quantité",
        "col_unit": "Prix unit. HT ({sym})",
        "col_total": "Total HT ({sym})",
        "item_title": "Pack Établissement Livres en Classe — Abonnement annuel (12 mois)",
        "item_desc": (
            "Accès Premium illimité par classe : élèves, livres et scans ISBN illimités, "
            "exports Excel, planches d'étiquettes & codes-barres, archives d'années scolaires.\n"
            "Inclus : espace de gestion centralisé pour la direction (attribution et libération "
            "instantanée des licences lors des remplacements/mutations) et transfert de bibliothèque "
            "de classe en 1 clic."
        ),
        "qty_label": "{seats} classes",
        "subtotal": "Sous-total Hors Taxes (HT)",
        "vat_line": "TVA (0 % — Exonéré)",
        "total_net": "TOTAL NET À PAYER",
        "terms_heading": "Conditions de règlement, fiscalité & conformité",
        "terms_body": (
            "• Mention fiscale : {tax_notice}\n"
            "• Modalités de paiement : Règlement annuel par virement bancaire SEPA (IBAN dédié fourni sur la "
            "facture officielle Stripe), mandat administratif (mairie / coopérative OCCE / Sou des écoles) ou "
            "carte bancaire d'établissement. Échéance à 30 jours net.\n"
            "• Accès anticipé immédiat (30 jours) : Dès validation de la commande en ligne sur "
            "https://livresenclasse.com/ecole/commander, l'établissement et ses licences sont débloqués "
            "immédiatement pendant 30 jours le temps du traitement comptable, puis prolongés pour 365 jours "
            "à réception du virement. Zéro reconduction tacite pour les factures administratives.\n"
            "• Protection des données (RGPD / nLPD) : Données hébergées en Europe / Suisse, aucune revente de "
            "données ni publicité, pseudonymisation des élèves acceptée, sauvegardes chiffrées quotidiennes. "
            "Accord DPA téléchargeable sur https://livresenclasse.com/ecole/dpa."
        ),
        "sig_heading": "BON POUR ACCORD — VALIDATION PAR LA DIRECTION / MAIRIE / COOPÉRATIVE",
        "sig_date_place": "Date : ____ / ____ / 20____      Lieu : _______________________",
        "sig_stamp": "Signature et cachet de l'établissement :",
        "sig_name": "Nom et qualité du signataire : _______________________________",
        "sig_note": "Mention manuscrite « Bon pour accord » — Ou activez directement en ligne sur livresenclasse.com/ecole/commander",
    },
    "en": {
        "doc_title": "Quote / Purchase Order",
        "tagline": "School & classroom library management",
        "banner": "QUOTE / PURCHASE ORDER",
        "ref_prefix": "QUO",
        "ref_label": "Reference: {ref}",
        "issued_valid": "Issued on {issued}  •  Valid until {valid}",
        "provider_heading": "PROVIDER / PUBLISHER",
        "provider_lines": [
            "Independent educational software publisher",
            "Canton of Vaud, Switzerland",
            "Email: livresenclasse@gmail.com",
            "Web: https://livresenclasse.com",
            "VAT status: Exempt (Art. 10 Swiss VAT Act)",
        ],
        "client_heading": "SCHOOL / PAYING ORGANIZATION",
        "client_fallback": "School / District",
        "tax_id_label": "Tax ID / VAT / IDE: {val}",
        "contact_label": "Contact: {val}",
        "order_ref_label": "PO / Internal Ref.: {val}",
        "requester_label": "Quote requested by: {val}",
        "subject": "Subject: Annual \"School Pack\" License ({seats} classes / teachers)",
        "col_desc": "  Description",
        "col_qty": "Qty",
        "col_unit": "Unit excl. VAT ({sym})",
        "col_total": "Total excl. VAT ({sym})",
        "item_title": "Livres en Classe School Pack — Annual subscription (12 months)",
        "item_desc": (
            "Unlimited Premium access per class: unlimited students, books & ISBN barcode scans, "
            "Excel exports, printable barcode & bin label sheets, and school-year archives.\n"
            "Included: centralized principal/admin dashboard (instant seat assignment and release "
            "for teacher turnover) and 1-click class library handover without transferring student data."
        ),
        "qty_label": "{seats} classes",
        "subtotal": "Subtotal (excl. VAT)",
        "vat_line": "VAT (0% — Exempt)",
        "total_net": "TOTAL NET DUE",
        "terms_heading": "Payment terms, tax notice & compliance",
        "terms_body": (
            "• Tax notice: {tax_notice}\n"
            "• Payment methods: Annual payment via SEPA bank transfer (dedicated IBAN on the official "
            "Stripe invoice), municipal/school purchase order, or institutional credit card. Net 30 days.\n"
            "• Immediate 30-day early access: Once submitted online at "
            "https://livresenclasse.com/en/school/order, your school and all seats unlock immediately "
            "for 30 days while accounting processes payment, then extend to 365 days upon receipt. "
            "No automatic renewal on administrative invoices.\n"
            "• Data protection (GDPR / Swiss FADP): Hosted in Europe / Switzerland, zero data resale "
            "or advertising, student pseudonymization supported, daily encrypted backups. "
            "DPA available at https://livresenclasse.com/en/school/dpa."
        ),
        "sig_heading": "APPROVED FOR ORDER — PRINCIPAL / MUNICIPALITY / SCHOOL BOARD",
        "sig_date_place": "Date: ____ / ____ / 20____      Place: _______________________",
        "sig_stamp": "Authorized signature & school stamp:",
        "sig_name": "Signatory name & title: _____________________________________",
        "sig_note": "Handwritten approval — Or activate immediately online at livresenclasse.com/en/school/order",
    },
    "de": {
        "doc_title": "Offerte / Bestellschein",
        "tagline": "Schul- und Klassenbibliotheksverwaltung",
        "banner": "OFFERTE / BESTELLSCHEIN",
        "ref_prefix": "OFF",
        "ref_label": "Referenz: {ref}",
        "issued_valid": "Ausgestellt am {issued}  •  Gültig bis {valid}",
        "provider_heading": "ANBIETER / HERAUSGEBER",
        "provider_lines": [
            "Unabhängiger Anbieter für Bildungssoftware",
            "Kanton Waadt, Schweiz",
            "E-Mail: livresenclasse@gmail.com",
            "Web: https://livresenclasse.com",
            "MwSt.-Status: Befreit (Art. 10 Schweizer MWSTG)",
        ],
        "client_heading": "SCHULE / RECHNUNGSEMPFÄNGER",
        "client_fallback": "Schule / Schulgemeinde",
        "tax_id_label": "UID / MwSt. / USt-IdNr.: {val}",
        "contact_label": "Kontakt: {val}",
        "order_ref_label": "Interne Ref. / Bestellnr.: {val}",
        "requester_label": "Offerte angefordert von: {val}",
        "subject": "Betreff: Jahreslizenz «Schulpaket» ({seats} Klassen / Lehrpersonen)",
        "col_desc": "  Bezeichnung",
        "col_qty": "Menge",
        "col_unit": "Einzelpr. exkl. ({sym})",
        "col_total": "Gesamt exkl. ({sym})",
        "item_title": "Livres en Classe Schulpaket — Jahresabonnement (12 Monate)",
        "item_desc": (
            "Unbegrenzter Premium-Zugang pro Klasse: unbegrenzte Schüler, Bücher & ISBN-Scans, "
            "Excel-Exporte, druckbare Barcode- & Etikettenbögen sowie Schuljahresarchive.\n"
            "Inklusive: zentrales Verwaltungsportal für Schulleitung/Gemeinde (sofortige Zuweisung "
            "und Freigabe bei Lehrpersonenwechsel) und 1-Klick-Übergabe der Klassenbibliothek."
        ),
        "qty_label": "{seats} Klassen",
        "subtotal": "Zwischensumme (exkl. MwSt.)",
        "vat_line": "MwSt. (0 % — Befreit)",
        "total_net": "GESAMTBETRAG NETTO",
        "terms_heading": "Zahlungsbedingungen, Steuerhinweis & Datenschutz",
        "terms_body": (
            "• Steuerhinweis: {tax_notice}\n"
            "• Zahlungsarten: Jährliche Zahlung per Banküberweisung / SEPA (dedizierte IBAN auf der "
            "offiziellen Stripe-Rechnung), Gemeinderechnung oder Schulkarte. Zahlungsziel 30 Tage netto.\n"
            "• Sofortiger Vorabzugang (30 Tage): Nach Online-Bestellung unter "
            "https://livresenclasse.com/de/schule/bestellen werden alle Lizenzen sofort für 30 Tage "
            "freigeschaltet und nach Zahlungseingang auf 365 Tage verlängert. Keine automatische "
            "Verlängerung bei Verwaltungsrechnungen.\n"
            "• Datenschutz (DSGVO / Schweizer DSG): Hosting in Europa / Schweiz, kein Datenverkauf "
            "und keine Werbung, Pseudonymisierung möglich, tägliche verschlüsselte Backups. "
            "AVV abrufbar unter https://livresenclasse.com/de/schule/avv."
        ),
        "sig_heading": "GUT ZUR AUSFÜHRUNG — SCHULLEITUNG / GEMEINDE / SCHULBEHÖRDE",
        "sig_date_place": "Datum: ____ / ____ / 20____     Ort: ________________________",
        "sig_stamp": "Unterschrift und Schulstempel:",
        "sig_name": "Name und Funktion: __________________________________________",
        "sig_note": "Vermerk «Gut zur Ausführung» — Oder direkt online aktivieren unter livresenclasse.com/de/schule/bestellen",
    },
}

_DPA_I18N = {
    "fr": {
        "doc_title": "Accord de Sous-Traitance (DPA)",
        "doc_ref": "DPA-RGPD-nLPD-v1",
        "title": "ACCORD DE SOUS-TRAITANCE DES DONNÉES (DPA)",
        "subtitle": "Conforme au RGPD (Règlement UE 2016/679, art. 28) et à la loi fédérale suisse sur la protection des données (nLPD, art. 9)",
        "summary_heading": "SYNTHÈSE DES GARANTIES INSTITUTIONNELLES LIVRES EN CLASSE",
        "summary_body": (
            "• Données hébergées exclusivement en Europe / Suisse  •  Zéro revente de données d'élèves, zéro publicité, zéro profilage\n"
            "• Prénoms d'élèves pseudonymisables (ou initiales) acceptés  •  Sauvegardes chiffrées quotidiennes automatiques\n"
            "• Chiffrement TLS/HTTPS en transit et export/suppression intégrale des données en 1 clic."
        ),
        "country_fallback": "FR/CH/BE",
        "sections": [
            (
                "1. Parties à l'accord",
                ("Responsable de traitement (l'Établissement / la Commune) : {school_label} — "
                "{addr_label} ({country_label})\n"
                "Sous-traitant : Robin Forestier — Éditeur indépendant de « Livres en Classe », "
                "Canton de Vaud, Suisse — Contact DPO / Protection des données : livresenclasse@gmail.com"),
            ),
            (
                "2. Objet, durée et finalité du traitement",
                ("Le présent accord encadre le traitement de données personnelles réalisé par le Sous-traitant "
                "pour le compte du Responsable de traitement dans le cadre de l'application SaaS « Livres en Classe » "
                "(catalogue de livres, gestion des prêts/retours, statistiques de lecture et impressions d'étiquettes). "
                "Il prend effet dès la création d'un compte ou l'activation d'un Pack Établissement pour toute la durée du service."),
            ),
            (
                "3. Catégories de données traitées et principe de minimisation",
                ("• Comptes enseignants / direction : nom d'affichage, e-mail professionnel, mot de passe haché (PBKDF2-SHA256), langue.\n"
                "• Élèves (minimisation stricte) : prénom et nom (ou initiales / pseudonymes choisis par l'enseignant), dates d'emprunt et de retour.\n"
                "• Aucune donnée sensible (art. 9 RGPD / art. 5 nLPD : santé, notes, date de naissance, adresse ou coordonnées familiales) n'est collectée."),
            ),
            (
                "4. Hébergement, souveraineté et absence d'exploitation commerciale",
                ("• La plateforme est exploitée directement par l'Éditeur sur un serveur privé dédié situé en Suisse (Canton de Vaud), "
                "avec sauvegardes quotidiennes chiffrées hors site chez Oracle Cloud Infrastructure (région Zurich, Suisse).\n"
                "• Le Sous-traitant s'interdit toute vente, location, cession ou partage des données d'élèves ou d'enseignants à des fins commerciales, "
                "publicitaires ou de profilage. Aucun traceur publicitaire tiers n'est intégré dans l'espace connecté."),
            ),
            (
                "5. Mesures techniques et organisationnelles de sécurité (art. 32 RGPD / art. 8 nLPD)",
                ("• Chiffrement systématique en transit (HTTPS / TLS avec HSTS), protection CSRF, cookies HttpOnly/Secure/SameSite.\n"
                "• Isolation logique stricte par compte enseignant et sauvegardes chiffrées quotidiennes automatiques.\n"
                "• Lors d'un transfert de bibliothèque de classe entre collègues, seuls les livres et étiquettes/bacs sont transférés ; "
                "aucune donnée personnelle d'élève ne transite entre comptes enseignants."),
            ),
            (
                "6. Sous-traitants ultérieurs",
                ("• Sauvegardes chiffrées : Oracle Cloud Infrastructure — région Zurich, Suisse (eu-zurich-1).\n"
                "• Facturation (Stripe Payments Europe, Ltd.) & e-mails transactionnels (Google / Gmail SMTP, DPF & CCT) : zéro accès aux données d'élèves.\n"
                "• Enrichissement bibliographique (Google Books, BnF, OpenLibrary) : seuls les numéros ISBN sont transmis (zéro donnée personnelle)."),
            ),
            (
                "7. Droits des personnes, notification de violation et fin de contrat",
                ("• Portabilité & effacement : export Excel (.xlsx) et suppression définitive du compte et des élèves en 1 clic depuis les Réglages.\n"
                "• Notification de violation : information par e-mail du Responsable de traitement sous 72 heures maximum.\n"
                "• Fin de contrat : effacement définitif de l'ensemble des données personnelles (élèves, prêts, comptes) sur clôture ou demande à livresenclasse@gmail.com."),
            ),
        ],
        "sig_left_title": "Pour le Sous-traitant (Livres en Classe)",
        "sig_left_name": "Robin Forestier — Éditeur",
        "sig_left_date": "Date : {date} (Canton de Vaud, Suisse)",
        "sig_left_signed": "Signé électroniquement — Robin Forestier",
        "sig_right_title": "Pour le Responsable de traitement (Établissement)",
        "sig_right_name": "Nom et fonction : ___________________________",
        "sig_right_date": "Date : ____ / ____ / 20____",
        "sig_right_stamp": "Signature & cachet :",
    },
    "en": {
        "doc_title": "Data Processing Agreement (DPA)",
        "doc_ref": "DPA-GDPR-FADP-v1",
        "title": "DATA PROCESSING AGREEMENT (DPA)",
        "subtitle": "Compliant with GDPR (EU Regulation 2016/679, Art. 28) and the Swiss Federal Act on Data Protection (FADP, Art. 9)",
        "summary_heading": "SUMMARY OF LIVRES EN CLASSE INSTITUTIONAL GUARANTEES",
        "summary_body": (
            "• Data hosted exclusively in Europe / Switzerland  •  Zero resale of student data, zero advertising, zero profiling\n"
            "• Student pseudonymization (or initials) fully supported  •  Automated daily encrypted backups\n"
            "• TLS/HTTPS encryption in transit and 1-click full data export or permanent deletion."
        ),
        "country_fallback": "EU/CH/UK",
        "sections": [
            (
                "1. Parties to the Agreement",
                ("Data Controller (School / Municipality / District): {school_label} — "
                "{addr_label} ({country_label})\n"
                "Data Processor: Robin Forestier — Independent publisher of \"Livres en Classe\", "
                "Canton of Vaud, Switzerland — Data Protection Contact: livresenclasse@gmail.com"),
            ),
            (
                "2. Subject Matter, Duration and Purpose of Processing",
                ("This Agreement governs the processing of personal data performed by the Processor "
                "on behalf of the Controller within the \"Livres en Classe\" SaaS application "
                "(book catalog, loan/return tracking, reading statistics, and barcode label printing). "
                "It remains in force from account creation or School Pack activation for the full duration of the service."),
            ),
            (
                "3. Categories of Data Processed and Data Minimization",
                ("• Teacher / administrator accounts: display name, professional email, hashed password (PBKDF2-SHA256), language.\n"
                "• Students (strict minimization): first and last name (or initials / pseudonyms chosen by the teacher), loan and return dates.\n"
                "• No special-category data (Art. 9 GDPR / Art. 5 FADP: health, grades, date of birth, home address or family contacts) is collected."),
            ),
            (
                "4. Hosting, Sovereignty and No Commercial Exploitation",
                ("• The application and active database run on dedicated private infrastructure operated directly by the Publisher in Switzerland "
                "(Canton of Vaud), with automated daily encrypted off-site backups on Oracle Cloud Infrastructure (Zurich region, Switzerland).\n"
                "• The Processor strictly refrains from selling, renting, sharing or using student or teacher data for commercial, "
                "advertising or profiling purposes. No third-party ad trackers are loaded inside the authenticated application."),
            ),
            (
                "5. Technical and Organizational Security Measures (Art. 32 GDPR / Art. 8 FADP)",
                ("• Mandatory encryption in transit (HTTPS / TLS with HSTS), CSRF protection, HttpOnly/Secure/SameSite cookies.\n"
                "• Strict logical tenant isolation per teacher account and automated daily encrypted backups.\n"
                "• During a classroom library handover between colleagues, only books and shelf labels are transferred; "
                "no student personal data ever moves between teacher accounts."),
            ),
            (
                "6. Sub-processors",
                ("• Encrypted off-site backups: Oracle Cloud Infrastructure — Zurich region, Switzerland (eu-zurich-1).\n"
                "• Billing (Stripe Payments Europe, Ltd.) & transactional emails (Google / Gmail SMTP, DPF & SCCs): zero access to student data.\n"
                "• Book metadata lookup (Google Books, BnF, OpenLibrary): only ISBN numbers are transmitted (zero personal data)."),
            ),
            (
                "7. Data Subject Rights, Breach Notification and End of Contract",
                ("• Portability & erasure: 1-click Excel (.xlsx) export and permanent deletion of account and student data from Settings.\n"
                "• Breach notification: email notification to the Controller within 72 hours maximum.\n"
                "• Termination: permanent erasure of all personal data (students, loans, accounts) upon closure or request to livresenclasse@gmail.com."),
            ),
        ],
        "sig_left_title": "For the Data Processor (Livres en Classe)",
        "sig_left_name": "Robin Forestier — Publisher",
        "sig_left_date": "Date: {date} (Canton of Vaud, Switzerland)",
        "sig_left_signed": "Electronically signed — Robin Forestier",
        "sig_right_title": "For the Data Controller (School / District)",
        "sig_right_name": "Name & title: _______________________________",
        "sig_right_date": "Date: ____ / ____ / 20____",
        "sig_right_stamp": "Signature & stamp:",
    },
    "de": {
        "doc_title": "Auftragsverarbeitungsvertrag (AVV)",
        "doc_ref": "AVV-DSGVO-DSG-v1",
        "title": "AUFTRAGSVERARBEITUNGSVERTRAG (AVV / DPA)",
        "subtitle": "Konform mit der DSGVO (EU-Verordnung 2016/679, Art. 28) und dem Schweizer Datenschutzgesetz (DSG, Art. 9)",
        "summary_heading": "ZUSAMMENFASSUNG DER INSTITUTIONELLEN GARANTIEN LIVRES EN CLASSE",
        "summary_body": (
            "• Hosting ausschliesslich in Europa / Schweiz  •  Kein Verkauf von Schülerdaten, keine Werbung, kein Profiling\n"
            "• Pseudonymisierung (oder Initialen) vollständig unterstützt  •  Automatische tägliche verschlüsselte Backups\n"
            "• TLS/HTTPS-Verschlüsselung bei der Übertragung sowie 1-Klick-Datenexport und -Löschung."
        ),
        "country_fallback": "CH/DE/AT",
        "sections": [
            (
                "1. Vertragsparteien",
                ("Verantwortlicher (Schule / Schulgemeinde): {school_label} — "
                "{addr_label} ({country_label})\n"
                "Auftragsverarbeiter: Robin Forestier — Unabhängiger Herausgeber von «Livres en Classe», "
                "Kanton Waadt, Schweiz — Datenschutzkontakt: livresenclasse@gmail.com"),
            ),
            (
                "2. Gegenstand, Dauer und Zweck der Verarbeitung",
                ("Dieser Vertrag regelt die Verarbeitung personenbezogener Daten durch den Auftragsverarbeiter "
                "im Auftrag des Verantwortlichen im Rahmen der Webanwendung «Livres en Classe» "
                "(Buchkatalog, Ausleih-/Rückgabeverwaltung, Lesestatistiken und Etikettendruck). "
                "Er gilt ab Kontoerstellung bzw. Aktivierung eines Schulpakets für die gesamte Nutzungsdauer."),
            ),
            (
                "3. Kategorien verarbeiteter Daten und Datenminimierung",
                ("• Lehrpersonen- / Leitungskonten: Anzeigename, dienstliche E-Mail, gehashtes Passwort (PBKDF2-SHA256), Sprache.\n"
                "• Schüler (strikte Minimierung): Vor- und Nachname (oder Initialen / Pseudonyme), Ausleih- und Rückgabedaten.\n"
                "• Es werden keine besonders schützenswerten Daten (Art. 9 DSGVO / Art. 5 DSG: Gesundheit, Noten, Geburtsdatum, Wohnadresse) erhoben."),
            ),
            (
                "4. Hosting, Datensouveränität und Ausschluss kommerzieller Nutzung",
                ("• Anwendung und Datenbank werden direkt vom Herausgeber auf eigener privater Infrastruktur in der Schweiz (Kanton Waadt) betrieben, "
                "mit täglichen verschlüsselten Offsite-Backups bei Oracle Cloud Infrastructure (Region Zürich, Schweiz).\n"
                "• Verkauf, Vermietung, Weitergabe oder Nutzung von Schüler- oder Lehrpersonendaten zu Werbe- oder Profilingzwecken "
                "sind strikt ausgeschlossen. Im angemeldeten Bereich werden keine Werbe-Tracker eingesetzt."),
            ),
            (
                "5. Technische und organisatorische Sicherheitsmassnahmen (Art. 32 DSGVO / Art. 8 DSG)",
                ("• Durchgängige Transportverschlüsselung (HTTPS / TLS mit HSTS), CSRF-Schutz, HttpOnly/Secure/SameSite-Cookies.\n"
                "• Strikte logische Mandantentrennung pro Lehrpersonenkonto und tägliche verschlüsselte Backups.\n"
                "• Bei der Übergabe einer Klassenbibliothek werden nur Bücher und Etiketten übertragen; "
                "personenbezogene Schülerdaten wechseln niemals das Konto."),
            ),
            (
                "6. Unterauftragsverarbeiter",
                ("• Verschlüsselte Offsite-Backups: Oracle Cloud Infrastructure — Region Zürich, Schweiz (eu-zurich-1).\n"
                "• Abrechnung (Stripe Payments Europe, Ltd.) & Transaktions-E-Mails (Google / Gmail SMTP, DPF & SCC): kein Zugriff auf Schülerdaten.\n"
                "• Buchmetadaten (Google Books, BnF, OpenLibrary): es werden ausschliesslich ISBN-Nummern übermittelt (keine Personendaten)."),
            ),
            (
                "7. Betroffenenrechte, Meldepflicht und Vertragsende",
                ("• Datenübertragbarkeit & Löschung: 1-Klick-Excel-Export (.xlsx) und vollständige Kontolöschung in den Einstellungen.\n"
                "• Meldepflicht bei Datenschutzverletzungen: Benachrichtigung per E-Mail an den Verantwortlichen innert maximal 72 Stunden.\n"
                "• Vertragsende: endgültige Löschung aller personenbezogenen Daten bei Kontoschliessung oder Anfrage an livresenclasse@gmail.com."),
            ),
        ],
        "sig_left_title": "Für den Auftragsverarbeiter (Livres en Classe)",
        "sig_left_name": "Robin Forestier — Herausgeber",
        "sig_left_date": "Datum: {date} (Kanton Waadt, Schweiz)",
        "sig_left_signed": "Elektronisch unterzeichnet — Robin Forestier",
        "sig_right_title": "Für den Verantwortlichen (Schule / Gemeinde)",
        "sig_right_name": "Name und Funktion: __________________________",
        "sig_right_date": "Datum: ____ / ____ / 20____",
        "sig_right_stamp": "Unterschrift & Stempel:",
    },
}


class _InstitutionalPDF(FPDF):
    """Classe de base FPDF configurée avec police Unicode Carlito et pied de page institutionnel."""

    def __init__(self, doc_title: str, doc_ref: str = "", lang: str = "fr"):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.doc_title = doc_title
        self.doc_ref = doc_ref
        self.lang = normalize_pdf_lang(lang)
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
        ft = _FOOTER_I18N[self.lang]
        self.set_y(-13)
        self.set_draw_color(*BORDER_RGB)
        self.line(15, self.get_y(), 195, self.get_y())
        self.ln(2)
        self.set_text_color(*MUTED_RGB)
        self.font("", 7.5)
        left_text = ft["origin"]
        if self.doc_ref:
            left_text = f"{self.doc_ref} — {left_text}"
        self.cell(150, 5, left_text, align="L")
        self.cell(30, 5, f"{ft['page']} {self.page_no()}/{{nb}}", align="R")


def _clean_text(value: str | None, fallback: str = "") -> str:
    if not value:
        return fallback
    return " ".join(str(value).replace("\r", "\n").split())


def _clean_multiline(value: str | None, fallback: str = "") -> str:
    if not value:
        return fallback
    lines = [line.strip() for line in str(value).replace("\r", "").split("\n")]
    return "\n".join(line for line in lines if line)


def _format_pdf_date(dt: datetime, lang: str) -> str:
    if lang == "de":
        return dt.strftime("%d.%m.%Y")
    if lang == "en":
        return dt.strftime("%Y-%m-%d")
    return dt.strftime("%d/%m/%Y")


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
    lang: str = "fr",
) -> bytes:
    """
    Génère un Devis / Bon de commande officiel PDF (A4) pour un Pack Établissement
    dans la langue demandée ('fr', 'en' ou 'de').
    """
    safe_lang = normalize_pdf_lang(lang)
    t = _QUOTE_I18N[safe_lang]

    safe_seats = max(SCHOOL_MIN_SEATS, int(seats))
    curr = "EUR" if str(currency).upper() == "EUR" else "CHF"
    curr_symbol = "€" if curr == "EUR" else "CHF"
    unit_price = get_school_seat_price(curr)
    total_price = get_school_total_price(safe_seats, curr)

    now = datetime.now(UTC)
    valid_until = now + timedelta(days=60)
    ref = (
        quote_number
        or f"{t['ref_prefix']}-{now.strftime('%Y%m%d')}-{secrets.token_hex(2).upper()}"
    )

    pdf = _InstitutionalPDF(doc_title=t["doc_title"], doc_ref=ref, lang=safe_lang)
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
    pdf.line_cell(90, 5, t["tagline"])

    # Bloc titre à droite
    pdf.set_xy(120, y_top)
    pdf.set_fill_color(*PRIMARY_RGB)
    pdf.set_text_color(255, 255, 255)
    pdf.font("B", 11.5)
    pdf.line_cell(75, 8.5, t["banner"], align="C", fill=True)
    pdf.set_x(120)
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9)
    pdf.line_cell(75, 5.5, t["ref_label"].format(ref=ref), align="R")
    pdf.set_x(120)
    pdf.font("", 8.5)
    pdf.set_text_color(*MUTED_RGB)
    pdf.line_cell(
        75,
        4.5,
        t["issued_valid"].format(
            issued=_format_pdf_date(now, safe_lang),
            valid=_format_pdf_date(valid_until, safe_lang),
        ),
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
    pdf.line_cell(80, 5, t["provider_heading"])
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9.5)
    pdf.set_x(18)
    pdf.line_cell(80, 5, "Robin Forestier — Livres en Classe")
    pdf.font("", 8.5)
    publisher_addr = _clean_text(os.getenv("PUBLISHER_ADDRESS", ""))
    provider_lines = list(t["provider_lines"])
    if publisher_addr and len(provider_lines) >= 2:
        provider_lines[1] = publisher_addr[:58]
    for line in provider_lines:
        pdf.set_x(18)
        pdf.line_cell(80, 4.4, line)

    # Établissement destinataire
    pdf.set_fill_color(255, 255, 255)
    pdf.rect(105, box_y, 90, box_h, style="DF")
    pdf.set_xy(108, box_y + 3)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 9)
    pdf.line_cell(84, 5, t["client_heading"])
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9.5)
    pdf.set_x(108)
    pdf.line_cell(84, 5, _clean_text(school_name, t["client_fallback"])[:60])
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
        dest_lines.append(t["tax_id_label"].format(val=_clean_text(siret_or_tax_id)[:40]))
    if contact_name or contact_email:
        contact_str = " — ".join(
            p for p in [_clean_text(contact_name), _clean_text(contact_email)] if p
        )
        dest_lines.append(t["contact_label"].format(val=contact_str[:55]))
    if order_reference:
        dest_lines.append(
            t["order_ref_label"].format(val=_clean_text(order_reference)[:40])
        )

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
        pdf.line_cell(180, 5, t["requester_label"].format(val=req_str))
        pdf.ln(2)

    # --- Objet ---
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 10.5)
    pdf.line_cell(180, 6, t["subject"].format(seats=safe_seats))
    pdf.ln(2)

    # --- Tableau des prestations ---
    pdf.set_fill_color(*DARK_BLUE_RGB)
    pdf.set_text_color(255, 255, 255)
    pdf.font("B", 8.8)
    pdf.cell(102, 8, t["col_desc"], border=1, fill=True)
    pdf.cell(22, 8, t["col_qty"], border=1, align="C", fill=True)
    pdf.cell(28, 8, t["col_unit"].format(sym=curr_symbol), border=1, align="R", fill=True)
    pdf.cell(28, 8, t["col_total"].format(sym=curr_symbol), border=1, align="R", fill=True)
    pdf.ln()

    # Ligne principale
    row_y = pdf.get_y()
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9.5)
    pdf.set_xy(17, row_y + 2.5)
    pdf.multi_cell(98, 4.6, t["item_title"], align="L")
    pdf.set_x(17)
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 8.3)
    pdf.multi_cell(98, 4.1, t["item_desc"], align="L")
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
    pdf.cell(22, 6, t["qty_label"].format(seats=safe_seats), align="C")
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
    pdf.cell(47, 6, t["subtotal"], align="R")
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9.5)
    pdf.line_cell(28, 6, f"{total_price:.2f} {curr_symbol}", align="R")

    pdf.set_x(tot_x)
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 9)
    pdf.cell(47, 6, t["vat_line"], align="R")
    pdf.set_text_color(*TEXT_RGB)
    pdf.line_cell(28, 6, f"0.00 {curr_symbol}", align="R")

    pdf.set_x(tot_x)
    pdf.set_fill_color(*LIGHT_BG_RGB)
    pdf.set_draw_color(*PRIMARY_RGB)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 10.5)
    pdf.cell(47, 8.5, t["total_net"], border="LTB", align="R", fill=True)
    pdf.line_cell(
        28, 8.5, f"{total_price:.2f} {curr_symbol}", border="RTB", align="R", fill=True
    )

    pdf.ln(3.5)

    # --- Mention fiscale & Conditions de règlement ---
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(*BORDER_RGB)
    tax_notice = _localized_tax_notice(curr, safe_lang)
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("B", 9)
    pdf.line_cell(180, 5.2, t["terms_heading"])
    pdf.font("", 8.2)
    pdf.set_text_color(*MUTED_RGB)
    pdf.multi_cell(
        180,
        4.15,
        t["terms_body"].format(tax_notice=tax_notice),
        align="L",
    )

    pdf.ln(4.5)

    # --- Cadre Bon pour accord / Signature ---
    sig_y = pdf.get_y()
    if sig_y > 238:
        pdf.add_page()
        sig_y = pdf.get_y()
    sig_h = 36
    pdf.set_draw_color(*BORDER_RGB)
    pdf.set_fill_color(255, 255, 255)
    pdf.rect(15, sig_y, 180, sig_h, style="DF")

    pdf.set_xy(19, sig_y + 3)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 9)
    pdf.line_cell(172, 5, t["sig_heading"])
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 8.3)
    pdf.set_x(19)
    pdf.cell(85, 5.5, t["sig_date_place"])
    pdf.line_cell(87, 5.5, t["sig_stamp"])
    pdf.set_x(19)
    pdf.line_cell(85, 5.5, t["sig_name"])
    pdf.set_x(19)
    pdf.font("I", 7.9)
    pdf.cell(172, 5, t["sig_note"])

    return bytes(pdf.output())


def generate_dpa_pdf(
    school_name: str = "",
    school_address: str = "",
    country: str = "FR",
    lang: str = "fr",
) -> bytes:
    """
    Génère l'Accord de Sous-Traitance des Données Personnelles (DPA / AVV) au format PDF (A4),
    conforme au RGPD (UE 2016/679, art. 28) et à la nLPD / DSG suisse (art. 9),
    dans la langue demandée ('fr', 'en' ou 'de').
    """
    safe_lang = normalize_pdf_lang(lang)
    t = _DPA_I18N[safe_lang]

    now = datetime.now(UTC)
    pdf = _InstitutionalPDF(
        doc_title=t["doc_title"],
        doc_ref=t["doc_ref"],
        lang=safe_lang,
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
    pdf.font("B", 13.5)
    pdf.line_cell(160, 6.2, t["title"])
    pdf.set_x(31)
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 8.8)
    pdf.line_cell(160, 5, t["subtitle"])
    pdf.ln(4.5)

    # --- Encadré garanties clés ---
    pdf.set_fill_color(239, 246, 255)
    pdf.set_draw_color(*PRIMARY_RGB)
    box_y = pdf.get_y()
    pdf.rect(15, box_y, 180, 19.5, style="DF")
    pdf.set_xy(19, box_y + 2)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 8.5)
    pdf.line_cell(172, 4.4, t["summary_heading"])
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("", 7.9)
    pdf.set_x(19)
    pdf.multi_cell(172, 3.85, t["summary_body"], align="L")
    pdf.set_y(box_y + 21.8)

    # --- Sections ---
    def section_title(title: str) -> None:
        pdf.ln(1.3)
        pdf.set_text_color(*DARK_BLUE_RGB)
        pdf.font("B", 9.1)
        pdf.line_cell(180, 4.8, title)
        pdf.set_text_color(*TEXT_RGB)
        pdf.font("", 8.0)

    school_label = _clean_text(
        school_name, "________________________________________________________"
    )
    addr_label = _clean_text(
        school_address, "________________________________________________________"
    )
    country_label = _clean_text(country, t["country_fallback"])

    for sec_title, sec_body in t["sections"]:
        section_title(sec_title)
        pdf.multi_cell(
            180,
            3.85,
            sec_body.format(
                school_label=school_label,
                addr_label=addr_label,
                country_label=country_label,
            ),
            align="L",
        )

    pdf.ln(3.2)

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
    pdf.font("B", 8.7)
    pdf.line_cell(82, 5, t["sig_left_title"])
    pdf.set_text_color(*TEXT_RGB)
    pdf.font("", 8.2)
    pdf.set_x(18)
    pdf.line_cell(82, 4.7, t["sig_left_name"])
    pdf.set_x(18)
    pdf.line_cell(82, 4.7, t["sig_left_date"].format(date=_format_pdf_date(now, safe_lang)))
    pdf.set_x(18)
    pdf.font("I", 8.4)
    pdf.set_text_color(*PRIMARY_RGB)
    pdf.line_cell(82, 9, t["sig_left_signed"])

    # Droite : Responsable de traitement
    pdf.set_xy(110, sig_y + 3)
    pdf.set_text_color(*DARK_BLUE_RGB)
    pdf.font("B", 8.7)
    pdf.line_cell(82, 5, t["sig_right_title"])
    pdf.set_text_color(*MUTED_RGB)
    pdf.font("", 8.2)
    pdf.set_x(110)
    pdf.line_cell(82, 4.7, t["sig_right_name"])
    pdf.set_x(110)
    pdf.line_cell(82, 4.7, t["sig_right_date"])
    pdf.set_x(110)
    pdf.line_cell(82, 6, t["sig_right_stamp"])

    return bytes(pdf.output())
