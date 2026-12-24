"""
Embedding client for candidate/query semantic similarity.

Design notes
------------
* **Batched.** The embedding API accepts a list of texts. Embedding 100 resumes × 4 fields used
  to be 400 sequential-ish round trips; it is now ``ceil(400 / 64)`` calls.
* **Query cache.** The same JD is typically ranked many times (extension clicks, filter tweaks);
  query vectors are cached in a small LRU so repeats cost nothing.
* **One model per process.** Documents and queries must come from the same model or cosine
  similarity is meaningless. The first model that succeeds is pinned.
* **Never fatal.** Embeddings improve ranking but BM25 works without them, so every failure
  (missing key, quota, timeout) degrades to empty vectors instead of failing a request.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
import time
from collections import OrderedDict
from typing import Sequence

log = logging.getLogger("embeddings")

_DEFAULT_EMBED_MODEL = "models/gemini-embedding-001"
_FALLBACK_EMBED_MODEL = "models/text-embedding-004"

_BATCH_SIZE = 64                      # API limit is 100 texts/request; stay well inside it
_MAX_CHARS = 4000                     # per-text truncation
_EMBED_CONCURRENCY = int(os.getenv("EMBED_CONCURRENCY", "4"))
_EMBED_TIMEOUT_S = float(os.getenv("EMBED_TIMEOUT_S", "30"))
_QUERY_CACHE_SIZE = int(os.getenv("EMBED_QUERY_CACHE", "256"))
_RETRIES = 2

_embed_sem: asyncio.Semaphore | None = None
_pinned_model: str | None = None
_query_cache: "OrderedDict[tuple[str, str], list[float]]" = OrderedDict()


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
    """Pure-Python cosine in [-1, 1]; 0.0 on empty/mismatched input. (Hot paths use VectorIndex.)"""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = norm_a = norm_b = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    return (dot / denom) if denom > 0.0 else 0.0


def _embed_batch_sync(texts: list[str], task_type: str) -> list[list[float]]:
    """Blocking call: one API request for ``texts`` (all non-empty). Returns one vector per text, or []."""
    global _pinned_model
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key or not texts:
        return []
    try:
        import google.generativeai as genai
    except Exception as e:  # noqa: BLE001
        log.warning("google-generativeai unavailable — skipping embeddings: %s", e)
        return []

    genai.configure(api_key=api_key)
    last_err: Exception | None = None
    for model_name in ([_pinned_model] if _pinned_model else _candidate_models()):
        for attempt in range(_RETRIES + 1):
            try:
                resp = genai.embed_content(model=model_name, content=[t[:_MAX_CHARS] for t in texts], task_type=task_type,
                                           request_options={"retry": None, "timeout": _EMBED_TIMEOUT_S})
                vecs = resp.get("embedding") if isinstance(resp, dict) else getattr(resp, "embedding", None)
                # A list of N texts returns N vectors; a single-text response may be flat.
                if vecs and isinstance(vecs[0], (int, float)):
                    vecs = [vecs]
                if vecs and len(vecs) == len(texts):
                    _pinned_model = model_name
                    return [list(v) for v in vecs]
                raise ValueError(f"expected {len(texts)} vectors, got {0 if not vecs else len(vecs)}")
            except Exception as e:  # noqa: BLE001
                last_err = e
                from utils.llm import classify_error

                kind = classify_error(e)
                if kind in ("quota", "timeout", "other") and attempt < _RETRIES:
                    time.sleep(0.5 * (3 ** attempt))  # 0.5s, 1.5s
                    continue
                log.warning("Embedding failed for %s (%s): %s", model_name, kind, e)
                break  # auth/model-not-found: try the next model
    if last_err is not None:
        log.error("All embedding models failed; ranking continues with BM25 only. Last error: %s", last_err)
    return []


async def embed_texts(texts: Sequence[str], task_type: str = "retrieval_document") -> list[list[float]]:
    """
    Embed many texts with batching + bounded concurrency. Returns a list aligned with ``texts``;
    entries are ``[]`` for blank texts or on failure. Identical texts are embedded once.
    """
    global _embed_sem
    if _embed_sem is None:
        _embed_sem = asyncio.Semaphore(_EMBED_CONCURRENCY)

    unique: list[str] = []
    seen: dict[str, int] = {}
    for t in texts:
        t = (t or "").strip()
        if t and t not in seen:
            seen[t] = len(unique)
            unique.append(t)
    if not unique:
        return [[] for _ in texts]

    async def run(batch: list[str]) -> list[list[float]]:
        async with _embed_sem:  # type: ignore[union-attr]
            try:
                out = await asyncio.wait_for(asyncio.to_thread(_embed_batch_sync, batch, task_type), _EMBED_TIMEOUT_S)
            except asyncio.TimeoutError:
                log.warning("Embedding batch timed out after %.0fs; continuing without vectors", _EMBED_TIMEOUT_S)
                out = []
            return out if len(out) == len(batch) else [[] for _ in batch]

    batches = [unique[i:i + _BATCH_SIZE] for i in range(0, len(unique), _BATCH_SIZE)]
    results = await asyncio.gather(*(run(b) for b in batches))
    flat = [v for chunk in results for v in chunk]
    return [flat[seen[(t or "").strip()]] if (t or "").strip() else [] for t in texts]


async def embed_text(text: str, task_type: str = "retrieval_document") -> list[float]:
    """Single-text embedding. Query vectors are cached (LRU)."""
    text = (text or "").strip()
    if not text:
        return []
    cacheable = task_type == "retrieval_query"
    key = (task_type, hashlib.sha1(text.encode()).hexdigest())
    if cacheable and key in _query_cache:
        _query_cache.move_to_end(key)
        return _query_cache[key]
    vec = (await embed_texts([text], task_type))[0]
    if cacheable and vec:
        _query_cache[key] = vec
        while len(_query_cache) > _QUERY_CACHE_SIZE:
            _query_cache.popitem(last=False)
    return vec


def clear_cache() -> None:
    _query_cache.clear()


def candidate_field_texts(candidate: dict) -> dict[str, str]:
    """The four independently-embedded views of a candidate (never flattened into one blob)."""
    role = " ".join([candidate.get("title", ""), candidate.get("summary", "")]).strip()
    projects = " ".join(candidate.get("projects", [])).strip()
    skills = ", ".join(candidate.get("skills", [])).strip()
    full = " ".join([role, projects, candidate.get("education", ""), skills]).strip()
    return {"current_role": role, "projects": projects, "skills": skills, "full": full}


async def embed_candidates(candidates: Sequence[dict]) -> list[dict[str, list[float]]]:
    """Embed every field of every candidate in as few API calls as possible."""
    views = [candidate_field_texts(c) for c in candidates]
    names = list(views[0]) if views else []
    flat = [v[n] for v in views for n in names]
    vecs = await embed_texts(flat, "retrieval_document")
    out: list[dict[str, list[float]]] = []
    for i in range(len(views)):
        out.append({n: vecs[i * len(names) + j] for j, n in enumerate(names)})
    return out


async def embed_candidate_fields(candidate: dict) -> dict[str, list[float]]:
    """Back-compat wrapper for single-candidate callers."""
    return (await embed_candidates([candidate]))[0]
