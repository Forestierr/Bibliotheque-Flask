"""
project/pinterest - Automatisation éditoriale Pinterest multilingue (FR / EN / DE).

Architecture :
- crypto.py           : Chiffrement authentifié des tokens OAuth2 au repos (stdlib).
- catalog.py          : Calendrier éditorial Livres en Classe & créneaux Mercredi/Dimanche.
- gemini_client.py    : Génération de contenu multilingue (FR/EN/DE) et fonds illustrés via Gemini.
- visual_generator.py : Rendu PNG haute résolution (1000x1500, ratio 2:3) en mode Template ou IA Hybride.
- api_client.py       : Client OAuth2 et REST Pinterest API v5 (Sandbox & Production).
- workflow.py         : Orchestration brouillons -> validation humaine -> publication automatique.
"""
