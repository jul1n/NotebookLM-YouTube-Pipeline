#!/usr/bin/env python3
"""Cascade LLM Router: Free tiers first (Groq -> Gemini -> OpenRouter -> Qwen),
then capped low-cost paid fallback (DeepSeek/Qwen/Haiku/GPT-mini),
with local Ollama as ultimate offline fallback.
"""

from __future__ import annotations

import json
import os
import time
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


DEFAULT_TIERS: list[dict[str, Any]] = [
    {
        "id": "groq_free",
        "label": "Groq (Gratuit - Priorité 1)",
        "provider": "openai",
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",
        "env_key": "GROQ_API_KEY",
        "api_key": "",
        "enabled": True,
        "is_paid": False,
        "price_in_per_m": 0.0,
        "price_out_per_m": 0.0,
    },
    {
        "id": "gemini_free",
        "label": "Gemini (Gratuit - Priorité 2)",
        "provider": "openai",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash-lite",
        "env_key": "GEMINI_API_KEY",
        "api_key": "",
        "enabled": True,
        "is_paid": False,
        "price_in_per_m": 0.0,
        "price_out_per_m": 0.0,
    },
    {
        "id": "openrouter_free",
        "label": "OpenRouter (Gratuit - Priorité 3)",
        "provider": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "model": "qwen/qwen3-32b:free",
        "env_key": "OPENROUTER_API_KEY",
        "api_key": "",
        "enabled": True,
        "is_paid": False,
        "price_in_per_m": 0.0,
        "price_out_per_m": 0.0,
    },
    {
        "id": "qwen_free",
        "label": "Qwen DashScope (Crédits gratuits - Priorité 4)",
        "provider": "openai",
        "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-turbo",
        "env_key": "DASHSCOPE_API_KEY",
        "api_key": "",
        "enabled": True,
        "is_paid": False,
        "price_in_per_m": 0.0,
        "price_out_per_m": 0.0,
    },
    {
        "id": "paid_fallback",
        "label": "Secours payant plafonné (DeepSeek / Qwen / Haiku / GPT-mini)",
        "provider": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "env_key": "PAID_LLM_API_KEY",
        "api_key": "",
        "enabled": False,
        "is_paid": True,
        "price_in_per_m": 0.27,
        "price_out_per_m": 1.10,
    },
    {
        "id": "ollama_local",
        "label": "Ollama Local (Secours hors-ligne 0 €)",
        "provider": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "model": "qwen2.5:1.5b",
        "env_key": "",
        "api_key": "",
        "enabled": True,
        "is_paid": False,
        "price_in_per_m": 0.0,
        "price_out_per_m": 0.0,
    },
]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def open_llm(request, timeout):
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
    try:
        name.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


class CascadeRouter:
    """Manages multi-tier LLM routing with cooldown on 429 and paid budget cap."""

    def __init__(self, state_path: Path, config_path: Path | None = None) -> None:
        self.state_path = state_path
        self.config_path = config_path or state_path.with_name("llm_router_config.json")
        self.cooldowns: dict[str, float] = {}
        self.config = self._load_config()
        self.usage = self._load_usage()

    def _load_config(self) -> dict[str, Any]:
        cfg = {
            "budget_cap_usd": 3.0,
            "tiers": json.loads(json.dumps(DEFAULT_TIERS)),
        }
        if self.config_path.exists():
            try:
                saved = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    if "budget_cap_usd" in saved:
                        cfg["budget_cap_usd"] = float(saved["budget_cap_usd"])
                    if isinstance(saved.get("tiers"), list) and saved["tiers"]:
                        cfg["tiers"] = saved["tiers"]
                if not isinstance(saved, dict):
                    raise ValueError("Configuration invalide")
            except (OSError, TypeError, ValueError) as exc:
                raise RuntimeError("Configuration LLM illisible, vérifier llm_router_config.json") from exc
        return cfg

    def save_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        updated = dict(self.config)
        if "budget_cap_usd" in updates:
            updated["budget_cap_usd"] = max(0.0, float(updates["budget_cap_usd"]))
        if isinstance(updates.get("tiers"), list):
            updated["tiers"] = updates["tiers"]
        write_json(self.config_path, updated)
        self.config = updated
        return updated

    def _load_usage(self) -> dict[str, Any]:
        base = {
            "total_in_tokens": 0,
            "total_out_tokens": 0,
            "total_cost_usd": 0.0,
            "by_tier": {},
        }
        if self.state_path.exists():
            try:
                saved = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    base.update(saved)
                if not isinstance(saved, dict) or "total_cost_usd" not in saved:
                    raise ValueError("État de consommation incomplet")
            except (OSError, ValueError) as exc:
                raise RuntimeError("Historique des coûts illisible, vérifier llm_usage.json") from exc
        return base

    def _save_usage(self) -> None:
        write_json(self.state_path, self.usage)

    def _resolve_key(self, tier: dict[str, Any]) -> str:
        k = (tier.get("api_key") or "").strip()
        if k:
            return k
        env_name = (tier.get("env_key") or "").strip()
        return os.environ.get(env_name, "").strip() if env_name else ""

    def eligible_tiers(self) -> list[dict[str, Any]]:
        now = time.time()
        cap = float(self.config.get("budget_cap_usd", 3.0))
        spent = float(self.usage.get("total_cost_usd", 0.0))
        out = []
        for t in self.config.get("tiers", []):
            if not t.get("enabled", True):
                continue
            tid = t["id"]
            if self.cooldowns.get(tid, 0.0) > now:
                continue
            if t.get("is_paid") and spent >= cap:
                continue
            prov = t.get("provider", "openai").lower()
            key = self._resolve_key(t)
            if prov != "ollama" and not key:
                continue
            out.append({**t, "_resolved_key": key})
        return out

    def record_usage(self, tier: dict[str, Any], in_tok: int, out_tok: int) -> float:
        p_in = float(tier.get("price_in_per_m", 0.0))
        p_out = float(tier.get("price_out_per_m", 0.0))
        cost = (in_tok * p_in + out_tok * p_out) / 1_000_000.0
        self.usage["total_in_tokens"] += in_tok
        self.usage["total_out_tokens"] += out_tok
        self.usage["total_cost_usd"] = round(self.usage["total_cost_usd"] + cost, 6)
        tid = tier["id"]
        bt = self.usage["by_tier"].setdefault(tid, {"calls": 0, "in_tokens": 0, "out_tokens": 0, "cost_usd": 0.0})
        bt["calls"] += 1
        bt["in_tokens"] += in_tok
        bt["out_tokens"] += out_tok
        bt["cost_usd"] = round(bt["cost_usd"] + cost, 6)
        self._save_usage()
        return cost

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        max_tokens: int = 450,
    ) -> dict[str, Any]:
        """Run non-streaming completion across cascade tiers."""
        tiers = self.eligible_tiers()
        errors: list[str] = []
        for tier in tiers:
            tid = tier["id"]
            prov = tier.get("provider", "openai").lower()
            base_url = tier["base_url"].rstrip("/")
            model = tier["model"]
            key = tier.get("_resolved_key", "")
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"

            t0 = time.perf_counter()
            try:
                if prov == "ollama":
                    payload = {
                        "model": model,
                        "messages": messages,
                        "stream": False,
                        "options": {
                            "temperature": temperature,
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
                    with open_llm(req, timeout=180) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    text = ((data.get("message") or {}).get("content") or "").strip()
                    in_tok = int(data.get("prompt_eval_count") or 0)
                    out_tok = int(data.get("eval_count") or 0)
                else:
                    endpoint = f"{base_url}/chat/completions" if base_url.endswith("/v1") else f"{base_url}/v1/chat/completions"
                    payload = {
                        "model": model,
                        "messages": messages,
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "stream": False,
                    }
                    req = urllib.request.Request(
                        endpoint,
                        data=json.dumps(payload).encode("utf-8"),
                        headers=headers,
                        method="POST",
                    )
                    with open_llm(req, timeout=60) as resp:
                        data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    choices = data.get("choices") or []
                    text = ((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
                    u = data.get("usage") or {}
                    in_tok = int(u.get("prompt_tokens") or 0)
                    out_tok = int(u.get("completion_tokens") or 0)

                if not text:
                    raise RuntimeError("Réponse vide")
                cost = self.record_usage(tier, in_tok, out_tok)
                return {
                    "ok": True,
                    "tier_id": tid,
                    "tier_label": tier.get("label", tid),
                    "model": model,
                    "text": text,
                    "in_tokens": in_tok,
                    "out_tokens": out_tok,
                    "cost_usd": cost,
                    "elapsed_s": round(time.perf_counter() - t0, 2),
                }
            except urllib.error.HTTPError as e:
                if e.code in (429, 402, 503):
                    # Quota exhausted / rate limited -> 15 min cooldown
                    self.cooldowns[tid] = time.time() + 900
                errors.append(f"{tid}: HTTP {e.code}")
            except Exception as e:
                errors.append(f"{tid}: {e}")

        return {"ok": False, "errors": errors}
