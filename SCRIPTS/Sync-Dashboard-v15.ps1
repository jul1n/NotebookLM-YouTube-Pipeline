# Un seul exporteur pour le menu, les tâches nocturnes et la maintenance.
$ErrorActionPreference = 'Stop'
& python (Join-Path $PSScriptRoot 'dashboard_export.py') --root (Split-Path $PSScriptRoot -Parent)
if ($LASTEXITCODE -ne 0) { throw 'Échec de la mise à jour du tableau de bord.' }
