"""
Base agent — wraps Google Gemini client with retries and JSON helper.
All specialised agents inherit from this.
"""

import os
import asyncio
import logging
from typing import Optional
import google.generativeai as genai

log = logging.getLogger("llm")

_configured = False

# Hard ceiling per provider call. Without it a stalled Gemini socket holds a
# worker thread (and the HTTP request) indefinitely, and the Groq fallback never
# gets a chance to run.
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "30"))

def _ensure_configured():
    global _configured
    if not _configured:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY environment variable not set")
        genai.configure(api_key=api_key)
        _configured = True

# Model is configurable via GEMINI_MODEL since Google retires Gemini model
# IDs on a rolling basis (see https://ai.google.dev/gemini-api/docs/deprecations).
# gemini-2.0-flash was retired June 1, 2026 — gemini-3.5-flash-lite is the current
# supported default. Override with GEMINI_MODEL if Google ships a newer one.
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

def _get_model(system: Optional[str] = None) -> genai.GenerativeModel:
    _ensure_configured()
    kwargs = {}
    if system:
        kwargs["system_instruction"] = system
    return genai.GenerativeModel(MODEL, **kwargs)


async def _call_gemini(
    messages: list[dict],
    max_tokens: int = 1500,
    system: Optional[str] = None,
    *,
    json_mode: bool = False,
    temperature: Optional[float] = None,
) -> str:
    model = _get_model(system)

    cfg: dict = {"max_output_tokens": max_tokens}
    if json_mode:
        cfg["response_mime_type"] = "application/json"
    if temperature is not None:
        cfg["temperature"] = temperature
    generation_config = genai.types.GenerationConfig(**cfg)

    # Convert OpenAI-style messages to Gemini's user/model roles.
    history = [
        {"role": "model" if m["role"] == "assistant" else "user", "parts": [m["content"]]}
        for m in messages
    ]

    # The SDK retries 429/503 *internally* for minutes by default. asyncio.wait_for cannot stop a
    # worker thread, so with a throttled key every call hung until our timeout while the thread
    # kept retrying in the background (and piled up). Make the SDK itself fail fast: no hidden
    # retry (our provider chain does the fallback) and a hard per-request deadline.
    options = {"retry": None, "timeout": LLM_TIMEOUT_S}

    def _run():
        if len(history) > 1:
            chat = model.start_chat(history=history[:-1])
            return chat.send_message(history[-1]["parts"][0], generation_config=generation_config, request_options=options)
        prompt = history[0]["parts"][0] if history else ""
        return model.generate_content(prompt, generation_config=generation_config, request_options=options)

    # wait_for is only a backstop now (SDK deadline + slack).
    response = await asyncio.wait_for(asyncio.to_thread(_run), timeout=LLM_TIMEOUT_S + 5)

    try:
        return response.text or ""
    except ValueError as exc:
        # `.text` raises when the candidate was blocked or had no parts.
        raise RuntimeError(f"Gemini returned no text (blocked or empty response): {exc}") from exc


async def _call_groq(
    messages: list[dict],
    max_tokens: int = 1500,
    system: Optional[str] = None,
    *,
    json_mode: bool = False,
    temperature: Optional[float] = None,
) -> str:
    from groq import AsyncGroq
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY environment variable not set")

    # Groq retires model IDs regularly (https://console.groq.com/docs/deprecations);
    # override with GROQ_MODEL (e.g. a non-reasoning model such as llama-3.3-70b-versatile).
    model_name = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    client = AsyncGroq(api_key=api_key, timeout=LLM_TIMEOUT_S)

    groq_messages = []
    if system:
        groq_messages.append({"role": "system", "content": system})
    for m in messages:
        groq_messages.append({"role": m["role"], "content": m["content"]})

    kwargs: dict = {"model": model_name, "messages": groq_messages, "max_tokens": max_tokens}
    if temperature is not None:
        kwargs["temperature"] = temperature

    # gpt-oss models are *reasoning* models: hidden thinking tokens are drawn from
    # max_tokens. With a small budget (resume parsing asks for ~1100) the model can
    # spend all of it thinking and return EMPTY content — which previously surfaced
    # as silently blank form fields. Give it headroom and ask for minimal reasoning.
    if "gpt-oss" in model_name.lower():
        kwargs["max_tokens"] = max(max_tokens * 3, 3000)
        kwargs["extra_body"] = {"reasoning_effort": "low"}
    if json_mode:
        # json_object mode needs the prompt to mention JSON (all our prompts do).
        kwargs["response_format"] = {"type": "json_object"}

    try:
        response = await client.chat.completions.create(**kwargs)
    except Exception as exc:  # noqa: BLE001
        # Some models reject response_format / extra_body with HTTP 400 — retry plain once.
        if getattr(exc, "status_code", None) == 400 and ("response_format" in kwargs or "extra_body" in kwargs):
            log.warning("Groq rejected json/reasoning options for %s (%s); retrying plain", model_name, exc)
            kwargs.pop("response_format", None)
            kwargs.pop("extra_body", None)
            response = await client.chat.completions.create(**kwargs)
        else:
            raise

    choice = response.choices[0]
    text = choice.message.content or ""
    if not text.strip():
        raise RuntimeError(
            f"Groq model {model_name} returned empty content (finish_reason={choice.finish_reason}). "
            "If this is a reasoning model, raise the token budget or set GROQ_MODEL to a non-reasoning model."
        )
    return text


class BaseAgent:
    """Shared async LLM wrapper (Gemini → Groq, see utils/llm.py) with a JSON helper."""

    name: str = "BaseAgent"
    system: str = "You are a helpful AI assistant."

    async def call(
        self,
        messages: list[dict],
        *,
        max_tokens: int = 1500,
        system: Optional[str] = None,
        json_mode: bool = False,
    ) -> str:
        from utils import llm

        text, _provider = await llm.complete(
            messages, system=system or self.system, max_tokens=max_tokens, json_mode=json_mode
        )
        return text

    async def call_json(self, messages: list[dict], *, strict: bool = False, **kwargs) -> dict:
        """
        Call the model and parse a JSON object. A provider whose reply is empty or not
        JSON is skipped in favour of the next one.

        ``strict=False`` (legacy behaviour): if providers answered but nothing was
        parseable, return ``{}``. ``strict=True``: raise instead, so callers can run
        their own fallback rather than silently showing blank data.
        """
        from utils import llm

        try:
            data, _provider = await llm.complete_json(
                messages,
                system=kwargs.get("system") or self.system,
                max_tokens=kwargs.get("max_tokens", 1500),
                validate=lambda d: isinstance(d, dict) and bool(d),
            )
            return data
        except llm.LLMUnavailable as exc:
            if exc.unparseable_only and not strict:
                log.warning("%s: model output was not valid JSON (%s)", self.name, exc)
                return {}
            raise
