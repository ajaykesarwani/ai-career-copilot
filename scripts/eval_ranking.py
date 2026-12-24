#!/usr/bin/env python3
"""
Offline ranking-quality evaluation. Runs the REAL retrieval code (backend/utils/recruiter_ranker)
over the golden set in backend/evaluation/ and prints nDCG@3, MRR, P@1 and the keyword-trap rate.

    python scripts/eval_ranking.py            # summary table
    python scripts/eval_ranking.py --detail   # + the ranking each variant produces per scenario

This used to be a hand-copied replica of the scoring functions, which silently drifted from the
production code and therefore measured nothing. It now imports the production modules directly.

Reading the numbers honestly
  * The golden set is small (3 domains x 6 candidates). It is a regression guard and a tool for
    comparing ranking variants, not a claim about absolute accuracy on your data.
  * The dense variant uses hand-made 4-d vectors so it can run with no API. Its score says
    nothing about real embedding quality — measure that on real résumés with real recruiter labels.
  * The LLM rerank stage is not evaluated here (non-deterministic, needs keys); it is covered by
    contract tests that stub the provider.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import numpy as np  # noqa: E402

from evaluation.golden_set import SCENARIOS  # noqa: E402
from evaluation.harness import VARIANTS, _snapshot, evaluate  # noqa: E402


def main() -> int:
    print(f"{'variant':24} {'nDCG@3':>7} {'MRR':>6} {'P@1':>5} {'trap@3':>7}")
    for r in evaluate():
        print(f"{r.variant:24} {r.ndcg3:7.3f} {r.mrr:6.3f} {r.p1:5.2f} {r.fp3:7.2f}")

    if "--detail" in sys.argv:
        for sc in SCENARIOS:
            print(f"\n[{sc['name']}] {sc['query']}")
            for name, (fn, vectors) in VARIANTS.items():
                snap = _snapshot(sc, vectors)
                ranked = fn(snap, sc["query"], np.asarray(sc["query_vec"], np.float32))
                by_id = {c["id"]: c["name"] for c in snap.candidates}
                print(f"  {name:22} " + " > ".join(f"{by_id[i]}({sc['relevance'][i]})" for i in ranked))
        print("\n(number in brackets = human relevance label, 0 = keyword trap / irrelevant, 3 = ideal)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
