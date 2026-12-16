# Inventaire uniquement. Le moteur conserve les dossiers non gérés.
$Root = Split-Path $PSScriptRoot -Parent
Get-ChildItem -LiteralPath (Join-Path $Root 'assets') -Directory -Filter 'packs*-previous-*' |
    Select-Object Name, LastWriteTime
Write-Host 'Seuls les anciens dossiers encore présents sont affichés. Les exports gérés sont remplacés après génération.'
