# Architecture Decisions — Recruiter Search & Enrichment Platform

Concise trade-off record for the recruiter candidate search pipeline, deduplication layer, and TypeScript Chrome extension.

---

## 1. Two-Stage Retrieval (Lexical Pre-Filter + LLM Semantic Rerank)

- **Problem:** Sending every uploaded candidate directly to an LLM does not scale in cost, latency, or context size.
- **Options considered:**
  1. *LLM-only ranking over all candidates* — accurate for ≤25 resumes, breaks at hundreds/thousands.
  2. *Vector DB (pgvector / Qdrant / Pinecone) + embeddings* — ideal at 100k–1M records, adds infra and deployment overhead for an MVP.
  3. *Two-stage retrieval: zero-dep BM25-like lexical pre-filter → LLM semantic rerank* — fast, deterministic, easy to inspect, and directly mirrors production search pipelines.
- **Decision:** Implemented Option 3 in `backend/routers/recruiter.py` (`_lexical_prefilter` weighting `title` and `skills` 2×, followed by Gemini/Groq semantic reranking).
- **Scale path (toward ~1M records):** Swap `_lexical_prefilter` for OpenSearch/Postgres FTS + `pgvector` hybrid retrieval (top 200 → cross-encoder / reranker top 30 → LLM explanations for top 10), keeping the `/api/recruiter/rank` contract unchanged.

---

## 2. Deterministic + Fuzzy Deduplication at Ingestion

- **Problem:** Multi-source candidate ingestion produces duplicates (e.g., same candidate uploaded as PDF and DOCX, or pulled from LinkedIn + ATS).
- **Options considered:**
  1. *No dedup* — pollutes top-N results with duplicate entries.
  2. *LLM-based entity resolution* — slow and expensive per upload pair ($O(n^2)$ comparisons).
  3. *Deterministic keys + fuzzy fallback* — normalize skills via alias map (`js` → `javascript`, `k8s` → `kubernetes`), match by exact normalized `email`, then `linkedin_url`, then exact normalized `name` + skill Jaccard ≥ 0.6 (or matching `title`).
- **Decision:** Option 3. On collision, merge records keeping the richest summary/education, `max(years_exp)`, unioned skills/projects, and all contributing `source_files`.
- **Scale path:** Add phonetic/trigram blocking (e.g., Postgres `pg_trgm` or MinHash/LSH) so dedup remains near-linear across ~1M records.

---

## 3. Gemini Primary + Groq Fallback on Any Error

- **Problem:** Free-tier LLM APIs frequently hit 429 quota limits or transient failures during live recruiter workflows.
- **Options considered:**
  1. *Single provider with retries* — fails completely on quota exhaustion.
  2. *Multi-provider fallback on 429 only* — misses malformed JSON, timeouts, or 5xx errors.
  3. *Fallback to Groq on any Gemini exception* — keeps `/clarify` and `/rank` resilient and surfaces which `provider` answered in response `meta`.
- **Decision:** Option 3 (`_call_llm_json_with_groq_fallback`), returning `meta.provider` (`"gemini"` or `"groq"`) and `meta.latency_ms` for transparency.

---

## 4. Thin TypeScript Chrome Extension Calling Shared API

- **Problem:** Recruiters work inside browser tabs (job boards, ATS, LinkedIn) and need instant candidate matching without copy-pasting into a separate web app.
- **Options considered:**
  1. *Duplicate parsing/ranking logic inside the extension* — creates drift and exposes API keys in the browser.
  2. *Rewrite the entire web frontend in TypeScript* — high churn with little user-facing value for an MVP.
  3. *Standalone Manifest V3 TypeScript extension (`extension/`)* — extracts only selected/page JD text and posts to the existing `POST /api/recruiter/rank` endpoint (`mode: "jd"`, `top_n: 3`).
- **Decision:** Option 3. Keeps secrets and ranking logic centralized in the shared backend, matching a modular platform architecture.
