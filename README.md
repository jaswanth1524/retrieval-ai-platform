# DocRAG

DocRAG is a self-hosted, open-source document Q&A system: upload documents in a browser and ask questions answered only from them, with citations back to the page. Everything runs on your machine unless you choose a hosted model for the answers.

## Features

- **Cited answers** that link to the file, page and sentence, and say so when your documents don't cover a question.
- **Hybrid search**: by meaning and by keyword, then a reranker. It works without an LLM.
- **Many formats**: PDF (OCR optional), Word, Excel, PowerPoint, HTML, Markdown, EPUB, email, code and more.
- **Documents in** by upload, zip, URL, sitemap, watched folder or S3-compatible bucket.
- **Summaries**, comparisons, and fields extracted from many documents into a cited table.
- **Checks**: every answer is compared with the passages it cites, and wrong numbers are flagged.
- **Spreadsheet totals** worked out over every row, also per month or quarter.
- **Scheduled questions**: asked again when documents change, with a notice when the answer does.
- **Workspaces**, each with its own word list ("PTO" means "annual leave"), named API keys, tags, shared answers, and chat history across devices.
- **Operations**: backups with restore drills, metrics, traces, an audit log.
- **Clients**: web UI, command line, MCP server, REST API and an [OpenAI-compatible endpoint](docs/cli.md#chat-clients-that-speak-the-openai-format).

Some are off until you enable them: [docs/features.md](docs/features.md) has each one with its settings.

## Quick start

You need Docker Compose v2.24 or newer, **4 GB** of memory for Docker, and [Ollama](https://ollama.com) with a model:

```bash
ollama pull llama3.1:8b
docker compose up
```

Open <http://127.0.0.1:8000>, upload a document and ask a question. The first start builds the image and downloads about 0.5 GB of search models.

- **To change a setting**, copy `.env.example` to `.env` and edit it. Git ignores `.env`, so keys belong there.
- **For a lasting setup**, install the [command line](#command-line-mcp-and-api) and run `docrag init`: it writes a `.env` with an API key, stored originals and daily backups.
- **To open it to other devices**, set `API_BIND=0.0.0.0` **and** `API_KEY`. Without a key, anyone who reaches the port can upload, delete and download everything. Beyond your own network, put it [behind a proxy with TLS](docs/operations.md#behind-a-reverse-proxy).
- **Linux, scanned PDFs (OCR) and published images**: see [Containers](docs/operations.md#containers).

If something doesn't work, look in [Troubleshooting](docs/troubleshooting.md).

## Settings

| Setting | Default | What it does |
|---|---|---|
| `LLM_PROVIDER`, `LLM_MODEL` | `ollama`, `llama3.1:8b` | Who answers; also `openai`, `anthropic` or `openai_compatible` |
| `OPENAI_API_KEY` | empty | For `LLM_PROVIDER=openai` |
| `API_KEY` | empty | The key every client must send |
| `RAW_DOCUMENT_DIR` | `./data/originals` in Docker, else empty | Keeps uploaded files, for backups and re-indexing. An empty line in `.env` turns it off |
| `BACKUP_DIR` | empty | Writes a backup every day |
| `WORKSPACES_ENABLED` | `false` | Separate collections on one server |

A hosted provider receives the question and the passages used to answer it. Uploads and indexing never leave your machine. [docs/settings.md](docs/settings.md) lists every setting.

## Command line, MCP and API

```bash
uv tool install ./cli            # or: pipx install ./cli
export DOCRAG_URL=http://127.0.0.1:8000 DOCRAG_API_KEY=...

docrag ingest ./handbook         # files, folders or a zip
docrag sync ./handbook --delete  # upload what changed; remove what is gone
docrag ask "How many days of leave do I get?"
docrag search "leave policy"     # passages, no LLM
docrag summarize handbook.pdf
docrag status                    # is the server ready?
```

- **MCP**, for Claude Desktop and other AI clients: install `'./cli[mcp]'` and add `docrag-mcp` to the client. It only reads unless you allow more. [Setup](docs/cli.md#the-mcp-server).
- **REST**: the API describes itself at `/docs`. [Examples](docs/cli.md#the-rest-api).

## Backup and upgrade

Backups need `RAW_DOCUMENT_DIR`, because a restore indexes the original files again.

```bash
docrag export backup.zip                    # back up
docrag import backup.zip                    # restore
git pull && docker compose up -d --build    # upgrade, after a backup
```

When [CHANGELOG.md](CHANGELOG.md) says documents need re-indexing, run `docrag reindex --stale`. [Running DocRAG](docs/operations.md) covers published images, moving a server and a lost index.

## Guides

- [Features](docs/features.md) and [settings](docs/settings.md)
- [Getting documents in](docs/documents.md): watched folders, buckets, other languages
- [Command line, MCP and REST API](docs/cli.md)
- [Running DocRAG](docs/operations.md): containers, proxies, monitoring, backups
- [Troubleshooting](docs/troubleshooting.md)
- [Architecture](docs/architecture.md) and [evaluation](docs/evaluation.md)
- [Security](SECURITY.md)

## Development

`make setup` installs everything and `make check` runs the checks CI does, except the browser tests. [docs/development.md](docs/development.md) has the rest.

## License

MIT.
