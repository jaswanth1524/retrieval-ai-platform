"""The prompt cache: a model's reply kept for the prompt it answered."""

from __future__ import annotations

from collections.abc import Sequence

from api.generation import ChatMessage
from api.pipeline import IngestService
from api.settings import AppSettings
from tests.helpers.answers import CountingGenerator, one_document_pipeline
from tests.test_pipeline import StaticEmbeddingProvider, make_embedding


def test_the_prompt_cache_saves_the_call_when_retrieval_finds_the_same_passages() -> None:
    from api.corpus import bump_corpus_generation

    generator = CountingGenerator("Alpha is documented [1].")
    pipeline = one_document_pipeline(generator, followups_enabled=False, prompt_cache_size=8)
    first = pipeline.answer("alpha")
    assert generator.calls == 1 and not first.prompt_cached

    # Something unrelated changed: the answer cache can't tell, so it misses; the same
    # passages make the same prompt, whose reply is reused.
    bump_corpus_generation()
    again = pipeline.answer("alpha")
    assert not again.cached and again.prompt_cached and generator.calls == 1
    assert again.answer == first.answer and [s.chunk_id for s in again.sources] == [
        s.chunk_id for s in first.sources
    ]

    # The stream reuses it too, with no wait for the model and no "reading" stage.
    bump_corpus_generation()
    events = list(pipeline.answer_stream("alpha"))
    done = next(e for e in events if e["type"] == "done")
    assert done["prompt_cached"] and generator.calls == 1
    assert not any(e["type"] == "stage" and e.get("stage") == "reading" for e in events)

    # Regenerate asks the model.
    assert not pipeline.answer("alpha", use_cache=False).prompt_cached
    assert generator.calls == 2

    # A new relevant document changes the passages, so the prompt: asked the model.
    IngestService(
        pipeline._repository, StaticEmbeddingProvider([make_embedding(1.0)]), pipeline._settings
    ).ingest("more.txt", b"Intro\nalpha gamma")
    assert not pipeline.answer("alpha").prompt_cached
    assert generator.calls == 3


def test_a_cut_off_reply_is_not_kept_by_the_prompt_cache() -> None:
    from api.corpus import bump_corpus_generation
    from api.llm import reset_finish_reason

    class _Cut(CountingGenerator):
        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            answer = super().complete(messages, settings)
            reset_finish_reason("length")
            return answer

    generator = _Cut("Alpha is documented [1] and")
    pipeline = one_document_pipeline(generator, followups_enabled=False, prompt_cache_size=8)
    pipeline.answer("alpha")
    bump_corpus_generation()
    assert not pipeline.answer("alpha").prompt_cached
    assert generator.calls == 2


def test_regenerate_replaces_the_reply_kept_for_its_prompt() -> None:
    from api.corpus import bump_corpus_generation

    class _Changing(CountingGenerator):
        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            self.calls += 1
            return f"Alpha is documented, take {self.calls} [1]."

    generator = _Changing("")
    pipeline = one_document_pipeline(generator, followups_enabled=False, prompt_cache_size=8)
    first = pipeline.answer("alpha")
    regenerated = pipeline.answer("alpha", use_cache=False)
    assert regenerated.answer != first.answer and not regenerated.prompt_cached

    # The answer cache misses (something unrelated changed): the prompt cache now holds
    # the regenerated reply, not the one the reader turned down.
    bump_corpus_generation()
    again = pipeline.answer("alpha")
    assert again.prompt_cached and again.answer == regenerated.answer
