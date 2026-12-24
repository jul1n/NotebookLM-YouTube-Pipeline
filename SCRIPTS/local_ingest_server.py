#!/usr/bin/env python3
"""
High-reliability, non-blocking local HTTP ingest server (127.0.0.1:8766) for Tampermonkey v4.x.
- /health responds in <1ms (lock-free).
- /ingest and /skip validate, spool to local SSD, enqueue to an in-memory Queue,
  and respond in <2ms so Tampermonkey NEVER times out even during heavy disk/Drive I/O.
- A single dedicated writer thread drains the Queue into PIPELINE_V15.db (WAL mode)
  + assets/transcripts/<youtube_id>.txt + DATABASE/live_ingest_backup.jsonl.
"""
import datetime
import json
import os
import queue
import re
import sqlite3
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
PORT = 8766
DB_PATH = ""  # lu dans DATABASE/local-runtime.json au démarrage
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRANSCRIPTS_DIR = os.path.join(PROJECT_ROOT, "assets", "transcripts")
BACKUP_JSONL = os.path.join(PROJECT_ROOT, "DATABASE", "live_ingest_backup.jsonl")
SKIPPED_JSON = os.path.join(PROJECT_ROOT, "DATABASE", "permanently_skipped.json")
LOCAL_SPOOL = os.path.join(tempfile.gettempdir(), "nlm_ingest_spool.jsonl")
# Seuls YouTube et l'extension Tampermonkey peuvent envoyer ; tout autre site est refusé.
ALLOWED_ORIGINS = {"https://www.youtube.com", "https://youtube.com", "https://m.youtube.com"}
EXTENSION_ORIGINS = ("chrome-extension://", "moz-extension://", "safari-web-extension://")

FR_TIME_RE = re.compile(
    r"(?im)^\s*(?:\d+\s+heures?,?\s*)?(?:\d+\s+minutes?,?\s*)?(?:et\s+)?\d+\s+secondes?\s*$"
)
EN_TIME_RE = re.compile(
    r"(?im)^\s*(?:\d+\s+hours?,?\s*)?(?:\d+\s+minutes?,?\s*)?(?:and\s+)?\d+\s+seconds?\s*$"
)
UI_NOISE = {
    "synchroniser avec la vidéo",
    "sync to video",
    "rechercher dans la transcription",
    "search in video",
    "transcription",
    "transcript",
}

WRITE_QUEUE: "queue.Queue[tuple[str, dict]]" = queue.Queue()
SPOOL_LOCK = threading.Lock()
CACHED_DB_TOTAL = 0
CH_MAP: dict[str, int] = {}


def clean_yt2026_ui(text: str) -> str:
    lines = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if s.lower() in UI_NOISE:
            continue
        if FR_TIME_RE.match(s) or EN_TIME_RE.match(s):
            continue
        lines.append(s)
    return "\n".join(lines).strip()


def _spool_local(kind: str, payload: dict):
    try:
        with SPOOL_LOCK:
            with open(LOCAL_SPOOL, "a", encoding="utf-8") as sf:
                sf.write(json.dumps({"kind": kind, "ts": time.time(), "data": payload}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _writer_loop():
    global CACHED_DB_TOTAL, CH_MAP
    conn = sqlite3.connect(DB_PATH, timeout=60, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=60000")
    except Exception:
        pass

    # Warm up channel map and DB total once
    try:
        for r in conn.execute("SELECT id, prefix FROM channels"):
            if r["prefix"]:
                CH_MAP[r["prefix"].lower()] = r["id"]
        CACHED_DB_TOTAL = conn.execute("SELECT COUNT(*) FROM videos WHERE status LIKE 'SUCCESS%'").fetchone()[0]
    except Exception:
        pass

    while True:
        kind, item = WRITE_QUEUE.get()
        try:
            if kind == "ingest":
                _write_ingest(conn, item)
            elif kind == "skip":
                _write_skip(conn, item)
        except Exception as e:
            print(f"[WRITER ERR] {kind}: {e}", flush=True)
            time.sleep(0.5)
        finally:
            WRITE_QUEUE.task_done()


def _write_ingest(conn: sqlite3.Connection, item: dict):
    global CACHED_DB_TOTAL
    vid_id = (item.get("youtube_id") or item.get("id") or "").strip()
    if not vid_id:
        return
    cleaned = clean_yt2026_ui(item.get("text") or item.get("transcript") or "")
    wc = len(cleaned.split())
    if wc < 10:
        return

    ch_name = (item.get("channel") or item.get("channel_name") or "").strip()
    title = (item.get("title") or vid_id).strip()
    cur = conn.cursor()

    ex = cur.execute(
        "SELECT youtube_id, status, word_count, channel_id FROM videos WHERE youtube_id=?",
        (vid_id,),
    ).fetchone()

    ch_id = ex["channel_id"] if ex else CH_MAP.get(ch_name.lower())
    if ch_id is None and ch_name:
        row = cur.execute("SELECT id FROM channels WHERE lower(prefix)=lower(?)", (ch_name,)).fetchone()
        if row:
            ch_id = row["id"]
            CH_MAP[ch_name.lower()] = ch_id
    if ch_id is None:
        return

    was_ok = bool(ex and (ex["status"] or "").startswith("SUCCESS"))
    if was_ok and (ex["word_count"] or 0) >= wc:
        return

    if ex:
        cur.execute(
            "UPDATE videos SET status='SUCCESS (tm-ui-full)', transcript=?, word_count=?, recovery_status=NULL WHERE youtube_id=?",
            (cleaned, wc, vid_id),
        )
    else:
        cur.execute(
            "INSERT INTO videos (channel_id, youtube_id, title, transcript, status, word_count) VALUES (?, ?, ?, ?, 'SUCCESS (tm-ui-full)', ?)",
            (ch_id, vid_id, title, cleaned, wc),
        )
    conn.commit()
    if not was_ok:
        CACHED_DB_TOTAL += 1

    # Write flat transcript file & live log (outside SQLite transaction)
    try:
        os.makedirs(TRANSCRIPTS_DIR, exist_ok=True)
        with open(os.path.join(TRANSCRIPTS_DIR, f"{vid_id}.txt"), "w", encoding="utf-8") as tf:
            tf.write(cleaned)
    except Exception:
        pass

    try:
        os.makedirs(os.path.dirname(BACKUP_JSONL), exist_ok=True)
        with open(BACKUP_JSONL, "a", encoding="utf-8") as bf:
            bf.write(json.dumps({
                "youtube_id": vid_id,
                "channel": ch_name,
                "title": title,
                "words": wc,
                "ingested_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _write_skip(conn: sqlite3.Connection, item: dict):
    vid_id = (item.get("youtube_id") or item.get("id") or "").strip()
    if not vid_id:
        return
    reason = (item.get("reason") or "no_transcript").strip()
    ch_name = (item.get("channel") or "").strip()
    title = (item.get("title") or vid_id).strip()
    status_val = "ERR_UNAVAILABLE" if ("unavailable" in reason or "members" in reason) else "ERR_NO_SUBS"

    try:
        skipped_map = {}
        if os.path.exists(SKIPPED_JSON):
            with open(SKIPPED_JSON, "r", encoding="utf-8") as f:
                skipped_map = json.load(f)
        skipped_map[vid_id] = {
            "channel": ch_name,
            "title": title,
            "reason": reason,
            "status": status_val,
            "marked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        os.makedirs(os.path.dirname(SKIPPED_JSON), exist_ok=True)
        with open(SKIPPED_JSON, "w", encoding="utf-8") as f:
            json.dump(skipped_map, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

    cur = conn.cursor()
    ex = cur.execute("SELECT youtube_id, status FROM videos WHERE youtube_id=?", (vid_id,)).fetchone()
    if ex:
        if not (ex["status"] or "").startswith("SUCCESS"):
            cur.execute("UPDATE videos SET status=? WHERE youtube_id=?", (status_val, vid_id))
            conn.commit()
    elif ch_name:
        ch_id = CH_MAP.get(ch_name.lower())
        if ch_id is not None:
            cur.execute(
                "INSERT INTO videos (channel_id, youtube_id, title, status, word_count) VALUES (?, ?, ?, ?, 0)",
                (ch_id, vid_id, title, status_val),
            )
            conn.commit()


class IngestHandler(BaseHTTPRequestHandler):
    def _allowed(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        origin = (self.headers.get("Origin") or "").lower()
        return host in {f"127.0.0.1:{PORT}", f"localhost:{PORT}"} and (
            not origin or origin in ALLOWED_ORIGINS or origin.startswith(EXTENSION_ORIGINS)
        )

    def _send(self, code: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        origin = self.headers.get("Origin") or ""
        if origin.lower() in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(200, {"ok": True})

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {
                "ok": True,
                "service": "notebooklm-local-ingest-async",
                "db_total": CACHED_DB_TOTAL,
                "queued": WRITE_QUEUE.qsize(),
            })
        else:
            self._send(404, {"ok": False, "error": "not_found"})

    def do_POST(self):
        if not self._allowed():
            self._send(403, {"ok": False, "error": "origine_refusee"})
            return
        if self.path not in ("/ingest", "/skip"):
            self._send(404, {"ok": False, "error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
        except Exception as e:
            self._send(400, {"ok": False, "error": f"bad_json: {e}"})
            return

        if self.path == "/skip":
            if isinstance(data, dict) and (data.get("youtube_id") or data.get("id")):
                _spool_local("skip", data)
                WRITE_QUEUE.put(("skip", data))
                self._send(200, {"ok": True, "queued": WRITE_QUEUE.qsize()})
            else:
                self._send(400, {"ok": False, "error": "invalid_payload"})
            return

        if isinstance(data, dict) and "items" in data and isinstance(data["items"], list):
            cnt = 0
            for it in data["items"]:
                if isinstance(it, dict) and (it.get("youtube_id") or it.get("id")):
                    _spool_local("ingest", it)
                    WRITE_QUEUE.put(("ingest", it))
                    cnt += 1
            self._send(200, {"ok": True, "ingested": cnt, "db_total": CACHED_DB_TOTAL + cnt, "queued": WRITE_QUEUE.qsize()})
        elif isinstance(data, dict) and (data.get("youtube_id") or data.get("id")):
            _spool_local("ingest", data)
            WRITE_QUEUE.put(("ingest", data))
            self._send(200, {"ok": True, "youtube_id": data.get("youtube_id") or data.get("id"), "db_total": CACHED_DB_TOTAL + 1, "queued": WRITE_QUEUE.qsize()})
        else:
            self._send(400, {"ok": False, "error": "invalid_payload"})

    def log_message(self, fmt, *args):
        pass


def _database_path() -> str:
    config = os.path.join(PROJECT_ROOT, "DATABASE", "local-runtime.json")
    if os.environ.get("RAG_DB_PATH"):
        return os.environ["RAG_DB_PATH"]
    with open(config, encoding="utf-8-sig") as f:
        return json.load(f)["DatabasePath"]


if __name__ == "__main__":
    DB_PATH = _database_path()
    threading.Thread(target=_writer_loop, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), IngestHandler)
    print(f"[INGEST-ASYNC] Listening on http://{HOST}:{PORT} (DB: {DB_PATH})", flush=True)
    server.serve_forever()
