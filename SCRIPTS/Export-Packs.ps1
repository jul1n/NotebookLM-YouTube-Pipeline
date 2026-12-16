param([ValidateRange(1, 2147483647)][int]$WordLimit)
& (Join-Path $PSScriptRoot 'Batch-Generate-Packs.ps1') @PSBoundParameters
