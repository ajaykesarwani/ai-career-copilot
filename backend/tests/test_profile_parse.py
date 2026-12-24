"""
The user-reported scenario: Gemini quota is exhausted and the Contact-details form must
still be filled. Exercises the real /api/profile/parse route with ADK and the LLMs stubbed.
"""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

import main
from agents import base
from routers import profile

RESUME = """Ajay Kesarwani
Kolkata, India | ajay.k@example.com | +91 98765 43210
linkedin.com/in/ajay-kesarwani | github.com/ajaykesarwani
Skills: TypeScript, Python, React
2021 - 2024 Software Engineer, Acme
"""
GOOD = {"name": "Ajay Kesarwani", "title": "Software Engineer", "summary": "Builds things.", "skills": ["TypeScript", "Python"],
        "years_exp": "3+", "email": "ajay.k@example.com", "phone": "", "location": "Kolkata", "linkedin_url": "",
        "top_projects": [], "education": ""}


class ClientError(Exception):
    code = 429


class FakeAdk:
    def __init__(self, behaviour):
        self.behaviour, self.calls = behaviour, 0

    async def parse(self, text):
        self.calls += 1
        if isinstance(self.behaviour, BaseException):
            raise self.behaviour
        return self.behaviour


@pytest.fixture
def client():
    with TestClient(main.app) as c:
        yield c


def setup(monkeypatch, adk, gemini, groq):
    fake = FakeAdk(adk)
    monkeypatch.setattr(profile, "get_adk_resume_parser", lambda: fake)
    calls = {"gemini": 0, "groq": 0}

    def mk(name, impl):
        async def fn(messages, **kw):
            calls[name] += 1
            if isinstance(impl, BaseException):
                raise impl
            return impl
        return fn

    monkeypatch.setattr(base, "_call_gemini", mk("gemini", gemini))
    monkeypatch.setattr(base, "_call_groq", mk("groq", groq))
    return fake, calls


def parse(client, text=RESUME):
    r = client.post("/api/profile/parse", files={"file": ("resume.txt", text.encode(), "text/plain")})
    assert r.status_code == 200, r.text
    return r.json()


def test_gemini_quota_groq_fills_the_form(client, monkeypatch):
    adk, calls = setup(monkeypatch, ClientError("429 RESOURCE_EXHAUSTED"), ClientError("429"), json.dumps(GOOD))
    p = parse(client)
    assert p["name"] == "Ajay Kesarwani" and p["title"] == "Software Engineer" and p["years_exp"] == 3
    # Model left these blank; the regex pass filled them — the exact boxes in the bug report.
    assert p["phone"] == "+91 98765 43210"
    assert p["linkedin_url"] == "https://linkedin.com/in/ajay-kesarwani"
    assert p["github_url"] == "https://github.com/ajaykesarwani"
    assert "Gemini quota reached" in p["parse_notice"] and "backup model" in p["parse_notice"]
    assert calls["groq"] == 1


def test_after_quota_error_later_uploads_skip_gemini_entirely(client, monkeypatch):
    adk, calls = setup(monkeypatch, ClientError("429"), ClientError("429"), json.dumps(GOOD))
    parse(client)
    parse(client)
    assert adk.calls == 1                       # ADK not retried while Gemini is paused
    assert calls["gemini"] <= 1 and calls["groq"] == 2


def test_groq_returns_empty_and_gemini_down_still_fills_contact_fields_without_500(client, monkeypatch):
    setup(monkeypatch, ClientError("429"), ClientError("429"), "")
    p = parse(client)
    assert (p["email"], p["phone"]) == ("ajay.k@example.com", "+91 98765 43210")
    assert p["github_url"] and p["linkedin_url"] and p["skills"][:2] == ["TypeScript", "Python"]
    assert p["name"] == "Ajay Kesarwani"
    assert "unavailable" in p["parse_notice"]


def test_adk_returning_blanks_no_longer_masquerades_as_success(client, monkeypatch):
    blank = {"name": "", "title": "", "summary": "", "skills": [], "years_exp": 0, "email": "", "top_projects": []}
    adk, calls = setup(monkeypatch, blank, json.dumps(GOOD), "")
    p = parse(client)
    assert p["title"] == "Software Engineer" and calls["gemini"] == 1   # fell through to the shared layer


def test_gemini_timeout_uses_groq(client, monkeypatch):
    setup(monkeypatch, asyncio.TimeoutError(), asyncio.TimeoutError(), json.dumps(GOOD))
    assert parse(client)["title"] == "Software Engineer"


def test_healthy_path_has_no_notice_and_regex_still_adds_github(client, monkeypatch):
    adk, calls = setup(monkeypatch, {**GOOD, "years_exp": 5}, RuntimeError("unused"), RuntimeError("unused"))
    p = parse(client)
    assert p["parse_notice"] == "" and p["years_exp"] == 5 and calls == {"gemini": 0, "groq": 0}
    assert p["github_url"] == "https://github.com/ajaykesarwani"


def test_llm_check_endpoint_reports_real_errors(client, monkeypatch):
    setup(monkeypatch, RuntimeError("x"), ClientError("429 quota exceeded"), json.dumps({"ok": True}))
    r = client.get("/api/ops/llm-check").json()
    assert r["providers"]["gemini"]["error_kind"] == "quota" and r["providers"]["groq"]["ok"] is True
    assert r["order"] == ["gemini", "groq"] and r["paused"] == {}  # diagnostics are read-only: they never trip the breaker


def test_profile_route_imports_logging():
    """Regression: a commit using `log` without `import logging` broke app start-up."""
    assert profile.log.name == "profile"
