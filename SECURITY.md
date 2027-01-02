# Security

DocRAG is self-hosted: you run it, on your machine or network, with your documents.
This page says what it protects, what it leaves to you, and how to report a problem.

## Reporting a vulnerability

Please report it privately through the repository's **Security** tab
(*Report a vulnerability*), not in a public issue. Include the version (`GET /health` reports it, or
`pyproject.toml`), how it is deployed, and the steps that show the problem. Fixes land on
`main` and in the next release; the changelog's **Security** section lists them.

## What DocRAG does

- **Access.** Off by default. With `API_KEY` set, every route that reads or changes the
  corpus, answers questions, or exposes traces, feedback, metrics, exports or the API
  docs needs a matching `X-API-Key` header; only `/health`, `/health/ready` and
  `/config` stay open. `API_READ_KEY` adds a second key that can read and ask but not
  change anything. `API_KEYS_FILE` adds named keys, each limited to some workspaces if
  wanted; the file holds only the keys' SHA-256. Keys are compared in constant time
  (every key, every time). A key is still a shared secret, not a user account: no
  passwords, sessions or sign-in.
- **Uploads are untrusted.** Type and name are checked before the body is read; sizes are
  capped (`MAX_UPLOAD_BYTES`, a pending-bytes budget); zip-based formats (DOCX, EPUB,
  XLSX, PPTX, ODT, ODS, ODP) are refused past an expanded-size limit; XML DTDs in them
  are refused (in any XML encoding); OCR renders a page within a pixel budget; a workbook is capped in cells (`MAX_SPREADSHEET_CELLS`); a document whose text
  grows past 32 times its size (a table header repeated on every row) is refused; a parser
  never extracts an archive's members to disk (an upload, a migration bundle or an import
  is spooled to a temporary file while it is read); an upload's name is reduced to a base name,
  and the folders a watched folder, `docrag sync --keep-paths` or a zip import keep are each
  a valid name (no empty, `.`, `..` or hidden part). A backup restore reads only
  the members it expects, each through a capped read, and skips one it can't read.
- **Request bodies** are size-capped before FastAPI reads them, and client-sent lists
  are capped in both count and item length.
- **Rate limiting** (opt-in, `RATE_LIMIT_PER_MINUTE`): each client gets that many
  changing requests (questions, searches, uploads, feedback, deletes) per minute, and
  every request with a wrong API key counts too, which slows key guessing. At most
  `MAX_CONCURRENT_QUESTIONS` questions run at once either way. `GET /export`, which
  reads every stored original, counts too and runs one at a time. Behind a reverse
  proxy, set `FORWARDED_ALLOW_IPS` (read by uvicorn) to the proxy's address so clients
  aren't all the proxy's address. Requests under a `--root-path` prefix get the same
  checks.
- **The browser UI** is served with a Content-Security-Policy that allows scripts,
  styles, fonts and requests from its own origin only, frames only for the document
  viewer's PDF (a `blob:` URL), and lets no other site frame it (`frame-ancestors
  'self'`, `X-Frame-Options: DENY`). Every response carries
  `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`. Answers never
  load images. A frontend served from a different origin (`VITE_API_BASE_URL`) is not
  covered by this policy; set your own.
- **Prompt injection.** Retrieved document text is placed in the prompt as data: the
  system prompt says so, and text anywhere in a source that imitates a source header
  (`[2] filename=…`) is rewritten as `(ref) filename=…`, without the number — in section
  labels and file names too — so a document can't pass its text off as another
  document's. Text an HTML page hides from its readers (`hidden`, `aria-hidden`, inline
  `display:none`) is not indexed at all. This reduces, but cannot
  remove, the chance that a model follows instructions planted in a document. Treat
  answers about untrusted documents with the same care as the documents.
- **Fetching URLs** (`URL_INGEST_ENABLED`, off by default) is guarded against
  server-side request forgery: every address a host resolves to must be public
  (`ipaddress.is_global`, with NAT64, 6to4 and IPv4-mapped forms unwrapped), the
  connection is pinned to the address that was checked, redirects are followed by hand
  and checked again, a URL carrying credentials is refused, and the download is capped
  in size and time. `URL_INGEST_ALLOW_PRIVATE=true` lifts the address check: only for a
  server whose network holds nothing a URL should reach. A fetched document's URL is
  stored with it (for refresh) and listed to anyone holding the read key without its
  query string (`source_urls`), which may hold a signed token; the full URL stays only in
  the index.
- **Containers.** The compose file runs the API read-only, as a non-root user, with no
  Linux capabilities and `no-new-privileges`, under `tini`; Qdrant runs its unprivileged
  image (uid 1000) unless `QDRANT_IMAGE` names another, and Qdrant and Ollama have task
  limits. Qdrant and the API listen on 127.0.0.1 unless `API_BIND` says otherwise.
  Qdrant's anonymous telemetry is turned off, and so is its CORS: with it on (Qdrant's
  default) any web page could read or drop the collection through the loopback port.

## What is left to you

- **TLS.** DocRAG speaks plain HTTP. Put it behind a reverse proxy that terminates TLS
  before exposing it beyond your machine, especially with `API_KEY` set (the key travels
  in a header).
- **Exposure.** Without `API_KEY`, anyone who can reach the port can read, change and
  delete every document. Keep it on localhost or a trusted network, or set a key.
  Localhost alone used to be reachable from web pages too (a form posting to it, DNS
  rebinding reading it); `CROSS_SITE_GUARD` (on) refuses requests by a host name the
  server isn't known by, changes sent from another site, and another site's reads that
  aren't someone following a link (exports even then). A page on another port of the
  same host or a sibling subdomain ("same-site") can't make an export either, but its
  other reads aren't refused: keep untrusted pages off this host's other ports. A
  change's `Origin` passes as an `ALLOWED_HOSTS` name only on that entry's port. Leave it
  on; behind a reverse proxy, name the proxy's host in `ALLOWED_HOSTS` and the proxy in
  `FORWARDED_ALLOW_IPS` (otherwise every client shares the proxy's address, for the
  rate limits and the wrong-key lockout alike). `ALLOWED_HOSTS=["*"]` turns the
  host check, and with it DNS-rebinding protection, off (the server logs a warning).
- **Qdrant's own key.** Qdrant listens on 127.0.0.1:6333 with no key, so any program
  on the machine can read or drop the index. To require one, set `QDRANT_API_KEY` in
  `.env` and uncomment `QDRANT__SERVICE__API_KEY: ${QDRANT_API_KEY}` in
  `docker-compose.yml`; the API then sends it.
- **Hosted LLMs.** With `LLM_PROVIDER=openai`, `anthropic` or `openai_compatible`, the
  question, the conversation history sent with it and the retrieved passages go to that
  provider (a summary sends the documents' text). Ingestion and embeddings stay local
  either way.
- **Workspaces and keys.** `API_KEY` and `API_READ_KEY` can use every workspace. A
  named key (`API_KEYS_FILE`) can be limited to some; it is refused elsewhere (403,
  before the server says whether the workspace exists) and from routes that span every
  workspace (metrics, the doctor, migration, every workspace's audit log). The same goes
  for a person signed in through the proxy with a `[[user]]` table in that file.
- **Shared answers** (`SHARES_ENABLED`) copy answers and their passage excerpts into
  `SHARE_STORE_PATH`. A link opens only with a key that may use the workspace it came
  from; it is not public. Delete a share (Settings → Shared links) to withdraw it. The
  cited passages are read from the index when shared; the question and answer are
  whatever the sharer sent, so read a share as that person's account, not the server's.
  A share can be deleted by a full key or the key that made it — and everyone using
  `API_READ_KEY` is one key, so any of them can delete another's share. Give people
  named keys where that matters.
- **Retiring a key.** In `API_KEYS_FILE`, give a key `expires` or `disabled = true`,
  or list the old and new hashes while changing it; the file is read again at once. Wrong
  keys are counted (`docrag_auth_failures_total`) and logged at most once a minute.
- **Migration bundles** made with `include_shares` or `include_audit` hold shared
  answers and who did what: protect them as you would the server's data.
- **Traces** hold questions, prompts and answers. A key without full access sees only
  those of its own questions (by key name: the users of `API_READ_KEY` share one).
- **One process.** Run one server process per data directory (`PROCESS_LOCK_PATH`
  refuses a second on the same host; it can't see another machine).
- **Fallback provider** (`LLM_FALLBACK_PROVIDER`): when the provider answers 429 or
  5xx, the question and its passages go to the fallback. Naming a hosted one beside a
  local default means text can leave the machine.
- **The watched folder** (`WATCH_DIR`) indexes whatever appears in it, and with
  `WATCH_DELETE_MISSING` deletes the documents of files removed from it. Only people
  allowed to change the index should be able to write to that folder.
- **The MCP server** (`docrag-mcp`) holds the API key in the MCP client's configuration
  (`DOCRAG_API_KEY`). Without `--allow-writes` its tools only read: give it the
  read-only key (`API_READ_KEY`). With `--allow-writes` it can add files, URLs and
  sitemaps (and with `--allow-deletes`, delete), so a document's text that talks the
  model into a call can change the index. `add_file` sends files from the machine the
  MCP server runs on: only from `DOCRAG_MCP_FILE_ROOT`, the one folder it may read
  (unset, it sends nothing). Never sent, even from there: hidden files and folders, system files, an AI client's settings file
  (`claude_desktop_config.json`, `mcp.json`, JSON in a Claude, Cursor, Windsurf or Zed
  folder) and any plain-text file holding `DOCRAG_API_KEY` (the check reads the file's
  bytes, so a compressed `.docx` or `.pdf`, or a UTF-16 text file, isn't caught, nor are
  other secrets such as `OPENAI_API_KEY`: `DOCRAG_MCP_FILE_ROOT` is the real limit).
  `add_url` and `add_sitemap` make the server fetch a URL the agent chose, and a URL can
  carry data out in its path or query: set `DOCRAG_MCP_URL_HOSTS` (comma-separated hosts,
  subdomains included) when agents read documents you don't trust. With it set, the
  fetch also follows no redirect off the URL's host (`same_host_redirects`), so an open
  redirect on an allowed host can't send it elsewhere.
  Names and ids with `.` or `..` parts are refused before anything is sent (they would
  have reached other routes: `delete_document("../backups/…")`).
- **Paid providers.** A question may switch provider per request, but unless
  `ALLOWED_REQUEST_PROVIDERS` lists it, only to `LLM_PROVIDER` or a self-hosted one: a
  key for OpenAI or Anthropic on the server doesn't let every reader (anyone, without
  `API_KEY`) send passages there.
- **Parsing.** Each document is parsed in a child process with a time limit
  (`PARSE_TIMEOUT_SECONDS`) and, in Docker Compose, an address-space cap
  (`PARSE_MEMORY_LIMIT_MB`, 4096 there: OCR needs 3-4 GB of address space): a hostile file fails alone instead of drawing
  the container's OOM killer.
- **Metrics.** `GET /metrics` takes a full key for every workspace, or `METRICS_KEY`, a
  scrape-only key accepted there and nowhere else: give Prometheus that one. It must
  differ from the shared keys, and it is answered while its address is locked out for
  wrong keys, so make it long (`docrag new-key`).
- **What is kept on disk.** Stored originals (`RAW_DOCUMENT_DIR`, on in Docker) and their earlier
  versions (`RAW_DOCUMENT_VERSIONS`) are the uploaded files as sent; deleting a document
  removes both from the server. Scheduled backups include the earlier versions, and a
  deleted document stays in older backups until `BACKUP_KEEP` rotates them out. The query log
  (`QUERY_LOG_ENABLED`, off by default) keeps the text of every question and summary
  request, with its workspace and outcome, in `QUERY_LOG_PATH` (up to
  `QUERY_LOG_MAX_ROWS`); it is read only with the full key (`GET /query-log`) and never
  goes into a backup. Turn it on only where keeping what people asked is acceptable, and
  protect that file like the documents.
- **Secrets.** `.env` holds keys; keep it out of version control and backups you share.
- **Updates.** Dependencies, base images and actions are pinned and bumped by hand. CI
  audits the runtime dependencies and scans the image on every push and weekly, and
  reviews the dependencies a pull request adds; a release is built only from a commit on
  `main` that passed CI, and both architectures' images must pass the scan first.
- **Rate limits** are off by default, except wrong-key guesses
  (`FAILED_KEY_ATTEMPTS_PER_MINUTE`, 30 per client, an IPv6 client by its /48). A client
  past it gets 429 without its key being checked — the right one too — until its
  allowance refills, so it can't keep guessing; others at the same address wait too.
  Turn on `RATE_LIMIT_PER_MINUTE`
  when the instance is reachable by people you don't fully trust.
