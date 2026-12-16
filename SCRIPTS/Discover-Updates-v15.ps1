# Sélection historique de chaînes. Le moteur commun assure le verrou et les pauses HTTP 429.
$ErrorActionPreference = 'Stop'
$ConcernedChannels = @(
    "TED",
    "Marc Lou",
    "Sharran Srivatsaa",
    "Shelby Sapp",
    "Peterson Academy",
    "Jesse Itzler",
    "Linda Raynier"
)

$Root = Split-Path $PSScriptRoot -Parent
$Core = Join-Path $PSScriptRoot 'pipeline_core.py'
foreach ($Prefix in $ConcernedChannels) {
    & python $Core discover --root $Root --channel $Prefix --playlist-only
    if ($LASTEXITCODE -ne 0) { throw "Découverte interrompue pour $Prefix" }
}
