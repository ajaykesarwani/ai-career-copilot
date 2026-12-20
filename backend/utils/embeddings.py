"""
Lightweight embedding helper for domain-agnostic semantic similarity (no LLM).

Uses Gemini's text-embedding-004 API by default (already available via the
existing GEMINI_API_KEY and google-generativeai dependency — no heavy local
PyTorch/CUDA install). All functions degrade gracefully to empty vectors if
the API key is unset or an embedding call fails, so callers can fall back to
lexical BM25 scoring.
"""

from __future__ import annotations

import os
import math
import logging
import asyncio
from typing import Sequence

log = logging.getLogger("embeddings")

_DEFAULT_EMBED_MODEL = "models/gemini-embedding-001"
_FALLBACK_EMBED_MODEL = "models/text-embedding-004"


def _candidate_models() -> list[str]:
    env_model = os.getenv("GEMINI_EMBEDDING_MODEL", "").strip()
    models: list[str] = []
    for raw in (env_model, _DEFAULT_EMBED_MODEL, _FALLBACK_EMBED_MODEL):
        if not raw:
            continue
        name = raw if raw.startswith("models/") else f"models/{raw}"
        if name not in models:
            models.append(name)
    return models


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Pure-Python cosine similarity in [-1.0, 1.0]; returns 0.0 on empty/mismatch."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    return (dot / denom) if denom > 0.0 else 0.0


def _embed_sync(text: str, task_type: str = "retrieval_document") -> list[float]:
    api_key = os.getenv("GEMINI_API_KEY")
    cleaned = (text or "").strip()
    if not api_key:
        log.warning("GEMINI_API_KEY not set — skipping embeddings")
        return []
    if not cleaned:
        return []

    try:
        import google.generativeai as genai
    except Exception as e:
        log.warning("google-generativeai unavailable — skipping embeddings: %s", e)
        return []

    genai.configure(api_key=api_key)
    last_err: Exception | None = None
    for model_name in _candidate_models():
        try:
            resp = genai.embed_content(
                model=model_name,
                content=cleaned[:4000],
                task_type=task_type,
            )
            vec = resp.get("embedding") if isinstance(resp, dict) else getattr(resp, "embedding", None)
            if vec:
                return list(vec)
        except Exception as e:
            last_err = e
            log.warning("Embedding failed for %s: %s", model_name, e)

    if last_err is not None:
        log.error("All embedding models failed; falling back to BM25-only. Last error: %s", last_err)
    return []


async def embed_text(text: str, task_type: str = "retrieval_document") -> list[float]:
    """Async single-text embedding wrapper."""
    return await asyncio.to_thread(_embed_sync, text, task_type)


async def embed_candidate_fields(candidate: dict) -> dict[str, list[float]]:
    """
    Compute separate dense vectors per candidate field (never flatten into one blob).
    Runs concurrently in worker threads.
    """
    current_role_text = " ".join([
        candidate.get("title", ""),
        candidate.get("summary", ""),
    ]).strip()

    projects_text = " ".join(candidate.get("projects", [])).strip()
    skills_text = ", ".join(candidate.get("skills", [])).strip()
    full_text = " ".join([
        current_role_text,
        projects_text,
        candidate.get("education", ""),
        skills_text,
    ]).strip()

    vec_current, vec_projects, vec_skills, vec_full = await asyncio.gather(
        embed_text(current_role_text, task_type="retrieval_document"),
        embed_text(projects_text, task_type="retrieval_document"),
        embed_text(skills_text, task_type="retrieval_document"),
        embed_text(full_text, task_type="retrieval_document"),
    )

    return {
        "current_role": vec_current,
        "projects": vec_projects,
        "skills": vec_skills,
        "full": vec_full,
    }
