import pytest

from project import create_app, db


@pytest.fixture
def app():
    app = create_app(
        {
            "TESTING": True,
            "WTF_CSRF_ENABLED": False,
            "LOGIN_DISABLED": False,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SECRET_KEY": "test-key-blog",
        }
    )
    with app.app_context():
        db.create_all()
        yield app
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


def test_blog_index_has_100_classes_card(client):
    """Vérifie que la page index du blog affiche la nouvelle carte d'article dans les 3 langues."""
    # Français
    res_fr = client.get("/fr/blog")
    assert res_fr.status_code == 200
    html_fr = res_fr.get_data(as_text=True)
    assert "/blog/cap-100-classes" in html_fr
    assert "Cap des 100 classes franchi" in html_fr

    # Anglais
    res_en = client.get("/en/blog")
    assert res_en.status_code == 200
    html_en = res_en.get_data(as_text=True)
    assert "/blog/cap-100-classes" in html_en
    assert "Milestone of 100 Classes Reached" in html_en

    # Allemand
    res_de = client.get("/de/blog")
    assert res_de.status_code == 200
    html_de = res_de.get_data(as_text=True)
    assert "/blog/cap-100-classes" in html_de
    assert "Meilenstein von 100 Klassen erreicht" in html_de


def test_cap_100_classes_article_french(client):
    """Vérifie le contenu et le balisage de l'article en français."""
    res = client.get("/fr/blog/cap-100-classes")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    assert "Cap des 100 classes franchi : merci pour votre confiance !" in html
    assert "Robin Forestier" in html
    assert "Créateur de Livres en classe" in html
    assert "+10 000" in html
    assert "~1 000" in html
    assert "+1 000" in html
    assert "membres fondateurs" in html
    assert "maman, enseignante" in html
    assert '"@type": "BlogPosting"' in html


def test_cap_100_classes_article_english(client):
    """Vérifie le contenu et le balisage de l'article en anglais."""
    res = client.get("/en/blog/cap-100-classes")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    assert "Milestone of 100 Classes Reached: Thank You for Your Trust!" in html
    assert "Robin Forestier" in html
    assert "Creator of Livres en classe" in html
    assert "+10,000" in html
    assert "~1,000" in html
    assert "+1,000" in html
    assert "founding members" in html
    assert "elementary school teacher" in html or "mother" in html
    assert '"@type": "BlogPosting"' in html


def test_cap_100_classes_article_german(client):
    """Vérifie le contenu et le balisage de l'article en allemand."""
    res = client.get("/de/blog/cap-100-classes")
    assert res.status_code == 200
    html = res.get_data(as_text=True)

    assert "Meilenstein von 100 Klassen erreicht: Danke für Ihr Vertrauen!" in html
    assert "Robin Forestier" in html
    assert "Gründer von Livres en classe" in html
    assert "+10.000" in html
    assert "~1.000" in html
    assert "+1.000" in html
    assert "Gründungsmitgliedern" in html
    assert "Grundschullehrerin" in html or "Mutter" in html
    assert '"@type": "BlogPosting"' in html


def test_sitemap_contains_cap_100_classes(client):
    """Vérifie que le sitemap liste bien l'article pour chaque langue avec balises hreflang."""
    res = client.get("/sitemap.xml")
    assert res.status_code == 200
    xml = res.get_data(as_text=True)

    assert "https://livresenclasse.com/fr/blog/cap-100-classes" in xml
    assert "https://livresenclasse.com/en/blog/cap-100-classes" in xml
    assert "https://livresenclasse.com/de/blog/cap-100-classes" in xml
    assert (
        'hreflang="fr" href="https://livresenclasse.com/fr/blog/cap-100-classes"' in xml
    )
    assert (
        'hreflang="en" href="https://livresenclasse.com/en/blog/cap-100-classes"' in xml
    )
    assert (
        'hreflang="de" href="https://livresenclasse.com/de/blog/cap-100-classes"' in xml
    )


def test_blog_index_has_archivage_classe_card(client):
    """Vérifie que la page index du blog affiche la carte de l'article sur l'archivage dans les 3 langues."""
    # Français
    res_fr = client.get("/fr/blog")
    assert res_fr.status_code == 200
    html_fr = res_fr.get_data(as_text=True)
    assert "/blog/archivage-classe-fin-annee" in html_fr
    assert "Archiver sa classe en fin d'année" in html_fr

    # Anglais
    res_en = client.get("/en/blog")
    assert res_en.status_code == 200
    html_en = res_en.get_data(as_text=True)
    assert "/blog/archivage-classe-fin-annee" in html_en
    assert "Archiving Your Classroom at the End of the Year" in html_en

    # Allemand
    res_de = client.get("/de/blog")
    assert res_de.status_code == 200
    html_de = res_de.get_data(as_text=True)
    assert "/blog/archivage-classe-fin-annee" in html_de
    assert "Klasse zum Schuljahresende archivieren" in html_de


def test_archivage_classe_article_all_languages(client):
    """Vérifie que l'article sur l'archivage se charge correctement dans les 3 langues avec JSON-LD."""
    # FR
    res_fr = client.get("/fr/blog/archivage-classe-fin-annee")
    assert res_fr.status_code == 200
    html_fr = res_fr.get_data(as_text=True)
    assert (
        "Archiver sa classe en fin d'année : pourquoi c'est bien mieux que de tout supprimer"
        in html_fr
    )
    assert "Robin Forestier" in html_fr
    assert '"@type": "BlogPosting"' in html_fr

    # EN
    res_en = client.get("/en/blog/archivage-classe-fin-annee")
    assert res_en.status_code == 200
    html_en = res_en.get_data(as_text=True)
    assert (
        "Archiving Your Classroom at the End of the Year: Why It Beats Deleting Everything"
        in html_en
    )
    assert "Robin Forestier" in html_en
    assert '"@type": "BlogPosting"' in html_en

    # DE
    res_de = client.get("/de/blog/archivage-classe-fin-annee")
    assert res_de.status_code == 200
    html_de = res_de.get_data(as_text=True)
    assert (
        "Klasse zum Schuljahresende archivieren: Warum es viel besser ist als alles zu löschen"
        in html_de
    )
    assert "Robin Forestier" in html_de
    assert '"@type": "BlogPosting"' in html_de


def test_sitemap_contains_archivage_classe(client):
    """Vérifie que le sitemap contient les URL et alternate hreflang de l'article d'archivage."""
    res = client.get("/sitemap.xml")
    assert res.status_code == 200
    xml = res.get_data(as_text=True)

    assert "https://livresenclasse.com/fr/blog/archivage-classe-fin-annee" in xml
    assert "https://livresenclasse.com/en/blog/archivage-classe-fin-annee" in xml
    assert "https://livresenclasse.com/de/blog/archivage-classe-fin-annee" in xml


def test_enseignants_and_blog_links_integrity(client):
    """Vérifie la cohérence des liens sur /enseignants, les filtres du blog et l'ancre #rallye."""
    res_ens = client.get("/fr/enseignants")
    assert res_ens.status_code == 200
    ens_html = res_ens.get_data(as_text=True)
    assert "suivi-emprunts-livres-eleves" in ens_html
    assert "archivage-classe-fin-annee" in ens_html
    assert "application-scan-code-barre-livre" in ens_html
    assert "logiciel-bcd-ecole" in ens_html
    assert "?home=1#comparatif" in ens_html
    assert "#rallye" in ens_html

    res_blog = client.get("/fr/blog")
    assert res_blog.status_code == 200
    blog_html = res_blog.get_data(as_text=True)
    assert "filterBlog" in blog_html
    assert "data-blog-cat=" in blog_html
    assert "/fr/ressources" in blog_html
    assert "8 min" in blog_html

    for lang in ("fr", "en", "de"):
        art_html = client.get(f"/{lang}/blog/donner-envie-lire").get_data(as_text=True)
        assert 'id="rallye"' in art_html
        assert "/ressources/diplome-de-lecture-a-imprimer" in art_html


def test_blog_index_has_bilan_2026_card(client):
    """Vérifie que l'index du blog affiche la carte du Récap 2026 dans les 3 langues."""
    res_fr = client.get("/fr/blog")
    assert res_fr.status_code == 200
    html_fr = res_fr.get_data(as_text=True)
    assert "/blog/bilan-2026-livres-en-classe" in html_fr
    assert "Récap 2026 de Livres en classe" in html_fr

    res_en = client.get("/en/blog")
    assert res_en.status_code == 200
    html_en = res_en.get_data(as_text=True)
    assert "/blog/bilan-2026-livres-en-classe" in html_en
    assert "2026 Year in Review" in html_en

    res_de = client.get("/de/blog")
    assert res_de.status_code == 200
    html_de = res_de.get_data(as_text=True)
    assert "/blog/bilan-2026-livres-en-classe" in html_de
    assert "Jahresrückblick 2026" in html_de


def test_bilan_2026_article_all_languages(client):
    """Vérifie le contenu, les statistiques 2026 et le JSON-LD en FR / EN / DE."""
    res_fr = client.get("/fr/blog/bilan-2026-livres-en-classe")
    assert res_fr.status_code == 200
    html_fr = res_fr.get_data(as_text=True)
    assert "Récap 2026 de Livres en classe" in html_fr
    assert "154" in html_fr
    assert "3 130" in html_fr
    assert "13 235" in html_fr
    assert "1 401" in html_fr
    assert "Nouvelles histoires drôles" in html_fr
    assert "Max et Lili ont peur des images violentes" in html_fr
    assert "Les Dinosaures" in html_fr
    assert "Robin Forestier" in html_fr
    assert '"@type": "BlogPosting"' in html_fr

    res_en = client.get("/en/blog/bilan-2026-livres-en-classe")
    assert res_en.status_code == 200
    html_en = res_en.get_data(as_text=True)
    assert "2026 Year in Review" in html_en
    assert "3,130" in html_en
    assert "13,235" in html_en
    assert "1,401" in html_en
    assert '"@type": "BlogPosting"' in html_en

    res_de = client.get("/de/blog/bilan-2026-livres-en-classe")
    assert res_de.status_code == 200
    html_de = res_de.get_data(as_text=True)
    assert "Jahresrückblick 2026" in html_de
    assert "3.130" in html_de
    assert "13.235" in html_de
    assert "1.401" in html_de
    assert '"@type": "BlogPosting"' in html_de


def test_sitemap_contains_bilan_2026(client):
    """Vérifie que le sitemap liste le Récap 2026 pour les 3 langues avec hreflang."""
    res = client.get("/sitemap.xml")
    assert res.status_code == 200
    xml = res.get_data(as_text=True)

    for lang in ("fr", "en", "de"):
        url = f"https://livresenclasse.com/{lang}/blog/bilan-2026-livres-en-classe"
        assert url in xml
        assert f'hreflang="{lang}" href="{url}"' in xml
