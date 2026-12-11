"""P3: answer cache, replay-only mode, spend cap and cost per run. No network, no key: httpx.post is faked."""
import json

import pytest

from app.ai import cache as answer_cache
from app.ai import providers
from app.ai.providers import GeminiProvider, NoRecordedAnswer, ProviderError, SpendCapReached, meter
from app.config import get_settings

PRICED = "gemini-3.5-flash-lite"  # in eval/prices.json: USD 0.30 in, 2.50 out per million tokens


class FakeResponse:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.text = data, status, json.dumps(data)

    def json(self):
        return self._data


def gemini_reply(text='{"ok": true}', tin=10, tout=2):
    return {"candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": tin, "candidatesTokenCount": tout}}


@pytest.fixture
def net(monkeypatch, tmp_path):
    """Fake network + a private cache folder + settings reset. `net.calls` lists every request that reached 'the network'."""
    s = get_settings()
    monkeypatch.setattr(s, "llm_cache", True)
    monkeypatch.setattr(s, "llm_cache_dir", str(tmp_path / "cache"))
    monkeypatch.setattr(s, "llm_replay_only", False)
    monkeypatch.setattr(s, "llm_spend_cap_usd", 0.0)

    class Net:
        calls: list = []
        reply = staticmethod(gemini_reply)
        status = 200

    n = Net()
    n.calls = []

    def post(url, headers=None, json=None, timeout=None):
        n.calls.append({"url": url, "headers": headers, "body": json})
        return FakeResponse(n.reply(), n.status)

    monkeypatch.setattr(providers.httpx, "post", post)
    meter.reset_spend()
    yield n
    meter.reset_spend()


def provider(model=PRICED, key="secret-key-1"):
    return GeminiProvider(model, key)


# ---------------------------------------------------------------- cache
def test_identical_request_is_answered_from_the_cache(net):
    before = meter.snapshot()
    assert provider().complete_json("sys", "hello") == {"ok": True}
    assert provider().complete_json("sys", "hello") == {"ok": True}
    after = meter.snapshot()
    assert len(net.calls) == 1, "the second identical request must not reach the network"
    assert after["cache_hits"] - before["cache_hits"] == 1
    assert after["cache_misses"] - before["cache_misses"] == 1
    assert after["calls"] - before["calls"] == 1, "a replayed answer is not a real call"


def test_the_key_covers_provider_model_system_messages_and_tools_but_never_the_api_key(net):
    base = provider().complete_json("sys", "hello")
    assert provider().complete_json("sys2", "hello") and len(net.calls) == 2   # system prompt
    assert provider().complete_json("sys", "hello2") and len(net.calls) == 3   # prompt
    assert provider("gemini-other").complete_json("sys", "hello") and len(net.calls) == 4   # model
    provider(key="a-different-key").complete_json("sys", "hello")
    assert len(net.calls) == 4, "a different API key must hit the same cache entry"
    assert base == {"ok": True}
    k1 = answer_cache.cache_key("gemini", "m", {"a": 1})
    assert k1 != answer_cache.cache_key("openai", "m", {"a": 1})
    assert k1 != answer_cache.cache_key("gemini", "m", {"a": 2})
    assert k1 == answer_cache.cache_key("gemini", "m", {"a": 1})
    assert answer_cache.cache_key("gemini", "m", {"t": "a\r\nb"}) == answer_cache.cache_key("gemini", "m", {"t": "a\nb"})
    assert not any("secret-key-1" in f.read_text(encoding="utf-8") for f in answer_cache.cache_dir().glob("*.json"))


def test_tool_calls_are_cached_too(net):
    net.reply = lambda: {"candidates": [{"content": {"parts": [{"functionCall": {"name": "q", "args": {"x": 1}}}]}}]}
    tools = [{"name": "q", "description": "d", "parameters": {"type": "object", "properties": {"x": {"type": "integer"}}}}]
    msgs = [{"role": "user", "content": "go"}]
    a = provider().complete_with_tools("sys", msgs, tools)
    b = provider().complete_with_tools("sys", msgs, tools)
    assert a == b and a.name == "q" and len(net.calls) == 1
    provider().complete_with_tools("sys", msgs + [{"role": "user", "content": "again"}], tools)
    assert len(net.calls) == 2


def test_cache_can_be_switched_off(net, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_cache", False)
    provider().complete_json("sys", "hello")
    provider().complete_json("sys", "hello")
    assert len(net.calls) == 2
    assert not list(answer_cache.cache_dir().glob("*.json")) if answer_cache.cache_dir().exists() else True


def test_http_errors_and_unusable_answers_are_not_kept(net):
    net.status, net.reply = 500, lambda: {"error": {"message": "boom"}}
    with pytest.raises(ProviderError):
        provider().complete_json("sys", "hello")
    assert not list(answer_cache.cache_dir().glob("*.json"))

    net.status, net.reply = 200, lambda: gemini_reply("this is not json")
    with pytest.raises(ProviderError):
        provider().complete_json("sys", "hello")
    assert not list(answer_cache.cache_dir().glob("*.json")), "an answer that fails validation is removed again"
    net.reply = gemini_reply
    assert provider().complete_json("sys", "hello") == {"ok": True}
    assert len(net.calls) == 3, "the retry asked again instead of replaying the bad answer"


def test_a_damaged_cache_file_is_a_miss_not_a_crash(net):
    provider().complete_json("sys", "hello")
    (f,) = list(answer_cache.cache_dir().glob("*.json"))
    f.write_text("{not json", encoding="utf-8")
    assert provider().complete_json("sys", "hello") == {"ok": True}
    assert len(net.calls) == 2


# ---------------------------------------------------------------- replay-only
def test_replay_only_never_calls_the_network_and_names_the_miss(net, monkeypatch):
    provider().complete_json("sys", "recorded")  # recorded while live
    monkeypatch.setattr(get_settings(), "llm_replay_only", True)
    n = len(net.calls)
    assert provider(key="").complete_json("sys", "recorded") == {"ok": True}
    with pytest.raises(NoRecordedAnswer) as e:
        provider().complete_json("sys", "never asked before")
    assert "no recorded answer" in str(e.value) and isinstance(e.value, ProviderError)
    assert len(net.calls) == n, "replay-only must not reach the network"


def test_replay_only_needs_no_key(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "llm_provider", "gemini")
    monkeypatch.setattr(s, "gemini_api_key", "")
    monkeypatch.setattr(s, "llm_replay_only", False)
    p, note = providers.get_provider()
    assert p.is_deterministic and note and "no API key" in note
    monkeypatch.setattr(s, "llm_replay_only", True)
    p, note = providers.get_provider()
    assert isinstance(p, GeminiProvider) and note is None


def test_jobs_report_a_replay_miss_as_a_provider_error_with_a_reason():
    """Callers already catch ProviderError and fall back to rules, so a miss becomes 'no recorded answer'."""
    assert issubclass(NoRecordedAnswer, ProviderError) and issubclass(SpendCapReached, ProviderError)


# ---------------------------------------------------------------- cost and spend cap
def test_cost_per_call_is_recorded_from_the_price_list(net):
    net.reply = lambda: gemini_reply(tin=1_000_000, tout=100_000)
    before = meter.snapshot()
    provider().complete_json("sys", "cost me")
    after = meter.snapshot()
    assert after["cost_usd"] - before["cost_usd"] == pytest.approx(0.30 + 0.25)
    assert after["cost_unknown_calls"] == before["cost_unknown_calls"]


def test_an_unpriced_model_is_unknown_not_free(net):
    before = meter.snapshot()
    provider("some-unpriced-model").complete_json("sys", "x")
    after = meter.snapshot()
    assert after["cost_usd"] == before["cost_usd"]
    assert after["cost_unknown_calls"] - before["cost_unknown_calls"] == 1


def test_spend_cap_stops_further_calls_but_replays_stay_free(net, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_spend_cap_usd", 0.40)
    net.reply = lambda: gemini_reply(tin=1_000_000, tout=0)   # USD 0.30 per call
    assert provider().complete_json("sys", "one") == {"ok": True}
    assert provider().complete_json("sys", "two") == {"ok": True}   # spent 0.30 < 0.40, so allowed; now 0.60
    assert len(net.calls) == 2
    with pytest.raises(SpendCapReached) as e:
        provider().complete_json("sys", "three")
    assert "spend cap" in str(e.value)
    assert len(net.calls) == 2, "the refused call never reached the network"
    assert provider().complete_json("sys", "one") == {"ok": True}, "an answer already recorded costs nothing"
    assert meter.snapshot()["refused"] >= 1
    meter.reset_spend()   # a new run starts again from zero
    assert provider().complete_json("sys", "four") == {"ok": True}


def test_spend_cap_refuses_a_request_that_alone_would_pass_it(net, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_spend_cap_usd", 0.0001)
    with pytest.raises(SpendCapReached):
        provider().complete_json("x" * 200_000, "big prompt")
    assert not net.calls


def test_spend_cap_with_an_unpriced_model_fails_closed(net, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_spend_cap_usd", 5.0)
    with pytest.raises(SpendCapReached) as e:
        provider("some-unpriced-model").complete_json("sys", "x")
    assert "no price on file" in str(e.value) and not net.calls


def test_no_cap_means_no_limit(net):
    net.reply = lambda: gemini_reply(tin=5_000_000, tout=0)
    for i in range(3):
        provider().complete_json("sys", f"q{i}")
    assert len(net.calls) == 3
