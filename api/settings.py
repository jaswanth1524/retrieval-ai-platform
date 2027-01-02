"""Application settings loaded from environment variables."""

import logging
import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import (
    Field,
    PositiveFloat,
    PositiveInt,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from api.settings_unused import unused_settings

# The schema's cap on documents per summary request (api/schemas imports it).
SUMMARY_DOCUMENTS_LIMIT = 10

_VALID_LOG_LEVELS = frozenset({"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"})
# Longest input the supported embedding models read (bge, e5, MiniLM: 512 tokens).
_EMBEDDING_MAX_TOKENS = 512
# Those that read less (as fastembed loads them: the smaller of the tokenizer's limits).
_EMBEDDING_MODEL_TOKENS = {
    "sentence-transformers/paraphrase-multilingual-minilm-l12-v2": 128,
}
# The characters Qdrant refuses in a collection name (checked against v1.19 and v1.20.3).
_BAD_COLLECTION_CHARS = re.compile(r'[<>:"/\\|?*\x00]')
# OpenAI reasoning models (gpt-5 family, o-series) accept a reasoning_effort knob;
# "" disables sending it (uses the provider default).
_VALID_REASONING_EFFORTS = frozenset({"", "minimal", "low", "medium", "high"})


AnswerFormat = Literal["default", "bullets", "table", "brief"]


def normalize_answer_language(value: str, name: str = "answer_language") -> str:
    """ANSWER_LANGUAGE (and a question's ``answer_language``): empty, "match", or a
    language name of letters and single spaces — it goes into the system prompt."""

    value = " ".join(value.split())
    if value.lower() == "match":
        return "match"
    if value and not re.fullmatch(r"[^\W\d_]+(?: [^\W\d_]+)*", value):
        raise ValueError(f'{name} must be empty, "match", or a language name ("German").')
    return value


# The best RERANK_MIN_SCORE `eval/harness.py calibrate` found on the eval handbook
# (handbook, paraphrase, compound and unanswerable sets; pass 24) for rerankers other
# than the default, said in the startup warning above. Advice, not a default: a corpus
# of its own can want another (the score report measures it).
MEASURED_RERANK_BARS: dict[str, float] = {
    # 0.15 dropped 5 of 39 answerable questions; its scores sit near 0 or 1.
    "Xenova/ms-marco-MiniLM-L-6-v2": 0.004,
}


class AppSettings(BaseSettings):
    """Runtime settings shared by backend components."""

    # Errors without the values: one about two settings that don't go together printed every
    # setting given, API_KEY in clear included, into the startup log.
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    # Qdrant's REST address (Compose sets http://qdrant:6333).
    qdrant_url: str = "http://localhost:6333"
    # The default workspace's collection; other workspaces add __ws_<name>.
    qdrant_collection: str = "docrag_documents"
    # Name of the dense vector on each point (part of the collection schema).
    qdrant_dense_vector_name: str = "dense"
    # Name of the sparse (BM25) vector on each point (part of the collection schema).
    qdrant_sparse_vector_name: str = "sparse"
    # Dimensions of DENSE_EMBEDDING_MODEL's vectors (bge-small: 384).
    qdrant_dense_vector_size: PositiveInt = 384
    # Talk to Qdrant over gRPC instead of REST.
    # gRPC avoids per-call JSON (de)serialization overhead versus Qdrant's REST API —
    # meaningful at query volume, free to enable since the client already exposes both
    # transports over the same connection details.
    qdrant_prefer_grpc: bool = False
    # The gRPC port the client dials when qdrant_prefer_grpc is on (the host it uses is
    # qdrant_url's). Compose also maps it on the host, and pins it to 6334 for the API
    # container, which reaches Qdrant inside the compose network.
    qdrant_grpc_port: int = Field(default=6334, ge=1, le=65535)
    # Qdrant's own API key (the server's QDRANT__SERVICE__API_KEY). Empty (default)
    # sends none. Without it anyone who can reach Qdrant's port reads or drops the
    # collection directly, around API_KEY entirely.
    qdrant_api_key: SecretStr = SecretStr("")
    # Seconds the Qdrant client waits on one call before reporting Qdrant unreachable.
    # 0 (default) keeps the client's own (5 s over gRPC): raise it for a big collection
    # whose full-payload scrolls or filtered deletes run longer.
    qdrant_timeout_seconds: int = Field(default=0, ge=0, le=3600)

    # Local FastEmbed dense model. Changing it is a new vector space: bump
    # EMBEDDING_MODEL_TAG and re-index (questions are refused until the tag matches).
    dense_embedding_model: str = "BAAI/bge-small-en-v1.5"
    # Local FastEmbed sparse model for the keyword (BM25) leg of hybrid search.
    sparse_embedding_model: str = "Qdrant/BM25"
    # Prepended to the dense query text only (never the corpus side) before embedding.
    # bge-small's model card recommends this instruction for short-query→passage
    # retrieval, and fastembed does not apply it for us. Empty string disables it.
    # Query-side only, so changing it needs no re-ingest.
    dense_query_instruction: str = "Represent this sentence for searching relevant passages: "
    # Prepended to every *corpus* text before dense embedding (never to queries, never
    # to BM25). Empty for bge; "passage: " for the e5 family, which is trained on that
    # pair with DENSE_QUERY_INSTRUCTION="query: ". Recorded with the collection: changing
    # it is a new vector space, like changing the model.
    dense_passage_prefix: str = ""
    # BM25's stemmer language (Qdrant/BM25 only), e.g. "german", "french", "spanish".
    # Recorded with the collection like the models: a change needs a re-index.
    sparse_language: str = "english"
    # Local cross-encoder that rescores the fused candidates.
    reranker_model: str = "jinaai/jina-reranker-v2-base-multilingual"
    # Stored with the collection; a mismatch with this value refuses questions until
    # the corpus is re-indexed for the current embedding setup.
    embedding_model_tag: str = "fastembed:BAAI/bge-small-en-v1.5"

    # Dense vectors kept as int8 in RAM beside the float32 originals ("scalar"), about a
    # quarter of the memory for a large corpus; the top candidates are re-scored against
    # the originals (oversampled by QDRANT_QUANTIZATION_OVERSAMPLING), so ranking stays
    # close. "none" (default): float32 only. Applied to an existing collection in place
    # (no re-embedding); switching back removes it.
    qdrant_quantization: Literal["none", "scalar"] = "none"
    # With QDRANT_QUANTIZATION=scalar: how many times more candidates are re-scored
    # against the full vectors.
    qdrant_quantization_oversampling: float = Field(default=2.0, ge=1.0, le=8.0)
    # Keep the full dense vectors on disk (memory-mapped) rather than in Qdrant's RAM. The
    # same vectors are searched, so answers don't change; searches read from disk once the
    # OS page cache can't hold them. With QDRANT_QUANTIZATION=scalar the int8 copy stays in
    # RAM and only the re-scoring reads the originals — about a quarter of the memory for
    # a large corpus. Applied to an existing collection in place at startup.
    qdrant_vectors_on_disk: bool = False
    # Reciprocal Rank Fusion constant for combining the dense and sparse lists (fixed at
    # 60 by design; never overridden per request).
    rrf_k: PositiveInt = 60
    # Candidates fetched from the dense (semantic) leg.
    dense_retrieval_limit: PositiveInt = 50
    # Candidates fetched from the sparse (BM25) leg.
    sparse_retrieval_limit: PositiveInt = 50
    # Candidates kept after fusion, before reranking.
    fused_top_n: PositiveInt = 50
    # How many of the fused top-N candidates are actually sent through the
    # cross-encoder — the reranker is the single most expensive retrieval-side stage,
    # so this lets an operator trade candidate coverage for latency without touching
    # fused_top_n (which stays "the fusion spec's own top-N" per CLAUDE.md). Clamped to
    # fused_top_n at the call site — it can never rerank more than fusion produced.
    # 40 (owner-approved, pass 29; was 50): with RERANK_MAX_PASSAGE_CHARS=800 every
    # retrieval and answer eval stayed the same at both 448- and 48-token chunks. 30 was
    # as good at 448 but declined a multi-passage follow-up ("List all the steps") at 48,
    # where one answer spans many small passages; 20 lost hits at fused ranks 21-30.
    rerank_candidates: PositiveInt = 40
    # Passages kept after reranking (before the context cap below).
    rerank_top_k: PositiveInt = 8
    # Caps how many query-document pairs the cross-encoder scores per forward pass, which
    # is what bounds its peak memory: attention cost grows with batch x sequence^2, and at
    # CHUNK_SIZE_TOKENS=448 the sequences are long.
    #
    # Peak memory is a function of THIS VALUE ALONE, not of its ratio to anything else.
    # Measured over 50 candidates x ~448 tokens: batch 8 peaked at 2.66 GB (exactly the
    # loaded-model baseline — scoring adds nothing on top), batch 16 at 3.53 GB, batch 50
    # at 6.33 GB, which OOM-killed (exit 137) the container on a default ~6 GB Docker
    # Desktop the first time anyone asked a whole-corpus question. Latency was flat across
    # the whole range (~45-49s), so a larger batch buys no speed and no answer quality —
    # it only changes how the same work is chunked, and what it peaks at while doing so.
    # Raise it only against known memory headroom; the server logs a warning at startup
    # past the measured-safe point.
    #
    # Keeping it <= rerank_candidates is a SEPARATE and weaker rule: above that, batching
    # is simply a no-op because there aren't enough pairs to fill a batch. That relation
    # is not the memory guard, and satisfying it is not sufficient — batch 50 against 50
    # candidates satisfies it and still peaks at 6.33 GB. The historical incident (a
    # default of 64 against 50 candidates) happened to violate both rules at once, which
    # is what made the relation look like the cause.
    reranker_batch_size: PositiveInt = 8
    # Which ONNX export of RERANKER_MODEL to load. "auto" (default): jina-v2's int8
    # export, fastembed's registered file for any other model. "" : always fastembed's
    # registered file (jina: fp32 onnx/model.onnx). Anything else: that path in the repo.
    # int8 jina measured 2.5x faster than fp32 with 40% less memory, 81-83% of the same
    # top-6 context and no question losing its context (docs/architecture.md
    # "Latency").
    reranker_onnx_file: str = "auto"
    # ONNX Runtime intra-op threads per session; 0 keeps ORT's default (all cores).
    # Lowering these makes a lone question SLOWER — their value is stopping ingest
    # embedding and query-time rerank from oversubscribing the same cores when they
    # overlap. Leave at 0 unless you run ingest and questions concurrently.
    embedding_threads: int = Field(default=0, ge=0)
    # ONNX Runtime threads for the reranker's session; see EMBEDDING_THREADS.
    reranker_threads: int = Field(default=0, ge=0)
    # Rerank scores memoized per (query, passage text). Regenerate/Retry re-ask the
    # identical query, so a hit skips the most expensive stage entirely. 0 disables.
    rerank_cache_size: int = Field(default=4096, ge=0)
    # Drop the reranker from memory after this many seconds without a question (it is
    # the largest model: about 0.4-0.9 GB resident with the int8 export); the next
    # question loads it again from disk first (about half a second more). The default is
    # OLLAMA_KEEP_ALIVE's half hour; 0 = keep it loaded. Doesn't change answers.
    reranker_idle_unload_seconds: float = Field(default=1800.0, ge=0.0)
    # Most passages put into the answering prompt.
    max_context_chunks: PositiveInt = 6
    # Lowest rerank score (0 to 1) a passage needs to be used for an answer.
    # Cross-encoder logits are unbounded and model-specific; sigmoid-normalizing to
    # [0, 1] before comparing against this threshold makes it comparable across
    # reranker models. sigmoid(0)=0.5 is the "indifferent" point, but in practice
    # jina-reranker-v2's scores for genuinely relevant pairs run well below that (a
    # clean direct-hit query scored ~0.6, a paraphrase-only match ~0.2) — 0.30 was
    # too strict and returned "insufficient context" even when loosely relevant
    # content existed. 0.15 still blocks clearly off-topic chunks (scored <0.05 in
    # the same real-world trace) while letting paraphrase-level matches through.
    rerank_min_score: float = Field(default=0.15, ge=0.0, le=1.0)
    # When the cross-encoder is unsure — its best score under RERANK_DENSE_BLEND_BELOW —
    # order the candidates it scored by a blend of its ranking and the dense search's:
    # (1 - this) / (rrf_k + rerank position) + this / (rrf_k + dense position). Measured
    # on colloquial paraphrases ("Where's the band-aid box?") the cross-encoder scores
    # every passage near 0 and the dense search ranks the right one higher. Costs one
    # more Qdrant query per question (each leg's ranks) while on. 0 = off. 0.5 since
    # pass 30 (owner-approved, measured: hard-set paraphrase recall@3 0.59 -> 0.76,
    # gpt-5-mini facts 0.769 -> 0.846 with the archived penalty, handbook unchanged).
    rerank_dense_blend: float = Field(default=0.5, ge=0.0, le=1.0)
    # The best rerank score under which RERANK_DENSE_BLEND applies (sigmoid scale, as
    # RERANK_MIN_SCORE). Measured: paraphrases that missed scored their best passage
    # 0.03-0.23; questions the reranker got right, 0.38 or more on the handbook.
    rerank_dense_blend_below: float = Field(default=0.3, ge=0.0, le=1.0)
    # When no candidate clears rerank_min_score, this many of the best-ranked ones go
    # to the model anyway, marked as weak matches, and it decides whether they answer
    # the question (the answer then carries weak_matches). 0: refuse at once, as
    # before. Each cross-encoder scores on its own scale, so a fixed floor dropped the
    # passage that answered the question: "what are foundational models" scored 0.006
    # with MiniLM and 0.154 with jina against "Foundation models: You have trained ...".
    rerank_fallback_count: int = Field(default=3, ge=0, le=20)
    # Opt-in (0 = off): of the passages that cleared the floor, keep only those scoring
    # within this share of the way from the median candidate's score to the best one
    # ((score - median) / (top - median) >= this), and always the best two. Works on
    # any reranker's scale, and only ever trims the prompt — never turns an answer into
    # a refusal. A low-scoring sixth passage is ~1k tokens of prompt to read.
    rerank_relative_floor: float = Field(default=0.0, ge=0.0, le=1.0)
    # Favour newer documents among the passages kept for an answer: each is ordered by
    # its rerank score plus this times how recent its document is (1 for the newest kept,
    # 0 for one a year or more older). Nothing is added or dropped, and RRF is
    # untouched; the order decides which passages reach the prompt first. 0 = off.
    recency_boost_weight: float = Field(default=0.0, ge=0.0, le=1.0)
    # Put passages from a document whose file name says it was replaced ("archived",
    # "superseded", "deprecated", "obsolete", "outdated", "legacy", "old", "retired", as
    # a word: travel_policy_2019_archived.md) after the others: each is ordered by its
    # rerank score minus this. Skipped for a question about the past ("in 2019", "the old
    # policy"), as the recency boost is. Nothing is added or dropped. 0 = off. 0.3 since
    # pass 30 (owner-approved, measured: archive-trap questions hit@1 0.40 -> 1.0,
    # handbook 0.895 -> 1.0, questions about the past unchanged).
    archived_document_penalty: float = Field(default=0.3, ge=0.0, le=1.0)

    # Which provider writes answers: ollama (local, default), openai, openai_compatible or
    # anthropic.
    # Checked at startup (case-insensitive): a typo used to boot fine and then fail
    # every question with a 400 that blamed the client.
    llm_provider: Literal["ollama", "openai", "openai_compatible", "anthropic"] = "ollama"
    # Providers a question may pick per request (`llm_provider` on /questions*), as a
    # JSON list, e.g. ["ollama", "openai"]. Unset: LLM_PROVIDER and the self-hosted ones
    # (ollama, openai_compatible) — a paid provider (openai, anthropic) only when listed,
    # so a caller (anyone with the read key, or anyone at all without API_KEY) can't
    # switch to one at will. LLM_PROVIDER itself is always allowed.
    allowed_request_providers: (
        list[Literal["ollama", "openai", "openai_compatible", "anthropic"]] | None
    ) = None
    # Generation model for LLM_PROVIDER=ollama (an Ollama model name).
    llm_model: str = "llama3.1:8b"
    # Passage headers in the prompt name the pages their neighbour text comes from
    # ("page=4-6"), not only the passage's own page; citations are unchanged. Off.
    source_page_ranges: bool = False
    # Passage headers also give the document's own date when it has one
    # ("date=2019-03": a PDF or Office file's last-modified or creation property). Off.
    source_dates_in_prompt: bool = False
    # The answer prompt says a source answering the question in other words counts
    # ("plaster" for "first aid kit"): qwen2.5 declined colloquial questions with the
    # passage in hand. Off; measured in docs/history/PASSES.md (pass 32).
    answer_paraphrases: bool = False

    # A second provider asked when LLM_PROVIDER answers with a 429 or a 5xx, before
    # any text of the reply: ollama, openai, openai_compatible or anthropic. Empty = off.
    # The prompt, passages included, goes to it. Not used for a question that picked a
    # provider of its own. Its replies aren't cached.
    llm_fallback_provider: str = ""
    # The fallback's model (empty: that provider's own model setting).
    llm_fallback_model: str = ""
    # Sampling temperature for answers (0 = most deterministic).
    llm_temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    # Output-token budget of an answer (reasoning models get REASONING_TOKEN_HEADROOM
    # on top).
    llm_max_tokens: PositiveInt = 512
    # Longest wait for an LLM reply; local providers add prompt-reading time (below).
    llm_request_timeout_seconds: float = Field(default=60.0, gt=0.0)
    # Local providers (Ollama, OpenAI-compatible) send nothing while they read the
    # prompt, and LiteLLM hands its timeout to httpx as the longest silence allowed
    # (it turns an httpx.Timeout back into one number for Ollama), so a 6k-token prompt
    # on an M1 timed out before the first token. Each call's timeout grows by its
    # estimated prompt tokens divided by this rate (or by the slower rate this server
    # has been measured at). 0 turns the scaling off; hosted providers never scale.
    llm_prefill_tokens_per_second: float = Field(default=40.0, ge=0.0)
    # LiteLLM retries of a failed LLM call (0 = none).
    llm_num_retries: int = Field(default=0, ge=0)
    # Where Ollama listens (Compose's ollama profile: http://ollama:11434).
    ollama_base_url: str = "http://localhost:11434"
    # Ollama unloads a model from memory 5 minutes after its last use by default,
    # forcing a multi-second reload on the next question. Keeping it resident trades
    # idle RAM for eliminating that reload on every request after the first.
    ollama_keep_alive: str = "30m"
    # Context window requested from Ollama, and what the prompt is fitted to; 0 leaves it
    # to Ollama's own OLLAMA_CONTEXT_LENGTH: at 131072 llama3.1:8b took 23 GB, at 4096 a
    # full prompt lost its front (the grounding rules) unnoticed. Not a speed knob. 16384
    # holds the default six sources with their neighbours and 12 messages of history
    # (about 13,800 tokens at most); 8192 drops some of them.
    ollama_num_ctx: int = Field(default=16384, ge=0)
    # How many LLM calls this process sends Ollama at once. Ollama answers one request
    # at a time unless OLLAMA_NUM_PARALLEL says otherwise and queues the rest — where
    # each waiting request's timeout runs, so a second question timed out without ever
    # being read. Calls past this wait here instead (the stream says so), and their
    # timeout starts when they are sent. 0 = no limit (match a raised OLLAMA_NUM_PARALLEL).
    ollama_max_parallel: int = Field(default=1, ge=0)
    # The model's context window in tokens, for fitting the prompt into it. 0 (default)
    # uses OLLAMA_NUM_CTX when the provider is Ollama and that is set; for OpenAI and
    # Anthropic models, the window LiteLLM's bundled model table gives; else no fitting.
    # When known, the prompt drops the lowest-ranked context and then the oldest
    # history until it fits with LLM_MAX_TOKENS to spare — an over-long prompt had its
    # *front* (the grounding rules) silently cut by the model server.
    llm_context_window: int = Field(default=0, ge=0)
    # Opt-in (0 = off): the most estimated tokens a question's prompt may take, whatever
    # the window. Over it, neighbour text goes first (lowest-ranked passage first), then
    # whole lowest-ranked passages, then the oldest history. A local model reads a
    # prompt at ~70 tokens/s on an M1, so prompt size is most of the wait.
    prompt_token_budget: int = Field(default=0, ge=0)
    # Questions answered at once; past it a question gets 429 + Retry-After at once
    # instead of holding a request thread for a minute (api/admission.py). 0 = no cap.
    max_concurrent_questions: int = Field(default=4, ge=0)
    # Of those, how many may be summaries (POST /questions/summary*), which run for
    # minutes: without it four summaries held every slot and each question got 429.
    # 0 = no separate cap.
    max_concurrent_summaries: int = Field(default=2, ge=0)
    # How long a streamed answer goes on after its connection dropped, for the browser to
    # come back for the rest (api/answer_streams.py); it keeps its place among the
    # questions answered at once meanwhile. 0 = it stops with the connection.
    answer_resume_seconds: float = Field(default=30, ge=0, le=600)
    # The language answers are written in. Empty: the model's choice (usually the
    # question's, often English with English instructions); "match": the question's
    # language; or a language name ("German"). One fixed sentence in the system prompt,
    # so prompt prefix caching still applies.
    answer_language: str = Field(default="", max_length=40)
    # How answers are laid out: "default" (the model's choice), "bullets", "table"
    # (a Markdown table where the content allows it) or "brief" (two or three
    # sentences). One fixed sentence after the grounding rules, which it never
    # replaces. A question can ask for another (`answer_format`).
    answer_format: AnswerFormat = "default"
    # Requests per minute each client may make that change something (POST, PATCH,
    # DELETE on the API: questions, searches, uploads, feedback...) or that present a
    # wrong API key; past it, 429 + Retry-After (api/rate_limit.py). Reads and job polls
    # aren't limited, but for the whole-file downloads (the exports, a stored original,
    # a backup or migration bundle). 0 = off.
    rate_limit_per_minute: int = Field(default=0, ge=0)
    # Wrong API keys each client may present per minute, whatever RATE_LIMIT_PER_MINUTE
    # says (off by default, which left key guessing unlimited); past it, 429. 0 = off.
    failed_key_attempts_per_minute: int = Field(default=30, ge=0)
    # Finished answers kept for repeat questions (api/answer_cache.py); 0 turns the
    # cache off. Invalidated by every ingest, delete and tag change, and expired after
    # the TTL. Questions with conversation history are never cached.
    answer_cache_size: int = Field(default=256, ge=0)
    # How long a cached answer (and a cached LLM reply) is reused.
    answer_cache_ttl_seconds: float = Field(default=3600.0, gt=0.0)
    # Replies to identical LLM calls (the same messages, model and options) reused for
    # ANSWER_CACHE_TTL_SECONDS, whatever the corpus did meanwhile: retrieval, citations
    # and the trace still run; only the call is saved. 0 = off.
    prompt_cache_size: int = Field(default=256, ge=0, le=100_000)
    # OpenAI key, for LLM_PROVIDER=openai or a question that picks it. Hosted and
    # optional: uploads and indexing never call it.
    openai_api_key: SecretStr | None = Field(default=None)
    # Any server speaking the OpenAI chat-completions API — vLLM, llama.cpp's server,
    # LM Studio, LocalAI — selected with LLM_PROVIDER=openai_compatible (or per request).
    # Self-hostable like Ollama; the base URL is the one ending in /v1. The key is
    # optional: most local servers accept anything.
    openai_compatible_base_url: str = ""
    # Model name sent to the OpenAI-compatible server.
    openai_compatible_model: str = ""
    # Key for the OpenAI-compatible server, if it wants one.
    openai_compatible_api_key: SecretStr = SecretStr("")
    # Generation model for LLM_PROVIDER=openai.
    openai_model: str = "gpt-4o-mini"
    # Optional Anthropic (Claude) generation, selected with LLM_PROVIDER=anthropic or
    # per question. Like OpenAI it is a hosted add-on: upload, indexing and passage
    # search never call it, and embeddings stay local.
    anthropic_api_key: SecretStr | None = Field(default=None)
    # Generation model for LLM_PROVIDER=anthropic.
    anthropic_model: str = "claude-sonnet-5-5"
    # Reasoning models (gpt-5 family) spend hidden reasoning tokens out of the same
    # max_completion_tokens budget as the visible answer. "low" keeps that spend modest
    # while still reasoning; "minimal" nearly eliminates it. "" leaves the provider
    # default. Only sent to OpenAI models LiteLLM reports as reasoning-capable.
    openai_reasoning_effort: str = "low"
    # Extra output-token budget added ON TOP of llm_max_tokens for reasoning models, so
    # hidden reasoning tokens don't starve the visible answer (a 512 budget is entirely
    # consumed by reasoning on non-trivial questions, yielding an empty answer). Claude 5
    # and later think too, unasked (untested against the live API). Ignored
    # for non-reasoning models, which keep the plain llm_max_tokens budget.
    reasoning_token_headroom: PositiveInt = 3072

    # Largest single upload (and URL download) accepted.
    max_upload_bytes: PositiveInt = 50 * 1024 * 1024
    # POST /import: the largest backup zip (GET /export) accepted. Each original inside
    # is still held to max_upload_bytes.
    max_import_bytes: PositiveInt = 256 * 1024 * 1024
    # Largest migration bundle POST /admin/migrate/import accepts (every workspace's
    # originals and index snapshot in one file).
    max_migrate_bytes: PositiveInt = 8 * 1024 * 1024 * 1024
    # Entries each backup inside a migration bundle may hold (one per original and per
    # kept version): an uploaded backup's cap (200,000) refused a large corpus's bundle.
    # Reading a zip's directory takes about 500 bytes per entry.
    max_migrate_members: PositiveInt = 1_000_000
    # POST /documents/archive: a zip of documents, each indexed as its own. At most this
    # many members are looked at; what they expand to in all is held to
    # MAX_IMPORT_BYTES, and each one to MAX_UPLOAD_BYTES. The zip itself may be up to
    # MAX_IMPORT_BYTES too (request_guard.body_limit).
    max_archive_members: PositiveInt = 500
    # Refuse uploads, imports and backups (507) while the disk they write to has less
    # than this free; 0 = no check.
    min_free_bytes: int = Field(default=0, ge=0)
    # Fail a document that chunks into more passages than this (0 = no limit): one
    # enormous file otherwise holds an indexing worker for hours.
    max_chunks_per_document: int = Field(default=0, ge=0)
    # A Markdown file's front matter ``tags:`` become its document's tags when it is
    # indexed (new or changed) without tags of its own.
    front_matter_tags: bool = False
    # Index what an Office file hides from its reader: hidden and very hidden XLSX
    # sheets, DOCX and RTF text formatted hidden, hidden PPTX slides. Off: they are left out,
    # as the HTML parser leaves out hidden elements (a hidden sheet of salaries became
    # citable text). Applies when a document is next indexed.
    # Struck-out text (Word, PowerPoint, HTML, RTF, OpenDocument) is left out the same way.
    index_hidden_content: bool = False
    # Read the files attached to an email (.eml, .msg, .mbox), and messages forwarded in
    # it, as part of it: "invoice.pdf › Totals". Off: the job result says how many were
    # left out. Turning it on lists the emails already indexed as stale.
    index_email_attachments: bool = False
    # At startup, a workspace whose index holds no document while its originals are kept
    # (a lost Qdrant volume) is reported (NOTIFY_URL, event index_lost); with this on it
    # is also rebuilt from those originals, as POST /admin/rebuild would.
    auto_rebuild_lost_index: bool = False
    # POST /documents/from-sitemap: the most pages one sitemap or feed adds.
    sitemap_max_pages: PositiveInt = 100
    # Largest passage, in the dense model's tokens.
    # Real dense-model subword tokens (api/chunking.py counts with the model's own
    # tokenizer). bge-small hard-truncates at 512 tokens; the chunker reserves headroom
    # for the contextual-embedding prefix and never exceeds this budget, so the embedded
    # string fits the model. 448 leaves margin under 512 for special tokens and the
    # prefix. Changing this alters chunk contents — re-upload documents for consistency.
    chunk_size_tokens: PositiveInt = 448
    # Tokens repeated between consecutive chunks of a section (must be below
    # CHUNK_SIZE_TOKENS; clamped to half the window).
    chunk_overlap_tokens: int = Field(default=100, ge=0)
    # Markdown heading sections shorter than this are folded into a neighboring
    # section before chunking, so a one-line subsection doesn't become its own
    # low-information, hard-to-retrieve chunk.
    min_section_words: int = Field(default=40, ge=0)

    # CSV rows per section: a CSV upload is grouped into sections of this many data
    # rows (each row rendered as "col: value; ..."), so citations point at a labeled
    # row range instead of one giant section.
    csv_rows_per_section: int = Field(default=50, ge=1)

    # PDF work limits. A PDF over max_pdf_pages is refused (400) before any page is
    # read; only the first max_ocr_pages text-less pages are OCR'd (200 dpi each, the
    # slowest step by far), the rest skipped with a warning. Without them a small file
    # of thousands of blank pages held both ingest workers for hours.
    max_pdf_pages: int = Field(default=2000, ge=1)
    # Most text-less PDF pages OCR'd per document (see above).
    max_ocr_pages: int = Field(default=100, ge=0)
    # An XLSX workbook with more cells than this (counted across sheets, empty ones
    # included as openpyxl reads them) is refused. Every cell is held as text while the
    # sheet is rendered; this bounds a small file that declares a huge sheet.
    max_spreadsheet_cells: int = Field(default=200_000, ge=1)
    # Each upload is parsed in a child process that is stopped after this many seconds
    # (api/parse_isolation.py): a pathological file used to hold an ingest worker
    # indefinitely, competing with questions for the GIL. 0 parses in the API process
    # with no limit.
    parse_timeout_seconds: float = Field(default=300.0, ge=0)
    # An address-space cap (MB) on that child process, Linux only (ignored elsewhere and
    # when PARSE_TIMEOUT_SECONDS is 0): a parser running away fails the one document with
    # a named error instead of drawing the container's OOM killer. 0 = no cap. Address
    # space is larger than resident memory (native libraries map a lot); leave headroom.
    parse_memory_limit_mb: int = Field(default=0, ge=0)

    # Chunks are embedded and upserted in batches of this size rather than all at
    # once, so a single huge document reports incremental job progress and never
    # holds one giant embedding call in memory.
    ingest_batch_size: PositiveInt = 64
    # Documents indexed at the same time (the ingest pool's threads). Each one holds a
    # document's parsed text and vectors in memory, and they share the embedding model:
    # more is faster on a big folder only with cores and memory to spare.
    ingest_workers: int = Field(default=2, ge=1, le=32)
    # Points written per Qdrant upsert, independent of the embedding batch above. Each
    # upsert is a round trip with wait=True under the filename lock, so writing a
    # 1,000-chunk document in 64-point calls held the lock through 16 of them.
    ingest_upsert_batch_size: PositiveInt = 256
    # A re-upload, re-index, URL refresh or watched-folder change reuses the stored
    # vectors of every chunk that didn't change (same point id — filename, page,
    # section and text — and same chunking fingerprint) and embeds only the rest.
    # False embeds every chunk again.
    ingest_reuse_vectors: bool = True
    # Re-index stale documents in the background (api/auto_reindex.py): after an
    # upgrade that changes chunking, or a chunk-setting change, every document with a
    # stored original (RAW_DOCUMENT_DIR) is brought up to date without anyone clicking
    # "re-index all". At most AUTO_REINDEX_BATCH of its jobs run at once, so uploads
    # still get through; the next are queued as those finish. Off by default.
    auto_reindex_stale: bool = False
    # Most of the background re-index's jobs running at once.
    auto_reindex_batch: PositiveInt = 4
    # With JOB_STORE_BACKEND=sqlite: a re-index or URL fetch a restart cut off is started
    # again (once) at startup, as POST /documents/jobs/{id}/retry would.
    requeue_interrupted_jobs: bool = True
    # Scheduled backups (api/scheduled_backup.py): the /export zip of every workspace
    # written to BACKUP_DIR/<workspace>/ every BACKUP_INTERVAL_HOURS, the newest
    # BACKUP_KEEP of each kept. Empty = off.
    backup_dir: str = ""
    # Hours between scheduled backups of each workspace.
    backup_interval_hours: PositiveFloat = 24
    # Scheduled backups kept per workspace (newest first).
    backup_keep: PositiveInt = 7
    # Days the backups of a deleted workspace (set aside in BACKUP_DIR/.deleted/) are
    # kept before the scheduler removes them. 0 = kept until removed by hand.
    backup_deleted_keep_days: int = Field(default=0, ge=0)
    # Originals of each scheduled backup parsed and chunked right after it is written (a
    # restore drill, POST /backups/{name}/drill's, nothing indexed): a backup whose
    # originals no longer make documents with this server's parsers fails, and is
    # reported, the day it is written. A few at random each time; 0 = no drill.
    backup_drill_sample: int = Field(default=3, ge=0, le=100)
    # Run after each scheduled backup is written and checked, with the backup's path as
    # its last argument (no shell: e.g. "rclone copy --no-traverse" plus a remote, or
    # "cp" plus a mounted share's folder) — a copy somewhere other than this disk. Empty =
    # none. A command that fails or runs past BACKUP_COPY_TIMEOUT_SECONDS fails the
    # backup (reported like any other failure).
    # The command doesn't get the server's own keys (api/scheduled_backup.py).
    backup_copy_command: str = ""
    # How long BACKUP_COPY_COMMAND may run before the copy (and the backup) fails.
    backup_copy_timeout_seconds: PositiveInt = 1800
    # Where background imports keep their uploaded zip while they run, and uploads wait
    # to be indexed; with it set, what a restart cut off goes on at startup. Empty: the
    # system temp directory (uploads: memory), and a restart forgets them.
    import_spool_dir: str = ""
    # Background imports (zips, backups, bundles) waiting for the import thread past
    # which another is refused with 429 before its file is copied: each waiting one keeps
    # a spooled copy on disk. 0 = no limit.
    max_waiting_imports: int = Field(default=8, ge=0)
    # A webhook told when unattended work fails (api/notify.py); empty = off.
    notify_url: str = ""
    # Which events (comma-separated; empty = all): backup_failed, watch_gave_up,
    # reindex_failed, url_refresh_failed, config_warning, import_failed,
    # import_finished, index_lost, ingest_failed, original_not_kept,
    # watch_deletions_held, batch_finished, answer_changed, store_damaged.
    notify_events: str = ""
    # "json": {"text": ...} (Slack-compatible); "text": plain text + a Title header (ntfy).
    notify_format: Literal["json", "text"] = "json"
    # Allow a NOTIFY_URL on a private address (a service on your LAN).
    notify_allow_private: bool = False
    # At most one notification per event in this many seconds (repeats are counted).
    notify_min_interval_seconds: int = Field(default=3600, ge=0)
    # Upload bytes allowed to sit queued or in progress at once. Every accepted upload
    # holds its full content in memory until its ingest job finishes, and the executor
    # queue itself is unbounded — past this budget uploads get 503 + Retry-After
    # instead of growing memory without limit. An empty backlog always admits one.
    ingest_max_pending_bytes: PositiveInt = 512 * 1024 * 1024

    # Finished background ingest jobs beyond this count are pruned oldest-first, so
    # a long-running process doesn't accumulate unbounded job history in memory —
    # same tradeoff/pattern as trace_max_retained below. Failed ones are kept apart, as
    # many again, so later uploads don't push them out. It also caps the jobs queued
    # or running at once (IngestBacklog): past it an upload gets 503 + Retry-After
    # even with byte budget left, so the store never evicts a job still in flight.
    ingest_jobs_max_retained: PositiveInt = 50
    # The document listing (GET /documents) is read by scrolling every point, and kept
    # between changes made by this process, which it updates in place. This only bounds
    # how long a change made by *another* process (a second API worker, the eval
    # harness's ingest) can go unseen. It was 30 s, which made the panel rescan a large
    # collection twice a minute for writes a single-process deployment never has.
    document_listing_ttl_seconds: float = Field(default=300.0, gt=0)

    # Where ingest job status is kept: "memory" or "sqlite" (JOB_STORE_PATH).
    # "memory" (default) matches every prior release: jobs are lost on restart, and a
    # client polling a job whose process just restarted gets a 404 even if the ingest
    # actually succeeded in Qdrant. "sqlite" persists job status to job_store_path
    # (stdlib sqlite3, no new dependency) so that poll survives a restart. Traces
    # remain in-memory-only either way — see api/tracing.py's TraceStore docstring.
    job_store_backend: Literal["memory", "sqlite"] = "memory"
    # Only read when job_store_backend="sqlite". The containing directory (created if
    # missing) must be writable (in Docker, under /app/data: the docrag_data volume);
    # startup fails naming the setting otherwise (api/storage.py).
    job_store_path: str = "./data/jobs.db"

    # Keep each uploaded original in this directory (needed for re-index, backups with
    # originals, versions and rebuilds). Unset = originals are discarded.
    # None (default) matches every prior release: an uploaded document's raw bytes are
    # discarded once ingestion is queued — no "download original", and a future
    # chunking/embedding change needs every document manually re-uploaded. Setting
    # this to a directory keeps a copy of each upload (keyed by its normalized
    # basename filename) and exposes it via GET /documents/{filename}/original. Same
    # writable-directory/volume requirement as job_store_path. It also enables
    # POST /documents/{filename}/reindex (and the bulk POST /documents/reindex), which
    # re-chunk and re-embed a document from its stored original.
    raw_document_dir: str | None = None

    # Capture thumbs up/down on answers (POST /feedback, GET /feedback).
    # False (default): no answer-feedback capture, matching every prior release. When
    # true, POST /feedback (thumbs up/down, from ChatMessage.tsx) is enabled and
    # PublicConfigResponse.feedback_enabled tells the frontend to render the buttons.
    # Stores to feedback_store_path — its own sqlite3 file (stdlib, no new
    # dependency), independent of job_store_backend: this feature works regardless of
    # whether the operator has also opted the job store into sqlite persistence.
    feedback_enabled: bool = False
    # The feedback sqlite file (with FEEDBACK_ENABLED).
    feedback_store_path: str = "./data/feedback.db"
    # With RAW_DOCUMENT_DIR: how many earlier versions of each original a re-upload keeps
    # (GET /documents/{f}/versions, POST .../versions/{v}/restore). 0 = none (default).
    raw_document_versions: int = Field(default=0, ge=0, le=50)
    # Oldest ratings are dropped past this many rows (~6 KB each at most).
    feedback_max_rows: PositiveInt = 50_000
    # Ratings older than this many days are dropped as new ones come in (they carry the
    # question asked). 0 (default) = kept until FEEDBACK_MAX_ROWS pushes them out.
    feedback_retention_days: int = Field(default=0, ge=0, le=36_500)
    # Shared answers (api/shares.py; off by default): "Share" on an answer or a
    # conversation stores a frozen copy, opened by link by anyone whose key may use
    # that workspace (POST/GET /shares). Stored in SHARE_STORE_PATH, not in backups.
    shares_enabled: bool = False
    # The shares sqlite file (with SHARES_ENABLED).
    share_store_path: str = "./data/shares.db"
    # Shares a workspace may hold at once; past it, a new one is refused (409).
    share_max_per_workspace: int = Field(default=200, ge=1, le=10_000)
    # Days a share stays readable (0 = until deleted).
    share_ttl_days: int = Field(default=30, ge=0, le=3650)
    # Largest share accepted (the passages' text included), in bytes.
    share_max_bytes: int = Field(default=2 * 1024 * 1024, ge=64 * 1024, le=32 * 1024 * 1024)
    # Keep each person's conversations on the server too, so they find them on another
    # device (GET/PUT/DELETE /chats). A person is a named key (API_KEYS_FILE) or a user
    # signed in through the proxy: with one shared key, or none, everyone who uses the
    # server sees the same history. Off by default; not in backups.
    chat_history_enabled: bool = False
    # The chat history sqlite file (with CHAT_HISTORY_ENABLED).
    chat_history_path: str = "./data/chats.db"
    # Conversations kept per person; past it, a new one is refused (507) until some go.
    chat_history_max_conversations: int = Field(default=1000, ge=1, le=100_000)
    # Largest conversation accepted (the passages' text included), in bytes.
    chat_history_max_bytes: int = Field(default=4 * 1024 * 1024, ge=64 * 1024, le=8 * 1024 * 1024)
    # Questions asked again on a schedule (POST /schedules, full key), with a notice to
    # NOTIFY_URL when the answer changes. One is only put to the model when a document or
    # a setting its answer depends on changed. Off by default; not in backups.
    scheduled_questions_enabled: bool = False
    # The scheduled questions sqlite file (with SCHEDULED_QUESTIONS_ENABLED).
    scheduled_questions_path: str = "./data/schedules.db"
    # Scheduled questions a workspace may have; past it, a new one is refused (409).
    scheduled_questions_max_per_workspace: int = Field(default=50, ge=1, le=1000)
    # A persistent log of every question and summary asked (text, workspace, how it went,
    # best passage score), for "what do people ask that the documents don't cover?"
    # (GET /query-log, full key). Off by default: it keeps what users typed. Its own
    # sqlite file; never in a backup. Oldest rows go past QUERY_LOG_MAX_ROWS.
    query_log_enabled: bool = False
    # The query log's sqlite file (with QUERY_LOG_ENABLED).
    query_log_path: str = "./data/query_log.db"
    # Oldest query-log rows are dropped past this many.
    query_log_max_rows: PositiveInt = 20_000
    # Logged questions older than this many days are dropped as new ones come in: on a
    # quiet server the row cap alone kept what people typed for years. 0 (default) = by
    # QUERY_LOG_MAX_ROWS only.
    query_log_retention_days: int = Field(default=0, ge=0, le=36_500)
    # Keep the audit events (deletes, uploads, re-indexes, restores...) in this sqlite
    # file, newest AUDIT_LOG_MAX_ROWS, for GET /admin/audit: log lines rotate away. "" = off.
    audit_log_path: str = ""
    # Oldest audit rows are dropped past this many.
    audit_log_max_rows: PositiveInt = 100_000
    # Per-workspace relevance settings (PUT /workspaces/{name}/settings) are kept here
    # (sqlite) to survive a restart; empty keeps them in memory only.
    workspace_settings_path: str = ""
    # Each workspace's word list (PUT /workspaces/{name}/glossary: "PTO" means "annual
    # leave") is kept here (sqlite); empty keeps it in memory only.
    glossary_path: str = ""
    # Record each candidate's rank on the dense and the sparse leg in its trace (which
    # side found it). Free when fusion runs in the app; with Qdrant's own fusion it
    # costs one more query per question, so it is off by default.
    trace_leg_ranks: bool = False
    # POST /query-log/recheck stops searching after this long and returns what it has
    # (stopped_early): a proxy times a long request out (nginx's default is 60 s). 0 =
    # no limit.
    recheck_time_budget_seconds: float = Field(default=45.0, ge=0)

    # After rerank, each selected chunk's context is expanded with up to this many
    # neighboring chunks (by chunk_ordinal) on each side from the same document —
    # small-to-big retrieval: rerank on tight chunks, generate on richer context.
    # 0 disables expansion entirely.
    context_neighbor_radius: int = Field(default=1, ge=0)
    # Caps the neighbour text added on each side of a chunk, in characters: the text
    # nearest the chunk is kept, cut at a word boundary. 0 = no cap (the default).
    # Neighbours are most of the prompt, and prefill is most of the wait before the first
    # token. 300 was measured only at CHUNK_SIZE_TOKENS=96 (about 1s less prefill on
    # qwen2.5, same answers on 11 questions); at the default chunk size it would drop
    # most of each neighbour, which hasn't been measured (docs/architecture.md "Latency").
    context_neighbor_max_chars: int = Field(default=0, ge=0)

    # Post-rerank diversity/dedup: after scoring, drop a survivor that is a near-
    # duplicate of a higher-ranked kept chunk (same-document neighbor within
    # context_neighbor_radius ordinals, whose expanded contexts would nearly coincide,
    # OR word-shingle Jaccard >= context_diversity_max_similarity). Freed slots refill
    # from lower-ranked survivors, so context still gets up to rerank_top_k *distinct*
    # chunks. Pure selection after scoring — rerank scores/order are untouched.
    context_diversity_enabled: bool = True
    # Word-shingle similarity at which a passage counts as a near-duplicate.
    context_diversity_max_similarity: float = Field(default=0.6, gt=0.0, le=1.0)

    # Extra browser origins allowed to call the API (JSON list).
    # Inert in the primary paths (dev uses the Vite proxy, prod serves the frontend
    # same-origin via StaticFiles) — a fallback for a contributor who points a
    # separately-running frontend directly at this API instead of using the proxy.
    cors_allow_origins: list[str] = Field(default_factory=list)
    # Refuse requests a browser sends on another site's behalf: a guarded route asked by
    # a host name that isn't this server's (DNS rebinding), and a change whose Origin is
    # another site's (a form on any page could post to a local server with no key).
    # IP addresses and localhost always pass; other host names must be listed in
    # ALLOWED_HOSTS (or be a CORS_ALLOW_ORIGINS host) — for every client, the CLI and
    # MCP too when they use such a name. Clients that send no Origin (the CLI, MCP,
    # curl) skip only the Origin check.
    cross_site_guard: bool = True
    # Host names this server is reached by besides localhost and IP addresses (JSON
    # list, e.g. ["docs.example.com"]): the name behind a reverse proxy, or a container's
    # service name. "*" allows any Host (an Origin must still be this server's own, a
    # CORS origin or a named host here).
    allowed_hosts: list[str] = Field(default_factory=list)

    # Load the embedding and reranking models at startup instead of on the first request.
    # Off by default: the embedding/reranker models are lazy-loaded on first use, so a
    # cold-start warmup at boot moves that (potentially tens-of-seconds) cost earlier,
    # surfacing a misconfigured MODEL name at startup instead of on a user's first
    # question. Left opt-in rather than on-by-default because the warmup path reads
    # this setting directly (not through FastAPI's DI), which sidesteps test fixtures'
    # dependency overrides — an operator-set `true` in a real `.env` would otherwise
    # also trigger real model downloads during local test runs against that same file.
    # Note: the default reranker (jina-reranker-v2, int8 export) is ~0.28 GB (~1.1 GB
    # for fp32) — enabling warmup or asking the first question after a config change
    # pays that download cost once.
    warmup_models: bool = False
    # With WARMUP_MODELS and LLM_PROVIDER=ollama: also have Ollama load LLM_MODEL at boot,
    # in the background (startup doesn't wait for it), so the first question doesn't
    # pay the model load. Doesn't change answers.
    warmup_llm: bool = True
    # With WARMUP_MODELS: warm the models on a thread instead of before the server starts
    # answering. /health and the UI answer at once (a first boot downloads ~0.5 GB of
    # models first); /health/ready says "warming" (503) until they are loaded, and a
    # question asked meanwhile waits for the model it needs. Doesn't change answers.
    warmup_in_background: bool = False

    # OpenTelemetry traces (needs the otel extra): a span per request (not /health or
    # /metrics), per outgoing HTTP call (without its query string) and per LLM call
    # (provider, model and token counts; never the prompt or the answer), sent over
    # OTLP/HTTP to the collector OTEL_EXPORTER_OTLP_ENDPOINT names. Off.
    otel_enabled: bool = False
    # The service.name the spans carry.
    otel_service_name: str = "docrag"
    # Share of requests traced (0-1); a request whose caller sent a sampled trace
    # parent follows that decision.
    otel_sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)

    # The cross-encoder reads at most this many characters of each passage (its
    # filename and section prefix included); 0 = all of it. Faster, and it can change
    # which passages are kept. 800 (owner-approved, pass 29; was 0): measured with
    # RERANK_CANDIDATES=40, see there; the generation prompt still gets whole passages.
    rerank_max_passage_chars: int = Field(default=800, ge=0, le=100_000)
    # Which part of a passage longer than that cap the cross-encoder reads: "head" (its
    # start) or "best" (the cap-sized run of sentences sharing the most content words
    # with the question; the filename and section prefix stays). Measured, not
    # adopted (pass 42); "best" changes which passages are kept.
    rerank_passage_window: Literal["head", "best"] = "head"
    # PDF tables indexed with each row naming its columns ("| City: Paris; Meal: 60 |"),
    # so a table split across passages keeps them. Off. Changes indexed text: turning it
    # on lists every document as chunked under older settings, to re-index.
    pdf_table_rows: bool = False
    # OCR lines the engine is less sure of than this (0-1) are left out; 0 = keep all.
    # This and the next two change indexed text, as PDF_TABLE_ROWS does.
    ocr_min_confidence: float = Field(default=0.0, ge=0, le=1)
    # OCR lines ordered top to bottom, then left to right, instead of as detected.
    ocr_reading_order: bool = False
    # Also OCR large pictures on PDF pages that have text (charts, scanned figures),
    # within MAX_OCR_PAGES pictures per document. Needs the ocr extra.
    ocr_images_on_text_pages: bool = False

    # Startup takes an exclusive lock on this file and refuses when another process
    # holds it: the server's locks, queues and background tasks live in one process's
    # memory (api/process_lock.py). Same host only. Empty = no check.
    process_lock_path: str = "./data/docrag.lock"

    # Per-query debug traces (retrieval candidates, rerank keep/drop decisions, the
    # full generation prompt, stage timings) held in an in-memory ring buffer — same
    # persistence tradeoff as IngestJobStore: lost on restart, fine for debugging a
    # running instance. trace_max_retained caps memory use for large prompts/candidate
    # lists; oldest traces are pruned first once the cap is exceeded.
    trace_enabled: bool = True
    # Traces kept in memory (oldest dropped first).
    trace_max_retained: PositiveInt = 100
    # Also keep traces in this sqlite file ("" = memory only): they then survive a
    # restart and outlive the ring, so a cached answer's or a feedback row's trace id
    # still opens. Holds prompts, so passages and what users typed. Oldest rows go past
    # TRACE_STORE_MAX_ROWS. Never part of a backup.
    trace_store_path: str = ""
    # Oldest archived traces are dropped past this many.
    trace_store_max_rows: PositiveInt = 5000

    # Conversation memory: the client sends recent prior turns with each question
    # (the server stays stateless — no session store). When history is present, one
    # extra LLM call rewrites the follow-up into a standalone retrieval query before
    # embedding/search/rerank, so "what about the second one?" doesn't get embedded
    # literally. Generation always sees the raw history either way; this only gates
    # the condense step.
    conversation_condense_enabled: bool = True
    # Server-side truncation cap (most recent messages kept) — independent of the
    # request schema's own cap, so an operator can tighten it without a schema change.
    conversation_max_history_messages: int = Field(default=12, ge=0)
    # Opt-in (0 = off): earlier answers sent to the answering model are cut to this many
    # characters each (the condense step keeps its own 1500). The question already
    # carries its resolved meaning ("Read with the conversation as: ...").
    generation_history_assistant_chars: int = Field(default=0, ge=0)
    # The condense call only needs to produce one rewritten sentence — capped well
    # below llm_max_tokens so a runaway rewrite can't burn the generation token budget.
    condense_max_tokens: PositiveInt = 128
    # Follow-up rewrites remembered (the same question, history, provider and model):
    # Retry, an edited follow-up asked again and other tabs skip the condense call.
    # 0 = off.
    condense_cache_size: int = Field(default=256, ge=0, le=100_000)

    # Multi-query expansion (default OFF): when enabled, one LLM call rewrites the
    # query into query_expansion_count alternative phrasings; each is embedded and
    # hybrid-searched, and the result lists are RRF-fused (same pinned rrf_k) before a
    # single rerank. Adds one LLM round-trip per question, so it stays opt-in.
    query_expansion_enabled: bool = False
    # Alternative phrasings asked for when QUERY_EXPANSION_ENABLED.
    query_expansion_count: int = Field(default=3, ge=1, le=8)
    # Output budget of the query-expansion call.
    query_expansion_max_tokens: PositiveInt = 192

    # Compound-question decomposition (default OFF): a question that asks about several
    # things ("the leave, expense and IT policies") is split by one LLM call into
    # standalone parts, each searched and reranked on its own, their passages taken in
    # turn — scored against the whole question, the cross-encoder ranked each part's
    # passages under the bar. Only questions that look compound (and, a comma,
    # versus, compare, both, between) make the call.
    query_decomposition_enabled: bool = False
    # Most parts a question is split into.
    query_decomposition_max_parts: int = Field(default=3, ge=2, le=5)
    # Output budget of the decomposition call.
    query_decomposition_max_tokens: PositiveInt = 160
    # A second search when an answer says the documents don't cover the question: the
    # question again beside one with the names and figures the first passages hold
    # (each searched on its own, passages taken in turn, as decomposition's parts), and
    # one more answer, kept only when it answers. No extra call when nothing new is
    # found. /questions only (the stream sends its sources before the answer).
    # Measured, not adopted (pass 42); off.
    insufficient_context_second_hop: bool = False

    # Multi-hop retrieval: a second search, before the answer, for what the first
    # search's best passage points to (the team a project names, the office a team works
    # from), its passages taken in turn with the question's. "entities": the words of
    # the passage's sentence about the question that the question doesn't hold (no
    # model call); "model": one short LLM call writes that search (or none). The second
    # search's passages count only when they clear the bar. Not for a decomposed
    # question's parts or a trace's rerun; across workspaces, each searches its own (a
    # model call each in "model"). Off (measured, pass 44).
    multi_hop_retrieval: Literal["off", "entities", "model"] = "off"
    # Output budget of the "model" mode's call.
    multi_hop_max_tokens: PositiveInt = 48

    # A question asking for a total, an average, a highest or a count, answered from a
    # spreadsheet: worked out over every row of the sheet, not the few the answer reads.
    # One short LLM call says what to calculate (never the figure itself), only when the
    # question asks for one and a passage found is from a spreadsheet. Needs the stored
    # originals (RAW_DOCUMENT_DIR).
    spreadsheet_calculations: bool = False
    # Output budget of that call.
    spreadsheet_calculations_max_tokens: PositiveInt = 300

    # POST /extractions: named fields (a contract's value, its start date, ...) read out
    # of each of up to 50 documents, every value cited: one LLM call per document, or a
    # few for a long document with many fields. Off.
    extraction_enabled: bool = False
    # Registers: an extraction kept as a table of the workspace (POST /registers, full
    # key), in this sqlite file, its rows read again as documents are added or change.
    # That costs model calls on its own, a document's at a time. Needs EXTRACTION_ENABLED
    # to make or update one. Empty = off.
    register_store_path: str = ""
    # New and changed documents read for the registers in one pass (one a minute), over
    # all of them: each is one model call, or a few for a long document.
    register_documents_per_pass: int = Field(default=10, ge=1, le=1000)
    # A question about several documents ("Which contracts end in 2026?") answered from a
    # register's rows as well: one short LLM call fills in the filter, code applies it, and
    # the rows that fit join the answer's sources. The answer says what the register can't:
    # values that couldn't be compared, documents changed or not read yet.
    register_answers: bool = False

    # /v1/chat/completions and /v1/models: DocRAG as an OpenAI-compatible server, for chat
    # clients that know that format (its base URL is http://<this server>/v1, its key
    # API_KEY or any other key of this server). Each message is asked as a question over
    # the documents, with the sources listed under the answer. Off.
    chat_completions_enabled: bool = False

    # Zero-citation retry (default ON): if a non-insufficient answer comes back with no
    # [n] citation markers though sources were available, retry once with a stricter
    # reminder to cite. Never loops; falls back to the original answer if the retry
    # still lacks citations. See api/generation.py.
    citation_retry_enabled: bool = True
    # How an uncited answer gets its citations. "llm": the retry above (a second full
    # generation — about a minute on a local model). "backfill": each answer sentence
    # a source plainly states (most of its content words, in one or two adjacent
    # sentences of the source) gets that source's [n]; no LLM call. "auto" (default):
    # backfill first for local providers (Ollama, OpenAI-compatible), the LLM retry only
    # when nothing matched; the LLM retry for hosted providers. "off": neither (as
    # CITATION_RETRY_ENABLED=false).
    citation_retry_mode: Literal["auto", "llm", "backfill", "off"] = "auto"
    # A streamed answer cut off at the output limit is continued in the same stream,
    # up to this many times (0 = off: the reader presses Continue).
    auto_continue_max: int = Field(default=0, ge=0, le=5)

    # Each answer's sentences checked against the passages it cites (no LLM, no search):
    # `verification` on /questions and the stream's `done` lists what a passage
    # supports, what none does, and what states other numbers, for the UI to mark.
    answer_self_check: bool = True
    # The self-check's second look (0 = off): a sentence whose words its passages
    # don't hold is scored against them by the reranker, and one scoring at least this
    # much counts as supported — a paraphrase the word match misses. One reranker
    # call per such sentence.
    self_check_meaning_bar: float = Field(default=0.0, ge=0.0, le=1.0)

    # Suggested follow-up questions (default OFF: one more LLM call per answer, which on
    # a local model is seconds). When on, an answer that cited its sources gets up to
    # FOLLOWUP_COUNT short questions those sources can answer, sent after the answer
    # (a `followups` frame after `done` on the stream; `followups` on /questions).
    followups_enabled: bool = False
    # Most follow-up questions suggested per answer.
    followup_count: int = Field(default=3, ge=1, le=5)
    # Output budget of the follow-up call.
    followup_max_tokens: PositiveInt = 128

    # Separate corpora on one server (api/workspaces.py), off by default: each is its own
    # Qdrant collection (QDRANT_COLLECTION__ws_<name>) and originals directory, chosen
    # per request with the X-Workspace header and created with POST /workspaces. Not
    # access control — any key that can use the API can use every workspace.
    workspaces_enabled: bool = False

    # Keep a workspace's index in step with a folder (api/watch.py): every
    # WATCH_INTERVAL_SECONDS, new and changed supported files are indexed like uploads.
    # Empty (default) = off. WATCH_DELETE_MISSING also deletes the document of a file
    # that disappears — only ones the watcher saw in the folder itself. WATCH_WORKSPACE
    # names the workspace it indexes into (needs WORKSPACES_ENABLED; created at startup
    # if it doesn't exist yet); empty = the default workspace.
    watch_dir: str = ""
    # Seconds between scans of the watched folders.
    watch_interval_seconds: float = Field(default=30.0, ge=2.0, le=86_400.0)
    # Delete the document of a watched file that disappears (only files the watcher
    # saw in the folder itself).
    watch_delete_missing: bool = False
    # Name a watched file by its path under the folder ("reports/2024/q1.pdf") instead
    # of its base name, so same-named files in different folders are all indexed.
    watch_keep_paths: bool = False
    # Workspace WATCH_DIR indexes into (needs WORKSPACES_ENABLED); empty = default.
    watch_workspace: str = ""
    # A watched file whose read fails, or whose indexing job fails, is tried again after
    # WATCH_INTERVAL_SECONDS x 2^n (at most WATCH_RETRY_MAX_SECONDS), up to
    # WATCH_MAX_RETRIES times; then it waits until the file changes. 0 = never retried.
    watch_max_retries: int = Field(default=3, ge=0, le=100)
    # Longest wait between retries of a failing watched file (see above).
    watch_retry_max_seconds: float = Field(default=3600.0, ge=2.0, le=604_800.0)
    # Which files under WATCH_DIR are watched: comma-separated glob patterns. One with
    # no "/" matches a file name ("*.py"), one with a "/" the path under WATCH_DIR
    # ("drafts/*"). With WATCH_INCLUDE set only matching files are; WATCH_EXCLUDE
    # leaves matching files (and directories, by name) out. An excluded file is never
    # deleted by WATCH_DELETE_MISSING. Empty = every supported file.
    watch_include: str = Field(default="", max_length=4000)
    # Glob patterns of watched files and directories to leave out (see above).
    watch_exclude: str = Field(default="", max_length=4000)
    # More watched folders, each into its own workspace: "path=>workspace;path2=>ws2"
    # (no "=>workspace": the default one). Alongside WATCH_DIR, with the same interval,
    # filters and deletion rule; the same folder twice, or one inside another, stops
    # startup.
    watch_dirs: str = Field(default="", max_length=8000)

    # An S3-compatible bucket (AWS S3, MinIO, R2, ...) watched like a folder (api/
    # s3_source.py): its supported objects under S3_PREFIX indexed into S3_WORKSPACE and
    # kept in step every S3_INTERVAL_SECONDS. Empty: off. WATCH_INCLUDE/EXCLUDE's rules
    # with S3_INCLUDE/S3_EXCLUDE; an object is read once it is unchanged across two
    # listings, as a watched file is.
    s3_bucket: str = ""
    # The service's address (https://s3.eu-west-1.amazonaws.com, http://minio:9000).
    s3_endpoint: str = "https://s3.amazonaws.com"
    # Only objects whose key starts with this ("reports/").
    s3_prefix: str = ""
    # The region requests are signed for (MinIO accepts us-east-1).
    s3_region: str = "us-east-1"
    # path: https://endpoint/bucket/key (MinIO, most); virtual: https://bucket.endpoint/key.
    s3_addressing: Literal["path", "virtual"] = "path"
    # The access key and its secret (a key that can list and read the bucket, no more).
    s3_access_key_id: str = ""
    # The access key's secret.
    s3_secret_access_key: SecretStr = SecretStr("")
    # A temporary credential's session token, if it is one.
    s3_session_token: SecretStr = SecretStr("")
    # Allow an http:// endpoint (a MinIO on the same host or network); https otherwise.
    s3_allow_http: bool = False
    # How often the bucket is listed.
    s3_interval_seconds: float = Field(default=300.0, ge=10.0, le=86_400.0)
    # Delete the documents of objects gone from the bucket (only ones it indexed; never
    # after a listing that failed part way, nor when it lists nothing at all).
    s3_delete_missing: bool = False
    # Keep the key's folders in the document's name (reports/q1.pdf), else its own name.
    s3_keep_paths: bool = True
    # The workspace it indexes into (needs WORKSPACES_ENABLED); empty: the default.
    s3_workspace: str = ""
    # Glob patterns of keys (below S3_PREFIX) to include or leave out, as WATCH_INCLUDE.
    s3_include: str = Field(default="", max_length=4000)
    # Glob patterns of keys to leave out (see above); a folder's name leaves out all of it.
    s3_exclude: str = Field(default="", max_length=4000)
    # A mailbox folder (IMAP) watched like a folder (api/imap_source.py): each message indexed
    # into IMAP_WORKSPACE, its attachments with INDEX_EMAIL_ATTACHMENTS. Read-only: nothing is
    # marked as read, moved or deleted. Empty: off.
    imap_host: str = ""
    # Its port: 993 with IMAP_SECURITY=tls, 143 with starttls.
    imap_port: int = Field(default=993, ge=1, le=65_535)
    # tls: encrypted from the start (port 993); starttls: after connecting (143); none: not at
    # all, password included, for a trusted network alone.
    imap_security: Literal["tls", "starttls", "none"] = "tls"
    # The account. Never logged or shown, nor is the password.
    imap_user: SecretStr = SecretStr("")
    # Its password: an app password where the provider has them.
    imap_password: SecretStr = SecretStr("")
    # The folder to watch: "INBOX", or one a rule in the mailbox fills.
    imap_folder: str = Field(default="INBOX", max_length=500)
    # Empty: the default workspace. Everyone who may use it can read the mail.
    imap_workspace: str = ""
    # Messages that came in the last so many days (0: all). Older ones keep their documents.
    imap_since_days: int = Field(default=90, ge=0, le=36_500)
    # How often the folder is listed.
    imap_interval_seconds: float = Field(default=300.0, ge=10.0, le=86_400.0)
    # Delete the documents of messages gone from the folder (only ones it indexed; never
    # after a listing that failed).
    imap_delete_missing: bool = False

    # POST /documents/from-url (off by default): the server downloads a document from a
    # URL and indexes it like an upload (MAX_UPLOAD_BYTES applies). Only public
    # addresses are fetched unless URL_INGEST_ALLOW_PRIVATE is set — the request comes
    # from inside the deployment, so a private one could reach Qdrant or cloud metadata.
    url_ingest_enabled: bool = False
    # Allow URL ingest from private addresses (see above).
    url_ingest_allow_private: bool = False
    # Time allowed for one URL download, start to finish.
    url_ingest_timeout_seconds: float = Field(default=30.0, gt=0.0, le=600.0)
    # Refresh URL-fetched documents in the background (api/url_refresh.py): each one
    # whose last check is this many minutes old is fetched again conditionally (an
    # unchanged page is a 304, nothing re-indexed), at most URL_REFRESH_BATCH per pass.
    # 0 = off. Needs URL_INGEST_ENABLED.
    url_refresh_interval_minutes: int = Field(default=0, ge=0, le=525_600)
    # Most refreshed documents queued per pass.
    url_refresh_batch: PositiveInt = 4
    # Where the scheduled refresh keeps when each document was last checked (a sqlite
    # file), so a restart doesn't make every document due at once. Empty = in memory.
    url_refresh_state_path: str = ""

    # Whole-document summaries and comparisons (POST /questions/summary): the document's
    # passages are read in order, in parts of at most SUMMARY_BATCH_CHARS characters
    # (lowered to fit LLM_CONTEXT_WINDOW / OLLAMA_NUM_CTX when known), each part is turned
    # into cited notes, and the notes are combined into one answer. At most
    # SUMMARY_MAX_BATCHES parts per request: a longer document is read at evenly spaced
    # passages, and the answer reports how many it read. Each part is one LLM call, so
    # this bounds the time a summary takes. SUMMARY_MAX_TOKENS is the final answer's
    # budget (summaries run longer than answers), and each part's notes'.
    summary_batch_chars: int = Field(default=9000, ge=1000, le=200_000)
    # Most parts read per summary request (see above).
    summary_max_batches: int = Field(default=8, ge=1, le=64)
    # Output budget of a summary's final answer, and of the notes on each part (see above).
    # The default is lowered to a quarter of LLM_CONTEXT_WINDOW / OLLAMA_NUM_CTX when that
    # is less, but not under 1024: a longer reply leaves the document less room. Any other
    # value is used as it is.
    summary_max_tokens: PositiveInt = 2048
    # Parts of a long document turned into notes at once, with a hosted provider (OpenAI,
    # Anthropic, an OpenAI-compatible server). Ollama always takes them one at a time:
    # it runs one generation at a time anyway, and parallel requests only queue there.
    summary_parallel_parts: int = Field(default=4, ge=1, le=16)
    # Most documents one brief (POST /questions/summary, "mode": "brief") may cover.
    summary_max_documents: int = Field(default=5, ge=2, le=SUMMARY_DOCUMENTS_LIMIT)

    # Optional single shared API key. Empty (the default) keeps every route fully open,
    # preserving the zero-config self-host story. When set, every route except
    # /health, /health/ready and /config — reads included — requires a matching
    # X-API-Key header (api/dependencies.py's require_api_key, and
    # api/request_guard.py, which checks it before a request body is read). One key for
    # the whole API; API_KEYS_FILE adds named keys limited to some workspaces.
    api_key: SecretStr = SecretStr("")
    # Optional second, read-only key (needs API_KEY set too): it can ask questions and
    # read documents, traces and jobs, but not upload, delete, re-index, tag, export,
    # or read feedback/metrics — those need API_KEY (403 for the read key). For sharing
    # the UI with people who should use the corpus but not change it.
    api_read_key: SecretStr = SecretStr("")
    # Optional scrape-only key: accepted for GET /metrics and nothing else, so Prometheus
    # needn't be given a key that can delete or export the corpus. Only used while a key
    # check is on (API_KEY or API_KEYS_FILE); /metrics also takes a full, all-workspace key.
    metrics_key: SecretStr = SecretStr("")
    # Named keys (api/keys.py): a TOML file of [[key]] tables, each a name, the key's
    # SHA-256, a level ("full" or "read") and the workspaces it may use (["*"]: all).
    # Read again when it changes. Set alone or with API_KEY: either turns the key check
    # on. Audit lines then say which key acted. `docrag new-key` writes an entry. Its
    # [[user]] tables (name, level, workspaces) say what each person signed in through
    # TRUSTED_HEADER_USER may do; once there is one, nobody else is let in.
    api_keys_file: str = ""
    # Sign-in through a reverse proxy (oauth2-proxy, Authelia, ...): a request carrying
    # this header (e.g. Remote-User) and X-DocRAG-Proxy-Secret equal to
    # TRUSTED_HEADER_SECRET is let in as that user, with TRUSTED_HEADER_LEVEL access to
    # every workspace, and audited under "user:<name>". Without the secret the header is
    # ignored (a client could send it), so the proxy must set the secret on every request
    # it passes on and strip both headers from what clients send. Needs API_KEY or
    # API_KEYS_FILE (it opens a server that has keys) and CROSS_SITE_GUARD (a signed-in
    # browser sends the header on its own). Empty: off.
    trusted_header_user: str = ""
    # What the proxy sends in X-DocRAG-Proxy-Secret (at least 32 characters).
    trusted_header_secret: SecretStr = SecretStr("")
    # What a signed-in user may do: read, or full (change the corpus, operator routes).
    trusted_header_level: Literal["full", "read"] = "read"
    # The interactive API docs at /docs and /redoc. Their pages load Swagger UI and
    # ReDoc from a CDN, on the same origin as the UI (which keeps the key in the
    # browser); false turns them off. /openapi.json is served either way.
    docs_enabled: bool = True

    # Verbosity of the application's own loggers (the "api" and "eval" namespaces).
    # api/logging_config.py consumes this via dictConfig at app construction; without
    # it the root logger's WARNING default silences every logger.info in the codebase
    # (request logs, ingest progress, warmup notices).
    log_level: str = "INFO"
    # "json": one JSON object per log line (for a log shipper); "text" otherwise.
    log_format: Literal["text", "json"] = "text"

    @model_validator(mode="after")
    def _overlap_below_chunk_size(self) -> "AppSettings":
        # Refused at startup: otherwise every upload was accepted (202) and every job
        # then failed in the background with the same message.
        if self.chunk_overlap_tokens >= self.chunk_size_tokens:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be smaller than CHUNK_SIZE_TOKENS.")
        return self

    @model_validator(mode="after")
    def _brief_fits_the_part_cap(self) -> "AppSettings":
        # Every document in a summary gets at least one part, so a brief over more
        # documents than SUMMARY_MAX_BATCHES would make more LLM calls than that cap
        # allows. Lowered rather than refused: compose loads .env.example, so
        # SUMMARY_MAX_DOCUMENTS always counts as set there, and a refusal would stop
        # every install that lowered SUMMARY_MAX_BATCHES. Never below 2 (a comparison
        # reads two documents, one part each, whatever the cap).
        limit = max(2, self.summary_max_batches)
        if self.summary_max_documents > limit:
            if "summary_max_documents" in self.model_fields_set:
                logging.getLogger(__name__).warning(
                    "SUMMARY_MAX_DOCUMENTS=%d is above SUMMARY_MAX_BATCHES=%d; briefs "
                    "cover at most %d documents.",
                    self.summary_max_documents,
                    self.summary_max_batches,
                    limit,
                )
            self.summary_max_documents = limit
        return self

    @model_validator(mode="after")
    def _warn_on_an_untuned_rerank_floor(self) -> "AppSettings":
        # RERANK_MIN_SCORE is a sigmoid of the cross-encoder's logit, and each model's
        # logits sit on their own scale: 0.15 was measured for the default reranker.
        # Another one at the same floor dropped passages that answer the question
        # ("not enough information"), so say so at startup. Compared by value, not by
        # whether it was set: compose loads .env.example, which sets it.
        fields = type(self).model_fields
        if (
            self.reranker_model != fields["reranker_model"].default
            and self.rerank_min_score == fields["rerank_min_score"].default
        ):
            measured = MEASURED_RERANK_BARS.get(self.reranker_model)
            logging.getLogger(__name__).warning(
                "RERANKER_MODEL=%s with RERANK_MIN_SCORE=%s: that floor was measured for "
                "%s. %s or answers may say the documents don't cover what they do.",
                self.reranker_model,
                self.rerank_min_score,
                fields["reranker_model"].default,
                f"On the eval handbook this model's best bar was {measured} (set "
                "RERANK_MIN_SCORE, then measure your corpus: GET /traces/score-report)"
                if measured is not None
                else "Measure it for this model (eval/harness.py calibrate)",
            )
        return self

    @model_validator(mode="after")
    def _warn_on_settings_that_do_nothing(self) -> "AppSettings":
        log = logging.getLogger(__name__)
        limit = _EMBEDDING_MODEL_TOKENS.get(
            self.dense_embedding_model.strip().lower(), _EMBEDDING_MAX_TOKENS
        )
        if self.chunk_size_tokens > limit:
            # The embedder cuts every longer input to its limit without a word, so the
            # end of each chunk would be indexed for BM25 but never embedded.
            log.warning(
                "CHUNK_SIZE_TOKENS=%d is past the %d tokens %s reads; the end of every "
                "chunk would be left out of its vector.",
                self.chunk_size_tokens,
                limit,
                self.dense_embedding_model,
            )
        for unused in unused_settings(self):
            log.warning("%s", unused.message)
        if self.backup_dir and not self.raw_document_dir:
            # A backup carries the originals; without them it holds only the manifest
            # and feedback, and a restore has nothing to index.
            log.warning(
                "BACKUP_DIR without RAW_DOCUMENT_DIR: backups hold no documents to restore."
            )
        return self

    @property
    def auth_required(self) -> bool:
        """Whether requests need a key: API_KEY or API_KEYS_FILE is set."""

        return bool(self.api_key or self.api_keys_file)

    @model_validator(mode="after")
    def _s3_endpoint_is_https(self) -> "AppSettings":
        if not self.s3_bucket.strip():
            return self
        endpoint = urlsplit(self.s3_endpoint.strip())
        if (
            endpoint.scheme not in ("https", "http")
            or not endpoint.hostname
            or "@" in endpoint.netloc
        ):
            raise ValueError("S3_ENDPOINT must be an http(s) address without credentials in it.")
        if endpoint.scheme == "http" and not self.s3_allow_http:
            raise ValueError(
                "S3_ENDPOINT is http: the requests carry the signed key, readable on the "
                "way. Use https, or set S3_ALLOW_HTTP for a service on a trusted network."
            )
        return self

    @model_validator(mode="after")
    def _imap_account_is_whole(self) -> "AppSettings":
        host = self.imap_host.strip()
        if not host:
            return self
        if not re.fullmatch(r"[A-Za-z0-9.-]+|[0-9A-Fa-f:]+", host):
            raise ValueError(
                "IMAP_HOST must be a host name alone (imap.example.com): the port goes in "
                "IMAP_PORT, and the account in IMAP_USER and IMAP_PASSWORD."
            )
        user, password = self.imap_user.get_secret_value(), self.imap_password.get_secret_value()
        if not user.strip() or not password:
            raise ValueError("IMAP_HOST needs IMAP_USER and IMAP_PASSWORD.")
        for name, value in (
            ("IMAP_USER", user),
            ("IMAP_PASSWORD", password),
            ("IMAP_FOLDER", self.imap_folder),
        ):
            if any(ord(char) < 32 or ord(char) == 127 for char in value):
                raise ValueError(f"{name} has a line break or another control character in it.")
        return self

    @model_validator(mode="after")
    def _trusted_header_needs_its_guards(self) -> "AppSettings":
        if not self.trusted_header_user.strip():
            return self
        if not re.fullmatch(r"[A-Za-z0-9-]+", self.trusted_header_user.strip()):
            raise ValueError("TRUSTED_HEADER_USER must be a header name: letters, digits and '-'.")
        if len(self.trusted_header_secret.get_secret_value()) < 32:
            raise ValueError(
                "TRUSTED_HEADER_USER needs TRUSTED_HEADER_SECRET, at least 32 characters: "
                "without it any client could send the header and be let in."
            )
        if not self.auth_required:
            raise ValueError(
                "TRUSTED_HEADER_USER needs API_KEY or API_KEYS_FILE: without a key the "
                "server is open to everyone anyway."
            )
        if not self.cross_site_guard:
            raise ValueError(
                "TRUSTED_HEADER_USER needs CROSS_SITE_GUARD: a signed-in browser sends the "
                "proxy's header with any request another site makes it send."
            )
        return self

    @model_validator(mode="after")
    def _read_key_needs_a_full_key(self) -> "AppSettings":
        # With only a read key, the "admin" routes would have no key at all: anyone
        # could change the corpus that readers need a key to look at.
        if self.api_read_key and not self.api_key:
            raise ValueError("API_READ_KEY needs API_KEY set as well.")
        if self.api_read_key and self.api_read_key.get_secret_value() == (
            self.api_key.get_secret_value()
        ):
            raise ValueError("API_READ_KEY must differ from API_KEY.")
        metrics = self.metrics_key.get_secret_value()
        if metrics and metrics in (
            self.api_key.get_secret_value(),
            self.api_read_key.get_secret_value(),
        ):
            # A shared key would make every holder of it a scraper too, and a read key
            # holder able to see /metrics, which SECURITY.md says it can't.
            raise ValueError("METRICS_KEY must differ from API_KEY and API_READ_KEY.")
        return self

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _normalize_llm_provider(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("llm_fallback_provider", mode="after")
    @classmethod
    def _check_fallback_provider(cls, value: str) -> str:
        known = ("", "ollama", "openai", "openai_compatible", "anthropic")
        if value.lower().strip() not in known:
            raise ValueError(f"LLM_FALLBACK_PROVIDER must be one of {', '.join(known[1:])}.")
        return value

    @field_validator("answer_language", mode="after")
    @classmethod
    def _check_answer_language(cls, value: str) -> str:
        return normalize_answer_language(value, "ANSWER_LANGUAGE")

    @field_validator("sparse_language", mode="before")
    @classmethod
    def _normalize_sparse_language(cls, value: object) -> object:
        # One spelling per language: it is recorded with the collection and compared
        # on every check, so "English", " english" or "" (fastembed's default, which is
        # English) must not read as a different index needing a re-ingest.
        if isinstance(value, str):
            return value.strip().lower() or "english"
        return value

    @field_validator("qdrant_collection")
    @classmethod
    def _collection_without_workspace_separator(cls, value: str) -> str:
        # A workspace's collection is "<QDRANT_COLLECTION>__ws_<name>"
        # (api/workspaces.py), and the separator is how a collection is told to be a
        # workspace's: a base name containing it would read as a workspace itself.
        if "__ws_" in value:
            raise ValueError("QDRANT_COLLECTION must not contain '__ws_' (used for workspaces).")
        # Qdrant's own rules (only what the server refuses), checked at startup rather
        # than as an error on the first request.
        if not value or len(value) > 255 or _BAD_COLLECTION_CHARS.search(value):
            raise ValueError(
                'QDRANT_COLLECTION must be 1-255 characters, without any of < > : " / \\ | ? *.'
            )
        return value

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().upper()
            if normalized not in _VALID_LOG_LEVELS:
                raise ValueError(
                    f"log_level must be one of {sorted(_VALID_LOG_LEVELS)}, got {value!r}."
                )
            return normalized
        return value

    @field_validator("openai_reasoning_effort", mode="before")
    @classmethod
    def _normalize_reasoning_effort(cls, value: object) -> object:
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized not in _VALID_REASONING_EFFORTS:
                raise ValueError(
                    "openai_reasoning_effort must be one of "
                    f"{sorted(_VALID_REASONING_EFFORTS)}, got {value!r}."
                )
            return normalized
        return value


def get_settings() -> AppSettings:
    """Return settings from the current process environment."""

    return AppSettings()
