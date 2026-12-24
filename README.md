# NotebookLM YouTube Pipeline & RAG Local (V5)

Transformez vos chaînes YouTube préférées en **base de connaissances interrogeable (RAG hybride local sur CPU)** et en **packs thématiques prêts pour Google NotebookLM**.

## Nouveautés V5 (Autonome & Partageable)
- **Zéro configuration manuelle** : au premier démarrage, la base SQLite (`data/PIPELINE_V15.db`) et l'index vectoriel local (`minishlab/potion-multilingual-128M` + USearch HNSW + SQLite FTS5) s'initialisent automatiquement (compatible Windows, macOS, Linux et Docker/VPS).
- **Onglet « Chaînes & Capture »** : ajoutez vos URLs YouTube (`@chaine` ou playlist), définissez une famille thématique et un filtre de durée minimale (pour ignorer les clips courts), et lancez la découverte + la génération des packs NotebookLM en 1 clic.
- **Script Tampermonkey Universel v5.0** (installable en 1 clic depuis l'interface web) : récupère dynamiquement sa file via `GET /api/queue`, envoie chaque transcription en temps réel (`POST /api/ingest`, mode SQLite WAL asynchrone `< 2 ms`), et mémorise définitivement les vidéos sans sous-titres (`POST /api/skip`).
- **Modes IA avancés** :
  - **RAG + Sources** (recherche hybride vectorielle + mots-clés `< 50 ms`)
  - **Débat / Consensus d'experts** (compare accords et divergences entre chaînes)
  - **📦 Pack NotebookLM sur mesure** (exporte en 1 clic les transcriptions complètes des meilleures vidéos sur n'importe quel sujet)
  - **Routeur Cascade gratuit** (Groq → Gemini → OpenRouter → Qwen → Ollama local)

---

## Démarrage rapide (3 étapes)

### Option 1 — Local (Windows / macOS / Linux)
1. **Lancer l'application** :
   - **Windows** : double-cliquez sur `start.bat`
   - **macOS / Linux** : `./start.sh`
2. **Ouvrir** http://127.0.0.1:8765 → onglet **Chaînes & Capture** :
   - Ajoutez vos chaînes YouTube (ex. `https://www.youtube.com/@hubermanlab`), puis cliquez **🧩 Installer Tampermonkey Universel v5.0**.
   - Ouvrez YouTube : le panneau flottant charge automatiquement votre file et alimente la base SQLite en direct.
3. **Vectoriser & Interroger** :
   - Onglet **Paramètres & Synchro** → cliquez **Synchroniser les nouvelles vidéos**, choisissez votre LLM (Ollama local ou clé gratuite Groq / Gemini / OpenRouter), puis posez vos questions dans **Interroger** !

### Option 2 — Docker
```bash
cp .env.example .env
# Renseignez RAG_AUTH_TOKEN (et vos clés LLM optionnelles) dans .env
docker compose up -d --build
```
L'interface est protégée par jeton `Bearer` (`RAG_AUTH_TOKEN`) et ne répond que sur l'ordinateur qui l'héberge (http://127.0.0.1:8765). Pour y accéder à distance, placez devant elle un serveur HTTPS (Caddy ou Nginx) : sans lui, le jeton circulerait en clair.

## Avant d'utiliser YouTube
- Les conditions d'utilisation de YouTube limitent l'accès automatisé et la copie de ses contenus. Vérifiez que votre usage est permis, et ne redistribuez pas les transcriptions d'autrui.
- Le pipeline en ligne de commande utilise par défaut les cookies de votre navigateur, donc votre compte Google. Des demandes trop nombreuses peuvent entraîner un blocage temporaire, voire une restriction du compte : gardez un rythme modéré ou utilisez un compte à part.

---

## Utilisation avancée (CLI & Google Drive)
Si un fichier `DATABASE/local-runtime.json` est présent, le pipeline conserve automatiquement vos chemins personnalisés (ex. Google Drive pour les archives/packs + SSD local pour la base SQLite et les vecteurs). Voir [STORAGE_AND_PIPELINE.md](STORAGE_AND_PIPELINE.md) pour la gestion du budget stockage.

```powershell
# Packs thématiques (d'après DATABASE/channel_families.json)
python SCRIPTS/generate_thematic_packs.py

# Indexation vectorielle incrémentale en CLI
python SCRIPTS/vector_rag.py index

# Tests unitaires hors ligne
python -m unittest discover -s SCRIPTS -p "test_*.py" -v
```

> Les cookies, bases personnelles, médias et clés API ne doivent jamais être poussés sur GitHub.

## Licence
Code publié sous [licence MIT](LICENSE). Elle ne couvre ni les vidéos ni leurs transcriptions.
