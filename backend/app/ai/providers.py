"""LLM provider abstraction.

Every provider exposes `complete_json(system, prompt) -> dict`, so the rest of
Amber never cares which company's model answers. Each adapter talks to the
provider's public HTTPS API with httpx.

Security:
* API keys are read ONLY from server-side environment variables (backend/.env).
* Keys are never logged, stored in the database or sent to the browser.

Reliability: if no key is configured, or a call fails, callers fall back to the
deterministic demo logic - and record that they did.
"""
import functools
import json
import threading
import time
from collections import Counter
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import httpx
from sqlalchemy.orm import Session

from app.ai import cache as answer_cache
from app.ai import pricing
from app.config import get_settings

log = logging.getLogger("amber.ai")
TIMEOUT = httpx.Timeout(45.0, connect=10.0)
RETRIES, RETRY_WAIT = 2, 2.0  # retry "busy" answers twice, waiting 2 s then 4 s


class ProviderError(RuntimeError):
    """The model call failed - message is safe to show (never contains the key)."""


class NoRecordedAnswer(ProviderError):
    """Replay-only mode (LLM_REPLAY_ONLY=true) and this exact request has no recorded answer."""


class SpendCapReached(ProviderError):
    """LLM_SPEND_CAP_USD is reached (or cannot be checked), so no further model call is made."""


# ---------------------------------------------------------------- usage meter (cost and time are MEASURED)
def usage_from(name: str, data: dict) -> tuple[int, int]:
    """(input tokens, output tokens) from one response, in each company's own format. Missing -> (0, 0)."""
    try:
        if name == "gemini":
            u = data.get("usageMetadata") or {}
            return int(u.get("promptTokenCount") or 0), int((u.get("candidatesTokenCount") or 0)
                                                           + (u.get("thoughtsTokenCount") or 0))  # thinking is billed
        u = data.get("usage") or {}
        if name == "openai":
            return int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
        if name == "anthropic":
            return int(u.get("input_tokens") or 0), int(u.get("output_tokens") or 0)
    except (AttributeError, TypeError, ValueError):
        pass
    return 0, 0


class UsageMeter:
    """Counts every real model call: calls, tokens in/out, seconds waiting, per model. Thread-safe.
    The benchmark reads it before and after each job; nothing here ever sees or stores a key."""

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()
        self.calls = self.tokens_in = self.tokens_out = 0
        self.seconds = 0.0
        self.models: Counter = Counter()  # calls per model that really answered
        self.cost_usd = 0.0  # money spent on calls whose model has a price on file
        self.cost_unknown_calls = 0  # real calls with no price on file: their cost is UNKNOWN, not zero
        self.cache_hits = self.cache_misses = 0  # answers replayed from the cache / requests that needed the network
        self.refused = 0  # calls not made: spend cap reached or no recorded answer in replay-only mode
        self._tl = threading.local()  # per-thread scope (see `scope`): what ONE caller's own calls cost

    def record(self, name: str, model: str, data: dict, seconds: float = 0.0) -> None:
        tin, tout = usage_from(name, data)
        with self._lock:
            self.calls += 1
            self.tokens_in += tin
            self.tokens_out += tout
            self.seconds += seconds
            # the model that REALLY answered (an alias like "...-latest" resolves to a dated version)
            served = data.get("modelVersion") or data.get("model") if isinstance(data, dict) else None
            self.models[f"{name}:{served or model}"] += 1
            cost = pricing.cost_usd(name, str(served or model), tin, tout)
            if cost is None:
                self.cost_unknown_calls += 1
            else:
                self.cost_usd += cost
        sc = getattr(self._tl, "scope", None)
        if sc is not None:
            sc["calls"] += 1
            sc["tokens_in"] += tin
            sc["tokens_out"] += tout
            if cost is None:
                sc["cost_unknown_calls"] += 1
            else:
                sc["cost_usd"] += cost

    def note_cache(self, hit: bool) -> None:
        with self._lock:
            if hit:
                self.cache_hits += 1
            else:
                self.cache_misses += 1
        sc = getattr(self._tl, "scope", None)
        if sc is not None:
            sc["cache_hits" if hit else "cache_misses"] += 1

    def scope(self):
        """`with meter.scope() as s:` counts only the calls made by THIS thread inside the block (other threads'
        calls, which the process-wide totals include, are not in it)."""
        import contextlib

        @contextlib.contextmanager
        def _scope():
            s = {"calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "cost_unknown_calls": 0,
                 "cache_hits": 0, "cache_misses": 0}
            prev = getattr(self._tl, "scope", None)
            self._tl.scope = s
            try:
                yield s
            finally:
                self._tl.scope = prev
        return _scope()

    def note_refused(self) -> None:
        with self._lock:
            self.refused += 1

    def reset_spend(self) -> None:
        """Start a new run: the spend cap counts from here. Totals of calls and tokens are kept."""
        with self._lock:
            self.cost_usd = 0.0
            self.cost_unknown_calls = 0

    def spent(self) -> float:
        with self._lock:
            return self.cost_usd

    def snapshot(self) -> dict:
        with self._lock:
            return {"calls": self.calls, "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
                    "seconds": round(self.seconds, 3), "models": dict(self.models),
                    "cost_usd": round(self.cost_usd, 6), "cost_unknown_calls": self.cost_unknown_calls,
                    "cache_hits": self.cache_hits, "cache_misses": self.cache_misses, "refused": self.refused}


meter = UsageMeter()


@dataclass(frozen=True)
class ToolCall:
    """The model asks Amber to run tool `name` with `args`.
    `meta` carries provider data that must be sent back unchanged next turn (Gemini's thought signature)."""
    name: str
    args: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict, compare=False)


# ---------------------------------------------------------------- tool calling: one neutral format
# Amber keeps the conversation in ONE provider-neutral shape:
#   {"role": "user", "content": "..."}
#   {"role": "assistant", "tool_call": {"id", "name", "args", "meta"}}
#   {"role": "tool", "id", "name", "content": "..."}        <- a tool's result (always text/JSON)
# and tools as {"name", "description", "parameters": <JSON schema>}.
# Each adapter below translates that shape into its company's format and back.
# The translators are pure functions so tests can check them with saved samples (no network).

def openai_tools_body(model: str, system: str, messages: list[dict], tools: list[dict]) -> dict:
    msgs: list[dict] = [{"role": "system", "content": system}]
    for m in messages:
        if m["role"] == "user":
            msgs.append({"role": "user", "content": m["content"]})
        elif m["role"] == "assistant":
            tc = m["tool_call"]
            msgs.append({"role": "assistant", "content": None, "tool_calls": [{
                "id": tc["id"], "type": "function",
                "function": {"name": tc["name"], "arguments": json.dumps(tc["args"])}}]})
        elif m["role"] == "tool":
            msgs.append({"role": "tool", "tool_call_id": m["id"], "content": m["content"]})
    return {"model": model, "messages": msgs, "tool_choice": "auto", "parallel_tool_calls": False,
            "tools": [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["parameters"]}} for t in tools]}


def openai_parse_tools(data: dict) -> "ToolCall | str":
    try:
        msg = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as e:
        raise ProviderError("openai returned no answer") from e
    calls = msg.get("tool_calls") or []
    if calls:
        fn = calls[0].get("function") or {}
        return ToolCall(fn.get("name", ""), _args(fn.get("arguments")))
    return msg.get("content") or ""


def anthropic_tools_body(model: str, system: str, messages: list[dict], tools: list[dict]) -> dict:
    msgs: list[dict] = []
    for m in messages:
        if m["role"] == "user":
            msgs.append({"role": "user", "content": m["content"]})
        elif m["role"] == "assistant":
            tc = m["tool_call"]
            msgs.append({"role": "assistant", "content": [
                {"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["args"]}]})
        elif m["role"] == "tool":
            msgs.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": m["id"], "content": m["content"]}]})
    return {"model": model, "max_tokens": 2000, "system": system, "messages": msgs,
            "tool_choice": {"type": "auto", "disable_parallel_tool_use": True},
            "tools": [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                      for t in tools]}


def anthropic_parse_tools(data: dict) -> "ToolCall | str":
    blocks = data.get("content") or []
    for b in blocks:
        if b.get("type") == "tool_use":
            return ToolCall(b.get("name", ""), b.get("input") if isinstance(b.get("input"), dict) else {})
    return "".join(b.get("text", "") for b in blocks if b.get("type") == "text")


def gemini_tools_body(system: str, messages: list[dict], tools: list[dict]) -> dict:
    contents: list[dict] = []
    for m in messages:
        if m["role"] == "user":
            contents.append({"role": "user", "parts": [{"text": m["content"]}]})
        elif m["role"] == "assistant":
            tc = m["tool_call"]
            part: dict = {"functionCall": {"name": tc["name"], "args": tc["args"]}}
            if (tc.get("meta") or {}).get("thought_signature"):  # newer Gemini models require it back
                part["thoughtSignature"] = tc["meta"]["thought_signature"]
            contents.append({"role": "model", "parts": [part]})
        elif m["role"] == "tool":
            contents.append({"role": "user", "parts": [
                {"functionResponse": {"name": m["name"], "response": {"result": m["content"]}}}]})
    return {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
            # Gemini rejects an object schema with no properties, so no-argument tools omit "parameters"
            "tools": [{"functionDeclarations": [
                {"name": t["name"], "description": t["description"],
                 **({"parameters": t["parameters"]} if t["parameters"].get("properties") else {})}
                for t in tools]}],
            "toolConfig": {"functionCallingConfig": {"mode": "AUTO"}}}


def gemini_parse_tools(data: dict) -> "ToolCall | str":
    try:
        parts = data["candidates"][0]["content"].get("parts") or []
    except (KeyError, IndexError, TypeError) as e:
        raise ProviderError("gemini returned no answer (the request may have been blocked)") from e
    for p in parts:
        if "functionCall" in p:
            fc = p["functionCall"]
            meta = {"thought_signature": p["thoughtSignature"]} if p.get("thoughtSignature") else {}
            return ToolCall(fc.get("name", ""), fc.get("args") or {}, meta)
    return "".join(p.get("text", "") for p in parts if not p.get("thought"))


def _args(raw: object) -> dict:
    """OpenAI sends arguments as a JSON string. Bad JSON becomes {} - the tool then reports what is missing."""
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


_last = threading.local()  # the cache key of the request this thread last sent (to drop it if the answer is bad)


def _evict_bad_answers(fn):
    """If a call ends in a ProviderError (unparseable or blocked answer), forget the cached answer it used, so the
    same bad answer is not replayed and a retry can ask again."""
    @functools.wraps(fn)
    def wrapper(self, *a, **kw):
        _last.key = None
        try:
            return fn(self, *a, **kw)
        except ProviderError:
            key = getattr(_last, "key", None)
            if key:
                answer_cache.evict(key)
            raise
    return wrapper


class LLMProvider(ABC):
    name: str = "base"
    is_deterministic: bool = False

    def __init_subclass__(cls, **kw) -> None:
        super().__init_subclass__(**kw)
        if "complete_with_tools" in cls.__dict__:
            cls.complete_with_tools = _evict_bad_answers(cls.__dict__["complete_with_tools"])
        if "complete_json" in cls.__dict__:
            cls.complete_json = _evict_bad_answers(cls.__dict__["complete_json"])

    def __init__(self, model: str = "") -> None:
        self.model = model

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}" if self.model else self.name

    @abstractmethod
    def _complete(self, system: str, prompt: str) -> str:
        """Return the model's raw text answer."""

    @_evict_bad_answers
    def complete_json(self, system: str, prompt: str) -> dict:
        text = self._complete(system + "\nRespond with a single JSON object only. No markdown.", prompt)
        return parse_json(text)

    def complete_with_tools(self, system: str, messages: list[dict], tools: list[dict]) -> "ToolCall | str":
        """One turn of the agent loop: returns the tool the model wants to call, or its final text."""
        raise ProviderError(f"{self.name} cannot call tools")

    def _post(self, url: str, headers: dict, body: dict) -> dict:
        """Every real request goes through here: answer cache, replay-only mode, spend cap, then the network."""
        settings = get_settings()
        key = answer_cache.cache_key(self.name, self.model, body) if (settings.llm_cache or settings.llm_replay_only) else None
        _last.key = key
        if key:
            hit = answer_cache.load(key)
            if hit is not None:
                meter.note_cache(True)
                return hit
        if settings.llm_replay_only:
            meter.note_refused()
            raise NoRecordedAnswer(f"no recorded answer for this request ({self.name}:{self.model or 'default'}); "
                                   "replay-only mode (LLM_REPLAY_ONLY) never calls the network")
        self._check_spend_cap(body, settings.llm_spend_cap_usd)
        meter.note_cache(False)
        data = self._send(url, headers, body)
        if settings.llm_cache and key and isinstance(data, dict):
            answer_cache.store(key, self.name, self.model, data)
        return data

    def _check_spend_cap(self, body: dict, cap: float) -> None:
        """Refuse BEFORE the call when it could take the run past LLM_SPEND_CAP_USD. An unpriced model cannot be
        capped, so with a cap set it is refused rather than counted as free."""
        if not cap or cap <= 0:
            return
        spent = meter.spent()
        if spent >= cap:
            meter.note_refused()
            raise SpendCapReached(f"spend cap reached (${spent:.4f} of ${cap:.2f}, LLM_SPEND_CAP_USD); no further model calls")
        entry = pricing.price_entry(self.name, self.model)
        if entry is None:
            meter.note_refused()
            raise SpendCapReached(f"{self.name}:{self.model} has no price on file (eval/prices.json), so the spend cap "
                                  f"of ${cap:.2f} cannot be enforced; call refused")
        est_tokens_in = len(json.dumps(body, default=str)) / 3.5  # a cautious count of what this request will cost
        projected = spent + est_tokens_in / 1e6 * float(entry["input"])
        if projected > cap:
            meter.note_refused()
            raise SpendCapReached(f"this request alone (about {int(est_tokens_in)} input tokens) would pass the spend "
                                  f"cap of ${cap:.2f} (spent ${spent:.4f}); call refused")

    def _send(self, url: str, headers: dict, body: dict) -> dict:
        # 429 = "slow down", 503 = "busy right now": both are usually temporary,
        # so wait a moment and try again before giving up (then Amber uses its rules).
        started = time.monotonic()
        for attempt in range(1, RETRIES + 2):
            try:
                r = httpx.post(url, headers=headers, json=body, timeout=TIMEOUT)
            except httpx.HTTPError as e:
                raise ProviderError(f"{self.name}: network error ({type(e).__name__})") from e
            if r.status_code not in (429, 503) or attempt > RETRIES:
                break
            log.info("%s busy (HTTP %s) - retrying in %ss", self.name, r.status_code, RETRY_WAIT * attempt)
            time.sleep(RETRY_WAIT * attempt)
        if r.status_code >= 400:
            # Show the provider's message, never our request headers
            try:
                msg = r.json().get("error", {})
                msg = msg.get("message") if isinstance(msg, dict) else str(msg)
            except ValueError:
                msg = r.text[:200]
            raise ProviderError(f"{self.name} returned HTTP {r.status_code}: {msg}")
        data = r.json()
        meter.record(self.name, self.model, data, time.monotonic() - started)
        return data


def parse_json(text: str) -> dict:
    """Models sometimes wrap JSON in ```fences``` or add a sentence - be forgiving, then strict."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", cleaned, re.S)
        if not m:
            raise ProviderError("The model did not return JSON") from None
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError as e:
            raise ProviderError("The model returned malformed JSON") from e
    if not isinstance(data, dict):
        raise ProviderError("The model returned JSON that is not an object")
    return data


class DemoProvider(LLMProvider):
    """No model call. Signals callers to use their rule-based logic."""

    name = "demo"
    is_deterministic = True

    def _complete(self, system: str, prompt: str) -> str:
        raise ProviderError("Demo mode does not call a language model")


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, model: str, key: str) -> None:
        super().__init__(model)
        self._key = key

    def _complete(self, system: str, prompt: str) -> str:
        data = self._post("https://api.anthropic.com/v1/messages",
                          {"x-api-key": self._key, "anthropic-version": "2023-06-01"},
                          {"model": self.model, "max_tokens": 2000, "system": system,
                           "messages": [{"role": "user", "content": prompt}]})
        return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")

    def complete_with_tools(self, system: str, messages: list[dict], tools: list[dict]) -> "ToolCall | str":
        data = self._post("https://api.anthropic.com/v1/messages",
                          {"x-api-key": self._key, "anthropic-version": "2023-06-01"},
                          anthropic_tools_body(self.model, system, messages, tools))
        return anthropic_parse_tools(data)


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, model: str, key: str) -> None:
        super().__init__(model)
        self._key = key

    def _complete(self, system: str, prompt: str) -> str:
        data = self._post("https://api.openai.com/v1/chat/completions",
                          {"Authorization": f"Bearer {self._key}"},
                          {"model": self.model, "response_format": {"type": "json_object"},
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
        return data["choices"][0]["message"]["content"]

    def complete_with_tools(self, system: str, messages: list[dict], tools: list[dict]) -> "ToolCall | str":
        data = self._post("https://api.openai.com/v1/chat/completions", {"Authorization": f"Bearer {self._key}"},
                          openai_tools_body(self.model, system, messages, tools))
        return openai_parse_tools(data)


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, model: str, key: str) -> None:
        super().__init__(model)
        self._key = key

    def _complete(self, system: str, prompt: str) -> str:
        data = self._post(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                          {"x-goog-api-key": self._key},
                          {"systemInstruction": {"parts": [{"text": system}]},
                           "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                           "generationConfig": {"responseMimeType": "application/json"}})
        try:
            return "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError) as e:
            raise ProviderError("gemini returned no answer (the request may have been blocked)") from e

    def complete_with_tools(self, system: str, messages: list[dict], tools: list[dict]) -> "ToolCall | str":
        data = self._post(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                          {"x-goog-api-key": self._key}, gemini_tools_body(system, messages, tools))
        return gemini_parse_tools(data)


ADAPTERS = {"anthropic": AnthropicProvider, "openai": OpenAIProvider, "gemini": GeminiProvider}


def key_status() -> dict[str, bool]:
    """Which providers have a key configured - booleans only, never the key."""
    s = get_settings()
    return {"gemini": bool(s.gemini_api_key), "openai": bool(s.openai_api_key), "anthropic": bool(s.anthropic_api_key)}


# Test hook: when set, every part of Amber gets this provider (e.g. a FakeLLM).
# Only tests set it (see the `fake_llm` fixture); it is always None when the app runs.
_override: LLMProvider | None = None


def set_provider_override(provider: LLMProvider | None) -> None:
    global _override
    _override = provider


def get_provider(db: Session | None = None) -> tuple[LLMProvider, str | None]:
    """Returns (provider, note). `note` explains why demo logic is used, if it is."""
    from app.services.settings import get_section  # avoid import cycle

    if _override is not None:
        return _override, None
    env = get_settings()
    if db is not None:
        ai = get_section(db, "ai")
        name, model = ai["provider"], ai["model"]
    else:
        name, model = env.llm_provider, env.llm_model
    if name in (None, "", "demo"):
        return DemoProvider("rules"), None
    key = {"gemini": env.gemini_api_key, "openai": env.openai_api_key, "anthropic": env.anthropic_api_key}.get(name, "")
    if not key and env.llm_replay_only and name in ADAPTERS:
        return ADAPTERS[name](model, ""), None  # replay reads recorded answers only: no key is needed or used
    if not key:
        return DemoProvider("rules"), f"{name} is selected but no API key is set in backend/.env - using demo logic."
    return ADAPTERS[name](model, key), None
