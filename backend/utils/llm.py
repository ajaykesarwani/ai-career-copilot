"""
Provider-agnostic LLM layer: one place that decides *which* model answers.

Why this exists
---------------
Fallback used to be implemented separately in each caller, and each version
caught a different, narrow exception (``google.api_core.ResourceExhausted`` only).
Quota errors raised by ``google-genai`` (what Google ADK uses), timeouts, 5xx
responses and safety-blocked replies all bypassed it, so Groq was never tried —
or Groq answered with empty/unparseable text, which ``call_json`` turned into a
silent ``{}`` and the UI showed blank fields.

Behaviour
---------
* Providers are tried in order (``LLM_PROVIDERS``, default ``gemini,groq``);
  providers without an API key are skipped.
* **Any** failure — including an empty reply or JSON that does not parse — moves
  on to the next provider. Callers see an error only when *all* of them failed,
  and the message says why each one did.
* A quota/auth failure trips a per-provider **circuit breaker**: for a cool-down
  the provider is skipped instantly instead of burning a request (and seconds of
  latency) on a call that is certain to fail.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Callable

log = logging.getLogger("llm")

_DEFAULT_ORDER = ("gemini", "groq")
_QUOTA_COOLDOWN_S = float(os.getenv("LLM_QUOTA_COOLDOWN_S", "60"))
_AUTH_COOLDOWN_S = float(os.getenv("LLM_AUTH_COOLDOWN_S", "300"))
_TIMEOUT_COOLDOWN_S = float(os.getenv("LLM_TIMEOUT_COOLDOWN_S", "30"))

# provider -> monotonic timestamp until which it is skipped
_open_until: dict[str, float] = {}


class LLMUnavailable(RuntimeError):
    """Every configured provider failed. ``errors`` maps provider -> reason."""

    def __init__(self, errors: dict[str, str], *, unparseable_only: bool = False):
        self.errors = errors
        self.unparseable_only = unparseable_only
        detail = "; ".join(f"{p}: {e}" for p, e in errors.items()) or "no provider configured"
        super().__init__(f"All LLM providers failed — {detail}")


# ── Error classification ──────────────────────────────────────────────────────

def classify_error(exc: BaseException) -> str:
    """'quota' | 'auth' | 'timeout' | 'other' — independent of which SDK raised it."""
    code = next(
        (c for c in (getattr(exc, "code", None), getattr(exc, "status_code", None), getattr(exc, "status", None))
         if isinstance(c, int)),
        None,
    )
    name = type(exc).__name__.lower()
    msg = str(exc).lower()

    if code == 429 or name in {"resourceexhausted", "ratelimiterror", "toomanyrequests"} or any(
        k in msg for k in ("429", "resource_exhausted", "quota", "rate limit", "rate_limit")
    ):
        return "quota"
    if code in (401, 403, 404) or any(
        k in msg for k in ("api key not valid", "api_key_invalid", "permission denied", "invalid api key",
                           "model_not_found", "does not exist", "decommissioned")
    ):
        return "auth"
    if isinstance(exc, TimeoutError) or "timeout" in name or "timed out" in msg:
        return "timeout"
    return "other"


def trip(provider: str, kind: str = "quota") -> None:
    """Open the breaker for a provider (also called by code that hit the error outside this module, e.g. ADK)."""
    seconds = {"quota": _QUOTA_COOLDOWN_S, "auth": _AUTH_COOLDOWN_S, "timeout": _TIMEOUT_COOLDOWN_S}.get(kind, 0)
    if seconds:
        _open_until[provider] = time.monotonic() + seconds
        log.warning("LLM provider %s paused for %ds (%s)", provider, seconds, kind)


def is_open(provider: str) -> bool:
    return _open_until.get(provider, 0.0) > time.monotonic()


def reset() -> None:
    _open_until.clear()


def breaker_state() -> dict[str, float]:
    now = time.monotonic()
    return {p: round(t - now, 1) for p, t in _open_until.items() if t > now}


# ── Providers ─────────────────────────────────────────────────────────────────

_KEY_ENV = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY"}


def configured(provider: str) -> bool:
    return bool(os.getenv(_KEY_ENV.get(provider, ""), "").strip())


def provider_order() -> list[str]:
    raw = os.getenv("LLM_PROVIDERS", "")
    order = [p.strip().lower() for p in raw.split(",") if p.strip()] or list(_DEFAULT_ORDER)
    return [p for p in order if p in _KEY_ENV]


async def _call(provider: str, messages: list[dict], **kw: Any) -> str:
    # Resolved at call time (not import time) so tests can patch agents.base.
    from agents import base

    fn = base._call_gemini if provider == "gemini" else base._call_groq
    return await fn(messages, **kw)


# ── JSON parsing ──────────────────────────────────────────────────────────────

def parse_json(raw: str) -> Any:
    """Parse a JSON object/array from model output, tolerating fences and surrounding prose."""
    cleaned = re.sub(r"```(?:json)?|```", "", raw or "").strip()
    if not cleaned:
        raise ValueError("empty response")
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r"(\{.*\}|\[.*\])", cleaned, re.DOTALL)
        if not m:
            raise ValueError("no JSON found in response") from None
        return json.loads(m.group())


# ── Public API ────────────────────────────────────────────────────────────────

async def _run(
    messages: list[dict],
    *,
    system: str | None,
    max_tokens: int,
    json_mode: bool,
    temperature: float | None,
    accept: Callable[[str], Any],
    providers: list[str] | None,
) -> tuple[Any, str]:
    errors: dict[str, str] = {}
    only_bad_output = True  # stays True while every failure was "answered, but not usable"
    candidates = [p for p in (providers or provider_order()) if configured(p)]
    if not candidates:
        raise LLMUnavailable({"config": "set GEMINI_API_KEY and/or GROQ_API_KEY"})

    # Prefer providers whose breaker is closed; if every one is open, try them anyway
    # (a stale breaker must never turn into a hard outage).
    live = [p for p in candidates if not is_open(p)] or candidates
    for provider in candidates:
        if provider not in live:
            errors[provider] = f"skipped (paused {breaker_state().get(provider, 0):.0f}s after quota/auth error)"

    for provider in live:
        try:
            raw = await _call(provider, messages, max_tokens=max_tokens, system=system,
                              json_mode=json_mode, temperature=temperature)
            if not (raw or "").strip():
                raise ValueError("empty response")
            result = accept(raw)
            if provider != live[0] or errors:
                log.info("LLM answered via fallback provider %s", provider)
            return result, provider
        except Exception as exc:  # noqa: BLE001 - every failure mode must reach the next provider
            kind = classify_error(exc)
            trip(provider, kind)
            only_bad_output &= isinstance(exc, ValueError)  # JSONDecodeError is a ValueError
            errors[provider] = f"{kind}: {type(exc).__name__}: {str(exc)[:160]}"
            log.warning("LLM provider %s failed (%s)", provider, errors[provider])

    raise LLMUnavailable(errors, unparseable_only=only_bad_output)


async def complete(
    messages: list[dict],
    *,
    system: str | None = None,
    max_tokens: int = 1500,
    json_mode: bool = False,
    temperature: float | None = None,
    providers: list[str] | None = None,
) -> tuple[str, str]:
    """Return ``(text, provider)``. Falls through providers on any error or empty reply."""
    return await _run(messages, system=system, max_tokens=max_tokens, json_mode=json_mode,
                      temperature=temperature, accept=lambda raw: raw, providers=providers)


async def complete_json(
    messages: list[dict],
    *,
    system: str | None = None,
    max_tokens: int = 1500,
    temperature: float | None = None,
    providers: list[str] | None = None,
    validate: Callable[[Any], bool] | None = None,
) -> tuple[Any, str]:
    """
    Return ``(parsed_json, provider)``. A reply that is empty, not JSON, or rejected by
    ``validate`` counts as a failure of that provider and the next one is tried.
    """
    def accept(raw: str) -> Any:
        data = parse_json(raw)
        if validate is not None and not validate(data):
            raise ValueError("response failed validation")
        return data

    return await _run(messages, system=system, max_tokens=max_tokens, json_mode=True,
                      temperature=temperature, accept=accept, providers=providers)


async def ping(provider: str) -> dict[str, Any]:
    """Tiny live call used by the diagnostics endpoint; never raises."""
    info: dict[str, Any] = {"configured": configured(provider)}
    if not info["configured"]:
        return info
    info["paused_for_s"] = breaker_state().get(provider, 0)
    t0 = time.monotonic()
    try:
        raw = await _call(provider, [{"role": "user", "content": 'Reply with exactly this JSON: {"ok": true}'}],
                          max_tokens=60, system=None, json_mode=True, temperature=0.0)
        data = parse_json(raw)
        info.update(ok=bool(data.get("ok")) if isinstance(data, dict) else False, sample=(raw or "")[:80])
    except Exception as exc:  # noqa: BLE001
        info.update(ok=False, error_kind=classify_error(exc), error=f"{type(exc).__name__}: {str(exc)[:300]}")
    info["latency_ms"] = int((time.monotonic() - t0) * 1000)
    return info


__all__ = ["LLMUnavailable", "classify_error", "complete", "complete_json", "ping", "reset", "trip", "is_open"]
