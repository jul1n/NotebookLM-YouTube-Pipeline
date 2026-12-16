"""Generate existing dashboard assets with Python, without executing PowerShell."""
import csv
from datetime import datetime
import json
import os
from pathlib import Path
import re

import pipeline_core as core


DASHBOARD_QUERIES = {
    "statsSql": """
        SELECT
            COUNT(*) as totalVids,
            SUM(duration) / 3600.0 as totalHours,
            SUM(LENGTH(transcript) - LENGTH(REPLACE(transcript, ' ', '')) + 1) as totalWords
        FROM videos
        WHERE transcript IS NOT NULL AND transcript != '';
    """,
    "searchSql": """
        SELECT v.youtube_id, v.title, v.upload_date, v.duration, c.prefix as channel, SUBSTR(v.transcript, 0, 1000) as transcript
                      FROM videos v JOIN channels c ON v.channel_id = c.id
                      WHERE v.transcript IS NOT NULL AND v.transcript != ''
                      ORDER BY v.upload_date DESC LIMIT 2000;
    """,
    "healthSql": """
        SELECT
            c.prefix as Chaine,
            'OK' as Status,
            ROUND(CAST(SUM(CASE WHEN v.transcript IS NOT NULL AND v.transcript != '' THEN 1 ELSE 0 END) AS FLOAT) / COUNT(*) * 100, 1) || '%' as Success_Rate,
            SUM(CASE WHEN v.transcript IS NOT NULL AND v.transcript != '' THEN 1 ELSE 0 END) as Total_Local,
            COUNT(*) as Total_YouTube,
            SUM(CASE WHEN (v.transcript IS NULL OR v.transcript = '') AND (v.status IS NULL OR v.status IN ('MISSING', 'PENDING')) THEN 1 ELSE 0 END) as Missing_Count,
            SUM(CASE WHEN v.status = 'PREMIUM' THEN 1 ELSE 0 END) as Premium_Count,
            SUM(CASE WHEN v.status LIKE 'ERR_NO_EN_FR%' OR v.status LIKE 'ERR_TOO_SHORT%' OR v.status = 'NO_SUBS' THEN 1 ELSE 0 END) as NoSubs_Count,
            SUM(CASE WHEN v.status LIKE 'ERR_429_BLOCK%' OR v.status = 'RETRY_429' THEN 1 ELSE 0 END) as Retry_429_Count,
            SUM(CASE WHEN v.transcript IS NOT NULL AND v.transcript != '' THEN (LENGTH(v.transcript) - LENGTH(REPLACE(v.transcript, ' ', '')) + 1) ELSE 0 END) as Word_Count,
            (SELECT json_group_array(json_object('id', youtube_id, 't', title)) FROM (SELECT youtube_id, title FROM videos WHERE channel_id = c.id AND (transcript IS NULL OR transcript = '') AND (status IS NULL OR status IN ('MISSING', 'PENDING')) LIMIT 100)) as Missing_List,
            (SELECT json_group_array(json_object('id', youtube_id, 't', title)) FROM (SELECT youtube_id, title FROM videos WHERE channel_id = c.id AND status = 'PREMIUM' LIMIT 100)) as Premium_List,
            (SELECT json_group_array(json_object('id', youtube_id, 't', title)) FROM (SELECT youtube_id, title FROM videos WHERE channel_id = c.id AND (status LIKE 'ERR_NO_EN_FR%' OR status LIKE 'ERR_TOO_SHORT%' OR status = 'NO_SUBS') LIMIT 100)) as NoSubs_List
        FROM channels c
        LEFT JOIN videos v ON c.id = v.channel_id
        GROUP BY c.id;
    """,
    "recoverySql": """
        SELECT youtube_id, title, status, (SELECT prefix FROM channels WHERE id = v.channel_id) as channel
                        FROM videos v
                        WHERE status IN ('PENDING', 'MISSING', 'RETRY_429', 'ERR_429_BLOCK', 'ERR_DL_FAIL')
                        ORDER BY upload_date DESC LIMIT 200;
    """,
}


def query_template(text,name):
    match=re.search(r'\$'+re.escape(name)+r'\s*=\s*@"\s*\n(.*?)\n"@',text,re.S)
    if not match:match=re.search(r'\$'+re.escape(name)+r'\s*=\s*"(.*?)"',text,re.S)
    if not match:raise ValueError(f'Dashboard query missing: {name}')
    query=match[1].strip()
    if not query.upper().startswith('SELECT') or '$' in query:raise ValueError('Only static SELECT dashboard templates are supported')
    return query


def export_dashboard(runtime,template=None):
    queries = DASHBOARD_QUERIES
    if template:
        source = Path(template).read_text(encoding="utf-8-sig")
        queries = {key: query_template(source, key) for key in DASHBOARD_QUERIES}
    with core.closing_database(core.connect(runtime.db,True)) as db:
        fetch=lambda name:[dict(row) for row in db.execute(queries[name])]
        stats=fetch('statsSql')[0]
        search=fetch('searchSql');health=fetch('healthSql');recovery=fetch('recoverySql')
        excluded=core.quality_exclusions(runtime,db)
        search=[row for row in search if row.get('youtube_id') not in excluded]
        for row in excluded.values():
            text=row['transcript'] or '';word_count=len(text)-len(text.replace(' ',''))+1
            stats['totalVids']=max(0,(stats.get('totalVids') or 0)-1)
            stats['totalWords']=max(0,(stats.get('totalWords') or 0)-word_count)
            stats['totalHours']=max(0,(stats.get('totalHours') or 0)-float(row.get('duration') or 0)/3600)
            channel=db.execute('SELECT prefix FROM channels WHERE id=?',(row['channel_id'],)).fetchone()
            for item in health:
                if channel and item.get('Chaine')==channel[0]:
                    item['Quality_Excluded']=item.get('Quality_Excluded',0)+1
                    if 'Total_Local' in item:item['Total_Local']=max(0,(item['Total_Local'] or 0)-1)
                    if 'Word_Count' in item:item['Word_Count']=max(0,(item['Word_Count'] or 0)-word_count)
                    if item.get('Total_YouTube'):item['Success_Rate']=str(round(100*item['Total_Local']/item['Total_YouTube'],1))+'%'
        for item in health:
            item['Est_Packs'] = core.estimate_pack_count(item.get('Word_Count'))
        count=lambda where:db.execute('SELECT count(*) FROM videos WHERE '+where).fetchone()[0]
        words=stats.get('totalWords') or 0;hours=stats.get('totalHours') or 0
        if hours<1 and words:hours=round(words/9000)
        config_path=runtime.database_dir/'channels_config.csv'
        if config_path.exists():
            with config_path.open(encoding='utf-8-sig',newline='') as handle:channels=list(csv.DictReader(handle,delimiter=';'))
        else:channels=[]
        values=dict(totalVids=stats.get('totalVids') or 0,totalHours=round(hours,1),totalWords=words,
                    lastSync=datetime.now().strftime('%H:%M (%d/%m)'),channelCount=db.execute('SELECT count(*) FROM channels').fetchone()[0],
                    totalMissing=count("status IN ('MISSING','PENDING')"),totalFailed=count("status LIKE 'ERR_DL_FAIL%'"),
                    totalPremium=count("status='PREMIUM'"),totalNoSubs=count("status LIKE 'ERR_NO_EN_FR%' OR status LIKE 'ERR_TOO_SHORT%' OR status='NO_SUBS'"),channelsConfig=channels,totalQualityExcluded=len(excluded))
    assets=runtime.root/'assets';assets.mkdir(exist_ok=True)
    serialize=lambda value:json.dumps(value,ensure_ascii=True,separators=(',',':'))
    files={'stats.js':'const GLOBAL_STATS = '+serialize(values)+';',
           'data.js':'const GLOBAL_DATA = '+serialize(search)+';',
           'health.js':'const HEALTH_DATA = '+serialize(health)+'; const GLOBAL_RECOVERY = '+serialize(recovery)+';'}
    for name,content in files.items():
        temporary=assets/(name+'.tmp')
        temporary.write_text(content,encoding='utf-8');os.replace(temporary,assets/name)
    core.atomic_json(runtime.database_dir/'health_report.json',health)
    return dict(refreshed=True,engine='python',channels=len(health),transcripts=values['totalVids'],quality_excluded=len(excluded))


def main():
    import argparse, sys
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args()
    result = export_dashboard(core.Runtime(args.root))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
