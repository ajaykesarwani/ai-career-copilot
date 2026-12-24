import numpy as np
import pytest

from utils import embeddings
from utils.vector_index import VectorIndex


def emb(**kw):
    return {k: np.asarray(v, np.float32) for k, v in kw.items()}


class TestVectorIndex:
    def test_similarities_and_weighting(self):
        idx = VectorIndex.build([
            emb(current_role=[1, 0], skills=[1, 0], projects=[1, 0], full=[1, 0]),
            emb(current_role=[0, 1], skills=[1, 0], projects=[0, 1], full=[0, 1]),
        ])
        total, sims = idx.combined([1, 0])
        assert total[0] == pytest.approx(1.0) and total[1] == pytest.approx(0.10)  # only the skills field matches
        assert sims["skills"].tolist() == pytest.approx([1.0, 1.0])

    def test_missing_vectors_score_zero_not_crash(self):
        idx = VectorIndex.build([emb(current_role=[1, 0]), None, {}])
        total, _ = idx.combined([1, 0])
        assert total[0] > 0 and total[1] == 0 and total[2] == 0

    def test_no_vectors_means_no_index(self):
        assert VectorIndex.build([None, {}, {"full": []}]) is None

    def test_query_dimension_mismatch_and_zero_vector_are_rejected(self):
        idx = VectorIndex.build([emb(full=[1, 0, 0])])
        assert idx.combined([1, 0]) is None and idx.combined([0, 0, 0]) is None

    def test_mixed_embedding_models_keep_the_majority_dimension(self):
        idx = VectorIndex.build([emb(full=[1, 0, 0]), emb(full=[1, 0, 0]), emb(full=[1, 0])])
        assert idx.dim == 3
        total, _ = idx.combined([1, 0, 0])
        assert total[2] == 0  # the odd-one-out is treated as missing, never compared across models

    def test_negative_cosine_is_clipped(self):
        idx = VectorIndex.build([emb(full=[-1, 0])])
        assert idx.combined([1, 0])[0][0] == 0


class TestEmbeddings:
    @pytest.fixture
    def calls(self, monkeypatch):
        recorded = []

        def fake(texts, task):
            recorded.append((list(texts), task))
            return [[float(len(t)), 1.0] for t in texts]

        monkeypatch.setattr(embeddings, "_embed_batch_sync", fake)
        embeddings.clear_cache()
        return recorded

    async def test_batches_instead_of_one_call_per_text(self, calls):
        cands = [{"title": f"Engineer {i}", "summary": f"Builds thing number {i}", "projects": [f"P{i}"], "skills": [f"s{i}"], "education": ""}
                 for i in range(40)]
        out = await embeddings.embed_candidates(cands)
        assert len(out) == 40 and all(set(v) == {"current_role", "projects", "skills", "full"} for v in out)
        assert len(calls) == 3  # 160 texts → ceil(160/64) calls, not 160
        assert sum(len(c[0]) for c in calls) == 160

    async def test_identical_texts_are_embedded_once_and_blanks_skipped(self, calls):
        out = await embeddings.embed_texts(["a", "a", "", "  ", "b"])
        assert [bool(v) for v in out] == [True, True, False, False, True]
        assert sorted(calls[0][0]) == ["a", "b"] and out[0] == out[1]

    async def test_query_vectors_are_cached_but_documents_are_not(self, calls):
        v1 = await embeddings.embed_text("senior ts engineer", "retrieval_query")
        v2 = await embeddings.embed_text("senior ts engineer", "retrieval_query")
        assert v1 == v2 and len(calls) == 1
        await embeddings.embed_text("senior ts engineer", "retrieval_document")
        assert len(calls) == 2

    async def test_failure_degrades_to_empty_vectors_aligned_with_input(self, monkeypatch):
        monkeypatch.setattr(embeddings, "_embed_batch_sync", lambda texts, task: [])
        embeddings.clear_cache()
        assert await embeddings.embed_texts(["a", "b"]) == [[], []]
        assert await embeddings.embed_text("q", "retrieval_query") == []

    async def test_provider_returning_wrong_count_is_treated_as_failure(self, monkeypatch):
        monkeypatch.setattr(embeddings, "_embed_batch_sync", lambda texts, task: [[1.0]])  # 1 vector for 2 texts
        assert await embeddings.embed_texts(["a", "b"]) == [[], []]

    async def test_timeout_does_not_hang_the_request(self, monkeypatch):
        import time

        monkeypatch.setattr(embeddings, "_EMBED_TIMEOUT_S", 0.05)
        monkeypatch.setattr(embeddings, "_embed_batch_sync", lambda texts, task: time.sleep(0.5) or [[1.0]] * len(texts))
        assert await embeddings.embed_texts(["a"]) == [[]]
