"""
Recruiter router — batch resume upload (with cleaning & deduplication),
query clarification, and 2-stage semantic ranking (lexical pre-filter + LLM rerank).
"""

import os
import re
import sys
import math
import json
import time
import uuid
import logging
import asyncio
from collections import Counter
from datetime import datetime
from typing import Any

log = logging.getLogger("recruiter")

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from fastapi import APIRouter, UploadFile, File, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from agents import ResumeParserAgent
from agents.base import _call_gemini, _call_groq
from utils.resume_parser import extract_text
from utils.guardrails import screen_text
from utils.embeddings import cosine_similarity, embed_text, embed_candidate_fields

router = APIRouter()

# In-memory store for uploaded candidate pool (reset on each new upload)
_candidates: list[dict[str, Any]] = []

_MAX_FILES = 100
_resume_parser = ResumeParserAgent()

# Common skill aliases normalized during ingestion & lexical indexing
_SKILL_ALIASES = {
    "js": "javascript",
    "ts": "typescript",
    "py": "python",
    "k8s": "kubernetes",
    "tf": "tensorflow",
    "postgres": "postgresql",
    "ml": "machine learning",
    "dl": "deep learning",
    "ai": "artificial intelligence",
    "nlp": "natural language processing",
    "gcp": "google cloud",
    "node": "node.js",
    "reactjs": "react",
    "nextjs": "next.js",
}

_STOP_WORDS = {
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for", "of",
    "with", "by", "from", "as", "is", "are", "was", "were", "be", "been", "this",
    "that", "we", "you", "our", "your", "will", "have", "has", "experience",
    "years", "year", "plus", "strong", "looking", "role", "candidate", "work",
    "working", "team", "ability", "required", "preferred", "skills", "good",
}

_CLARIFY_SYSTEM_PROMPT = """You are a senior technical recruiter assistant. A recruiter has typed a search query to find candidates. Your job is to:

Analyze the query for clarity and completeness.
If the query is VAGUE or MISSING critical details (e.g., no seniority level, no specific tech stack, no domain, no experience range, no project type), respond with 2-3 focused clarification questions to help narrow the search.
If the query is SPECIFIC and COMPLETE enough to search meaningfully, respond with a structured "enhanced query" that rewrites the recruiter's intent into a precise candidate profile. Include: required skills, nice-to-have skills, minimum experience, domain, seniority, key project types, and any soft requirements.
Respond ONLY in valid JSON:

If clarification needed: { "needs_clarification": true, "questions": ["question1", "question2"] }
If ready to search: { "needs_clarification": false, "enhanced_query": "Precise rewritten candidate profile as a single paragraph" }"""

_RANK_SYSTEM_PROMPT = """You are an expert technical recruiter with deep domain knowledge across ML/AI, Data Engineering, DevOps, Finance, Healthcare, Design, Product, Legal, Marketing, and more. You are ranking candidates for a specific role.

CRITICAL INSTRUCTIONS:
- Do NOT do keyword matching. Perform DEEP SEMANTIC analysis.
- Understand skill RELATIONSHIPS and IMPLICATIONS:
  - "PyTorch" implies deep learning and research capability
  - "Kubernetes" implies container orchestration, CI/CD, and cloud-native experience
  - "NLP" experience implies readiness for LLM/RAG/prompt engineering work
  - "AWS" + "Docker" implies production cloud deployment experience
  - "React" + "TypeScript" implies modern frontend engineering
  - "SQL" + "ETL" implies data pipeline and analytics capability
- Weight by RELEVANCE TO THE SPECIFIC ROLE:
  - A "Senior ML Engineer" role weights research experience, model deployment, and MLOps higher
  - A "Data Analyst" role weights SQL, visualization, and business acumen higher
  - A "DevOps Engineer" role weights CI/CD, infrastructure-as-code, and monitoring higher
- Consider EXPERIENCE DEPTH:
  - 7 years in the exact domain > 7 years in an adjacent domain > 3 years in the exact domain
  - Recent experience (last 2 years) matters more than older experience
- Consider PROJECT RELEVANCE:
  - A candidate who BUILT a "real-time NLP pipeline" is a stronger match for an NLP role than one who just lists "NLP" as a skill
  - Production projects > academic/hobby projects
- PENALIZE heavily if the candidate's domain is completely unrelated to the query

For EACH candidate, provide:
- score: integer 0-100
- reasoning: A 2-3 sentence explanation covering:
  (a) WHY this candidate fits — cite specific skills, projects, or experience that semantically align with the role
  (b) What makes them stand out OR what gap exists
  (c) A relative comparison hint (e.g., "Stronger than #2 due to direct LLM project experience" or "Gap: no cloud deployment experience")

Return a JSON array of ALL candidates sorted by score descending."""


class ClarifyRequest(BaseModel):
    query: str


class RankRequest(BaseModel):
    query: str
    top_n: int = Field(default=10, ge=1, le=20)
    mode: str = Field(default="query")  # "query" | "jd"
    ranker_mode: str = Field(default="llm")  # "llm" | "hybrid_no_llm"
    pre_filter_k: int = Field(default=20, ge=1, le=50)


# ── Cleaning & Deduplication helpers ──────────────────────────────────────────

def _normalize_text(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def _normalize_skill(skill: str) -> str:
    cleaned = _normalize_text(skill).rstrip("*")
    return _SKILL_ALIASES.get(cleaned, cleaned)


def _normalize_skills(skills: Any) -> list[str]:
    if not isinstance(skills, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for s in skills:
        if not isinstance(s, str):
            continue
        norm = _normalize_skill(s)
        if norm and norm not in seen:
            seen.add(norm)
            out.append(s.strip().rstrip("*") if norm == _normalize_text(s).rstrip("*") else norm)
    return out


def _normalize_projects(projects: Any) -> list[str]:
    if not isinstance(projects, list):
        return []
    normalized: list[str] = []
    for p in projects:
        if isinstance(p, str) and p.strip():
            normalized.append(p.strip())
        elif isinstance(p, dict):
            title = (p.get("title") or "").strip()
            desc = (p.get("description") or "").strip()
            combined = f"{title} — {desc}" if title and desc else title or desc
            if combined:
                normalized.append(combined)
    return normalized


def _normalize_education(education: Any) -> str:
    if isinstance(education, list):
        parts: list[str] = []
        for e in education:
            if isinstance(e, dict):
                inst = (e.get("institution") or "").strip()
                degree = (e.get("degree") or "").strip()
                years = (e.get("years") or e.get("dates") or "").strip()
                line = ", ".join(x for x in [degree, inst, years] if x)
                if line:
                    parts.append(line)
            elif isinstance(e, str) and e.strip():
                parts.append(e.strip())
        return " | ".join(parts)
    if isinstance(education, str):
        return education
    return ""


def _skill_jaccard(skills_a: list[str], skills_b: list[str]) -> float:
    set_a = {_normalize_skill(s) for s in skills_a if s}
    set_b = {_normalize_skill(s) for s in skills_b if s}
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


def _is_duplicate(a: dict[str, Any], b: dict[str, Any]) -> bool:
    email_a, email_b = _normalize_text(a.get("email", "")), _normalize_text(b.get("email", ""))
    if email_a and email_b and email_a == email_b:
        return True

    li_a = _normalize_text(a.get("linkedin_url", "")).rstrip("/")
    li_b = _normalize_text(b.get("linkedin_url", "")).rstrip("/")
    if li_a and li_b and li_a == li_b:
        return True

    name_a, name_b = _normalize_text(a.get("name", "")), _normalize_text(b.get("name", ""))
    if name_a and name_b and name_a == name_b:
        if _skill_jaccard(a.get("skills", []), b.get("skills", [])) >= 0.6:
            return True
        title_a, title_b = _normalize_text(a.get("title", "")), _normalize_text(b.get("title", ""))
        if title_a and title_b and title_a == title_b:
            return True

    return False


def _merge_candidate(existing: dict[str, Any], incoming: dict[str, Any]) -> None:
    """Merge duplicate candidate record into `existing`, keeping the richest fields."""
    if len(incoming.get("summary", "")) > len(existing.get("summary", "")):
        existing["summary"] = incoming["summary"]
    if len(incoming.get("education", "")) > len(existing.get("education", "")):
        existing["education"] = incoming["education"]
    if not existing.get("title") and incoming.get("title"):
        existing["title"] = incoming["title"]
    if not existing.get("email") and incoming.get("email"):
        existing["email"] = incoming["email"]
    if not existing.get("linkedin_url") and incoming.get("linkedin_url"):
        existing["linkedin_url"] = incoming["linkedin_url"]

    existing["years_exp"] = max(existing.get("years_exp", 0), incoming.get("years_exp", 0))

    # Union skills (normalized dedup)
    existing["skills"] = _normalize_skills(existing.get("skills", []) + incoming.get("skills", []))

    # Union projects
    seen_proj = {_normalize_text(p) for p in existing.get("projects", [])}
    for p in incoming.get("projects", []):
        if _normalize_text(p) not in seen_proj:
            existing.setdefault("projects", []).append(p)
            seen_proj.add(_normalize_text(p))

    # Track all contributing source filenames
    sources = existing.setdefault("source_files", [existing.get("source_file", "")])
    for sf in incoming.get("source_files", [incoming.get("source_file", "")]):
        if sf and sf not in sources:
            sources.append(sf)


def _deduplicate_candidates(raw_list: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    unique: list[dict[str, Any]] = []
    merged_count = 0
    for cand in raw_list:
        matched = next((u for u in unique if _is_duplicate(u, cand)), None)
        if matched is not None:
            _merge_candidate(matched, cand)
            merged_count += 1
        else:
            unique.append(cand)
    return unique, merged_count


# ── Structured Role History & Recency Helpers (no LLM, no parser changes) ─────

_YEAR_RANGE_RE = re.compile(
    r"\b((?:19|20)\d{2})\s*(?:[-–—]|to)\s*((?:19|20)\d{2}|present|current|now)\b",
    re.IGNORECASE,
)

_NEGATIVE_SIGNAL_PATTERNS = [
    re.compile(r"\bno coding involved\b", re.IGNORECASE),
    re.compile(r"\bno hands[- ]on\b", re.IGNORECASE),
    re.compile(r"\bnon[- ]technical\b", re.IGNORECASE),
    re.compile(r"\bpeople management only\b", re.IGNORECASE),
    re.compile(r"\bno longer cod(?:e|ing)\b", re.IGNORECASE),
]

_HANDS_ON_QUERY_HINTS = {
    "developer", "engineer", "architect", "programmer", "coder",
    "frontend", "backend", "fullstack", "devops", "sre", "analyst",
    "scientist", "react", "python", "java", "typescript", "javascript",
    "kubernetes", "terraform", "sql", "modeling",
}


def _extract_roles_heuristic(raw_text: str) -> list[dict[str, Any]]:
    """
    Lightweight date-range extraction from raw resume text so recency decay
    can run without modifying backend/agents/resume_parser.py.
    """
    current_year = datetime.utcnow().year
    roles: list[dict[str, Any]] = []
    for m in _YEAR_RANGE_RE.finditer(raw_text or ""):
        start_year = int(m.group(1))
        end_raw = m.group(2).lower()
        is_current = end_raw in ("present", "current", "now")
        end_year = current_year if is_current else int(end_raw)
        if end_year < start_year or end_year > current_year + 1:
            continue
        snippet_start = max(0, m.start() - 80)
        snippet_end = min(len(raw_text), m.end() + 180)
        roles.append({
            "start_year": start_year,
            "end_year": end_year,
            "is_current": is_current,
            "text": re.sub(r"\s+", " ", raw_text[snippet_start:snippet_end]).strip(),
        })
    roles.sort(key=lambda r: (r["is_current"], r["end_year"]), reverse=True)
    return roles[:6]


def _recency_multiplier(roles: list[dict[str, Any]], half_life_years: float = 3.5) -> float:
    """
    Exponential recency decay based on the most recent extracted role end year.
    Returns 1.0 if a role is current or dates are unavailable.
    """
    if not roles:
        return 1.0
    most_recent = roles[0]
    if most_recent.get("is_current"):
        return 1.0
    current_year = datetime.utcnow().year
    years_ago = max(0, current_year - int(most_recent.get("end_year", current_year)))
    lam = math.log(2.0) / max(half_life_years, 0.5)
    return math.exp(-lam * years_ago)


def _negative_signal_penalty(query: str, candidate: dict[str, Any]) -> tuple[float, list[str]]:
    """
    Domain-agnostic penalty when a candidate explicitly states they do not perform
    hands-on execution and the query asks for a practitioner.
    """
    q_tokens = set(_tokenize(query))
    if not (q_tokens & _HANDS_ON_QUERY_HINTS):
        return 0.0, []

    evidence_text = " ".join([
        candidate.get("title", ""),
        candidate.get("summary", ""),
        candidate.get("raw_text", ""),
    ])
    hits = [p.pattern.replace(r"\b", "").replace("[- ]", " ").replace("(?:e|ing)", "ing")
            for p in _NEGATIVE_SIGNAL_PATTERNS if p.search(evidence_text)]
    if not hits:
        return 0.0, []
    # Cap penalty so unrelated high-scoring profiles drop cleanly below practitioners
    return min(0.45, 0.35 + 0.05 * (len(hits) - 1)), hits


# ── Stage 1 Lexical Pre-Filter (BM25-like, evidence-over-claims weighted) ─────

def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9+#.]{2,}", (text or "").lower())
    return [_SKILL_ALIASES.get(t, t) for t in tokens if t not in _STOP_WORDS]


def _bm25_scores(query: str, candidates: list[dict[str, Any]]) -> list[float]:
    """
    Fast Stage 1 lexical retrieval over indexed candidate fields.
    Evidence-over-claims weighting: title/summary/projects (2x) > self-reported skills (1x).
    """
    if not candidates:
        return []
    q_tokens = set(_tokenize(query))
    if not q_tokens:
        return [0.0] * len(candidates)

    docs: list[Counter[str]] = []
    doc_lens: list[int] = []
    for c in candidates:
        weighted_text = " ".join([
            c.get("title", ""), c.get("title", ""),
            c.get("summary", ""), c.get("summary", ""),
            " ".join(c.get("projects", [])), " ".join(c.get("projects", [])),
            c.get("education", ""),
            " ".join(c.get("skills", [])),  # 1x: self-reported skills carry lower weight
        ])
        toks = _tokenize(weighted_text)
        docs.append(Counter(toks))
        doc_lens.append(len(toks) or 1)

    n_docs = len(candidates)
    avgdl = sum(doc_lens) / n_docs
    k1, b = 1.5, 0.75

    idf: dict[str, float] = {}
    for term in q_tokens:
        df = sum(1 for d in docs if term in d)
        idf[term] = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)

    scores: list[float] = []
    for idx, counts in enumerate(docs):
        dl = doc_lens[idx]
        score = 0.0
        for term in q_tokens:
            tf = counts.get(term, 0)
            if tf == 0:
                continue
            denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
            score += idf[term] * ((tf * (k1 + 1.0)) / denom)
        scores.append(score)
    return scores


def _lexical_prefilter(query: str, candidates: list[dict[str, Any]], k: int) -> list[dict[str, Any]]:
    if len(candidates) <= k:
        return list(candidates)
    scores = _bm25_scores(query, candidates)
    order = sorted(range(len(candidates)), key=lambda i: -scores[i])
    return [candidates[i] for i in order[:k]]


def _rrf_fuse(rankings: list[list[int]], k: int = 60) -> dict[int, float]:
    """Reciprocal Rank Fusion — scale-independent fusion of BM25 and dense cosine lists."""
    fused: dict[int, float] = {}
    for ranked_indices in rankings:
        for rank, idx in enumerate(ranked_indices):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (k + rank + 1)
    return fused


def _hybrid_rank_no_llm(
    query: str,
    candidates: list[dict[str, Any]],
    top_n: int,
    query_vec: list[float] | None = None,
) -> list[dict[str, Any]]:
    """
    Domain-agnostic, zero-LLM candidate ranking:
      BM25 (evidence > skills) + multi-field cosine similarity fused with RRF,
      adjusted by recency decay and negative-signal penalty.
    """
    n = len(candidates)
    if n == 0:
        return []

    bm25 = _bm25_scores(query, candidates)
    bm25_order = sorted(range(n), key=lambda i: -bm25[i])

    has_vectors = bool(query_vec) and any(
        (c.get("embeddings") or {}).get("full") for c in candidates
    )

    field_sims: list[dict[str, float]] = []
    vec_combined: list[float] = []
    for c in candidates:
        embs = c.get("embeddings") or {}
        if has_vectors:
            s_cur = max(0.0, cosine_similarity(query_vec or [], embs.get("current_role") or []))
            s_proj = max(0.0, cosine_similarity(query_vec or [], embs.get("projects") or []))
            s_skill = max(0.0, cosine_similarity(query_vec or [], embs.get("skills") or []))
            s_full = max(0.0, cosine_similarity(query_vec or [], embs.get("full") or []))
            # Evidence-first weighting: current role & projects > skills list
            weighted = 0.45 * s_cur + 0.25 * s_proj + 0.20 * s_full + 0.10 * s_skill
        else:
            s_cur = s_proj = s_skill = s_full = weighted = 0.0
        field_sims.append({"current": s_cur, "projects": s_proj, "skills": s_skill, "full": s_full})
        vec_combined.append(weighted)

    vec_order = sorted(range(n), key=lambda i: -vec_combined[i]) if has_vectors else []
    rrf = _rrf_fuse([bm25_order] + ([vec_order] if has_vectors else []))
    max_rrf = max(rrf.values()) if rrf else 1.0
    max_bm25 = max(bm25) if bm25 else 1.0

    scored_rows: list[tuple[float, dict[str, Any]]] = []
    for i, c in enumerate(candidates):
        rrf_norm = rrf.get(i, 0.0) / max_rrf if max_rrf > 0 else 0.0
        # Soft saturation avoids inflating a weak #1 BM25 hit (e.g. 4.66) to 100/100
        bm25_abs = bm25[i] / (bm25[i] + 3.0) if bm25[i] > 0 else 0.0
        base = (
            (0.65 * vec_combined[i] + 0.35 * rrf_norm)
            if has_vectors
            else (0.75 * bm25_abs + 0.25 * rrf_norm)
        )

        recency = _recency_multiplier(c.get("roles") or [])
        penalty, neg_hits = _negative_signal_penalty(query, c)
        final_raw = max(0.0, base * (0.5 + 0.5 * recency) - penalty)
        score = max(0, min(100, int(round(final_raw * 100))))

        # Build concise explainable reasoning (no LLM needed)
        reasons: list[str] = []
        if has_vectors:
            reasons.append(
                f"Hybrid BM25 + cosine match (role {field_sims[i]['current']:.2f}, "
                f"projects {field_sims[i]['projects']:.2f}, skills {field_sims[i]['skills']:.2f})."
            )
        else:
            reasons.append(f"Lexical BM25 evidence match (score {bm25[i]:.2f}, embeddings unavailable).")
        if recency < 0.99:
            reasons.append(f"Recency decay applied ({recency:.2f}x based on most recent role end date).")
        if neg_hits:
            reasons.append("Penalized for explicit non-hands-on signal in profile.")
        if c.get("source_files") and len(c["source_files"]) > 1:
            reasons.append(f"Merged from {len(c['source_files'])} duplicate files.")

        scored_rows.append((final_raw, {
            "id": c["id"],
            "name": c["name"],
            "title": c["title"],
            "skills": c["skills"],
            "years_exp": c["years_exp"],
            "source_file": c.get("source_file", ""),
            "source_files": c.get("source_files", []),
            "score": score,
            "reasoning": " ".join(reasons),
        }))

    scored_rows.sort(key=lambda x: -x[0])
    return [row for _, row in scored_rows[:top_n]]


# ── LLM Helpers (Gemini primary, Groq fallback on ANY error) ──────────────────

def _parse_json_response(raw: str) -> Any:
    """Strip markdown fences and parse a JSON object or array from LLM output."""
    cleaned = re.sub(r"```(?:json)?|```", "", raw or "").strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r"(\[.*\]|\{.*\})", cleaned, re.DOTALL)
        if m:
            return json.loads(m.group())
        raise


async def _call_llm_json_with_groq_fallback(
    system_prompt: str,
    user_content: str,
    max_tokens: int = 2000,
) -> tuple[Any, str]:
    """Call Gemini; on ANY exception, fall back to Groq with the same prompt."""
    messages = [{"role": "user", "content": user_content}]
    try:
        raw = await _call_gemini(messages, max_tokens=max_tokens, system=system_prompt)
        return _parse_json_response(raw), "gemini"
    except Exception as gemini_err:
        log.warning("Gemini call failed, falling back to Groq: %s", gemini_err)
        try:
            raw = await _call_groq(messages, max_tokens=max_tokens, system=system_prompt)
            return _parse_json_response(raw), "groq"
        except Exception as groq_err:
            log.error("Groq fallback also failed: %s", groq_err)
            raise RuntimeError(f"Gemini error: {gemini_err} | Groq error: {groq_err}") from groq_err


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/upload")
async def upload_resumes(files: list[UploadFile] = File(...)):
    """
    Upload 1–100 resumes (PDF, DOCX, or TXT), extract & normalize structured data,
    deduplicate overlapping candidates, and replace the in-memory candidate pool.
    """
    global _candidates

    if not files:
        raise HTTPException(400, "No files provided")
    if len(files) > _MAX_FILES:
        raise HTTPException(400, f"Too many files — max {_MAX_FILES} per upload")

    max_mb = int(os.getenv("MAX_UPLOAD_MB", 10))
    max_bytes = max_mb * 1024 * 1024

    parsed_candidates: list[dict[str, Any]] = []

    for file in files:
        content = await file.read()
        if len(content) > max_bytes:
            raise HTTPException(413, f"File '{file.filename}' too large — max {max_mb}MB")

        fname = file.filename or "resume.pdf"
        extraction = await asyncio.to_thread(extract_text, content, fname)
        raw_text = extraction.get("text", "")

        if not raw_text.strip():
            raise HTTPException(
                422,
                f"Could not extract text from '{fname}'. "
                "Try a text-based PDF, a DOCX, or paste as .txt.",
            )

        guard = screen_text(raw_text, source="recruiter_upload")
        if not guard.safe:
            raw_text = "[Content flagged as potentially unsafe and excluded from parsing.]"

        try:
            parsed = await _resume_parser.parse(raw_text)
        except Exception as e:
            raise HTTPException(500, f"Resume parsing failed for '{fname}': {e}")

        try:
            years_exp = int(parsed.get("years_exp", 0) or 0)
        except (TypeError, ValueError):
            years_exp = 0

        source_file = file.filename or fname
        candidate = {
            "id": f"c_{uuid.uuid4().hex[:8]}",
            "filename": fname,
            "source_file": source_file,
            "source_files": [source_file],
            "name": (parsed.get("name") or "").strip(),
            "title": (parsed.get("title") or "").strip(),
            "email": (parsed.get("email") or "").strip(),
            "linkedin_url": (parsed.get("linkedin_url") or "").strip(),
            "skills": _normalize_skills(parsed.get("skills")),
            "years_exp": years_exp,
            "education": _normalize_education(parsed.get("education")),
            "summary": (parsed.get("summary") or "").strip(),
            "projects": _normalize_projects(parsed.get("top_projects")),
            "roles": _extract_roles_heuristic(raw_text),
            "raw_text": raw_text[:4000],
        }
        parsed_candidates.append(candidate)

    raw_count = len(parsed_candidates)
    unique_candidates, duplicates_merged = _deduplicate_candidates(parsed_candidates)

    # Pre-compute multi-field dense embeddings once per unique candidate (graceful no-op if unavailable)
    vectors = await asyncio.gather(*(embed_candidate_fields(c) for c in unique_candidates))
    for cand, vecs in zip(unique_candidates, vectors):
        cand["embeddings"] = vecs

    _candidates = unique_candidates

    return {
        "count": len(_candidates),
        "raw_count": raw_count,
        "duplicates_merged": duplicates_merged,
        "candidates": [
            {
                "id": c["id"],
                "name": c["name"],
                "title": c["title"],
                "skills": c["skills"],
                "years_exp": c["years_exp"],
                "source_file": c.get("source_file", ""),
                "source_files": c.get("source_files", []),
            }
            for c in _candidates
        ],
    }


@router.post("/clarify")
async def clarify_query(req: ClarifyRequest):
    """
    Analyze a recruiter's search query. Returns clarification questions if the
    query is vague, or an enhanced structured candidate profile query if ready.
    Uses Gemini; on 429 or any error, falls back to Groq.
    """
    query = (req.query or "").strip()
    if not query:
        raise HTTPException(400, "Query cannot be empty")

    try:
        result, _ = await _call_llm_json_with_groq_fallback(
            _CLARIFY_SYSTEM_PROMPT,
            query,
            max_tokens=800,
        )
    except Exception as e:
        raise HTTPException(500, f"Query clarification failed: {e}")

    if not isinstance(result, dict):
        raise HTTPException(500, "Unexpected response format from model")

    if result.get("needs_clarification"):
        questions = result.get("questions") or []
        return {
            "needs_clarification": True,
            "questions": [str(q) for q in questions if q][:3],
        }

    return {
        "needs_clarification": False,
        "enhanced_query": str(result.get("enhanced_query") or query).strip(),
    }


@router.post("/rank")
async def rank_candidates(req: RankRequest):
    """
    2-stage candidate ranking:
      Stage 1: Fast BM25-like lexical pre-filter over indexed fields.
      Stage 2: Deep semantic LLM rerank (Gemini primary, Groq fallback on any error).
    """
    if not _candidates:
        return JSONResponse(status_code=400, content={"error": "Upload resumes first"})

    query = (req.query or "").strip()
    if not query:
        return JSONResponse(status_code=400, content={"error": "Query cannot be empty"})

    t0 = time.monotonic()
    top_n = max(1, min(int(req.top_n or 10), 20))
    mode = "jd" if (req.mode or "").lower() == "jd" else "query"
    ranker_mode = "hybrid_no_llm" if (req.ranker_mode or "").lower() == "hybrid_no_llm" else "llm"
    pre_filter_k = max(top_n, min(int(req.pre_filter_k or 20), 50))

    # Non-LLM domain-agnostic Hybrid BM25 + Multi-Field Cosine + RRF mode
    if ranker_mode == "hybrid_no_llm":
        query_vec = await embed_text(query, task_type="retrieval_query")
        ranked = _hybrid_rank_no_llm(query, _candidates, top_n, query_vec=query_vec)
        latency_ms = int((time.monotonic() - t0) * 1000)
        return {
            "results": ranked,
            "meta": {
                "total_indexed": len(_candidates),
                "pre_filtered": len(_candidates),
                "reranked": len(ranked),
                "provider": "hybrid_bm25_cosine" if query_vec else "hybrid_bm25_only",
                "latency_ms": latency_ms,
                "mode": mode,
                "ranker_mode": ranker_mode,
            },
        }

    # Stage 1: lexical pre-filter
    shortlist = _lexical_prefilter(query, _candidates, pre_filter_k)

    candidate_payload = [
        {
            "id": c["id"],
            "name": c["name"],
            "title": c["title"],
            "skills": c["skills"],
            "years_exp": c["years_exp"],
            "education": c.get("education", ""),
            "summary": c.get("summary", ""),
            "projects": c.get("projects", []),
        }
        for c in shortlist
    ]

    label = "FULL JOB DESCRIPTION" if mode == "jd" else "ROLE / SEARCH QUERY"
    user_content = (
        f"{label}:\n{query}\n\n"
        f"CANDIDATES ({len(candidate_payload)} total):\n"
        f"{json.dumps(candidate_payload, indent=2)}\n\n"
        "Return ONLY a valid JSON array of ALL candidates sorted by score descending, "
        'each item shaped as: { "id": "...", "score": 92, "reasoning": "..." }.'
    )

    try:
        rankings_raw, provider = await _call_llm_json_with_groq_fallback(
            _RANK_SYSTEM_PROMPT,
            user_content,
            max_tokens=4096,
        )
        # Accept either a bare JSON array or a wrapper object like {"candidates": [...]}
        if isinstance(rankings_raw, dict):
            rankings = next(
                (v for v in rankings_raw.values() if isinstance(v, list)),
                None,
            )
        else:
            rankings = rankings_raw
        if not isinstance(rankings, list):
            raise ValueError(f"Ranking response was not a JSON array: {type(rankings_raw).__name__}")
    except Exception as e:
        log.exception("Recruiter ranking failed")
        return JSONResponse(
            status_code=500,
            content={"error": f"AI ranking failed. Try again. ({e})"},
        )

    score_map: dict[str, dict[str, Any]] = {}
    for item in rankings:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id", ""))
        try:
            score = max(0, min(100, int(item.get("score", 0))))
        except (TypeError, ValueError):
            score = 0
        reasoning = str(item.get("reasoning") or "").strip()
        score_map[cid] = {"score": score, "reasoning": reasoning}

    merged = []
    for c in shortlist:
        match = score_map.get(str(c["id"]), {"score": 0, "reasoning": "Not scored by ranking model."})
        merged.append({
            "id": c["id"],
            "name": c["name"],
            "title": c["title"],
            "skills": c["skills"],
            "years_exp": c["years_exp"],
            "source_file": c.get("source_file", ""),
            "source_files": c.get("source_files", []),
            "score": match["score"],
            "reasoning": match["reasoning"],
        })

    merged.sort(key=lambda x: x["score"], reverse=True)
    latency_ms = int((time.monotonic() - t0) * 1000)

    return {
        "results": merged[:top_n],
        "meta": {
            "total_indexed": len(_candidates),
            "pre_filtered": len(shortlist),
            "reranked": len(merged[:top_n]),
            "provider": provider,
            "latency_ms": latency_ms,
            "mode": mode,
        },
    }
