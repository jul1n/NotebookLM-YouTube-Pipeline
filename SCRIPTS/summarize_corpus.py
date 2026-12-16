#!/usr/bin/env python3
"""Incremental Video & Channel Summarizer using CascadeRouter.

Stores structured summaries locally under <LocalRoot>/vectors/summaries.db
(never on Google Drive). Reads PIPELINE_V15.db strictly in read-only mode.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import llm_router as router_mod
import vector_rag as vrag


def open_summaries_db(local_root: Path) -> sqlite3.Connection:
    db_path = local_root / "vectors" / "summaries.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS video_summaries (
            youtube_id TEXT PRIMARY KEY,
            channel TEXT NOT NULL,
            title TEXT,
            upload_date TEXT,
            text_sha256 TEXT NOT NULL,
            summary TEXT NOT NULL,
            model TEXT,
            tier_id TEXT,
            in_tokens INTEGER DEFAULT 0,
            out_tokens INTEGER DEFAULT 0,
            cost_usd REAL DEFAULT 0.0,
            created_at TEXT NOT NULL
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_vs_channel ON video_summaries(channel)")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS channel_digests (
            channel TEXT PRIMARY KEY,
            video_count INTEGER NOT NULL,
            digest TEXT NOT NULL,
            model TEXT,
            updated_at TEXT NOT NULL
        )
        """
    )
    con.commit()
    return con


def _compact_transcript(text: str, max_words: int = 2200) -> str:
    words = text.split()
    if len(words) <= max_words:
        return " ".join(words)
    head = words[: max_words // 2]
    tail = words[-(max_words // 2) :]
    return " ".join(head) + "\n[...]\n" + " ".join(tail)


def summarize_videos(
    *,
    root: Path | None = None,
    channel: str | None = None,
    limit: int | None = None,
    verbose: bool = True,
) -> dict[str, Any]:
    if limit is not None and limit < 1:
        raise ValueError("Limite strictement positive requise")
    t0 = time.perf_counter()
    db_path, local_root = vrag.resolve_paths(root)
    main_con = vrag.open_main_db_ro(db_path)
    sum_con = open_summaries_db(local_root)
    router = router_mod.CascadeRouter(local_root / "vectors" / "llm_usage.json")

    try:
        existing = {
            r["youtube_id"]: r["text_sha256"]
            for r in sum_con.execute("SELECT youtube_id, text_sha256 FROM video_summaries")
        }

        sql = """
            SELECT v.youtube_id
            FROM videos v
            JOIN channels c ON c.id = v.channel_id
            WHERE v.transcript IS NOT NULL AND LENGTH(TRIM(v.transcript)) > 0
        """
        params: list[Any] = []
        if channel:
            sql += " AND LOWER(c.prefix) = LOWER(?)"
            params.append(channel)
        sql += " ORDER BY c.prefix, v.upload_date DESC, v.id DESC"
        excluded = vrag.quality_exclusions(main_con)
        candidates = [r[0] for r in main_con.execute(sql, params) if r[0] not in excluded]
        skipped = done = failed = 0
        total_cost = 0.0
        for idx, ident in enumerate(candidates, start=1):
            if limit is not None and done + failed >= limit:
                break
            # Release the SQLite read statement before waiting on a remote provider.
            r = main_con.execute("""
                SELECT v.youtube_id, c.prefix AS channel, v.title, v.upload_date, v.transcript
                FROM videos v JOIN channels c ON c.id=v.channel_id WHERE v.youtube_id=?
            """, (ident,)).fetchone()
            if not r or not r["transcript"]:
                continue
            h = vrag.sha256_text(r["transcript"])
            if existing.get(ident) == h:
                skipped += 1
                continue
            excerpt = _compact_transcript(r["transcript"])
            messages = [
                {
                    "role": "system",
                    "content": (
                        "Tu résumes des transcriptions vidéo pour une base de connaissances. "
                        "Réponds en français de façon structurée et concise (120-160 mots max) : "
                        "1) Thème principal, 2) 3 à 5 idées ou conseils clés, 3) Intervenants/concepts cités."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Chaîne: {r['channel']}\nTitre: {r['title']}\nDate: {r['upload_date'] or 'n/a'}\n\n"
                        f"Transcription:\n{excerpt}"
                    ),
                },
            ]
            res = router.complete(messages, temperature=0.2, max_tokens=280)
            if not res.get("ok"):
                failed += 1
                if verbose:
                    print(f"  [{idx}/{len(candidates)}] ÉCHEC {r['youtube_id']}: {res.get('errors')}", flush=True)
                continue

            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            sum_con.execute(
                """
                INSERT OR REPLACE INTO video_summaries
                (youtube_id, channel, title, upload_date, text_sha256, summary, model, tier_id, in_tokens, out_tokens, cost_usd, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r["youtube_id"],
                    r["channel"],
                    r["title"] or "",
                    r["upload_date"] or "",
                    h,
                    res["text"],
                    res["model"],
                    res["tier_id"],
                    res["in_tokens"],
                    res["out_tokens"],
                    res["cost_usd"],
                    now_iso,
                ),
            )
            sum_con.commit()
            done += 1
            total_cost += res["cost_usd"]
            if verbose and (done % 5 == 0 or idx == len(candidates)):
                print(
                    f"  [{idx}/{len(candidates)}] {r['youtube_id']} via {res['tier_id']} ({res['elapsed_s']}s)",
                    flush=True,
                )

        return {
            "status": "ok",
            "channel": channel or "ALL",
            "summarized": done,
            "skipped": skipped,
            "failed": failed,
            "cost_usd": round(total_cost, 6),
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
    finally:
        main_con.close()
        sum_con.close()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Pipeline de résumés vidéo incrémental")
    parser.add_argument("--root", type=Path, default=None)
    parser.add_argument("--channel", default=None)
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    res = summarize_videos(root=args.root, channel=args.channel, limit=args.limit)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
