#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "[NotebookLM RAG] Création de l'environnement virtuel Python..."
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi

if [ -f ".env" ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

echo "[NotebookLM RAG] Démarrage sur http://${RAG_HOST:-127.0.0.1}:${RAG_PORT:-8765} ..."
exec .venv/bin/python SCRIPTS/rag_web_app.py
