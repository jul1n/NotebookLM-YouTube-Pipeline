@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [NotebookLM RAG] Creation de l'environnement virtuel Python...
    python -m venv .venv
    if errorlevel 1 (
        echo Erreur: Python 3.10+ est requis sur le PATH.
        pause
        exit /b 1
    )
    echo [NotebookLM RAG] Installation des dependances...
    .venv\Scripts\pip.exe install --upgrade pip
    .venv\Scripts\pip.exe install -r requirements.txt
)

echo [NotebookLM RAG] Demarrage sur http://127.0.0.1:8765 ...
start "" http://127.0.0.1:8765
.venv\Scripts\python.exe SCRIPTS\rag_web_app.py
pause
