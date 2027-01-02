# Architecture

How a question is answered, what takes the time, and where the code is.

## Stack

- Runtime: Python 3.12 (the Docker image; 3.13 is tested in CI too)
- API: FastAPI and Uvicorn
- UI: React + Vite + TypeScript (served by the API as static files, single origin)
- Vector store: Qdrant in Docker
- Dependency workflow: `uv`
- Embeddings, sparse retrieval, and reranking: FastEmbed
- LLM access: LiteLLM
- Evaluation: RAGAS (optional)
- Testing: Pytest + FastAPI TestClient (backend), Vitest + Testing Library (frontend)

## Answering a question

The question-answering pipeline (`api/pipeline.py`):

1. Optionally condense a follow-up question using client-sent conversation history into a standalone retrieval query (one extra LLM call). Skipped when there's no history, and also when the follow-up is already standalone — it names no anaphora (`it`, `that`, `those`, …), no continuation word (`more`, `details`, `explain`, `second`, `steps`, …), doesn't open like "and …" or "what about …", and still has enough substantive words to retrieve on. That call is fully serial ahead of retrieval and measured 2.5-7.3s against a local model, so skipping it for "What is the referral bonus amount?" is pure latency saved; anything ambiguous still condenses. The rewrite is cleaned of echoed labels and preambles and dropped when it isn't a question; exchanges answered "not enough information" are left out of the history it reads. The trace's `condense_note` says why a follow-up wasn't rewritten.
2. Embed the (condensed) query locally — and, for a rewritten follow-up, the question as typed too: both are searched and RRF-fused before one rerank against the rewrite.
3. Hybrid search: dense + sparse retrieval, fused server-side in Qdrant with RRF `k=60` where supported, else fused in application code.
4. Cross-encoder rerank the fused top-N candidates — scored as `filename › section` + text, the same string that was embedded — and drop anything below `RERANK_MIN_SCORE`. When nothing clears it, the `RERANK_FALLBACK_COUNT` (3) best-ranked passages are used anyway as *weak matches*: the prompt tells the model to answer from them only if they state the answer, and the answer is flagged `weak_matches` ("weak match" in the UI). Every reranker scores on its own scale, so a fixed floor alone refused questions the documents answer.
5. Expand each surviving chunk's *generation* context with up to `CONTEXT_NEIGHBOR_RADIUS` neighboring chunks (small-to-big retrieval) — citations still point at the original chunk.
6. Generate an answer through LiteLLM (Ollama, OpenAI, Anthropic or an OpenAI-compatible server) from a context-only, citation-required prompt — streamed over `/questions/stream` (which also emits `stage` progress frames ahead of each phase, since retrieval can run for tens of seconds before the first token: `searching`, `waiting_for_model` when another question has the local model, `reading` with the prompt's size and, once measured, how long the model takes to read it) or returned whole from `/questions`. An answer that cites nothing gets its citations added: on a local model by matching its sentences to the passages (`CITATION_RETRY_MODE=auto`, "auto-cited" in the UI), on a hosted one by one more LLM call.
7. Return the answer, citations, per-stage latency timings, and a trace ID.

## Latency

**Latency.** Two stages dominate: cross-encoder reranking (linear in `RERANK_CANDIDATES`) and, on a local model, LLM prefill (linear in prompt tokens). Measured on a 7-document, 158-chunk corpus, Apple M1 (Docker 8 CPUs) with `qwen2.5` via Ollama on Metal (~80 tok/s prefill, ~9 tok/s decode):

| Reranker (`RERANKER_MODEL` / `RERANKER_ONNX_FILE`) | 20 candidates | 50 candidates | Peak RSS | Top-6 context vs jina fp32 | Questions left with no context (of 7) |
|---|---|---|---|---|---|
| jina-v2 fp32 (`RERANKER_ONNX_FILE=`) | 11.7s | 31.2s | 2.3 GB | — | 0 |
| jina-v2 int8 (default, `RERANKER_ONNX_FILE=auto`) | 4.6s | 12.7s | 1.4 GB | 81-83% overlap | 0 |
| `Xenova/ms-marco-MiniLM-L-6-v2` | 1.7s | 4.3s | 0.8 GB | 43-45% overlap | 2 (incl. the Spanish one) |

Faster rerankers change *which* chunks reach the model, and MiniLM is English-only — pick with `GET /traces/{id}` on your own corpus, not these figures. On the generation side, `CONTEXT_NEIGHBOR_RADIUS=0` cut the median question from 40s to 22s on that M1 by more than halving the prompt, at the cost of narrower context per chunk (it also changes what the diversity filter drops). `GET /traces/{id}` and `docrag_question_stage_seconds{stage=...}` give the per-stage split for your hardware — including `first_token` (request to the first streamed token) and `rerank_wait` (time a question queued behind another one's rerank).

**Local models: timeouts and one question at a time.** Ollama sends nothing while it reads the prompt, and LiteLLM gives httpx a single timeout that limits exactly that silence — so with `LLM_REQUEST_TIMEOUT_SECONDS=60` an 8.5k-token prompt (about 80 s to read on an M1) failed before its first token. Each call to a local provider now gets `LLM_REQUEST_TIMEOUT_SECONDS` plus its estimated prompt tokens divided by `LLM_PREFILL_TOKENS_PER_SECOND` (40; or the slower rate measured on this server), and Ollama's non-streamed calls (condense, citation retry, summaries, `/questions`) are streamed and joined, so the timeout bounds a silence rather than the whole answer. The same prompt now answers (first token at 79 s). Ollama also answers one request at a time and queues the rest, with their timeouts running: a second question asked during a long one timed out unread. `OLLAMA_MAX_PARALLEL` (1) keeps the queue in DocRAG instead — the UI says "waiting for the model" — and a question's timeout starts when it is sent; the same two questions both answered (the second at 78 s). Raise it with Ollama's own `OLLAMA_NUM_PARALLEL`. Closing the connection does not stop Ollama reading a prompt (measured: an abandoned 30k-character prompt still held the model a minute later), so a stopped question keeps its place until Ollama lets go of it.

Three opt-in settings make the prompt smaller, all off by default: `PROMPT_TOKEN_BUDGET` (neighbour text goes first, then the lowest-ranked passages, then the oldest history), `RERANK_RELATIVE_FLOOR` (drops passages far below the best one, on any reranker's scale; never causes a refusal) and `GENERATION_HISTORY_ASSISTANT_CHARS` (earlier answers clipped for the answering model). Measure them on your corpus with `make eval-answer` before turning them on.

Measured again for the latency pass, on a different corpus: the 15 handbook documents plus this repository's README, CLAUDE.md and CHANGELOG as distractors (`CHUNK_SIZE_TOKENS=96`, about 450 chunks, 50 candidates reranked), jina int8, `qwen2.5` via Ollama on the same M1, answer and rerank caches off, ten questions each asked once after the corpus was indexed. Single runs on a laptop vary by tens of percent, so read the medians as a direction, not a benchmark:

| Build | First token p50 | Answer done p50 | Rerank p50 | UI bytes on a cold load |
|---|---|---|---|---|
| 0.1.0 | 7.7s | 12.4s | 3.5s | 326 KB |
| 0.2.0 (default) | 8.1s | 13.9s | 2.9s | 87 KB |
| 0.2.0, `CONTEXT_NEIGHBOR_MAX_CHARS=300` | 5.0s | 9.5s | 1.7s | 87 KB |

In isolation, scoring the shortest passages first made a 50-candidate rerank about 22% faster (2.5s vs 3.2s median); the rest of the rerank difference between rows is run-to-run noise (the neighbour cap can't affect reranking). The cap's own effect is on prefill, about 4.3s → 3.2s median, with the same answers and citations on all 11 questions — measured only at these 96-token chunks, so it stays off by default. The UI's JavaScript and CSS are served precompressed.

At the default 448-token chunks (pass 29: about 540 chunks, 15 questions, a newer Apple-silicon laptop run natively), reranking 50 full-size passages is most of the wait: first token p50 2.9 s with qwen2.5 (rerank 2.6 s) and 4.8 s with gpt-5-mini. Since pass 29 the defaults are `RERANK_CANDIDATES=40` (was 50) with `RERANK_MAX_PASSAGE_CHARS=800` (was 0, the whole passage): 1.35 s and 2.8 s, with the same retrieval scores and answer sets on both models at 448- and 48-token chunks (30 was faster still but declined a multi-passage follow-up at 48-token chunks). They can change which passages are kept on your corpus — `RERANK_CANDIDATES=50 RERANK_MAX_PASSAGE_CHARS=0` restores the old behaviour, and `make bench` / `make eval-answer` compare the two. With `WARMUP_MODELS=true` (Compose sets it) Ollama also loads the model at boot (`WARMUP_LLM`), so the first question doesn't wait for it. `RERANKER_IDLE_UNLOAD_SECONDS` frees the reranker's memory when no one is asking (about 1.2 GB → 0.55 GB for the API container), at the cost of reloading it on the next question. `WARMUP_IN_BACKGROUND=true` lets the server and UI answer at once on boot (a first boot downloads ~0.5 GB of models) while `/health/ready` reports `warming`. Since pass 30 two passage orderings are on by default (measured on `make eval-retrieval-prod`, owner-approved): `ARCHIVED_DOCUMENT_PENALTY=0.3` puts documents named — or tagged — "archived", "old", "superseded"… after current ones unless the question asks about the past (`POST /search` with `"order": "answer"` lists passages in that order too), and `RERANK_DENSE_BLEND=0.5` leans on the dense search when the cross-encoder scores every passage low (colloquial wording); set either to 0 to turn it off.

## Indexing a document

Document ingestion (`POST /documents`) runs as a background job: the request returns a `job_id` immediately (HTTP 202), and `GET /documents/jobs/{job_id}` reports progress (`queued` → `parsing` → `embedding` → `done`/`failed`) as the document is parsed, chunked, embedded (with filename/section-prefixed contextual text), and indexed in batches, tagged with an embedding-model version so a later model change is detected and queries are refused until re-ingestion. `GET /documents` lists the indexed corpus; `DELETE /documents/{filename}` removes a document's chunks (and its stored original, when kept).

Qdrant server-side hybrid query is used where available (with `QDRANT_PREFER_GRPC` to skip REST JSON overhead). If the installed Qdrant server or client doesn't support the needed hybrid query shape, DocRAG fetches dense and sparse results separately and performs RRF in application code.

## Repository structure

```text
.
├── docker-compose.yml
├── Dockerfile
├── .env.example
├── README.md
├── SECURITY.md
├── CHANGELOG.md
├── Makefile        # `make check`: the gates CI runs
├── pyproject.toml
├── api/            # FastAPI backend
├── frontend/       # React + Vite + TypeScript UI
├── cli/            # `python -m cli` and the MCP server, over the REST API
├── eval/           # retrieval harness, RAGAS runner, fixture corpus, datasets, baselines
├── tests/          # backend test suite (golden chunking and OpenAPI snapshots in tests/golden/)
├── docs/           # these guides, the settings list and the review history
└── .github/        # CI and release workflows
```

## Main files

- `CLAUDE.md`: operating instructions for future agent work on this repo.
- `docs/history/PASSES.md`: what each review pass built, measured and decided (the detail behind `CLAUDE.md`).
- `.env.example`: non-secret configuration defaults, documented inline.
- `docs/settings.md`: every setting by topic, with its type, default and limits (generated from `api/settings.py`).
- `pyproject.toml`: Python 3.12 dependency and tool configuration.
- `docker-compose.yml`: Qdrant + API services (the API also serves the built frontend).
- `Dockerfile`: multi-stage build — Node builds `frontend/`, uv builds the Python venv, and a plain `python:3.12-slim` stage runs the API as a non-root user with a container healthcheck (base images pinned by digest).
- `api/settings.py`, `api/qdrant_schema.py`: backend configuration and Qdrant collection schema/versioning helpers.
- `api/documents.py`, `api/parsers/`, `api/chunking.py`: the chunk model and a suffix → parser table; one parser module per format (PDF, DOCX, HTML, CSV, text/Markdown, EPUB, email, XLSX, PPTX); token-aware sentence windowing.
- `api/parse_isolation.py`: parses each upload in a child process with a time limit.
- `api/named_rows.py`: spreadsheet rows that hold a value the question names, repeated after the passages.
- `api/summarize.py`: whole-document summaries and comparisons.
- `api/url_fetch.py`: the SSRF-guarded URL fetcher behind `POST /documents/from-url` and refresh.
- `api/watch.py`: the watched-folder poller (`WATCH_DIR`), its retries and status.
- `api/workspaces.py`: workspace names and the per-request settings they select.
- `api/admission.py`: the question (and summary) concurrency caps.
- `api/query_log.py`: the opt-in query log (`QUERY_LOG_ENABLED`).
- `api/corpus.py`: per-collection change counters that invalidate cached answers and listings.
- `api/model_files.py`: keeps a downloaded model's files beside it for ONNX Runtime.
- `cli/`: the `docrag` command and the `docrag-mcp` server (their own package, `cli/pyproject.toml`).
- `api/static_files.py`: serves the built UI — the precompressed `.br`/`.gz` copies the build writes, a year of caching for content-hashed assets, revalidation for `index.html`, and the UI's Content-Security-Policy.
- `api/security_headers.py`: `nosniff` and `no-referrer` on every response, and the policy string the UI is served with.
- `api/rate_limit.py`: the per-client token bucket behind `RATE_LIMIT_PER_MINUTE`.
- `api/upload.py`, `api/raw_documents.py`: size-capped upload reads, and the opt-in store of original uploads.
- `api/request_guard.py`: rejects unauthorized or oversized requests before their body is read.
- `api/request_id.py`: the `X-Request-ID` middleware and the log filter that stamps it.
- `api/answer_cache.py`: in-process cache of finished answers, invalidated by corpus changes.
- `api/diversity.py`: the post-rerank near-duplicate filter.
- `api/feedback.py`, `api/sqlite_store.py`: optional answer-feedback store and shared sqlite helpers.
- `api/dependencies.py`, `api/logging_config.py`: dependency-injection seam and logging setup.
- `api/embeddings.py`, `api/ingestion.py`: local embedding adapters and Qdrant upsert helpers.
- `api/retrieval.py`, `api/repository.py`: hybrid dense+sparse retrieval, RRF, and the Qdrant repository seam (search, upsert, delete).
- `api/reranking.py`: cross-encoder reranking for fused retrieval candidates.
- `api/generation.py`, `api/llm.py`, `api/prompting.py`, `api/citations.py`: grounded answers; the LiteLLM client and provider errors; the prompt, context-window fitting, condensing and query expansion; citation parsing and the citation retry.
- `api/pipeline.py`: `RagPipeline`, which orchestrates retrieve → rerank → generate behind single calls; its layers are `api/answer_traces.py`, `api/pipeline_core.py` and `api/answer_stream.py` (ingestion is `api/ingest_service.py`).
- `api/scheduled_questions.py`, `api/answer_compare.py`, `api/answer_recheck.py`: questions asked again on a schedule; whether an answer is another one or the same in other words; an earlier answer held against its documents now.
- `api/registers.py`, `api/register_values.py`, `api/register_updates.py`: extractions kept as tables; whether a value fits a filter (yes, no or can't tell); the loop that reads changed documents again.
- `api/question_conditions.py`: what a question's own words ask of a filter or a calculation ("or", "not", a quarter, a vague time), so that a request the model filled in without them is not used.
- `api/question_registers.py`, `api/register_use.py`: a question answered from a register's rows (`REGISTER_ANSWERS`): which questions are put to one, the filter the model fills in and the checks it must pass, the rows that fit as sources; what the answer then says about them (fitting, not comparable, changed, unread, left out).
- `api/tracing.py`: in-memory per-query debug trace store.
- `api/jobs.py`: background job tracking for document ingestion — in-memory by default, or sqlite-backed (surviving a restart) when `JOB_STORE_BACKEND=sqlite`.
- `api/provider_health.py`: reachability probes for Qdrant and Ollama, used by `/health/ready` and `/config`.
- `api/metrics.py`: Prometheus counters/histograms for question and ingest latency (`GET /metrics`).
- `api/main.py`: the FastAPI app (lifespan, middleware); `api/startup/`: what the lifespan starts (`warmup`, `watchers`, `loops`, `recovery` after a restart, `config_checks`); the routes live in `api/routes/` (`ops`, `documents` — split into `documents_read`, `documents_write`, `documents_jobs` and `backup` — `feedback`, `traces`, `questions`, `search`, `workspaces`, `watch`), with `api/ingest_jobs.py` (background ingest jobs and cancellation), `api/waiting_uploads.py` and `api/startup/uploads.py` (uploads kept on disk until indexed, and queued again after a restart), `api/document_ops.py` (re-index, refresh, delete, retry rules), `api/document_names.py` (stored names and near-duplicates), `api/background.py` (the loop the watcher, re-indexer, URL refresher and scheduled backup share), `api/relevance.py` (the score report and trace comparison), `api/scheduled_backup.py`, `api/sse.py` (stream keepalive and question-slot hand-off), `api/answer_streams.py` (answers that outlive their connection, and are picked up again by `frontend/src/api/answerStream.ts`), `api/error_handlers.py` / `api/errors.py` (status codes and client-safe messages), `api/export.py` / `api/restore.py` (backup and restore).
- `frontend/`: React + Vite + TypeScript browser UI, built and served by the API in production.
- `eval/harness.py`, `eval/metrics.py`: live retrieval/answer harness and its metric math.
- `eval/ragas_runner.py`, `eval/datasets/`, `eval/corpus*/`, `eval/baselines/`: optional RAGAS runner, the datasets (sample, handbook, multilingual, unanswerable questions scored on keeping nothing, and follow-ups scored after rewriting), the fixture corpora they are labeled against, and the committed baselines (sample and handbook).
- `eval/feedback_dataset.py`: turns recorded answer ratings into a labeled dataset (`harness from-feedback`).
- `CHANGELOG.md`: what changed per release, and whether it needs a re-index.
- `SECURITY.md`: how to report a vulnerability, and what DocRAG does and leaves to you.
- `Makefile`: `make check` (the backend and frontend gates CI runs), `make golden`, `make e2e`.
- `docs/`: design notes; `docs/history/` keeps the earlier audit and task plan for reference.
