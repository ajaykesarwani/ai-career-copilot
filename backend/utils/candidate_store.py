"""
In-memory candidate pool with atomic, immutable snapshots.

A ``Snapshot`` bundles everything a query needs — the records, the BM25 index, the dense
vector matrices, the skill vocabulary and per-candidate skill terms — and is published with a
single reference assignment. Readers never take a lock and can never observe a pool whose
index belongs to a different upload. ``version`` changes on every write and keys the result cache.

Single-tenant MVP store; ``replace`` / ``snapshot`` is the seam where a per-organisation,
database-backed implementation (Postgres + pgvector / OpenSearch) plugs in.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Mapping, Sequence

from utils.candidate_index import BM25Index, Candidate
from utils.jd_analysis import CandidateTerms, build_vocab, candidate_terms
from utils.vector_index import VectorIndex


@dataclass(frozen=True)
class Snapshot:
    candidates: tuple[Candidate, ...] = ()
    index: BM25Index = field(default_factory=lambda: BM25Index.build([]))
    vectors: VectorIndex | None = None
    vocab: Mapping[str, str] = field(default_factory=dict)
    terms: tuple[CandidateTerms, ...] = ()
    version: str = "empty"

    def __len__(self) -> int:
        return len(self.candidates)

    @property
    def has_vectors(self) -> bool:
        return self.vectors is not None


def build_snapshot(candidates: Sequence[Candidate]) -> Snapshot:
    vocab = build_vocab(candidates)
    return Snapshot(
        candidates=tuple(candidates),
        index=BM25Index.build(candidates),
        vectors=VectorIndex.build([c.get("embeddings") for c in candidates]),
        vocab=vocab,
        terms=tuple(candidate_terms(c, vocab) for c in candidates),
        version=uuid.uuid4().hex[:10],
    )


class CandidateStore:
    def __init__(self) -> None:
        self._snapshot = Snapshot()
        self._write_lock = asyncio.Lock()

    def snapshot(self) -> Snapshot:
        """Lock-free read; reference assignment is atomic in CPython."""
        return self._snapshot

    async def replace(self, candidates: Sequence[Candidate]) -> Snapshot:
        async with self._write_lock:
            self._snapshot = build_snapshot(candidates)
            return self._snapshot

    async def clear(self) -> None:
        await self.replace([])

    async def update(self, builder: Callable[[Snapshot], Awaitable[Sequence[Candidate]]]) -> Snapshot:
        """
        Atomic read-modify-write: ``builder`` receives the current snapshot and returns the new
        candidate list. The lock is held throughout so two concurrent append uploads cannot
        both read the same base and lose one another's candidates. Readers are never blocked.
        """
        async with self._write_lock:
            self._snapshot = build_snapshot(await builder(self._snapshot))
            return self._snapshot
