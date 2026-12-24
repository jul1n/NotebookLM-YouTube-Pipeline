#!/usr/bin/env python3
"""Portable V5 Ingest, Dynamic Capture Queue, Channel Discovery & Topic Pack Engine.

Designed to be embedded inside rag_web_app.py (zero hardcoded personal paths) so any
user can self-host the entire NotebookLM YouTube Knowledge Base on Windows, macOS,
Linux, or Docker/VPS.
"""

from __future__ import annotations

import datetime
import json
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import Counter
from pathlib import Path
from typing import Any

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


def clean_yt2026_ui(text: str) -> str:
    """Strip YouTube 2026 virtualized transcript UI chrome and spoken aria timestamps."""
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


def ensure_db_schema(db_path: Path) -> None:
    """Create the v15 SQLite schema if the database does not exist yet (zero-config bootstrap)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                prefix TEXT UNIQUE NOT NULL,
                yt_url TEXT,
                lang_config TEXT DEFAULT 'en,fr'
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS videos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id INTEGER NOT NULL,
                youtube_id TEXT UNIQUE NOT NULL,
                title TEXT,
                transcript TEXT,
                status TEXT DEFAULT 'PENDING',
                upload_date TEXT,
                duration INTEGER,
                recovery_status TEXT,
                word_count INTEGER DEFAULT 0,
                FOREIGN KEY (channel_id) REFERENCES channels(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pipeline_channels (
                channel_id INTEGER PRIMARY KEY,
                youtube_channel_id TEXT,
                last_discovered_at TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pipeline_control (
                key TEXT PRIMARY KEY,
                value TEXT
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_ytid ON videos(youtube_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_videos_ch_status ON videos(channel_id, status)")
        conn.commit()
    finally:
        conn.close()
    ensure_search_table(db_path)


def ensure_search_table(db_path: Path) -> None:
    """Crée la table de recherche par mots-clés si elle manque, et y range les vidéos déjà présentes."""
    conn = sqlite3.connect(str(db_path), timeout=30)
    try:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name IN ('videos', 'videos_fts')")}
        if "videos" not in names or "videos_fts" in names:
            return
        conn.executescript(
            """
            BEGIN;
            CREATE VIRTUAL TABLE videos_fts USING fts5(
                youtube_id UNINDEXED, title, transcript, content='videos', content_rowid='id'
            );
            CREATE TRIGGER IF NOT EXISTS videos_ai AFTER INSERT ON videos BEGIN
                INSERT INTO videos_fts(rowid, youtube_id, title, transcript)
                VALUES (new.id, new.youtube_id, new.title, new.transcript);
            END;
            CREATE TRIGGER IF NOT EXISTS videos_ad AFTER DELETE ON videos BEGIN
                INSERT INTO videos_fts(videos_fts, rowid, youtube_id, title, transcript)
                VALUES ('delete', old.id, old.youtube_id, old.title, old.transcript);
            END;
            CREATE TRIGGER IF NOT EXISTS videos_au AFTER UPDATE OF youtube_id, title, transcript ON videos BEGIN
                INSERT INTO videos_fts(videos_fts, rowid, youtube_id, title, transcript)
                VALUES ('delete', old.id, old.youtube_id, old.title, old.transcript);
                INSERT INTO videos_fts(rowid, youtube_id, title, transcript)
                VALUES (new.id, new.youtube_id, new.title, new.transcript);
            END;
            INSERT INTO videos_fts(videos_fts) VALUES ('rebuild');
            COMMIT;
            """
        )
    finally:
        conn.close()


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=str(path.parent), delete=False, suffix=".tmp"
    ) as tmp:
        json.dump(data, tmp, ensure_ascii=False, indent=2)
        tmp_path = Path(tmp.name)
    try:
        os.replace(tmp_path, path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _find_ytdlp(root: Path) -> list[str]:
    for cand in (
        root / "RESOURCES" / "BIN" / "yt-dlp.exe",
        root / "RESOURCES" / "BIN" / "yt-dlp",
    ):
        if cand.is_file():
            return [str(cand)]
    which = shutil.which("yt-dlp")
    if which:
        return [which]
    return [sys.executable, "-m", "yt_dlp"]


def validate_youtube_url(url: str) -> str:
    url = (url or "").strip()
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or host not in {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
    }:
        raise ValueError("URL YouTube invalide (ex. https://www.youtube.com/@chaine)")
    return url


def _fmt_title(title: str, duration: Any) -> str:
    t = (title or "").strip()
    if duration and isinstance(duration, (int, float)) and duration > 0:
        mins = max(1, int(round(duration / 60)))
        if not t.startswith("["):
            t = f"[{mins}m] {t}"
    return t[:140]


class IngestEngine:
    """Unified async WAL SQLite ingest, dynamic capture queue, discovery, and topic packs."""

    def __init__(
        self,
        *,
        root: Path,
        db_path: Path,
        local_root: Path,
        start_writer: bool = True,
    ) -> None:
        self.root = Path(root)
        self.db_path = Path(db_path)
        self.local_root = Path(local_root)
        self.database_dir = self.root / "DATABASE"
        self.transcripts_dir = self.root / "assets" / "transcripts"
        self.discovery_path = self.database_dir / "new_channels_discovery.json"
        self.skipped_path = self.database_dir / "permanently_skipped.json"
        self.families_path = self.database_dir / "channel_families.json"
        self.rules_path = self.database_dir / "channel_rules.json"
        self.live_log_path = self.database_dir / "live_ingest_backup.jsonl"
        self.spool_path = self.local_root / "ingest_spool.jsonl"

        self._write_queue: "queue.Queue[tuple[str, dict[str, Any]]]" = queue.Queue()
        self._spool_lock = threading.Lock()
        self._file_lock = threading.RLock()
        self._job_lock = threading.Lock()
        self._stop_event = threading.Event()

        self.cached_db_total: int = 0
        self._ch_map: dict[str, int] = {}
        self._recent_done: set[str] = set()
        self._recent_skipped: set[str] = set()
        self._queue_cache_lock = threading.RLock()
        self._db_done_ids: set[str] | None = None
        self._db_err_ids: set[str] = set()
        self._db_pending_rows: list[tuple[str, str, str, Any]] = []
        self._db_channel_stats: list[dict[str, Any]] = []
        self._db_cache_ts: float = 0.0

        self.discovery_job: dict[str, Any] = {
            "running": False,
            "channel": None,
            "started_at": None,
            "finished_at": None,
            "last_result": None,
            "last_error": None,
            "log_tail": [],
        }
        self.packs_job: dict[str, Any] = {
            "running": False,
            "started_at": None,
            "finished_at": None,
            "last_result": None,
            "last_error": None,
            "log_tail": [],
        }

        if not self.db_path.exists():
            ensure_db_schema(self.db_path)

        self.read_only = not start_writer
        self._writer_thread: threading.Thread | None = None
        if start_writer:
            self._writer_thread = threading.Thread(
                target=self._writer_loop, name="nlm-ingest-writer", daemon=True
            )
            self._writer_thread.start()

    # ------------------------------------------------------------------
    # Async WAL writer
    # ------------------------------------------------------------------
    def _spool_local(self, kind: str, payload: dict[str, Any]) -> None:
        try:
            self.spool_path.parent.mkdir(parents=True, exist_ok=True)
            with self._spool_lock:
                with open(self.spool_path, "a", encoding="utf-8") as sf:
                    sf.write(
                        json.dumps({"kind": kind, "ts": time.time(), "data": payload}, ensure_ascii=False)
                        + "\n"
                    )
        except Exception:
            pass

    def _writer_loop(self) -> None:
        conn = sqlite3.connect(str(self.db_path), timeout=60, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=60000")
        except Exception:
            pass

        try:
            for r in conn.execute("SELECT id, prefix FROM channels"):
                if r["prefix"]:
                    self._ch_map[r["prefix"].lower()] = int(r["id"])
            self._refresh_queue_db_snapshot(conn)
        except Exception:
            pass

        while not self._stop_event.is_set():
            try:
                kind, item = self._write_queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                if kind == "ingest":
                    self._write_ingest(conn, item)
                elif kind == "skip":
                    self._write_skip(conn, item)
            except Exception as e:
                print(f"[INGEST-WRITER ERR] {kind}: {e}", flush=True)
                time.sleep(0.3)
            finally:
                self._write_queue.task_done()
        conn.close()

    def _write_ingest(self, conn: sqlite3.Connection, item: dict[str, Any]) -> None:
        vid_id = str(item.get("youtube_id") or item.get("id") or "").strip()
        if not vid_id:
            return
        cleaned = clean_yt2026_ui(str(item.get("text") or item.get("transcript") or ""))
        wc = len(cleaned.split())
        if wc < 10:
            return

        ch_name = str(item.get("channel") or item.get("channel_name") or "").strip()
        title = str(item.get("title") or vid_id).strip()
        cur = conn.cursor()

        ex = cur.execute(
            "SELECT youtube_id, status, word_count, channel_id FROM videos WHERE youtube_id=?",
            (vid_id,),
        ).fetchone()

        ch_id = int(ex["channel_id"]) if ex else self._ch_map.get(ch_name.lower())
        if ch_id is None and ch_name:
            row = cur.execute(
                "SELECT id FROM channels WHERE lower(prefix)=lower(?)", (ch_name,)
            ).fetchone()
            if row:
                ch_id = int(row["id"])
                self._ch_map[ch_name.lower()] = ch_id
            else:
                cur.execute("INSERT OR IGNORE INTO channels (prefix, yt_url, lang_config) VALUES (?, '', 'en,fr')", (ch_name,))
                row2 = cur.execute("SELECT id FROM channels WHERE lower(prefix)=lower(?)", (ch_name,)).fetchone()
                if row2:
                    ch_id = int(row2["id"])
                    self._ch_map[ch_name.lower()] = ch_id
        if ch_id is None:
            return

        was_ok = bool(ex and (ex["status"] or "").startswith("SUCCESS"))
        if was_ok and int(ex["word_count"] or 0) >= wc:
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
            self.cached_db_total += 1
        with self._queue_cache_lock:
            if self._db_done_ids is not None:
                self._db_done_ids.add(vid_id)
            if self.db_path.exists() and self.db_path.stat().st_size <= 20 * 1024 * 1024:
                self._db_channel_stats = []
                self._db_cache_ts = 0.0

        # Flat text file & lightweight live log (outside SQLite transaction)
        try:
            self.transcripts_dir.mkdir(parents=True, exist_ok=True)
            (self.transcripts_dir / f"{vid_id}.txt").write_text(cleaned, encoding="utf-8")
        except Exception:
            pass

        try:
            self.live_log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.live_log_path, "a", encoding="utf-8") as bf:
                bf.write(
                    json.dumps(
                        {
                            "youtube_id": vid_id,
                            "channel": ch_name,
                            "title": title,
                            "words": wc,
                            "ingested_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
        except Exception:
            pass

    def _write_skip(self, conn: sqlite3.Connection, item: dict[str, Any]) -> None:
        vid_id = str(item.get("youtube_id") or item.get("id") or "").strip()
        if not vid_id:
            return
        reason = str(item.get("reason") or "no_transcript").strip()
        ch_name = str(item.get("channel") or "").strip()
        title = str(item.get("title") or vid_id).strip()
        status_val = (
            "ERR_UNAVAILABLE"
            if ("unavailable" in reason or "members" in reason)
            else "ERR_NO_SUBS"
        )

        with self._file_lock:
            skipped_map = self._load_json(self.skipped_path, {})
            skipped_map[vid_id] = {
                "channel": ch_name,
                "title": title,
                "reason": reason,
                "status": status_val,
                "marked_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }
            _atomic_write_json(self.skipped_path, skipped_map)

        cur = conn.cursor()
        ex = cur.execute("SELECT youtube_id, status FROM videos WHERE youtube_id=?", (vid_id,)).fetchone()
        if ex:
            if not (ex["status"] or "").startswith("SUCCESS"):
                cur.execute("UPDATE videos SET status=? WHERE youtube_id=?", (status_val, vid_id))
                conn.commit()
        elif ch_name:
            ch_id = self._ch_map.get(ch_name.lower())
            if ch_id is not None:
                cur.execute(
                    "INSERT OR IGNORE INTO videos (channel_id, youtube_id, title, status, word_count) VALUES (?, ?, ?, ?, 0)",
                    (ch_id, vid_id, title, status_val),
                )
                conn.commit()

    def enqueue_ingest(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.read_only:
            return {"ok": False, "error": "base_en_lecture_seule"}
        if isinstance(payload.get("items"), list):
            cnt = 0
            for it in payload["items"]:
                if isinstance(it, dict) and (it.get("youtube_id") or it.get("id")):
                    vid = str(it.get("youtube_id") or it.get("id")).strip()
                    self._recent_done.add(vid)
                    self._spool_local("ingest", it)
                    self._write_queue.put(("ingest", it))
                    cnt += 1
            return {
                "ok": True,
                "ingested": cnt,
                "db_total": self.cached_db_total + cnt,
                "queued": self._write_queue.qsize(),
            }
        vid = str(payload.get("youtube_id") or payload.get("id") or "").strip()
        if not vid:
            return {"ok": False, "error": "missing_youtube_id"}
        self._recent_done.add(vid)
        self._spool_local("ingest", payload)
        self._write_queue.put(("ingest", payload))
        return {
            "ok": True,
            "youtube_id": vid,
            "db_total": self.cached_db_total + 1,
            "queued": self._write_queue.qsize(),
        }

    def enqueue_skip(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.read_only:
            return {"ok": False, "error": "base_en_lecture_seule"}
        vid = str(payload.get("youtube_id") or payload.get("id") or "").strip()
        if not vid:
            return {"ok": False, "error": "missing_youtube_id"}
        self._recent_skipped.add(vid)
        self._spool_local("skip", payload)
        self._write_queue.put(("skip", payload))
        return {"ok": True, "youtube_id": vid, "queued": self._write_queue.qsize()}

    def wait_drained(self, timeout: float = 10.0) -> None:
        deadline = time.time() + timeout
        while not self._write_queue.empty() and time.time() < deadline:
            time.sleep(0.05)

    def stop(self) -> None:
        self._stop_event.set()
        if self._writer_thread and self._writer_thread.is_alive():
            self._writer_thread.join(timeout=3.0)

    # ------------------------------------------------------------------
    # JSON config helpers & rules
    # ------------------------------------------------------------------
    def _load_json(self, path: Path, default: Any) -> Any:
        if not path.is_file():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            return default

    def get_channel_rules(self) -> dict[str, dict[str, Any]]:
        rules = self._load_json(self.rules_path, {})
        if not isinstance(rules, dict):
            rules = {}
        # Sensible built-in default for PowerfulJRE clips if not explicitly overridden
        if "PowerfulJRE" not in rules:
            rules["PowerfulJRE"] = {"min_duration_min": 30, "exclude_clip_titles": True}
        return rules

    def _is_filtered_clip(self, channel: str, video: dict[str, Any], rules: dict[str, dict[str, Any]]) -> bool:
        rule = rules.get(channel) or {}
        min_min = int(rule.get("min_duration_min") or 0)
        dur = video.get("duration") or 0
        if min_min > 0 and isinstance(dur, (int, float)) and 0 < dur < min_min * 60:
            return True
        if rule.get("exclude_clip_titles"):
            t = str(video.get("title") or "").lower()
            if "(from joe rogan experience" in t or t.startswith("best of "):
                return True
        return False

    def _refresh_queue_db_snapshot(self, conn: sqlite3.Connection | None = None) -> None:
        own = conn is None
        if own:
            conn = sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        try:
            done_ids: set[str] = set()
            err_ids: set[str] = set()
            pending_rows: list[tuple[str, str, str, Any]] = []
            ch_meta: dict[int, dict[str, Any]] = {}
            for cid, pref, yurl in conn.execute("SELECT id, prefix, yt_url FROM channels"):
                ch_meta[int(cid)] = {
                    "id": int(cid),
                    "prefix": pref or "DB_Pending",
                    "yt_url": yurl or "",
                    "transcribed": 0,
                    "skipped": 0,
                    "words": 0,
                }
            for ytid, cid, status, title, dur, wc in conn.execute(
                "SELECT youtube_id, channel_id, status, title, duration, COALESCE(word_count, 0) FROM videos"
            ):
                st = status or ""
                cm = ch_meta.get(int(cid))
                if st.startswith("SUCCESS"):
                    done_ids.add(ytid)
                    if cm:
                        cm["transcribed"] += 1
                        cm["words"] += int(wc or 0)
                elif st in ("ERR_NO_SUBS", "ERR_UNAVAILABLE", "ERR_MEMBERS_ONLY", "ERR_NO_EN_FR"):
                    err_ids.add(ytid)
                    if cm:
                        cm["skipped"] += 1
                elif st in ("PENDING", "ERR_429_BLOCK"):
                    pending_rows.append((ytid, cm["prefix"] if cm else "DB_Pending", title or ytid, dur))
            ch_stats = sorted(ch_meta.values(), key=lambda x: (-x["words"], x["prefix"]))
            with self._queue_cache_lock:
                self._db_done_ids = done_ids
                self._db_err_ids = err_ids
                self._db_pending_rows = pending_rows
                self._db_channel_stats = ch_stats
                self.cached_db_total = len(done_ids)
                self._db_cache_ts = time.time()
        finally:
            if own:
                conn.close()

    # ------------------------------------------------------------------
    # Dynamic Capture Queue (/api/queue)
    # ------------------------------------------------------------------
    def build_queue(self, *, channel: str | None = None, limit: int | None = None) -> dict[str, Any]:
        with self._queue_cache_lock:
            has_cache = self._db_done_ids is not None
            age = time.time() - self._db_cache_ts
        if not has_cache:
            # Small DBs (e.g. unit tests / fresh clones) refresh synchronously; huge DBs warm in background
            if self.db_path.exists() and self.db_path.stat().st_size > 20 * 1024 * 1024:
                threading.Thread(target=self._refresh_queue_db_snapshot, daemon=True).start()
                done_ids, err_ids, db_pending = set(), set(), []
            else:
                self._refresh_queue_db_snapshot()
                with self._queue_cache_lock:
                    done_ids = set(self._db_done_ids or ())
                    err_ids = set(self._db_err_ids)
                    db_pending = list(self._db_pending_rows)
        else:
            if age > 300:
                threading.Thread(target=self._refresh_queue_db_snapshot, daemon=True).start()
            with self._queue_cache_lock:
                done_ids = set(self._db_done_ids or ())
                err_ids = set(self._db_err_ids)
                db_pending = list(self._db_pending_rows)

        perm_skipped = self._load_json(self.skipped_path, {})
        excluded = done_ids | err_ids | set(perm_skipped.keys()) | self._recent_done | self._recent_skipped
        rules = self.get_channel_rules()
        disc = self._load_json(self.discovery_path, {})

        seen: set[str] = set()
        items: list[dict[str, Any]] = []

        if isinstance(disc, dict):
            for ch, val in disc.items():
                if not isinstance(val, dict):
                    continue
                if channel and ch.lower() != channel.lower():
                    continue
                for v in val.get("new", []):
                    vid = v.get("id") or v.get("youtube_id") or v.get("v")
                    if not vid or vid in excluded or vid in seen:
                        continue
                    if self._is_filtered_clip(ch, v, rules):
                        continue
                    seen.add(vid)
                    items.append(
                        {
                            "id": vid,
                            "ch": ch,
                            "t": _fmt_title(v.get("title") or vid, v.get("duration")),
                        }
                    )

        for vid, pref, title, dur in db_pending:
            ch = pref or "DB_Pending"
            if channel and ch.lower() != channel.lower():
                continue
            if not vid or vid in excluded or vid in seen:
                continue
            if self._is_filtered_clip(ch, {"title": title, "duration": dur}, rules):
                continue
            seen.add(vid)
            items.append({"id": vid, "ch": ch, "t": _fmt_title(title or vid, dur)})

        counts = Counter(it["ch"] for it in items)
        total_remaining = len(items)
        if limit and limit > 0:
            items = items[:limit]

        return {
            "ok": True,
            "db_total": len(done_ids | self._recent_done),
            "cache_ready": has_cache or (self.db_path.exists() and self.db_path.stat().st_size <= 20 * 1024 * 1024),
            "permanently_skipped": len(perm_skipped),
            "total_remaining": total_remaining,
            "queued_writes": self._write_queue.qsize(),
            "channels": [{"channel": ch, "remaining": cnt} for ch, cnt in counts.most_common()],
            "queue": items,
        }

    # ------------------------------------------------------------------
    # Channel Management & Flat-Playlist Discovery
    # ------------------------------------------------------------------
    def list_channels_manage(self) -> dict[str, Any]:
        families = self._load_json(self.families_path, {})
        ch_to_family: dict[str, str] = {}
        if isinstance(families, dict):
            for fam, prefixes in families.items():
                if isinstance(prefixes, list):
                    for p in prefixes:
                        ch_to_family[p] = fam
        rules = self.get_channel_rules()
        q_info = self.build_queue()
        rem_map = {c["channel"]: c["remaining"] for c in q_info["channels"]}

        with self._queue_cache_lock:
            rows = list(self._db_channel_stats)
        if not rows and self.db_path.exists() and self.db_path.stat().st_size <= 20 * 1024 * 1024:
            self._refresh_queue_db_snapshot()
            with self._queue_cache_lock:
                rows = list(self._db_channel_stats)

        channels = []
        for r in rows:
            pref = r["prefix"]
            rule = rules.get(pref) or {}
            channels.append(
                {
                    "id": r["id"],
                    "prefix": pref,
                    "yt_url": r["yt_url"] or "",
                    "family": ch_to_family.get(pref, ""),
                    "min_duration_min": int(rule.get("min_duration_min") or 0),
                    "transcribed": int(r["transcribed"] or 0),
                    "remaining_queue": rem_map.get(pref, 0),
                    "skipped": int(r["skipped"] or 0),
                    "words": int(r["words"] or 0),
                }
            )
        return {
            "ok": True,
            "families": sorted(families.keys()) if isinstance(families, dict) else [],
            "total_remaining_queue": q_info["total_remaining"],
            "permanently_skipped": q_info["permanently_skipped"],
            "discovery_job": dict(self.discovery_job),
            "packs_job": dict(self.packs_job),
            "channels": channels,
        }

    def add_channel(
        self,
        *,
        prefix: str,
        yt_url: str,
        family: str = "",
        min_duration_min: int = 0,
        auto_discover: bool = True,
    ) -> dict[str, Any]:
        prefix = (prefix or "").strip()
        if not prefix or len(prefix) > 80:
            raise ValueError("Nom de chaîne requis (1 à 80 caractères)")
        yt_url = validate_youtube_url(yt_url)
        min_duration_min = max(0, min(240, int(min_duration_min or 0)))

        conn = sqlite3.connect(str(self.db_path), timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "INSERT OR IGNORE INTO channels (prefix, yt_url, lang_config) VALUES (?, ?, 'en,fr')",
                (prefix, yt_url),
            )
            conn.execute("UPDATE channels SET yt_url=? WHERE prefix=?", (yt_url, prefix))
            row = conn.execute("SELECT id FROM channels WHERE prefix=?", (prefix,)).fetchone()
            ch_id = int(row[0])
            conn.commit()
            self._ch_map[prefix.lower()] = ch_id
        finally:
            conn.close()

        # Save thematic family mapping if provided
        if family.strip():
            fam = re.sub(r"[^A-Za-z0-9_-]+", "_", family.strip())
            with self._file_lock:
                fams = self._load_json(self.families_path, {})
                if not isinstance(fams, dict):
                    fams = {}
                # Remove from any previous family first
                for lst in fams.values():
                    if isinstance(lst, list) and prefix in lst:
                        lst.remove(prefix)
                fams.setdefault(fam, [])
                if prefix not in fams[fam]:
                    fams[fam].append(prefix)
                _atomic_write_json(self.families_path, fams)

        # Save min-duration filter rule if set
        with self._file_lock:
            rules = self._load_json(self.rules_path, {})
            if not isinstance(rules, dict):
                rules = {}
            if min_duration_min > 0:
                rules[prefix] = {"min_duration_min": min_duration_min}
            elif prefix in rules and prefix != "PowerfulJRE":
                del rules[prefix]
            _atomic_write_json(self.rules_path, rules)

        disc_res = None
        if auto_discover:
            disc_res = self.start_discovery_job(prefix=prefix, yt_url=yt_url)
        with self._queue_cache_lock:
            self._db_cache_ts = 0.0
            if not any(c["prefix"] == prefix for c in self._db_channel_stats):
                self._db_channel_stats.append({
                    "id": ch_id, "prefix": prefix, "yt_url": yt_url,
                    "transcribed": 0, "skipped": 0, "words": 0,
                })
        return {"ok": True, "channel_id": ch_id, "prefix": prefix, "yt_url": yt_url, "discovery": disc_res}

    def start_discovery_job(self, *, prefix: str, yt_url: str) -> dict[str, Any]:
        yt_url = validate_youtube_url(yt_url)
        with self._job_lock:
            if self.discovery_job["running"]:
                return {"started": False, "reason": "Une découverte YouTube est déjà en cours"}
            self.discovery_job.update(
                {
                    "running": True,
                    "channel": prefix,
                    "started_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "finished_at": None,
                    "last_result": None,
                    "last_error": None,
                    "log_tail": [f"Découverte flat-playlist (sans 429) pour {prefix}…"],
                }
            )

        def _worker() -> None:
            try:
                target_url = yt_url
                if "/@" in target_url and not any(
                    target_url.rstrip("/").endswith(s) for s in ("/videos", "/streams", "/playlists")
                ) and "list=" not in target_url:
                    target_url = target_url.rstrip("/") + "/videos"

                cmd = _find_ytdlp(self.root) + [
                    "--flat-playlist",
                    "--dump-single-json",
                    "--no-warnings",
                    "--skip-download",
                    target_url,
                ]
                r = subprocess.run(
                    cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=240
                )
                if r.returncode != 0:
                    raise RuntimeError((r.stderr or r.stdout or f"yt-dlp code {r.returncode}").strip()[-400:])

                info = json.loads(r.stdout)
                entries = info.get("entries") or []
                videos = []
                for e in entries:
                    if not isinstance(e, dict):
                        continue
                    vid = e.get("id")
                    if not vid or len(str(vid)) != 11:
                        continue
                    videos.append(
                        {
                            "id": str(vid),
                            "title": e.get("title") or str(vid),
                            "duration": e.get("duration") or 0,
                        }
                    )

                with self._file_lock:
                    disc = self._load_json(self.discovery_path, {})
                    if not isinstance(disc, dict):
                        disc = {}
                    prev = disc.get(prefix, {}).get("new", []) if isinstance(disc.get(prefix), dict) else []
                    merged_map = {v["id"]: v for v in prev if isinstance(v, dict) and v.get("id")}
                    for v in videos:
                        merged_map[v["id"]] = v
                    merged_list = list(merged_map.values())
                    disc[prefix] = {
                        "channel_id": info.get("channel_id") or info.get("id") or "",
                        "url": target_url,
                        "total": len(merged_list),
                        "new": merged_list,
                    }
                    _atomic_write_json(self.discovery_path, disc)

                msg = f"{prefix} : {len(videos)} vidéos détectées ({len(merged_list)} suivies dans la file dynamique)."
                with self._job_lock:
                    self.discovery_job["last_result"] = msg
                    self.discovery_job["log_tail"] = self.discovery_job["log_tail"][-15:] + [msg]
            except Exception as e:
                with self._job_lock:
                    self.discovery_job["last_error"] = str(e)
                    self.discovery_job["log_tail"] = self.discovery_job["log_tail"][-15:] + [f"Erreur: {e}"]
            finally:
                with self._job_lock:
                    self.discovery_job["running"] = False
                    self.discovery_job["finished_at"] = datetime.datetime.now(
                        datetime.timezone.utc
                    ).strftime("%Y-%m-%dT%H:%M:%SZ")

        threading.Thread(target=_worker, daemon=True).start()
        return {"started": True, "channel": prefix}

    # ------------------------------------------------------------------
    # Thematic NotebookLM Packs Job + Custom Topic Pack Export
    # ------------------------------------------------------------------
    def start_packs_job(self) -> dict[str, Any]:
        with self._job_lock:
            if self.packs_job["running"]:
                return {"started": False, "reason": "Génération des packs déjà en cours"}
            self.packs_job.update(
                {
                    "running": True,
                    "started_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "finished_at": None,
                    "last_result": None,
                    "last_error": None,
                    "log_tail": ["Lancement de la génération des packs NotebookLM…"],
                }
            )

        def _worker() -> None:
            try:
                scripts_dir = self.root / "SCRIPTS"
                if self.families_path.is_file():
                    cmd = [sys.executable, str(scripts_dir / "generate_thematic_packs.py")]
                else:
                    cmd = [sys.executable, str(scripts_dir / "pipeline_core.py"), "packs"]
                env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(self.root),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                )
                lines: list[str] = []
                assert proc.stdout is not None
                for line in proc.stdout:
                    s = line.strip()
                    if s:
                        lines = lines[-19:] + [s]
                        with self._job_lock:
                            self.packs_job["log_tail"] = lines
                rc = proc.wait()
                with self._job_lock:
                    if rc == 0:
                        self.packs_job["last_result"] = "Packs NotebookLM régénérés avec succès."
                    else:
                        self.packs_job["last_error"] = f"Code retour {rc}"
            except Exception as e:
                with self._job_lock:
                    self.packs_job["last_error"] = str(e)
            finally:
                with self._job_lock:
                    self.packs_job["running"] = False
                    self.packs_job["finished_at"] = datetime.datetime.now(
                        datetime.timezone.utc
                    ).strftime("%Y-%m-%dT%H:%M:%SZ")

        threading.Thread(target=_worker, daemon=True).start()
        return {"started": True}

    def build_topic_pack(
        self,
        *,
        query: str,
        hits: list[dict[str, Any]],
        max_words: int = 450_000,
    ) -> tuple[str, str, dict[str, Any]]:
        """Compile a ready-to-upload NotebookLM .txt source from the full transcripts of top matching videos."""
        ordered_ids: list[str] = []
        seen: set[str] = set()
        for h in hits:
            vid = h.get("youtube_id")
            if vid and vid not in seen:
                seen.add(vid)
                ordered_ids.append(vid)

        if not ordered_ids:
            raise ValueError("Aucune vidéo correspondante pour créer le pack")

        conn = sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
        conn.row_factory = sqlite3.Row
        try:
            placeholders = ",".join("?" for _ in ordered_ids)
            rows = conn.execute(
                f"""
                SELECT v.youtube_id, c.prefix AS channel, v.title, v.upload_date, v.transcript, v.word_count
                FROM videos v JOIN channels c ON v.channel_id = c.id
                WHERE v.youtube_id IN ({placeholders})
                """,
                ordered_ids,
            ).fetchall()
        finally:
            conn.close()

        by_id = {r["youtube_id"]: dict(r) for r in rows}
        blocks = [
            f"# PACK THÉMATIQUE NOTEBOOKLM — {query}",
            f"# Généré le {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')} | Sources classées par pertinence hybride",
            "",
        ]
        total_words = 0
        included = 0
        for vid in ordered_ids:
            row = by_id.get(vid)
            if not row or not (row.get("transcript") or "").strip():
                continue
            txt = row["transcript"].strip()
            wc = len(txt.split())
            if included > 0 and total_words + wc > max_words:
                break
            blocks.append("=" * 72)
            blocks.append(f"CHAÎNE : {row['channel']}")
            blocks.append(f"TITRE  : {row['title'] or vid}")
            blocks.append(f"DATE   : {row['upload_date'] or 'n/a'}")
            blocks.append(f"LIEN   : https://www.youtube.com/watch?v={vid}")
            blocks.append("=" * 72)
            blocks.append(txt)
            blocks.append("")
            total_words += wc
            included += 1

        if included == 0:
            raise ValueError("Aucune transcription complète disponible pour ces vidéos")

        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", query).strip("_")[:40] or "sujet"
        filename = f"NotebookLM_Pack_{slug}_{included}vids.txt"
        return filename, "\n".join(blocks), {"videos": included, "words": total_words}
