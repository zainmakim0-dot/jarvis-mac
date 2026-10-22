"""Model gateway. Everything that talks to a language or embedding model goes through here.

Roles (settings.models): fast, smart, agent, embed. Ids are "<provider>:<model>".
On-device (ollama) is the default; cloud providers are refused unless settings.allow_cloud.

    chat(messages, role="fast", system=None, json=False) -> str
    chat_json(messages, role="fast", system=None) -> dict | list   (parses, retries once)
    embed(texts) -> np.ndarray [n, d] float32, L2-normalised
    available(role) -> (ok, detail)

Tests swap the backends with `override(chat=fn, embed=fn)`.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re

import httpx
import numpy as np

from . import config

OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
if not OLLAMA_URL.startswith("http"):
    OLLAMA_URL = "http://" + OLLAMA_URL

CLOUD = {
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
    # OmniRoute: a gateway on this Mac (github.com/diegosouzapw/OmniRoute) that forwards to the cloud providers
    # connected in its dashboard. Local address, but the text leaves the Mac, so it counts as cloud.
    "omniroute": (os.environ.get("OMNIROUTE_URL", "http://127.0.0.1:20128/v1").rstrip("/"), "OMNIROUTE_API_KEY"),
}
KEY_OPTIONAL = {"omniroute"}
HASH_DIM = 384
CHAT_NUM_CTX = 16384     # one context size everywhere, so a loaded model is reused rather than reloaded


class ModelUnavailable(RuntimeError):
    """The configured model can't be reached. Callers should degrade gracefully."""


_overrides: dict = {}


@contextlib.contextmanager
def override(chat=None, embed=None):
    """Replace the chat and/or embed backends (tests, demos). chat(messages, role, system, json) -> str."""
    saved = dict(_overrides)
    if chat is not None:
        _overrides["chat"] = chat
    if embed is not None:
        _overrides["embed"] = embed
    try:
        yield
    finally:
        _overrides.clear()
        _overrides.update(saved)


def model_id(role: str) -> str:
    return config.load_settings()["models"][role]


def _split(mid: str) -> tuple[str, str]:
    provider, _, name = mid.partition(":")
    if not name:
        return "ollama", provider
    return provider, name


def _check_cloud(provider: str) -> None:
    if provider != "ollama" and not config.load_settings().get("allow_cloud"):
        raise ModelUnavailable(f"{provider} is a cloud model and cloud use is off (settings.allow_cloud=false)")


def is_cloud(role: str) -> bool:
    return _split(model_id(role))[0] != "ollama"


# ---------------------------------------------------------------- chat

def chat(messages: list[dict], role: str = "fast", system: str | None = None, json: bool = False,
         temperature: float = 0.2, timeout: float = 300) -> str:
    """messages: [{"role": "user"|"assistant", "content": str}]. Returns the reply text.
    If the role points at a gateway (OmniRoute) that can't answer right now — not running, no provider
    connected, quota gone — the on-device default model for the role answers instead."""
    if "chat" in _overrides:
        return _overrides["chat"](messages, role=role, system=system, json=json)
    mid = model_id(role)
    provider, _ = _split(mid)
    if provider in KEY_OPTIONAL:
        try:
            return _chat(mid, messages, system, json, temperature, min(timeout, 45))
        except ModelUnavailable as e:
            local = config.DEFAULTS["models"].get(role, "")
            if not local.startswith("ollama:"):
                raise
            global last_fallback
            last_fallback = {"role": role, "from": mid, "to": local, "reason": str(e)[:200]}
            return _chat(local, messages, system, json, temperature, timeout)
    return _chat(mid, messages, system, json, temperature, timeout)


last_fallback: dict | None = None


def _chat(mid: str, messages: list[dict], system: str | None, json: bool, temperature: float, timeout: float) -> str:
    provider, name = _split(mid)
    _check_cloud(provider)
    msgs = ([{"role": "system", "content": system}] if system else []) + list(messages)
    try:
        if provider == "ollama":
            body = {"model": name, "messages": msgs, "stream": False,
                    "options": {"temperature": temperature, "num_ctx": CHAT_NUM_CTX}, "keep_alive": "10m"}
            if json:
                body["format"] = "json"
            r = httpx.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=timeout)
            if r.status_code == 404:
                raise ModelUnavailable(f"ollama model {name!r} not pulled (run: ollama pull {name})")
            r.raise_for_status()
            return r.json()["message"]["content"]
        if provider in CLOUD:
            config.load_env()
            base, key_name = CLOUD[provider]
            key = os.environ.get(key_name)
            if not key and provider not in KEY_OPTIONAL:
                raise ModelUnavailable(f"{key_name} not set")
            body = {"model": name, "messages": msgs, "temperature": temperature}
            if json and provider not in KEY_OPTIONAL:      # not every upstream behind a gateway supports it
                body["response_format"] = {"type": "json_object"}
            r = httpx.post(f"{base}/chat/completions", json=body, timeout=timeout,
                           headers={"Authorization": f"Bearer {key}"} if key else {})
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"] or ""
        if provider == "anthropic":
            config.load_env()
            key = os.environ.get("ANTHROPIC_API_KEY")
            if not key:
                raise ModelUnavailable("ANTHROPIC_API_KEY not set")
            body = {"model": name, "max_tokens": 4096, "messages": list(messages), "temperature": temperature}
            if system or json:
                body["system"] = (system or "") + ("\nRespond with a single JSON value only." if json else "")
            r = httpx.post("https://api.anthropic.com/v1/messages", json=body, timeout=timeout,
                           headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
            r.raise_for_status()
            return "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text")
    except httpx.ConnectError as e:
        raise ModelUnavailable(f"can't reach {provider}: {e}") from e
    except httpx.HTTPStatusError as e:
        raise ModelUnavailable(f"{provider} error {e.response.status_code}: {e.response.text[:200]}") from e
    except httpx.TimeoutException as e:
        raise ModelUnavailable(f"{provider} timed out") from e
    raise ModelUnavailable(f"unknown provider {provider!r}")


def parse_json(text: str):
    """Lenient JSON parse: strips code fences and trailing prose."""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", t, re.S)
        if m:
            return json.loads(m.group(1))
        raise


def chat_json(messages: list[dict], role: str = "fast", system: str | None = None):
    text = chat(messages, role=role, system=system, json=True)
    try:
        return parse_json(text)
    except (json.JSONDecodeError, ValueError):
        text = chat(messages + [{"role": "assistant", "content": text},
                                {"role": "user", "content": "That was not valid JSON. Reply with valid JSON only."}],
                    role=role, system=system, json=True)
        return parse_json(text)


# ---------------------------------------------------------------- embeddings

def _hash_embed(texts: list[str]) -> np.ndarray:
    """Deterministic bag-of-words fallback so search still works with no embedding model."""
    out = np.zeros((len(texts), HASH_DIM), dtype=np.float32)
    for i, t in enumerate(texts):
        for tok in re.findall(r"[a-z0-9]{2,}", t.lower()):
            h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=4).digest(), "little")
            out[i, h % HASH_DIM] += 1.0 if (h >> 31) & 1 else -1.0
    return _normalise(out)


def _normalise(a: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(a, axis=1, keepdims=True)
    n[n == 0] = 1
    return (a / n).astype(np.float32)


def embed_model_name() -> str:
    """The id stored alongside chunks. Changes when the embed model (or fallback) changes."""
    if "embed" in _overrides:
        return "override"
    return model_id("embed") if embed_available() else "hash-384"


_embed_ok: dict[str, bool] = {}


def embed_available() -> bool:
    mid = model_id("embed")
    if mid not in _embed_ok:
        provider, name = _split(mid)
        ok = False
        if provider == "ollama":
            try:
                r = httpx.post(f"{OLLAMA_URL}/api/embed", json={"model": name, "input": ["ok"]}, timeout=30)
                ok = r.status_code == 200
            except httpx.HTTPError:
                ok = False
        _embed_ok[mid] = ok
    return _embed_ok[mid]


def embed(texts: list[str], batch: int = 32) -> np.ndarray:
    if not texts:
        return np.zeros((0, HASH_DIM), dtype=np.float32)
    if "embed" in _overrides:
        return _normalise(np.asarray(_overrides["embed"](texts), dtype=np.float32))
    if not embed_available():
        return _hash_embed(texts)
    _, name = _split(model_id("embed"))
    vecs = []
    for i in range(0, len(texts), batch):
        part = [t[:8000] for t in texts[i:i + batch]]
        r = httpx.post(f"{OLLAMA_URL}/api/embed", json={"model": name, "input": part}, timeout=300)
        r.raise_for_status()
        vecs.extend(r.json()["embeddings"])
    return _normalise(np.asarray(vecs, dtype=np.float32))


# ---------------------------------------------------------------- status

def available(role: str) -> tuple[bool, str]:
    if role == "embed":
        return (True, model_id("embed")) if embed_available() else (True, "hash-384 fallback (no embedding model)")
    if "chat" in _overrides:
        return True, "override"
    provider, name = _split(model_id(role))
    if provider != "ollama":
        if not config.load_settings().get("allow_cloud"):
            return False, f"{provider} is cloud; enable allow_cloud to use it"
        config.load_env()
        if provider in KEY_OPTIONAL:
            base, key_name = CLOUD[provider]
            k = os.environ.get(key_name)
            try:
                r = httpx.get(f"{base}/models", timeout=3, headers={"Authorization": f"Bearer {k}"} if k else {})
            except httpx.HTTPError:
                return False, "OmniRoute isn't running (start it with `omniroute`, it listens on 127.0.0.1:20128)"
            if r.status_code in (401, 403):
                return False, "OmniRoute wants an API key (set OMNIROUTE_API_KEY in Jarvis's .env)"
            return (r.status_code == 200, f"{provider}:{name}" if r.status_code == 200 else f"OmniRoute error {r.status_code}")
        key = CLOUD.get(provider, (None, "ANTHROPIC_API_KEY"))[1]
        return (bool(os.environ.get(key)), f"{provider}:{name}" if os.environ.get(key) else f"{key} not set")
    try:
        tags = httpx.get(f"{OLLAMA_URL}/api/tags", timeout=5).json().get("models", [])
    except httpx.HTTPError:
        return False, "Ollama isn't running (open the Ollama app or run `ollama serve`)"
    names = {m["name"] for m in tags} | {m["name"].removesuffix(":latest") for m in tags}
    if name in names:
        return True, f"ollama:{name}"
    return False, f"model {name} not pulled (run: ollama pull {name})"
