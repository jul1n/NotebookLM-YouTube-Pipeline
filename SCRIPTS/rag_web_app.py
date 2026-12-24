#!/usr/bin/env python3
"""Web RAG Interface & API for NotebookLM YouTube Knowledge Base (Local + VPS ready).

Features:
- Preloaded FastEmbed + memory-mapped USearch HNSW + SQLite FTS5 Hybrid Search (< 50 ms)
- Streaming SSE Chat with Ollama, LM Studio, or any OpenAI-compatible API
- Settings & Sync Status dashboard (per-channel sync table, YouTube pause info, 1-click incremental sync)
- Bearer token auth (--auth-token / RAG_AUTH_TOKEN) for VPS deployment
- Zero external frontend/web-framework dependencies (stdlib ThreadingHTTPServer)
"""

from __future__ import annotations

import argparse
import hmac
import math
from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np

# Allow importing vector_rag from the same SCRIPTS directory
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import vector_rag as vrag
import llm_router as router_mod
import summarize_corpus as sum_mod
import ingest_engine as ing_mod

DEBATE_SYSTEM_PROMPT = (
    "Tu es un analyste de recherche expert. Réponds dans la langue de la question (français par défaut) "
    "en t'appuyant UNIQUEMENT sur les extraits de vidéos fournis, issus de différentes chaînes/experts. "
    "Structure ta réponse en 4 parties claires :\n"
    "1. **Points de consensus** (ce sur quoi les experts se rejoignent)\n"
    "2. **Divergences & nuances** (les désaccords, angles différents ou limites selon les intervenants)\n"
    "3. **Recommandations / idées concrètes** à retenir\n"
    "4. **Sources citées** en utilisant [1], [2], etc. à chaque affirmation."
)

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

DEFAULT_CONFIG: dict[str, Any] = {
    "provider": "ollama",
    "base_url": os.environ.get("RAG_OLLAMA_URL", "http://127.0.0.1:11434"),
    "model": "qwen2.5:1.5b",
    "api_key": "",
    "top_k": 6,
    "temperature": 0.2,
    "max_tokens": 700,
    "system_prompt": (
        "Tu es un assistant de recherche précis. Réponds dans la langue de la question "
        "(français par défaut) en t'appuyant UNIQUEMENT sur les extraits de vidéos fournis. "
        "Cite tes sources avec [1], [2], etc. Si l'information n'est pas dans les extraits, dis-le clairement."
    ),
}


def public_config(config):
    result = {k: v for k, v in config.items() if k not in {"api_key", "_resolved_key"}}
    result["has_api_key"] = bool(config.get("api_key"))
    if "tiers" in result:
        result["tiers"] = [public_config(t) for t in result["tiers"]]
    return result


def validated_url(url):
    url = url.strip().rstrip("/")
    parts = urllib.parse.urlsplit(url)
    local = parts.hostname in {"localhost", "127.0.0.1", "::1", "ollama"}
    if (not parts.hostname or parts.username is not None or parts.query or parts.fragment
            or "\\" in url or any(c.isspace() for c in url)
            or not (parts.scheme == "https" or (local and parts.scheme == "http"))):
        raise ValueError("URL du fournisseur invalide")
    return url


class RagService:
    """Thread-safe preloaded RAG engine + config + incremental sync manager."""

    def __init__(
        self,
        *,
        root: Path | None = None,
        db_path: Path | None = None,
        vector_dir: Path | None = None,
        model_name: str = vrag.DEFAULT_MODEL,
        auth_token: str = "",
    ) -> None:
        self.root = root or SCRIPTS_DIR.parent
        self.model_name = model_name
        self.auth_token = auth_token.strip()

        # Un index fourni de l'extérieur (VPS) est en lecture seule ; une base seule (Docker) reste modifiable.
        self.external_paths = bool(vector_dir)
        if db_path and vector_dir:
            self.db_path = db_path
            self.local_root = Path(os.environ.get("RAG_STATE_DIR", vector_dir.parent.parent))
            self.vec_dir = vector_dir
        else:
            r_db, r_local = vrag.resolve_paths(self.root, portable_fallback=True)
            self.db_path = db_path or r_db
            self.local_root = r_local
            self.vec_dir = vector_dir or vrag.vector_dir_for(r_local, model_name)

        if not self.db_path.exists():
            ing_mod.ensure_db_schema(self.db_path)
        elif not self.external_paths:
            ing_mod.ensure_search_table(self.db_path)

        self.config_path = self.local_root / "rag_web_config.json"
        self.ingest = ing_mod.IngestEngine(
            root=self.root,
            db_path=self.db_path,
            local_root=self.local_root,
            start_writer=not self.external_paths,
        )
        self._lock = threading.RLock()
        self._sync_lock = threading.Lock()
        self.sync_state: dict[str, Any] = {
            "running": False,
            "started_at": None,
            "finished_at": None,
            "last_result": None,
            "last_error": None,
            "log_tail": [],
        }

        self.config = self._load_config()
        self.router = router_mod.CascadeRouter(self.local_root / "vectors" / "llm_usage.json")
        self.embedder = None
        self.index = None
        self.dim = 256
        self._status_cache: dict[str, Any] | None = None
        self._status_cache_ts: float = 0.0
        self._load_engine()
        # Warm status cache asynchronously so /api/status is instant (< 20 ms)
        threading.Thread(target=self._refresh_db_cache, daemon=True).start()

    def _load_config(self) -> dict[str, Any]:
        cfg = dict(DEFAULT_CONFIG)
        if self.config_path.exists():
            try:
                saved = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    cfg.update(saved)
            except Exception:
                pass
        return cfg

    def save_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            updated = {**self.config, **{k: updates[k] for k in DEFAULT_CONFIG if k in updates}}
            for key, default in DEFAULT_CONFIG.items():
                if isinstance(default, str) and not isinstance(updated[key], str):
                    raise ValueError("Paramètre texte invalide")
            if updated["provider"] not in {"ollama", "openai", "cascade"}:
                raise ValueError("Fournisseur inconnu")
            if updated["provider"] != "cascade":
                updated["base_url"] = validated_url(updated["base_url"])
            if (updated["base_url"] != self.config["base_url"].rstrip("/") or
                    updated["provider"] != self.config["provider"]) and "api_key" not in updates:
                updated["api_key"] = ""
            updated["top_k"] = max(1, min(20, int(updated["top_k"])))
            updated["max_tokens"] = max(128, min(4096, int(updated["max_tokens"])))
            temp = float(updated["temperature"])
            if not math.isfinite(temp):
                raise ValueError("Température invalide")
            updated["temperature"] = max(0.0, min(1.5, temp))
            router_mod.write_json(self.config_path, updated)
            self.config = updated
            return public_config(updated)

    def _load_engine(self) -> None:
        t0 = time.perf_counter()
        print(f"[WEB-RAG] Chargement modèle {self.model_name}...", flush=True)
        embedder = vrag.get_embedder(self.model_name)
        probe = next(embedder.embed(["warmup"]))
        dim = int(len(probe))

        index = self._read_index(dim)
        with self._lock:
            self.embedder = embedder
            self.dim = dim
            self.index = index
        n_vec = len(index) if index is not None else 0
        print(
            f"[WEB-RAG] Prêt en {time.perf_counter() - t0:.2f}s | {n_vec} vecteurs disponibles",
            flush=True,
        )

    def _read_index(self, dim):
        path = self.vec_dir / "hnsw.usearch"
        if not path.exists() or not path.stat().st_size:
            return None
        from usearch.index import Index

        index = Index(ndim=dim, metric="cos", dtype="f16")
        # A persistent memory map prevents os.replace during a Windows sync.
        if os.name == "nt":
            index.load(str(path))
        else:
            index.view(str(path))
        return index

    def reload_index(self) -> None:
        new_idx = self._read_index(self.dim)
        with self._lock:
            self.index = new_idx

    def _open_main_ro(self) -> sqlite3.Connection:
        return vrag.open_main_db_ro(self.db_path)

    def _open_chunks_ro(self) -> sqlite3.Connection:
        return vrag.open_main_db_ro(self.vec_dir / "chunks.db")

    def search(
        self,
        query: str,
        *,
        channel: str | None = None,
        top_k: int | None = None,
        max_per_video: int = 2,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        k = top_k or int(self.config.get("top_k", 6))
        with self._lock:
            embedder = self.embedder
            index = self.index
        if embedder is None or index is None or not len(index):
            return {"query": query, "search_ms": 0.0, "hits": [], "error": "Index vectoriel non chargé"}

        q_vec = np.asarray(next(embedder.embed([query])), dtype=np.float16)
        with closing(self._open_chunks_ro()) as chunks, closing(self._open_main_ro()) as main:
            results = vrag.rank_hits(query, q_vec, index, chunks, main, channel=channel,
                                     top_k=max(1, min(20, k)), max_per_video=max_per_video)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {"query": query, "channel": channel, "search_ms": elapsed_ms, "hits": results}

    def _refresh_db_cache(self) -> dict[str, Any]:
        main_con = self._open_main_ro()
        try:
            db_totals = main_con.execute(
                """
                SELECT COUNT(*) AS total_videos,
                       SUM(CASE WHEN trim(coalesce(transcript, '')) != '' THEN 1 ELSE 0 END) AS transcribed,
                       SUM(CASE WHEN status = 'PENDING' THEN 1 ELSE 0 END) AS pending,
                       SUM(COALESCE(word_count, 0)) AS words
                FROM videos
                """
            ).fetchone()

            pause_until = None
            try:
                p_row = main_con.execute(
                    "SELECT value FROM pipeline_control WHERE key='youtube_pause_until'"
                ).fetchone()
                if p_row:
                    pause_until = p_row["value"]
            except sqlite3.OperationalError:
                pass

            ch_rows = main_con.execute(
                """
                SELECT c.prefix,
                       COUNT(v.id) AS total_videos,
                       SUM(CASE WHEN trim(coalesce(v.transcript, '')) != '' THEN 1 ELSE 0 END) AS transcribed,
                       SUM(CASE WHEN v.status = 'PENDING' THEN 1 ELSE 0 END) AS pending,
                       SUM(COALESCE(v.word_count, 0)) AS words
                FROM channels c
                LEFT JOIN videos v ON v.channel_id = c.id
                GROUP BY c.prefix
                ORDER BY words DESC, c.prefix ASC
                """
            ).fetchall()
            snap = {
                "totals": dict(db_totals),
                "pause_until": pause_until,
                "channels": [dict(r) for r in ch_rows],
            }
            with self._lock:
                self._status_cache = snap
                self._status_cache_ts = time.time()
            return snap
        finally:
            main_con.close()

    def get_sync_status(self, force_refresh: bool = False) -> dict[str, Any]:
        with self._lock:
            snap = self._status_cache
            age = time.time() - self._status_cache_ts

        # Fast path: if cache is missing on very first second, build from chunks.db immediately
        # while DB snapshot finishes in background
        if force_refresh or (snap is not None and age > 120):
            threading.Thread(target=self._refresh_db_cache, daemon=True).start()

        ch_main: dict[str, dict[str, Any]] = {}
        if snap is not None:
            db_totals = snap["totals"]
            pause_until = snap["pause_until"]
            for r in snap["channels"]:
                ch_main[r["prefix"]] = {
                    "channel": r["prefix"],
                    "total_videos": r["total_videos"],
                    "transcribed": r["transcribed"],
                    "pending": r["pending"],
                    "words": r["words"],
                    "vectorized": 0,
                    "chunks": 0,
                    "last_indexed_at": None,
                }
        else:
            db_totals = {"total_videos": 0, "transcribed": 0, "pending": 0, "words": 0}
            pause_until = None

        vec_total_videos = 0
        vec_total_chunks = 0
        last_indexed = None
        disk_mb = 0.0
        cpath = self.vec_dir / "chunks.db"
        if cpath.exists():
            chunks_con = self._open_chunks_ro()
            try:
                for r in chunks_con.execute(
                    """
                    SELECT channel, COUNT(*) AS cnt, SUM(chunk_count) AS chunks,
                           SUM(word_count) AS words, MAX(indexed_at) AS last_at
                    FROM indexed_videos
                    GROUP BY channel
                    ORDER BY words DESC
                    """
                ).fetchall():
                    ch = r["channel"]
                    vec_total_videos += r["cnt"]
                    vec_total_chunks += r["chunks"] or 0
                    if r["last_at"] and (last_indexed is None or r["last_at"] > last_indexed):
                        last_indexed = r["last_at"]
                    if ch not in ch_main:
                        ch_main[ch] = {
                            "channel": ch,
                            "total_videos": r["cnt"],
                            "transcribed": r["cnt"],
                            "pending": 0,
                            "words": r["words"] or 0,
                            "vectorized": r["cnt"],
                            "chunks": r["chunks"] or 0,
                            "last_indexed_at": r["last_at"],
                        }
                    else:
                        ch_main[ch]["vectorized"] = r["cnt"]
                        ch_main[ch]["chunks"] = r["chunks"] or 0
                        ch_main[ch]["last_indexed_at"] = r["last_at"]
            finally:
                chunks_con.close()
            disk_mb = round(
                sum(p.stat().st_size for p in self.vec_dir.rglob("*") if p.is_file())
                / (1024 * 1024),
                2,
            )

        transcribed_total = max(int(db_totals["transcribed"] or 0), vec_total_videos)
        delta_to_vectorize = max(0, transcribed_total - vec_total_videos)
        sync_pct = min(100.0, round((vec_total_videos / transcribed_total * 100), 2)) if transcribed_total else 100.0

        channels_list = []
        for item in ch_main.values():
            delta = max(0, item["transcribed"] - item["vectorized"])
            item["delta"] = delta
            item["sync_status"] = (
                "synced"
                if delta == 0 and item["transcribed"] > 0
                else ("pending_vector" if delta > 0 else "empty")
            )
            channels_list.append(item)

        return {
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "db": {
                "path": str(self.db_path),
                "total_videos": int(db_totals["total_videos"] or vec_total_videos),
                "transcribed": transcribed_total,
                "pending_youtube": int(db_totals["pending"] or 0),
                "total_words": int(db_totals["words"] or 0),
                "youtube_pause_until": pause_until,
                "db_cache_ready": snap is not None,
            },
            "vectors": {
                "model": self.model_name,
                "backend": "usearch_f16_cos",
                "dir": str(self.vec_dir),
                "vectorized_videos": vec_total_videos,
                "total_chunks": vec_total_chunks,
                "delta_to_vectorize": delta_to_vectorize,
                "sync_percent": sync_pct,
                "disk_size_mb": disk_mb,
                "last_indexed_at": last_indexed,
                "loaded_in_ram": self.index is not None,
            },
            "router_usage": self.router.usage,
            "sync_job": dict(self.sync_state),
            "channels": channels_list,
        }

    def start_incremental_sync(self, channel: str | None = None) -> dict[str, Any]:
        if self.external_paths:
            return {"started": False, "reason": "Index externe, synchroniser depuis la machine source"}
        with self._sync_lock:
            if self.sync_state["running"]:
                return {"started": False, "reason": "Synchronisation déjà en cours"}
            self.sync_state.update(
                {
                    "running": True,
                    "started_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "finished_at": None,
                    "last_result": None,
                    "last_error": None,
                    "log_tail": ["Démarrage de la synchronisation incrémentale..."],
                }
            )

        def _worker() -> None:
            try:
                cmd = [sys.executable, str(SCRIPTS_DIR / "vector_rag.py"), "--root", str(self.root), "--model", self.model_name, "index"]
                if channel:
                    cmd += ["--channel", channel]
                env = dict(os.environ, PYTHONUTF8="1")
                proc = subprocess.Popen(
                    cmd,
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
                        with self._sync_lock:
                            self.sync_state["log_tail"] = lines[-20:]
                rc = proc.wait()
                self.reload_index()
                if rc == 0:
                    self._refresh_db_cache()
                    with self._sync_lock:
                        self.sync_state["last_result"] = "Synchronisation terminée avec succès."
                else:
                    with self._sync_lock:
                        self.sync_state["last_error"] = f"Code retour {rc}"
            except Exception as e:
                with self._sync_lock:
                    self.sync_state["last_error"] = str(e)
            finally:
                with self._sync_lock:
                    self.sync_state["running"] = False
                    self.sync_state["finished_at"] = datetime.now(timezone.utc).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )

        threading.Thread(target=_worker, daemon=True).start()
        return {"started": True}

    def list_llm_models(self, provider: str | None = None, base_url: str | None = None, api_key: str | None = None) -> dict[str, Any]:
        cfg = self.config
        prov = (provider or cfg["provider"]).lower()
        url = (base_url or cfg["base_url"]).rstrip("/")
        if url != cfg["base_url"].rstrip("/") or prov != cfg["provider"]:
            return {"ok": False, "error": "Enregistrer le fournisseur avant de lister ses modèles", "models": []}
        validated_url(url)
        key = api_key if api_key is not None else cfg.get("api_key", "")
        headers = {"Accept": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            if prov == "ollama":
                req = urllib.request.Request(f"{url}/api/tags", headers=headers)
                with router_mod.open_llm(req, timeout=4) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                models = [
                    {
                        "name": m.get("name"),
                        "size_gb": round((m.get("size") or 0) / (1024**3), 2),
                    }
                    for m in data.get("models", [])
                ]
                return {"ok": True, "provider": prov, "models": models}
            else:
                endpoint = f"{url}/models" if url.endswith("/v1") else f"{url}/v1/models"
                req = urllib.request.Request(endpoint, headers=headers)
                with router_mod.open_llm(req, timeout=4) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                models = [{"name": m.get("id"), "size_gb": None} for m in data.get("data", [])]
                return {"ok": True, "provider": prov, "models": models}
        except Exception as e:
            return {"ok": False, "provider": prov, "error": str(e), "models": []}

    def stream_llm(
        self,
        messages: list[dict[str, str]],
        *,
        config_override: dict[str, Any] | None = None,
    ):
        """Yield ('token', text) and finally ('metrics', dict) from Ollama or OpenAI-compatible API."""
        cfg = dict(self.config)
        if config_override:
            cfg.update({k: v for k, v in config_override.items() if v is not None})
        prov = str(cfg.get("provider", "ollama")).lower()
        if prov == "cascade":
            t0 = time.perf_counter()
            res = self.router.complete(
                messages,
                temperature=float(cfg.get("temperature", 0.2)),
                max_tokens=int(cfg.get("max_tokens", 700)),
            )
            if not res.get("ok"):
                raise RuntimeError("Routeur cascade indisponible: " + " | ".join(res.get("errors") or ["aucun fournisseur actif"]))
            text = res.get("text") or ""
            if text:
                yield ("token", text)
            total_s = max(0.001, time.perf_counter() - t0)
            toks = int(res.get("out_tokens") or max(1, len(text.split())))
            yield (
                "metrics",
                {
                    "model": f"{res.get('tier_id', 'cascade')}:{res.get('model', '')}",
                    "provider": "cascade",
                    "ttft_s": round(total_s, 2),
                    "total_s": round(total_s, 2),
                    "tokens": toks,
                    "tok_per_sec": round(toks / total_s, 1),
                },
            )
            return
        base_url = str(cfg.get("base_url", "http://127.0.0.1:11434")).rstrip("/")
        model = str(cfg.get("model", "qwen2.5:1.5b"))
        temp = float(cfg.get("temperature", 0.2))
        max_tokens = int(cfg.get("max_tokens", 700))
        validated_url(base_url)
        api_key = str(cfg.get("api_key", "") or "")

        t0 = time.perf_counter()
        ttft: float | None = None
        eval_count = 0
        eval_duration_ns = 0
        chunk_count = 0

        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        if prov == "ollama":
            payload = {
                "model": model,
                "messages": messages,
                "stream": True,
                "options": {
                    "temperature": temp,
                    "num_predict": max_tokens,
                    "num_ctx": 4096,
                    "repeat_penalty": 1.15,
                },
            }
            req = urllib.request.Request(
                f"{base_url}/api/chat",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with router_mod.open_llm(req, timeout=180) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    obj = json.loads(line)
                    delta = (obj.get("message") or {}).get("content") or ""
                    if delta:
                        if ttft is None:
                            ttft = time.perf_counter() - t0
                        chunk_count += 1
                        yield ("token", delta)
                    if obj.get("done"):
                        eval_count = int(obj.get("eval_count") or chunk_count)
                        eval_duration_ns = int(obj.get("eval_duration") or 0)
                        break
        else:
            endpoint = (
                f"{base_url}/chat/completions"
                if base_url.endswith("/v1")
                else f"{base_url}/v1/chat/completions"
            )
            payload = {
                "model": model,
                "messages": messages,
                "temperature": temp,
                "max_tokens": max_tokens,
                "stream": True,
            }
            req = urllib.request.Request(
                endpoint,
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with router_mod.open_llm(req, timeout=180) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    obj = json.loads(data_str)
                    choices = obj.get("choices") or []
                    if choices:
                        delta = (choices[0].get("delta") or {}).get("content") or ""
                        if delta:
                            if ttft is None:
                                ttft = time.perf_counter() - t0
                            chunk_count += 1
                            yield ("token", delta)

        total_s = max(0.001, time.perf_counter() - t0)
        if eval_duration_ns > 0 and eval_count > 0:
            tok_s = round(eval_count / (eval_duration_ns / 1e9), 1)
        else:
            tok_s = round((eval_count or chunk_count) / max(0.001, total_s - (ttft or 0.0)), 1)
        yield (
            "metrics",
            {
                "model": model,
                "provider": prov,
                "ttft_s": round(ttft or total_s, 2),
                "total_s": round(total_s, 2),
                "tokens": eval_count or chunk_count,
                "tok_per_sec": tok_s,
            },
        )


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NotebookLM RAG — Base YouTube Universelle</title>
<style>
  :root {
    --bg: #0b1020; --panel: #131b2e; --panel2: #1a243d; --border: #263354;
    --text: #e6edf7; --muted: #8fa3c4; --accent: #4f8cff; --accent2: #22c55e;
    --warn: #f59e0b; --danger: #ef4444;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background: var(--bg); color: var(--text); line-height: 1.5;
  }
  header {
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap;
    gap: 12px; padding: 14px 22px; background: var(--panel); border-bottom: 1px solid var(--border);
    position: sticky; top: 0; z-index: 10;
  }
  .brand { font-weight: 700; font-size: 1.05rem; display: flex; align-items: center; gap: 10px; }
  .pill {
    font-size: .78rem; padding: 3px 9px; border-radius: 999px;
    background: rgba(34,197,94,.14); color: #4ade80; border: 1px solid rgba(34,197,94,.3);
  }
  .pill.warn { background: rgba(245,158,11,.14); color: #fbbf24; border-color: rgba(245,158,11,.35); }
  nav { display: flex; gap: 8px; }
  nav button {
    background: transparent; color: var(--muted); border: 1px solid var(--border);
    padding: 7px 14px; border-radius: 8px; cursor: pointer; font-weight: 600;
  }
  nav button.active { background: var(--accent); color: #fff; border-color: var(--accent); }
  main { max-width: 1120px; margin: 20px auto; padding: 0 18px 60px; }
  .hidden { display: none !important; }
  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 12px;
    padding: 18px; margin-bottom: 16px;
  }
  .row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
  input[type=text], input[type=password], input[type=number], select, textarea {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 9px 12px; font-size: .95rem; font-family: inherit;
  }
  textarea { width: 100%; resize: vertical; min-height: 68px; }
  button.primary {
    background: var(--accent); color: #fff; border: none; border-radius: 8px;
    padding: 10px 18px; font-weight: 600; cursor: pointer; font-size: .95rem;
  }
  button.primary:disabled { opacity: .5; cursor: not-allowed; }
  button.secondary {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 8px 13px; cursor: pointer; font-size: .88rem;
  }
  .chips { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
  .chip {
    font-size: .8rem; background: var(--panel2); color: var(--muted);
    border: 1px solid var(--border); border-radius: 999px; padding: 4px 11px; cursor: pointer;
  }
  .chip:hover { color: var(--text); border-color: var(--accent); }
  .answer-box {
    white-space: pre-wrap; font-size: .98rem; line-height: 1.65;
    background: #0e1526; border: 1px solid var(--border); border-radius: 10px; padding: 16px;
    min-height: 60px;
  }
  .metrics { font-size: .82rem; color: var(--muted); margin-top: 8px; display: flex; gap: 14px; flex-wrap: wrap; }
  .source-item {
    background: var(--panel2); border: 1px solid var(--border); border-radius: 10px;
    padding: 12px 14px; margin-top: 10px;
  }
  .source-item a { color: #7db0ff; text-decoration: none; font-weight: 600; }
  .source-item a:hover { text-decoration: underline; }
  .source-meta { font-size: .8rem; color: var(--muted); margin: 3px 0 6px; }
  .source-text { font-size: .86rem; color: #cbd5e1; }
  .grid-kpi { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; margin-bottom: 16px; }
  .kpi { background: var(--panel2); border: 1px solid var(--border); border-radius: 10px; padding: 14px; }
  .kpi .lbl { font-size: .78rem; color: var(--muted); text-transform: uppercase; letter-spacing: .04em; }
  .kpi .val { font-size: 1.45rem; font-weight: 700; margin-top: 4px; }
  table { width: 100%; border-collapse: collapse; font-size: .88rem; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 600; position: sticky; top: 0; background: var(--panel); }
  .table-wrap { max-height: 420px; overflow: auto; border: 1px solid var(--border); border-radius: 8px; }
  .form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
  label.field { display: flex; flex-direction: column; gap: 5px; font-size: .85rem; color: var(--muted); }
  pre.log {
    background: #070b14; color: #a7f3d0; padding: 10px; border-radius: 8px;
    font-size: .8rem; max-height: 180px; overflow: auto; border: 1px solid var(--border);
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span>NotebookLM RAG</span>
    <span id="hdr-badge" class="pill">Chargement…</span>
  </div>
  <nav>
    <button id="tab-chat-btn" class="active" onclick="showTab('chat')">Interroger</button>
    <button id="tab-channels-btn" onclick="showTab('channels')">Chaînes & Capture</button>
    <button id="tab-settings-btn" onclick="showTab('settings')">Paramètres & Synchro</button>
  </nav>
</header>

<main>
  <!-- TAB 1: CHAT / SEARCH -->
  <section id="tab-chat">
    <div class="card">
      <div class="row" style="margin-bottom:10px">
        <select id="channel-select" style="min-width:240px;flex:1">
          <option value="">Toutes les chaînes</option>
        </select>
        <select id="mode-select">
          <option value="rag">Réponse IA (RAG + Sources)</option>
          <option value="debate">Débat / Consensus d’experts</option>
          <option value="search">Recherche seule (instantanée)</option>
          <option value="summary">Synthèse globale (Résumés)</option>
        </select>
        <input id="topk-input" type="number" min="1" max="20" value="6" style="width:78px" title="Nombre de sources">
      </div>
      <textarea id="query-input" placeholder="Posez une question en français ou en anglais sur votre base YouTube… (Ctrl+Entrée pour envoyer)"></textarea>
      <div class="row" style="margin-top:10px;justify-content:space-between">
        <div class="chips">
          <span class="chip" onclick="useSample('Quelles idées de business ennuyeux et rentables reviennent souvent ?','')">Idées business</span>
          <span class="chip" onclick="useSample('Quels sont les points d’accord et de désaccord sur le sommeil et la longévité ?','','debate')">Débat : Sommeil & longévité</span>
          <span class="chip" onclick="useSample('Comment apprendre rapidement une nouvelle compétence ou langue ?','')">Apprentissage rapide</span>
        </div>
        <div class="row">
          <button id="topic-pack-btn" class="secondary" onclick="downloadTopicPack()" title="Générer un fichier .txt NotebookLM prêt à importer sur ce sujet">📦 Pack NotebookLM</button>
          <button id="send-btn" class="primary" onclick="runQuery()">Envoyer</button>
        </div>
      </div>
    </div>

    <div id="answer-card" class="card hidden">
      <h3 style="margin:0 0 10px;font-size:1rem">Réponse</h3>
      <div id="answer-box" class="answer-box"></div>
      <div id="metrics-box" class="metrics"></div>
    </div>

    <div id="sources-card" class="card hidden">
      <h3 style="margin:0 0 6px;font-size:1rem">Sources citées (<span id="sources-count">0</span>)</h3>
      <div id="sources-list"></div>
    </div>
  </section>

  <!-- TAB 2: CHANNELS & CAPTURE -->
  <section id="tab-channels" class="hidden">
    <div class="card">
      <div class="row" style="justify-content:space-between;margin-bottom:10px">
        <h3 style="margin:0">Capture navigateur & Packs NotebookLM</h3>
        <div class="row">
          <a href="/tampermonkey/notebooklm-universal.user.js" target="_blank" style="text-decoration:none">
            <button class="primary" type="button">🧩 Installer Tampermonkey Universel v5.0</button>
          </a>
          <button id="packs-btn" class="secondary" onclick="startPacksJob()">📦 Régénérer packs thématiques</button>
        </div>
      </div>
      <div id="capture-summary" style="font-size:.88rem;color:var(--muted);margin-bottom:8px">Chargement de la file dynamique…</div>
      <div id="packs-log-wrap" class="hidden">
        <div style="font-size:.8rem;color:var(--muted);margin-bottom:4px">Journal génération packs NotebookLM :</div>
        <pre id="packs-log" class="log"></pre>
      </div>
    </div>

    <div class="card">
      <h3 style="margin:0 0 12px">Ajouter une chaîne ou playlist YouTube</h3>
      <div class="form-grid">
        <label class="field">Nom de la chaîne
          <input id="add-ch-name" type="text" placeholder="Ex. Huberman Lab">
        </label>
        <label class="field">URL YouTube (@chaîne ou playlist)
          <input id="add-ch-url" type="text" placeholder="https://www.youtube.com/@hubermanlab">
        </label>
        <label class="field">Famille thématique (pack NotebookLM)
          <input id="add-ch-fam" type="text" list="families-datalist" placeholder="packs_sciences_sante">
          <datalist id="families-datalist"></datalist>
        </label>
        <label class="field">Ignorer clips &lt; X min (0 = tout garder)
          <input id="add-ch-min" type="number" min="0" max="240" value="0">
        </label>
      </div>
      <div class="row" style="margin-top:12px">
        <button id="add-ch-btn" class="primary" onclick="addChannel()">Ajouter & Découvrir les vidéos</button>
        <span id="add-ch-msg" style="font-size:.86rem;color:var(--muted)"></span>
      </div>
      <div id="disc-log-wrap" class="hidden" style="margin-top:10px">
        <div style="font-size:.8rem;color:var(--muted);margin-bottom:4px">Journal découverte YouTube :</div>
        <pre id="disc-log" class="log"></pre>
      </div>
    </div>

    <div class="card">
      <div class="row" style="justify-content:space-between;margin-bottom:10px">
        <h3 style="margin:0">Bibliothèque des chaînes (<span id="ch-manage-count">0</span>)</h3>
        <button class="secondary" onclick="loadChannelsManage()">Actualiser</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Chaîne</th><th>Famille</th><th>Transcrites</th><th>Reste en file</th>
              <th>Sans ST</th><th>Filtre clips</th><th>Mots</th><th>Action</th>
            </tr>
          </thead>
          <tbody id="ch-manage-tbody"></tbody>
        </table>
      </div>
    </div>
  </section>

  <!-- TAB 3: SETTINGS & SYNC -->
  <section id="tab-settings" class="hidden">
    <div class="card">
      <div class="row" style="justify-content:space-between;margin-bottom:12px">
        <h3 style="margin:0">État de synchronisation</h3>
        <div class="row">
          <button class="secondary" onclick="loadStatus()">Actualiser</button>
          <button id="sync-btn" class="primary" onclick="startSync()">Synchroniser les nouvelles vidéos</button>
        </div>
      </div>
      <div class="grid-kpi" id="kpi-grid"></div>
      <div id="sync-log-wrap" class="hidden">
        <div style="font-size:.82rem;color:var(--muted);margin-bottom:4px">Journal de synchronisation incrémentale :</div>
        <pre id="sync-log" class="log"></pre>
      </div>
      <div class="table-wrap" style="margin-top:12px">
        <table>
          <thead>
            <tr>
              <th>Chaîne</th><th>Transcrites</th><th>Vectorisées</th><th>Delta</th>
              <th>Pending YT</th><th>Chunks</th><th>Statut</th>
            </tr>
          </thead>
          <tbody id="channels-tbody"></tbody>
        </table>
      </div>
    </div>

    <div class="card">
      <div class="row" style="justify-content:space-between;margin-bottom:12px">
        <h3 style="margin:0">Configuration du LLM (Local CPU / VPS)</h3>
        <div class="row">
          <button class="secondary" onclick="applyPreset('cascade')">Preset Cascade Gratuit</button>
          <button class="secondary" onclick="applyPreset('groq')">Groq</button>
          <button class="secondary" onclick="applyPreset('gemini')">Gemini</button>
          <button class="secondary" onclick="applyPreset('openrouter')">OpenRouter</button>
          <button class="secondary" onclick="applyPreset('ollama')">Ollama</button>
          <button class="secondary" onclick="applyPreset('lmstudio')">LM Studio</button>
        </div>
      </div>
      <div class="form-grid">
        <label class="field">Fournisseur
          <select id="cfg-provider">
            <option value="cascade">Routeur Cascade Auto (Groq → Gemini → OpenRouter → Ollama)</option>
            <option value="ollama">Ollama (/api/chat)</option>
            <option value="openai">OpenAI / Groq / Gemini / LM Studio (/v1/chat/completions)</option>
          </select>
        </label>
        <label class="field">URL serveur LLM
          <input id="cfg-url" type="text" placeholder="http://127.0.0.1:11434">
        </label>
        <label class="field">Modèle
          <input id="cfg-model" type="text" list="models-datalist" placeholder="qwen2.5:1.5b">
          <datalist id="models-datalist"></datalist>
        </label>
        <label class="field">Clé API (optionnelle)
          <input id="cfg-apikey" type="password" autocomplete="off" placeholder="Vide pour Ollama/LM Studio">
          <span><input id="clear-key" type="checkbox"> Effacer la clé enregistrée</span>
        </label>
        <label class="field">Température
          <input id="cfg-temp" type="number" step="0.05" min="0" max="1.5">
        </label>
        <label class="field">Max tokens réponse
          <input id="cfg-maxtok" type="number" min="128" max="4096">
        </label>
      </div>
      <div class="row" style="margin-top:14px">
        <button class="primary" onclick="saveConfig()">Enregistrer</button>
        <button class="secondary" onclick="refreshModels()">Détecter les modèles</button>
        <button class="secondary" onclick="testLlm()">Tester le LLM & débit</button>
        <span id="cfg-msg" style="font-size:.86rem;color:var(--muted)"></span>
      </div>
    </div>
  </section>
</main>

<script>
let tokenParam = new URLSearchParams(location.hash.slice(1)).get('token') || '';
if (location.hash || location.search) history.replaceState(null, '', location.pathname);
function apiHeaders(extra = {}) {
  const h = { 'Content-Type': 'application/json', ...extra };
  if (tokenParam) h['Authorization'] = 'Bearer ' + tokenParam;
  return h;
}
function showTab(name) {
  document.getElementById('tab-chat').classList.toggle('hidden', name !== 'chat');
  document.getElementById('tab-channels').classList.toggle('hidden', name !== 'channels');
  document.getElementById('tab-settings').classList.toggle('hidden', name !== 'settings');
  document.getElementById('tab-chat-btn').classList.toggle('active', name === 'chat');
  document.getElementById('tab-channels-btn').classList.toggle('active', name === 'channels');
  document.getElementById('tab-settings-btn').classList.toggle('active', name === 'settings');
  if (name === 'channels') loadChannelsManage();
  if (name === 'settings') { loadStatus(); loadConfig(); }
}
function useSample(q, ch, mode) {
  document.getElementById('query-input').value = q;
  document.getElementById('channel-select').value = ch;
  if (mode) document.getElementById('mode-select').value = mode;
  runQuery();
}
async function downloadTopicPack() {
  const q = document.getElementById('query-input').value.trim();
  if (!q) { alert('Saisissez d’abord un sujet ou une question.'); return; }
  const channel = document.getElementById('channel-select').value || null;
  const btn = document.getElementById('topic-pack-btn');
  const prevTxt = btn.textContent;
  btn.disabled = true;
  btn.textContent = '⏳ Compilation…';
  try {
    const r = await fetch('/api/pack/topic', {
      method: 'POST', headers: apiHeaders(),
      body: JSON.stringify({ query: q, channel, top_k: 15 })
    });
    const data = await r.json();
    if (!r.ok || !data.ok) { alert('Erreur : ' + (data.error || r.status)); return; }
    const blob = new Blob([data.content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = data.filename;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    const ansCard = document.getElementById('answer-card');
    ansCard.classList.remove('hidden');
    document.getElementById('answer-box').textContent =
      `📦 Pack NotebookLM téléchargé : ${data.filename}\n` +
      `${data.stats.videos} vidéos complètes · ${data.stats.words.toLocaleString('fr-FR')} mots (prêt à glisser dans NotebookLM).`;
  } finally {
    btn.disabled = false;
    btn.textContent = prevTxt;
  }
}
async function loadChannelsManage() {
  const r = await fetch('/api/channels/manage', { headers: apiHeaders() });
  if (!r.ok) return;
  const data = await r.json();
  document.getElementById('ch-manage-count').textContent = (data.channels || []).length;
  document.getElementById('capture-summary').innerHTML =
    `File dynamique active : <b>${(data.total_remaining_queue || 0).toLocaleString('fr-FR')} vidéos en attente</b> · ` +
    `Marquées sans sous-titres/indispo : <b>${data.permanently_skipped || 0}</b> · ` +
    `Endpoint Tampermonkey : <code>${location.origin}/api/queue</code>`;
  const dl = document.getElementById('families-datalist');
  dl.innerHTML = (data.families || []).map(f => `<option value="${esc(f)}">`).join('');
  document.getElementById('ch-manage-tbody').innerHTML = (data.channels || []).map(c => `
    <tr>
      <td><b>${esc(c.prefix)}</b></td>
      <td>${esc(c.family || '—')}</td>
      <td>${c.transcribed.toLocaleString('fr-FR')}</td>
      <td>${c.remaining_queue > 0 ? '<span class="pill warn">' + c.remaining_queue + '</span>' : '<span class="pill">0</span>'}</td>
      <td>${c.skipped}</td>
      <td>${c.min_duration_min > 0 ? '&ge; ' + c.min_duration_min + 'm' : 'Tous'}</td>
      <td>${Math.round((c.words || 0) / 1000).toLocaleString('fr-FR')}k</td>
      <td>${c.yt_url ? `<button class="secondary" style="padding:4px 8px;font-size:.78rem" onclick="discoverChannel('${esc(c.prefix).replace(/'/g, "\\\\'")}','${esc(c.yt_url).replace(/'/g, "\\\\'")}')">🔍 Scanner</button>` : '—'}</td>
    </tr>
  `).join('');

  const dj = data.discovery_job || {};
  const dWrap = document.getElementById('disc-log-wrap');
  if (dj.running || (dj.log_tail && dj.log_tail.length)) {
    dWrap.classList.remove('hidden');
    document.getElementById('disc-log').textContent = (dj.log_tail || []).join('\n');
  }
  const pj = data.packs_job || {};
  document.getElementById('packs-btn').disabled = !!pj.running;
  const pWrap = document.getElementById('packs-log-wrap');
  if (pj.running || (pj.log_tail && pj.log_tail.length)) {
    pWrap.classList.remove('hidden');
    document.getElementById('packs-log').textContent = (pj.log_tail || []).join('\n');
  }
  if (dj.running || pj.running) setTimeout(loadChannelsManage, 3000);
}
async function addChannel() {
  const prefix = document.getElementById('add-ch-name').value.trim();
  const yt_url = document.getElementById('add-ch-url').value.trim();
  const family = document.getElementById('add-ch-fam').value.trim();
  const min_duration_min = parseInt(document.getElementById('add-ch-min').value || '0', 10);
  const msg = document.getElementById('add-ch-msg');
  if (!prefix || !yt_url) { msg.textContent = 'Nom et URL YouTube requis.'; return; }
  msg.textContent = 'Enregistrement et découverte en cours…';
  const r = await fetch('/api/channels/add', {
    method: 'POST', headers: apiHeaders(),
    body: JSON.stringify({ prefix, yt_url, family, min_duration_min })
  });
  const data = await r.json();
  if (!r.ok || !data.ok) { msg.textContent = 'Erreur : ' + (data.error || r.status); return; }
  msg.textContent = `Chaîne "${prefix}" ajoutée ! Découverte lancée en arrière-plan.`;
  document.getElementById('add-ch-name').value = '';
  document.getElementById('add-ch-url').value = '';
  loadChannelsManage();
}
async function discoverChannel(prefix, yt_url) {
  const r = await fetch('/api/channels/discover', {
    method: 'POST', headers: apiHeaders(),
    body: JSON.stringify({ prefix, yt_url })
  });
  const data = await r.json();
  if (data.started) loadChannelsManage();
  else alert(data.reason || data.error || 'Découverte impossible');
}
async function startPacksJob() {
  const r = await fetch('/api/packs/generate', { method: 'POST', headers: apiHeaders(), body: '{}' });
  const data = await r.json();
  if (data.started) loadChannelsManage();
  else alert(data.reason || data.error || 'Génération indisponible');
}
function esc(s) {
  return String(s || '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function renderSources(hits) {
  const card = document.getElementById('sources-card');
  const list = document.getElementById('sources-list');
  document.getElementById('sources-count').textContent = hits.length;
  card.classList.remove('hidden');
  list.innerHTML = hits.map((h, i) => `
    <div class="source-item">
      <div>[${i+1}] <a href="${esc(h.url)}" target="_blank" rel="noopener">${esc(h.channel)} — ${esc(h.title)}</a></div>
      <div class="source-meta">Date : ${esc(h.upload_date || 'n/a')} · RRF=${h.rrf_score} ${h.vec_score !== null ? '· Vec=' + h.vec_score : ''} ${h.fts_rank !== null ? '· FTS#' + h.fts_rank : ''}</div>
      <div class="source-text">${esc((h.text || '').slice(0, 420))}…</div>
    </div>
  `).join('');
}

async function runQuery() {
  const q = document.getElementById('query-input').value.trim();
  if (!q) return;
  const channel = document.getElementById('channel-select').value || null;
  const mode = document.getElementById('mode-select').value;
  const top_k = parseInt(document.getElementById('topk-input').value || '6', 10);
  const btn = document.getElementById('send-btn');
  const ansCard = document.getElementById('answer-card');
  const ansBox = document.getElementById('answer-box');
  const metBox = document.getElementById('metrics-box');

  btn.disabled = true;
  metBox.textContent = '';

  try {
    if (mode === 'search') {
      ansCard.classList.add('hidden');
      const r = await fetch('/api/search', {
        method: 'POST', headers: apiHeaders(),
        body: JSON.stringify({ query: q, channel, top_k })
      });
      const data = await r.json();
      renderSources(data.hits || []);
      ansCard.classList.remove('hidden');
      ansBox.textContent = `${(data.hits || []).length} passages trouvés en ${data.search_ms} ms (mode recherche hybride sans LLM).`;
      return;
    }

    ansCard.classList.remove('hidden');
    ansBox.textContent = 'Recherche hybride et génération en cours…';
    const resp = await fetch('/api/chat', {
      method: 'POST', headers: apiHeaders(),
      body: JSON.stringify({ query: q, channel, top_k, mode })
    });
    if (!resp.ok) {
      ansBox.textContent = 'Erreur serveur: ' + resp.status + ' ' + await resp.text();
      return;
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    let started = false;
    let searchMs = 0;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split('\n\n');
      buf = parts.pop();
      for (const part of parts) {
        if (!part.startsWith('data:')) continue;
        const ev = JSON.parse(part.slice(5).trim());
        if (ev.type === 'sources') {
          searchMs = ev.search_ms;
          renderSources(ev.hits || []);
        } else if (ev.type === 'token') {
          if (!started) { ansBox.textContent = ''; started = true; }
          ansBox.textContent += ev.text;
        } else if (ev.type === 'metrics') {
          const m = ev.metrics;
          metBox.innerHTML = `<span>Recherche: <b>${searchMs} ms</b></span><span>Modèle: <b>${esc(m.model)}</b></span><span>1er token: <b>${m.ttft_s} s</b></span><span>Débit: <b>${m.tok_per_sec} tok/s</b></span><span>Tokens: <b>${m.tokens}</b></span>`;
        } else if (ev.type === 'error') {
          ansBox.textContent += '\n\n[Erreur LLM] ' + ev.error;
        }
      }
    }
  } finally {
    btn.disabled = false;
  }
}

async function loadStatus() {
  const r = await fetch('/api/status', { headers: apiHeaders() });
  const st = await r.json();
  const badge = document.getElementById('hdr-badge');
  badge.textContent = `${st.vectors.vectorized_videos.toLocaleString('fr-FR')} / ${st.db.transcribed.toLocaleString('fr-FR')} vidéos (${st.vectors.sync_percent}%)`;
  badge.classList.toggle('warn', st.vectors.delta_to_vectorize > 0);

  // Populate channel dropdown once
  const sel = document.getElementById('channel-select');
  if (sel.options.length <= 1) {
    for (const c of st.channels) {
      const opt = document.createElement('option');
      opt.value = c.channel;
      opt.textContent = `${c.channel} (${c.vectorized})`;
      sel.appendChild(opt);
    }
  }

  document.getElementById('kpi-grid').innerHTML = `
    <div class="kpi"><div class="lbl">Vectorisées</div><div class="val">${st.vectors.vectorized_videos.toLocaleString('fr-FR')} / ${st.db.transcribed.toLocaleString('fr-FR')}</div></div>
    <div class="kpi"><div class="lbl">Delta à indexer</div><div class="val" style="color:${st.vectors.delta_to_vectorize ? '#fbbf24' : '#4ade80'}">${st.vectors.delta_to_vectorize}</div></div>
    <div class="kpi"><div class="lbl">Chunks HNSW</div><div class="val">${st.vectors.total_chunks.toLocaleString('fr-FR')}</div></div>
    <div class="kpi"><div class="lbl">Taille locale</div><div class="val">${st.vectors.disk_size_mb} Mo</div></div>
    <div class="kpi"><div class="lbl">Pending YouTube</div><div class="val">${st.db.pending_youtube}</div></div>
    <div class="kpi"><div class="lbl">Pause YouTube</div><div class="val" style="font-size:.95rem">${esc(st.db.youtube_pause_until || 'Aucune')}</div></div>
  `;

  document.getElementById('channels-tbody').innerHTML = st.channels.map(c => `
    <tr>
      <td>${esc(c.channel)}</td>
      <td>${c.transcribed}</td>
      <td>${c.vectorized}</td>
      <td>${c.delta}</td>
      <td>${c.pending}</td>
      <td>${c.chunks.toLocaleString('fr-FR')}</td>
      <td>${c.sync_status === 'synced' ? '<span class="pill">OK</span>' : '<span class="pill warn">+' + c.delta + ' à indexer</span>'}</td>
    </tr>
  `).join('');

  const job = st.sync_job || {};
  document.getElementById('sync-btn').disabled = !!job.running;
  const logWrap = document.getElementById('sync-log-wrap');
  if (job.running || (job.log_tail && job.log_tail.length)) {
    logWrap.classList.remove('hidden');
    document.getElementById('sync-log').textContent = (job.log_tail || []).join('\n');
  }
  if (job.running) setTimeout(loadStatus, 3000);
}

async function startSync() {
  const r = await fetch('/api/sync/start', { method: 'POST', headers: apiHeaders(), body: '{}' });
  const data = await r.json();
  if (data.started) loadStatus();
  else document.getElementById('hdr-badge').textContent = data.reason || 'Synchronisation indisponible';
}

async function loadConfig(response) {
  const r = response || await fetch('/api/config', { headers: apiHeaders() });
  const c = await r.json();
  document.getElementById('cfg-provider').value = c.provider || 'ollama';
  document.getElementById('cfg-url').value = c.base_url || '';
  document.getElementById('cfg-model').value = c.model || '';
  const key = document.getElementById('cfg-apikey');
  key.value = '';
  key.placeholder = c.has_api_key ? 'Clé enregistrée, laisser vide pour la conserver' : 'Clé facultative';
  document.getElementById('cfg-temp').value = c.temperature ?? 0.2;
  document.getElementById('cfg-maxtok').value = c.max_tokens ?? 700;
  document.getElementById('topk-input').value = c.top_k ?? 6;
  refreshModels();
}

function applyPreset(p) {
  if (p === 'cascade') {
    document.getElementById('cfg-provider').value = 'cascade';
    document.getElementById('cfg-url').value = 'http://127.0.0.1:11434';
    document.getElementById('cfg-model').value = 'auto-cascade';
  } else if (p === 'groq') {
    document.getElementById('cfg-provider').value = 'openai';
    document.getElementById('cfg-url').value = 'https://api.groq.com/openai/v1';
    document.getElementById('cfg-model').value = 'llama-3.3-70b-versatile';
  } else if (p === 'gemini') {
    document.getElementById('cfg-provider').value = 'openai';
    document.getElementById('cfg-url').value = 'https://generativelanguage.googleapis.com/v1beta/openai';
    document.getElementById('cfg-model').value = 'gemini-2.5-flash';
  } else if (p === 'openrouter') {
    document.getElementById('cfg-provider').value = 'openai';
    document.getElementById('cfg-url').value = 'https://openrouter.ai/api/v1';
    document.getElementById('cfg-model').value = 'qwen/qwen3-32b:free';
  } else if (p === 'ollama') {
    document.getElementById('cfg-provider').value = 'ollama';
    document.getElementById('cfg-url').value = 'http://127.0.0.1:11434';
    document.getElementById('cfg-model').value = 'qwen2.5:1.5b';
  } else if (p === 'lmstudio') {
    document.getElementById('cfg-provider').value = 'openai';
    document.getElementById('cfg-url').value = 'http://127.0.0.1:1234/v1';
  } else {
    document.getElementById('cfg-provider').value = 'openai';
    document.getElementById('cfg-url').value = 'https://api.openai.com/v1';
  }
}

async function saveConfig() {
  const body = {
    provider: document.getElementById('cfg-provider').value,
    base_url: document.getElementById('cfg-url').value.trim(),
    model: document.getElementById('cfg-model').value.trim(),
    api_key: document.getElementById('cfg-apikey').value.trim(),
    temperature: parseFloat(document.getElementById('cfg-temp').value || '0.2'),
    max_tokens: parseInt(document.getElementById('cfg-maxtok').value || '700', 10),
    top_k: parseInt(document.getElementById('topk-input').value || '6', 10),
  };
  const clear = document.getElementById('clear-key');
  if (clear.checked) body.api_key = '';
  else if (!body.api_key) delete body.api_key;
  const r = await fetch('/api/config', { method: 'POST', headers: apiHeaders(), body: JSON.stringify(body) });
  if (!r.ok) {
    document.getElementById('cfg-msg').textContent = 'Échec de l’enregistrement, vérifiez les paramètres.';
    return;
  }
  clear.checked = false;
  await loadConfig();
  document.getElementById('cfg-msg').textContent = 'Paramètres enregistrés.';
}

async function refreshModels() {
  const prov = document.getElementById('cfg-provider').value;
  const url = document.getElementById('cfg-url').value.trim();
  const r = await fetch(`/api/llm/models?provider=${encodeURIComponent(prov)}&base_url=${encodeURIComponent(url)}`, { headers: apiHeaders() });
  const data = await r.json();
  const dl = document.getElementById('models-datalist');
  dl.innerHTML = (data.models || []).map(m => `<option value="${esc(m.name)}">`).join('');
  document.getElementById('cfg-msg').textContent = data.ok
    ? `${data.models.length} modèle(s) détecté(s).`
    : `Serveur LLM hors ligne (${data.error}).`;
}

async function testLlm() {
  document.getElementById('cfg-msg').textContent = 'Test LLM en cours…';
  await saveConfig();
  const r = await fetch('/api/llm/test', { method: 'POST', headers: apiHeaders(), body: '{}' });
  const data = await r.json();
  document.getElementById('cfg-msg').textContent = data.ok
    ? `OK (${data.metrics.model}) — ${data.metrics.tok_per_sec} tok/s (1er token ${data.metrics.ttft_s} s)`
    : `Échec : ${data.error}`;
}

document.getElementById('query-input').addEventListener('keydown', e => {
  if (e.ctrlKey && e.key === 'Enter') runQuery();
});
async function init() {
  let response = await fetch('/api/config', { headers: apiHeaders() });
  if (response.status === 401) {
    tokenParam = prompt('Jeton d’accès au serveur RAG') || '';
    response = await fetch('/api/config', { headers: apiHeaders() });
  }
  if (!response.ok) {
    document.getElementById('query-input').placeholder = 'Accès refusé, rechargez la page.';
    return;
  }
  loadStatus();
  loadConfig(response);
}
init();
</script>
</body>
</html>
"""


def make_handler(service: RagService):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return  # quiet logs

        timeout = 20

        def _is_capture_path(self) -> bool:
            p = urllib.parse.urlparse(self.path).path
            return p in {"/health", "/api/queue", "/api/ingest", "/api/skip"}

        def _check_auth(self) -> bool:
            host = self.headers.get("Host", "").lower()
            origin = (self.headers.get("Origin") or "").lower()
            allowed_origins = {"http://" + host, "https://" + host}
            if self._is_capture_path():
                allowed_origins |= {"https://www.youtube.com", "https://youtube.com"}
            if not host or (origin and origin not in allowed_origins):
                self.send_error(403)
                return False
            if not service.auth_token:
                if host not in {"localhost", "127.0.0.1", f"localhost:{self.server.server_port}", f"127.0.0.1:{self.server.server_port}"}:
                    self.send_error(403)
                    return False
                return True
            auth = self.headers.get("Authorization", "")
            if hmac.compare_digest(auth.encode(), f"Bearer {service.auth_token}".encode()):
                return True
            self.close_connection = True
            self._send_json({"error": "Unauthorized"}, HTTPStatus.UNAUTHORIZED)
            return False

        def end_headers(self):
            origin = self.headers.get("Origin", "")
            if self._is_capture_path() and origin.lower() in {"https://www.youtube.com", "https://youtube.com"}:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            super().end_headers()

        def do_OPTIONS(self) -> None:
            if not self._is_capture_path():
                self.send_error(405)
                return
            self.send_response(204)
            self.end_headers()

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self, max_bytes: int = 65536) -> dict[str, Any]:
            if self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers:
                raise ValueError
            if len(self.headers.get_all("Content-Length", [])) != 1:
                raise ValueError
            length = int(self.headers["Content-Length"])
            if not 0 < length <= max_bytes:
                if length > max_bytes:
                    self.rfile.read(min(length, max_bytes + 1))
                raise ValueError
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
            for key in ("channel", "query", "mode"):
                if key in body and body[key] is not None and not isinstance(body[key], str):
                    raise ValueError
            if "top_k" in body:
                body["top_k"] = max(1, min(20, int(body["top_k"])))
            return body

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            if path == "/health":
                self._send_json({
                    "ok": True,
                    "vectors": len(service.index) if service.index else 0,
                    "db_total": service.ingest.cached_db_total,
                    "queued_writes": service.ingest._write_queue.qsize(),
                })
                return
            if path == "/tampermonkey/notebooklm-universal.user.js":
                tm_path = SCRIPTS_DIR / "tampermonkey_universal_v5.user.js"
                if not tm_path.is_file():
                    self._send_json({"error": "Userscript introuvable"}, 404)
                    return
                raw = tm_path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path == "/" or path == "/index.html":
                raw = HTML_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if not self._check_auth():
                return
            if path == "/api/queue":
                qs = urllib.parse.parse_qs(parsed.query)
                ch = qs.get("channel", [None])[0] or None
                lim_raw = qs.get("limit", [None])[0]
                lim = int(lim_raw) if lim_raw and lim_raw.isdigit() else None
                self._send_json(service.ingest.build_queue(channel=ch, limit=lim))
                return
            if path == "/api/channels/manage":
                self._send_json(service.ingest.list_channels_manage())
                return
            if path == "/api/status":
                self._send_json(service.get_sync_status())
                return
            if path == "/api/config":
                self._send_json(public_config(service.config))
                return
            if path == "/api/router":
                self._send_json({
                    "config": public_config(service.router.config),
                    "usage": service.router.usage,
                })
                return
            if path == "/api/llm/models":
                qs = urllib.parse.parse_qs(parsed.query)
                self._send_json(
                    service.list_llm_models(
                        provider=qs.get("provider", [None])[0],
                        base_url=qs.get("base_url", [None])[0],
                    )
                )
                return
            self._send_json({"error": "Not found"}, 404)

        def do_POST(self) -> None:
            path = urllib.parse.urlparse(self.path).path
            try:
                max_bytes = 4 * 1024 * 1024 if path == "/api/ingest" else 65536
                body = self._read_json(max_bytes=max_bytes)
                if not self._check_auth():
                    return
                if path == "/api/ingest":
                    res = service.ingest.enqueue_ingest(body)
                    self._send_json(res, 200 if res.get("ok") else 400)
                    return
                if path == "/api/skip":
                    res = service.ingest.enqueue_skip(body)
                    self._send_json(res, 200 if res.get("ok") else 400)
                    return
                if path == "/api/channels/add":
                    res = service.ingest.add_channel(
                        prefix=str(body.get("prefix") or ""),
                        yt_url=str(body.get("yt_url") or ""),
                        family=str(body.get("family") or ""),
                        min_duration_min=int(body.get("min_duration_min") or 0),
                        auto_discover=bool(body.get("auto_discover", True)),
                    )
                    self._send_json(res)
                    return
                if path == "/api/channels/discover":
                    res = service.ingest.start_discovery_job(
                        prefix=str(body.get("prefix") or ""),
                        yt_url=str(body.get("yt_url") or ""),
                    )
                    self._send_json(res)
                    return
                if path == "/api/packs/generate":
                    self._send_json(service.ingest.start_packs_job())
                    return
                if path == "/api/pack/topic":
                    q = str(body.get("query") or "").strip()
                    if not q:
                        raise ValueError("query requis")
                    search_res = service.search(
                        q,
                        channel=body.get("channel") or None,
                        top_k=max(5, min(20, int(body.get("top_k") or 15))),
                        max_per_video=1,
                    )
                    hits = search_res.get("hits") or []
                    fname, content, stats = service.ingest.build_topic_pack(query=q, hits=hits)
                    self._send_json({"ok": True, "filename": fname, "content": content, "stats": stats})
                    return
                if path == "/api/config":
                    self._send_json(service.save_config(body))
                    return
                if path == "/api/router":
                    # The web API may adjust budget, model and activation, never key sources or destinations.
                    with service._lock:
                        updates = {}
                        if "budget_cap_usd" in body:
                            cap = float(body["budget_cap_usd"])
                            if not math.isfinite(cap):
                                raise ValueError
                            updates["budget_cap_usd"] = cap
                        if "tiers" in body:
                            tiers = {t["id"]: dict(t) for t in service.router.config["tiers"]}
                            for patch in body["tiers"]:
                                tier = tiers[patch["id"]]
                                if set(patch) - {"id", "enabled", "model"}:
                                    raise ValueError
                                if not isinstance(patch.get("enabled", True), bool) or not isinstance(patch.get("model", ""), str):
                                    raise ValueError
                                tier.update(patch)
                            updates["tiers"] = list(tiers.values())
                        self._send_json(public_config(service.router.save_config(updates)))
                    return
            except (TypeError, ValueError, OverflowError, KeyError, RecursionError) as e:
                self.close_connection = True
                msg = str(e).strip() or "Corps JSON ou paramètres invalides"
                self._send_json({"error": msg}, 400)
                return
            if path == "/api/sync/start":
                self._send_json(service.start_incremental_sync(body.get("channel")))
                return
            if path == "/api/search":
                q = str(body.get("query") or "").strip()
                if not q:
                    self._send_json({"error": "query requis"}, 400)
                    return
                res = service.search(
                    q,
                    channel=body.get("channel") or None,
                    top_k=int(body.get("top_k") or service.config.get("top_k", 6)),
                )
                self._send_json(res)
                return
            if path == "/api/llm/test":
                try:
                    text_parts = []
                    metrics = {}
                    for kind, val in service.stream_llm(
                        [{"role": "user", "content": "Réponds en une phrase courte en français : es-tu prêt ?"}],
                        config_override={"max_tokens": 48},
                    ):
                        if kind == "token":
                            text_parts.append(val)
                        elif kind == "metrics":
                            metrics = val
                    self._send_json({"ok": True, "reply": "".join(text_parts), "metrics": metrics})
                except Exception as e:
                    self._send_json({"ok": False, "error": str(e)}, 200)
                return
            if path == "/api/chat":
                q = str(body.get("query") or "").strip()
                if not q:
                    self._send_json({"error": "query requis"}, 400)
                    return
                mode = str(body.get("mode") or "rag")
                ch = body.get("channel") or None
                if mode == "summary":
                    summary_start = time.perf_counter()
                    sum_con = sum_mod.open_summaries_db(service.local_root)
                    try:
                        if ch:
                            srows = sum_con.execute(
                                "SELECT youtube_id, channel, title, upload_date, summary FROM video_summaries WHERE LOWER(channel)=LOWER(?) ORDER BY upload_date DESC LIMIT 35",
                                (ch,),
                            ).fetchall()
                        else:
                            srows = sum_con.execute(
                                "SELECT youtube_id, channel, title, upload_date, summary FROM video_summaries ORDER BY upload_date DESC LIMIT 35"
                            ).fetchall()
                    finally:
                        sum_con.close()
                    hits = [
                        {
                            "youtube_id": r["youtube_id"],
                            "url": f"https://www.youtube.com/watch?v={r['youtube_id']}",
                            "channel": r["channel"],
                            "title": r["title"] or "",
                            "upload_date": r["upload_date"] or "",
                            "rrf_score": 1.0,
                            "vec_score": None,
                            "fts_rank": None,
                            "text": r["summary"],
                        }
                        for r in srows
                    ]
                    search_res = {"search_ms": round((time.perf_counter() - summary_start) * 1000, 1), "hits": hits}
                elif mode == "debate":
                    search_res = service.search(
                        q,
                        channel=ch,
                        top_k=max(8, min(20, int(body.get("top_k") or 10))),
                        max_per_video=1,
                    )
                    hits = search_res.get("hits", [])
                else:
                    search_res = service.search(
                        q,
                        channel=ch,
                        top_k=int(body.get("top_k") or service.config.get("top_k", 6)),
                    )
                    hits = search_res.get("hits", [])
                if not hits:
                    self._send_json({"error": search_res.get("error", "Aucune source disponible pour cette recherche")}, 422)
                    return
                context_blocks = []
                for idx, h in enumerate(hits, start=1):
                    context_blocks.append(
                        f"[{idx}] Chaîne: {h['channel']} | Titre: {h['title']} | Date: {h['upload_date'] or 'n/a'}\n"
                        f"{h['text']}"
                    )
                user_prompt = (
                    f"Question : {q}\n\n"
                    f"Extraits pertinents de la base YouTube :\n\n"
                    + "\n\n---\n\n".join(context_blocks)
                )
                sys_prompt = DEBATE_SYSTEM_PROMPT if mode == "debate" else service.config["system_prompt"]
                messages = [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ]

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Connection", "close")
                self.end_headers()

                def send_ev(payload: dict[str, Any]) -> None:
                    chunk = f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")
                    self.wfile.write(chunk)
                    self.wfile.flush()

                send_ev({"type": "sources", "search_ms": search_res["search_ms"], "hits": hits})
                try:
                    for kind, val in service.stream_llm(messages):
                        if kind == "token":
                            send_ev({"type": "token", "text": val})
                        elif kind == "metrics":
                            send_ev({"type": "metrics", "metrics": val})
                except Exception as e:
                    err_s = str(e)
                    if "10061" in err_s or "Connection refused" in err_s:
                        prov = service.config.get("provider", "ollama")
                        url = service.config.get("base_url", "")
                        err_s = (
                            f"Le serveur LLM ({prov} — {url}) ne répond pas. "
                            "Démarrez Ollama / LM Studio, ou sélectionnez un fournisseur cloud "
                            "(Groq, Gemini, OpenRouter ou Cascade) dans « Paramètres & Synchro »."
                        )
                    send_ev({"type": "error", "error": err_s})
                send_ev({"type": "done"})
                return

            self._send_json({"error": "Not found"}, 404)

    return Handler


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Interface Web RAG NotebookLM (Local + VPS)")
    parser.add_argument("--host", default=os.environ.get("RAG_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("RAG_PORT", "8765")))
    parser.add_argument("--root", type=Path, default=Path(os.environ["RAG_ROOT"]) if os.environ.get("RAG_ROOT") else None)
    parser.add_argument("--db-path", type=Path, default=Path(os.environ["RAG_DB_PATH"]) if os.environ.get("RAG_DB_PATH") else None)
    parser.add_argument("--vector-dir", type=Path, default=Path(os.environ["RAG_VECTOR_DIR"]) if os.environ.get("RAG_VECTOR_DIR") else None)
    parser.add_argument("--auth-token", default=os.environ.get("RAG_AUTH_TOKEN", ""))
    args = parser.parse_args()

    if args.host not in {"127.0.0.1", "localhost"} and not args.auth_token.strip():
        parser.error("RAG_AUTH_TOKEN obligatoire pour une écoute hors localhost")
    service = RagService(
        root=args.root,
        db_path=args.db_path,
        vector_dir=args.vector_dir,
        auth_token=args.auth_token,
    )
    server = ThreadingHTTPServer((args.host, args.port), make_handler(service))
    print(f"[WEB-RAG] Serveur démarré sur http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
