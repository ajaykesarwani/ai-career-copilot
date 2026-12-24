"""Regression guard: ranking quality on the golden set must not silently degrade."""
import pytest

from evaluation.harness import evaluate

PRODUCTION = ("bm25+coverage", "bm25+coverage+dense")


@pytest.fixture(scope="module")
def reports():
    return {r.variant: r for r in evaluate()}


@pytest.mark.parametrize("variant", PRODUCTION)
def test_production_rankers_never_let_a_keyword_trap_into_the_top_three(reports, variant):
    assert reports[variant].fp3 == 0.0


@pytest.mark.parametrize("variant", PRODUCTION)
def test_production_rankers_clear_the_quality_floor(reports, variant):
    r = reports[variant]
    assert r.ndcg3 >= 0.90 and r.mrr == 1.0 and r.p1 == 1.0, r


def test_the_naive_keyword_baseline_really_does_fall_for_the_trap(reports):
    """
    The point of the golden set: plain keyword search ranks the project manager who *lists* React
    above the engineer who *does* React (the interview exercise). If this ever stops being true the
    set has become too easy to discriminate between rankers.
    """
    assert reports["bm25_only"].p1 < 1.0 and reports["bm25_only"].fp3 > 0.0


def test_skill_coverage_is_a_real_improvement_over_keywords(reports):
    assert reports["bm25+coverage"].ndcg3 > reports["bm25_only"].ndcg3
