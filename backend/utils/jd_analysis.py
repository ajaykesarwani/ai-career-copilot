"""
Job-description / query analysis and per-candidate skill coverage — deterministic, no LLM.

A recruiter's JD is mostly prose. Using all 6,000 characters as a BM25 query dilutes the signal
with generic words, and gives no notion of *required* vs *nice-to-have*. This module extracts
the structured part cheaply:

  JD text ──▶ must-have skills · nice-to-have skills · minimum years
  candidate ─▶ skills they *demonstrate* (title / summary / projects) vs merely *list*

and scores coverage, which becomes (a) a retrieval signal, (b) the matched/missing chips in the
UI, and (c) grounded facts handed to the LLM reranker so it does not have to rediscover them.

Vocabulary = a seed list of common technical skills ∪ every skill seen in the uploaded pool, so
the analysis works for any domain that appears in the data and can still report a missing
skill that no candidate has (e.g. "Salesforce").
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from utils.candidate_index import SKILL_ALIASES, _TOKEN_RE, implied_skills, normalize_skill, stem

_SINGLE_WORD_SKILLS = """
python java javascript typescript golang rust ruby php kotlin swift scala sql bash c++ c# r
react angular vue next.js node.js express django flask fastapi spring .net graphql grpc
html css tailwind redux webpack vite jest cypress playwright
aws azure docker kubernetes terraform ansible helm argocd jenkins linux
postgresql mysql mongodb redis elasticsearch opensearch kafka rabbitmq snowflake bigquery spark airflow dbt
llm rag langchain langgraph pytorch tensorflow scikit-learn pandas numpy embeddings mlops
pgvector qdrant pinecone salesforce apex soql visualforce hubspot zapier ats crm
etl microservices oauth agile scrum jira figma excel tableau forecasting
""".split()

_MULTI_WORD_SKILLS = (
    "google cloud", "github actions", "ci/cd", "rest api", "machine learning", "deep learning",
    "natural language processing", "computer vision", "hugging face", "prompt engineering", "vector database",
    "fine-tuning", "chrome extension", "manifest v3", "web scraping", "data pipeline", "data engineering",
    "search indexing", "deduplication", "unit testing", "system design", "api design", "product management",
    "financial modeling", "power bi", "fp&a", "talent acquisition", "hr tech", "recruitment", "sourcing", "dcf",
    "salesforce development", "browser extension", "data enrichment", "web development", "full stack",
)

SEED_SKILLS: frozenset[str] = frozenset(normalize_skill(s) for s in (*_SINGLE_WORD_SKILLS, *_MULTI_WORD_SKILLS))

# Words that are also ordinary English: only treated as skills when written unambiguously.
_AMBIGUOUS = frozenset({"go", "r", "c", "swift", "spring", "express", "rust", "ruby", "agents", "lightning", "search", "security", "testing"})

_NICE_MARKER_RE = re.compile(
    r"(nice[- ]to[- ]haves?|good[- ]to[- ]haves?|preferred(?: qualifications| skills)?|bonus(?: points)?|"
    r"a plus\b|desirable|optional|advantageous)",
    re.IGNORECASE,
)
_YEARS_RE = re.compile(r"(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b(?!\s*(?:old|ago))", re.IGNORECASE)
_MAX_NGRAM = 3


@dataclass(frozen=True)
class Requirements:
    must: tuple[str, ...] = ()
    nice: tuple[str, ...] = ()
    min_years: int = 0

    @property
    def empty(self) -> bool:
        return not (self.must or self.nice)

    def as_dict(self) -> dict:
        return {"must_have": list(self.must), "nice_to_have": list(self.nice), "min_years": self.min_years}


@dataclass(frozen=True)
class Coverage:
    ratio: float = 0.0                       # 0..1, evidence-weighted
    matched_must: tuple[str, ...] = ()
    missing_must: tuple[str, ...] = ()
    matched_nice: tuple[str, ...] = ()
    claimed_only: tuple[str, ...] = ()       # matched, but only in the declared skills list


@dataclass(frozen=True)
class CandidateTerms:
    evidenced: frozenset[str] = frozenset()  # skill *keys* demonstrated in title / summary / projects
    claimed: frozenset[str] = frozenset()    # skill keys only listed under "skills"

    @property
    def all(self) -> frozenset[str]:
        return self.evidenced | self.claimed


def skill_key(skill: str) -> str:
    """Comparison key: alias-resolved and stemmed per word, so 'Chrome extensions' == 'chrome extension'."""
    return " ".join(stem(w) for w in normalize_skill(skill).split())


def build_vocab(candidates: Iterable[dict]) -> dict[str, str]:
    """``key -> display form``. Seed skills are inserted first, so their (singular) spelling is what is shown."""
    vocab: dict[str, str] = {}
    for skill in SEED_SKILLS:
        vocab.setdefault(skill_key(skill), skill)
    for c in candidates:
        for s in c.get("skills", []):
            norm = normalize_skill(s)
            if norm and len(norm.split()) <= _MAX_NGRAM and len(norm) <= 40:
                vocab.setdefault(skill_key(norm), norm)
    return vocab


def find_terms(text: str, vocab: Mapping[str, str]) -> list[str]:
    """Greedy longest-match scan for vocabulary skills in free text; returns display forms in order of appearance."""
    toks = [t.rstrip(".") for t in _TOKEN_RE.findall((text or "").lower())]
    found: list[str] = []
    i = 0
    while i < len(toks):
        hit = None
        for n in range(min(_MAX_NGRAM, len(toks) - i), 0, -1):
            raw = " ".join(toks[i:i + n])
            norm = normalize_skill(raw)
            display = vocab.get(skill_key(raw))
            # Ambiguous words ("go", "r", "spring") only count when written in an unambiguous
            # form that an alias rewrote (e.g. "golang" → "go"), never as plain prose.
            if display and (norm not in _AMBIGUOUS or raw != norm):
                hit = (display, n)
                break
        if hit:
            if hit[0] not in found:
                found.append(hit[0])
            i += hit[1]
        else:
            i += 1
    return found


def parse_requirements(query: str, vocab: Mapping[str, str], extra_must: Sequence[str] = ()) -> Requirements:
    """
    Split at the first nice-to-have marker: skills before it are required, after it are optional.
    ``extra_must`` (explicit UI filters) are always required.
    """
    text = query or ""
    m = _NICE_MARKER_RE.search(text)
    head, tail = (text[: m.start()], text[m.start():]) if m else (text, "")
    explicit = [vocab.get(skill_key(s), normalize_skill(s)) for s in extra_must if s.strip()]
    must = list(dict.fromkeys(explicit + find_terms(head, vocab)))
    must_keys = {skill_key(t) for t in must}
    nice = [t for t in find_terms(tail, vocab) if skill_key(t) not in must_keys]
    years = [int(y) for y in _YEARS_RE.findall(head or text) if 0 < int(y) <= 25]
    return Requirements(tuple(must), tuple(nice), max(years) if years else 0)


def candidate_terms(c: dict, vocab: Mapping[str, str]) -> CandidateTerms:
    declared = {skill_key(s) for s in c.get("skills", []) if isinstance(s, str) and s.strip()}
    evidence_text = " ".join([c.get("title", ""), c.get("summary", ""), " ".join(c.get("projects", []))])
    evidenced = {skill_key(t) for t in find_terms(evidence_text, vocab)}
    # Work that *implies* a skill demonstrates it (Next.js architecture ⇒ React) even if never named;
    # a declared framework implies its base skill only as a claim.
    evidenced |= {skill_key(t) for t in implied_skills(evidence_text)}
    declared |= {skill_key(t) for t in implied_skills(" ".join(c.get("skills", [])))}
    # A declared skill that also shows up in the evidence text is demonstrated, not just claimed.
    return CandidateTerms(frozenset(evidenced), frozenset(declared - evidenced))


# A skill that is only *listed* is weak evidence: résumés are self-reported and keyword-stuffed.
_CLAIMED_WEIGHT = 0.25


def coverage(terms: CandidateTerms, reqs: Requirements) -> Coverage:
    def weight(t: str) -> float:
        k = skill_key(t)
        return 1.0 if k in terms.evidenced else _CLAIMED_WEIGHT if k in terms.claimed else 0.0

    matched_must = tuple(t for t in reqs.must if weight(t))
    missing_must = tuple(t for t in reqs.must if not weight(t))
    matched_nice = tuple(t for t in reqs.nice if weight(t))
    must_ratio = sum(weight(t) for t in reqs.must) / len(reqs.must) if reqs.must else None
    nice_ratio = sum(weight(t) for t in reqs.nice) / len(reqs.nice) if reqs.nice else None
    if must_ratio is not None and nice_ratio is not None:
        ratio = 0.8 * must_ratio + 0.2 * nice_ratio
    else:
        ratio = must_ratio if must_ratio is not None else (nice_ratio or 0.0)
    claimed = tuple(t for t in (*matched_must, *matched_nice) if skill_key(t) in terms.claimed)
    return Coverage(round(ratio, 4), matched_must, missing_must, matched_nice, claimed)


def meets_must_have(terms: CandidateTerms, wanted: Sequence[str]) -> bool:
    """Hard filter: every explicitly requested skill must be present (listed or demonstrated)."""
    have = terms.all
    return all(skill_key(w) in have for w in wanted if w.strip())


__all__ = ["skill_key", "Requirements", "Coverage", "CandidateTerms", "build_vocab", "find_terms", "parse_requirements",
           "candidate_terms", "coverage", "meets_must_have", "SKILL_ALIASES"]
