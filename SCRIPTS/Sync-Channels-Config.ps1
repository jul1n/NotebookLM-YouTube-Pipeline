# Sync-Channels-Config.ps1
# Synchronise les URLs du CSV vers la table 'channels' via requêtes SQL paramétrées (1 transaction).

$ErrorActionPreference = 'Stop'
$PSScriptDir = Split-Path $PSCommandPath -Parent
. (Join-Path $PSScriptDir "Global-Paths.ps1")

Write-Host "--- SYNCHRONISATION DES URLS CHAÎNES ---" -ForegroundColor Cyan

if (!(Test-Path -LiteralPath $ConfigCsv)) {
    Write-Host "Erreur : Fichier $ConfigCsv introuvable." -ForegroundColor Red
    exit 1
}

$pySync = @'
import csv, sqlite3, sys
db_path, csv_path = sys.argv[1], sys.argv[2]
with open(csv_path, encoding='utf-8-sig', newline='') as fh:
    rows = list(csv.DictReader(fh, delimiter=';'))
print(f"{len(rows)} chaînes trouvées dans le CSV.")
conn = sqlite3.connect(db_path, timeout=15)
updated = 0
with conn:
    for row in rows:
        url = (row.get('URL') or '').strip()
        prefix = (row.get('Prefixe') or '').strip()
        lang = (row.get('Langue') or 'fr').strip().lower()
        if url and prefix:
            cur = conn.execute(
                "UPDATE channels SET yt_url = ?, lang_config = ? WHERE prefix = ?",
                (url, lang, prefix)
            )
            updated += cur.rowcount
conn.close()
print(f"Synchronisation terminée ({updated} chaînes mises à jour).")
'@

& python -c $pySync $DbFile $ConfigCsv
if ($LASTEXITCODE -ne 0) { throw "Échec de synchronisation du CSV des chaînes." }
