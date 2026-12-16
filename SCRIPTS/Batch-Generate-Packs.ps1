# Compatibility entry point for the Python core. No downloads occur before invocation.
param([ValidateRange(1, 2147483647)][int]$WordLimit)
$ErrorActionPreference = 'Stop'
$cliArgs = @((Join-Path $PSScriptRoot 'pipeline_core.py'), 'packs', '--root', (Split-Path $PSScriptRoot -Parent))
if ($PSBoundParameters.ContainsKey('WordLimit')) { $cliArgs += @('--word-limit', $WordLimit) }
& python @cliArgs
if ($LASTEXITCODE -ne 0) { throw 'Le moteur Python a échoué ; consultez le message précédent.' }
