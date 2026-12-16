# NotebookLM YouTube Pipeline

Pipeline Windows de découverte YouTube, récupération des sous-titres, transcription audio optionnelle et export de packs pour NotebookLM.

Le moteur Python conserve les entrées du menu PowerShell v15, SQLite et le dashboard local. Les médias et archives restent sur Google Drive. La base active et un cache temporaire peuvent être placés en local dans un budget partagé de **10 Go**, après copie vérifiée.

Lire [le guide stockage et pipeline](STORAGE_AND_PIPELINE.md) avant la migration ou un nettoyage. Il détaille les commandes, les sauvegardes, les reprises après erreur et les limites du budget local.

## Démarrage

Prérequis : Python 3.10+, PowerShell 7, yt-dlp et FFmpeg dans `RESOURCES/BIN`, sqlite3.exe pour les outils PowerShell du dashboard et une base existante `DATABASE/PIPELINE_V15.db`. Les transcriptions audio sont différées : le menu propose une liste de suivi des vidéos sans sous-titres exploitables.

```powershell
pwsh -NoProfile -File MASTER-COMMANDER-v15.ps1
```

Les cookies, bases, médias, configuration personnelle et chemins propres à la machine ne doivent pas être envoyés sur GitHub.

## Packs TXT et recherche

Tous les générateurs utilisent **495 000 mots par pack** par défaut, en comptant les titres et les liens. Les estimations par chaîne utilisent le nombre de mots avant regroupement et ajout des en-têtes.

~~~powershell
python SCRIPTS/pipeline_core.py packs
python SCRIPTS/pipeline_core.py packs --channel "Nom de la chaîne"
~~~

Pour les familles, copier `DATABASE/channel_families.example.json` vers `DATABASE/channel_families.json`, adapter les préfixes à la base, puis exécuter `python SCRIPTS/generate_thematic_packs.py`.

La recherche locale requiert le fichier de configuration `DATABASE/local-runtime.json`, une base v15 avec la colonne `word_count`, NumPy, FastEmbed et USearch. Le premier lancement peut télécharger le modèle. Les résumés peuvent transmettre des extraits aux fournisseurs LLM activés.

~~~powershell
python SCRIPTS/vector_rag.py index --channel "Nom de la chaîne"
python SCRIPTS/vector_rag.py search "question" --top-k 6
pwsh -NoProfile -File SCRIPTS/Launch-RagWeb.ps1
~~~

Les trois modèles dans `SCRIPTS/tampermonkey/` ont une file vide. Copier le modèle souhaité dans le dossier parent `SCRIPTS/` sans écraser une copie existante. Remplir `QUEUE` dans cette copie locale avant installation. Git ignore les copies personnalisées. Les scripts de tri et de copie de liens dans `SCRIPTS/` sont directement utilisables.

## Tests hors ligne

```powershell
python -m unittest discover -s SCRIPTS -p "test_*.py" -v
```
