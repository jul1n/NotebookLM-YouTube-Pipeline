<#
.SYNOPSIS
    Démarre Ollama (si besoin) et l'interface web RAG locale sur http://127.0.0.1:8765.
#>
param(
    [int]$Port = 8765,
    [string]$BindHost = "127.0.0.1",
    [switch]$NoBrowser
)

$PythonExe = (Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source

$Ollama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe"
if (Test-Path $Ollama) {
    try {
        Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2 | Out-Null
    } catch {
        Start-Process -FilePath $Ollama -ArgumentList "serve" -WindowStyle Hidden
        Start-Sleep -Seconds 2
    }
}

$Script = Join-Path $PSScriptRoot "rag_web_app.py"
if (-not $NoBrowser) {
    Start-Process "http://${BindHost}:${Port}"
}
& $PythonExe $Script --host $BindHost --port $Port
