"""
Candidate search core — framework-free and side-effect-free so it can be unit
tested without FastAPI, an LLM, or network access.

Pipeline responsibilities
-------------------------
1. Normalisation  : skills (alias map), names (accent/order insensitive),
                    emails, LinkedIn URLs.
2. Deduplication  : *blocked* (hash-indexed) rather than all-pairs, so ingestion
                    stays ~O(n) instead of O(n²). Merge rules are deliberately
                    conservative: two different "John Smith, Software Engineer"
                    records must never be fused on name + title alone.
3. Lexical index  : an inverted-index BM25 built once per upload. Query cost is
                    proportional to the postings of the query terms, not to the
                    size of the pool.
4. Hybrid ranking : BM25 + multi-field cosine fused with Reciprocal Rank Fusion,
                    with recency decay and an explicit-negative-signal penalty.

Everything here operates on plain ``dict`` candidate records to keep the
persisted/serialised shape identical to what the API already returns.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

Candidate = dict[str, Any]

# ── Vocabulary ────────────────────────────────────────────────────────────────

SKILL_ALIASES: dict[str, str] = {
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
    "nodejs": "node.js",
    "reactjs": "react",
    "nextjs": "next.js",
    "golang": "go",
    # Job-title synonyms: a "React Developer" search must find a "Frontend Engineer".
    "developer": "engineer",
    "programmer": "engineer",
    "swe": "engineer",
}

# Evidence that implies a skill the résumé never spells out. A "Next.js architecture" or "component
# lifecycle and hooks" is React work; Apex/SOQL is Salesforce. Each rule: ALL trigger tokens must be
# present in the text. Plain data — extend it per domain; wrong entries only cost precision, never crash.
IMPLIED_SKILL_RULES: tuple[tuple[frozenset[str], str], ...] = tuple(
    (frozenset(trigger.split("+")), implied)
    for trigger, implied in (
        ("next.js", "react"), ("gatsby", "react"), ("remix", "react"), ("jsx", "react"), ("redux", "react"),
        ("hooks+component", "react"), ("nuxt", "vue"),
        ("helm", "kubernetes"), ("eks", "kubernetes"), ("gke", "kubernetes"), ("aks", "kubernetes"),
        ("django", "python"), ("flask", "python"), ("fastapi", "python"), ("pandas", "python"),
        ("apex", "salesforce"), ("soql", "salesforce"), ("visualforce", "salesforce"),
        ("langchain", "llm"), ("langgraph", "llm"), ("rag", "llm"),
        ("pytorch", "machine learning"), ("tensorflow", "machine learning"),
    )
)

STOP_WORDS: frozenset[str] = frozenset({
    "a", "an", "the", "and", "or", "but", "in", "on", "at", "to", "for", "of",
    "with", "by", "from", "as", "is", "are", "was", "were", "be", "been", "this",
    "that", "we", "you", "our", "your", "will", "have", "has", "experience",
    "years", "year", "plus", "strong", "looking", "role", "candidate", "work",
    "working", "team", "ability", "required", "preferred", "skills", "good",
})

# Matches word-ish tokens while keeping tech punctuation: c++, c#, node.js, .net
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+#.]*|\.net")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ── Normalisation ─────────────────────────────────────────────────────────────

def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def normalize_skill(skill: str) -> str:
    cleaned = normalize_text(skill).rstrip("*")
    return SKILL_ALIASES.get(cleaned, cleaned)


def normalize_skills(skills: Any) -> list[str]:
    """Dedupe skills by canonical form, preserving first-seen display casing."""
    if not isinstance(skills, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for raw in skills:
        if not isinstance(raw, str):
            continue
        canon = normalize_skill(raw)
        if not canon or canon in seen:
            continue
        seen.add(canon)
        display = raw.strip().rstrip("*").strip()
        # Keep the author's casing unless an alias rewrote the term.
        out.append(display if normalize_text(display) == canon else canon)
    return out


def normalize_projects(projects: Any) -> list[str]:
    if not isinstance(projects, list):
        return []
    out: list[str] = []
    for p in projects:
        if isinstance(p, str) and p.strip():
            out.append(p.strip())
        elif isinstance(p, dict):
            title = str(p.get("title") or "").strip()
            desc = str(p.get("description") or "").strip()
            combined = f"{title} — {desc}" if title and desc else title or desc
            if combined:
                out.append(combined)
    return out


def normalize_education(education: Any) -> str:
    if isinstance(education, str):
        return education.strip()
    if not isinstance(education, list):
        return ""
    parts: list[str] = []
    for e in education:
        if isinstance(e, dict):
            inst = str(e.get("institution") or "").strip()
            degree = str(e.get("degree") or "").strip()
            years = str(e.get("years") or e.get("dates") or "").strip()
            line = ", ".join(x for x in (degree, inst, years) if x)
            if line:
                parts.append(line)
        elif isinstance(e, str) and e.strip():
            parts.append(e.strip())
    return " | ".join(parts)


def coerce_years(value: Any) -> int:
    """'5', '5+', 'about 7 years', 5.0 → int. Anything unparseable → 0."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0, int(value))
    m = re.search(r"\d+", str(value or ""))
    return int(m.group()) if m else 0


def canonical_email(value: Any) -> str:
    return normalize_text(value)


def canonical_linkedin(value: Any) -> str:
    """linkedin.com/in/jane-doe/?utm=x  ≡  https://www.linkedin.com/in/jane-doe"""
    v = normalize_text(value)
    if not v:
        return ""
    v = re.sub(r"^https?://", "", v)
    v = re.sub(r"^(www|[a-z]{2})\.", "", v)
    v = v.split("?")[0].split("#")[0].rstrip("/")
    return v


def name_key(value: Any) -> str:
    """Order- and accent-insensitive name key: 'Smith, José' ≡ 'jose smith'."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    tokens = re.findall(r"[a-z0-9]+", text)
    return " ".join(sorted(tokens))


# ── Tokenisation ──────────────────────────────────────────────────────────────

def stem(token: str) -> str:
    """
    Deliberately tiny suffix stripper (forecasts/forecasting → forecast, models → model).
    Applied identically to documents and queries so only consistency matters, not linguistic
    correctness. Tokens with technical punctuation (c++, node.js, .net) are left alone.
    """
    if not token.isalnum() or len(token) <= 4:
        return token
    for suffix, min_stem in (("ing", 3), ("ed", 3), ("es", 3), ("s", 3)):
        if token.endswith(suffix) and not token.endswith("ss") and len(token) - len(suffix) >= min_stem:
            return token[: -len(suffix)]
    return token


def tokenize(text: str, *, stemmed: bool = False) -> list[str]:
    """
    Lower-case, keep tech punctuation (c++, c#, node.js), strip *trailing*
    sentence punctuation ('Python.' → 'python'), drop stop words, apply aliases.
    ``stemmed=True`` additionally conflates inflections — used by the BM25 index and its queries.
    """
    out: list[str] = []
    for tok in _TOKEN_RE.findall((text or "").lower()):
        tok = tok.rstrip(".")
        if len(tok) < 2 or tok in STOP_WORDS:
            continue
        tok = SKILL_ALIASES.get(tok, tok)
        out.append(stem(tok) if stemmed else tok)
    return out


# ── Deduplication ─────────────────────────────────────────────────────────────

def skill_jaccard(a: Iterable[str], b: Iterable[str]) -> float:
    set_a = {normalize_skill(s) for s in a if s}
    set_b = {normalize_skill(s) for s in b if s}
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


# Same-name records are merged when skills overlap this much…
_JACCARD_SAME_NAME = 0.6
# …or this much when both records carry *different* hard identifiers
# (could be one person with two emails, but could equally be two people).
_JACCARD_CONFLICTING_IDS = 0.85


def is_duplicate(a: Candidate, b: Candidate) -> bool:
    """
    Decision order (strongest evidence first):
      1. Same email or same LinkedIn profile            → duplicate.
      2. Different name                                 → not duplicate.
      3. Same name, both carry hard ids that disagree   → duplicate only if skills
         overlap very strongly AND titles agree.
      4. Same name, no conflicting ids                  → duplicate if skills overlap.

    Name + title equality *alone* is intentionally NOT sufficient: it is the
    single most common false-merge in real-world HR data.
    """
    email_a, email_b = canonical_email(a.get("email")), canonical_email(b.get("email"))
    if email_a and email_a == email_b:
        return True
    li_a, li_b = canonical_linkedin(a.get("linkedin_url")), canonical_linkedin(b.get("linkedin_url"))
    if li_a and li_a == li_b:
        return True

    key_a, key_b = name_key(a.get("name")), name_key(b.get("name"))
    if not key_a or key_a != key_b:
        return False

    overlap = skill_jaccard(a.get("skills", []), b.get("skills", []))
    ids_conflict = (email_a and email_b and email_a != email_b) or (li_a and li_b and li_a != li_b)
    if ids_conflict:
        same_title = normalize_text(a.get("title")) == normalize_text(b.get("title")) != ""
        return overlap >= _JACCARD_CONFLICTING_IDS and same_title
    return overlap >= _JACCARD_SAME_NAME


def merge_candidate(existing: Candidate, incoming: Candidate) -> None:
    """Fold ``incoming`` into ``existing``, keeping the richest value per field."""
    for field_name in ("summary", "education"):
        if len(incoming.get(field_name, "")) > len(existing.get(field_name, "")):
            existing[field_name] = incoming[field_name]
    for field_name in ("title", "email", "linkedin_url", "name"):
        if not existing.get(field_name) and incoming.get(field_name):
            existing[field_name] = incoming[field_name]

    existing["years_exp"] = max(existing.get("years_exp", 0), incoming.get("years_exp", 0))
    existing["skills"] = normalize_skills(existing.get("skills", []) + incoming.get("skills", []))

    seen = {normalize_text(p) for p in existing.get("projects", [])}
    for p in incoming.get("projects", []):
        if normalize_text(p) not in seen:
            existing.setdefault("projects", []).append(p)
            seen.add(normalize_text(p))

    # The merged record no longer matches the text its vectors were computed from.
    existing["_dirty"] = True
    existing["source_hashes"] = list(dict.fromkeys(existing.get("source_hashes", []) + incoming.get("source_hashes", [])))
    for field_name in ("location", "github_url"):
        if not existing.get(field_name) and incoming.get(field_name):
            existing[field_name] = incoming[field_name]

    sources: list[str] = existing.setdefault("source_files", [existing.get("source_file", "")])
    for sf in incoming.get("source_files", [incoming.get("source_file", "")]):
        if sf and sf not in sources:
            sources.append(sf)

    # Union role evidence so recency uses the freshest date from either file.
    existing["roles"] = sorted(
        existing.get("roles", []) + incoming.get("roles", []),
        key=lambda r: (r.get("is_current", False), r.get("end_year", 0)),
        reverse=True,
    )[:6]


def deduplicate(records: Sequence[Candidate]) -> tuple[list[Candidate], int]:
    """
    Blocked deduplication. Each incoming record is compared only against records
    sharing a blocking key (email, LinkedIn slug, or name key) — a hash lookup —
    instead of every previously accepted record.

    Returns ``(unique_records, merged_count)``. Input records may be mutated
    (the surviving record absorbs its duplicates).
    """
    unique: list[Candidate] = []
    by_email: dict[str, int] = {}
    by_linkedin: dict[str, int] = {}
    by_name: dict[str, list[int]] = defaultdict(list)
    merged = 0

    def register(idx: int, rec: Candidate) -> None:
        if e := canonical_email(rec.get("email")):
            by_email.setdefault(e, idx)
        if li := canonical_linkedin(rec.get("linkedin_url")):
            by_linkedin.setdefault(li, idx)
        if nk := name_key(rec.get("name")):
            if idx not in by_name[nk]:
                by_name[nk].append(idx)

    for rec in records:
        block: list[int] = []
        if (i := by_email.get(canonical_email(rec.get("email")))) is not None:
            block.append(i)
        if (i := by_linkedin.get(canonical_linkedin(rec.get("linkedin_url")))) is not None:
            block.append(i)
        block.extend(by_name.get(name_key(rec.get("name")), []))

        match_idx = next((i for i in dict.fromkeys(block) if is_duplicate(unique[i], rec)), None)
        if match_idx is None:
            unique.append(rec)
            register(len(unique) - 1, rec)
        else:
            merge_candidate(unique[match_idx], rec)
            register(match_idx, unique[match_idx])  # merge may have added an email/URL
            merged += 1
    return unique, merged


# ── Role history, recency and negative signals ────────────────────────────────

_YEAR_RANGE_RE = re.compile(
    r"\b((?:19|20)\d{2})\s*(?:[-–—]|to)\s*((?:19|20)\d{2}|present|current|now)\b",
    re.IGNORECASE,
)

_NEGATIVE_SIGNALS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("no coding involved", re.compile(r"\bno coding involved\b", re.I)),
    ("no hands-on", re.compile(r"\bno hands[- ]on\b", re.I)),
    ("non-technical", re.compile(r"\bnon[- ]technical\b", re.I)),
    ("people management only", re.compile(r"\bpeople management only\b", re.I)),
    ("no longer coding", re.compile(r"\bno longer cod(?:e|ing)\b", re.I)),
)

_HANDS_ON_QUERY_HINTS: frozenset[str] = frozenset({
    "developer", "engineer", "architect", "programmer", "coder",
    "frontend", "backend", "fullstack", "devops", "sre", "analyst",
    "scientist", "react", "python", "java", "typescript", "javascript",
    "kubernetes", "terraform", "sql", "modeling",
})


def extract_roles(raw_text: str, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Heuristic date-range extraction ('2019 – Present') for recency decay."""
    current_year = (now or _utcnow()).year
    roles: list[dict[str, Any]] = []
    for m in _YEAR_RANGE_RE.finditer(raw_text or ""):
        start_year = int(m.group(1))
        end_raw = m.group(2).lower()
        is_current = end_raw in ("present", "current", "now")
        end_year = current_year if is_current else int(end_raw)
        if end_year < start_year or end_year > current_year + 1:
            continue
        lo, hi = max(0, m.start() - 80), min(len(raw_text), m.end() + 180)
        roles.append({
            "start_year": start_year,
            "end_year": end_year,
            "is_current": is_current,
            "text": re.sub(r"\s+", " ", raw_text[lo:hi]).strip(),
        })
    roles.sort(key=lambda r: (r["is_current"], r["end_year"]), reverse=True)
    return roles[:6]


def recency_multiplier(
    roles: list[dict[str, Any]],
    half_life_years: float = 3.5,
    *,
    now: datetime | None = None,
) -> float:
    """Exponential decay on the most recent role's end year; 1.0 if current/unknown."""
    if not roles:
        return 1.0
    latest = max(roles, key=lambda r: (r.get("is_current", False), r.get("end_year", 0)))
    if latest.get("is_current"):
        return 1.0
    years_ago = max(0, (now or _utcnow()).year - int(latest.get("end_year", 0)))
    lam = math.log(2.0) / max(half_life_years, 0.5)
    return math.exp(-lam * years_ago)


def negative_signal_penalty(query: str, candidate: Candidate) -> tuple[float, list[str]]:
    """Penalty when a candidate explicitly disclaims hands-on work and the query wants a practitioner."""
    if not (set(tokenize(query)) & _HANDS_ON_QUERY_HINTS):
        return 0.0, []
    evidence = " ".join([candidate.get("title", ""), candidate.get("summary", ""), candidate.get("raw_text", "")])
    hits = [label for label, pat in _NEGATIVE_SIGNALS if pat.search(evidence)]
    if not hits:
        return 0.0, []
    return min(0.45, 0.35 + 0.05 * (len(hits) - 1)), hits


# ── BM25 inverted index ───────────────────────────────────────────────────────

def implied_skills(text: str) -> list[str]:
    """Skills a text implies without naming them (see IMPLIED_SKILL_RULES). Deterministic, order-stable."""
    tokens = {t.rstrip(".") for t in _TOKEN_RE.findall((text or "").lower())}
    out: list[str] = []
    for trigger, skill in IMPLIED_SKILL_RULES:
        if trigger <= tokens and skill not in out:
            out.append(skill)
    return out


def _field_text(c: Candidate) -> str:
    """
    Evidence-over-claims weighting: title / summary / projects count double
    (repeated), self-reported skill lists count once.
    """
    projects = " ".join(c.get("projects", []))
    # Document expansion: index the skills the text implies, so "Next.js" also retrieves for "React".
    implied = " ".join(implied_skills(" ".join([c.get("title", ""), c.get("summary", ""), projects, " ".join(c.get("skills", []))])))
    return " ".join([
        implied,
        c.get("title", ""), c.get("title", ""),
        c.get("summary", ""), c.get("summary", ""),
        projects, projects,
        c.get("education", ""),
        " ".join(c.get("skills", [])),
    ])


@dataclass(frozen=True)
class BM25Index:
    """
    Immutable inverted index. Build once per upload; query many times.

    postings : term -> {doc_position: term_frequency}
    """

    n_docs: int
    avgdl: float
    doc_lens: tuple[int, ...]
    postings: dict[str, dict[int, int]] = field(repr=False)
    k1: float = 1.5
    b: float = 0.75

    @classmethod
    def build(cls, candidates: Sequence[Candidate], *, k1: float = 1.5, b: float = 0.75) -> "BM25Index":
        postings: dict[str, dict[int, int]] = defaultdict(dict)
        lens: list[int] = []
        for pos, cand in enumerate(candidates):
            toks = tokenize(_field_text(cand), stemmed=True)
            lens.append(len(toks) or 1)
            for term, tf in Counter(toks).items():
                postings[term][pos] = tf
        n = len(candidates)
        return cls(
            n_docs=n,
            avgdl=(sum(lens) / n) if n else 0.0,
            doc_lens=tuple(lens),
            postings=dict(postings),
            k1=k1,
            b=b,
        )

    def scores(self, query: str) -> dict[int, float]:
        """Sparse scores: only documents containing ≥1 query term appear."""
        out: dict[int, float] = defaultdict(float)
        for term in set(tokenize(query, stemmed=True)):
            posting = self.postings.get(term)
            if not posting:
                continue
            df = len(posting)
            idf = math.log((self.n_docs - df + 0.5) / (df + 0.5) + 1.0)
            for pos, tf in posting.items():
                norm = tf + self.k1 * (1.0 - self.b + self.b * self.doc_lens[pos] / self.avgdl)
                out[pos] += idf * (tf * (self.k1 + 1.0)) / norm
        return dict(out)

    def dense_scores(self, query: str) -> list[float]:
        sparse = self.scores(query)
        return [sparse.get(i, 0.0) for i in range(self.n_docs)]

    def top_k(self, query: str, k: int) -> list[int]:
        """Positions of the k best lexical matches (ties broken by position → stable)."""
        if self.n_docs <= k:
            return list(range(self.n_docs))
        sparse = self.scores(query)
        ranked = sorted(sparse, key=lambda i: (-sparse[i], i))[:k]
        if len(ranked) < k:  # pad with zero-score docs so the shortlist is never short
            have = set(ranked)
            ranked += [i for i in range(self.n_docs) if i not in have][: k - len(ranked)]
        return ranked


# ── Hybrid ranking (no LLM) ───────────────────────────────────────────────────

def rrf_fuse(rankings: Sequence[Sequence[int]], k: int = 60) -> dict[int, float]:
    """Reciprocal Rank Fusion — scale-free fusion of heterogeneous rankers."""
    fused: dict[int, float] = defaultdict(float)
    for ranked in rankings:
        for rank, idx in enumerate(ranked):
            fused[idx] += 1.0 / (k + rank + 1)
    return dict(fused)


def public_view(c: Candidate) -> dict[str, Any]:
    """Fields returned by the API. Contact details are included: recruiters need them to act on a match."""
    return {
        "id": c["id"],
        "name": c.get("name", ""),
        "title": c.get("title", ""),
        "skills": c.get("skills", []),
        "years_exp": c.get("years_exp", 0),
        "email": c.get("email", ""),
        "linkedin_url": c.get("linkedin_url", ""),
        "location": c.get("location", ""),
        "source_file": c.get("source_file", ""),
        "source_files": c.get("source_files", []),
    }
