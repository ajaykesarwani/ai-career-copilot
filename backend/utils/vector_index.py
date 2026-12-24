"""
Dense retrieval index: one L2-normalised float32 matrix per candidate field.

Replaces per-candidate pure-Python cosine loops (O(candidates × fields × dims) interpreted
operations on *every* query) with a handful of matrix-vector products. Vectors are
normalised once at build time, so cosine similarity is a plain dot product.

Fields are kept separate on purpose (never flattened into one blob): a "current role"
match should count for more than a keyword in a long skills list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

import numpy as np

# Evidence-first weighting: current role & projects outweigh the self-reported skills list.
FIELD_WEIGHTS: Mapping[str, float] = {"current_role": 0.45, "projects": 0.25, "full": 0.20, "skills": 0.10}


def _normalise_rows(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return np.divide(m, norms, out=np.zeros_like(m), where=norms > 0)


@dataclass(frozen=True)
class VectorIndex:
    """matrices[field] has shape (n_docs, dim); rows with no embedding are all-zero (similarity 0)."""

    n_docs: int
    dim: int
    matrices: dict[str, np.ndarray] = field(repr=False)

    @classmethod
    def build(cls, per_candidate: Sequence[Mapping[str, Sequence[float]] | None]) -> "VectorIndex | None":
        """``per_candidate[i]`` is ``{field: vector}`` (any field may be missing/empty). None if no vectors at all."""
        def has(v) -> bool:
            return v is not None and len(v) > 0

        dims = {len(v) for emb in per_candidate if emb for v in emb.values() if has(v)}
        if not dims:
            return None
        if len(dims) > 1:
            # Mixed dimensions mean two embedding models were used. Keep the majority dimension and
            # treat the rest as missing — comparing vectors across models is meaningless.
            counts: dict[int, int] = {}
            for emb in per_candidate:
                for v in (emb or {}).values():
                    if has(v):
                        counts[len(v)] = counts.get(len(v), 0) + 1
            dim = max(counts, key=counts.__getitem__)
        else:
            dim = dims.pop()

        n = len(per_candidate)
        matrices: dict[str, np.ndarray] = {}
        for fname in FIELD_WEIGHTS:
            m = np.zeros((n, dim), dtype=np.float32)
            for i, emb in enumerate(per_candidate):
                v = (emb or {}).get(fname)
                if has(v) and len(v) == dim:
                    m[i] = v
            matrices[fname] = _normalise_rows(m)
        return cls(n_docs=n, dim=dim, matrices=matrices)

    def field_similarities(self, query_vec: Sequence[float]) -> dict[str, np.ndarray] | None:
        """Cosine similarity of the query to every candidate, per field, clipped at 0. None on dimension mismatch."""
        q = np.asarray(query_vec, dtype=np.float32)
        if q.shape != (self.dim,):
            return None
        norm = float(np.linalg.norm(q))
        if norm == 0:
            return None
        q = q / norm
        return {f: np.clip(m @ q, 0.0, None) for f, m in self.matrices.items()}

    def combined(self, query_vec: Sequence[float]) -> tuple[np.ndarray, dict[str, np.ndarray]] | None:
        sims = self.field_similarities(query_vec)
        if sims is None:
            return None
        total = sum(FIELD_WEIGHTS[f] * s for f, s in sims.items())
        return np.asarray(total, dtype=np.float32), sims

    def subset(self, positions: Sequence[int]) -> "VectorIndex":
        idx = np.asarray(list(positions), dtype=np.int64)
        return VectorIndex(len(idx), self.dim, {f: m[idx] for f, m in self.matrices.items()})
