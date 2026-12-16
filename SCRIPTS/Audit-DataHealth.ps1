# Audit-DataHealth.ps1 (v15.3 Industrial Center - SINGLE-PASS PYTHON SQLITE)
# Audit de santé global aligné sur les statuts v15 (ERR_NO_EN_FR, ERR_TOO_SHORT, ERR_429_BLOCK, ERR_DL_FAIL).

$ErrorActionPreference = 'Stop'
$PSScriptDir = Split-Path $PSCommandPath -Parent
. (Join-Path $PSScriptDir "Global-Paths.ps1")

Write-Host "--- AUDIT DE SANTE GLOBAL v15 ---" -ForegroundColor Cyan

$pyAudit = @'
import json, os, sqlite3, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from pipeline_core import estimate_pack_count

db_path, report_path = Path(sys.argv[1]), Path(sys.argv[2])
conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
conn.row_factory = sqlite3.Row
has_wc = any(c[1] == "word_count" for c in conn.execute("PRAGMA table_info(videos)").fetchall())
wc_expr = "COALESCE(v.word_count, LENGTH(v.transcript) - LENGTH(REPLACE(v.transcript, ' ', '')) + 1)" if has_wc else "(LENGTH(v.transcript) - LENGTH(REPLACE(v.transcript, ' ', '')) + 1)"

rows = conn.execute(f"""
SELECT
    c.id,
    c.prefix,
    COUNT(v.id) AS total_yt,
    SUM(CASE WHEN trim(COALESCE(v.transcript, '')) != '' THEN 1 ELSE 0 END) AS total_local,
    SUM(CASE WHEN v.status IN ('NO_SUBS', 'ERR_NO_EN_FR', 'ERR_TOO_SHORT') OR v.status LIKE 'ERR_NO_EN_FR%' OR v.status LIKE 'ERR_TOO_SHORT%' THEN 1 ELSE 0 END) AS no_subs,
    SUM(CASE WHEN v.status = 'PREMIUM' THEN 1 ELSE 0 END) AS premium,
    SUM(CASE WHEN v.status IN ('RETRY_429', 'ERR_429_BLOCK') OR v.status LIKE 'ERR_429_BLOCK%' THEN 1 ELSE 0 END) AS r429,
    SUM(CASE WHEN v.status LIKE 'ERR_DL_FAIL%' THEN 1 ELSE 0 END) AS dl_fail,
    SUM(CASE WHEN trim(COALESCE(v.transcript, '')) != '' THEN {wc_expr} ELSE 0 END) AS word_count
FROM channels c
LEFT JOIN videos v ON v.channel_id = c.id
GROUP BY c.id
ORDER BY total_yt DESC
""").fetchall()

report = []
for r in rows:
    total_yt = r['total_yt'] or 0
    total_local = r['total_local'] or 0
    no_subs = r['no_subs'] or 0
    premium = r['premium'] or 0
    r429 = r['r429'] or 0
    dl_fail = r['dl_fail'] or 0
    word_count = r['word_count'] or 0
    success_count = total_local + no_subs + premium
    missing_count = max(0, total_yt - success_count)
    missing_list = []
    if missing_count > 0:
        missing_rows = conn.execute("""
            SELECT youtube_id AS id, title AS t
            FROM videos
            WHERE channel_id = ?
              AND trim(COALESCE(transcript, '')) = ''
              AND COALESCE(status, '') NOT IN ('PREMIUM', 'NO_SUBS', 'ERR_NO_EN_FR', 'ERR_TOO_SHORT')
            ORDER BY upload_date DESC
            LIMIT 100
        """, (r['id'],)).fetchall()
        missing_list = [dict(m) for m in missing_rows]
    rate = round((success_count / total_yt) * 100, 1) if total_yt > 0 else 0.0
    status = "OK" if rate >= 95 else ("RETARD" if rate >= 80 else "CRITIQUE")
    report.append({
        "Chaine": r['prefix'],
        "Status": status,
        "Success_Rate": f"{rate}%",
        "Total_Local": total_local,
        "Total_YouTube": total_yt,
        "Word_Count": word_count,
        "Est_Packs": estimate_pack_count(word_count),
        "Missing_Count": missing_count,
        "NoSubs_Count": no_subs,
        "Premium_Count": premium,
        "Retry_429_Count": r429,
        "Failed_Count": dl_fail,
        "Missing_List": missing_list,
    })

conn.close()
report_path.parent.mkdir(parents=True, exist_ok=True)
tmp = report_path.with_name(report_path.name + ".tmp")
tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
os.replace(tmp, report_path)
print(json.dumps(report, ensure_ascii=False))
'@

$jsonOut = & python -c $pyAudit $DbFile $HealthReportJson $PSScriptRoot
if ($LASTEXITCODE -ne 0) { throw "Échec de l'audit de santé." }

$healthReport = $jsonOut | ConvertFrom-Json
Write-Host "`n--- RESULTATS DE L'AUDIT ---" -ForegroundColor Cyan
$healthReport | Sort-Object Total_YouTube -Descending | Format-Table Chaine, Status, Success_Rate, Total_Local, Word_Count, Est_Packs -AutoSize
