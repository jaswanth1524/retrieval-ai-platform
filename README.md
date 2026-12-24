# DocRAG

DocRAG is a self-hosted, open-source document Q&A system. Run it with one command, upload documents in a browser, and ask questions answered only from those documents, with citations back to the page. Uploading, indexing and search always run on your machine; answers come from a local model unless you choose a hosted one.

## Features

- **Cited answers**: each answer uses only your documents and links to the file, page and exact sentence. When the documents don't cover a question, it says so.
- **Hybrid search**: meaning-based and keyword search together, then a reranker. Search works even with no LLM running.
- **Many formats**: PDF (OCR optional), Word, Excel, PowerPoint, OpenDocument, HTML, Markdown, CSV, EPUB, email, subtitles, code and more.
- **Summaries**: one document in full, two compared, or a brief across several.
- **Documents in**: upload, zip, URL or sitemap, a watched folder, or an S3-compatible bucket.
- **Extraction**: name the fields you want and get a cited table with one row per document.
- **Chat**: follow-up questions, several conversations, saved and shared answers, light and dark themes.
- **Workspaces, keys and tags**: separate collections, named keys with limits, questions limited to chosen documents.
- **Checks**: every answer is compared with the passages it cites, and wrong numbers are flagged.
- **Operations**: scheduled backups with restore drills, moving a server, metrics, traces, an audit log and notifications.
- **Clients**: the web UI, a command line, an MCP server for AI clients, a REST API, and (opt-in) an [OpenAI-compatible endpoint](docs/cli.md#chat-clients-that-speak-the-openai-format) for chat apps.
- **Your choice of model**: local Ollama by default; any OpenAI-compatible server, OpenAI or Anthropic if you turn it on.

Several of these are off until you enable them. [docs/features.md](docs/features.md) describes each one with its settings.

## Quick start

You need Docker Compose v2.24 or newer, at least **4 GB** of memory for Docker, and [Ollama](https://ollama.com) with a model:

```bash
ollama pull llama3.1:8b
docker compose up
```

Open <http://127.0.0.1:8000>, upload a document and ask a question. The first start builds the image and downloads about 0.5 GB of search models.

**To change a setting**, copy `.env.example` to `.env` and edit it. `.env` is ignored by git, so keys belong there.

**For a lasting setup**, install the [command line](#command-line) and run `docrag init`. It writes a `.env` with a generated `API_KEY`, stored originals, jobs that survive a restart, daily backups and the audit log.

**Ollama on Linux** listens on `127.0.0.1` only, which the container can't reach. Do one of these:

- Run Ollama inside Compose: set `OLLAMA_BASE_URL=http://ollama:11434` and start with `docker compose --profile ollama up`.
- Let it listen on the Docker bridge: `sudo systemctl edit ollama`, add `Environment="OLLAMA_HOST=0.0.0.0"` under `[Service]`, and restart it. Keep port 11434 closed to the outside.

**To open DocRAG to other devices**, set `API_BIND=0.0.0.0` **and** `API_KEY`. Without a key, anyone who can reach the port can upload, delete and download everything. For anything beyond your own network, put it [behind a proxy with TLS](docs/operations.md#behind-a-reverse-proxy).

**For scanned PDFs**, build the image with OCR: `UV_EXTRAS=ocr docker compose up --build`.

**Published images** (once a release is tagged): `DOCRAG_VERSION=<version> DOCRAG_PULL_POLICY=always docker compose up`.

## How it works

1. A follow-up question is rewritten so it stands on its own.
2. The question is searched two ways: by meaning (dense vectors) and by keywords (BM25).
3. The two result lists are merged with Reciprocal Rank Fusion (`k=60`).
4. A cross-encoder reranks the best candidates and drops weak ones.
5. Each kept passage gets its neighbouring text for context.
6. The model answers from those passages only, and must cite them.
7. You get the answer, its sources, the timings and a trace of every step.

Embedding, search and reranking run locally with FastEmbed and Qdrant. [docs/architecture.md](docs/architecture.md) has the details, latency measurements and a map of the code.

## Configuration

These are the settings people change first:

| Setting | Default | What it does |
|---|---|---|
| `LLM_PROVIDER` | `ollama` | `ollama`, `openai`, `anthropic` or `openai_compatible` |
| `LLM_MODEL` | `llama3.1:8b` | The Ollama model |
| `OPENAI_API_KEY`, `OPENAI_MODEL` | empty, `gpt-4o-mini` | For `LLM_PROVIDER=openai` |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | empty, `claude-sonnet-5-5` | For `LLM_PROVIDER=anthropic` |
| `OPENAI_COMPATIBLE_BASE_URL`, `OPENAI_COMPATIBLE_MODEL` | empty | For vLLM, llama.cpp, LM Studio and similar |
| `API_KEY`, `API_READ_KEY` | empty | The full key, and one that can only read and ask |
| `RAW_DOCUMENT_DIR` | empty | Keeps uploaded files; needed for backups and re-indexing. In Docker use `./data/originals` |
| `BACKUP_DIR` | empty | Writes a backup of every workspace each day |
| `RERANK_MIN_SCORE` | `0.15` | How well a passage must match to count |
| `ANSWER_LANGUAGE` | empty | `match` answers in the language of the question |
| `WORKSPACES_ENABLED` | `false` | Separate collections on one server |
| `URL_INGEST_ENABLED` | `false` | Lets the server fetch web pages |

With a hosted provider, the question and the passages it uses are sent to that provider. Uploads and indexing never leave your machine.

[docs/settings.md](docs/settings.md) lists every setting. For documents that aren't in English, see [Multilingual documents](docs/documents.md#multilingual-documents).

## Use it from a script

### Command line

```bash
uv tool install ./cli            # or: pipx install ./cli
export DOCRAG_URL=http://127.0.0.1:8000 DOCRAG_API_KEY=...

docrag status                    # is the server ready?
docrag ingest ./handbook         # files, folders or a zip
docrag sync ./handbook --delete  # upload only what changed; remove what is gone
docrag ask "How many days of leave do I get?"
docrag search "leave policy"     # passages, no LLM
docrag summarize handbook.pdf
docrag documents                 # what is indexed
docrag reindex --stale           # after an upgrade that asks for it
docrag export backup.zip         # and: docrag import backup.zip
docrag doctor                    # risky settings
```

`--json` prints machine-readable output, and the exit code is 1 when something failed. [docs/cli.md](docs/cli.md) has every command, server profiles and exit codes.

### MCP (Claude Desktop and other AI clients)

Install it with `uv tool install './cli[mcp]'` and add this to the client's MCP configuration:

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

It can only read unless you start it with `--allow-writes`. Deleting needs `--allow-deletes` too. See [docs/cli.md](docs/cli.md#the-mcp-server).

### REST API

The API describes itself at `/docs`. Leave out the `X-API-Key` header when no key is set.

```bash
KEY="X-API-Key: $API_KEY"
# Upload: returns a job id, indexing runs in the background.
job=$(curl -fsS -H "$KEY" -F file=@handbook.pdf http://127.0.0.1:8000/documents | jq -r .job_id)
# Poll until the state is "done" or "failed".
curl -fsS -H "$KEY" "http://127.0.0.1:8000/documents/jobs/$job" | jq '{state, error}'
# Ask. /questions/stream sends the answer as Server-Sent Events.
curl -fsS -H "$KEY" -H 'Content-Type: application/json' \
  -d '{"question": "How many days of leave do I get?"}' \
  http://127.0.0.1:8000/questions | jq '{answer, answer_status, sources: [.sources[] | {filename, page}]}'
# Passages only, no LLM.
curl -fsS -H "$KEY" -H 'Content-Type: application/json' -d '{"query": "leave policy"}' \
  http://127.0.0.1:8000/search | jq '.results[] | {filename, page, rerank_score}'
```

## Backup and upgrade

Backups need `RAW_DOCUMENT_DIR`, because a restore indexes the original files again.

- **Back up now**: `docrag export backup.zip`, or "Download a backup" in the ⌘K menu.
- **Restore**: `docrag import backup.zip`. Documents already indexed are kept as they are.
- **Every day**: set `BACKUP_DIR`. The newest seven are kept, and each one is checked after it is written.
- **Move to another machine**: `docrag migrate pack server.zip`, then `docrag migrate unpack server.zip` there.

To upgrade, make a backup first, then:

```bash
git pull && docker compose up -d --build
```

With a published image, set `DOCRAG_VERSION` and run `docker compose pull && docker compose up -d` instead. Check [CHANGELOG.md](CHANGELOG.md): when a release says documents need re-indexing, run `docrag reindex --stale`. It needs stored originals; without them, upload the files again. Upgrade Qdrant (`QDRANT_IMAGE`) separately, after a snapshot.

[docs/operations.md](docs/operations.md) covers snapshots, restore drills, a lost index and changing the embedding model.

## Troubleshooting

- **"Cannot reach Ollama"; answers fail but uploads work.** Start Ollama (`ollama serve`) and pull the model (`ollama pull llama3.1:8b`). On Linux see [Quick start](#quick-start). `/health/ready` says what is down.
- **"The generation provider sent nothing for N s" or "did not finish within LLM_REQUEST_TIMEOUT_SECONDS".** The local model is slow to read a long prompt. Raise `LLM_REQUEST_TIMEOUT_SECONDS`, lower `LLM_PREFILL_TOKENS_PER_SECOND`, or make the prompt smaller with `PROMPT_TOKEN_BUDGET`.
- **"Not enough information", or a "weak match".** Search found no close passage. A smaller, non-default `RERANKER_MODEL` is the usual cause. `GET /traces/{id}`, or the Trace tab beside an answer, shows the scores.
- **409 "Questions and uploads are refused until the index matches the configuration".** The embedding model or its tag changed. Put the old settings back, or [rebuild the index](docs/operations.md#changing-the-embedding-model).
- **The API restarts with exit code 137.** It ran out of memory. Give Docker at least 4 GB and keep `RERANKER_BATCH_SIZE` at or below `RERANK_CANDIDATES`.
- **"API unreachable" in the UI.** Check `docker compose ps` and the API's logs. A blank page after an upgrade is an old tab: reload it.
- **The API won't start: "… needs a writable directory".** Keep the paths of stores you turn on under `./data/`, the only place the container can write.
- **Uploads fail with 413 behind nginx, or answers stop after a minute.** Those are the proxy's limits: see [Behind a reverse proxy](docs/operations.md#behind-a-reverse-proxy).
- **The UI is blank when served from another origin.** The bundled security policy allows its own origin only. A frontend hosted elsewhere needs its own policy, and `CORS_ALLOW_ORIGINS` on the API.
- **`docker compose pull` is denied.** A package new to GHCR can be private: make it public in its settings, or log in to GHCR.

## Development

```bash
make setup      # install backend and frontend dependencies
make check      # the checks CI runs, except the browser tests
make golden     # regenerate the snapshots and docs/settings.md
uv run uvicorn api.main:app --reload   # the API, against a local Qdrant and Ollama
npm --prefix frontend run dev          # the UI, with calls passed on to :8000
```

When the API runs outside Docker, set `QDRANT_URL` and `OLLAMA_BASE_URL` to `localhost` in `.env`. [docs/development.md](docs/development.md) has every command, the CI jobs and releases.

## Guides

| Page | What it covers |
|---|---|
| [Features](docs/features.md) | Everything DocRAG does, with the settings |
| [Getting documents in](docs/documents.md) | Watched folders, S3 buckets, other languages, hidden Office content |
| [Command line, MCP and REST API](docs/cli.md) | Every command, the MCP tools, more API examples |
| [Running DocRAG](docs/operations.md) | Containers, proxies, sign-in, monitoring, backups, moving a server |
| [Settings](docs/settings.md) | Every setting with its default |
| [Architecture](docs/architecture.md) | The pipeline, latency, where the code is |
| [Evaluation](docs/evaluation.md) | Measuring retrieval and answers |
| [Development](docs/development.md) | Commands, CI, releases |
| [Security](SECURITY.md) | Reporting a problem, and what DocRAG leaves to you |

## License

MIT.
