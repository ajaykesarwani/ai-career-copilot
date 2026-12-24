"""The provider chain: any failure falls through; quota trips a breaker; empty/garbage is a failure."""
import asyncio
import json

import pytest

from agents import base
from utils import llm


class ClientError(Exception):  # shape of google.genai.errors.ClientError (what Google ADK raises)
    def __init__(self, msg, code):
        super().__init__(msg)
        self.code = code


def stub(monkeypatch, gemini=None, groq=None):
    calls = {"gemini": 0, "groq": 0}

    def wrap(name, impl):
        async def fn(messages, **kw):
            calls[name] += 1
            if isinstance(impl, BaseException):
                raise impl
            return impl(kw) if callable(impl) else impl
        return fn

    monkeypatch.setattr(base, "_call_gemini", wrap("gemini", gemini if gemini is not None else RuntimeError("unset")))
    monkeypatch.setattr(base, "_call_groq", wrap("groq", groq if groq is not None else RuntimeError("unset")))
    return calls


@pytest.mark.parametrize("exc,kind", [
    (ClientError("RESOURCE_EXHAUSTED", 429), "quota"),          # google-genai / ADK
    (Exception("429 You exceeded your current quota"), "quota"),
    (ClientError("API key not valid", 400), "auth"),
    (ClientError("forbidden", 403), "auth"),
    (Exception("The model `x` has been decommissioned"), "auth"),
    (asyncio.TimeoutError(), "timeout"),
    (ValueError("boom"), "other"),
])
def test_classify_error(exc, kind):
    assert llm.classify_error(exc) == kind


@pytest.mark.parametrize("gemini_failure", [
    ClientError("429 RESOURCE_EXHAUSTED", 429),   # previously bypassed Groq: only ResourceExhausted was caught
    asyncio.TimeoutError(),
    RuntimeError("Gemini returned no text (blocked or empty response)"),
    ConnectionError("503 upstream unavailable"),
])
async def test_any_gemini_failure_reaches_groq(monkeypatch, gemini_failure):
    calls = stub(monkeypatch, gemini=gemini_failure, groq='{"name": "Jane"}')
    data, provider = await llm.complete_json([{"role": "user", "content": "x"}])
    assert (data, provider) == ({"name": "Jane"}, "groq") and calls == {"gemini": 1, "groq": 1}


async def test_empty_or_unparseable_reply_counts_as_failure(monkeypatch):
    calls = stub(monkeypatch, gemini="Sure! Here's the resume summary, no JSON though.", groq='```json\n{"ok": 1}\n```')
    data, provider = await llm.complete_json([{"role": "user", "content": "x"}])
    assert provider == "groq" and data == {"ok": 1} and calls["gemini"] == 1

    stub(monkeypatch, gemini="", groq='{"a": 1}')  # empty content (reasoning model burned its budget)
    assert (await llm.complete_json([{"role": "user", "content": "x"}]))[1] == "groq"


async def test_quota_error_pauses_provider_so_next_call_skips_it(monkeypatch):
    calls = stub(monkeypatch, gemini=ClientError("429", 429), groq='{"a": 1}')
    await llm.complete_json([{"role": "user", "content": "x"}])
    assert llm.is_open("gemini")
    await llm.complete_json([{"role": "user", "content": "x"}])
    assert calls == {"gemini": 1, "groq": 2}  # second request did not burn a Gemini call


async def test_breaker_does_not_cause_outage_when_everything_is_paused(monkeypatch):
    llm.trip("gemini"), llm.trip("groq")
    calls = stub(monkeypatch, gemini='{"a": 1}', groq=RuntimeError("x"))
    assert (await llm.complete_json([{"role": "user", "content": "x"}]))[1] == "gemini"
    assert calls["gemini"] == 1


async def test_all_failures_raise_with_per_provider_reasons(monkeypatch):
    stub(monkeypatch, gemini=ClientError("429 quota", 429), groq=RuntimeError("Groq model returned empty content"))
    with pytest.raises(llm.LLMUnavailable) as e:
        await llm.complete_json([{"role": "user", "content": "x"}])
    assert "gemini: quota" in str(e.value) and "groq: other" in str(e.value) and "empty content" in str(e.value)


async def test_no_keys_gives_actionable_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY"), monkeypatch.delenv("GROQ_API_KEY")
    with pytest.raises(llm.LLMUnavailable, match="GEMINI_API_KEY"):
        await llm.complete([{"role": "user", "content": "x"}])


async def test_groq_only_when_gemini_key_missing(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY")
    calls = stub(monkeypatch, gemini=RuntimeError("must not be called"), groq='{"a": 1}')
    assert (await llm.complete_json([{"role": "user", "content": "x"}]))[1] == "groq" and calls["gemini"] == 0


async def test_provider_order_is_configurable(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDERS", "groq,gemini")
    stub(monkeypatch, gemini='{"from": "gemini"}', groq='{"from": "groq"}')
    assert (await llm.complete_json([{"role": "user", "content": "x"}]))[1] == "groq"


async def test_base_agent_call_json_strict_vs_legacy(monkeypatch):
    stub(monkeypatch, gemini="not json", groq="also not json")
    agent = base.BaseAgent()
    assert await agent.call_json([{"role": "user", "content": "x"}]) == {}              # legacy callers unchanged
    with pytest.raises(llm.LLMUnavailable):                                              # strict callers get an error
        await agent.call_json([{"role": "user", "content": "x"}], strict=True)


async def test_ping_reports_real_error_not_secrets(monkeypatch):
    stub(monkeypatch, gemini=ClientError("429 quota exceeded", 429), groq=json.dumps({"ok": True}))
    g, q = await llm.ping("gemini"), await llm.ping("groq")
    assert g["ok"] is False and g["error_kind"] == "quota" and "test-gemini" not in json.dumps(g)
    assert q["ok"] is True
