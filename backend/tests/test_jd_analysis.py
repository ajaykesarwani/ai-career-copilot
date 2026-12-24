import pytest

from utils.candidate_index import stem, tokenize
from utils.jd_analysis import build_vocab, candidate_terms, coverage, find_terms, meets_must_have, parse_requirements

VOCAB = build_vocab([{"skills": ["Salesforce", "Go", "Spring"]}])

JD = """AI Engineer (Full Stack, TypeScript). Hands-on TypeScript. Build our Chrome extension and candidate search:
deduplication, search indexing, Python and LLM integration. Go to market support. 5+ years of experience.
Nice to have
Salesforce development; recruitment or HR tech background"""


class TestRequirements:
    def test_splits_must_and_nice_at_the_marker(self):
        r = parse_requirements(JD, VOCAB)
        assert {"typescript", "chrome extension", "deduplication", "search indexing", "python", "llm"} <= set(r.must)
        assert set(r.nice) == {"salesforce development", "recruitment", "hr tech"}
        assert r.min_years == 5 and not set(r.must) & set(r.nice)

    def test_ambiguous_words_are_not_skills_in_prose(self):
        assert "go" not in find_terms("go to market, then go home", VOCAB)
        assert "go" in find_terms("we write golang services", VOCAB)
        assert "spring" not in find_terms("a busy spring season", VOCAB)

    def test_hours_are_not_years(self):
        assert parse_requirements("4 to 5 hours of overlap, python", VOCAB).min_years == 0

    def test_explicit_must_have_filters_are_always_required(self):
        r = parse_requirements("react developer", VOCAB, extra_must=["Kubernetes", "k8s"])
        assert "kubernetes" in r.must and r.must.count("kubernetes") == 1  # alias-deduped

    def test_aliases_resolve(self):
        assert find_terms("k8s and nodejs, plus ts", VOCAB) == ["kubernetes", "node.js", "typescript"]


class TestCoverage:
    def test_demonstrated_beats_merely_listed(self):
        reqs = parse_requirements("TypeScript and Python", VOCAB)
        doer = candidate_terms({"title": "TS Engineer", "summary": "Builds TypeScript tooling in Python", "projects": [], "skills": []}, VOCAB)
        lister = candidate_terms({"title": "Project Manager", "summary": "Runs sprints", "projects": [], "skills": ["TypeScript", "Python"]}, VOCAB)
        cd, cl = coverage(doer, reqs), coverage(lister, reqs)
        assert cd.ratio == 1.0 and cl.ratio == pytest.approx(0.25)
        assert set(cl.claimed_only) == {"typescript", "python"} and cd.claimed_only == ()

    def test_missing_and_nice_are_reported(self):
        reqs = parse_requirements("Python and Kubernetes. Nice to have: Salesforce", VOCAB)
        c = coverage(candidate_terms({"title": "", "summary": "Python developer with Salesforce exposure", "projects": [], "skills": []}, VOCAB), reqs)
        assert c.matched_must == ("python",) and c.missing_must == ("kubernetes",) and c.matched_nice == ("salesforce",)
        assert c.ratio == pytest.approx(0.8 * 0.5 + 0.2 * 1.0)

    def test_no_requirements_means_zero_coverage_not_a_crash(self):
        assert coverage(candidate_terms({"skills": ["python"]}, VOCAB), parse_requirements("friendly person", VOCAB)).ratio == 0.0

    def test_hard_filter_accepts_listed_or_demonstrated(self):
        t = candidate_terms({"title": "", "summary": "Kubernetes ops", "projects": [], "skills": ["Python"]}, VOCAB)
        assert meets_must_have(t, ["python", "k8s"]) and not meets_must_have(t, ["java"])


class TestStemming:
    @pytest.mark.parametrize("a,b", [("forecasting", "forecasts"), ("models", "modeling"), ("engineering", "engineers")])
    def test_inflections_conflate(self, a, b):
        assert stem(a) == stem(b)

    def test_tech_tokens_and_short_words_are_untouched(self):
        assert [stem(t) for t in ("c++", "node.js", "go", "sass", "react")] == ["c++", "node.js", "go", "sass", "react"]

    def test_plain_tokenize_is_unchanged_by_default(self):
        assert tokenize("Forecasting models") == ["forecasting", "models"]
        assert tokenize("Forecasting models", stemmed=True) == ["forecast", "model"]


def test_plural_and_singular_skill_forms_are_the_same_skill():
    """Regression: 'Chrome extensions' on a résumé must satisfy 'Chrome extension' in a JD (no false 'missing' chip)."""
    reqs = parse_requirements("We need a Chrome extension developer", VOCAB)
    assert reqs.must == ("chrome extension",)                      # shown in the readable seed spelling
    cand = candidate_terms({"title": "", "summary": "", "projects": [], "skills": ["Chrome extensions"]}, VOCAB)
    cov = coverage(cand, reqs)
    assert cov.matched_must == ("chrome extension",) and cov.missing_must == ()
    assert meets_must_have(cand, ["Chrome Extensions"])
