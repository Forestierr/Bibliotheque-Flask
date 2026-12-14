# Automatisation Pinterest multilingue (FR / EN / DE)

Ce guide explique comment activer la publication automatisée sur **Pinterest** en **3 langues (français, anglais, allemand)**, **2 fois par semaine (mercredi et dimanche)**, avec contenu généré par **Google Gemini** et **validation humaine obligatoire** dans `/admin/pinterest`.

---

## 1. Fonctionnement du cycle hebdomadaire

1. **Lundi & Vendredi (48 h avant la publication, configurable)** :
   - Le scheduler intégré (`project/scheduler.py`) choisit le prochain sujet non encore utilisé dans le calendrier éditorial (`project/pinterest/catalog.py`).
   - Il alterne automatiquement les visuels entre **Template graphique / Mockup** (`Pillow`) et **IA Hybride** (illustration sans texte générée par **Gemini/Imagen** + typographie nette posée par `Pillow`).
   - **Gemini** rédige en un seul appel les 3 versions culturellement adaptées (`fr`, `en`, `de`) et crée les 3 visuels `1000 × 1500 px` dans `instance/pinterest_media/`.
   - Une notification **Discord** t'avertit qu'un lot attend ta relecture.
2. **Validation humaine dans `/admin/pinterest`** :
   - Tu vois les 3 épingles côte à côte (aperçu cliquable plein écran, titre, description SEO, URL localisée `/{lang}/...`, tableau cible).
   - Tu peux éditer les textes, changer le style graphique, régénérer une langue avec Gemini, générer un nouveau fond IA ou uploader ta propre image.
   - Tu cliques sur **« Tout approuver & planifier »**.
   - **Garde-fou strict :** aucune épingle au statut `draft` n'est jamais publiée automatiquement.
3. **Mercredi & Dimanche (par défaut 16h00 UTC = 17h CET / 18h CEST)** :
   - Le scheduler publie automatiquement les épingles au statut `approved` via l'**API Pinterest v5** (`image_base64`, compatible avec Authelia sans exposer d'URL privée).
   - Le statut passe à `published` avec le lien direct vers Pinterest et un résumé est envoyé sur Discord.

---

## 2. Configuration étape par étape

### Étape A — Obtenir la clé API Google Gemini
1. Rends-toi sur [Google AI Studio](https://aistudio.google.com/apikey) et crée une clé API.
2. Ajoute dans ton fichier `.env` :
   ```dotenv
   GEMINI_API_KEY='AIza...'
   GEMINI_TEXT_MODEL='gemini-3.5-flash-lite'
   GEMINI_IMAGE_MODEL='gemini-3.1-flash-image'
   ```
   > **Note :** La génération de texte (`gemini-3.5-flash-lite`) fonctionne sur le palier gratuit Google AI Studio. La génération d'images (`gemini-3.1-flash-image`) nécessite l'activation de la facturation Pay-as-you-go sur Google AI Studio ; sans cela (erreur 429), le générateur bascule automatiquement et proprement sur les templates graphiques Pillow.

### Étape B — Publication automatique via les 3 flux RSS natifs *(Recommandé — 0 validation API)*
Le domaine `livresenclasse.com` possède déjà la balise `<meta name="p:domain_verify">` dans `base.html`.
Une fois le domaine revendiqué dans ton compte **Pinterest Business** :
1. Crée tes **3 tableaux** (FR, EN, DE).
2. Va dans **Paramètres Pinterest → Importer du contenu / Créer des épingles en masse → Connecter un flux RSS**.
3. Ajoute les 3 flux (en associant chaque flux à son tableau dédié) :
   - 🇫🇷 `https://livresenclasse.com/pinterest/feed/fr.xml`
   - 🇬🇧 `https://livresenclasse.com/pinterest/feed/en.xml`
   - 🇩🇪 `https://livresenclasse.com/pinterest/feed/de.xml`
4. Fonctionnement automatique :
   - Les brouillons (`draft`) et les lots futurs (`scheduled_for > maintenant`) **n'apparaissent jamais** dans les flux RSS ni sur les routes média.
   - Dès que tu approuves un lot et que son créneau Mercredi/Dimanche est atteint, les 3 épingles apparaissent dans leur flux RSS respectif (avec leur PNG `1000×1500` servi via une URL signée HMAC) et Pinterest les publie automatiquement.

---

### Étape C *(Optionnelle)* — Connexion API Pinterest v5 (OAuth2)
Si ton application Pinterest Developers obtient l'accès **Trial** puis **Standard Access** :
1. Va sur [Pinterest Developers](https://developers.pinterest.com/apps/) et déclare l'URI de redirection :
   ```text
   https://livresenclasse.com/fr/admin/pinterest/oauth/callback
   ```
2. Ajoute dans ton fichier `.env` :
   ```dotenv
   PINTEREST_CLIENT_ID='ton_app_id'
   PINTEREST_CLIENT_SECRET='ton_app_secret'
   PINTEREST_REDIRECT_URI='https://livresenclasse.com/fr/admin/pinterest/oauth/callback'
   # Optionnel : clé dédiée pour chiffrer les tokens OAuth2 en base (sinon SECRET_KEY est utilisée)
   PINTEREST_TOKEN_ENCRYPTION_KEY=''
   # Optionnel : webhook Discord dédié (sinon DISCORD_WEBHOOK_APP_EVENTS est utilisé)
   DISCORD_WEBHOOK_PINTEREST=''
   ```
3. Ouvre `/fr/admin/pinterest` → **API & Réglages** → **Connecter mon compte Pinterest**, synchronise tes 3 tableaux, teste en **Mode Sandbox**, puis décoche **Mode Sandbox** après validation *Standard Access*.

---

## 3. Migration & persistance Docker

1. En production (Docker / serveur), applique la migration Alembic :
   ```bash
   docker exec biblio flask db upgrade
   ```
2. Les visuels générés sont enregistrés dans `instance/pinterest_media/`, qui est automatiquement persisté grâce au montage existant dans `docker-compose.yml` (`./instance:/app/instance`). Aucun volume supplémentaire n'est nécessaire.
