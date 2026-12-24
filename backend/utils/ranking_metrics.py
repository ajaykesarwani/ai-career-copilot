"""Standard information-retrieval metrics for graded relevance labels (0 = irrelevant … 3 = ideal)."""

from __future__ import annotations

import math
from typing import Mapping, Sequence


def dcg(gains: Sequence[float]) -> float:
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(gains))


def ndcg_at_k(ranked_ids: Sequence[str], relevance: Mapping[str, int], k: int) -> float:
    """Normalised DCG: 1.0 means the ordering is as good as the labels allow."""
    ideal = dcg(sorted(relevance.values(), reverse=True)[:k])
    if ideal == 0:
        return 0.0
    return dcg([relevance.get(i, 0) for i in ranked_ids[:k]]) / ideal


def reciprocal_rank(ranked_ids: Sequence[str], relevance: Mapping[str, int], min_rel: int = 2) -> float:
    """1/rank of the first clearly relevant result (relevance ≥ ``min_rel``)."""
    for rank, cid in enumerate(ranked_ids, 1):
        if relevance.get(cid, 0) >= min_rel:
            return 1.0 / rank
    return 0.0


def precision_at_k(ranked_ids: Sequence[str], relevance: Mapping[str, int], k: int, min_rel: int = 2) -> float:
    top = ranked_ids[:k]
    return sum(1 for i in top if relevance.get(i, 0) >= min_rel) / k if k else 0.0


def false_positive_rate_at_k(ranked_ids: Sequence[str], relevance: Mapping[str, int], k: int) -> float:
    """Share of the top-k that is labelled 0 — the 'keyword trap' failures a recruiter would be embarrassed by."""
    top = ranked_ids[:k]
    return sum(1 for i in top if relevance.get(i, 0) == 0) / k if k else 0.0
