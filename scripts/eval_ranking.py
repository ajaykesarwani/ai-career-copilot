"""
Cross-domain evaluation harness for the zero-LLM hybrid ranking logic.
Zero external dependencies — runs directly with: python scripts/eval_ranking.py

Tests 3 keyword-trap scenarios across distinct domains:
  1. Frontend (John vs Sarah — the exact interview trap)
  2. Finance  (Mark vs Elena — FP&A / financial modeling)
  3. DevOps   (Tom vs Priya  — Kubernetes / platform engineering)
"""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import datetime
from typing import Any

# Pure-Python replicas of the core scoring functions from backend/routers/recruiter.py
# (kept self-contained so this script runs even in environments without FastAPI installed).

_STOP_WORDS = {
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for", "of",
    "with", "by", "from", "as", "is", "are", "was", "were", "be", "been", "this",
    "that", "we", "you", "our", "your", "will", "have", "has", "experience",
    "years", "year", "plus", "strong", "looking", "role", "candidate", "work",
    "working", "team", "ability", "required", "preferred", "skills", "good",
}

_NEGATIVE_PATTERNS = [
    re.compile(r"\bno coding involved\b", re.IGNORECASE),
    re.compile(r"\bno hands[- ]on\b", re.IGNORECASE),
    re.compile(r"\bnon[- ]technical\b", re.IGNORECASE),
    re.compile(r"\bpeople management only\b", re.IGNORECASE),
    re.compile(r"\bno accounting\b", re.IGNORECASE),
]

_HANDS_ON_HINTS = {
    "developer", "engineer", "architect", "frontend", "backend", "devops",
    "analyst", "react", "python", "kubernetes", "financial", "modeling",
}


def tokenize(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9+#.]{2,}", text.lower()) if t not in _STOP_WORDS]


def cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


def bm25_scores(query: str, candidates: list[dict[str, Any]]) -> list[float]:
    q_tokens = set(tokenize(query))
    docs = []
    lens = []
    for c in candidates:
        text = " ".join([
            c["title"], c["title"],
            c["summary"], c["summary"],
            " ".join(c["projects"]), " ".join(c["projects"]),
            " ".join(c["skills"]),  # 1x: lower trust than work history
        ])
        toks = tokenize(text)
        docs.append(Counter(toks))
        lens.append(len(toks) or 1)
    n = len(candidates)
    avgdl = sum(lens) / n
    idf = {t: math.log((n - sum(1 for d in docs if t in d) + 0.5) / (sum(1 for d in docs if t in d) + 0.5) + 1.0)
           for t in q_tokens}
    out = []
    for counts, dl in zip(docs, lens):
        s = 0.0
        for t in q_tokens:
            tf = counts.get(t, 0)
            if tf:
                s += idf[t] * ((tf * 2.5) / (tf + 1.5 * (0.25 + 0.75 * dl / avgdl)))
        out.append(s)
    return out


def rrf_fuse(rankings: list[list[int]], k: int = 60) -> dict[int, float]:
    fused: dict[int, float] = {}
    for r in rankings:
        for rank, idx in enumerate(r):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (k + rank + 1)
    return fused


def recency_multiplier(is_current: bool, end_year: int, half_life: float = 3.5) -> float:
    if is_current:
        return 1.0
    years_ago = max(0, datetime.utcnow().year - end_year)
    return math.exp(-(math.log(2.0) / half_life) * years_ago)


def negative_penalty(query: str, c: dict[str, Any]) -> float:
    if not (set(tokenize(query)) & _HANDS_ON_HINTS):
        return 0.0
    blob = " ".join([c["title"], c["summary"], " ".join(c["projects"])])
    return 0.35 if any(p.search(blob) for p in _NEGATIVE_PATTERNS) else 0.0


def rank_hybrid(query: str, query_vec: list[float], candidates: list[dict[str, Any]]) -> list[tuple[str, int]]:
    bm25 = bm25_scores(query, candidates)
    bm25_order = sorted(range(len(candidates)), key=lambda i: -bm25[i])
    vec_scores = [
        0.50 * cosine_sim(query_vec, c["vec_role"])
        + 0.35 * cosine_sim(query_vec, c["vec_projects"])
        + 0.15 * cosine_sim(query_vec, c["vec_skills"])
        for c in candidates
    ]
    vec_order = sorted(range(len(candidates)), key=lambda i: -vec_scores[i])
    rrf = rrf_fuse([bm25_order, vec_order])
    max_rrf = max(rrf.values()) or 1.0

    rows = []
    for i, c in enumerate(candidates):
        base = 0.65 * vec_scores[i] + 0.35 * (rrf[i] / max_rrf)
        rec = recency_multiplier(c["is_current"], c["end_year"])
        pen = negative_penalty(query, c)
        final = max(0.0, base * (0.5 + 0.5 * rec) - pen)
        rows.append((c["name"], int(round(final * 100))))
    rows.sort(key=lambda x: -x[1])
    return rows


# ── Cross-Domain Test Fixtures ────────────────────────────────────────────────
# Mock 4D semantic vectors: [frontend_eng, project_mgmt, finance_modeling, devops_platform]

TESTS = [
    {
        "domain": "Frontend (John vs Sarah)",
        "query": "React Developer",
        "query_vec": [1.0, 0.0, 0.0, 0.0],
        "expected_top": "Sarah",
        "candidates": [
            {
                "name": "John",
                "title": "Senior Project Manager",
                "summary": "Managing timelines for SaaS products. Agile ceremonies. No coding involved.",
                "projects": ["Backend Java maintenance (2015-2019)"],
                "skills": ["Agile", "Scrum", "Jira", "SQL", "React", "Python", "AWS", "Excel"],
                "is_current": True,
                "end_year": 2026,
                "vec_role": [0.05, 0.98, 0.0, 0.0],
                "vec_projects": [0.10, 0.20, 0.0, 0.20],
                "vec_skills": [0.45, 0.70, 0.05, 0.15],
            },
            {
                "name": "Sarah",
                "title": "Senior Frontend Engineer",
                "summary": "Architected customer portal. Migrated legacy monolith to Next.js. Mentoring on component lifecycle and hooks.",
                "projects": ["Next.js portal migration improving load times 40%"],
                "skills": ["JavaScript", "TypeScript", "HTML5", "CSS3", "Tailwind", "Git", "CI/CD"],
                "is_current": True,
                "end_year": 2026,
                "vec_role": [0.96, 0.10, 0.0, 0.15],
                "vec_projects": [0.95, 0.05, 0.0, 0.10],
                "vec_skills": [0.82, 0.0, 0.0, 0.20],
            },
        ],
    },
    {
        "domain": "Finance (Mark vs Elena)",
        "query": "Senior FP&A Analyst financial modeling",
        "query_vec": [0.0, 0.0, 1.0, 0.0],
        "expected_top": "Elena",
        "candidates": [
            {
                "name": "Mark",
                "title": "Sales Operations Manager",
                "summary": "CRM administration and pipeline reporting. No accounting or hands-on modeling.",
                "projects": ["Salesforce dashboard rollout"],
                "skills": ["Salesforce", "Excel", "Financial Modeling", "Slack"],
                "is_current": True,
                "end_year": 2026,
                "vec_role": [0.0, 0.85, 0.15, 0.0],
                "vec_projects": [0.0, 0.80, 0.10, 0.0],
                "vec_skills": [0.0, 0.40, 0.50, 0.0],
            },
            {
                "name": "Elena",
                "title": "Senior Finance Analyst",
                "summary": "Built 3-statement forecasts, DCF valuation, and quarterly variance analysis for SaaS ARR.",
                "projects": ["Automated annual budgeting and board deck model"],
                "skills": ["DCF", "LBO", "Forecasting", "SQL", "PowerBI"],
                "is_current": True,
                "end_year": 2026,
                "vec_role": [0.0, 0.10, 0.97, 0.0],
                "vec_projects": [0.0, 0.10, 0.95, 0.0],
                "vec_skills": [0.0, 0.0, 0.88, 0.0],
            },
        ],
    },
    {
        "domain": "DevOps (Tom vs Priya)",
        "query": "DevOps Engineer Kubernetes cloud infrastructure",
        "query_vec": [0.0, 0.0, 0.0, 1.0],
        "expected_top": "Priya",
        "candidates": [
            {
                "name": "Tom",
                "title": "IT Support Specialist",
                "summary": "Ticket triage, laptop provisioning, password resets. Non-technical escalation.",
                "projects": ["Office Wi-Fi refresh (2019)"],
                "skills": ["Windows", "Active Directory", "Kubernetes", "Jira"],
                "is_current": False,
                "end_year": 2019,
                "vec_role": [0.0, 0.50, 0.0, 0.15],
                "vec_projects": [0.0, 0.40, 0.0, 0.05],
                "vec_skills": [0.0, 0.30, 0.0, 0.45],
            },
            {
                "name": "Priya",
                "title": "Platform Engineer",
                "summary": "Designed multi-region EKS clusters with Terraform, Helm charts, and ArgoCD GitOps pipelines.",
                "projects": ["Zero-downtime container orchestration migration"],
                "skills": ["Terraform", "Helm", "EKS", "ArgoCD", "Prometheus", "CI/CD"],
                "is_current": True,
                "end_year": 2026,
                "vec_role": [0.0, 0.05, 0.0, 0.98],
                "vec_projects": [0.0, 0.05, 0.0, 0.96],
                "vec_skills": [0.0, 0.0, 0.0, 0.90],
            },
        ],
    },
]


def main() -> None:
    passed = 0
    for t in TESTS:
        ranked = rank_hybrid(t["query"], t["query_vec"], t["candidates"])
        top_name = ranked[0][0]
        ok = top_name == t["expected_top"]
        passed += int(ok)
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {t['domain']} -> {ranked} (expected #1: {t['expected_top']})")
    print(f"\nSummary: {passed}/{len(TESTS)} cross-domain keyword traps passed.")
    if passed != len(TESTS):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
