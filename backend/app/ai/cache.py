"""Answer cache for model calls: one JSON file per request, named by the SHA-256 of the whole request.

Why: a replay of a recorded run costs nothing and gives the same answer, so a judge can re-run the demo and the
benchmark with no key. The key covers the provider, the model, the system prompt, every message and the tool or
schema payload (all of it is in the request body); it never covers headers, so a key can never reach the cache.
Only answers that the provider accepted (HTTP success) are stored, and the caller removes an entry whose content
later fails validation, so a bad answer is not replayed forever.
"""
import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from app.config import DATA_DIR, get_settings

FORMAT = 1


def cache_dir() -> Path:
    custom = (get_settings().llm_cache_dir or "").strip()
    return Path(custom) if custom else DATA_DIR / "llm_cache"


def _clean(obj: Any) -> Any:
    """Same request on any machine: CRLF and CR become LF in every string."""
    if isinstance(obj, str):
        return obj.replace("\r\n", "\n").replace("\r", "\n")
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    return obj


def cache_key(provider: str, model: str, body: dict) -> str:
    payload = json.dumps({"v": FORMAT, "provider": provider, "model": model, "request": _clean(body)},
                         sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _path(key: str) -> Path:
    return cache_dir() / f"{key}.json"


def load(key: str) -> dict | None:
    """The stored provider response, or None (missing, unreadable or not the expected shape)."""
    try:
        entry = json.loads(_path(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(entry, dict) or entry.get("key") != key or not isinstance(entry.get("response"), dict):
        return None
    return entry["response"]


def store(key: str, provider: str, model: str, response: dict) -> None:
    """Write atomically; a failure to write is never an error for the caller (the answer is still used)."""
    try:
        d = cache_dir()
        d.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"key": key, "format": FORMAT, "provider": provider, "model": model, "response": response},
                      f, ensure_ascii=False)
        os.replace(tmp, _path(key))
    except (OSError, TypeError, ValueError):
        pass


def evict(key: str) -> None:
    try:
        _path(key).unlink()
    except OSError:
        pass
