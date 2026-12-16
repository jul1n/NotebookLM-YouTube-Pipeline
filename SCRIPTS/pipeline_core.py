"""Incremental acquisition helpers. No network or database writes on import."""
import argparse
import gzip
import hashlib
import html
import importlib.util
import json
import os
from pathlib import Path
import random
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
import sys
import urllib.parse
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from contextlib import contextmanager

DEFAULT_PACK_WORDS = 495_000
GIB = 1024 ** 3
BUDGET_BYTES = 10_000_000_000
HTTP_429_PAUSE_MINUTES = 62
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
CAPTION_VERSION = "timed-display-carry-v3"


@contextmanager
def closing_database(connection):
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def video_id(name):
    match = re.search(r"\[([A-Za-z0-9_-]{11})\](?:\.[^.]+)*$", name)
    if not match:
        match = re.fullmatch(r"([A-Za-z0-9_-]{11})(?:\.[^.]+)+", name)
    return match[1] if match else None


def strip_caption_markup(text):
    """Strip known caption markup, preserving literal comparisons such as <ami>."""
    if '<' not in text and '&' not in text:
        return text
    timestamp = r'<(?:\d+:)?\d{2}:\d{2}[.,]\d{3}>'
    tags = r'</?(?:c(?:\.[\w.-]+)*|v|lang|b|i|u|ruby|rt|font|span)(?:\s[^<>]*)?>'
    for _ in range(3):
        text=html.unescape(text)
        text=re.sub(r'</?(?:br|p|div)\b[^>]*>', ' ', text, flags=re.I)
        text=re.sub(timestamp,'',text)
        text=re.sub(tags,'',text,flags=re.I)
    return text


def clean_captions_detailed(raw):
    """Keep newly spoken lines, proving adjacent YouTube display carry locally.

    Ordinary adjacent identical cues are preserved. A rolling file must contain
    at least two contiguous carry transitions with fresh inline word timestamps.
    Only a matching plain leading line or its <=51 ms display snapshot is removed.
    """
    # Some legacy Windows copies contain CR CR LF after repeated text writes.
    # Normalize line boundaries before parsing; never change payload words.
    raw=raw.replace('\r\n','\n').replace('\r','\n')
    cues=[]
    timing=r'(?:(?:\d{2,}:)?\d{2}:\d{2}[.,]\d{3})'
    boundaries=list(re.finditer(r'(?m)^'+timing+r'\s*-->\s*'+timing+r'[^\r\n]*(?:\r?\n|$)',raw))
    prefix=raw[:boundaries[0].start()].strip() if boundaries else ''
    numbered=prefix.isdigit() and all(
        raw[a.end():b.start()].strip().splitlines()[-1:]==[str(int(prefix)+n+1)]
        for n,(a,b) in enumerate(zip(boundaries[:3],boundaries[1:4])))
    for n,boundary in enumerate(boundaries):
        lines=raw[boundary.end():boundaries[n+1].start() if n+1<len(boundaries) else len(raw)].splitlines()
        if numbered and n+1<len(boundaries):
            while lines and not lines[-1].strip():lines.pop()
            if lines and lines[-1].strip()==str(int(prefix)+n+1):lines.pop()
        matches = re.findall(r"(?:(\d{2,}):)?(\d{2}):(\d{2})[.,](\d{3})", boundary[0])
        if len(matches) != 2:
            continue
        start, end = [int(h or 0)*3600 + int(m)*60 + int(s) + int(ms)/1000
                      for h, m, s, ms in matches]
        payload=[]
        for line in lines:
            text=' '.join(strip_caption_markup(line).split())
            if text:payload.append(dict(raw=line,text=text,stamped=bool(re.search(r'<(?:\d+:)?\d{2}:\d{2}[.,]\d{3}>',html.unescape(line)))))
        cues.append(dict(start=start,end=end,lines=payload))

    def adjacent(a,b):
        return a['start']<=b['start'] and abs(a['end']-b['start'])<=.051

    def carried(i):
        if i==0:return False
        previous,current=cues[i-1],cues[i]
        return (adjacent(previous,current) and bool(previous['lines']) and len(current['lines'])>=2
                and not current['lines'][0]['stamped']
                and previous['lines'][-1]['text']==current['lines'][0]['text'])

    def snapshot(i):
        if not 0<i<len(cues)-1:return False
        cue=cues[i];payload=cue['lines']
        return (len(payload)==1 and not payload[0]['stamped'] and 0<=cue['end']-cue['start']<=.051
                and cues[i-1]['lines'] and adjacent(cues[i-1],cue) and adjacent(cue,cues[i+1])
                and carried(i+1) and payload[0]['text']==cues[i-1]['lines'][-1]['text'])

    anchors=sum(carried(i) and any(line['stamped'] for line in cue['lines'][1:]) for i,cue in enumerate(cues))
    snapshots=[i for i in range(len(cues)) if snapshot(i)]
    snapshot_texts={cues[i]['lines'][0]['text'] for i in snapshots}
    regressions=sum(b['start']<a['start'] for a,b in zip(cues,cues[1:]))
    rolling=(anchors>=2 or len(snapshot_texts)>=3) and not regressions
    removed=[];output=[];previous=[];previous_end=-1
    for i,cue in enumerate(cues):
        payload=cue['lines']
        if rolling and carried(i):
            removed.append(dict(kind='leading_display_carry',cue=i,start=cue['start'],text=payload[0]['text']))
            payload=payload[1:]
        elif rolling and snapshot(i):
            removed.append(dict(kind='brief_display_snapshot',cue=i,start=cue['start'],text=payload[0]['text']))
            payload=[]
        elif (rolling and i==len(cues)-1 and i>0 and len(payload)==1 and not payload[0]['stamped']
              and 0<=cue['end']-cue['start']<=.051 and cues[i-1]['lines'] and adjacent(cues[i-1],cue)
              and payload[0]['text']==cues[i-1]['lines'][-1]['text']):
            removed.append(dict(kind='terminal_brief_display_snapshot',cue=i,start=cue['start'],text=payload[0]['text']))
            payload=[]
        words=' '.join(line['text'] for line in payload).split()
        overlap = 0
        if cue['start'] < previous_end:
            for n in range(min(len(previous), len(words)), 0, -1):
                if previous[-n:] == words[:n]:
                    overlap = n
                    break
        output.extend(words[overlap:])
        previous, previous_end = words, cue['end']
    return " ".join(output),dict(cues=len(cues),rolling_anchors=anchors,snapshot_anchors=len(snapshots),timestamp_regressions=regressions,
                                 removed_display_lines=len(removed),removed=removed)


def clean_captions(raw):
    return clean_captions_detailed(raw)[0]


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def connect(path, readonly=False):
    # mode=rw avoids silently creating an empty database at an incorrect path.
    db = sqlite3.connect(path.resolve().as_uri() + ("?mode=ro" if readonly else "?mode=rw"), uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


class Runtime:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.database_dir = self.root / "DATABASE"
        self.config_path = self.database_dir / "local-runtime.json"
        self.config = json.loads(self.config_path.read_text(encoding="utf-8-sig")) if self.config_path.exists() else {}
        self.db = Path(self.config.get("DatabasePath", self.database_dir / "PIPELINE_V15.db"))
        # Until explicitly migrated, preserve the existing Drive working directory.
        self.work = Path(self.config.get("TempPath", self.root / "WORKING_ZONE" / "_TEMP"))
        self.local_root = Path(self.config["LocalRoot"]) if self.config.get("LocalRoot") else None
        self.budget = int(self.config.get("BudgetBytes", BUDGET_BYTES))
        self.archive = self.root / "WORKING_ZONE" / "_CAPTIONS_GZ"
        self.bin = self.root / "RESOURCES" / "BIN"
        policy_file = self.root/'pipeline_policy.json'
        self.policy = json.loads(policy_file.read_text(encoding='utf-8-sig')) if policy_file.exists() else {}

    def usage(self):
        if not self.local_root or not self.local_root.exists():return 0
        # Windows directory enumeration supplies cached file sizes. Avoid three
        # separate filesystem queries per file during every budget check.
        total=0;pending=[self.local_root]
        while pending:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):pending.append(entry.path)
                    elif entry.is_file():total+=entry.stat().st_size
        return total

    def check_space(self, reservation=0):
        if self.local_root and self.usage() + reservation > self.budget:
            raise RuntimeError("Budget local de 10 Go dépassé : acquisition arrêtée, aucune donnée supprimée.")
        anchor = self.local_root or self.work
        anchor.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(anchor).free < reservation + GIB:
            raise RuntimeError("Réserve de 1 Gio indisponible sur le disque de travail.")


def init_state(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS pipeline_attempts (
      youtube_id TEXT PRIMARY KEY, attempts INTEGER NOT NULL DEFAULT 0,
      last_error TEXT, next_attempt_at TEXT, updated_at TEXT);
    CREATE TABLE IF NOT EXISTS pipeline_control (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS pipeline_channels (
      channel_id INTEGER PRIMARY KEY, youtube_channel_id TEXT, last_discovered_at TEXT);
    CREATE TABLE IF NOT EXISTS pipeline_transcripts (
      youtube_id TEXT PRIMARY KEY, language TEXT, source TEXT, raw_path TEXT,
      sha256 TEXT, cleaner_version TEXT, acquired_at TEXT);
    CREATE TABLE IF NOT EXISTS pipeline_caption_intel (
      youtube_id TEXT PRIMARY KEY, channel_id INTEGER, outcome TEXT,
      available_human_langs TEXT, available_auto_langs TEXT,
      upload_age_days REAL, recorded_at TEXT);
    CREATE INDEX IF NOT EXISTS idx_caption_channel_outcome
        ON pipeline_caption_intel(channel_id, outcome);
    """)


def count_words(text):
    return len(text.split()) if text else 0


def has_word_count_column(db):
    return any(row[1] == "word_count" for row in db.execute("PRAGMA table_info(videos)").fetchall())


def update_video_transcript(db, ident, text, status):
    if has_word_count_column(db):
        return db.execute(
            "UPDATE videos SET transcript=?,status=?,word_count=? WHERE youtube_id=? AND COALESCE(transcript,'')=''",
            (text, status, count_words(text), ident),
        ).rowcount
    return db.execute(
        "UPDATE videos SET transcript=?,status=? WHERE youtube_id=? AND COALESCE(transcript,'')=''",
        (text, status, ident),
    ).rowcount


def upload_age_days(upload_date):
    if not upload_date or not re.fullmatch(r"\d{8}", str(upload_date)):
        return None
    try:
        dt = datetime.strptime(str(upload_date), "%Y%m%d").replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400.0)
    except ValueError:
        return None


def record_caption_intel(db, ident, channel_id, outcome, human_langs=None, auto_langs=None, upload_date=None):
    age = upload_age_days(upload_date)
    h_str = ",".join(sorted(human_langs))[:200] if human_langs else ""
    a_str = ",".join(sorted(auto_langs))[:200] if auto_langs else ""
    with db:
        db.execute(
            "INSERT OR REPLACE INTO pipeline_caption_intel VALUES (?,?,?,?,?,?,?)",
            (ident, channel_id, outcome, h_str, a_str, round(age, 2) if age is not None else None, now()),
        )


def adaptive_no_sub_cooldown_hours(db, channel_id, upload_date, human_langs, auto_langs):
    """Learn from channel caption history and upload age to schedule optimal retry delays."""
    age = upload_age_days(upload_date)
    stats = db.execute(
        "SELECT COUNT(*) AS n, SUM(CASE WHEN outcome LIKE 'acquired%' THEN 1 ELSE 0 END) AS ok "
        "FROM pipeline_caption_intel WHERE channel_id=?",
        (channel_id,),
    ).fetchone()
    total = stats["n"] if stats and stats["n"] else 0
    rate = (stats["ok"] or 0) / total if total else 0.5
    # Fresh upload (<48h) on a channel that normally has captions: auto-captions may still be generating.
    if age is not None and age < 2.0 and rate >= 0.5:
        return 24
    # Older video (>7d) with other languages present (no FR/EN) or low-yield channel: defer 30 days.
    other_langs = bool(human_langs or auto_langs)
    if (age is None or age >= 7.0) and (other_langs or (total >= 5 and rate < 0.2)):
        return 24 * 30
    return 168


def migrate_schema(runtime):
    """Idempotent schema migration: add videos.word_count and backfill in bounded batches."""
    with closing_database(connect(runtime.db)) as db:
        init_state(db)
        added = False
        if not has_word_count_column(db):
            with db:
                db.execute("ALTER TABLE videos ADD COLUMN word_count INTEGER")
            added = True
        updated_total = 0
        cursor = 0
        while True:
            rows = db.execute(
                "SELECT id, transcript FROM videos WHERE id>? AND word_count IS NULL AND trim(COALESCE(transcript,''))!='' ORDER BY id LIMIT 500",
                (cursor,),
            ).fetchall()
            if not rows:
                break
            updates = [(count_words(r["transcript"]), r["id"]) for r in rows]
            cursor = rows[-1]["id"]
            with db:
                db.executemany("UPDATE videos SET word_count=? WHERE id=?", updates)
            updated_total += len(updates)
        with db:
            db.execute("PRAGMA user_version = 15")
    result = dict(word_count_column_added=added, rows_backfilled=updated_total, user_version=15)
    print(json.dumps(result, ensure_ascii=False))
    return result


def caption_intel_report(runtime):
    with closing_database(connect(runtime.db, True)) as db:
        has_intel = db.execute("SELECT 1 FROM sqlite_master WHERE name='pipeline_caption_intel'").fetchone()
        rows = []
        if has_intel:
            rows = [dict(r) for r in db.execute("""
                SELECT c.id, c.prefix,
                       COUNT(i.youtube_id) AS observed,
                       SUM(CASE WHEN i.outcome LIKE 'acquired%' THEN 1 ELSE 0 END) AS acquired,
                       SUM(CASE WHEN i.outcome = 'no_en_fr' THEN 1 ELSE 0 END) AS no_en_fr,
                       GROUP_CONCAT(DISTINCT NULLIF(i.available_human_langs,'')) AS sample_human_langs
                FROM pipeline_caption_intel i
                JOIN channels c ON c.id = i.channel_id
                GROUP BY c.id
                ORDER BY observed DESC
            """).fetchall()]
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return rows


def import_channel_ids(runtime, path):
    """Import YouTube UC... channel IDs from a JSON file (e.g. Tampermonkey export) into pipeline_channels."""
    uc_re = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    items = payload if isinstance(payload, list) else payload.get("channels", [])
    imported = 0
    unmatched = []
    with closing_database(connect(runtime.db)) as db:
        init_state(db)
        channels = db.execute("SELECT id, prefix, yt_url FROM channels").fetchall()
        by_id = {c["id"]: c for c in channels}
        by_prefix = {(c["prefix"] or "").strip().casefold(): c for c in channels}
        by_handle = {}
        for c in channels:
            m = re.search(r"/@([^/?#]+)", c["yt_url"] or "", re.I)
            if m:
                by_handle[m[1].casefold()] = c
        with db:
            for item in items:
                uc = (item.get("youtube_channel_id") or item.get("channel_id") or item.get("uc_id") or "").strip()
                if not uc_re.fullmatch(uc):
                    continue
                target = None
                if isinstance(item.get("id"), int) and item["id"] in by_id:
                    target = by_id[item["id"]]
                if not target and item.get("prefix"):
                    target = by_prefix.get(str(item["prefix"]).strip().casefold())
                if not target and item.get("handle"):
                    target = by_handle.get(str(item["handle"]).lstrip("@").strip().casefold())
                if not target and item.get("url"):
                    m = re.search(r"/@([^/?#]+)", str(item["url"]), re.I)
                    if m:
                        target = by_handle.get(m[1].casefold())
                if target:
                    db.execute(
                        "INSERT INTO pipeline_channels(channel_id, youtube_channel_id, last_discovered_at) VALUES (?,?,NULL) "
                        "ON CONFLICT(channel_id) DO UPDATE SET youtube_channel_id=excluded.youtube_channel_id",
                        (target["id"], uc),
                    )
                    imported += 1
                else:
                    unmatched.append(item)
    result = dict(imported=imported, unmatched=len(unmatched))
    print(json.dumps(result, ensure_ascii=False))
    return result


def import_videos(runtime, path):
    """Import manually collected YouTube video IDs from JSON (e.g. Tampermonkey export) into videos as PENDING."""
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    items = payload if isinstance(payload, list) else payload.get("videos", [])
    inserted = 0
    already_present = 0
    unmatched = 0
    with closing_database(connect(runtime.db)) as db:
        init_state(db)
        channels = db.execute("SELECT id, prefix, yt_url FROM channels").fetchall()
        pc_rows = db.execute("SELECT channel_id, youtube_channel_id FROM pipeline_channels").fetchall()
        by_id = {c["id"]: c for c in channels}
        by_prefix = {(c["prefix"] or "").strip().casefold(): c for c in channels}
        by_uc = {r["youtube_channel_id"]: by_id[r["channel_id"]] for r in pc_rows if r["channel_id"] in by_id and r["youtube_channel_id"]}
        by_handle = {}
        for c in channels:
            m = re.search(r"/@([^/?#]+)", c["yt_url"] or "", re.I)
            if m:
                by_handle[m[1].casefold()] = c
        with db:
            for item in items:
                vid = (item.get("youtube_id") or item.get("video_id") or item.get("id") or "").strip()
                if not VIDEO_ID.fullmatch(vid):
                    continue
                target = None
                cid_int = item.get("channel_db_id")
                if isinstance(cid_int, int) and cid_int in by_id:
                    target = by_id[cid_int]
                if not target and item.get("channel_uc_id"):
                    target = by_uc.get(str(item["channel_uc_id"]).strip())
                if not target and item.get("prefix"):
                    target = by_prefix.get(str(item["prefix"]).strip().casefold())
                if not target and item.get("handle"):
                    target = by_handle.get(str(item["handle"]).lstrip("@").strip().casefold())
                if not target and item.get("channel_url"):
                    m = re.search(r"/@([^/?#]+)", str(item["channel_url"]), re.I)
                    if m:
                        target = by_handle.get(m[1].casefold())
                if not target:
                    unmatched += 1
                    continue
                title = str(item.get("title") or "").strip()
                upload_date = str(item.get("upload_date") or "").strip()
                if upload_date and not re.fullmatch(r"\d{8}", upload_date):
                    upload_date = ""
                rc = db.execute(
                    "INSERT OR IGNORE INTO videos(channel_id,youtube_id,title,upload_date,status) VALUES (?,?,?,?,'PENDING')",
                    (target["id"], vid, title, upload_date),
                ).rowcount
                if rc:
                    inserted += 1
                else:
                    already_present += 1
    result = dict(inserted=inserted, already_present=already_present, unmatched_channel=unmatched)
    print(json.dumps(result, ensure_ascii=False))
    return result


def apply_video_triage(runtime, path):
    """Apply manual triage decisions (SKIPPED_SHORT, SKIPPED_MUSIC, SKIPPED_NO_SUBS, UNAVAILABLE) from Tampermonkey JSON."""
    allowed = {"SKIPPED_SHORT", "SKIPPED_MUSIC", "SKIPPED_NO_SUBS", "UNAVAILABLE"}
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    items = payload if isinstance(payload, list) else payload.get("decisions", [])
    updated = 0
    with closing_database(connect(runtime.db)) as db:
        init_state(db)
        with db:
            for item in items:
                vid = (item.get("youtube_id") or "").strip()
                status = (item.get("status") or "").strip().upper()
                if not VIDEO_ID.fullmatch(vid) or status not in allowed:
                    continue
                rc = db.execute(
                    "UPDATE videos SET status=? WHERE youtube_id=? AND trim(COALESCE(transcript,''))=''",
                    (status, vid),
                ).rowcount
                if rc:
                    updated += 1
                    db.execute("DELETE FROM pipeline_attempts WHERE youtube_id=?", (vid,))
    result = dict(updated=updated)
    print(json.dumps(result, ensure_ascii=False))
    return result


def exclude_known_shorts(runtime):
    """Mark obvious Shorts (#short/#shorts in title or duration < min_video_duration_seconds) without network calls."""
    min_dur = int(runtime.policy.get("min_video_duration_seconds", 60))
    with closing_database(connect(runtime.db)) as db:
        init_state(db)
        rows = db.execute("""
            SELECT youtube_id, title, duration
            FROM videos
            WHERE trim(COALESCE(transcript,''))=''
              AND COALESCE(status,'') IN ('', 'PENDING', 'ERR_429_BLOCK')
        """).fetchall()
        to_skip = []
        for r in rows:
            title = (r["title"] or "").lower()
            dur = r["duration"]
            is_short_title = bool(re.search(r"#shorts?\b", title))
            is_short_dur = isinstance(dur, (int, float)) and 0 < dur < min_dur
            if is_short_title or is_short_dur:
                to_skip.append(r["youtube_id"])
        with db:
            for vid in to_skip:
                db.execute("UPDATE videos SET status='SKIPPED_SHORT' WHERE youtube_id=? AND trim(COALESCE(transcript,''))=''", (vid,))
                db.execute("DELETE FROM pipeline_attempts WHERE youtube_id=?", (vid,))
    result = dict(excluded_shorts=len(to_skip))
    print(json.dumps(result, ensure_ascii=False))
    return result


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def acquisition_lock(runtime):
    # OS lock releases automatically after a crash; no process killing or stale
    # PID deletion, and only one network worker per installation.
    runtime.work.mkdir(parents=True, exist_ok=True)
    handle = (runtime.work/"acquisition.lock").open("a+b")
    try:
        if handle.seek(0, 2) == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise RuntimeError("Un autre traitement d'acquisition est actif ; aucun appel YouTube lancé.")
    try:
        yield
    finally:
        handle.close()


def pause_guard(db):
    row = db.execute("SELECT value FROM pipeline_control WHERE key='youtube_pause_until'").fetchone()
    if row and row[0] > now():
        raise RuntimeError(f"YouTube suspendu jusqu'à {row[0]} UTC (HTTP 429).")


def record_failure(db, ident, status, hours):
    due = (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")
    with db:
        db.execute("UPDATE videos SET status=? WHERE youtube_id=? AND COALESCE(transcript,'')=''", (status, ident))
        db.execute("""INSERT INTO pipeline_attempts VALUES (?,1,?,?,?)
        ON CONFLICT(youtube_id) DO UPDATE SET attempts=attempts+1,
        last_error=excluded.last_error,next_attempt_at=excluded.next_attempt_at,updated_at=excluded.updated_at""",
                   (ident, status, due, now()))


def rate_limit(db, output, ident=None, retry_after_seconds=None):
    if re.search(r"HTTP(?: Error)?\s*429|Too Many Requests", output, re.I):
        streak_row = db.execute("SELECT value FROM pipeline_control WHERE key='youtube_429_streak'").fetchone()
        streak = int(streak_row[0]) if streak_row and str(streak_row[0]).isdigit() else 0
        pause_minutes = min(720, HTTP_429_PAUSE_MINUTES * (2 ** min(streak, 4)))
        if retry_after_seconds and retry_after_seconds > pause_minutes * 60:
            pause_minutes = min(720, (retry_after_seconds + 59) // 60)
        due = (datetime.now(timezone.utc)+timedelta(minutes=pause_minutes)).strftime("%Y-%m-%d %H:%M:%S")
        if ident:
            record_failure(db, ident, "ERR_429_BLOCK", pause_minutes / 60)
        with db:
            db.execute("INSERT OR REPLACE INTO pipeline_control VALUES ('youtube_pause_until',?)", (due,))
            db.execute("INSERT OR REPLACE INTO pipeline_control VALUES ('youtube_429_streak',?)", (str(streak + 1),))
        raise RuntimeError(f"HTTP 429 : arrêt global ({pause_minutes} min), reprise après {due} UTC.")


def yt_args(runtime):
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        local_cookie = Path(local_app) / "NotebookLM-Pipeline" / "cookie.txt"
        if local_cookie.exists():
            return ["--cookies", str(local_cookie)]
    cookie = runtime.root / "RESOURCES" / "cookie.txt"
    if cookie.exists():
        return ["--cookies", str(cookie)]
    browser = runtime.policy.get("cookies_browser") or "firefox"
    return ["--cookies-from-browser", str(browser)]


def youtube_failure_diagnostic(runtime, output, returncode, args, ident=None):
    # Persist only known categories, never raw stderr, URLs, cookies or paths.
    rules = {
        'http_429': r'HTTP(?: Error)?\s*429|Too Many Requests',
        'page_reload_required': r'page needs to be reloaded',
        'authentication_required': r'Sign in to confirm|login required|authentication required',
        'cookie_access_failed': r'could not (?:copy|find|read).*cookie|failed to decrypt|cookie database.*(?:locked|not found)',
        'javascript_runtime_missing': r'no supported JavaScript runtime|JavaScript runtime.*not found',
        'video_unavailable': r'Video unavailable|Private video|video has been removed',
        'members_only': r'Join this channel to get access|members-only content|available to this channel.s members',
        'http_403': r'HTTP(?: Error)?\s*403',
        'network_timeout': r'timed out|timeout',
        'outdated_extractor': r'older than 90 days',
    }
    categories = [name for name, pattern in rules.items() if re.search(pattern, output, re.I)]
    diagnostic = dict(created_at=now(), returncode=returncode,
                      youtube_id=ident if ident and VIDEO_ID.fullmatch(ident) else None,
                      operation='subtitles' if '--load-info-json' in args else 'discovery' if '--flat-playlist' in args else 'metadata',
                      categories=categories or ['unclassified_extractor_error'])
    target = runtime.database_dir/'network_diagnostics'/f'{time.time_ns()}.json'
    atomic_json(target, diagnostic)
    return target, diagnostic['categories']


_YT_CMD_CACHE = None


def yt_cmd(runtime):
    """Prefer local Python yt_dlp module (~1s) over PyInstaller yt-dlp.exe on Drive (~72s)."""
    global _YT_CMD_CACHE
    if _YT_CMD_CACHE is not None:
        return list(_YT_CMD_CACHE)
    if importlib.util.find_spec("yt_dlp") is not None:
        _YT_CMD_CACHE = (sys.executable, "-m", "yt_dlp")
        return list(_YT_CMD_CACHE)
    sys_py = shutil.which("python")
    if sys_py and Path(sys_py).resolve() != Path(sys.executable).resolve():
        try:
            probe = subprocess.run(
                [sys_py, "-c", "import importlib.util,sys;sys.exit(0 if importlib.util.find_spec('yt_dlp') else 1)"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
            )
            if probe.returncode == 0:
                _YT_CMD_CACHE = (sys_py, "-m", "yt_dlp")
                return list(_YT_CMD_CACHE)
        except (OSError, subprocess.SubprocessError):
            pass
    _YT_CMD_CACHE = (str(runtime.bin / "yt-dlp.exe"),)
    return list(_YT_CMD_CACHE)


def run_yt(runtime, db, args, ident=None):
    pause_guard(db)
    process = subprocess.Popen([*yt_cmd(runtime), *yt_args(runtime),
                                "--sleep-requests", "2", "--retries", "2", *args],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace")
    deadline = time.monotonic() + getattr(runtime,'network_timeout_seconds',1800)
    last_space_check = time.monotonic()
    try:
        while True:
            try:
                output, errors = process.communicate(timeout=1)
                break
            except subprocess.TimeoutExpired:
                now_mono = time.monotonic()
                if now_mono - last_space_check >= 30:
                    runtime.check_space()
                    last_space_check = now_mono
                if now_mono > deadline:
                    raise RuntimeError("Délai yt-dlp dépassé")
    except BaseException:
        process.kill()
        process.communicate()
        raise
    runtime.check_space()
    diagnostic = None
    combined = output + errors
    if process.returncode or re.search(r"HTTP(?: Error)?\s*429|Too Many Requests", combined, re.I):
        diagnostic = youtube_failure_diagnostic(runtime, combined, process.returncode, args, ident)
    rate_limit(db, combined, ident)
    if process.returncode:
        raise RuntimeError("Échec yt-dlp : " + ', '.join(diagnostic[1]) + "; diagnostic local " + str(diagnostic[0]))
    with db:
        db.execute("INSERT OR REPLACE INTO pipeline_control VALUES ('youtube_429_streak','0')")
    return output


def caption_inventory(runtime):
    """Index legacy filenames once; do not hydrate caption contents during scan."""
    index = {}
    excluded_dirs = {'.git', 'RESOURCES', '__pycache__', 'assets', 'ALL_PACKS', 'DATABASE', 'SCRIPTS', 'scratch'}
    for folder, dirs, files in os.walk(runtime.root):
        dirs[:] = [d for d in dirs if d not in excluded_dirs]
        for name in files:
            match = re.search(r'\.([a-z]{2}(?:-[A-Za-z0-9]+)?)\.(vtt|srt)(\.gz)?$', name)
            ident = video_id(name)
            if ident and re.search(r'\.(vtt|srt)(\.gz)?$',name,re.I):
                index.setdefault((ident, match[1] if match else 'und'), []).append(Path(folder)/name)
    return index


def local_caption(index, ident, languages):
    for lang in languages:
        for path in index.get((ident, lang), []):
            try:
                payload = path.read_bytes()
                raw = (gzip.decompress(payload) if path.suffix == '.gz' else payload).decode('utf-8-sig')
                if clean_captions(raw):
                    return lang, raw, 'srt' if '.srt' in path.suffixes else 'vtt'
            except (OSError, UnicodeError, EOFError):
                # A damaged local source is retained; try another source or network.
                continue
    return None


def caption_metadata(runtime, db, ident):
    """Reuse recent private extraction results after a subtitle-only failure."""
    folder=runtime.work/'caption-metadata'
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/f'{ident}.json'
    for old in folder.glob('*.json'):
        if time.time()-old.stat().st_mtime>6*3600:
            old.unlink()
    if path.exists():
        try:
            info=json.loads(path.read_text(encoding='utf-8'))
            if info.get('id')==ident:return info,path
        except (ValueError,OSError):pass
    info=json.loads(run_yt(runtime,db,['--skip-download','--dump-single-json',f'https://www.youtube.com/watch?v={ident}'],ident))
    # Keep only the fields needed by --load-info-json; never persist cookies.
    saved={k:info[k] for k in ['id','title','webpage_url','extractor','extractor_key','subtitles','automatic_captions','http_headers'] if k in info}
    def without_secrets(value):
        if isinstance(value,dict):
            return {k:without_secrets(v) for k,v in value.items() if k.lower() not in {'cookie','cookies','authorization','proxy-authorization','set-cookie'}}
        if isinstance(value,list):return [without_secrets(v) for v in value]
        return value
    saved=without_secrets(saved)
    if saved.get('id')==ident:
        runtime.check_space(32*1024**2)
        atomic_json(path,saved)
    return info,path


def sync(runtime, channel=None, force=False, limit=500, offline=False, youtube_ids=None, captions=None, pending_only=False):
    if not 1 <= limit <= 500:
        raise ValueError('La synchronisation est limitée à 1–500 vidéos par lancement')
    if youtube_ids is not None:
        youtube_ids = list(dict.fromkeys(youtube_ids))
        if not youtube_ids:
            return
        if len(youtube_ids)>500 or any(not VIDEO_ID.fullmatch(ident) for ident in youtube_ids):
            raise ValueError('Liste d’identifiants YouTube invalide ou trop grande')
    with closing_database(connect(runtime.db)) as db:
        init_state(db)
        pause_guard(db)
        # A targeted worker has no queue to rank. For batches aggregate once per channel.
        rank = "0.5"
        join = ""
        if youtube_ids is None or len(youtube_ids) > 1:
            rank = "COALESCE(stats.success_rate, 0.5)"
            join = """LEFT JOIN (
                SELECT channel_id, AVG(CASE WHEN outcome LIKE 'acquired%' THEN 1.0 ELSE 0.0 END) AS success_rate
                FROM pipeline_caption_intel GROUP BY channel_id
            ) stats ON stats.channel_id=v.channel_id"""
        sql = f"""SELECT v.youtube_id,v.channel_id,v.upload_date,c.lang_config,
        {rank} AS channel_yield
        FROM videos v JOIN channels c ON c.id=v.channel_id
        {join}
        LEFT JOIN pipeline_attempts a ON a.youtube_id=v.youtube_id
        WHERE COALESCE(v.transcript,'')='' AND COALESCE(v.status,'') NOT IN
        ('PREMIUM','SKIPPED_SHORT','SKIPPED_MUSIC','SKIPPED_NO_SUBS','UNAVAILABLE') """
        if not (force or offline):
            sql += " AND COALESCE(v.status,'') != 'ERR_MEMBERS_ONLY'"
        args = []
        if youtube_ids is not None:
            sql += " AND v.youtube_id IN (" + ','.join('?' for _ in youtube_ids) + ")"
            args.extend(youtube_ids)
        if channel:
            sql += " AND c.prefix=?"
            args.append(channel)
        if not force:
            sql += " AND (a.next_attempt_at IS NULL OR a.next_attempt_at<=?)"
            args.append(now())
        if pending_only:
            sql += " AND v.status='PENDING' AND a.youtube_id IS NULL"
        rows = db.execute(sql + " ORDER BY channel_yield DESC, v.upload_date DESC, v.id LIMIT ?", [*args,limit]).fetchall()
        runtime.archive.mkdir(parents=True, exist_ok=True)
        runtime.work.mkdir(parents=True, exist_ok=True)
        if captions is None:
            captions = caption_inventory(runtime) if rows else {}
        consecutive_dl_fails = 0
        for row in rows:
            ident = row["youtube_id"]
            if not VIDEO_ID.fullmatch(ident):
                raise ValueError("ID YouTube invalide dans la base")
            langs = ["en-orig", "en", "fr-orig", "fr"] if row["lang_config"] == "en" else ["fr-orig", "fr", "en-orig", "en"]
            cached = local_caption(captions, ident, langs)
            if offline and not cached:
                raise RuntimeError(f'{ident}: aucun sous-titre local exploitable ; aucun appel réseau en mode hors ligne')
            try:
                if cached:
                    lang, raw, caption_format = cached
                    archive = runtime.archive/f"{ident}.{lang}.{caption_format}.gz"
                    source = "cached-captions"
                else:
                    runtime.check_space(64*1024**2)
                    info, metadata_cache = caption_metadata(runtime, db, ident)
                    min_dur = int(runtime.policy.get("min_video_duration_seconds", 0) or 0)
                    info_dur = info.get("duration")
                    if runtime.policy.get("skip_shorts") and isinstance(info_dur, (int, float)) and 0 < info_dur < (min_dur or 60):
                        metadata_cache.unlink(missing_ok=True)
                        with db:
                            db.execute("UPDATE videos SET status='SKIPPED_SHORT' WHERE youtube_id=? AND COALESCE(transcript,'')=''", (ident,))
                            db.execute("DELETE FROM pipeline_attempts WHERE youtube_id=?", (ident,))
                        record_caption_intel(db, ident, row["channel_id"], "skipped_short", [], [], row["upload_date"])
                        print(f"{ident}: ignoré (vidéo courte {int(info_dur)}s < {min_dur or 60}s)")
                        continue
                    human, automatic = info.get("subtitles", {}), info.get("automatic_captions", {})
                    selected = next(((lang, human[lang], "youtube-human") for lang in langs if human.get(lang)), None)
                    if not selected:
                        selected = next(((lang, automatic[lang], "youtube-auto") for lang in langs if automatic.get(lang)), None)
                    if not selected:
                        metadata_cache.unlink(missing_ok=True)
                        cooldown_h = adaptive_no_sub_cooldown_hours(db, row["channel_id"], row["upload_date"], list(human.keys()), list(automatic.keys()))
                        record_caption_intel(db, ident, row["channel_id"], "no_en_fr", list(human.keys()), list(automatic.keys()), row["upload_date"])
                        record_failure(db, ident, "ERR_NO_EN_FR", cooldown_h)
                        continue
                    lang, formats, source = selected
                    fmt = next((f for f in formats if f.get("ext") == "vtt"), None)
                    if not fmt:
                        metadata_cache.unlink(missing_ok=True)
                        cooldown_h = adaptive_no_sub_cooldown_hours(db, row["channel_id"], row["upload_date"], list(human.keys()), list(automatic.keys()))
                        record_caption_intel(db, ident, row["channel_id"], "no_vtt_format", list(human.keys()), list(automatic.keys()), row["upload_date"])
                        record_failure(db, ident, "ERR_NO_EN_FR", cooldown_h)
                        continue
                    # Reuse already extracted metadata in yt-dlp, avoiding a second video extraction.
                    info["subtitles"] = {lang: formats}
                    info["automatic_captions"] = {}
                    with tempfile.TemporaryDirectory(dir=runtime.work, prefix="subs-") as work:
                        metadata = Path(work)/"info.json"
                        metadata.write_text(json.dumps(info), encoding="utf-8")
                        run_yt(runtime, db, ["--load-info-json", str(metadata), "--skip-download", "--write-subs",
                                           "--sub-langs", lang, "--sub-format", "vtt", "--sleep-subtitles", "5",
                                           "--output", str(Path(work)/"caption.%(ext)s")], ident)
                        files = list(Path(work).glob("*.vtt"))
                        if len(files) != 1:
                            raise RuntimeError("Sous-titres VTT absents ou ambigus")
                        raw = files[0].read_text(encoding="utf-8-sig")
                    archive = runtime.archive/f"{ident}.{lang}.vtt.gz"
                    metadata_cache.unlink(missing_ok=True)
                temporary = archive.with_suffix(".gz.tmp")
                try:
                    temporary.write_bytes(gzip.compress(raw.encode("utf-8"), mtime=0))
                    if gzip.decompress(temporary.read_bytes()).decode("utf-8") != raw:
                        raise RuntimeError("Vérification de l'archive impossible")
                    os.replace(temporary, archive)
                finally:
                    temporary.unlink(missing_ok=True)
                text = clean_captions(raw)
                if not text.strip():
                    record_failure(db, ident, "ERR_TOO_SHORT", 168)
                    continue
                with db:
                    updated = update_video_transcript(db, ident, text, f"SUCCESS ({lang})")
                    if updated:
                        db.execute("INSERT OR REPLACE INTO pipeline_transcripts VALUES (?,?,?,?,?,?,?)",
                                   (ident, lang, source, str(archive), hashlib.sha256(raw.encode()).hexdigest(), CAPTION_VERSION, now()))
                    db.execute("DELETE FROM pipeline_attempts WHERE youtube_id=?", (ident,))
                if not cached:
                    record_caption_intel(db, ident, row["channel_id"], f"acquired:{source}", [lang] if source == "youtube-human" else [], [lang] if source == "youtube-auto" else [], row["upload_date"])
                consecutive_dl_fails = 0
                print(f"{ident}: transcription enregistrée, source compressée conservée")
            except (OSError, ValueError, subprocess.TimeoutExpired, RuntimeError) as error:
                # A global rate limit must stop the entire queue.
                pause_guard(db)
                if "members_only" in str(error):
                    with db:
                        db.execute("UPDATE videos SET status='ERR_MEMBERS_ONLY' WHERE youtube_id=? AND COALESCE(transcript,'')=''", (ident,))
                        db.execute("DELETE FROM pipeline_attempts WHERE youtube_id=?", (ident,))
                    print(f"{ident}: ignoré (réservé aux membres)")
                    time.sleep(3)
                    continue
                elif "video_unavailable" in str(error):
                    record_failure(db, ident, "UNAVAILABLE", 24 * 30)
                else:
                    record_failure(db, ident, "ERR_DL_FAIL", 24)
                    consecutive_dl_fails += 1
                print(f"{ident}: {error}")
                if consecutive_dl_fails >= 5:
                    raise RuntimeError("Arrêt préventif : 5 échecs yt-dlp consécutifs (vérifiez les diagnostics réseau).")
            runtime.check_space()
            if not cached:
                d_min = float(runtime.policy.get("inter_video_delay_min_seconds", 5))
                d_max = float(runtime.policy.get("inter_video_delay_max_seconds", d_min))
                delay = random.uniform(d_min, max(d_min, d_max)) if d_max > d_min else d_min
                time.sleep(delay)


def discover(runtime, channel=None, playlist_limit=50, *, playlist_only=False):
    if not 1<=playlist_limit<=50:raise ValueError('Discovery limit must be between 1 and 50')
    with closing_database(connect(runtime.db)) as db:
        init_state(db)
        pause_guard(db)
        channels = db.execute("SELECT * FROM channels" + (" WHERE prefix=?" if channel else ""), (channel,) if channel else ()).fetchall()
        for chan in channels:
            stored = db.execute("SELECT youtube_channel_id FROM pipeline_channels WHERE channel_id=?", (chan["id"],)).fetchone()
            match = re.search(r"channel/(UC[A-Za-z0-9_-]{22})", chan["yt_url"] or "")
            cid = stored[0] if stored and stored[0] else match[1] if match else None
            entries = None
            if cid and not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", cid):
                cid = None
            if cid and not playlist_only:
                try:
                    request = urllib.request.Request(f"https://www.youtube.com/feeds/videos.xml?channel_id={cid}", headers={"User-Agent": "NotebookLM-Pipeline/16"})
                    with urllib.request.urlopen(request, timeout=30) as response:
                        feed = ET.fromstring(response.read(2*1024**2))
                    entries = [{"id": e.findtext("{http://www.youtube.com/xml/schemas/2015}videoId"),
                                "title": e.findtext("{http://www.w3.org/2005/Atom}title"),
                                "upload_date": (e.findtext("{http://www.w3.org/2005/Atom}published") or "")[:10].replace("-", "")}
                               for e in feed.findall("{http://www.w3.org/2005/Atom}entry")]
                except urllib.error.HTTPError as error:
                    ra = error.headers.get("Retry-After") if error.headers else None
                    ra_sec = int(ra) if ra and ra.isdigit() else None
                    rate_limit(db, f"HTTP {error.code}", retry_after_seconds=ra_sec)
                except (OSError, ET.ParseError):
                    pass
            if entries is None:
                # Bounded catch-up, not a complete historical inventory.
                url = (chan["yt_url"] or "").strip()
                parts = urllib.parse.urlsplit(url)
                if parts.scheme not in {"https", "http"} or parts.netloc.lower() not in {
                    "www.youtube.com", "youtube.com", "m.youtube.com", "music.youtube.com"
                } or any(c.isspace() for c in url):
                    raise ValueError(f"URL YouTube invalide pour la chaîne {chan['prefix']}")
                # A bare channel URL can return tab playlists instead of video IDs.
                path = parts.path.rstrip("/")
                if re.fullmatch(r"/(?:channel/UC[A-Za-z0-9_-]{22}|@[^/]+|(?:c|user)/[^/]+)", path):
                    url = parts._replace(path=path + "/videos").geturl()
                output = run_yt(runtime, db, ["--flat-playlist", "--playlist-end", str(playlist_limit),
                                              "--dump-single-json", "--", url])
                info = json.loads(output)
                cid = info.get("channel_id") or cid
                entries = info.get("entries", [])
            inserted = 0
            with db:
                for entry in entries[:playlist_limit]:
                    if not isinstance(entry, dict):
                        continue
                    ident = entry.get("id") or ""
                    if not VIDEO_ID.fullmatch(ident):
                        continue
                    inserted += db.execute("INSERT OR IGNORE INTO videos(channel_id,youtube_id,title,upload_date,status) VALUES(?,?,?,?, 'PENDING')",
                                           (chan["id"], ident, entry.get("title") or "", entry.get("upload_date") or "")).rowcount
                db.execute("INSERT OR REPLACE INTO pipeline_channels VALUES (?,?,?)", (chan["id"], cid, now()))
            print(f"{chan['prefix']}: {inserted} nouvelles vidéos")
            time.sleep(2)


def audit(runtime):
    # A single DB scan, no content hydration of media, no deletion.
    with closing_database(connect(runtime.db, readonly=True)) as db:
        videos = {r[0]: (r[1], r[2]) for r in db.execute("SELECT youtube_id,status,length(trim(COALESCE(transcript,''))) FROM videos")}
    candidates, sizes = [], {}
    scan_errors = []
    pending = [runtime.root]
    visited = 0
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                files = []
                for entry in entries:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in {'.git','__pycache__'}:
                            pending.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        # Windows caches size and timestamps in the directory entry;
                        # avoid one remote stat request per file on Drive.
                        files.append((Path(entry.path), entry.stat(follow_symlinks=False)))
        except OSError as error:
            scan_errors.append(str(error))
            continue
        for path, stat in files:
            name = path.name
            size = stat.st_size
            visited += 1
            if visited % 10000 == 0:
                print(f"Inventaire : {visited} fichiers, aucune lecture de contenu média", flush=True)
            top = path.relative_to(runtime.root).parts[0]
            sizes[top] = sizes.get(top, 0) + size
            if path.suffix.lower() not in {".mp4", ".webm", ".mp3", ".m4a", ".mkv", ".opus", ".wav"}:
                continue
            ident = video_id(name)
            status, length = videos.get(ident, (None, 0))
            candidate = bool(length and status and status.startswith("SUCCESS"))
            candidates.append(dict(FileName=name, SizeMB=round(size/1024**2, 2), Path=path.as_posix(),
                                   YoutubeId=ident, SafeToPurge=candidate, DbStatus=status, TranscriptLen=length,
                                   RequiresBackupVerification=True, SizeBytes=size, ModifiedNs=stat.st_mtime_ns))
    stats = {name: round(size/1024**2, 2) for name, size in sizes.items()}
    stats["Total_Project_MB"] = round(sum(sizes.values())/1024**2, 2)
    stats["Wasted_MB"] = round(sum(c["SizeMB"] for c in candidates if c["SafeToPurge"]), 2)
    atomic_json(runtime.database_dir/"storage_report.json", dict(Stats=stats, Candidates=candidates,
                GeneratedAt=now(), Complete=not scan_errors, Errors=scan_errors,
                Scope="Logical file sizes on Drive, not physical local disk usage. Candidates require verified backup before deletion."))
    print(f"Audit terminé : {len(candidates)} médias ; aucune suppression.")


def migrate(runtime, local_root=None):
    if runtime.config:
        raise RuntimeError("Une configuration locale existe déjà ; migration non répétée.")
    key = hashlib.sha256(str(runtime.root).casefold().encode()).hexdigest()[:12]
    target = Path(local_root) if local_root else Path(os.environ["LOCALAPPDATA"])/"NotebookLM-Pipeline"/key
    target = target.resolve()
    if target == runtime.root or runtime.root in target.parents:
        raise ValueError("Le répertoire local doit être distinct du projet Drive")
    source = runtime.db
    source_size = source.stat().st_size
    required = source_size * 2 + GIB
    if required > BUDGET_BYTES:
        raise RuntimeError("Base trop volumineuse pour migrer avec vérification dans le budget de 10 Go")
    target.mkdir(parents=True, exist_ok=True)
    if any(target.iterdir()):
        raise RuntimeError("Le répertoire de migration doit être vide")
    if shutil.disk_usage(target).free < required:
        raise RuntimeError("Espace insuffisant pour la migration")
    temporary = target/"PIPELINE_V15.migrating.db"
    destination = target/"PIPELINE_V15.db"
    # Caller must first stop project workers. Do not reserve a write lock on
    # Drive: some providers block a second reader while such a lock is held.
    last_progress = [time.monotonic()]
    started = time.monotonic()
    def progress(status, remaining, total):
        if time.monotonic()-started > 1800:
            raise RuntimeError("Migration trop lente : arrêt après 30 minutes, source conservée")
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic()-started > 30:
            raise RuntimeError("Base verrouillée : migration annulée sans activer la copie")
        if time.monotonic()-last_progress[0] >= 5:
            print(f"Copie SQLite : {total-remaining}/{total} pages", flush=True)
            last_progress[0] = time.monotonic()
    try:
        with closing_database(connect(source, readonly=True)) as src:
            revision = src.execute("PRAGMA data_version").fetchone()[0]
            journal = src.execute("PRAGMA journal_mode").fetchone()[0]
            if journal.lower() == "wal":
                # Main-file copying is unsafe in WAL mode: use SQLite's API.
                with closing_database(sqlite3.connect(temporary)) as dst:
                    src.backup(dst, pages=8192, progress=progress)
            else:
                # In rollback-journal mode, a SQLite SHARED read transaction
                # prevents main-file commits while a sequential Drive read avoids
                # thousands of small remote page reads. Never copy a WAL database.
                src.execute("BEGIN")
                src.execute("SELECT count(*) FROM sqlite_master").fetchone()
                with source.open("rb") as incoming, temporary.open("xb") as outgoing:
                    transferred = 0
                    while block := incoming.read(4*1024**2):
                        outgoing.write(block)
                        transferred += len(block)
                        progress(0, max(0, (source_size-transferred)//4096), source_size//4096)
                    outgoing.flush()
                    os.fsync(outgoing.fileno())
                src.rollback()
            with closing_database(connect(temporary, readonly=True)) as dst:
                if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("La sauvegarde SQLite ne passe pas quick_check")
                for table in ("videos", "channels"):
                    if src.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != dst.execute(f"SELECT count(*) FROM {table}").fetchone()[0]:
                        raise RuntimeError("Comptages différents après sauvegarde")
            if src.execute("PRAGMA data_version").fetchone()[0] != revision:
                raise RuntimeError("La source a changé pendant la migration : activation annulée")
        os.replace(temporary, destination)
        (target/"cache").mkdir()
        config = dict(DatabasePath=str(destination), TempPath=str(target/"cache"),
                      LocalRoot=str(target), BudgetBytes=BUDGET_BYTES,
                      SourceDatabase=str(source), ActivatedAt=now())
        atomic_json(runtime.config_path, config)
        print(f"Base locale vérifiée : {destination}. Source conservée sur Drive. Budget : 10 Go.")
    finally:
        temporary.unlink(missing_ok=True)


def snapshot_database(runtime, marker):
    proof = json.loads(marker.read_text(encoding="utf-8"))
    name = proof.get("filename", "")
    if Path(name).name != name or not name:
        raise ValueError("Nom de sauvegarde invalide")
    source = marker.with_name(name)
    if not proof.get("verified") or proof.get("owner") != "notebooklm-pipeline":
        raise ValueError("Sauvegarde non vérifiée")
    if not name.endswith(".gz"):
        return source
    runtime.work.mkdir(parents=True, exist_ok=True)
    cached = runtime.work/("deletion-verified-"+proof["sha256"]+".db")
    def digest(path):
        h = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(8*1024**2), b""): h.update(block)
        return h.hexdigest()
    if cached.exists() and cached.stat().st_size == proof["size"] and digest(cached) == proof["sha256"]:
        return cached
    runtime.check_space(proof["size"]+64*1024**2)
    with tempfile.NamedTemporaryFile(dir=runtime.work, suffix=".restoring", delete=False) as output:
        temporary = Path(output.name)
        try:
            with gzip.open(source,"rb") as incoming:
                shutil.copyfileobj(incoming,output,8*1024**2)
        except BaseException:
            output.close(); temporary.unlink(missing_ok=True); raise
    try:
        if temporary.stat().st_size != proof["size"] or digest(temporary) != proof["sha256"]:
            raise ValueError("Sauvegarde restaurée différente")
        os.replace(temporary,cached)
    finally:
        temporary.unlink(missing_ok=True)
    return cached


def backup(runtime):
    folder = runtime.database_dir/"snapshots"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    compress = bool(runtime.policy.get('compress_verified_backups', False))
    path = folder/("PIPELINE_"+stamp+(".db.gz" if compress else ".db"))
    temporary = path.with_suffix(path.suffix + ".tmp")
    runtime.work.mkdir(parents=True,exist_ok=True)
    runtime.check_space(runtime.db.stat().st_size+64*1024**2)
    try:
        # Build, verify, and (if enabled) compress locally, then stream once to Drive.
        with tempfile.TemporaryDirectory(dir=runtime.work,prefix='snapshot-') as work:
            staged=Path(work)/'snapshot.db'
            with closing_database(connect(runtime.db, readonly=True)) as src, closing_database(sqlite3.connect(staged)) as dst:
                src.backup(dst,pages=8192)
                if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("Échec de vérification de la sauvegarde")
            uncompressed_size = staged.stat().st_size
            digest = hashlib.sha256()
            if compress:
                staged_gz = Path(work)/'snapshot.db.gz'
                with staged.open('rb') as incoming, gzip.open(staged_gz, 'wb') as outgoing:
                    for block in iter(lambda: incoming.read(8*1024**2), b''):
                        outgoing.write(block)
                        digest.update(block)
                restored_digest = hashlib.sha256()
                with gzip.open(staged_gz, 'rb') as incoming:
                    for block in iter(lambda: incoming.read(8*1024**2), b''):
                        restored_digest.update(block)
                if restored_digest.digest() != digest.digest():
                    raise ValueError('Sauvegarde compressée différente')
                wire_digest = hashlib.sha256()
                with staged_gz.open('rb') as incoming, temporary.open('xb') as outgoing:
                    for block in iter(lambda: incoming.read(4*1024**2), b''):
                        outgoing.write(block); wire_digest.update(block)
                    outgoing.flush(); os.fsync(outgoing.fileno())
                copied = hashlib.sha256()
                with temporary.open('rb') as incoming:
                    for block in iter(lambda: incoming.read(4*1024**2), b''):
                        copied.update(block)
                if copied.digest() != wire_digest.digest():
                    raise RuntimeError('La copie Drive diffère de la sauvegarde compressée vérifiée')
            else:
                with staged.open('rb') as incoming, temporary.open('xb') as outgoing:
                    for block in iter(lambda: incoming.read(4*1024**2), b''):
                        outgoing.write(block); digest.update(block)
                    outgoing.flush(); os.fsync(outgoing.fileno())
                copied = hashlib.sha256()
                with temporary.open('rb') as incoming:
                    for block in iter(lambda: incoming.read(4*1024**2), b''):
                        copied.update(block)
                if copied.digest() != digest.digest():
                    raise RuntimeError('La copie Drive diffère de la sauvegarde vérifiée')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    proof_data = dict(owner='notebooklm-pipeline', verified=True,
                      filename=path.name, size=uncompressed_size, sha256=digest.hexdigest(), verified_at=now())
    if compress:
        proof_data.update(compressed_size=path.stat().st_size, compression='gzip')
    marker_path = folder/("PIPELINE_"+stamp+".verified.json")
    atomic_json(marker_path, proof_data)
    retention = int(runtime.policy.get('verified_backup_retention', 3))
    if retention < 1:
        raise ValueError('Au moins une sauvegarde vérifiée doit être conservée')
    daily_retention = int(runtime.policy.get('daily_backup_retention', 0))
    verified = []
    for marker in folder.glob('PIPELINE_*.verified.json'):
        try:
            proof = json.loads(marker.read_text(encoding='utf-8'))
            candidate = marker.with_name(proof.get('filename','invalid'))
            if (proof.get('owner') == 'notebooklm-pipeline' and proof.get('verified') is True
                    and candidate.parent == folder and proof.get('filename') == candidate.name and candidate.is_file()
                    and not candidate.is_symlink() and candidate.stat().st_size == proof.get('compressed_size',proof.get('size'))
                    and re.fullmatch(r'[a-f0-9]{64}', proof.get('sha256',''))):
                verified.append((candidate,marker))
        except (OSError,ValueError):
            continue
    ordered = sorted(verified, reverse=True)
    keep = set(ordered[:retention])
    if daily_retention > 0:
        seen_days = set()
        for item in ordered:
            m = re.match(r'^PIPELINE_(\d{8})T', item[0].name)
            day = m[1] if m else None
            if day and day not in seen_days and len(seen_days) < daily_retention:
                seen_days.add(day)
                keep.add(item)
    for old, marker in ordered:
        if (old, marker) not in keep:
            old.unlink()
            marker.unlink()
    retained_hashes = {json.loads(marker.read_text(encoding='utf8'))['sha256']
                       for _, marker in keep}
    for cached in runtime.work.glob('deletion-verified-*.db'):
        match = re.fullmatch(r'deletion-verified-([a-f0-9]{64})\.db', cached.name)
        if not match or match[1] in retained_hashes or cached.is_symlink():
            continue
        if cached.resolve().parent != runtime.work.resolve():
            continue
        if any(Path(str(cached)+suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
            continue
        try:
            cached.unlink()
        except OSError:
            pass
    print(f"Sauvegarde SQLite vérifiée : {path}. Rétention : {retention} sauvegardes gérées.")


def quality_exclusions(runtime, db):
    """Only exclude the exact checked text; a later corrected text is eligible."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='pipeline_quality_exclusions'").fetchone():return {}
    rules=db.execute('SELECT * FROM pipeline_quality_exclusions').fetchall()
    result={}
    for rule in rules:
        ident=rule['youtube_id']
        if not VIDEO_ID.fullmatch(ident) or not re.fullmatch(r'[a-f0-9]{64}',rule['transcript_sha256']):
            raise ValueError('Invalid quality exclusion')
        row=db.execute('SELECT * FROM videos WHERE youtube_id=?',(ident,)).fetchone()
        if row and hashlib.sha256((row['transcript'] or '').encode('utf8')).hexdigest()==rule['transcript_sha256']:
            result[ident]=dict(row,quality_reason=rule['reason'])
    return result


class PackBuffer:
    """One bounded TXT with its source IDs and exact word count."""
    def __init__(self):
        self.parts = []
        self.ids = []
        self.words = 0

    def write(self, folder, name, manifest):
        data = ("\n\n".join(self.parts) + "\n").encode("utf-8")
        (folder / name).write_bytes(data)
        entry = dict(file=name, videos=self.ids, words=self.words,
                     sha256=hashlib.sha256(data).hexdigest())
        manifest.append(entry)
        return entry


def _pack_rows(db, cid):
    return db.execute("""
        SELECT youtube_id, title, upload_date, transcript FROM videos
        WHERE channel_id=? AND transcript IS NOT NULL AND transcript != ''
        ORDER BY upload_date, id
    """, (cid,))


def _fingerprinted_rows(rows, digest, excluded):
    # Include every field rendered in TXT, even edits that preserve text length.
    for row in rows:
        reason = excluded.get(row["youtube_id"], {}).get("quality_reason")
        digest.update(json.dumps([*tuple(row)[:3], reason], ensure_ascii=False).encode())
        digest.update(hashlib.sha256(row["transcript"].encode()).digest())
        yield row


def _reuse_packs(entry, stem, output, generation, manifest):
    files = entry.get("packs")
    if not isinstance(files, list) or not files:
        return False
    for number, item in enumerate(files, 1):
        name = f"{stem}{number}.txt"
        source = output / name
        if not isinstance(item, dict) or item.get("file") != name or source.is_symlink() or not source.is_file():
            return False
        if hashlib.sha256(source.read_bytes()).hexdigest() != item.get("sha256"):
            return False
    for item in files:
        shutil.copy2(output / item["file"], generation / item["file"])
    manifest.extend(files)
    return True


def _write_channel(rows, chan, excluded, limit, generation, stem, manifest):
    from caption_quality import MARKERS
    current = PackBuffer()
    written = []
    metadata = []
    for row in rows:
        ident = row["youtube_id"]
        if ident in excluded:
            continue
        if MARKERS["downloader_metadata"].search(row["transcript"]):
            metadata.append(ident)
            excluded[ident] = dict(channel_id=chan["id"], quality_reason="Downloader metadata instead of spoken transcript")
            continue
        words = row["transcript"].split()
        if not words:
            continue
        header = f"--- VIDEO: {row['title']} ({row['upload_date']}) https://www.youtube.com/watch?v={ident} ---"
        overhead = len(header.split())
        if overhead >= limit:
            raise ValueError("Titre plus long que la limite du pack")
        offset = 0
        while offset < len(words):
            if current.words + overhead >= limit:
                written.append(current.write(generation, f"{stem}{len(written)+1}.txt", manifest))
                current = PackBuffer()
            end = min(len(words), offset + limit - current.words - overhead)
            current.parts.append(header + "\n" + " ".join(words[offset:end]))
            current.ids.append(ident)
            current.words += overhead + end - offset
            offset = end
    return current, written, metadata


def estimate_pack_count(words):
    """Estimate from the transcript word count before headers or channel merging."""
    return ((words or 0) + DEFAULT_PACK_WORDS - 1) // DEFAULT_PACK_WORDS


def packs(runtime, word_limit=DEFAULT_PACK_WORDS, channel=None, merge_short=True, *, family=None, prefixes=None):
    if word_limit < 1:
        raise ValueError("La limite de mots doit être positive")
    base = runtime.root / "assets"
    if family is not None:
        if channel or not re.fullmatch(r"packs_[a-zA-Z0-9_-]+", family):
            raise ValueError("Nom de famille invalide")
        if not isinstance(prefixes, list) or not prefixes or not all(isinstance(p, str) and p.strip() for p in prefixes):
            raise ValueError("Liste de chaînes invalide")
    elif channel:
        base = base / "pilot-packs" / hashlib.sha256(channel.encode()).hexdigest()[:12]
    name = family or "packs"
    output = base / name
    if output.is_symlink() or (hasattr(output, "is_junction") and output.is_junction()):
        raise ValueError("Dossier de packs redirigé")
    generation = base / f"{name}-build-{time.time_ns()}"
    generation.mkdir(parents=True)
    manifest, fingerprints = [], {}
    old = {}
    try:
        try:
            old = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            if not isinstance(old, dict) or not isinstance(old.get("channel_fingerprints"), dict):
                old = {}
        except (OSError, ValueError):
            pass
        with closing_database(connect(runtime.db, readonly=True)) as db:
            db.execute("BEGIN")
            excluded = quality_exclusions(runtime, db)
            chosen = prefixes if family else ([channel] if channel else [])
            sql = "SELECT id,prefix FROM channels"
            if chosen:
                sql += " WHERE prefix IN (" + ",".join("?" for _ in chosen) + ")"
            channels = db.execute(sql + " ORDER BY id", chosen).fetchall()
            if chosen and not channels:
                raise ValueError("Chaîne inconnue")
            short = PackBuffer()
            short_number = 1
            merge = merge_short and channel is None
            for chan in channels:
                label = re.sub(r"[^\w.-]+", "_", chan["prefix"]).strip(". ")[:80] or "channel"
                key = str(chan["id"])
                stem = f"{key}_{label}_PACK_"
                prev = old.get("channel_fingerprints", {}).get(key)
                digest = hashlib.sha256(json.dumps([2, chan["prefix"], word_limit, merge]).encode())
                rows = _fingerprinted_rows(_pack_rows(db, chan["id"]), digest, excluded)
                if isinstance(prev, dict) and prev.get("packs"):
                    for _ in rows:
                        pass
                    if digest.hexdigest() == prev.get("fingerprint") and _reuse_packs(prev, stem, output, generation, manifest):
                        fingerprints[key] = prev
                        for ident in prev.get("metadata_exclusions", []):
                            excluded[ident] = dict(channel_id=chan["id"], quality_reason="Downloader metadata instead of spoken transcript")
                        continue
                    rows = _pack_rows(db, chan["id"])
                tail, written, metadata = _write_channel(rows, chan, excluded, word_limit, generation, stem, manifest)
                if not tail.ids:
                    continue
                header = f"=== CHANNEL: {chan['prefix']} ==="
                size = len(header.split()) + tail.words
                if merge and not written and size <= word_limit:
                    if short.words + size > word_limit:
                        short.write(generation, f"00_SHORT_CHANNELS_PACK_{short_number}.txt", manifest)
                        short_number += 1
                        short = PackBuffer()
                    short.parts.append(header)
                    short.parts.extend(tail.parts)
                    short.ids.extend(tail.ids)
                    short.words += size
                    fingerprints[key] = dict(is_short=True, packs=[])
                else:
                    written.append(tail.write(generation, f"{stem}{len(written)+1}.txt", manifest))
                    fingerprints[key] = dict(fingerprint=digest.hexdigest(), is_short=False, packs=written,
                                             metadata_exclusions=metadata)
            if short.ids:
                short.write(generation, f"00_SHORT_CHANNELS_PACK_{short_number}.txt", manifest)
        report = dict(generated_by="pipeline_core", generated_at=now(), word_limit=word_limit,
                      packs=manifest, channel_fingerprints=fingerprints,
                      quality_exclusions=[dict(youtube_id=k, reason=v["quality_reason"]) for k,v in excluded.items()])
        if family:
            report.update(family=family, channels=len(channels))
        atomic_json(generation / "manifest.json", report)
        previous = base / f"{name}-previous-{time.time_ns()}"
        if output.exists():
            if not manifest and any(output.glob("*.txt")):
                raise ValueError("Export vide, packs existants conservés")
            output.rename(previous)
        try:
            generation.rename(output)
        except BaseException:
            if previous.exists():
                previous.rename(output)
            raise
        if previous.exists():
            # Never recursively discard unrelated files put in the export folder.
            managed = {"manifest.json"}
            if isinstance(old.get("packs"), list):
                for item in old["packs"]:
                    if isinstance(item, dict) and re.fullmatch(r"[0-9]+_[\w.-]+_PACK_[0-9]+\.txt", str(item.get("file"))):
                        managed.add(item["file"])
            if old and all(p.is_file() and p.name in managed for p in previous.iterdir()):
                shutil.rmtree(previous, ignore_errors=True)
            else:
                print(f"Ancien dossier conservé : {previous}")
        print(f"{name} : {len(manifest)} packs générés.")
    finally:
        if generation.exists():
            shutil.rmtree(generation)


def transcribe(runtime, model_name="base", limit=1):
    """Audio-first, one bounded download at a time, no intermediate video."""
    if runtime.policy.get('audio_transcription_mode') == 'deferred':
        raise RuntimeError('Transcription audio différée : noter les vidéos concernées pour un test ultérieur.')
    if limit < 1:
        raise ValueError("La limite doit être positive")
    try:
        import whisper
    except ImportError as error:
        raise RuntimeError("Whisper n'est pas installé. Voir STORAGE_AND_PIPELINE.md avant d'installer les dépendances audio.") from error
    ffmpeg_dir = str(runtime.bin)
    os.environ["PATH"] = ffmpeg_dir+os.pathsep+os.environ.get("PATH", "")
    runtime.work.mkdir(parents=True, exist_ok=True)
    model_dir = runtime.root/"RESOURCES"/"whisper-models"
    model_dir.mkdir(parents=True, exist_ok=True)
    # Model files stay on Drive rather than consuming an untracked local cache.
    model = whisper.load_model(model_name, download_root=str(model_dir))
    recovery = runtime.root/"_RECOVERY_TRANSCRIPTS"
    recovery.mkdir(exist_ok=True)
    # Inventory filenames once, without copying or reading media content.
    media = {}
    for folder, dirs, files in os.walk(runtime.root):
        dirs[:] = [d for d in dirs if d not in {".git", "RESOURCES"}]
        for name in files:
            if Path(name).suffix.lower() in {".m4a", ".mp3", ".opus", ".wav", ".mp4", ".webm", ".mkv"}:
                ident = video_id(name)
                if ident:
                    candidate = Path(folder)/name
                    def preference(file):
                        return (file.suffix.lower() not in {'.m4a','.mp3','.opus','.wav'}, file.stat().st_size)
                    if ident not in media or preference(candidate) < preference(media[ident]):
                        media[ident] = candidate
    with closing_database(connect(runtime.db)) as db:
        init_state(db)
        rows = db.execute("SELECT youtube_id FROM videos WHERE COALESCE(transcript,'')='' AND COALESCE(status,'') IN ('NO_SUBS','ERR_NO_EN_FR','ERR_TOO_SHORT','ERR_DL_FAIL') ORDER BY upload_date DESC LIMIT ?", (limit,)).fetchall()
        for row in rows:
            ident = row[0]
            if not VIDEO_ID.fullmatch(ident):
                raise ValueError("ID invalide")
            # 512 MiB maximum download, plus DB headroom under the shared budget.
            runtime.check_space(768*1024**2)
            with tempfile.TemporaryDirectory(dir=runtime.work, prefix="audio-") as work:
                source = media.get(ident)
                if source and source.stat().st_size > 512*1024**2:
                    print(f"{ident}: média existant >512 Mio ; traitement différé, préférez un audio plus léger.")
                    continue
                if source is None:
                    run_yt(runtime, db, ["--format", "bestaudio[filesize<=512M]/bestaudio[filesize_approx<=512M]",
                           "--max-filesize", "512M", "--no-playlist", "--output", str(Path(work)/f"{ident}.%(ext)s"),
                           f"https://www.youtube.com/watch?v={ident}"], ident)
                    found = [f for f in Path(work).iterdir() if f.suffix.lower() in {".m4a", ".mp3", ".opus", ".webm", ".ogg"}]
                    if len(found) != 1:
                        raise RuntimeError("Audio absent, trop volumineux ou ambigu")
                    source = found[0]
                result = model.transcribe(str(source), fp16=False, verbose=False)
                text = result["text"].strip()
                if not text:
                    record_failure(db, ident, "ERR_TOO_SHORT", 168)
                    continue
                # Preserve timestamped result on Drive before committing to SQLite.
                artifact = recovery/f"[{ident}].whisper.json"
                atomic_json(artifact, dict(result, model=model_name, acquired_at=now()))
                with db:
                    updated = update_video_transcript(db, ident, text, 'SUCCESS (WHISPER)')
                    if updated:
                        db.execute("INSERT OR REPLACE INTO pipeline_transcripts VALUES (?,?,?,?,?,?,?)", (ident, result.get("language"), "whisper-"+model_name, str(artifact), hashlib.sha256(text.encode()).hexdigest(), "whisper-v1", now()))
                        db.execute("DELETE FROM pipeline_attempts WHERE youtube_id=?", (ident,))
                print(f"{ident}: transcription audio enregistrée ; média existant conservé.")


def import_transcripts(runtime):
    from caption_quality import MARKERS
    source = runtime.root/"_RECOVERY_TRANSCRIPTS"
    source.mkdir(exist_ok=True)
    archive = source/"_ARCHIVE"
    with closing_database(connect(runtime.db)) as db:
        init_state(db)
        # Only immediate files; never recursively re-import archived results.
        for path in source.iterdir():
            if not path.is_file() or path.suffix.lower() not in {".txt", ".srt", ".vtt"}:
                continue
            ident = video_id(path.name)
            if not ident:
                continue
            text = path.read_text(encoding="utf-8-sig")
            if MARKERS['downloader_metadata'].search(text):
                print(f'{ident}: métadonnées détectées ; source conservée pour examen.')
                continue
            if path.suffix.lower() in {".srt", ".vtt"}:
                text = clean_captions(text)
            text = text.strip()
            if not text:
                print(f"{ident}: texte vide, fichier conservé")
                continue
            with db:
                changed = update_video_transcript(db, ident, text, 'SUCCESS (RECOVERY)')
                if changed:
                    db.execute("DELETE FROM pipeline_attempts WHERE youtube_id=?", (ident,))
            if changed:
                archive.mkdir(exist_ok=True)
                destination = archive/path.name
                if destination.exists():
                    destination = archive/(path.stem+"-"+str(time.time_ns())+path.suffix)
                # Source transcript and media are never deleted on a zero-row UPDATE.
                path.rename(destination)
                print(f"{ident}: importé ; média conservé")
            else:
                print(f"{ident}: absent du catalogue ou déjà transcrit ; fichier conservé")


def purge(runtime, file):
    """Explicit single-file action: fresh inventory plus matching SQLite snapshot."""
    if runtime.policy.get('media_deletion_requires_batch_approval',False):
        raise ValueError('Suppression désactivée : présenter un lot et obtenir son accord explicite avant toute purge')
    requested = Path(file)
    if not requested.is_absolute() or not requested.is_file() or requested.is_symlink():
        raise ValueError("Fichier média absent ou lien interdit")
    resolved = requested.resolve()
    if not resolved.is_relative_to(runtime.root):
        raise ValueError("Fichier hors du projet")
    if resolved.suffix.lower() not in {".mp4", ".webm", ".mp3", ".m4a", ".mkv", ".opus", ".wav"}:
        raise ValueError("Extension interdite")
    report_path = runtime.database_dir/"storage_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8-sig"))
    if not report.get("Complete") or time.time()-report_path.stat().st_mtime > 3600:
        raise ValueError("Relancez un audit complet avant de purger (validité : une heure)")
    candidate = next((c for c in report["Candidates"] if Path(c["Path"]).resolve() == resolved and c["SafeToPurge"]), None)
    ident = video_id(resolved.name)
    if not candidate or candidate["YoutubeId"] != ident:
        raise ValueError("Fichier absent des candidats vérifiés")
    snapshots = sorted((runtime.database_dir/"snapshots").glob("*.verified.json"), reverse=True)
    if not snapshots:
        raise ValueError("Créez une sauvegarde SQLite vérifiée avant la purge")
    with closing_database(connect(runtime.db, True)) as db, closing_database(connect(snapshot_database(runtime,snapshots[0]), True)) as saved:
        current = db.execute("SELECT transcript FROM videos WHERE youtube_id=?", (ident,)).fetchone()
        previous = saved.execute("SELECT transcript FROM videos WHERE youtube_id=?", (ident,)).fetchone()
        if not current or not previous or not current[0] or current[0] != previous[0]:
            raise ValueError("La sauvegarde ne contient pas la transcription active à l'identique")
        raw_digest=None
        if runtime.policy.get('deletion_requires_reprocessable_source',False):
            metadata_exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pipeline_transcripts'").fetchone()
            metadata=db.execute('SELECT raw_path,sha256 FROM pipeline_transcripts WHERE youtube_id=?',(ident,)).fetchone() if metadata_exists else None
            if not metadata or not metadata[0]:raise ValueError('Source horodatée et provenance non vérifiées : média conservé')
            source=Path(metadata[0])
            if not source.is_file() or not source.name.lower().endswith(('.vtt','.srt','.vtt.gz','.srt.gz')):
                raise ValueError('Source VTT/SRT retraitable introuvable : média conservé')
            payload=source.read_bytes()
            raw=gzip.decompress(payload) if source.suffix=='.gz' else payload
            raw_digest=hashlib.sha256(raw).hexdigest()
            if raw_digest!=metadata[1] or not clean_captions(raw.decode('utf-8-sig')):
                raise ValueError('Source horodatée invalide ou empreinte différente : média conservé')
        if runtime.policy.get('deletion_requires_quality_review',False):
            receipt_path=runtime.database_dir/'quality_approvals'/f'{ident}.json'
            if not receipt_path.is_file():raise ValueError('Validation humaine de la qualité manquante : média conservé')
            receipt=json.loads(receipt_path.read_text(encoding='utf-8-sig'))
            if (receipt.get('approved_by_user') is not True or receipt.get('transcript_sha256')!=hashlib.sha256(current[0].encode('utf-8')).hexdigest()
                    or (raw_digest and receipt.get('raw_sha256')!=raw_digest)):
                raise ValueError('La validation qualité ne correspond plus aux données actives : média conservé')
    # Reject changed media since inventory without reading/hydrating its contents.
    current_stat = resolved.stat()
    if current_stat.st_size != candidate.get("SizeBytes") or current_stat.st_mtime_ns != candidate.get("ModifiedNs"):
        raise ValueError("Le fichier a changé depuis l'audit")
    resolved.unlink()
    print(json.dumps(dict(status="success", message="Média supprimé ; transcription active et sauvegardée conservées."), ensure_ascii=False))


def list_caption_followup(runtime, channel=None):
    query='''SELECT v.youtube_id,v.title,v.status,c.prefix AS channel FROM videos v
    JOIN channels c ON c.id=v.channel_id WHERE trim(COALESCE(v.transcript,''))='' '''
    with closing_database(connect(runtime.db,True)) as db:
        rows=db.execute(query+(' AND c.prefix=?' if channel else '')+' ORDER BY c.prefix,v.upload_date DESC',(channel,) if channel else ()).fetchall()
    counts={};items=[]
    for row in rows:
        status=row['status'] or 'PENDING'
        if status=='NO_SUBS': category='no_subtitles_reported'
        elif status.startswith('ERR_NO_EN_FR'): category='no_fr_en_subtitles_reported'
        elif status.startswith('ERR_TOO_SHORT'): category='caption_content_to_review'
        elif status=='PREMIUM': category='restricted_access'
        elif '429' in status: category='rate_limited'
        elif status.startswith('ERR_DL_FAIL'): category='download_failed'
        else: category='not_yet_verified'
        counts[category]=counts.get(category,0)+1
        items.append(dict(row,category=category,action='defer_audio_test' if category in ('no_subtitles_reported','no_fr_en_subtitles_reported') else 'check_subtitles_first'))
    report=dict(generated_at=now(),channel=channel,counts=counts,items=items,audio_transcription='deferred',
                note='Un échec de récupération ne prouve pas une absence de sous-titres. ERR_NO_EN_FR ne concerne que les langues FR/EN.')
    destination=runtime.database_dir/'pilot_reports'
    destination.mkdir(parents=True,exist_ok=True)
    suffix=hashlib.sha256(channel.encode()).hexdigest()[:12] if channel else 'all'
    atomic_json(destination/f'caption-followup-{suffix}.json',report)
    markdown='# Suivi des vidéos sans transcription\n\nAucune transcription audio déclenchée. Les états historiques restent à confirmer ; un échec réseau n’est pas une absence de sous-titres.\n\n| Catégorie | Vidéos |\n|---|---:|\n'
    for key,count in sorted(counts.items()):markdown+=f'| {key} | {count} |\n'
    markdown+='\n## Tests audio différés\n\n'
    deferred=[item for item in items if item['action']=='defer_audio_test']
    for item in deferred:
        title=item['title'].replace('\n',' ').replace('|','\\|')
        markdown+=f"- [{item['youtube_id']}](https://www.youtube.com/watch?v={item['youtube_id']}) — {item['channel']} — {title} ({item['status']})\n"
    if not deferred:markdown+='Aucune vidéo signalée sans sous-titres FR/EN dans ce périmètre.\n'
    (destination/f'caption-followup-{suffix}.md').write_text(markdown,encoding='utf-8')
    print(json.dumps(dict(counts=counts,deferred_audio_tests=len(deferred),report=str(destination/f'caption-followup-{suffix}.md')),ensure_ascii=False))


def validate_channel(runtime, channel, limit=2):
    if not channel or not 1<=limit<=3:raise ValueError('Choisir une chaîne et 1–3 vidéos')
    inventory=caption_inventory(runtime)
    selected=[]
    with closing_database(connect(runtime.db,True)) as source:
        chan=source.execute('SELECT * FROM channels WHERE prefix=?',(channel,)).fetchone()
        if not chan:raise ValueError('Chaîne inconnue')
        for row in source.execute("SELECT * FROM videos WHERE channel_id=? AND trim(COALESCE(transcript,''))!='' ORDER BY upload_date DESC",(chan['id'],)):
            caption=local_caption(inventory,row['youtube_id'],['fr-orig','fr','en-orig','en'])
            if caption:
                selected.append((dict(row),caption))
                if len(selected)>=limit:break
        schema=[row[0] for row in source.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name IN ('channels','videos','videos_fts') ORDER BY CASE name WHEN 'channels' THEN 1 WHEN 'videos' THEN 2 ELSE 3 END")]
        triggers=[row[0] for row in source.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name='videos'")]
    if not selected:raise RuntimeError('Aucun sous-titre local exploitable pour le pilote')
    target=runtime.database_dir/'pilot_reports'/('channel-validation-'+str(time.time_ns()))
    database_dir=target/'workspace'/'DATABASE';database_dir.mkdir(parents=True)
    caption_dir=target/'workspace'/'legacy-captions';caption_dir.mkdir()
    db_path=database_dir/'PIPELINE_V15.db'
    with closing_database(sqlite3.connect(db_path)) as fixture:
        for sql in schema+triggers:fixture.execute(sql)
        columns=list(dict(chan));fixture.execute('INSERT INTO channels('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',[chan[k] for k in columns])
        for row,(lang,raw,ext) in selected:
            (caption_dir/f"{row['youtube_id']}.{lang}.{ext}").write_text(raw,encoding='utf-8',newline='')
            columns=list(row);values=dict(row,transcript=None,status='PENDING')
            fixture.execute('INSERT INTO videos('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',[values[k] for k in columns])
    pilot=Runtime(target/'workspace')
    sync(pilot,channel,limit=limit,offline=True)
    packs(pilot,channel=channel)
    checks=[]
    with closing_database(connect(pilot.db,True)) as fixture,closing_database(connect(runtime.db,True)) as source:
        if fixture.execute('PRAGMA quick_check').fetchone()[0]!='ok':raise RuntimeError('Base pilote invalide')
        for before,caption in selected:
            ident=before['youtube_id'];after=fixture.execute('SELECT transcript FROM videos WHERE youtube_id=?',(ident,)).fetchone()[0]
            if not after:raise RuntimeError('Import pilote vide')
            term=re.search(r'[A-Za-zÀ-ÖØ-öø-ÿ]{4,}',after)
            matches=fixture.execute('SELECT count(*) FROM videos_fts WHERE videos_fts MATCH ?',('"'+term[0]+'"',)).fetchone()[0] if term else 0
            if term and not matches:raise RuntimeError('Index FTS pilote non synchronisé')
            production=source.execute('SELECT transcript FROM videos WHERE youtube_id=?',(ident,)).fetchone()[0]
            if production!=before['transcript']:raise RuntimeError('La transcription de production a changé pendant le pilote')
            checks.append(dict(youtube_id=ident,language=caption[0],characters=len(after),fts_matches=matches,production_unchanged=True))
    atomic_json(target/'RESULT.json',dict(channel=channel,checks=checks,network_requests=0,audio_transcriptions=0,validated_at=now()))
    (target/'REPORT.md').write_text(f'# Validation hors ligne : {channel}\n\n{len(checks)} vidéos réimportées depuis leurs sous-titres existants dans une base pilote isolée.\n\nIntégrité SQLite, recherche FTS, génération de packs et conservation des transcriptions de production : vérifiées. Aucun accès YouTube et aucune transcription audio.\n',encoding='utf-8')
    print(f'Pilote validé : {target / "REPORT.md"}')


def main():
    if hasattr(sys.stdout,'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8',errors='replace')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["discover", "sync", "audit", "migrate", "backup", "packs", "transcribe", "import-transcripts", "purge", "missing-captions", "validate-channel", "migrate-schema", "caption-intel", "import-channel-ids", "import-videos", "apply-video-triage", "exclude-shorts"])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument("--channel")
    parser.add_argument("--force-retry", action="store_true")
    parser.add_argument("--playlist-only", action="store_true", help="Découvrir les 50 dernières vidéos via yt-dlp sans RSS")
    parser.add_argument("--pending-only", action="store_true")
    parser.add_argument('--offline',action='store_true')
    parser.add_argument("--local-root", type=Path)
    parser.add_argument("--word-limit", type=int, default=DEFAULT_PACK_WORDS)
    parser.add_argument("--model", choices=["tiny", "base", "small"], default="base")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--file", type=Path)
    args = parser.parse_args()
    runtime = Runtime(args.root)
    if args.command == "sync":
        with acquisition_lock(runtime):
            sync(runtime, args.channel, args.force_retry,args.limit or 500,args.offline, pending_only=args.pending_only)
    elif args.command == "discover":
        with acquisition_lock(runtime):
            discover(runtime, args.channel, playlist_only=args.playlist_only)
    elif args.command == "audit":
        audit(runtime)
    elif args.command == "migrate":
        migrate(runtime, args.local_root)
    elif args.command == "backup":
        backup(runtime)
    elif args.command == "packs":
        packs(runtime, args.word_limit, args.channel)
    elif args.command == "transcribe":
        with acquisition_lock(runtime):
            transcribe(runtime, args.model, args.limit or 1)
    elif args.command == "import-transcripts":
        import_transcripts(runtime)
    elif args.command=='missing-captions':
        list_caption_followup(runtime,args.channel)
    elif args.command=='validate-channel':
        validate_channel(runtime,args.channel,args.limit or 2)
    elif args.command=='migrate-schema':
        migrate_schema(runtime)
    elif args.command=='caption-intel':
        caption_intel_report(runtime)
    elif args.command=='import-channel-ids':
        if not args.file:
            parser.error("--file obligatoire pour import-channel-ids")
        import_channel_ids(runtime, args.file)
    elif args.command=='import-videos':
        if not args.file:
            parser.error("--file obligatoire pour import-videos")
        import_videos(runtime, args.file)
    elif args.command=='apply-video-triage':
        if not args.file:
            parser.error("--file obligatoire pour apply-video-triage")
        apply_video_triage(runtime, args.file)
    elif args.command=='exclude-shorts':
        exclude_known_shorts(runtime)
    elif args.command == "purge":
        if not args.file:
            parser.error("--file obligatoire pour la purge")
        try:
            purge(runtime, args.file)
        except (ValueError, OSError, KeyError, sqlite3.Error) as error:
            print(json.dumps(dict(status="error", message=str(error)), ensure_ascii=False))
            raise SystemExit(1)


if __name__ == "__main__":
    main()
