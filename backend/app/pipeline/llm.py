"""Small gateway in front of free tier multimodal APIs.

- One interface, several providers (Gemini, Groq, OpenRouter), tried in order.
- Per provider rate limiting (requests per minute) and a daily cap.
- Responses cached on disk by a hash of model + prompt + image bytes, so a
  rerun of a job never pays twice. The same cache doubles as recorded fixtures
  for tests (LLM_MODE=replay).
- A 429 raises RateLimited with the provider's Retry-After so the job runner
  can park the step instead of sleeping inside a worker.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx

log = logging.getLogger(__name__)


class RateLimited(Exception):
    def __init__(self, provider: str, retry_after: float):
        super().__init__(f"{provider} rate limited, retry after {retry_after:.0f}s")
        self.provider = provider
        self.retry_after = retry_after


class ProviderError(Exception):
    pass


@dataclass
class Provider:
    name: str
    model: str
    api_key: str
    rpm: int
    daily: int

    def call(self, prompt: str, image_png: bytes) -> str:
        raise NotImplementedError


class GeminiProvider(Provider):
    def call(self, prompt: str, image_png: bytes) -> str:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = {
            "contents": [{"parts": [
                {"text": prompt},
                {"inline_data": {"mime_type": "image/png", "data": base64.b64encode(image_png).decode()}},
            ]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json"},
        }
        r = httpx.post(url, params={"key": self.api_key}, json=body, timeout=60)
        _raise_for(self.name, r)
        data = r.json()
        return data["candidates"][0]["content"]["parts"][0]["text"]


class OpenAICompatProvider(Provider):
    base_url: str = ""

    def call(self, prompt: str, image_png: bytes) -> str:
        b64 = base64.b64encode(image_png).decode()
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
            ]}],
        }
        r = httpx.post(f"{self.base_url}/chat/completions", json=body, timeout=60,
                       headers={"Authorization": f"Bearer {self.api_key}"})
        _raise_for(self.name, r)
        return r.json()["choices"][0]["message"]["content"]


class GroqProvider(OpenAICompatProvider):
    base_url = "https://api.groq.com/openai/v1"


class OpenRouterProvider(OpenAICompatProvider):
    base_url = "https://openrouter.ai/api/v1"


def _raise_for(name: str, r: httpx.Response):
    if r.status_code == 429:
        ra = r.headers.get("retry-after")
        raise RateLimited(name, float(ra) if ra and ra.replace(".", "").isdigit() else 30.0)
    if r.status_code >= 500:
        raise ProviderError(f"{name} {r.status_code}")
    if r.status_code >= 400:
        raise ProviderError(f"{name} {r.status_code}: {r.text[:200]}")


class _Bucket:
    """Requests per minute limiter shared by threads in one process."""

    def __init__(self, rpm: int):
        self.rpm = max(rpm, 1)
        self.calls: list[float] = []
        self.lock = threading.Lock()

    def wait_time(self) -> float:
        with self.lock:
            now = time.time()
            self.calls = [t for t in self.calls if now - t < 60]
            if len(self.calls) < self.rpm:
                self.calls.append(now)
                return 0.0
            return 60 - (now - self.calls[0])


def providers_from_env() -> list[Provider]:
    out: list[Provider] = []
    order = os.getenv("LLM_PROVIDERS", "gemini,groq,openrouter").split(",")
    for name in order:
        name = name.strip()
        if name == "gemini" and os.getenv("GEMINI_API_KEY"):
            out.append(GeminiProvider("gemini", os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
                                      os.environ["GEMINI_API_KEY"], int(os.getenv("GEMINI_RPM", "10")),
                                      int(os.getenv("GEMINI_DAILY", "250"))))
        elif name == "groq" and os.getenv("GROQ_API_KEY"):
            out.append(GroqProvider("groq", os.getenv("GROQ_MODEL", "meta-llama/llama-4-scout-17b-16e-instruct"),
                                    os.environ["GROQ_API_KEY"], int(os.getenv("GROQ_RPM", "30")),
                                    int(os.getenv("GROQ_DAILY", "1000"))))
        elif name == "openrouter" and os.getenv("OPENROUTER_API_KEY"):
            out.append(OpenRouterProvider("openrouter",
                                          os.getenv("OPENROUTER_MODEL", "qwen/qwen2.5-vl-72b-instruct:free"),
                                          os.environ["OPENROUTER_API_KEY"], int(os.getenv("OPENROUTER_RPM", "20")),
                                          int(os.getenv("OPENROUTER_DAILY", "50"))))
    return out


class Gateway:
    def __init__(self, providers: list[Provider] | None = None, cache_dir: str | None = None,
                 mode: str | None = None):
        self.providers = providers if providers is not None else providers_from_env()
        self.cache_dir = Path(cache_dir or os.getenv("LLM_CACHE_DIR", "data/llm_cache"))
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.mode = mode or os.getenv("LLM_MODE", "live")  # live | replay | off
        self.buckets = {p.name: _Bucket(p.rpm) for p in self.providers}
        self.failures: dict[str, int] = {}
        self.daily: dict[str, tuple[date, int]] = {}

    @property
    def enabled(self) -> bool:
        if self.mode == "off":
            return False
        return self.mode == "replay" or bool(self.providers)

    def _key(self, prompt: str, image_png: bytes) -> str:
        h = hashlib.sha256()
        h.update(prompt.encode())
        h.update(image_png)
        return h.hexdigest()[:32]

    def ask_json(self, prompt: str, image_png: bytes) -> tuple[dict | None, dict]:
        """Returns (parsed json or None, call record for traceability)."""
        key = self._key(prompt, image_png)
        cache_file = self.cache_dir / f"{key}.json"
        record = {"prompt_hash": key, "provider": None, "model": None, "status": "skipped",
                  "cached": False, "latency_ms": 0, "response": None}
        if cache_file.exists():
            cached = json.loads(cache_file.read_text())
            record.update(cached.get("record", {}), cached=True, status="ok", response=cached["text"])
            return _parse(cached["text"]), record
        if self.mode != "live" or not self.providers:
            return None, record

        last_err = None
        soonest_retry = None
        for p in self.providers:
            if self.failures.get(p.name, 0) >= 3:
                continue  # circuit open for this provider in this process
            day, used = self.daily.get(p.name, (date.today(), 0))
            if day == date.today() and used >= p.daily:
                continue
            wait = self.buckets[p.name].wait_time()
            if wait > 0:
                soonest_retry = min(soonest_retry or wait, wait)
                continue
            t0 = time.time()
            try:
                text = p.call(prompt, image_png)
            except RateLimited as e:
                soonest_retry = min(soonest_retry or e.retry_after, e.retry_after)
                continue
            except (ProviderError, httpx.HTTPError, KeyError, IndexError) as e:
                self.failures[p.name] = self.failures.get(p.name, 0) + 1
                last_err = e
                log.warning("llm provider %s failed: %s", p.name, e)
                continue
            self.failures[p.name] = 0
            self.daily[p.name] = (date.today(), (used if day == date.today() else 0) + 1)
            record.update(provider=p.name, model=p.model, status="ok",
                          latency_ms=int((time.time() - t0) * 1000), response=text)
            cache_file.write_text(json.dumps({"text": text, "record": {"provider": p.name, "model": p.model}}))
            return _parse(text), record

        if soonest_retry is not None:
            raise RateLimited("all", soonest_retry)
        record["status"] = "error"
        record["response"] = str(last_err) if last_err else None
        return None, record


def _parse(text: str | None) -> dict | None:
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group())
    except json.JSONDecodeError:
        return None


TITLE_BLOCK_PROMPT = """You are reading a cropped title block from an engineering drawing.
Return only JSON with these keys (use null when a value is not visible):
{"title": str, "part_number": str, "revision": str, "material": str, "scale": str,
 "units": str, "drawn_by": str, "date": str}
Copy values exactly as printed. Do not guess."""

BOM_PROMPT = """You are reading a cropped parts list (bill of materials) from an engineering drawing.
Return only JSON: {"rows": [{"item": str, "part_number": str, "description": str,
"qty": int, "material": str}]}. One entry per table row, header excluded.
Copy values exactly as printed. Use null for empty cells. Do not guess."""
