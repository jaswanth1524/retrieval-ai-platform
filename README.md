# DocRAG

DocRAG is a self-hostable, open-source document Q&A system. Clone the repository, run it with one command, upload documents in a browser, and ask questions answered only from those documents with citations back to the source.

## Features

- **Hybrid retrieval**: dense semantic search (`BAAI/bge-small-en-v1.5`) and sparse BM25 search (`Qdrant/BM25`, scored with Qdrant's IDF modifier so rare terms outweigh common ones), fused with Reciprocal Rank Fusion (`k=60`), then reranked with a cross-encoder (`jinaai/jina-reranker-v2-base-multilingual`). Queries are embedded symmetrically to the corpus (bge query instruction on the dense side, BM25's query-side encoding on the sparse side), and a post-rerank diversity filter drops near-duplicate chunks so context slots go to distinct passages.
- **Token-aware chunking**: chunks are sized by the dense model's real subword tokens (not word counts) and split on sentence boundaries — table rows are never split, and a table chunk names the rows it holds — so an embedded chunk never silently overflows the model's 512-token limit. A passage that runs onto the next page is cited with both pages (`p.3–4`), and chunk ids depend on the content, not the position, so citations survive a re-index of an edited document. Each upload is parsed in its own process, stopped after `PARSE_TIMEOUT_SECONDS`.
- **Broad format support**: PDF (with table extraction, optional OCR for scanned pages, and running headers, footers and page numbers left out), DOCX, HTML (only the page's content — its `<main>` or article, without navigation, header, footer and sidebars; tables as `column: value` rows; the charset its `<meta>` or the server declares; text the page hides — `hidden`, `aria-hidden`, inline `display:none` — is not indexed), CSV, TXT, Markdown, EPUB (chapters in reading order; the chapter number is the cited page), email `.eml` and Outlook `.msg` files (headers and body; attachments are not indexed), Excel `.xlsx` (each sheet is a page, its rows cited by spreadsheet row number; cells hold their last computed values), PowerPoint `.pptx` (each slide is a page titled by its slide title, with tables and speaker notes; the macro-enabled `.docm`, `.xlsm` and `.pptm` are read the same way, macros never run), OpenDocument `.odt`, `.ods` (each sheet a page, rows like a CSV's) and `.odp` (each slide a page), mailbox `.mbox` exports (each message a page), RTF, subtitles `.srt`/`.vtt` (each minute of the recording a page), reStructuredText, AsciiDoc and LaTeX (as plain text), Jupyter `.ipynb` notebooks (markdown cells and code, outputs left out), a `.zip` of any of these (each document indexed as its own, `POST /documents/archive`), JSON (a section per top-level key, one `path › key: value` line per value), source code and config files (`.py .js .ts .go .java .rs .rb .c .cpp .h .sh .sql .yaml .yml .toml`) and — with the OCR extra — images (`.png .jpg .tif`, each TIFF frame a page). OCR is an optional extra (`uv sync --extra ocr`). `GET /config` lists the accepted types (`supported_extensions`), and the UI follows it.
- **Grounded, cited answers**: every answer is generated only from retrieved context and cites filename, page, section, and chunk ID — streamed token-by-token over SSE or returned in full. An answer that comes back without citations is retried once with a stricter reminder. Each answer also reports `answer_status` — `answered`, `uncited` (it answered but cited none of its sources, even after the retry), `insufficient_context` (the model said the documents don't cover it and cited nothing) or `no_context` (nothing cleared the rerank bar) — the best `top_rerank_score`, and `truncated` when the model stopped at its token limit; the UI marks those answers ("not in your documents", "no sources cited", "cut off"). Citation markers (`[2]`, `[1, 2]`, `[1-3]`) in the answer text are buttons that open the cited passage. Each cited source also says which part of its chunk the answer rests on (`spans`: the quoted sentence or two, matched from the answer without any model call), and the viewer marks it.
- **Whole-document summaries and comparisons**: a question sees the top few retrieved passages, so "summarize this document" got whatever ranked highest. `POST /questions/summary` (and `/stream`) reads every passage of one document (`"mode": "summarize"`) or two (`"mode": "compare"`), or writes one brief across three to `SUMMARY_MAX_DOCUMENTS` (5) of them, organised by theme (`"mode": "brief"`), in order, optionally with a focus (`"instruction": "deadlines"`; the UI asks for one before it starts): a document that fits one prompt is answered in one call, a longer one is turned into cited notes part by part — side by side with a hosted provider (`SUMMARY_PARALLEL_PARTS`), one at a time with Ollama — and the notes combined. Citations are the usual filename/page/section/chunk_id, checked and retried like an answer's. At most `SUMMARY_MAX_BATCHES` parts are read (each is one LLM call); a longer document is read at evenly spaced passages and the answer says how many it read (`chunks_read` of `chunks_total`). In the UI: ∑ on a document's card, Compare when two are selected, Brief for three or more, or the ⌘K palette for a scoped document; Retry and Regenerate repeat the summary.
- **Suggested follow-ups** (opt-in): with `FOLLOWUPS_ENABLED`, an answer that cited its sources gets up to `FOLLOWUP_COUNT` short questions those passages can answer, shown as one-click questions under the latest answer (`followups` on `/questions`, a `followups` frame after `done` on the stream). One extra LLM call per answer, so off by default.
- **Workspaces** (opt-in, `WORKSPACES_ENABLED`): separate corpora on one server — each its own Qdrant collection and originals folder — picked per request with the `X-Workspace` header (the corpus panel's workspace menu, `--workspace` on the CLI). Without the header nothing changes. In the UI a conversation stays with the workspace it was asked in: opening it switches back there. Answer feedback, backups and restores are per workspace too. Only an empty workspace can be deleted. `API_KEY` and `API_READ_KEY` can use every workspace; a named key (`API_KEYS_FILE`) can be limited to some.
- **Index from a URL** (opt-in, `URL_INGEST_ENABLED`): `POST /documents/from-url` (the corpus panel's URL field, `add-url` on the CLI) has the server fetch a page or file and index it like an upload. Only public addresses are fetched unless `URL_INGEST_ALLOW_PRIVATE` is set; the connection goes to the exact address that was checked (so DNS can't swap in an internal one), redirects are re-checked hop by hop, and `MAX_UPLOAD_BYTES` caps the download. `URL_REFRESH_INTERVAL_MINUTES` (off by default) fetches such documents again in the background, conditionally (an unchanged page is a 304 and nothing is re-indexed); a failing one waits twice as long after each failure, up to a day. Each document can have its own interval (`refresh_minutes`; 0 = never) — the menu on its card, `PATCH /documents/{filename}/refresh-settings`, `docrag refresh FILE --every` — and its card says when it was last checked and is next due (`url_refresh` on `GET /documents`). `URL_REFRESH_STATE_PATH` keeps those check times in a sqlite file across restarts. A refresh never undoes a delete or an upload that happened while it was fetching.
- **Watched folder** (opt-in, `WATCH_DIR`): new and changed files in a folder are indexed on their own every `WATCH_INTERVAL_SECONDS`, into the default workspace or `WATCH_WORKSPACE`; `WATCH_DELETE_MISSING` also removes the documents of files deleted from it (only ones the watcher saw there). A file whose indexing fails is tried again with backoff; `GET /watch` (and the corpus panel) shows what is retrying, and `POST /watch/scan` runs a pass now. `WATCH_INCLUDE`/`WATCH_EXCLUDE` (glob patterns: `*.py`, `drafts/*`, `node_modules`) choose which files are watched — useful for a folder that also holds code, now that code and config files are a supported type.
- **Identical uploads are skipped**: a document re-sent with the same bytes (a re-upload, a `touch`ed watched file, a URL that hasn't changed) is left as indexed — the job finishes `done` with `unchanged: true`, nothing re-embedded — unless it was chunked under older settings. A URL-ingested document keeps its source (`source_urls` on `GET /documents`, a link on its card) and `POST /documents/{filename}/refresh` fetches it again, conditionally: a 304 costs no download and no job.
- **Indexing in progress, from anywhere**: `GET /documents/jobs` lists the jobs queued or running in a workspace — the watcher's, a restore's, another tab's — and the corpus panel shows the ones it didn't start, with the recent failures (and finished jobs). A failed URL fetch or re-index can be run again (`POST /documents/jobs/{id}/retry`, Retry in the panel, `docrag jobs --retry`); a failed upload is sent again from the browser that has the file.
- **Preview a file**: `POST /documents/preview` (the corpus panel's "Preview a file…", `docrag preview`) shows how a file would be indexed — its sections, passage count and first passages — without indexing it.
- **Command line and MCP**: `docrag` (`uv tool install ./cli`, or `python -m cli` in the repository) ingests folders, asks, searches, summarizes, exports and restores over the REST API; `docrag-mcp` (`./cli[mcp]`, or `python -m cli.mcp_server`) offers search, cited answers, summaries and document reading as tools to MCP clients such as Claude Desktop. See [Command line and MCP](#command-line-and-mcp).
- **Multilingual documents**: an opt-in profile swaps in a multilingual embedding model and BM25 stemming for the corpus's language; the reranker is multilingual already. See [Multilingual documents](#multilingual-documents).
- **Search without an answer**: `POST /search` returns the ranked passages for a query — the same hybrid search, RRF and rerank a question uses, with no LLM call — so finding things in your documents works even when the LLM is down. It also narrows by page range (`page_min`, `page_max`; a passage running onto the range counts), section label (`section`), documents or passages left out (`exclude_filenames`, `exclude_chunk_ids`) and upload date (`uploaded_after`, `uploaded_before`), and marks the sentences that match (`spans`). Questions take the same narrowing. `like_chunk_id` finds the passages most like a stored one instead of a query ("similar" in Search and the source viewer, `docrag search --like`). The UI has it as the Search panel in the left rail (and in the ⌘K palette), scoped like a question, with its own filters (pages, section, tag, upload dates, documents left out).
- **Stricter answers** (per question): `passages_only` answers from the matched passages without their neighbouring text, and `strong_matches_only` says "not found" rather than answer from weak matches — Settings → Answers, or `--passages-only`/`--strong-only` on the CLI. `RECENCY_BOOST_WEIGHT` (off by default) puts passages from newer documents first among those kept, for a corpus where newer versions supersede older ones; a question about the past ("the 2019 policy", "the previous rules") is answered without it.
- **Saved answers**: ☆ under an answer keeps it; the Saved answers panel lists them across conversations, to reopen or export as Markdown. "Check against the documents" searches each saved question again and flags answers whose cited passages no longer come up.
- **Answer language**: `ANSWER_LANGUAGE=match` makes answers and summaries use the language of the question (or name one: `German`); follow-up rewriting keeps the question's language, and recognizes Spanish, German, French, Portuguese and Italian follow-ups.
- **Multi-query expansion** (opt-in): rewrite the query into several phrasings, retrieve each, and RRF-fuse before reranking — off by default (`QUERY_EXPANSION_ENABLED`).
- **Conversation memory**: the client sends recent chat turns with each question; when history is present, one extra LLM call rewrites a follow-up ("what about the second one?") into a standalone retrieval query before hybrid search runs. The server itself stores no session state.
- **Multi-conversation chat**: named conversations with new/switch/rename/delete, persisted locally across reloads (older single-thread history migrates automatically). Up to 10 conversations can be pinned: they are listed first and never dropped by the 100-conversation cap (the UI says when the history fills, and "Export all conversations" in the ⌘K palette saves every one; importing that file restores them). The conversation search matches what was asked and answered, not just titles, and opens a match at the turn it was found in. Other conversations stay usable while an answer streams (it keeps writing to the one it was asked in), and an unsent question is kept per conversation.
- **Document management**: upload documents (or drop files anywhere on the page), track background ingestion progress (failed uploads can be retried or dismissed; `DELETE /documents/jobs/{id}` cancels a job before it writes anything), list the full indexed corpus (sorted, filtered by name or tag), read a document from its card, and delete, tag or re-index several at once. With originals kept, a document's uploaded file can be downloaded again from its card or the source viewer. A finished job says how many chunks kept their vectors and how many of the previous version were removed, and names any other document with exactly the same bytes (cards show "same content as …"). With the sqlite job store, a re-index or URL fetch cut off by a restart starts again on its own (`REQUEUE_INTERRUPTED_JOBS` is on by default).
- **Re-index from stored originals** (opt-in): with `RAW_DOCUMENT_DIR` set, the original upload is kept and a document can be re-chunked and re-embedded without re-uploading it — `POST /documents/{filename}/reindex`, or `POST /documents/reindex` for every document chunked by an older chunker version (the corpus panel flags those and offers a ↻ button). With `RAW_DOCUMENT_VERSIONS` set too, a re-upload keeps up to that many earlier originals: `GET /documents/{filename}/versions` lists them and `POST /documents/{filename}/versions/{version}/restore` puts one back (`docrag versions`).
- **Query log** (opt-in, `QUERY_LOG_ENABLED`): every question and summary — its text, workspace, outcome and best passage score — kept in a small sqlite file (`QUERY_LOG_PATH`, capped at `QUERY_LOG_MAX_ROWS`), long after the trace buffer has moved on. `GET /query-log?uncovered=true` (full key; `docrag queries --uncovered`) lists what people asked that the documents didn't answer — the gaps worth filling, and `POST /query-log/recheck` (`docrag queries --recheck`) searches the latest of them again after an upload, with no LLM call, to say which now find a passage. Each row also names the documents its answer drew on (`GET /query-log?filename=`, "Questions that cited this" on a card). It holds what users typed, so it is off by default and never part of a backup.
- **Tuning the relevance bar**: `GET /traces/score-report` (`docrag traces report`, Traces panel → Score report) sets the best rerank score of each traced question, answered against not answered, and once there are at least 20 of each suggests a `RERANK_MIN_SCORE` for your corpus — "Use it for this workspace" sets it there; `GET /traces/{a}/diff/{b}` (`docrag traces diff A B`, Compare) shows which settings differ between two traces and which passages moved; `POST /traces/{id}/rerun` (`docrag traces rerun ID --min-score 0.3`, Trace tab → Search again) searches a traced question again under another bar and says whether it would be answered. Each workspace can have its own bar, recency weight, answer language and format (`PUT /workspaces/{name}/settings`, Settings → Administration; `WORKSPACE_SETTINGS_PATH` keeps them across restarts), and its cached answers can be seen and cleared (`/answer-cache`).
- **Add a site** (with URL ingest on): `POST /documents/from-sitemap` (`docrag add-url URL --sitemap`, the URL field's "sitemap or feed") adds the pages a sitemap, sitemap index, RSS or Atom feed lists — on its own host, at most `SITEMAP_MAX_PAGES` — fetched one by one in the background. Each import has an id: `GET /documents/sitemap-imports/{id}` (and server activity in the corpus panel) shows how far it is, `DELETE` cancels it, `docrag add-url --sitemap --wait` waits for it, `docrag imports --sitemaps` lists them (`--cancel ID` stops one). Pages indexed before are skipped when the sitemap's `<lastmod>` isn't newer (else fetched conditionally); gzipped sitemaps and a site's `robots.txt` (`Sitemap:` lines) are read; pages whose names clash are named from their URL.
- **Scheduled backups** (opt-in, `BACKUP_DIR`): the `/export` zip of every workspace written to `BACKUP_DIR/<workspace>/` every `BACKUP_INTERVAL_HOURS` (24), the newest `BACKUP_KEEP` (7) kept, each with every document's kept earlier versions; `/health/ready` reports the last one. Each is read back when written; `GET /backups`, `POST /backups/run`, `POST /backups/{name}/verify` and `/restore` (`docrag backup list|run|verify|restore`, Settings → Administration) list, write, check and restore them without downloading anything. `GET /backups/{name}` downloads one and `DELETE` removes it (`docrag backup download|delete`); a check applies restore's own rules, so "verified" means a restore will bring every document back. `GET /admin/consistency` (`docrag check`) reports how the index and the stored originals agree, and changes nothing; `POST /admin/consistency/repair` (`docrag check --repair originals|versions|incomplete`, Settings → Administration) puts right only the findings asked for. In Docker, point it at the data volume (`/app/data/backups`).
- **Background imports**: `background=true` on `POST /documents/archive`, `POST /import` and `POST /backups/{name}/restore` imports a zip or backup larger than the indexing queue without anything deferred: documents are queued as room frees. `GET /documents/imports[/{id}]` follows one and `DELETE` stops it (`docrag import --background`; the corpus panel's server activity). Past `MAX_WAITING_IMPORTS` (8) waiting their turn, another is refused with 429 before its file is copied.
- **Settings check and audit log**: `GET /admin/doctor` (`docrag doctor`, Settings → Administration) reports risky configuration — backups that hold no originals or share the data disk, a nearly full disk, a memory budget the models and ingest backlog can exceed, an open server, several worker processes. `AUDIT_LOG_PATH` keeps the audit events (deletes, re-indexes, restores, workspace changes) in sqlite, readable with `GET /admin/audit` and `docrag audit`; they survive log rotation and a workspace delete.
- **Sync a folder**: `docrag sync DIR [--delete] [--dry-run]` uploads only the files whose bytes differ from what is indexed (`content_sha256s` on `GET /documents`), and with `--delete` removes documents it uploaded from that folder whose file is gone.
- **Structured extraction** (opt-in, `EXTRACTION_ENABLED`): select documents, name the fields (a contract's value, its start date, ...) and get a table with one row per document and each value's page (click it to open the passage), saved as CSV or JSON; field lists can be saved for reuse (`POST /extractions`, `docrag extract`, the MCP tool `extract_fields`). A document that fits one prompt takes one model call; a longer one is read through the passages that match each field, its fields asked in groups so that each one's two best passages are read (two calls for twenty fields of a 14,000-character contract, at most one per field with a very small context window).
- **Versions compared, quotes on the page**: a document's earlier version is compared with the current one section by section; a citation opened on the original PDF shows its quoted passage marked on the page.
- **Buckets and sign-in**: an S3-compatible bucket kept in step like a watched folder (`S3_BUCKET`); people signed in by your reverse proxy let in without a key (`TRUSTED_HEADER_USER`); OpenTelemetry traces (`OTEL_ENABLED`); the MCP server over HTTP (`docrag-mcp --http`).
- **Ready-made monitoring**: `docs/observability/` has Prometheus alert rules and a Grafana dashboard over the `/metrics` series, including the last backup, free disk, watched files, failed jobs by kind and overdue URL refreshes. `/health/ready`'s `last_backup` says how many documents that backup holds no original of.
- **Vector quantization** (opt-in, `QDRANT_QUANTIZATION=scalar`): Qdrant keeps int8 copies of the dense vectors in RAM — about a quarter of the memory — and rescores the best `QDRANT_QUANTIZATION_OVERSAMPLING` × limit candidates with the full vectors. Switched on (or off) in place at startup, with no re-index.
- **Source viewer**: click a citation to open the source document reconstructed from its chunks, scrolled to and highlighting the cited passage. It fetches a page around the citation (`GET /documents/{filename}/content?around=<chunk_id>&radius=N`, or `start`/`end` ordinals) rather than the whole document, and says so when a re-index has replaced the cited passage. With originals kept, a PDF can also be shown as the original file, opened at the cited page in the browser's own PDF viewer.
- **Per-document search scope and tags**: restrict a question to a chosen subset of the indexed corpus, or tag documents (`PATCH /documents/{filename}/tags`, edited inline in the corpus panel — no re-embedding) and scope by tag. Each conversation keeps its own scope.
- **Answer cache**: a repeated question (same scope, settings and corpus) is answered instantly from an in-process cache instead of re-running retrieval and the LLM; any upload, delete or tag change invalidates it, and Regenerate always asks again (`ANSWER_CACHE_SIZE`, `ANSWER_CACHE_TTL_SECONDS`).
- **Prompt cache**: a question whose retrieval lands on exactly the same prompt as an earlier one (same passages, history, model and options) reuses that reply instead of calling the LLM again — so unrelated uploads, which empty the answer cache, don't make every repeated question slow (`PROMPT_CACHE_SIZE`, 256; 0 = off). Citations and spans are checked again; the answer and its trace say `prompt_cached`. Follow-up rewrites are remembered too (`CONDENSE_CACHE_SIZE`). A cut-off or truncated reply is never kept.
- **Continue a cut-off answer**: an answer that stopped at `LLM_MAX_TOKENS` has a Continue button (`POST /questions/continue` with its `trace_id`): the same prompt is sent again with the partial answer, and the rest is added to the same turn. When the model server silently cut the prompt itself (its reported prompt tokens far below the estimate), the answer says so (`prompt_cut`) — usually a sign to raise `OLLAMA_NUM_CTX`. Each answer also counts its citing sentences that no passage sentence supports (`unsupported_claims`, in the trace and metrics).
- **Context-window fitting**: with `OLLAMA_NUM_CTX` or `LLM_CONTEXT_WINDOW` set — or for an OpenAI or Anthropic model LiteLLM knows the window of — the prompt drops the lowest-ranked sources and then the oldest history until it fits with room for the answer, instead of letting the model server silently cut the grounding rules off its front. Chinese, Japanese and Korean text is counted at a token per character. The trace records what was left out.
- **Per-query debug traces**: every question's retrieval candidates, rerank keep/drop decisions, the exact LLM prompt, and stage timings are recorded and browsable via `GET /traces` (filtered by how the question was answered: `?answer_status=uncited`), a per-message drawer, and a trace-history browser in the UI. The Asked questions and Feedback panels download as CSV.
- **More in the chat**: recently deleted conversations can be restored for 30 days (from the conversation list); an answer can be asked again with another configured model and compared side by side with the first; selecting text in an answer or passage offers Ask about this, Similar passages and Copy as quote; the source viewer has a table of contents (`GET /documents/{filename}/outline`) and "Copy with citation"; the Search panel keeps recent searches, groups results by document, downloads them as CSV and explains why an expected passage didn't come up (`explain` on `POST /search`, `docrag search --explain --expect FILE`). Single-key shortcuts can be switched off in Settings, and the API key field has "Test key".
- **Chat UX**: markdown-rendered answers (images in answers are never loaded — only their alt text shows, so a poisoned document can't make the browser fetch a URL; links open in a new tab), copy-to-clipboard with the citations as footnotes, retry on failure (and "Ask again" on a question left without an answer; a question refused because the server is busy is asked again after a countdown), a "weakly supported" flag when the best passage only just cleared the bar, "not relevant" feedback on a single cited source, edit a question and ask again in a forked conversation, chat export (Markdown/JSON) and JSON import, conversation search (list and ⌘K palette), keyboard shortcuts (⌘K palette, ⌘⇧O new chat, ⌘U upload, ⌘, settings, ⌘J theme, ⌘⇧F search passages, ⌘\\ inspector, `/` focus the question box, `]`/`[` next/previous conversation, Esc stop the answer; `?` lists them all; on touch screens Enter starts a new line and the Ask button sends), "Ask about these" on documents to scope the chat to them, and a responsive layout with a light/dark theme that follows the OS until you pick one — on narrow screens the side panel and the inspector open as drawers. Works over plain HTTP on a LAN address (Compose serves loopback only unless `API_BIND=0.0.0.0`; set `API_KEY` too), and several tabs share one history. History lives in IndexedDB (localStorage keeps a compact copy for first paint), so it isn't capped by localStorage's ~5 MB.
- **Evaluation harness**: retrieval-quality metrics (hit@k, recall@k, MRR, nDCG@k) at file and chunk level over a labeled dataset — measured on the same retrieval path the API runs, per stage (`--arm reranked|fused|dense|sparse`) — with a fixture corpus, a committed baseline and a regression gate that refuses to compare mismatched runs, plus an answer-generation mode feeding the RAGAS runner (`eval/harness.py`; RAGAS can judge with a local model via `--llm`). CI runs the handbook set against its baseline on every push.
- **Access and limits**: an optional shared `API_KEY`, plus an optional read-only `API_READ_KEY` for people who should ask questions but not change the corpus (403 on uploads, deletes, re-index, tags, export, import, feedback and metrics; the UI asks `GET /access` and hides those controls). `ALLOWED_REQUEST_PROVIDERS` lists the LLM providers a question may switch to; unset, only `LLM_PROVIDER` and the self-hosted ones, so a caller can't pick a paid one (OpenAI, Anthropic) unless you list it. Unauthorized or oversized requests are refused before their body is read. At most `MAX_CONCURRENT_QUESTIONS` questions run at once; past that a question gets 429 + `Retry-After`, and uploads past the indexing queue's limit wait and retry on their own. `RATE_LIMIT_PER_MINUTE` (off by default) caps each client's changes and wrong-key attempts per minute. Everyone holding the shared `API_READ_KEY` counts as one owner ("read"): they see each other's traces, batches and shares, and can delete each other's shares. Give people who shouldn't see each other's questions named keys (`API_KEYS_FILE`). `METRICS_KEY` is a scrape-only key for `GET /metrics` (for Prometheus). `DOCS_ENABLED=false` turns off `/docs` and `/redoc`, whose pages load Swagger UI and ReDoc from a CDN on the UI's origin.
- **Backup and restore**: `GET /export` (full key; "Download a backup" in the ⌘K palette) returns a zip with a manifest of every document (tags, upload time, chunker version), the stored originals and the feedback rows. `POST /import` ("Restore documents from a backup") re-indexes each stored original with its tags and upload time and adds the feedback back; documents already indexed are kept as they are.
- **Named keys** (`API_KEYS_FILE`): keys with a name, a level and the workspaces they may use, in a TOML file of their SHA-256s that is read again when it changes; audit events name the key. A key can also have `expires = 2027-01-31`, `disabled = true`, its own `rate_per_minute`, and two `sha256` values while it is being changed. `docrag new-key NAME [--read] [--allow WS]` prints a key and its entry.
- **Shared answers** (opt-in, `SHARES_ENABLED`): "Share link" under an answer (or the whole conversation from ⌘K) stores a frozen copy and copies a `#s=…` link that opens read-only for anyone whose key may use that workspace; expires after `SHARE_TTL_DAYS`.
- **Feedback review**: with `FEEDBACK_ENABLED`, a Feedback panel lists answer ratings (filter to thumbs-down) and opens a rated answer's trace.
- **Security headers**: the UI is served with a strict Content-Security-Policy and may not be framed; every response carries `nosniff` and `no-referrer`. Text in a document imitating a prompt source header (`[2] filename=…`) is rewritten, without its number, before it reaches the model. See [SECURITY.md](SECURITY.md).
- **Observability**: configurable application logging (`LOG_LEVEL`; `LOG_FORMAT=json` for one JSON object per line, with one access line per request carrying its id), an `X-Request-ID` on every response that also appears in every log line and in the request's trace, `GET /metrics` (Prometheus: stage latencies, answers by grounding status, truncated answers, citation retries, feedback ratings, LLM tokens reported by the provider, questions running, the indexing backlog, document count, build version), `GET /health` (liveness, with the running version — the UI offers a reload when it changes under an open page), `GET /health/ready` (readiness — probes Qdrant and the generation provider, and reports an index built for another embedding setup, which the UI shows as a banner with the way out). Answers carry the token usage the provider reported (`usage` on the response, the `done` frame and the trace).
- **Fallback provider** (opt-in, `LLM_FALLBACK_PROVIDER`): asked when the provider is rate limiting or failing (429 or 5xx) before it has sent any text; the prompt goes to it, so choosing a hosted one sends passages there.
- **Provider flexibility**: local Ollama by default; any self-hosted OpenAI-compatible server (vLLM, llama.cpp, LM Studio — `LLM_PROVIDER=openai_compatible`), OpenAI, or Anthropic's Claude (`LLM_PROVIDER=anthropic` with `ANTHROPIC_API_KEY`; `ANTHROPIC_MODEL`, default `claude-sonnet-5-5`) are user-selectable alternatives for generation only — embeddings always stay local, and uploads and indexing never call a hosted API. Provider errors reach clients as a short reason, never the provider's raw message.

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

## Architecture

The question-answering pipeline (`api/pipeline.py`):

1. Optionally condense a follow-up question using client-sent conversation history into a standalone retrieval query (one extra LLM call). Skipped when there's no history, and also when the follow-up is already standalone — it names no anaphora (`it`, `that`, `those`, …), no continuation word (`more`, `details`, `explain`, `second`, `steps`, …), doesn't open like "and …" or "what about …", and still has enough substantive words to retrieve on. That call is fully serial ahead of retrieval and measured 2.5-7.3s against a local model, so skipping it for "What is the referral bonus amount?" is pure latency saved; anything ambiguous still condenses. The rewrite is cleaned of echoed labels and preambles and dropped when it isn't a question; exchanges answered "not enough information" are left out of the history it reads. The trace's `condense_note` says why a follow-up wasn't rewritten.
2. Embed the (condensed) query locally — and, for a rewritten follow-up, the question as typed too: both are searched and RRF-fused before one rerank against the rewrite.
3. Hybrid search: dense + sparse retrieval, fused server-side in Qdrant with RRF `k=60` where supported, else fused in application code.
4. Cross-encoder rerank the fused top-N candidates — scored as `filename › section` + text, the same string that was embedded — and drop anything below `RERANK_MIN_SCORE`. When nothing clears it, the `RERANK_FALLBACK_COUNT` (3) best-ranked passages are used anyway as *weak matches*: the prompt tells the model to answer from them only if they state the answer, and the answer is flagged `weak_matches` ("weak match" in the UI). Every reranker scores on its own scale, so a fixed floor alone refused questions the documents answer.
5. Expand each surviving chunk's *generation* context with up to `CONTEXT_NEIGHBOR_RADIUS` neighboring chunks (small-to-big retrieval) — citations still point at the original chunk.
6. Generate an answer through LiteLLM (Ollama or OpenAI) from a context-only, citation-required prompt — streamed over `/questions/stream` (which also emits `stage` progress frames ahead of each phase, since retrieval can run for tens of seconds before the first token: `searching`, `waiting_for_model` when another question has the local model, `reading` with the prompt's size and, once measured, how long the model takes to read it) or returned whole from `/questions`. An answer that cites nothing gets its citations added: on a local model by matching its sentences to the passages (`CITATION_RETRY_MODE=auto`, "auto-cited" in the UI), on a hosted one by one more LLM call.
7. Return the answer, citations, per-stage latency timings, and a trace ID.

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

Document ingestion (`POST /documents`) runs as a background job: the request returns a `job_id` immediately (HTTP 202), and `GET /documents/jobs/{job_id}` reports progress (`queued` → `parsing` → `embedding` → `done`/`failed`) as the document is parsed, chunked, embedded (with filename/section-prefixed contextual text), and indexed in batches, tagged with an embedding-model version so a later model change is detected and queries are refused until re-ingestion. `GET /documents` lists the indexed corpus; `DELETE /documents/{filename}` removes a document's chunks (and its stored original, when kept).

Qdrant server-side hybrid query is used where available (with `QDRANT_PREFER_GRPC` to skip REST JSON overhead). If the installed Qdrant server or client doesn't support the needed hybrid query shape, DocRAG fetches dense and sparse results separately and performs RRF in application code.

## Repository Structure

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
├── docs/           # design notes
└── .github/        # CI and release workflows
```

## Run it

```bash
docker compose up
```

Needs Docker Compose v2.24+ (Docker Engine 25+): the file uses an optional `env_file` entry and `start_interval` healthchecks. Once a release is tagged, `DOCRAG_VERSION=<version> DOCRAG_PULL_POLICY=always docker compose up` runs it instead of building (`ghcr.io/jaswanth1524/retrieval-ai-platform:<version>`, linux/amd64 and linux/arm64; `latest` follows the newest release, and `<version>-ocr` / `latest-ocr` are the same image with OCR for scanned PDFs and pictures). A version is required when pulling: the default `local` tag is only ever built, never published. Until a release exists, `docker compose up --build` builds the image from the checkout.

**A durable setup in one step:** `docrag init` (the CLI, see below) writes a `.env` with
a generated `API_KEY`, originals kept (`RAW_DOCUMENT_DIR`), the sqlite job store with
interrupted jobs re-queued, daily backups and the audit log; `docrag init
--ollama-in-compose` also points the API at Compose's own Ollama, which `docker compose
--profile ollama up` starts (the `ollama-pull` service fetches `LLM_MODEL` once).

The UI and API are published on `127.0.0.1:8000` only. To open DocRAG from another device, set `API_BIND=0.0.0.0` in `.env`, and set `API_KEY` too: with no key, anyone who can reach the port can upload, delete and download the whole corpus.

The Compose file runs two services: Qdrant, and the API. The API's Docker image builds the `frontend/` React app and serves the built static files itself, so the browser UI and the JSON API share a single origin/port — there is no separate UI container. It loads non-secret defaults from `.env.example`; copy it to `.env` (`cp .env.example .env`) to set real secrets such as `OPENAI_API_KEY` — values in `.env` override `.env.example` and the file is git-ignored. The hosts in `.env.example` are the compose-network ones (`QDRANT_URL=http://qdrant:6333`, Ollama at `host.docker.internal`); when running the API on the host with `uv run uvicorn`, set them to `localhost` in your `.env`.

The default `OLLAMA_BASE_URL` targets `host.docker.internal`, which Docker Desktop (macOS/Windows) resolves automatically. On native Linux, Compose maps this via `extra_hosts: host-gateway` — but Ollama there listens on `127.0.0.1` only by default, which the container can't reach ("Cannot reach Ollama"). Either make it listen on the Docker bridge too (`sudo systemctl edit ollama`, add `Environment="OLLAMA_HOST=0.0.0.0"` under `[Service]`, restart it, and let the bridge through any host firewall — keep port 11434 closed to the outside), or run Ollama inside Compose (`docker compose --profile ollama up` with `OLLAMA_BASE_URL=http://ollama:11434`). Ollama itself must be running with the configured model pulled (default `llama3.1:8b`); with the profile, the API starts once `ollama-pull` has fetched it.

For local iteration without a full container rebuild:

```bash
uv sync --extra dev
uv run uvicorn api.main:app --reload      # API alone, against localhost Qdrant/Ollama
npm --prefix frontend run dev             # Vite dev server, proxies API calls to :8000
```

> **Note:** the default reranker (`jinaai/jina-reranker-v2-base-multilingual`, int8
> export) is ~0.28 GB (the fp32 export, `RERANKER_ONNX_FILE=`, is ~1.1 GB) and downloads
> once on first use (or at boot if `WARMUP_MODELS=true`) into the `model_cache` volume,
> so container recreates don't download it again.
>
> It is also the memory floor: reranking peaked around **1.4 GB** with the int8 default
> and **2.3-2.7 GB** with fp32 (depending on the corpus), so give Docker at least **4 GB**
> (Docker Desktop → Settings → Resources). Compose caps the API at `API_MEM_LIMIT`
> (default `4g`) and restarts it if it is ever killed.
>
> Qdrant's ports are published on `127.0.0.1` only, with its CORS off (web pages can't
> call it). Set `QDRANT_API_KEY` (and uncomment `QDRANT__SERVICE__API_KEY` in
> `docker-compose.yml`) if any other program on the machine can reach them.
> For scanned PDFs, build the image with OCR: `UV_EXTRAS=ocr docker compose up --build`
> (or pull `DOCRAG_VERSION=<version>-ocr`). `docrag doctor` warns when `UV_EXTRAS` asks
> for OCR and the running image has none. OCR needs about 4 GB of address space in the
> parse process: Compose sets `PARSE_MEMORY_LIMIT_MB=4096`; don't lower it with OCR.
>
> The API container runs with a read-only root filesystem, no Linux capabilities and
> `no-new-privileges`. It writes only to the model cache volume, a tmpfs `/tmp` and the
> `/app/data` volume (`docrag_data`), where `JOB_STORE_BACKEND=sqlite`,
> `RAW_DOCUMENT_DIR=./data/originals` and `FEEDBACK_ENABLED` keep their files. A store
> that is turned on but can't write its directory stops the API at startup with a
> message naming the setting.
> That peak is reached when the model loads, so a container that boots and answers one
> question has already hit its high-water mark. If you raise `RERANKER_BATCH_SIZE` above
> `RERANK_CANDIDATES`, the reranker scores every candidate in one forward pass instead
> and the peak jumps to ~6.3 GB, which OOM-kills the container (exit 137) — see the
> comment on that setting in `.env.example`.

## Development commands

Backend (`uv`-managed, from repo root):

```bash
uv sync --extra dev            # install backend + test + lint + typecheck deps
uv run pytest                  # run backend test suite
uv run ruff check .            # lint
uv run ruff format .           # format (CI checks it)
uv run mypy api eval cli         # typecheck (strict mode)
make check                     # the backend and frontend gates CI runs, coverage floor and audits included (not e2e)
make golden                    # regenerate the chunking and OpenAPI snapshots, then review the diff
make settings-docs             # regenerate docs/settings.md after changing a setting or its comment
```

Frontend (`frontend/`, npm-managed):

```bash
npm ci                         # install deps (matches CI)
npm run test                   # vitest run (all tests)
npm run test:coverage          # the same with the coverage floors CI enforces
npm run build                  # tsc -b && vite build -> frontend/dist
npm run lint                   # oxlint
npm run typecheck:tests        # type-check the vitest suite (vitest itself doesn't)
npx playwright install chromium   # once: browser for the E2E suite
npm run e2e                    # Playwright E2E: prod build + mocked API (desktop + mobile smoke)
npm run e2e:smoke              # @smoke specs only
```

CI (`.github/workflows/ci.yml`) runs on every pull request and push to `main` (each job below says when it differs), with a read-only token and superseded runs cancelled. It also runs weekly on `main` (Monday 05:23 UTC), so a new advisory against a pinned dependency or base image is noticed without a push, and can be started by hand from the Actions tab.

- **backend** (Python 3.12 and 3.13): `uv sync --locked` (a lockfile that drifted from `pyproject.toml` fails) → pytest (with coverage on 3.12, which must stay at or above 92%; each test times out after 120 s; `tests/test_openapi_snapshot.py` names any breaking API change) → import the eval extra; then, on 3.12, ruff check → ruff format --check → mypy → build the CLI wheel and run its commands from a throwaway venv (`make cli-smoke`) → on pull requests and pushes to `main`, check that no eval baseline was lowered (`eval.baseline_guard`; the `accept-eval-drop` label allows it) → validate the eval datasets (`make validate-evals`) → `pip-audit` of the runtime dependencies (core, the `ocr` extra and the CLI's `mcp` extra).
- **qdrant**: the server-only tests (`tests/test_qdrant_server.py`: server-side hybrid query, IDF, payload indexes, tags) against a `qdrant/qdrant:v1.20.3` service container — they skip locally unless `DOCRAG_TEST_QDRANT_URL` is set — then, against their committed baselines, the retrieval evals on the handbook, mixed-format and makerspace sets and the answer evals of six sets replayed from recorded model replies (handbook, unanswerable, followup, compare, summary, chain); models are cached between runs.
- **frontend**: vitest → build → lint → type-check the tests → `npm audit --omit=dev`.
- **dependency-review** (pull requests): fails on a newly added dependency with a known high-severity vulnerability. It needs the repository's Dependency graph (Settings → Code security); while that is off the job is skipped with a notice.
- **secret-scan** (pull requests and pushes to `main`): gitleaks over the new commits fails on a committed key, token or password.
- **e2e**: Playwright against the production build with a mocked API; a test that passes only on its retry fails the run.
- **docker**: builds the image (layer cache in GitHub Actions), boots it through Compose with the hardened settings and a real Qdrant, checks `/health`, `/health/ready`, the served UI and the reported version, loads the models in the hardened container, uploads a document and searches it, and scans the image with Trivy (a fixable CRITICAL vulnerability fails).

- **eval-prod** (weekly and by hand): `make eval-retrieval-prod`, the retrieval evals at the default chunk size plus the multi-hop and multilingual sets, each against its baseline.
- **docker-ocr** (pushes, the weekly run, by hand, and pull requests that touch the image, the parsers or CI): builds the image with `UV_EXTRAS=ocr`, imports its OCR engine inside it, OCRs a scanned PDF in the compose stack and scans it with Trivy like the default image.

Releases (`.github/workflows/release.yml`): pushing a tag `vX.Y.Z` that matches `version` in `pyproject.toml`, on a commit that is on `main` and whose CI passed (the release waits up to an hour for that run), publishes `ghcr.io/<owner>/<repo>:X.Y.Z` (linux/amd64 and linux/arm64) with build provenance and an SBOM, signs it with cosign (keyless), scans it with Trivy (a fixable CRITICAL vulnerability in either the amd64 or the arm64 image stops the release before the push; HIGH findings go to the Security tab) and creates the GitHub release from that version's `CHANGELOG.md` section, which must exist and be non-empty (`tests/test_release_metadata.py` checks it, and that `frontend/package.json` and the Qdrant pins agree). The first push of a package to GHCR may start private: set it to public in the package settings if you want anonymous pulls. To check a pulled image was signed by that workflow, install [cosign](https://docs.sigstore.dev/cosign/system_config/installation/) and run `make verify-image DOCRAG_VERSION=X.Y.Z` (a fork sets `DOCRAG_IMAGE` and `DOCRAG_REPO`).

## Configuration

All runtime configuration lives in `api/settings.py` (`AppSettings`, pydantic-settings) and is read from environment variables — see `.env.example` for the full list with defaults and explanatory comments, including hybrid-retrieval tuning (`RRF_K`, `RERANK_TOP_K`, `RERANK_MIN_SCORE`, ...), chunking (`CHUNK_SIZE_TOKENS`, `CHUNK_OVERLAP_TOKENS`, ...), conversation memory (`CONVERSATION_CONDENSE_ENABLED`, `CONVERSATION_MAX_HISTORY_MESSAGES`), and provider selection (`LLM_PROVIDER`, `OPENAI_API_KEY`, ...).

[`docs/settings.md`](docs/settings.md) lists every setting grouped by topic, with its type, default and limits (generated from `api/settings.py` with `make settings-docs`).

## API reference

The API documents itself: Swagger UI at `/docs`, ReDoc at `/redoc`, the schema at `/openapi.json` (all behind `API_KEY` when one is set). `tests/golden/openapi.json` is the committed copy; a change to the API shows up as a diff there.

From a script (drop the `X-API-Key` header when no key is set):

```bash
KEY="X-API-Key: $API_KEY"
# Upload: 202 with a job id; indexing runs in the background.
job=$(curl -fsS -H "$KEY" -F file=@handbook.pdf http://127.0.0.1:8000/documents | jq -r .job_id)
# Poll until the state is "done" (or "failed", with an error).
curl -fsS -H "$KEY" "http://127.0.0.1:8000/documents/jobs/$job" | jq '{state, error}'
# Ask: the whole answer at once, with its sources and answer_status.
curl -fsS -H "$KEY" -H 'Content-Type: application/json' \
  -d '{"question": "How many days of leave do I get?"}' \
  http://127.0.0.1:8000/questions | jq '{answer, answer_status, sources: [.sources[] | {filename, page}]}'
# Or streamed as Server-Sent Events: stage*, sources, delta*, done.
curl -N -H "$KEY" -H 'Content-Type: application/json' \
  -d '{"question": "How many days of leave do I get?"}' http://127.0.0.1:8000/questions/stream
# Summarize a whole document (or "mode": "compare" with two filenames); /stream also exists.
curl -fsS -H "$KEY" -H 'Content-Type: application/json' \
  -d '{"mode": "summarize", "filenames": ["handbook.pdf"], "instruction": "leave rules"}' \
  http://127.0.0.1:8000/questions/summary | jq '{answer, chunks_read, chunks_total}'
# Passages only, no LLM:
curl -fsS -H "$KEY" -H 'Content-Type: application/json' -d '{"query": "leave policy"}' \
  http://127.0.0.1:8000/search | jq '.results[] | {filename, page, rerank_score}'
# A question narrowed like a search (pages, a section, chunk ids, documents left out),
# answered as bullet points in German:
curl -fsS -H "$KEY" -H 'Content-Type: application/json' \
  -d '{"question": "What changed?", "filenames": ["handbook.pdf"], "page_min": 10,
       "page_max": 14, "answer_format": "bullets", "answer_language": "German"}' \
  http://127.0.0.1:8000/questions | jq '{answer, usage}'
# Every trace of the workspace as JSON Lines (all of them with TRACE_STORE_PATH):
curl -fsS -H "$KEY" http://127.0.0.1:8000/traces/export -o traces.jsonl
```

`usage.cost_usd` is an estimate at the hosted model's list price (LiteLLM's bundled
table); local models have none. An identical question asked while the same one is being
answered waits for it and gets its answer (`cached: true`) rather than running again.

Every change to the corpus (delete, tag change, re-index, refresh, version restore, job
cancel, backup import, workspace create/delete) is logged on `api.audit` — with
`LOG_FORMAT=json` as an `audit` object carrying the workspace, the kind of key used
(`full`, `read`, `open`, or `system` for the folder watcher) and the client address. It
is kept at any `LOG_LEVEL`. With named keys (`API_KEYS_FILE`) each event also carries the key's name (`key_name`).

Traces: with the `otel` extra installed (`uv sync --extra otel`; `UV_EXTRAS=otel` for the
image) and `OTEL_ENABLED=true`, each request, each outgoing HTTP call (its URL without a
query string) and each LLM call (provider, model, tokens; never the prompt, the answer or
an error's message, only its type) is a span; a request's span keeps its query's
parameter names but not their values. Spans are sent over OTLP/HTTP to `OTEL_EXPORTER_OTLP_ENDPOINT`
(`OTEL_EXPORTER_OTLP_HEADERS` for a token). The request's `X-Request-ID` is on its span as
`docrag.request_id`. `OTEL_SAMPLE_RATIO` traces a share of requests.

To scrape the metrics with Prometheus when `API_KEY` is set, give it `METRICS_KEY`: a key that opens `/metrics` and nothing else, and is still answered while its address is past the wrong-key limit (the full key works too, but a scraper shouldn't hold it). `http_headers` needs a recent Prometheus — on an older one, put the header on a proxy in front:

```yaml
scrape_configs:
  - job_name: docrag
    static_configs:
      - targets: ["docrag-host:8000"]
    http_headers:
      X-API-Key:
        secrets: ["<your METRICS_KEY>"]
```

## Command line and MCP

The `docrag` command talks to a running DocRAG over its REST API, so the key, read-only
key, rate limits and question slots apply as they do to the web UI. It is its own small
package (httpx only — none of the server's models or parsers), installed from the
repository on any machine that can reach the server:

```bash
uv tool install ./cli            # or: pipx install ./cli
uv tool install './cli[mcp]'     # also the docrag-mcp server
```

Inside the repository, `uv run python -m cli` is the same command without installing it.
`--url`/`DOCRAG_URL` (default `http://127.0.0.1:8000`), `--api-key`/`DOCRAG_API_KEY` and
`--workspace`/`DOCRAG_WORKSPACE` select the server:

```bash
docrag status                            # exits 1 when the server isn't ready
docrag ingest ./handbook ./notes.pdf     # folders recursively; waits for indexing
docrag ingest ./repo --exclude "*.py" --exclude node_modules --tag eng
docrag preview scan.pdf                  # how it would be indexed; indexes nothing
docrag add-url https://example.com/policy.html [--tag hr] [--refresh-minutes 60]
docrag ask "How many days of leave do I get?" --file handbook.pdf [--strict]
docrag chat                              # questions from stdin, with the conversation
docrag search "leave policy"             # or --like CHUNK_ID: passages like that one
docrag summarize handbook.pdf [other.pdf ...] --focus "deadlines"   # 2 = compare, 3+ = brief
docrag read handbook.pdf [--around CHUNK_ID]   # a document's passages, or around a citation
docrag tags add handbook.pdf hr          # set / add / remove; --tag on ask and search
docrag delete old.pdf
docrag reindex --stale                   # or one document; needs RAW_DOCUMENT_DIR
docrag refresh policy.html               # a URL-ingested document, fetched again
docrag refresh policy.html --every never # or MINUTES / default: how often it is checked
docrag jobs [--cancel JOB_ID]            # indexing in progress, from anywhere
docrag jobs --failed                     # or --recent: finished jobs the server keeps
docrag jobs --retry JOB_ID               # a failed URL fetch or re-index, run again
docrag traces [show ID | export FILE]    # recent question traces; --status uncited
docrag traces report | diff A B          # relevance score report; compare two traces
docrag traces what-if --min-score 0.1    # would the latest unanswered questions be answered?
docrag feedback                          # answer ratings (FEEDBACK_ENABLED)
docrag feedback rate TRACE_ID down       # rate an answer (ask --json prints its trace_id)
docrag original handbook.pdf -o copy.pdf # the stored original (RAW_DOCUMENT_DIR)
docrag workspaces list|create NAME|delete NAME
docrag watch [--scan]                    # the watched folder's state
docrag versions handbook.pdf [--restore VERSION]   # needs RAW_DOCUMENT_VERSIONS
docrag shares [show ID | delete ID] [--mine]       # shared answers (SHARES_ENABLED)
docrag shares create ANSWER.json [--title T] [--question Q]  # share a saved `ask --json` answer
docrag access                                     # what this key unlocks, and its workspaces
docrag metrics --grep docrag_questions            # the server's Prometheus metrics (full key)
docrag ask "..." --json > a.json && docrag recheck a.json   # does it still hold?
docrag queries [--uncovered|--recheck]   # the query log (QUERY_LOG_ENABLED)
docrag export backup.zip                 # and: import backup.zip
docrag import backup.zip --background    # queued as room frees; nothing deferred
docrag ingest big.zip --background       # the same for a zip of documents
docrag sync ./handbook --delete --dry-run   # upload only what changed
docrag doctor                            # risky settings; exits 1 on a warning
docrag audit [--event document.]         # the audit log (AUDIT_LOG_PATH)
docrag search "leave" --explain --expect handbook.pdf   # where the passage was lost
docrag ask "What changed?" --file handbook.pdf --page-min 10 --answer-format bullets \
  --format markdown                      # sources as footnotes with their quotes
docrag completion zsh > "${fpath[1]}/_docrag"   # or bash; generated from the commands
```

Named servers live in `~/.config/docrag/config.toml` (`DOCRAG_CONFIG` for another file),
picked with `--profile NAME` or `DOCRAG_PROFILE`; `[default]` applies without one. A key
is never written there — `key_env` names the variable holding it:

```toml
[default]
url = "http://127.0.0.1:8000"

[profiles.prod]
url = "https://docs.example.com"
workspace = "legal"
key_env = "DOCRAG_PROD_KEY"
```

Flags win over `DOCRAG_*` variables, which win over the profile. At a terminal `chat`
edits lines and remembers earlier questions (↑) in `$XDG_STATE_HOME/docrag/history`.

`--json` gives machine-readable output; the exit code is 1 when a request (or any upload,
or any file `delete` names) failed, with `ask --strict` 3 when the documents don't answer
the question, and 130 after Ctrl-C (in `chat`, Ctrl-C stops the answer and the
conversation goes on). `ask`
and `chat` say how an answer was grounded (not found, uncited, auto-cited, weak match)
and, while a local model works, print the stage and the time waited every 15 s. `chat`
asks each question with the conversation so far, leaving out answers that found nothing
(`/new` starts over). Uploads that meet a full indexing queue wait and retry, as the UI does. `ingest`,
`add-url` and `import` wait for indexing for up to `--timeout` seconds (default 3600, 0 =
no limit); anything still indexing then is reported and goes on on the server.

The MCP server offers `list_documents`, `search_passages`, `ask`, `summarize`,
`read_document`, `document_outline`, `document_versions`, `verify_text`, `index_status`,
`list_jobs`, `job_status`, `list_workspaces`, `continue_answer` (finish an answer cut off at the output
limit), `explain_answer` (how an answer was found; both take the trace id `ask`
prints), `access` (what the key unlocks: whether write tools would work), `list_shares`
and `read_share` (shared answers), `list_traces` (recent questions and their trace ids)
`recheck_answer` (whether an earlier answer still holds) and `find_duplicates`
(documents holding identical bytes) to an
MCP client, all read-only (the read-only key is
enough). Answers keep their citations and list the exact sentences each one rests on, so
the client can quote them with filename, page and section; `ask` and `search_passages`
take `tags`, `ask` takes the conversation so far as `history` for a follow-up, and
`read_document` reads around a cited chunk (`around_chunk_id`). Started with
`--allow-writes` (or `DOCRAG_MCP_ALLOW_WRITES=1`) and the full key, it also offers
`add_url`, `add_sitemap` (the pages of a sitemap or feed; `DOCRAG_MCP_URL_HOSTS` limits the hosts
these two may fetch), `refresh_document` (fetch a
URL document again), `add_note`, `add_file` (a local file of a type the server indexes; only from the folder `DOCRAG_MCP_FILE_ROOT` names, none while it is unset; no hidden file or file in a hidden folder such as `.env` or `~/.ssh`, no AI client settings file and no file holding `DOCRAG_API_KEY` is sent; nothing under `/proc`, `/sys` or `/dev`, nor anything but a regular file, is ever sent),
`rate_answer` (thumbs up or down, with FEEDBACK_ENABLED), `create_share` (a link to a traced answer), `tag_document`, `reindex` and
`retry_job`, so an agent can add to the corpus and re-tag it, never
delete. Only `--allow-deletes` (or
`DOCRAG_MCP_ALLOW_DELETES=1`) adds `delete_document`: it removes a document and its
stored originals, and an agent can repeat the name it asks for, so give it only to an
agent you would let delete. `DOCRAG_WORKSPACE` in its environment points it at a workspace. For Claude Desktop,
add to its MCP configuration (with `docrag-mcp` installed as above):

```json
{
  "mcpServers": {
    "docrag": {
      "command": "docrag-mcp",
      "env": {"DOCRAG_URL": "http://127.0.0.1:8000", "DOCRAG_API_KEY": "<your key>"}
    }
  }
}
```

or, without installing anything, from a checkout of the repository:

```json
{
  "mcpServers": {
    "docrag": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/retrieval-ai-platform", "--extra", "mcp",
               "python", "-m", "cli.mcp_server"],
      "env": {"DOCRAG_URL": "http://127.0.0.1:8000", "DOCRAG_API_KEY": "<your key>"}
    }
  }
}
```

Over HTTP instead of stdio (an agent in another process, or on another machine behind
HTTPS): `DOCRAG_MCP_TOKEN=$(openssl rand -hex 32) docrag-mcp --http` serves the same tools
at `http://127.0.0.1:8765/mcp` (`--host`, `--port`); every request needs
`Authorization: Bearer <that token>`, and requests naming another Host or Origin are
refused. A non-loopback `--host` needs `--allow-remote` and the names clients use in
`DOCRAG_MCP_ALLOWED_HOSTS`. `add_file` is never offered over HTTP (it reads the server
machine's files), and `--allow-writes`/`--allow-deletes` work as on stdio.

## Multilingual documents

The defaults are English-first: `BAAI/bge-small-en-v1.5` for dense retrieval and English
stemming for BM25 (the jina reranker is multilingual already). For a corpus in other
languages, switch both — a new vector space, so set a new `EMBEDDING_MODEL_TAG` and
re-index (download a backup, delete every document, restore it):

| Setting | Light (~50 languages) | Stronger (~100 languages, 2.2 GB) |
|---|---|---|
| `DENSE_EMBEDDING_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | `intfloat/multilingual-e5-large` |
| `QDRANT_DENSE_VECTOR_SIZE` | `384` | `1024` |
| `DENSE_QUERY_INSTRUCTION` | empty | `query: ` |
| `DENSE_PASSAGE_PREFIX` | empty | `passage: ` |
| `EMBEDDING_MODEL_TAG` | e.g. `fastembed:paraphrase-multilingual-MiniLM-L12-v2` | e.g. `fastembed:multilingual-e5-large` |

Set `SPARSE_LANGUAGE` to the corpus's main language (`german`, `french`, `spanish`,
`italian`, `dutch`, …) for BM25's stemmer. The collection records the dense model, the
sparse language and the passage prefix, and refuses questions and uploads that would mix
them with another setup. The evaluation baselines are English. To measure a multilingual
setup, `eval/corpus_multilingual/` and `eval/datasets/multilingual_eval.jsonl` are a
small Spanish/German/French starting point (with an archived distractor and English
questions about the non-English documents): `python -m eval.harness ingest
eval/corpus_multilingual`, then `python -m eval.harness retrieval
eval/datasets/multilingual_eval.jsonl`. It has no baseline; measure on your own
documents too before relying on it.

## Watched folder

With `WATCH_DIR` set, the API indexes that folder into the default workspace (or into
`WATCH_WORKSPACE`, with workspaces on; created at startup if it doesn't exist): on start and
then every `WATCH_INTERVAL_SECONDS` (30), new files and files modified since their document
was indexed go through the same queue as uploads (a full queue waits for the next pass).
Subfolders are included, dotfiles and unsupported types skipped; documents are stored by
file name, so two files with the same name are one document (the second is skipped and
logged). `WATCH_DELETE_MISSING=true` also deletes the document of a file removed from the
folder — only documents the watcher saw there, never other uploads. A file the server
refuses (a bad name, a conflict) waits until it changes; one whose read or indexing job
fails is tried again after `WATCH_INTERVAL_SECONDS` × 2ⁿ, up to `WATCH_MAX_RETRIES` times
(`WATCH_RETRY_MAX_SECONDS` at most between tries). `GET /watch` reports the last pass
(files, problems, what is retrying or gave up), `POST /watch/scan` (full key) runs one now,
and the corpus panel shows both. A file only touched is not re-embedded. With Compose, mount
the folder read-only and point `WATCH_DIR` at it (see the commented line in
`docker-compose.yml`). More folders, each into its own workspace:
`WATCH_DIRS="/srv/hr=>hr;/srv/legal=>legal"` (the same folder twice, one inside
another, or two folders into one workspace stops startup); `GET /watch` lists each under
`folders`. A folder can have its own patterns after a `|`:
`/srv/legal=>legal|include=*.pdf,*.docx|exclude=drafts/*`. `WATCH_KEEP_PATHS=true`
names each document by its path under the folder (`reports/2024/q1.pdf`), so same-named
files in different subfolders are all indexed (`docrag sync --keep-paths` and the zip
upload's "keep folder names" do the same).

### An S3-compatible bucket

The same, for a bucket (AWS S3, MinIO, Cloudflare R2, SeaweedFS): set `S3_BUCKET`,
`S3_ENDPOINT` (`https://s3.eu-west-1.amazonaws.com`, or `http://minio:9000` with
`S3_ALLOW_HTTP=true` on a trusted network), `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY`
(a key that can list and read the bucket, nothing more), and optionally `S3_PREFIX`,
`S3_WORKSPACE`, `S3_INCLUDE`/`S3_EXCLUDE` (a folder's name leaves out everything in it)
and `S3_DELETE_MISSING`. Objects are named by
their key below the prefix (`reports/q1.pdf`; `S3_KEEP_PATHS=false` for the last part
only), listed every `S3_INTERVAL_SECONDS` (300) and handled as watched files are: read
once unchanged across two listings, re-indexed when they change, retried, and deleted
only when they are gone from a complete listing. `GET /watch` and the corpus panel show
the bucket as `s3://bucket/prefix`. Use `S3_ADDRESSING=virtual` for a service that wants
`https://bucket.endpoint/key`. Hidden objects and `~$` lock files are skipped, and a key
no document can be named after (a leading space; with `S3_KEEP_PATHS`, `a//b.pdf`) is
listed in `GET /watch`'s problems and left alone. `docrag doctor` lists the bucket once
and says what is wrong when it can't (a wrong secret, region or bucket name).

## Troubleshooting

- **"The generation provider sent nothing for N s" / "did not finish within LLM_REQUEST_TIMEOUT_SECONDS".** A local model reading a long prompt on modest hardware. Raise `LLM_REQUEST_TIMEOUT_SECONDS` or lower `LLM_PREFILL_TOKENS_PER_SECOND` (the error names both); `PROMPT_TOKEN_BUDGET` makes the prompt smaller instead.
- **Follow-ups or reworded questions get "not enough information" (a "weak match").** Retrieval found no close passage. A faster, non-default `RERANKER_MODEL` is the usual cause: on the handbook eval sets `Xenova/ms-marco-MiniLM-L-6-v2` left 3-4 of 10 follow-ups unanswered where the default jina reranker (with `RERANK_CANDIDATES=50`) answered all 10, with no unanswerable question answered by either. `GET /traces/{id}` shows the scores.
- **"Cannot reach Ollama" / answers fail, uploads work.** Generation needs Ollama running on the host (`ollama serve`) with the model pulled (`ollama pull llama3.1:8b`); `OLLAMA_BASE_URL` points the container at `host.docker.internal`. `/health/ready` says which dependency is down. Upload, indexing and passage search never need the LLM.
- **409 "Questions and uploads are refused until the index matches the configuration".** The collection was indexed with a different embedding model or tag, and questions are refused rather than compared across vector spaces. Restore the previous embedding settings, or rebuild: download a backup (⌘K → Download a backup), delete every document, then restore the backup; it re-indexes from the stored originals.
- **The API restarts, exit code 137.** Out of memory: give Docker at least 4 GB, and keep `RERANKER_BATCH_SIZE` at or below `RERANK_CANDIDATES` (see the note under Run it).
- **"API unreachable" in the UI.** The page retries on its own and has a Retry now button; check `docker compose ps` and the API logs. A blank page after an upgrade is a stale tab: reload it.
- **The UI is blank or blocked when served from another origin.** The bundled Content-Security-Policy allows requests to the page's own origin only. A frontend hosted elsewhere (`VITE_API_BASE_URL`) needs its own policy and `CORS_ALLOW_ORIGINS` on the API.
- **The API won't start: "… needs a writable directory".** A store turned on in `.env` (`RAW_DOCUMENT_DIR`, `JOB_STORE_BACKEND=sqlite`, `FEEDBACK_ENABLED`) points outside the `/app/data` volume, where the container can't write. Keep their paths under `./data/` (the defaults).
- **Uploads fail with 413 behind nginx, or answers stop after a minute.** The proxy's limits, not DocRAG's: see [Behind a reverse proxy](#behind-a-reverse-proxy).
- **`docker compose pull` of a release is denied.** A package pushed to GHCR for the first time can be private; make it public in its package settings, or log in to GHCR.

## Evaluation (optional)

`eval/ragas_runner.py` scores a set of question/answer/context examples with
[RAGAS](https://github.com/explodinggradients/ragas) metrics (faithfulness, answer
relevancy, context precision, context recall by default). It's independent of the
running API — you supply the question, the answer DocRAG produced, and the context
chunks it was grounded in, as a dataset file. A sample dataset ships at
`eval/datasets/sample_eval.jsonl` (questions about DocRAG's own architecture) so the
command below is runnable out of the box.

Install the optional extra first:

```bash
uv sync --extra eval
```

Dataset format — a JSON list, a JSON object with an `examples` key, or JSONL (one
object per line), each example shaped like:

```json
{
  "question": "What is the refund window?",
  "answer": "Refunds must be requested within 30 days of purchase.",
  "contexts": ["Refund requests must be submitted within 30 days of purchase..."]
}
```

Run it:

```bash
uv run python -m eval.ragas_runner eval/datasets/sample_eval.jsonl --output results.json
```

RAGAS metrics are themselves LLM-judged. By default RAGAS uses OpenAI and needs
`OPENAI_API_KEY`; to keep scoring local, pass a LiteLLM model and local embeddings:
`--llm ollama_chat/qwen2.5 --embeddings fastembed`. A run in which every judge call
failed exits 1 instead of reporting all-NaN scores as a result.

`--metrics` accepts a comma-separated list to override the default four metrics.
`--validate-only` loads and shape-checks a dataset without running RAGAS (no LLM
calls, no `ragas`/`datasets` import) — this is what CI runs on every push to keep
the shipped sample dataset honest.

### Live retrieval harness

`eval/harness.py` drives the real pipeline against a labeled dataset. Unlike the
RAGAS runner it needs a running Qdrant with an ingested corpus (and, for `answer`
mode, an LLM). A labeled dataset row adds relevance labels to the RAGAS shape:

```json
{"question": "How does retrieval work?", "reference": "...", "relevant_filenames": ["hybrid.md"], "relevant_passages": ["fused with Reciprocal Rank Fusion"]}
```

`relevant_passages` is text the right chunk contains (whitespace- and case-insensitive),
resolved to chunk ids against the indexed corpus when the run starts — so chunk-level
labels survive chunking changes that would change every chunk id. A passage that is in
no chunk fails the run. (`relevant_chunk_ids` still works for fixed ids.)

`eval/corpus/` holds the documents the sample dataset is labeled against. Ingest them
into an empty collection, then score retrieval (hit@k, recall@k, MRR, nDCG@k — no LLM unless
query expansion is on) exactly as the API retrieves (`RagPipeline.retrieve`: rerank,
diversity filter, neighbour expansion), optionally gating against the committed baseline:

```bash
export QDRANT_COLLECTION=docrag_eval LITELLM_MODE=PRODUCTION   # see the note below
uv run python -m eval.harness ingest eval/corpus
uv run python -m eval.harness retrieval eval/datasets/retrieval_eval.sample.jsonl \
  --baseline eval/baselines/sample_reranked.json --max-regression 0.05   # gate
uv run python -m eval.harness retrieval eval/datasets/retrieval_eval.sample.jsonl \
  --arm sparse                                   # score one stage: fused, dense, sparse
```

A baseline records what it was measured with (arm, models, chunker version); the gate
refuses a baseline with other cutoffs, another question count or another arm instead of
passing on no evidence, and notes any setting that changed. A second, harder set lives in
`eval/corpus_handbook/` (15 policy documents sharing boilerplate, five of them
distractors — including an archived policy and a contractor handbook with conflicting
numbers) with `eval/datasets/handbook_eval.jsonl` (19 questions, passage-labeled) and
`eval/baselines/handbook_reranked.json`. It is scored with small chunks so each section
is its own chunk, which is also what CI runs:

```bash
export QDRANT_COLLECTION=eval_handbook LITELLM_MODE=PRODUCTION \
  CHUNK_SIZE_TOKENS=48 CHUNK_OVERLAP_TOKENS=8 MIN_SECTION_WORDS=0
uv run python -m eval.harness ingest eval/corpus_handbook
uv run python -m eval.harness retrieval eval/datasets/handbook_eval.jsonl \
  --baseline eval/baselines/handbook_reranked.json
```

Measured with the default models on macOS arm64, chunk hit@1 is 0.95 after rerank
against 0.74 for the fused list, 0.68 dense-only and 0.79 sparse-only. The committed
baseline is from linux/amd64 (CI), where the int8 reranker orders one borderline question
differently (0.89); CI allows a drop of 0.06, i.e. one question. The small sample set still scores 1.0,
so it only catches breakage. `LITELLM_MODE=PRODUCTION` stops LiteLLM loading the repo's
`.env` on import (and `LITELLM_LOCAL_MODEL_COST_MAP=True`, set in the Docker image and the tests, stops it fetching its model price list from GitHub); run from a directory without a `.env` (or unset what it sets) so the
run uses exactly the settings you exported.

`answer` mode answers each question the way the API does (`RagPipeline.answer`: a
follow-up's `history` is condensed, retrieval, prompt fitting, generation, citations and
status) and writes rows the RAGAS runner consumes. Each row is saved as it finishes —
at a minute per answer on a local model a run is long — so `--resume` picks an
interrupted run up, and `--limit N` answers only the first N:

```bash
uv run python -m eval.harness answer eval/datasets/retrieval_eval.sample.jsonl --output answers.json
uv run python -m eval.ragas_runner answers.json
make eval-answer EVAL_DATASET=eval/datasets/followup_eval.jsonl EVAL_ARGS=--resume
make eval-retrieval      # handbook corpus vs its baseline, as CI runs it
make eval-retrieval-prod # default chunk size, ~675 passages with distractors, 3 sets; then multi-hop, multilingual
make eval-ragas LLM=ollama_chat/qwen2.5
```

The Makefile targets index the handbook corpus into its own `eval_handbook` collection
with the settings its baseline was measured with (`EVAL_QDRANT_URL`, default
`http://127.0.0.1:6333`). `eval-retrieval-prod` measures what users get instead: the
default chunk size, with the handbook, the makerspace corpus and long distractor documents
(the project's own docs at a pinned commit, `eval/distractors.py`) in one `eval_prod`
collection, rebuilt each run. Its `hard_eval.jsonl` set (colloquial wording, archived
versions, questions about the past) is where retrieval changes show; the 48-token sets
are saturated. A row's `answer_contains` (any of a few ways of stating the fact:
`["sixty euros", "60 euros"]`) scores `fact_hit_rate` without a judge model.

`answer` mode also prints how the answers went: `cited_relevant_rate` (an answer cited a
labeled document), `answered_rate`, `uncited_rate`, `fact_hit_rate`, `error_rate` (a
question the pipeline failed on is kept as an error row, not the end of the run) and, for rows marked
`expect_no_context`, `refused_unanswerable_rate` (the answer said the documents don't
cover it). A row can carry a `history` (the earlier turns, as the UI sends them); it is
scored on the follow-up as the API rewrites it. `eval/datasets/followup_eval.jsonl` and
`unanswerable_eval.jsonl` are such sets for the handbook corpus.

With `FEEDBACK_ENABLED`, the answer ratings people give can seed a dataset of your own
questions. `from-feedback` reads the feedback store (or a backup zip) and writes each
thumbs-up answer's question labeled with the documents it cited; thumbs-down questions go
to a review file, to label by hand, since a bad rating says the answer was wrong but not
which documents were right. Only the latest rating of a question counts, and ratings of a
single citation are skipped. The output is validated like `validate` before it is kept:

```bash
uv run python -m eval.harness from-feedback --store data/feedback.db \
  --output eval/datasets/from_feedback.jsonl --review review.jsonl
# or from a backup: --export docrag-backup.zip
```

A comparison has more than one fact to state: `answer_contains_all` lists one group per
side (`[["sixty euros", "60 euros"], ["forty-five euros", "45 euros"]]`), and the answer
must state one of each. `eval/datasets/compare_eval.jsonl` is such a set.

Two runs of the same command compare question by question — every question that got
better or worse, with what moved — and a run becomes one HTML page (with RAGAS scores
and a diff against a base run when given):

```bash
uv run python -m eval.harness diff before.json after.json [--fail-on-regression]
uv run python -m eval.harness report answers.json --ragas ragas.json --diff before.json \
  --output report.html
make eval-diff BEFORE=old-answers.json AFTER=eval-answers.json
make eval-report         # eval-answers.json (+ eval-ragas.json) as eval-report.html
```

Retrieval runs also record each question's latency and p50/p95 (shown by `diff` and
`report`, never judged: it depends on the machine). `make eval-mixed` runs the handbook
questions over `eval/corpus_mixed`, the handbook with six documents rendered as PDF,
DOCX, HTML, ODT, PPTX and XLSX (`uv run python -m eval.make_mixed_corpus` regenerates
it; `--check` says whether the committed copy still reads as a fresh build), against its
own baseline: what a parser loses shows up next to the Markdown run, and a run over
several formats breaks its scores down by format (`by_format`, in `report` and `diff`).
CI runs it too. A corpus can say when its documents were uploaded with a
`.uploaded_at.json` (`{"policy.md": "2021-03-01"}`): `eval/corpus_recency` and
`recency_eval.jsonl` (superseded policy versions) and `recency_history_eval.jsonl`
(questions about the older versions) measure `RECENCY_BOOST_WEIGHT`.

Structured extraction has a set of its own: `make eval-extraction` uploads three invented
documents longer than one prompt (`eval/corpus_extraction`) to a running server
(`EXTRACTION_SERVER`, started with `EXTRACTION_ENABLED=true`), asks for
each one's twenty fields in lists of 1, 5, 10 and 20
(`eval/datasets/extraction_fields.jsonl`), and reports how many values are
right, cited from the passage that states them, missed, or invented.

`harness sweep DATASET --grid rerank_min_score=0.1,0.15,0.2 rerank_fallback_count=0,3` ranks
each question once and replays passage selection under every combination, printing hit@k
and the no-context rate per row and the `.env` lines of the best (`--rank-by`). `harness
generate --corpus DIR --count N` drafts labeled rows (one question per sampled passage,
asked of the configured LLM) and `harness from-queries` drafts rows from the query log
(only documents an answer cited become a label; an answer citing none goes to the review
file); review both before using them. `harness diff` gives a paired bootstrap interval per
metric, so a small move can be read as noise. Dataset rows may carry `filenames`/`tags`
to scope a question, and answer runs report `cited_chunk_precision` and
`unsupported_claims_mean`. `GET /traces/score-report?labels=feedback` builds the score
report from 👍/👎 ratings instead of the model's own refusals.

The metric math and the harness logic (ranking per arm, passage resolution, the
baseline checks) are unit-tested with fakes; the handbook eval runs for real in CI.

> **Upgrading?** The token-aware chunker changes chunk contents versus older word-based
> chunking. The vector space is unchanged, so old and new chunks stay mutually
> queryable and no re-ingest is *required* — but re-uploading documents is recommended
> so a corpus is chunked consistently. Re-uploading replaces a document's chunks
> automatically.

### Recorded answer evals (no LLM)

`harness answer --record replies.jsonl` keeps every model reply of a run, keyed by the
exact messages sent; `--replay replies.jsonl` answers each call from that file instead, so
everything around the model — the follow-up rewrite, prompt fitting, citation retry and
backfill, answer status and spans — runs for real with no LLM. CI replays the handbook,
follow-up, compare and unanswerable sets this way against `eval/baselines/answers_*.json`
(`--baseline`, `--max-regression`). A call whose passages merely moved (int8 reranker
scores differ slightly between CPUs) gets the reply recorded for the same question and
instructions; a changed question, rewrite or prompt is a miss, and that question an
error row: after an intended change, `make eval-record` (with
Ollama and qwen2.5, as recorded) records them again and rewrites the baselines; `make
eval-replay` runs them as CI does. Datasets can also say what an answer must not state
(`answer_excludes`), chain questions into a conversation (`chain`), or ask for a summary
(`task`). `harness calibrate DATASET…` reports the rerank bar that best separates
answerable questions from `expect_no_context` ones; `harness models RUN…` tables several
answer runs (facts, uncited, seconds, cost) — e.g. one per `--provider/--model`.

## Behind a reverse proxy

DocRAG speaks plain HTTP; for anything beyond your own machine put it behind a proxy that
terminates TLS (the API key travels in a header). What the proxy has to allow:

- **Upload size**: `MAX_UPLOAD_BYTES` (50 MB) per document and `MAX_IMPORT_BYTES` (256 MB)
  for a backup restore. nginx's default `client_max_body_size` is 1 MB, which turns
  every larger upload into a 413.
- **Streaming**: answers stream as Server-Sent Events, with a `: ping` every 15 s while
  the server works. The proxy must not buffer the response (the API sends
  `X-Accel-Buffering: no` for nginx) and must allow a read timeout above 15 s.
- **The real client address**: set `FORWARDED_ALLOW_IPS` in `.env` to the proxy's address
  as the API container sees it (uvicorn reads it). Without it every request appears to
  come from the proxy: all users share one `RATE_LIMIT_PER_MINUTE` bucket and logs show
  the proxy.
- **A sub-path** (`https://host/docrag/`): strip the prefix in the proxy, or run uvicorn
  with `--root-path /docrag` (the API's checks apply to the path without it).
- **The host name.** The API refuses host names it doesn't know (DNS rebinding):
  set `ALLOWED_HOSTS=["docs.example.com"]` to the name the proxy is reached by (the
  examples below pass it on as `Host`).

nginx:

```nginx
server {
    listen 443 ssl;
    server_name docs.example.com;
    # ssl_certificate / ssl_certificate_key ...
    client_max_body_size 300m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_read_timeout 300s;
    }
}
```

Caddy (TLS certificates are automatic; streaming and large bodies work by default):

```caddy
docs.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

### Signing in through the proxy

Behind a proxy that signs people in (oauth2-proxy, Authelia, Authentik, Pomerium), DocRAG
can take the user it vouches for instead of an API key: set `TRUSTED_HEADER_USER` to the
header carrying the name (`Remote-User`, `X-Forwarded-User`, ...) and have the proxy also
send `X-DocRAG-Proxy-Secret` with `TRUSTED_HEADER_SECRET` (32+ characters, e.g.
`openssl rand -hex 32`) on every request, and strip both headers from what clients send.
Signed-in users get `TRUSTED_HEADER_LEVEL` (`read`, or `full`) to every workspace, and
audit rows name them as `user:<name>`. Without the secret the header is ignored: it is
the secret, not the header, that proves the request came through the proxy. It needs a
key to be configured (`API_KEY` or `API_KEYS_FILE`, still usable alongside) and
`CROSS_SITE_GUARD` on.

## Backup and upgrade

The simplest backup is the app's own: `GET /export` (or "Download a backup" in the ⌘K
palette) and, to restore, `POST /import` with that zip ("Restore documents from a
backup"). It re-indexes from the stored originals, so it needs `RAW_DOCUMENT_DIR` on
when the backup was made. A restore skips
documents already indexed, and one deferred because the indexing queue was full is
finished by importing the same file again. For a byte-level backup, everything DocRAG
knows lives in two places:

- **Qdrant** (the `qdrant_storage` volume): the chunks, vectors and tags. Take a snapshot
  with `curl -X POST http://127.0.0.1:6333/collections/docrag_documents/snapshots` (add
  `-H "api-key: $QDRANT_API_KEY"` when set); it is written under `/qdrant/snapshots` in
  the container — copy it out with `docker compose cp qdrant:/qdrant/snapshots ./backup`.
  Restore by uploading it to `/collections/docrag_documents/snapshots/upload`.
- **`/app/data`** (the `docrag_data` volume): the sqlite job store, the feedback
  database, and stored originals (`RAW_DOCUMENT_DIR`). Back it up with the volume, e.g.
  `docker run --rm -v <project>_docrag_data:/data -v "$PWD":/backup busybox tar czf
  /backup/docrag-data.tgz -C /data .`.

**After losing the index** (a wiped `qdrant_storage` volume, a collection deleted by
hand) with originals kept: Settings → Administration → Rebuild, `docrag rebuild` or `POST
/admin/rebuild` indexes every stored original again, with its tags, upload time and
source (kept beside it in `RAW_DOCUMENT_DIR/.meta/`). The consistency check refuses to
delete "orphaned" originals while most of them have no document — that is a lost index,
and they are the only copies.

**Moving to another machine:** `docrag migrate pack server.zip` (or Administration →
Move this server) writes one file with every workspace's originals, history, tags,
sources, settings and ratings, plus a Qdrant snapshot of each index; `docrag migrate
unpack server.zip` on the new server puts it back. With the same embedding settings and
empty workspaces the snapshots are used as they are — nothing is embedded again;
otherwise documents are indexed from their originals. The upload is spooled to disk
twice (by the web server, in `TMPDIR`, then into `IMPORT_SPOOL_DIR`). Compose puts both
on the `docrag_data` volume (`/app/data/tmp`, `/app/data/imports`), so a bundle is
bounded by that disk, not by memory; an upload bigger than the room left is refused with
a 507 before it is read. `API_TMPDIR=/tmp` in `.env` keeps uploads on the memory-backed
`/tmp` instead (then raise `API_TMP_SIZE` and `API_MEM_LIMIT` together for a big one).

**A lost index:** at startup, and every 15 minutes after, a workspace whose index holds
no document while its originals are kept (a wiped Qdrant volume) is logged and reported
once (`NOTIFY_URL`, event `index_lost`); `AUTO_REBUILD_LOST_INDEX=true` also rebuilds it
from them. Scheduled backups include originals with no indexed document, a backup
holding far fewer documents than the one before is reported as failed, and the newest
backup that held documents is never pruned. `BACKUP_COPY_COMMAND` runs on each new
backup (its path as the last argument) to copy it off the disk, and a failed copy is
tried again on later passes. The Docker image has no `curl` or `rclone`: mount a script
(or use `cp` to a mounted folder) for the copy.

**Rehearsing a restore:** `docrag backup drill NAME` reads, parses and chunks a sample of
a stored backup's originals (`--sample 0`: all) without indexing anything — proof the
backup still makes documents with this server. Each scheduled backup gets a small drill
of its own right after it is written (`BACKUP_DRILL_SAMPLE`, 3 originals; a failure fails
the backup and notifies). `docrag backup restore NAME --only FILE` restores just the
documents named; `--dry-run` lists what a restore would bring back and changes nothing,
and `--background` restores on the server's import thread and follows it.

**Moving a large server:** `docrag migrate pack server.zip --background` has the server
write the bundle in the background and downloads it when done (for a pack that outlasts
a proxy's request timeout), resuming a cut download and checking it against the
server's SHA-256, then removing the server's copy (`DELETE /admin/migrate/export/{id}`;
until then it stays, for a day at most). `docrag migrate verify server.zip` reads a bundle through
(every backup's checksums, each snapshot) before you carry it anywhere.

**Checking a text against the documents:** `docrag verify draft.txt` (or `POST
/questions/verify`, MCP `verify_text`) looks up each sentence with no LLM and says
which passage supports it, which states other numbers, and which nothing supports.
Every answer gets the same check against the passages it cites (`ANSWER_SELF_CHECK`):
the UI lists the sentences they don't back. A saved answer can be checked again later
(**Recheck** in Saved answers, `POST /questions/recheck`): which of its passages changed
or went, and whether each sentence still holds. When a document a saved answer cites is uploaded
again or deleted, the UI rechecks those answers itself and says how many no longer hold.

**Questions about several things at once** ("summarize the leave, expense and IT
policies"): with `QUERY_DECOMPOSITION_ENABLED=true` one LLM call splits such a question
into parts, each searched on its own, so no topic is left out because the others
outscored it. It costs one more model call (about 5 s on a local model) for questions
that look compound; others are untouched.

**Questions that need two documents** ("who leads the team that runs Project
Kestrel?", where one document names the team and another its lead): with
`MULTI_HOP_RETRIEVAL=entities` the words the best passage adds to the question ("new
data warehouse, run by the data platform team") are searched for too, and those passages
join the question's before the answer; `model` has one short model call write that
search instead. Off by default. Measured (pass 44): it
finds more of the linked passages (chunk recall@6 0.644 → 0.678 on the multi-hop set)
for about a second more per question, but no more facts stated; chains of three
documents or more stay out of reach (following them with a second and third search was
tried in pass 45: no more facts, so it isn't offered).

**A checklist of questions:** `docrag ask --questions checklist.txt --file contract.pdf`
answers each line in turn (`POST /questions/batch`). With `--background` the server
answers them on its own thread (`POST /questions/batch/jobs`), each question waiting for
a free slot; a dropped connection loses nothing — `docrag ask --batch ID` reads the
answers again. With two or more question slots, batches never take the last one; with
`MAX_CONCURRENT_QUESTIONS=1` a batch uses it, so asking meanwhile gets a "busy" reply;
the batch then holds back for a few seconds after its current question, so the retry
the reply asks for gets in. Two batches may run per workspace, and a cancelled one
finishes the question it is on.

**Duplicates:** `docrag dedupe` lists documents holding the same bytes under different
names; `--delete` keeps one of each (the one with the most tags, or a source URL), and
`--merge` gives it every copy's tags first.

**Calibrating the relevance bar per workspace:** `docrag traces report` suggests a
`RERANK_MIN_SCORE` from the workspace's own traced questions; `--apply` makes it that
workspace's setting (`POST /admin/calibrate`).

**Hidden Office content** (hidden XLSX sheets, rows and columns, DOCX hidden text, hidden
PPTX slides, and their OpenDocument counterparts) is left out of the index, and the parse
says how much; `INDEX_HIDDEN_CONTENT=true` keeps it. A document indexed before this keeps
its hidden text until it is re-indexed (`docrag reindex NAME`).

**Background imports that survive a restart:** with `IMPORT_SPOOL_DIR` set (e.g.
`./data/imports`), a zip or backup imported in the background keeps its file there, and
one a restart or crash cut off runs again at the next start. `MIN_FREE_BYTES` refuses
uploads, imports and backups (507) before they fill the disk.

**Being told when unattended work fails:** `NOTIFY_URL` (a Slack-compatible webhook, or
an ntfy topic with `NOTIFY_FORMAT=text`) gets a message for a failed backup, a file the
watcher gave up on, a scheduled re-index that failed, a URL that keeps failing to refresh,
and a settings warning at startup. `docrag notify-test` sends one now.

**After changing the embedding model** (`DENSE_EMBEDDING_MODEL`/`EMBEDDING_MODEL_TAG`, or the
sparse model) the existing index no longer matches: questions, search and uploads answer
409 with the way out, while listing, exporting, tagging and deleting documents keep
working and `/health/ready` reports `index_compatible: false`. Export a backup, delete
every document, then restore it — the emptied collection is rebuilt for the new model on
the first restore or upload. Without stored originals, delete everything and upload the
files again.

To upgrade: back up both, then pull the new source and `docker compose up -d --build`
— or, running a published image, set `DOCRAG_VERSION` to the new release and
`docker compose pull && docker compose up -d`. Bump `QDRANT_IMAGE`
on its own, after a snapshot — Qdrant reads older storage but not newer. Check
`CHANGELOG.md` for releases that need a re-index (with originals kept, the corpus panel
offers ↻ on documents chunked by an older chunker). The IDF modifier is applied to an
existing collection automatically, with no re-ingest.

## Current Files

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
- `api/tracing.py`: in-memory per-query debug trace store.
- `api/jobs.py`: background job tracking for document ingestion — in-memory by default, or sqlite-backed (surviving a restart) when `JOB_STORE_BACKEND=sqlite`.
- `api/provider_health.py`: reachability probes for Qdrant and Ollama, used by `/health/ready` and `/config`.
- `api/metrics.py`: Prometheus counters/histograms for question and ingest latency (`GET /metrics`).
- `api/main.py`: the FastAPI app (lifespan, warmup, middleware); the routes live in `api/routes/` (`ops`, `documents` — split into `documents_read`, `documents_write`, `documents_jobs` and `backup` — `feedback`, `traces`, `questions`, `search`, `workspaces`, `watch`), with `api/ingest_jobs.py` (background ingest jobs and cancellation), `api/document_ops.py` (re-index, refresh, delete, retry rules), `api/document_names.py` (stored names and near-duplicates), `api/background.py` (the loop the watcher, re-indexer, URL refresher and scheduled backup share), `api/relevance.py` (the score report and trace comparison), `api/scheduled_backup.py`, `api/sse.py` (stream keepalive and question-slot hand-off), `api/error_handlers.py` / `api/errors.py` (status codes and client-safe messages), `api/export.py` / `api/restore.py` (backup and restore).
- `frontend/`: React + Vite + TypeScript browser UI, built and served by the API in production.
- `eval/harness.py`, `eval/metrics.py`: live retrieval/answer harness and its metric math.
- `eval/ragas_runner.py`, `eval/datasets/`, `eval/corpus*/`, `eval/baselines/`: optional RAGAS runner, the datasets (sample, handbook, multilingual, unanswerable questions scored on keeping nothing, and follow-ups scored after rewriting), the fixture corpora they are labeled against, and the committed baselines (sample and handbook).
- `eval/feedback_dataset.py`: turns recorded answer ratings into a labeled dataset (`harness from-feedback`).
- `CHANGELOG.md`: what changed per release, and whether it needs a re-index.
- `SECURITY.md`: how to report a vulnerability, and what DocRAG does and leaves to you.
- `Makefile`: `make check` (the backend and frontend gates CI runs), `make golden`, `make e2e`.
- `docs/`: design notes; `docs/history/` keeps the earlier audit and task plan for reference.

## License

MIT.
