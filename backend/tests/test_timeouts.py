"""
Real-key regression suite: a throttled/stalled Gemini must never make the UI wait past its deadline.
Providers are simulated as *stalled* (sleep), not merely failing — that is what a quota-limited key does.
"""
import asyncio
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main
from agents import adk_agents, base
from routers import profile
from utils import llm

OK = {"analysis": "Solid profile.", "strength_score": 74, "suggested_skills": ["Go"], "best_fit_roles": ["Backend Engineer"]}
PROFILE = {"name": "Ana", "title": "Engineer", "skills": ["python"], "raw_resume": "Ana\npython"}
PREFS = {}


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c


def post_analyse(client, profile_body=None):
    t = time.monotonic()
    r = client.post("/api/profile/analyse", json={"profile": profile_body or PROFILE, "preferences": PREFS})
    return r, time.monotonic() - t


class Calls(SimpleNamespace):
    pass


def stub_paths(monkeypatch, adk=None, direct=None, langgraph=None):
    calls = Calls(adk=0, direct=0, langgraph=0)

    async def hang(*_a, **_k):
        await asyncio.sleep(60)

    def make(name, impl):
        async def fn(*_a, **_k):
            setattr(calls, name, getattr(calls, name) + 1)
            return await (hang() if impl == "hang" else _raise() if impl == "raise" else _ret(impl))
        return fn

    async def _ret(v):
        return v

    async def _raise():
        raise RuntimeError("boom")

    monkeypatch.setattr(profile, "get_adk_profile_merger", lambda: SimpleNamespace(merge_and_analyse=make("adk", adk or "hang")))
    monkeypatch.setattr(profile._merger_agent, "merge_and_analyse", make("direct", direct or OK))
    monkeypatch.setattr(profile, "run_profile_pipeline", make("langgraph", langgraph or "hang"))
    monkeypatch.setattr(profile, "_ADK_CAP_S", 0.4)
    monkeypatch.setattr(profile, "_LANGGRAPH_CAP_S", 0.4)
    return calls


class TestAnalyse:
    def test_stalled_gemini_path_falls_back_in_seconds_not_minutes(self, client, monkeypatch):
        calls = stub_paths(monkeypatch)                       # ADK hangs for 60 s; direct path works
        r, took = post_analyse(client)
        assert r.status_code == 200 and r.json()["strength_score"] == 74
        assert took < 5 and calls.adk == 1 and calls.direct == 1

    def test_already_parsed_profile_does_not_redo_parsing_and_github(self, client, monkeypatch):
        calls = stub_paths(monkeypatch, adk=OK)
        r, _ = post_analyse(client)
        assert r.status_code == 200 and calls.langgraph == 0   # LangGraph re-parses résumé + re-fetches GitHub; skipped

    def test_unparsed_profile_uses_langgraph_once_then_stops_when_it_succeeds(self, client, monkeypatch):
        calls = stub_paths(monkeypatch, langgraph={"analysis": "a", "strength_score": 60, "suggested_skills": [], "best_fit_roles": []})
        r, _ = post_analyse(client, {"raw_resume": "Ana\npython developer"})
        assert r.status_code == 200 and calls.langgraph == 1 and calls.adk == 0 and calls.direct == 0

    def test_gemini_known_unhealthy_skips_gemini_only_paths(self, client, monkeypatch):
        calls = stub_paths(monkeypatch)
        llm.trip("gemini", "quota")
        r, took = post_analyse(client)
        assert r.status_code == 200 and calls.adk == 0 and calls.langgraph == 0 and calls.direct == 1 and took < 1

    def test_timeout_pauses_gemini_so_the_next_attempt_goes_straight_to_groq(self, client, monkeypatch):
        stub_paths(monkeypatch)
        post_analyse(client)
        assert llm.is_open("gemini")                            # stalled ADK path tripped the breaker

    def test_everything_failing_is_an_honest_503_never_fake_results(self, client, monkeypatch):
        stub_paths(monkeypatch, adk="raise", direct="raise")
        r, took = post_analyse(client)
        assert r.status_code == 503 and "try again" in r.json()["error"].lower() and "strength_score" not in r.json()
        assert took < 5

    def test_empty_score_zero_result_is_not_accepted_as_success(self, client, monkeypatch):
        """The old LangGraph merge node returned strength_score=0 on failure, silently triggering the next full attempt."""
        calls = stub_paths(monkeypatch, adk={**OK, "strength_score": 0})
        r, _ = post_analyse(client)
        assert r.status_code == 200 and calls.direct == 1


class TestSocials:
    def body(self, **kw):
        return {"github_url": "https://github.com/ana", "current_profile": {"name": "Ana", "skills": ["python"]}, **kw}

    def test_slow_github_returns_the_profile_with_a_notice_within_budget(self, client, monkeypatch):
        async def slow(url):
            await asyncio.sleep(60)

        monkeypatch.setattr(profile._github_agent, "enrich", slow)
        monkeypatch.setattr(profile, "_GITHUB_BUDGET_S", 0.3)
        t = time.monotonic()
        r = client.post("/api/profile/socials", json=self.body())
        assert r.status_code == 200 and time.monotonic() - t < 3
        out = r.json()
        assert "GitHub enrichment timed out" in out["enrichment_notice"] and out["name"] == "Ana"  # base profile intact

    def test_github_failure_is_reported_not_hidden(self, client, monkeypatch):
        async def broken(url):
            raise RuntimeError("rate limited")

        monkeypatch.setattr(profile._github_agent, "enrich", broken)
        assert "GitHub enrichment failed" in client.post("/api/profile/socials", json=self.body()).json()["enrichment_notice"]

    def test_success_has_no_notice_and_merges_data(self, client, monkeypatch):
        async def ok(url):
            return {"github_repos": ["repo ⭐3"], "github_languages": ["Python"]}

        monkeypatch.setattr(profile._github_agent, "enrich", ok)
        out = client.post("/api/profile/socials", json=self.body()).json()
        assert out["enrichment_notice"] == "" and out["github_repos"] == ["repo ⭐3"]


class TestGeminiCallIsBounded:
    async def test_sdk_gets_a_deadline_and_no_hidden_retry_loop(self, monkeypatch):
        seen = {}

        class FakeModel:
            def generate_content(self, prompt, **kw):
                seen.update(kw)
                return SimpleNamespace(text="ok")

        monkeypatch.setattr(base, "_get_model", lambda system=None: FakeModel())
        assert await base._call_gemini([{"role": "user", "content": "hi"}]) == "ok"
        assert seen["request_options"] == {"retry": None, "timeout": base.LLM_TIMEOUT_S}

    async def test_chat_path_gets_the_same_options(self, monkeypatch):
        seen = {}

        class Chat:
            def send_message(self, text, **kw):
                seen.update(kw)
                return SimpleNamespace(text="ok")

        class FakeModel:
            def start_chat(self, history):
                return Chat()

        monkeypatch.setattr(base, "_get_model", lambda system=None: FakeModel())
        await base._call_gemini([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}, {"role": "user", "content": "c"}])
        assert seen["request_options"]["retry"] is None


class TestBreakerForTimeouts:
    def test_timeout_is_a_pause_not_a_quota_event(self):
        llm.trip("gemini", "timeout")
        assert llm.is_open("gemini") and 0 < llm.breaker_state()["gemini"] <= 30
        llm.reset()
        llm.trip("gemini", "other")
        assert not llm.is_open("gemini")


class TestAdkIsBounded:
    async def test_a_stalled_adk_turn_raises_instead_of_hanging(self, monkeypatch):
        class Sessions:
            async def get_session(self, **_):
                return object()

        class HangingRunner:
            def __init__(self, **_):
                self.session_service = Sessions()

            async def run_async(self, **_):
                await asyncio.sleep(60)
                yield  # pragma: no cover

        monkeypatch.setattr(adk_agents, "InMemoryRunner", HangingRunner)
        monkeypatch.setenv("ADK_TIMEOUT_S", "0.2")
        t = time.monotonic()
        with pytest.raises(asyncio.TimeoutError):
            await adk_agents._run_adk_agent(object(), "s1", "hello")
        assert time.monotonic() - t < 2
