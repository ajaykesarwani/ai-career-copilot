import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Tests must never reach a real provider.
for key in ("GEMINI_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(key, None)


@pytest.fixture(autouse=True)
def llm_env(monkeypatch):
    """Dummy keys so providers count as configured (calls are always stubbed); clean breaker per test."""
    from utils import llm

    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.delenv("LLM_PROVIDERS", raising=False)
    llm.reset()
    # No test may touch the network: embeddings and vision-layout calls are stubbed out.
    from utils import embeddings, layout_analyser

    monkeypatch.setattr(embeddings, "_embed_batch_sync", lambda texts, task: [])
    embeddings.clear_cache()

    async def no_layout(*a, **k):
        return layout_analyser._default_layout()

    monkeypatch.setattr(layout_analyser, "analyse_layout", no_layout)
    yield
    llm.reset()
