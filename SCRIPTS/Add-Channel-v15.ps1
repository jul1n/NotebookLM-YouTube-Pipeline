# Add-Channel-v15.ps1 (v15.3 Industrial Center - SAFE & BATCHED)
# Ajoute une nouvelle chaîne et découvre ses vidéos sans Invoke-Expression ni injection SQL.

param(
    [Parameter(Mandatory=$false)]
    [string]$ChannelUrl,
    [Parameter(Mandatory=$false)]
    [string]$Prefix,
    [Parameter(Mandatory=$false)]
    [int]$Limit = 500
)

$ErrorActionPreference = 'Stop'
$PSScriptDir = Split-Path $PSCommandPath -Parent
. (Join-Path $PSScriptDir "Global-Paths.ps1")

if (!$ChannelUrl) {
    $ChannelUrl = Read-Host "URL de la chaîne YouTube (ex: https://www.youtube.com/@Nom/videos)"
}
if (!$Prefix) {
    $Prefix = Read-Host "Nom/Préfixe de la chaîne (ex: Nom de la chaine)"
}
$ChannelUrl = $ChannelUrl.Trim()
$Prefix = $Prefix.Trim()
if ($ChannelUrl -notmatch '^https?://(www\.)?youtube\.com/') {
    throw "URL YouTube invalide : doit commencer par https://www.youtube.com/"
}

Write-Host "Limite par défaut configurée à : $Limit" -ForegroundColor Gray
$userLimit = Read-Host "Voulez-vous élargir la recherche ? Saisissez une nouvelle limite (ex: 1000, 2000) ou appuyez sur Entrée pour garder $Limit"
if ($userLimit -and $userLimit -match '^\d+$') {
    $Limit = [int]$userLimit
}
$Lang = Read-Host "Langue principale de la chaîne (fr / en / auto) [Défaut: fr]"
if (!$Lang) { $Lang = "fr" }
$Lang = $Lang.ToLower().Trim()
if ($Lang -notin @('fr', 'en', 'auto')) {
    throw "Langue invalide : utilisez fr, en ou auto."
}

Write-Host "--- AJOUT DE CHAINE v15 (INDUSTRIAL CENTER - SAFE) ---" -ForegroundColor Cyan

if ($ChannelUrl -match "@" -and $ChannelUrl -notlike "*/videos*") {
    $ChannelUrl = $ChannelUrl.TrimEnd('/') + "/videos"
}

# 1. Insertion paramétrée dans 'channels' via Python sqlite3
$pyUpsertChannel = @'
import sqlite3, sys
db_path, prefix, url, lang = sys.argv[1:5]
conn = sqlite3.connect(db_path, timeout=15)
with conn:
    conn.execute("INSERT OR IGNORE INTO channels (prefix, yt_url, lang_config) VALUES (?, ?, ?)", (prefix, url, lang))
    conn.execute("UPDATE channels SET yt_url = ?, lang_config = ? WHERE prefix = ?", (url, lang, prefix))
row = conn.execute("SELECT id FROM channels WHERE prefix = ?", (prefix,)).fetchone()
conn.close()
if not row:
    sys.exit(1)
print(row[0])
'@

$chanId = (& python -c $pyUpsertChannel $DbFile $Prefix $ChannelUrl $Lang) | Select-Object -Last 1
if ($LASTEXITCODE -ne 0 -or !$chanId) {
    throw "Erreur : Impossible de créer la chaîne en base."
}
Write-Host "Chaîne '$Prefix' enregistrée (ID: $chanId)." -ForegroundColor Green

# 2. Découverte des vidéos sans Invoke-Expression (sécurisé contre l'injection et les chemins avec '&')
Write-Host "Découverte des $Limit dernières vidéos YouTube..." -ForegroundColor Gray
$safePrefix = ($Prefix -replace '[^\w.-]+', '_')
$discoveryFile = Join-Path $TempDir "discovery_${safePrefix}_$([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()).txt"

try {
    & $YtDlp @YtDlpArgs --flat-playlist --print "%(id)s[SEP]%(title)s" --playlist-end $Limit $ChannelUrl | Out-File -LiteralPath $discoveryFile -Encoding utf8
    if ($LASTEXITCODE -ne 0) {
        throw "yt-dlp a retourné le code $LASTEXITCODE"
    }

    # 3. Insertion transactionnelle en lot (1 seule connexion SQLite)
    $pyBatchInsert = @'
import re, sqlite3, sys
db_path, chan_id, disc_path = sys.argv[1], int(sys.argv[2]), sys.argv[3]
vid_re = re.compile(r'^[A-Za-z0-9_-]{11}$')
rows = []
with open(disc_path, encoding='utf-8-sig', errors='replace') as fh:
    for line in fh:
        if '[SEP]' not in line:
            continue
        vid, title = line.split('[SEP]', 1)
        vid, title = vid.strip(), title.strip()
        if vid_re.fullmatch(vid) and title:
            rows.append((chan_id, vid, title))
conn = sqlite3.connect(db_path, timeout=30)
inserted = 0
with conn:
    for r in rows:
        inserted += conn.execute(
            "INSERT OR IGNORE INTO videos (channel_id, youtube_id, title, status) VALUES (?, ?, ?, 'PENDING')",
            r
        ).rowcount
conn.close()
print(f"{inserted}/{len(rows)}")
'@
    $res = (& python -c $pyBatchInsert $DbFile $chanId $discoveryFile) | Select-Object -Last 1
    if ($LASTEXITCODE -ne 0) { throw "Échec de l'insertion en lot dans SQLite." }
    Write-Host "$res vidéos ajoutées en file d'attente (PENDING)." -ForegroundColor Green
}
finally {
    if (Test-Path -LiteralPath $discoveryFile) { Remove-Item -LiteralPath $discoveryFile -Force }
}

Write-Host "Terminé ! Vous pouvez lancer la Synchronisation." -ForegroundColor Cyan
