"""Runs the REAL retrieval code (not a copy) over the golden set and reports IR metrics per variant."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Callable

import numpy as np

from evaluation.golden_set import SCENARIOS
from utils import recruiter_ranker as rr
from utils.candidate_index import BM25Index
from utils.candidate_store import build_snapshot
from utils.ranking_metrics import false_positive_rate_at_k, ndcg_at_k, precision_at_k, reciprocal_rank
from utils.vector_index import VectorIndex


def _snapshot(scenario: dict, with_vectors: bool):
    cands = []
    for c in scenario["candidates"]:
        c = copy.deepcopy(c)
        vec = c.pop("_vec")
        if with_vectors:
            role, skills = np.asarray(vec["role"], np.float32), np.asarray(vec["skills"], np.float32)
            c["embeddings"] = {"current_role": role, "projects": role, "skills": skills, "full": (role + skills) / 2}
        cands.append(c)
    return build_snapshot(cands)


def bm25_only(snap, query, qvec):
    sparse = snap.index.scores(query)
    return [snap.candidates[i]["id"] for i in sorted(range(len(snap)), key=lambda i: (-sparse.get(i, 0.0), i))]


def retrieval(use_dense: bool) -> Callable:
    def run(snap, query, qvec):
        ret = rr.score_pool(snap, query, qvec if use_dense else None)
        return [snap.candidates[s.pos]["id"] for s in ret.scored]
    return run


VARIANTS: dict[str, tuple[Callable, bool]] = {
    "bm25_only":             (bm25_only, False),
    "bm25+coverage":         (retrieval(False), False),
    "bm25+coverage+dense":   (retrieval(True), True),
}


@dataclass
class Report:
    variant: str
    ndcg3: float
    mrr: float
    p1: float
    fp3: float  # keyword-trap rate in the top 3 (lower is better)


def evaluate() -> list[Report]:
    out = []
    for name, (fn, vectors) in VARIANTS.items():
        n3 = mrr = p1 = fp3 = 0.0
        for sc in SCENARIOS:
            snap = _snapshot(sc, vectors)
            ranked = fn(snap, sc["query"], np.asarray(sc["query_vec"], np.float32))
            rel = sc["relevance"]
            n3 += ndcg_at_k(ranked, rel, 3)
            mrr += reciprocal_rank(ranked, rel)
            p1 += precision_at_k(ranked, rel, 1)
            fp3 += false_positive_rate_at_k(ranked, rel, 3)
        k = len(SCENARIOS)
        out.append(Report(name, n3 / k, mrr / k, p1 / k, fp3 / k))
    return out


__all__ = ["evaluate", "Report", "VARIANTS", "BM25Index", "VectorIndex"]
