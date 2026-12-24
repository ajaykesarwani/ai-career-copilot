"""Unit tests for the pure search core — no network, no LLM, no FastAPI."""
from datetime import datetime, timezone

import pytest

from utils.candidate_index import (
    BM25Index,
    canonical_linkedin,
    coerce_years,
    deduplicate,
    extract_roles,
    is_duplicate,
    name_key,
    negative_signal_penalty,
    normalize_skills,
    recency_multiplier,
    rrf_fuse,
    tokenize,
)


def cand(i, name="", title="", skills=(), email="", linkedin="", summary="", projects=(), **kw):
    return {
        "id": f"c{i}", "name": name, "title": title, "skills": list(skills), "email": email,
        "linkedin_url": linkedin, "summary": summary, "projects": list(projects), "education": "",
        "years_exp": kw.pop("years_exp", 0), "source_file": f"f{i}.pdf", "source_files": [f"f{i}.pdf"],
        "roles": kw.pop("roles", []), "raw_text": kw.pop("raw_text", ""), **kw,
    }


# ── tokenizer ────────────────────────────────────────────────────────────────
class TestTokenize:
    def test_strips_trailing_sentence_punctuation(self):
        # Regression: 'python.' and 'go.' used to be indexed verbatim, so a query
        # for "python" missed every resume where the word ended a sentence.
        assert tokenize("I love Python. And Go.") == ["love", "python", "go"]

    def test_keeps_tech_tokens(self):
        assert tokenize("C++, C#, Node.js and .NET") == ["c++", "c#", "node.js", ".net"]

    def test_aliases(self):
        assert tokenize("k8s js ts") == ["kubernetes", "javascript", "typescript"]


# ── normalisation ────────────────────────────────────────────────────────────
def test_normalize_skills_dedupes_aliases_and_keeps_casing():
    assert normalize_skills(["TypeScript", "ts", "React", "reactjs", "  ", 5]) == ["TypeScript", "React"]


@pytest.mark.parametrize("raw,expected", [("5", 5), ("5+", 5), ("about 7 years", 7), (4.9, 4), (None, 0), ("n/a", 0), (-3, 0)])
def test_coerce_years(raw, expected):
    assert coerce_years(raw) == expected


def test_canonical_linkedin():
    variants = ["https://www.linkedin.com/in/jane-doe/", "linkedin.com/in/jane-doe?utm=x", "HTTP://uk.linkedin.com/in/Jane-Doe#top"]
    assert len({canonical_linkedin(v) for v in variants}) == 1


def test_name_key_is_order_and_accent_insensitive():
    assert name_key("Smith, José") == name_key("jose SMITH")


# ── deduplication ────────────────────────────────────────────────────────────
class TestDedup:
    def test_same_email_merges(self):
        a, b = cand(1, "Jane Doe", email="JANE@x.com"), cand(2, "J. Doe", email="jane@x.com")
        assert is_duplicate(a, b)

    def test_two_different_people_same_name_and_title_are_not_merged(self):
        # Regression: name + equal title alone used to be sufficient → data corruption.
        a = cand(1, "John Smith", "Software Engineer", ["python", "django"], email="john@a.com")
        b = cand(2, "John Smith", "Software Engineer", ["java", "spring"], email="j.smith@b.org")
        assert not is_duplicate(a, b)

    def test_same_name_title_but_no_ids_and_disjoint_skills_not_merged(self):
        a = cand(1, "John Smith", "Software Engineer", ["python"])
        b = cand(2, "John Smith", "Software Engineer", ["cobol"])
        assert not is_duplicate(a, b)

    def test_same_person_two_emails_with_near_identical_profile_merges(self):
        skills = ["python", "django", "postgresql", "aws", "docker", "redis"]
        a = cand(1, "Ana Pérez", "Backend Engineer", skills, email="ana@home.com")
        b = cand(2, "Ana Perez", "Backend Engineer", skills, email="ana@work.com")
        assert is_duplicate(a, b)

    def test_same_name_overlapping_skills_without_ids_merges(self):
        a = cand(1, "Li Wei", skills=["python", "sql", "airflow"])
        b = cand(2, "Wei Li", skills=["python", "sql", "airflow", "dbt"])  # Jaccard 0.75
        assert is_duplicate(a, b)

    def test_merge_unions_and_keeps_richest(self):
        a = cand(1, "Jane Doe", "Eng", ["python"], email="j@x.com", summary="short", years_exp=3)
        b = cand(2, "Jane Doe", "", ["go"], email="j@x.com", summary="a much longer summary", years_exp=6, projects=["P1"])
        unique, merged = deduplicate([a, b])
        assert merged == 1 and len(unique) == 1
        u = unique[0]
        assert u["summary"] == "a much longer summary" and u["years_exp"] == 6
        assert set(u["skills"]) == {"python", "go"} and u["projects"] == ["P1"]
        assert u["source_files"] == ["f1.pdf", "f2.pdf"]

    def test_merge_can_bridge_through_a_newly_learned_email(self):
        # A has no email, B has one, C shares only B's email. All three are one person.
        skills = ["python", "sql", "aws"]
        a = cand(1, "Sam Lee", skills=skills)
        b = cand(2, "Sam Lee", skills=skills, email="sam@x.com")
        c = cand(3, "Samuel Lee", email="sam@x.com")
        unique, merged = deduplicate([a, b, c])
        assert len(unique) == 1 and merged == 2

    def test_dedup_scales_roughly_linearly(self):
        import time

        def best_of(n, runs=3):
            times = []
            for _ in range(runs):
                recs = [cand(i, f"Person {i}", skills=["python"], email=f"p{i}@x.com") for i in range(n)]
                t = time.perf_counter()
                deduplicate(recs)
                times.append(time.perf_counter() - t)
            return min(times)

        small, big = best_of(4_000), best_of(16_000)
        # All-pairs would be ~16x slower for 4x the data; blocked dedup stays near 4x.
        assert big < small * 9


# ── BM25 ─────────────────────────────────────────────────────────────────────
class TestBM25:
    def pool(self):
        return [
            cand(0, "A", "Senior TypeScript Engineer", ["typescript", "react"], summary="Builds Chrome extensions."),
            cand(1, "B", "Data Scientist", ["python", "pandas"], summary="Forecasting models."),
            cand(2, "C", "Recruiter", ["sourcing"], summary="Hires engineers. Python."),
        ]

    def test_ranks_relevant_first(self):
        idx = BM25Index.build(self.pool())
        assert idx.top_k("typescript chrome extension", 1) == [0]

    def test_sentence_final_term_is_matched(self):
        idx = BM25Index.build(self.pool())
        assert 2 in idx.scores("python")  # 'Python.' ends a sentence in candidate 2

    def test_top_k_is_stable_and_padded(self):
        idx = BM25Index.build(self.pool())
        assert idx.top_k("zzz-no-match", 2) == [0, 1]
        assert idx.top_k("python", 10) == [0, 1, 2]

    def test_empty_index(self):
        idx = BM25Index.build([])
        assert idx.scores("x") == {} and idx.top_k("x", 5) == []

    def test_matches_naive_bm25(self):
        """The inverted index must agree with a straightforward reference implementation."""
        import math
        from collections import Counter

        from utils.candidate_index import _field_text

        pool = self.pool()
        idx = BM25Index.build(pool)
        docs = [Counter(tokenize(_field_text(c), stemmed=True)) for c in pool]
        lens = [sum(d.values()) or 1 for d in docs]
        avg = sum(lens) / len(lens)
        q = "python engineer"
        expected = []
        for d, dl in zip(docs, lens, strict=True):
            s = 0.0
            for t in set(tokenize(q, stemmed=True)):
                df = sum(1 for x in docs if t in x)
                if not df or t not in d:
                    continue
                idf = math.log((len(docs) - df + 0.5) / (df + 0.5) + 1)
                s += idf * d[t] * 2.5 / (d[t] + 1.5 * (0.25 + 0.75 * dl / avg))
            expected.append(s)
        assert idx.dense_scores(q) == pytest.approx(expected)


# ── fusion, recency, negatives ───────────────────────────────────────────────
def test_rrf_rewards_agreement_between_rankers():
    fused = rrf_fuse([[0, 1, 2], [0, 2, 1]])
    assert fused[0] > fused[1] and fused[0] > fused[2]
    # Symmetric disagreement yields symmetric scores: RRF is scale-free and order-only.
    sym = rrf_fuse([[0, 1, 2], [2, 1, 0]])
    assert sym[0] == pytest.approx(sym[2])


def test_extract_roles_and_recency():
    now = datetime(2026, 6, 1, tzinfo=timezone.utc)
    roles = extract_roles("Acme 2015 – 2018. Globex 2019 - Present", now=now)
    assert roles[0]["is_current"] and recency_multiplier(roles, now=now) == 1.0
    old = extract_roles("Acme 2010 to 2012", now=now)
    assert recency_multiplier(old, now=now) < 0.15


def test_negative_signal_only_applies_to_practitioner_queries():
    c = cand(1, summary="Non-technical project lead, no hands-on work.", raw_text="")
    assert negative_signal_penalty("senior python engineer", c)[0] > 0
    assert negative_signal_penalty("marketing director", c) == (0.0, [])
