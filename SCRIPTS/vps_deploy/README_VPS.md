# Déploiement de NotebookLM RAG sur VPS

## 1. Architecture légère (CPU uniquement)
- **Moteur vectoriel** : `USearch HNSW (float16)` + `SQLite FTS5` avec index mappé en mémoire.
- **LLM recommandé sur VPS CPU** : `qwen2.5:1.5b` via Ollama (~1 Go disque, ~1,4 Go RAM, bilingue FR/EN rapide) — ou `qwen2.5:3b` si votre VPS a 8+ Go de RAM.

## 2. Envoyer les données depuis votre PC Windows

Le transfert est facultatif. Il copie le corpus entier, y compris les tables internes de la base principale. Vérifiez le destinataire et l’espace disponible sur les deux machines. Le dossier temporaire local doit pouvoir contenir les deux bases et l’index. Utilisez un serveur Linux avec SSH, Docker Compose et les outils GNU. Attendez la fin de la collecte et de l’indexation pour figer la même version des données.

```powershell
Set-Location -LiteralPath .\SCRIPTS\vps_deploy
.\sync_to_vps.ps1 -VpsTarget "utilisateur@votre-vps" -RemoteDir "/opt/notebooklm-rag"
```

Le script sauvegarde les bases avec SQLite, puis transfère les trois fichiers dans un nouveau dossier sous `releases/`. Il bascule le lien `current` après le succès des copies. Les anciennes versions restent sur le VPS et occupent de la place. Conservez une version validée pour revenir en arrière. Le script ne démarre aucun conteneur.

## 3. Démarrer sur le VPS

Dans le dossier `vps_deploy`, créez un fichier `.env` privé (droits 600) contenant RAG_AUTH_TOKEN avec une valeur aléatoire longue et unique. Préservez tout fichier existant. Ne placez jamais le jeton dans un lien. Le lancement échoue si le jeton manque.

```bash
cd /opt/notebooklm-rag/vps_deploy
docker compose up -d --build --force-recreate rag-web
docker exec notebooklm-ollama ollama pull qwen2.5:1.5b
```
Le corpus est monté en lecture seule. La configuration et les résumés sont séparés dans `data`. Les résumés locaux ne sont pas inclus dans le transfert. Le service utilise Ollama à l’adresse http://ollama:11434 par défaut. Vérifiez les paramètres enregistrés lors d’une mise à jour. Pour actualiser le corpus, relancez le transfert puis recréez le service rag-web.

## 4. Accès sécurisé

Gardez le port 8765 sur la boucle locale. Ouvrez le site en HTTPS derrière le proxy, puis saisissez le jeton dans la fenêtre de connexion. Les clients API utilisent l’en-tête Authorization avec le schéma Bearer. Ce jeton donne aussi accès aux réglages. Réservez ce service à des utilisateurs de confiance.

- Exemple de bloc **Caddyfile** :
```caddy
rag.votredomaine.tld {
    reverse_proxy 127.0.0.1:8765
}
```
