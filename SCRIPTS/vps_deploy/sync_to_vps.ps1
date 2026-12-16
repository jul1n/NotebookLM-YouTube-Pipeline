param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9.-]*$')]
    [string]$VpsTarget,
    [ValidatePattern('^/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+$')]
    [string]$RemoteDir = "/opt/notebooklm-rag"
)

$ErrorActionPreference = 'Stop'
$Scripts = Split-Path -Parent $PSScriptRoot
$Release = [guid]::NewGuid().ToString('N')
$Stage = Join-Path ([IO.Path]::GetTempPath()) "rag-$Release"
$RemoteStage = "$RemoteDir/vps_deploy/releases/$Release"

function Invoke-RagTransfer {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Échec de $Program (code $LASTEXITCODE). Transfert interrompu." }
}

try {
    Invoke-RagTransfer python @((Join-Path $Scripts 'vector_rag.py'), 'snapshot', '--output', $Stage)
    Invoke-RagTransfer ssh @($VpsTarget, "umask 077 && mkdir -p '$RemoteStage'")
    $Code = @('vector_rag.py','rag_web_app.py','llm_router.py','summarize_corpus.py') |
        ForEach-Object { Join-Path $Scripts $_ }
    Invoke-RagTransfer scp ($Code + "${VpsTarget}:${RemoteDir}/")
    Invoke-RagTransfer scp @((Join-Path $PSScriptRoot 'Dockerfile'),
        (Join-Path $PSScriptRoot 'docker-compose.yml'), (Join-Path $PSScriptRoot 'Dockerfile.dockerignore'),
        "${VpsTarget}:${RemoteDir}/vps_deploy/")
    $Files = @('PIPELINE_V15.db','chunks.db','hnsw.usearch') | ForEach-Object { Join-Path $Stage $_ }
    Invoke-RagTransfer scp ($Files + "${VpsTarget}:${RemoteStage}/")
    Invoke-RagTransfer ssh @($VpsTarget, "cd '$RemoteDir/vps_deploy' && ln -s 'releases/$Release' 'next-$Release' && mv -Tf 'next-$Release' current")
    Write-Host "Version $Release prête. Sur le VPS, vérifiez .env puis lancez"
    Write-Host "cd $RemoteDir/vps_deploy && docker compose up -d --build --force-recreate rag-web"
} finally {
    # Only the three files created for this invocation can be removed.
    if (Test-Path -LiteralPath $Stage -PathType Container) {
        foreach ($Name in 'PIPELINE_V15.db','chunks.db','hnsw.usearch') {
            $File = Join-Path $Stage $Name
            if (Test-Path -LiteralPath $File -PathType Leaf) { Remove-Item -LiteralPath $File }
        }
        [IO.Directory]::Delete($Stage, $false)
    }
}
