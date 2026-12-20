#!/usr/bin/env python3
"""Local CPU Vectorization & Hybrid RAG engine (USearch HNSW + SQLite FTS5).

Reads transcripts strictly in read-only mode from PIPELINE_V15.db and stores
all vector indices + chunk metadata locally under <LocalRoot>/vectors/
(never synced to Google Drive).
"""

from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
from itertools import islice
import hashlib
import json
import os
import re
import sqlite3
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

DEFAULT_MODEL = "minishlab/potion-multilingual-128M"
CHUNK_WORDS = 350
OVERLAP_WORDS = 50
DEFAULT_BATCH_SIZE = 512

STOPWORDS = {
    # FR
    "le", "la", "les", "un", "une", "des", "du", "de", "d", "l", "et", "ou",
    "a", "au", "aux", "en", "dans", "sur", "pour", "par", "avec", "sans",
    "est", "sont", "que", "qui", "quoi", "quel", "quelle", "quels", "quelles",
    "comment", "pourquoi", "quand", "ce", "cet", "cette", "ces", "se", "sa",
    "son", "ses", "leur", "leurs", "nous", "vous", "ils", "elles", "il", "elle",
    "on", "je", "tu", "ne", "pas", "plus", "moins", "tres", "tout", "tous",
    "faire", "fait", "etre", "avoir", "ont", "peut", "peuvent", "vers",
    # EN
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "at",
    "by", "from", "is", "are", "was", "were", "be", "been", "being", "that",
    "this", "these", "those", "it", "its", "as", "what", "how", "why", "when",
    "where", "who", "which", "do", "does", "did", "can", "could", "should",
    "would", "about", "into", "their", "they", "them", "we", "you", "your",
}


def resolve_paths(root: Path | None = None, *, portable_fallback: bool = False) -> tuple[Path, Path]:
    """Resolve (db_path, local_root) from DATABASE/local-runtime.json, env vars, or portable <root>/data/."""
    if root is None:
        root = Path(__file__).resolve().parent.parent
    env_db = os.environ.get("RAG_DB_PATH", "").strip()
    env_local = os.environ.get("RAG_LOCAL_ROOT", "").strip()
    if env_db and env_local:
        return Path(env_db), Path(env_local)
    cfg_path = root / "DATABASE" / "local-runtime.json"
    if cfg_path.exists():
        cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        db_path = Path(cfg["DatabasePath"])
        local_root = Path(cfg["LocalRoot"])
        return db_path, local_root
    if portable_fallback:
        local_root = root / "data"
        local_root.mkdir(parents=True, exist_ok=True)
        return local_root / "PIPELINE_V15.db", local_root
    raise FileNotFoundError(f"local-runtime.json introuvable: {cfg_path}")


def model_slug(model_name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", model_name).strip("_")
    if not slug.strip("."):
        raise ValueError("Nom de modèle invalide")
    return slug


def vector_dir_for(local_root: Path, model_name: str) -> Path:
    d = local_root / "vectors" / model_slug(model_name)
    d.mkdir(parents=True, exist_ok=True)
    return d


def open_main_db_ro(db_path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def open_chunks_db(vec_dir: Path) -> sqlite3.Connection:
    db_path = vec_dir / "chunks.db"
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA temp_store=MEMORY")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS indexed_videos (
            youtube_id TEXT PRIMARY KEY,
            channel TEXT NOT NULL,
            title TEXT,
            upload_date TEXT,
            text_sha256 TEXT NOT NULL,
            chunk_count INTEGER NOT NULL,
            word_count INTEGER NOT NULL,
            indexed_at TEXT NOT NULL
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS chunks (
            chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
            youtube_id TEXT NOT NULL,
            channel TEXT NOT NULL,
            title TEXT,
            upload_date TEXT,
            chunk_index INTEGER NOT NULL,
            chunk_total INTEGER NOT NULL,
            text TEXT NOT NULL
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_iv_channel ON indexed_videos(channel)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_chunks_yt ON chunks(youtube_id)")
    con.execute("CREATE INDEX IF NOT EXISTS idx_chunks_ch ON chunks(channel)")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    con.commit()
    return con


def chunk_text(
    text: str,
    chunk_words: int = CHUNK_WORDS,
    overlap_words: int = OVERLAP_WORDS,
) -> list[str]:
    """Split transcript into overlapping word-boundary chunks."""
    words = text.split()
    if not words:
        return []
    if len(words) <= chunk_words:
        return [" ".join(words)]
    step = max(1, chunk_words - overlap_words)
    chunks: list[str] = []
    for start in range(0, len(words), step):
        end = start + chunk_words
        chunk = " ".join(words[start:end])
        if chunk:
            chunks.append(chunk)
        if end >= len(words):
            break
    return chunks


def format_embed_input(channel: str, title: str, upload_date: str, body: str) -> str:
    date_str = upload_date or "n/a"
    return f"[{channel} | {title} | {date_str}]\n{body}"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def get_embedder(model_name: str, threads: int | None = None):
    from fastembed import TextEmbedding

    kwargs: dict[str, Any] = {"model_name": model_name}
    if threads is not None and "potion" not in model_name.lower():
        kwargs["threads"] = threads
    return TextEmbedding(**kwargs)


def load_or_create_index(vec_dir: Path, dim: int):
    from usearch.index import Index

    idx_path = vec_dir / "hnsw.usearch"
    index = Index(ndim=dim, metric="cos", dtype="f16")
    if idx_path.exists() and idx_path.stat().st_size > 0:
        index.load(str(idx_path))
    return index


@contextmanager
def index_writer(vec_dir: Path):
    # A separate SQLite lock spans all channel commits and is released on process exit.
    with closing(sqlite3.connect(vec_dir / "writer.lock.db", timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("Index déjà en cours de modification ou verrou inaccessible") from exc
        yield


def finish_publication(con, vec_dir):
    pending = con.execute("SELECT value FROM meta WHERE key='pending_index'").fetchone()
    if pending is None:
        return
    staged = vec_dir / "hnsw.usearch.tmp"
    target = vec_dir / "hnsw.usearch"
    # If replace succeeded just before a crash, only the marker is left.
    if staged.exists():
        os.replace(staged, target)
    if not target.is_file() or target.stat().st_size != int(pending[0]):
        raise RuntimeError("Index incomplet, restaurer le couple chunks.db / hnsw.usearch")
    with con:
        con.execute("DELETE FROM meta WHERE key='pending_index'")


def publish_index(con, index, vec_dir):
    # Save before commit. The marker and all chunk changes commit together.
    staged = vec_dir / "hnsw.usearch.tmp"
    index.save(str(staged))
    size = staged.stat().st_size
    if not size:
        raise RuntimeError("Fichier vectoriel vide")
    con.execute("INSERT OR REPLACE INTO meta VALUES('pending_index', ?)", (str(size),))
    con.commit()
    finish_publication(con, vec_dir)


def quality_exclusions(con):
    """Match only the reviewed text, just as for NotebookLM TXT exports."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='pipeline_quality_exclusions'").fetchone():
        return set()
    rows = con.execute("""
        SELECT e.youtube_id, e.transcript_sha256, v.transcript
        FROM pipeline_quality_exclusions e JOIN videos v ON v.youtube_id=e.youtube_id
    """)
    return {ident for ident, expected, body in rows if sha256_text(body or "") == expected}


def _changed_videos(rows, existing, reindex, counters, excluded):
    for row in rows:
        if row["youtube_id"] in excluded:
            continue
        digest = sha256_text(row["transcript"])
        signature = (digest, row["channel"], row["title"] or "", row["upload_date"])
        if not reindex and existing.get(row["youtube_id"]) == signature:
            counters["skipped"] += 1
            continue
        yield row, digest


def _remove_video(con, index, ident):
    keys = [r[0] for r in con.execute("SELECT chunk_id FROM chunks WHERE youtube_id=?", (ident,))]
    if keys:
        index.remove(np.array(keys, dtype=np.uint64))
        con.execute("DELETE FROM chunks WHERE youtube_id=?", (ident,))
    con.execute("DELETE FROM indexed_videos WHERE youtube_id=?", (ident,))


def export_snapshot(root, model_name, output):
    """Export a new immutable set of files, including all committed WAL pages."""
    db_path, local_root = resolve_paths(root)
    vec_dir = vector_dir_for(local_root, model_name)
    output.mkdir(parents=True, exist_ok=False)
    with index_writer(vec_dir), closing(open_main_db_ro(vec_dir / "chunks.db")) as chunks:
        if chunks.execute("SELECT 1 FROM meta WHERE key='pending_index'").fetchone():
            raise RuntimeError("Publication incomplète, relancer index avant export")
        meta = dict(chunks.execute("SELECT key,value FROM meta"))
        if meta.get("model_name") != model_name:
            raise RuntimeError("Modèle inattendu")
        from usearch.index import Index

        index = Index(ndim=int(meta["dim"]), metric="cos", dtype="f16")
        source = vec_dir / "hnsw.usearch"
        index.view(str(source))
        if len(index) != chunks.execute("SELECT count(*) FROM chunks").fetchone()[0]:
            raise RuntimeError("Index et chunks.db désynchronisés")
        shutil.copyfile(source, output / source.name)
        with closing(open_main_db_ro(db_path)) as main:
            for connection, name in ((main, "PIPELINE_V15.db"), (chunks, "chunks.db")):
                with closing(sqlite3.connect(output / name)) as target:
                    connection.backup(target, pages=1024)
                    target.execute("PRAGMA journal_mode=DELETE")
                    if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise RuntimeError(f"Sauvegarde invalide : {name}")


def _ordered_channels(
    main_con: sqlite3.Connection,
    channel: str | None = None,
    priority_channels: list[str] | None = None,
) -> list[str]:
    if channel:
        # A targeted job does not need to sum words or scan transcripts on other channels.
        return [r[0] for r in main_con.execute("SELECT prefix FROM channels ORDER BY id")
                if r[0].casefold() == channel.casefold()]
    rows = main_con.execute(
        """
        SELECT c.prefix, SUM(COALESCE(v.word_count, 0)) AS words
        FROM channels c
        JOIN videos v ON v.channel_id = c.id
        WHERE v.transcript IS NOT NULL AND LENGTH(TRIM(v.transcript)) > 0
        GROUP BY c.prefix
        ORDER BY words DESC, c.prefix ASC
        """
    ).fetchall()
    all_ch = [r["prefix"] for r in rows]
    if not priority_channels:
        return all_ch
    priority = {}
    for value in priority_channels:
        priority.setdefault(value.strip().casefold(), len(priority))
    return sorted(all_ch, key=lambda value: priority.get(value.casefold(), len(priority)))


def index_corpus(
    *,
    root: Path | None = None,
    channel: str | None = None,
    priority_channels: list[str] | None = None,
    model_name: str = DEFAULT_MODEL,
    limit: int | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
    threads: int | None = None,
    reindex: bool = False,
    prune: bool = False,
    verbose: bool = True,
) -> dict[str, Any]:
    """Incrementally vectorize transcripts into local USearch HNSW + SQLite chunks.db."""
    t_start = time.perf_counter()
    db_path, local_root = resolve_paths(root)
    vec_dir = vector_dir_for(local_root, model_name)

    if prune and (channel or limit is not None):
        raise ValueError("Le nettoyage exige un parcours intégral")
    if batch_size < 1 or (limit is not None and limit < 1):
        raise ValueError("Limite et taille de lot strictement positives requises")
    with index_writer(vec_dir), closing(open_main_db_ro(db_path)) as main_con, closing(open_chunks_db(vec_dir)) as chunks_con:
        finish_publication(chunks_con, vec_dir)
        channels = _ordered_channels(main_con, channel=channel, priority_channels=priority_channels)
        if not channels:
            return {"status": "no_matching_channels", "channel": channel, "model": model_name}

        existing = {
            r[0]: tuple(r)[1:]
            for r in chunks_con.execute(
                "SELECT youtube_id, text_sha256, channel, COALESCE(title,''), COALESCE(upload_date,'') FROM indexed_videos"
            )
        }

        t_model0 = time.perf_counter()
        embedder = get_embedder(model_name, threads=threads)
        probe_vec = next(embedder.embed(["warmup"]))
        dim = int(len(probe_vec))
        previous = dict(chunks_con.execute("SELECT key, value FROM meta"))
        if previous.get("model_name", model_name) != model_name or previous.get("dim", str(dim)) != str(dim):
            raise RuntimeError("Modèle incompatible avec le répertoire vectoriel")
        index = load_or_create_index(vec_dir, dim)
        if len(index) != chunks_con.execute("SELECT count(*) FROM chunks").fetchone()[0]:
            raise RuntimeError("Index et chunks.db désynchronisés, restaurer ou reconstruire dans un nouveau dossier")
        if verbose:
            print(
                f"[RAG] Modèle prêt: {model_name} (dim={dim}) en {time.perf_counter() - t_model0:.1f}s | "
                f"Index existant: {len(index)} vecteurs | Chaînes ciblées: {len(channels)}",
                flush=True,
            )

        chunks_con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('model_name', ?)", (model_name,))
        chunks_con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('dim', ?)", (str(dim),))
        chunks_con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('backend', 'usearch_f16_cos')")
        chunks_con.commit()

        total_videos_indexed = 0
        total_videos_skipped = 0
        total_chunks_indexed = 0
        channels_completed = 0
        t_embed_global = time.perf_counter()
        remaining_limit = limit

        removed = 0
        excluded = quality_exclusions(main_con)
        if prune and existing:
            # Only a full run can conclude that a source disappeared.
            missing = set(existing)
            for row in main_con.execute("SELECT youtube_id FROM videos WHERE trim(coalesce(transcript,'')) != ''"):
                if row[0] not in excluded:
                    missing.discard(row[0])
            for ident in missing:
                _remove_video(chunks_con, index, ident)
                del existing[ident]
                removed += 1
            if removed:
                publish_index(chunks_con, index, vec_dir)

        for ch_idx, ch_name in enumerate(channels, start=1):
            sql = """
                SELECT v.youtube_id, c.prefix AS channel, v.title,
                       COALESCE(v.upload_date, '') AS upload_date,
                       v.transcript, COALESCE(v.word_count, 0) AS word_count
                FROM videos v
                JOIN channels c ON c.id = v.channel_id
                WHERE c.prefix = ?
                  AND v.transcript IS NOT NULL
                  AND LENGTH(TRIM(v.transcript)) > 0
                ORDER BY v.upload_date DESC, v.id DESC
            """
            t_ch0 = time.perf_counter()
            ch_chunks_done = ch_videos_done = 0
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            counters = {"skipped": 0}
            rows = main_con.execute(sql, (ch_name,))
            changed = _changed_videos(rows, existing, reindex, counters, excluded)
            while remaining_limit is None or remaining_limit > 0:
                group = list(islice(changed, min(50, remaining_limit or 50)))
                if not group:
                    break
                embed_texts: list[str] = []
                chunk_rows: list[tuple[Any, ...]] = []
                video_rows: list[tuple[Any, ...]] = []

                cur = chunks_con.cursor()
                for row, h in group:
                    yt_id = row["youtube_id"]
                    title = row["title"] or ""
                    udate = row["upload_date"] or ""
                    wcount = row["word_count"] or len(row["transcript"].split())

                    if yt_id in existing:
                        _remove_video(chunks_con, index, yt_id)

                    chunks = chunk_text(row["transcript"])
                    total_c = len(chunks)
                    for idx_c, body in enumerate(chunks):
                        embed_texts.append(format_embed_input(ch_name, title, udate, body))
                        chunk_rows.append((yt_id, ch_name, title, udate, idx_c, total_c, body))
                    video_rows.append((yt_id, ch_name, title, udate, h, total_c, wcount, now_iso))

                if embed_texts:
                    # Insert chunks first to get autoincrement chunk_ids
                    chunk_ids: list[int] = []
                    for c_row in chunk_rows:
                        cur.execute(
                            """
                            INSERT INTO chunks
                            (youtube_id, channel, title, upload_date, chunk_index, chunk_total, text)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            c_row,
                        )
                        chunk_ids.append(cur.lastrowid)

                    vecs = np.vstack(
                        list(embedder.embed(embed_texts, batch_size=batch_size))
                    ).astype(np.float16, copy=False)
                    keys = np.array(chunk_ids, dtype=np.uint64)
                    index.add(keys, vecs)

                cur.executemany(
                    """
                    INSERT OR REPLACE INTO indexed_videos
                    (youtube_id, channel, title, upload_date, text_sha256, chunk_count, word_count, indexed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    video_rows,
                )
                ch_videos_done += len(group)
                ch_chunks_done += len(embed_texts)
                if remaining_limit is not None:
                    remaining_limit -= len(group)

            rows.close()
            total_videos_skipped += counters["skipped"]
            if ch_videos_done:
                publish_index(chunks_con, index, vec_dir)
            total_videos_indexed += ch_videos_done
            total_chunks_indexed += ch_chunks_done
            channels_completed += 1

            ch_dt = max(0.01, time.perf_counter() - t_ch0)
            if verbose:
                print(
                    f"[{ch_idx}/{len(channels)}] {ch_name}: +{ch_videos_done} vidéos "
                    f"(+{ch_chunks_done} chunks) en {ch_dt:.1f}s ({ch_chunks_done / ch_dt:.0f} ch/s) | "
                    f"Total index: {len(index)} vecteurs",
                    flush=True,
                )

            if remaining_limit == 0:
                break

        total_elapsed = time.perf_counter() - t_start
        return {
            "status": "ok",
            "model": model_name,
            "backend": "usearch_f16_cos",
            "dim": dim,
            "channels_processed": channels_completed,
            "videos_indexed": total_videos_indexed,
            "videos_skipped": total_videos_skipped,
            "videos_removed": removed,
            "chunks_indexed": total_chunks_indexed,
            "total_vectors": int(len(index)),
            "elapsed_seconds": round(total_elapsed, 2),
            "avg_chunks_per_sec": round(
                total_chunks_indexed / max(0.01, time.perf_counter() - t_embed_global), 1
            ),
            "vector_dir": str(vec_dir),
        }


def _extract_fts_terms(query: str) -> list[str]:
    tokens = re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ0-9]{2,}", query.lower())
    filtered = [t for t in tokens if t not in STOPWORDS]
    seen: set[str] = set()
    out: list[str] = []
    for t in filtered:
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out[:10]


def _best_snippet(transcript: str, terms: list[str], window_words: int = 180) -> str:
    words = transcript.split()
    if len(words) <= window_words:
        return " ".join(words)
    if not terms:
        return " ".join(words[:window_words])
    low_words = [w.lower() for w in words]
    best_pos = 0
    best_hits = -1
    step = 40
    for i in range(0, max(1, len(words) - window_words + 1), step):
        seg = " ".join(low_words[i : i + window_words])
        hits = sum(1 for t in terms if t in seg)
        if hits > best_hits:
            best_hits = hits
            best_pos = i
    return " ".join(words[best_pos : best_pos + window_words])


def hybrid_search(
    query: str,
    *,
    root: Path | None = None,
    channel: str | None = None,
    model_name: str = DEFAULT_MODEL,
    top_k: int = 8,
    max_per_video: int = 2,
    w_vec: float = 1.0,
    w_fts: float = 0.65,
) -> list[dict[str, Any]]:
    """Run Hybrid Search combining USearch HNSW cosine vectors + SQLite FTS5 BM25 via RRF."""
    db_path, local_root = resolve_paths(root)
    vec_dir = vector_dir_for(local_root, model_name)
    idx_path = vec_dir / "hnsw.usearch"
    if not idx_path.exists():
        raise FileNotFoundError(
            f"Index HNSW introuvable dans {vec_dir}. Lancez d'abord 'index'."
        )

    with closing(open_main_db_ro(db_path)) as main_con, closing(open_main_db_ro(vec_dir / "chunks.db")) as chunks_con:
        dim_row = chunks_con.execute("SELECT value FROM meta WHERE key='dim'").fetchone()
        embedder = get_embedder(model_name)
        q_vec = np.asarray(next(embedder.embed([query])), dtype=np.float16)
        dim = int(dim_row["value"]) if dim_row else int(len(q_vec))

        from usearch.index import Index

        index = Index(ndim=dim, metric="cos", dtype="f16")
        index.view(str(idx_path))  # memory-mapped zero-copy load!

        return rank_hits(query, q_vec, index, chunks_con, main_con, channel=channel, top_k=top_k,
                         max_per_video=max_per_video, w_vec=w_vec, w_fts=w_fts)


def rank_hits(query, q_vec, index, chunks_con, main_con, *, channel=None, top_k=8,
              max_per_video=2, w_vec=1.0, w_fts=0.65):
    """Same vector and lexical ranking for the CLI and the Web service."""
    if chunks_con.execute("SELECT 1 FROM meta WHERE key='pending_index'").fetchone():
        raise RuntimeError("Publication de l’index en attente, relancer la synchronisation")
    if top_k < 1 or max_per_video < 1:
        raise ValueError("Limites de recherche strictement positives")
    # Oversample when filtering by channel
    search_count = min(len(index), max(400, top_k * 60) if channel else max(40, top_k * 6))
    matches = index.search(q_vec, search_count)
    keys = [int(k) for k in matches.keys]
    dists = [float(d) for d in matches.distances]

    excluded = quality_exclusions(main_con)
    # Batch fetch chunk payloads from SQLite
    chunk_map: dict[int, sqlite3.Row] = {}
    for i in range(0, len(keys), 500):
        batch_ids = keys[i : i + 500]
        placeholders = ",".join("?" for _ in batch_ids)
        for row in chunks_con.execute(
            f"SELECT * FROM chunks WHERE chunk_id IN ({placeholders})", batch_ids
        ).fetchall():
            chunk_map[int(row["chunk_id"])] = row

    candidates: dict[tuple[str, int], dict[str, Any]] = {}
    video_best_chunk: dict[str, tuple[str, int]] = {}
    vec_rank = 0
    for cid, dist in zip(keys, dists):
        row = chunk_map.get(cid)
        if row is None or row["youtube_id"] in excluded:
            continue
        if channel and row["channel"].lower() != channel.lower():
            continue
        vec_rank += 1
        sim = round(1.0 - dist, 4)
        yt_id = row["youtube_id"]
        c_idx = int(row["chunk_index"])
        key = (yt_id, c_idx)
        candidates[key] = {
            "youtube_id": yt_id,
            "url": f"https://www.youtube.com/watch?v={yt_id}",
            "channel": row["channel"],
            "title": row["title"] or "",
            "upload_date": row["upload_date"] or "",
            "chunk_index": c_idx,
            "chunk_total": int(row["chunk_total"]),
            "text": row["text"],
            "vec_score": sim,
            "vec_rank": vec_rank,
            "fts_rank": None,
            "rrf_score": w_vec / (60.0 + vec_rank),
        }
        if yt_id not in video_best_chunk:
            video_best_chunk[yt_id] = key
        if vec_rank >= max(30, top_k * 5):
            break

    # 2) Lexical FTS5 (BM25) search
    terms = _extract_fts_terms(query)
    if terms:
        fts_query = " OR ".join(f'"{t}"' for t in terms)
        fts_sql = """
            SELECT v.youtube_id, c.prefix AS channel, v.title,
                   COALESCE(v.upload_date, '') AS upload_date,
                   v.transcript, bm25(videos_fts) AS bm25_score
            FROM videos_fts
            JOIN videos v ON v.id = videos_fts.rowid
            JOIN channels c ON c.id = v.channel_id
            WHERE videos_fts MATCH ?
        """
        fts_params: list[Any] = [fts_query]
        if channel:
            fts_sql += " AND LOWER(c.prefix) = LOWER(?)"
            fts_params.append(channel)
        fts_sql += " ORDER BY bm25_score LIMIT ?"
        fts_params.append(max(20, top_k * 3))

        try:
            fts_rows = main_con.execute(fts_sql, fts_params).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table: videos_fts" not in str(exc):
                raise
            fts_rows = []

        for rank, row in enumerate(fts_rows, start=1):
            yt_id = row["youtube_id"]
            if yt_id in excluded:
                continue
            fts_boost = w_fts / (60.0 + rank)
            if yt_id in video_best_chunk:
                key = video_best_chunk[yt_id]
                candidates[key]["fts_rank"] = rank
                candidates[key]["rrf_score"] += fts_boost
            else:
                key = (yt_id, -1)
                candidates[key] = {
                    "youtube_id": yt_id,
                    "url": f"https://www.youtube.com/watch?v={yt_id}",
                    "channel": row["channel"],
                    "title": row["title"] or "",
                    "upload_date": row["upload_date"] or "",
                    "chunk_index": -1,
                    "chunk_total": 0,
                    "text": _best_snippet(row["transcript"] or "", terms),
                    "vec_score": None,
                    "vec_rank": None,
                    "fts_rank": rank,
                    "rrf_score": fts_boost,
                }

    ranked = sorted(candidates.values(), key=lambda x: x["rrf_score"], reverse=True)
    results: list[dict[str, Any]] = []
    per_video: dict[str, int] = {}
    for item in ranked:
        yt_id = item["youtube_id"]
        if per_video.get(yt_id, 0) >= max_per_video:
            continue
        per_video[yt_id] = per_video.get(yt_id, 0) + 1
        item["rrf_score"] = round(item["rrf_score"], 5)
        results.append(item)
        if len(results) >= top_k:
            break
    return results


def get_status(
    *,
    root: Path | None = None,
    model_name: str = DEFAULT_MODEL,
) -> dict[str, Any]:
    _, local_root = resolve_paths(root)
    vec_dir = vector_dir_for(local_root, model_name)
    db_path = vec_dir / "chunks.db"
    if not db_path.exists():
        return {"indexed": False, "vector_dir": str(vec_dir), "model": model_name}

    con = open_main_db_ro(db_path)
    try:
        rows = con.execute(
            """
            SELECT channel, COUNT(*), SUM(chunk_count), SUM(word_count), MAX(indexed_at)
            FROM indexed_videos
            GROUP BY channel
            ORDER BY SUM(word_count) DESC
            """
        ).fetchall()
        total_bytes = sum(
            p.stat().st_size for p in vec_dir.rglob("*") if p.is_file()
        )
        return {
            "indexed": True,
            "model": model_name,
            "backend": "usearch_f16_cos",
            "vector_dir": str(vec_dir),
            "disk_size_mb": round(total_bytes / (1024 * 1024), 2),
            "channels_count": len(rows),
            "total_videos": sum(r[1] for r in rows),
            "total_chunks": sum(r[2] for r in rows),
            "total_words": sum(r[3] for r in rows),
            "channels": [
                {
                    "channel": r[0],
                    "videos": r[1],
                    "chunks": r[2],
                    "words": r[3],
                    "last_indexed_at": r[4],
                }
                for r in rows
            ],
        }
    finally:
        con.close()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(
        description="Vectorisation CPU locale (FastEmbed + USearch HNSW) & Recherche Hybride FTS5"
    )
    parser.add_argument("--root", type=Path, default=None, help="Racine du projet NotebookLM")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Modèle FastEmbed (défaut: {DEFAULT_MODEL})")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_idx = sub.add_parser("index", help="Indexer une chaîne ou tout le corpus (incrémental)")
    p_idx.add_argument("--channel", default=None, help="Nom exact d'une chaîne unique")
    p_idx.add_argument(
        "--priority-channels",
        default=None,
        help="Chaînes à traiter en premier séparées par virgule (ex: 'Tim Ferriss,My First Million')",
    )
    p_idx.add_argument("--limit", type=int, default=None, help="Limiter le nombre total de vidéos")
    p_idx.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    p_idx.add_argument("--threads", type=int, default=None)
    p_idx.add_argument("--prune", action="store_true", help="Retirer de l’index les vidéos sans transcription source (parcours complet)")
    p_idx.add_argument("--reindex", action="store_true", help="Forcer la ré-indexation")

    p_search = sub.add_parser("search", help="Recherche hybride (Vecteurs HNSW + FTS5 BM25)")
    p_search.add_argument("query", help="Question en français ou en anglais")
    p_search.add_argument("--channel", default=None, help="Filtrer par chaîne")
    p_search.add_argument("--top-k", type=int, default=6)
    p_search.add_argument("--json", action="store_true", dest="as_json")

    sub.add_parser("status", help="Afficher l'état de l'index vectoriel local")

    snap = sub.add_parser("snapshot", help="Copie cohérente des bases SQLite et de l’index pour le VPS")
    snap.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.cmd == "snapshot":
        export_snapshot(args.root, args.model, args.output)
        return 0
    if args.cmd == "index":
        prio = args.priority_channels.split(",") if args.priority_channels else None
        res = index_corpus(
            root=args.root,
            channel=args.channel,
            priority_channels=prio,
            model_name=args.model,
            limit=args.limit,
            batch_size=args.batch_size,
            threads=args.threads,
            reindex=args.reindex,
            prune=args.prune,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "search":
        hits = hybrid_search(
            args.query,
            root=args.root,
            channel=args.channel,
            model_name=args.model,
            top_k=args.top_k,
        )
        if args.as_json:
            print(json.dumps(hits, ensure_ascii=False, indent=2))
        else:
            for i, h in enumerate(hits, start=1):
                src = []
                if h["vec_rank"] is not None:
                    src.append(f"vec#{h['vec_rank']} ({h['vec_score']})")
                if h["fts_rank"] is not None:
                    src.append(f"fts#{h['fts_rank']}")
                excerpt = h["text"][:320].replace("\n", " ")
                print(
                    f"\n[{i}] {h['channel']} — {h['title']} ({h['upload_date'] or 'n/a'})\n"
                    f"    URL: {h['url']} | RRF={h['rrf_score']} ({', '.join(src)})\n"
                    f"    Extrait: {excerpt}..."
                )
        return 0

    if args.cmd == "status":
        print(json.dumps(get_status(root=args.root, model_name=args.model), ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
