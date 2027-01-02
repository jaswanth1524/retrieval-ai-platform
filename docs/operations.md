# Running DocRAG

Containers, proxies, monitoring, backups and moving a server.

## Containers

Needs Docker Compose v2.24+ (Docker Engine 25+): the file uses an optional `env_file` entry and `start_interval` healthchecks. Once a release is tagged, `DOCRAG_VERSION=<version> DOCRAG_PULL_POLICY=always docker compose up` runs it instead of building (`ghcr.io/jaswanth1524/retrieval-ai-platform:<version>`, linux/amd64 and linux/arm64; `latest` follows the newest release, and `<version>-ocr` / `latest-ocr` are the same image with OCR for scanned PDFs and pictures). A version is required when pulling: the default `local` tag is only ever built, never published. Until a release exists, `docker compose up --build` builds the image from the checkout.

**A durable setup in one step:** `docrag init` (the [CLI](cli.md)) writes a `.env` with
a generated `API_KEY`, originals, word lists and workspace settings kept, the sqlite job store with
interrupted jobs re-queued, daily backups and the audit log; `docrag init
--ollama-in-compose` also points the API at Compose's own Ollama, which `docker compose
--profile ollama up` starts (the `ollama-pull` service fetches `LLM_MODEL` once).

The UI and API are published on `127.0.0.1:8000` only. To open DocRAG from another device, set `API_BIND=0.0.0.0` in `.env`, and set `API_KEY` too: with no key, anyone who can reach the port can upload, delete and download the whole corpus.

The Compose file runs two services: Qdrant, and the API. The API's Docker image builds the `frontend/` React app and serves the built static files itself, so the browser UI and the JSON API share a single origin/port — there is no separate UI container. It loads non-secret defaults from `.env.example`; put the lines you change, and secrets such as `OPENAI_API_KEY`, in a `.env` of your own — values there override `.env.example` and the file is git-ignored. Only those lines: a full copy also freezes today's defaults. The hosts in `.env.example` are the compose-network ones (`QDRANT_URL=http://qdrant:6333`, Ollama at `host.docker.internal`); when running the API on the host with `uv run uvicorn`, set them to `localhost` in your `.env`.

The default `OLLAMA_BASE_URL` targets `host.docker.internal`, which Docker Desktop (macOS/Windows) resolves automatically. On native Linux, Compose maps this via `extra_hosts: host-gateway` — but Ollama there listens on `127.0.0.1` only by default, which the container can't reach ("Cannot reach Ollama"). Either make it listen on the Docker bridge too (`sudo systemctl edit ollama`, add `Environment="OLLAMA_HOST=0.0.0.0"` under `[Service]`, restart it, and let the bridge through any host firewall — keep port 11434 closed to the outside), or run Ollama inside Compose (`docker compose --profile ollama up` with `OLLAMA_BASE_URL=http://ollama:11434`). Ollama itself must be running with the configured model pulled (default `llama3.1:8b`); with the profile, the API starts once `ollama-pull` has fetched it.

The default reranker (`jinaai/jina-reranker-v2-base-multilingual`, int8
export) is ~0.28 GB (the fp32 export, `RERANKER_ONNX_FILE=`, is ~1.1 GB) and downloads
once on first use (or at boot if `WARMUP_MODELS=true`) into the `model_cache` volume,
so container recreates don't download it again.

It is also the memory floor: reranking peaked around **1.4 GB** with the int8 default
and **2.3-2.7 GB** with fp32 (depending on the corpus), so give Docker at least **4 GB**
(Docker Desktop → Settings → Resources). Compose caps the API at `API_MEM_LIMIT`
(default `4g`) and restarts it if it is ever killed.
That peak is reached when the model loads, so a container that boots and answers one
question has already hit its high-water mark. If you raise `RERANKER_BATCH_SIZE` above
`RERANK_CANDIDATES`, the reranker scores every candidate in one forward pass instead
and the peak jumps to ~6.3 GB, which OOM-kills the container (exit 137) — see the
comment on that setting in `.env.example`.

Qdrant's ports are published on `127.0.0.1` only, with its CORS off (web pages can't
call it). Set `QDRANT_API_KEY` (and uncomment `QDRANT__SERVICE__API_KEY` in
`docker-compose.yml`) if any other program on the machine can reach them.

For scanned PDFs, build the image with OCR: `UV_EXTRAS=ocr docker compose up --build`
(or pull `DOCRAG_VERSION=<version>-ocr`). `docrag doctor` warns when `UV_EXTRAS` asks
for OCR and the running image has none. OCR needs about 4 GB of address space in the
parse process: Compose sets `PARSE_MEMORY_LIMIT_MB=4096`; don't lower it with OCR.

The API container runs with a read-only root filesystem, no Linux capabilities and
`no-new-privileges`. It writes only to the model cache volume, a tmpfs `/tmp` and the
`/app/data` volume (`docrag_data`), where `JOB_STORE_BACKEND=sqlite`,
`FEEDBACK_ENABLED` and the like keep their files.

**Kept without being asked for:** Compose stores the uploaded files (in `data/originals`:
re-indexing, backups and a rebuild need them), each workspace's settings and its word
list. They take about as much disk as the files themselves. To keep one off, give it an
empty line in `.env` (`RAW_DOCUMENT_DIR=`), which is also what a full copy of
`.env.example` does: put only the lines you change in `.env`. Documents uploaded before
originals were kept have none; upload them again to have them stored. A store
that is turned on but can't write its directory stops the API at startup with a
message naming the setting.

## Behind a reverse proxy

DocRAG speaks plain HTTP; for anything beyond your own machine put it behind a proxy that
terminates TLS (the API key travels in a header). What the proxy has to allow:

- **Upload size**: `MAX_UPLOAD_BYTES` (50 MB) per document and `MAX_IMPORT_BYTES` (256 MB)
  for a backup restore. nginx's default `client_max_body_size` is 1 MB, which turns
  every larger upload into a 413.
- **Streaming**: answers stream as Server-Sent Events, with a `: ping` every 15 s while
  the server works. The proxy must not buffer the response (the API sends
  `X-Accel-Buffering: no` for nginx) and must allow a read timeout above 15 s.
- **Dropped connections**: when the browser loses the connection in the middle of an
  answer (a phone changing networks, a proxy restarting), the answer goes on for
  `ANSWER_RESUME_SECONDS` (30) and the browser picks it up where it stopped. Meanwhile it
  keeps its place among `MAX_CONCURRENT_QUESTIONS`; 0 turns this off. Stop, closing the
  tab and reloading end it at once. A server restart ends it too, and with several API
  servers behind one proxy the browser has to come back to the same one. Only the key and
  workspace that asked can pick it up. An API client opts in by sending a random
  `X-Stream-Id` with the question (see `/docs`); others, the command line and `/v1`
  included, end their answer by closing the connection, as before.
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
audit rows name them as `user:<name>`.

To give each person their own access, list them in `API_KEYS_FILE` (beside any
`[[key]]` tables; the file is read again when it changes):

```toml
[[user]]
name = "alice@example.com"    # exactly as the proxy sends it
level = "full"                # or "read" (the default)
workspaces = ["*"]            # every workspace, or names: ["default", "legal"]

[[user]]
name = "bob@example.com"
workspaces = ["legal"]

[[user]]
name = "*"                    # everyone else the proxy signs in; leave it out to refuse them
workspaces = ["default"]
```

Once one person is listed, `TRUSTED_HEADER_LEVEL` no longer counts and people who aren't
listed are refused (403). `disabled = true`, `expires` and `rate_per_minute` work as for a
key. While the file can't be read, nobody signed in is let in; `API_KEY` still works.

Without the secret the header is ignored: it is
the secret, not the header, that proves the request came through the proxy. It needs a
key to be configured (`API_KEY` or `API_KEYS_FILE`, still usable alongside) and
`CROSS_SITE_GUARD` on.

## Metrics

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

## OpenTelemetry traces

Traces: with the `otel` extra installed (`uv sync --extra otel`; `UV_EXTRAS=otel` for the
image) and `OTEL_ENABLED=true`, each request, each outgoing HTTP call (its URL without a
query string) and each LLM call (provider, model, tokens; never the prompt, the answer or
an error's message, only its type) is a span; a request's span keeps its query's
parameter names but not their values. Spans are sent over OTLP/HTTP to `OTEL_EXPORTER_OTLP_ENDPOINT`
(`OTEL_EXPORTER_OTLP_HEADERS` for a token). The request's `X-Request-ID` is on its span as
`docrag.request_id`. `OTEL_SAMPLE_RATIO` traces a share of requests.

## Audit log

Every change to the corpus (delete, tag change, re-index, refresh, version restore, job
cancel, backup import, workspace create/delete) is logged on `api.audit` — with
`LOG_FORMAT=json` as an `audit` object carrying the workspace, the kind of key used
(`full`, `read`, `open`, or `system` for the folder watcher) and the client address. It
is kept at any `LOG_LEVEL`. With named keys (`API_KEYS_FILE`) each event also carries the key's name (`key_name`).

## Notifications

**Being told when unattended work fails:** `NOTIFY_URL` (a Slack-compatible webhook, or
an ntfy topic with `NOTIFY_FORMAT=text`) gets a message for a failed backup, a file the
watcher gave up on, documents a watched folder keeps although their files are gone, a scheduled re-index that failed, a URL that keeps failing to refresh,
and a settings warning at startup. `docrag notify-test` sends one now. A scheduled question
whose answer changed is reported there too (event `answer_changed`; see
[features.md](features.md)). With one notice an hour by default
(`NOTIFY_MIN_INTERVAL_SECONDS`), a second change within the hour is only counted in
the next one; the list has it at once.

## Backup

Pick by what you would need back:

| | Covers | Needs |
|---|---|---|
| `docrag export backup.zip` | one workspace's documents, tags, word list, registers and settings | originals kept |
| Scheduled backups (`BACKUP_DIR`) | the same for every workspace, one zip each | originals kept |
| `docrag migrate pack server.zip` | every workspace with its index, history and ratings; on request shares, audit log and chats | a full key for every workspace |
| A copy of both volumes | everything, the `.env` file apart | a short stop |

Originals are kept by default in Docker (`RAW_DOCUMENT_DIR`). Documents uploaded before that have
none, and the first two leave them out. Your `.env` and `API_KEYS_FILE` are in none of these:
copy them yourself, somewhere private.

**One workspace.** `docrag export backup.zip` ("Download a backup" in the ⌘K palette, `GET
/export`) writes the workspace in use; add `--workspace legal` for another. `docrag import
backup.zip` ("Restore documents from a backup", `POST /import`) indexes its originals again. A restore skips
documents already indexed, and one deferred because the indexing queue was full is
finished by importing the same file again. So is one whose original wasn't kept the first
time (`RAW_DOCUMENT_DIR` was off, the disk was full): its original is put back when it is
the file that is indexed. The word list and settings are put back where the workspace has none,
and the registers it doesn't have yet, with their rows (so no model calls).

**Every workspace, every day.** Set `BACKUP_DIR=./data/backups`. Each workspace gets a zip every
`BACKUP_INTERVAL_HOURS` (24), and the newest `BACKUP_KEEP` stay. They are on the same disk as the
documents: have `BACKUP_COPY_COMMAND` copy each one elsewhere.

**The whole server.** Stop it, copy both volumes, start it again (`<project>` is the folder's
name unless you changed it; `docker volume ls` shows both):

```bash
docker compose stop
for v in qdrant_storage docrag_data; do
  docker run --rm -v <project>_$v:/from:ro -v "$PWD":/to busybox tar czf /to/$v.tgz -C /from .
done
docker compose start
```

To put them back, with the stack stopped, empty each volume and unpack its copy:

```bash
for v in qdrant_storage docrag_data; do
  docker run --rm -v <project>_$v:/to -v "$PWD":/from:ro busybox \
    sh -c 'find /to -mindepth 1 -delete && tar xzf /from/'$v'.tgz -C /to'
done
```

Scheduled questions are only in the copy of the volumes. Registers are in all of them, and put
back where `REGISTER_STORE_PATH` is set; a server from before 0.3.0 leaves them out.

**Rehearsing a restore:** `docrag backup drill NAME` reads, parses and chunks a sample of
a stored backup's originals (`--sample 0`: all) without indexing anything — proof the
backup still makes documents with this server. Each scheduled backup gets a small drill
of its own right after it is written (`BACKUP_DRILL_SAMPLE`, 3 originals; a failure fails
the backup and notifies). `docrag backup restore NAME --only FILE` restores just the
documents named; `--dry-run` lists what a restore would bring back and changes nothing,
and `--background` restores on the server's import thread and follows it.

**Background imports that survive a restart:** with `IMPORT_SPOOL_DIR` set (e.g.
`./data/imports`), a zip, a backup or a server bundle imported in the background keeps its
file there, and one a restart or crash cut off goes on at the next start. It leaves alone
what was uploaded or deleted since it began. A rebuild from the originals goes on too, with
or without that setting. While Qdrant or the embedding model is away, a background import
waits (it says so in its problems) and then sends again what failed; after an hour it
stops, and goes on at the next start. It ends once the indexing jobs it queued have.
`MIN_FREE_BYTES` refuses uploads, imports and backups (507) before they fill the disk.

**Uploads that survive a restart:** with the same setting (Compose and `docrag init` set
it), an uploaded document is kept on disk until it is indexed. After a restart or a crash
it goes on under the same job, so the browser and `docrag ingest` keep following it. A
newer upload of the same name, or a delete, always wins over one that was waiting.
Cancelling the job removes its copy. A document that was being indexed when the server
went down unexpectedly is tried once more; if the server goes down again, its job fails and
`NOTIFY_URL` gets `ingest_failed`. An orderly stop doesn't count as a try. When the
disk is nearly full the document is still indexed, but not kept for a restart. Renames
and restored versions aren't kept: start them again.

**When an original can't be kept** (a full disk, `RAW_DOCUMENT_DIR` on): the document is
indexed, its job carries a warning and `NOTIFY_URL` gets `original_not_kept`. The same
file uploaded again changes nothing. When the bytes are new, the older original becomes
an earlier version (`RAW_DOCUMENT_VERSIONS`), or is removed if versions aren't kept. On
a disk without a single free block it stays in place until the next upload that fits, and
isn't offered as the document's original meanwhile (404: it is older than what is indexed).

## Losing the index

**After losing the index** (a wiped `qdrant_storage` volume, a collection deleted by
hand) with originals kept: Settings → Administration → Rebuild, `docrag rebuild` or `POST
/admin/rebuild` indexes every stored original again, with its tags, upload time and
source (kept beside it in `RAW_DOCUMENT_DIR/.meta/`). The consistency check refuses to
delete "orphaned" originals while most of them have no document — that is a lost index,
and they are the only copies. Nor does it delete anything while an import runs in the
workspace, or while a rebuild that stopped half way hasn't been run again.

**A lost index:** at startup, and every 15 minutes after, a workspace whose index holds
no document while its originals are kept (a wiped Qdrant volume) is logged and reported
once (`NOTIFY_URL`, event `index_lost`); `AUTO_REBUILD_LOST_INDEX=true` also rebuilds it
from them. `docrag doctor` and `/health/ready` (`lost_indexes`) say it too, and the browser
shows it with a "Rebuild from originals" button to a full key (`GET /admin/lost-indexes`).

**Other workspaces** (`WORKSPACES_ENABLED`): a wiped Qdrant also takes them off the list
of workspaces, while their originals stay under `RAW_DOCUMENT_DIR/workspaces/`. They are
reported the same way, and come back only when you name them: `docrag rebuild legal`, or
`POST /admin/rebuild` with `{"workspace": "legal"}`, by a key for every workspace
(`AUTO_REBUILD_LOST_INDEX` rebuilds them too). Its settings and word list apply
again when `WORKSPACE_SETTINGS_PATH` and `GLOSSARY_PATH` are set.

Scheduled backups include originals with no indexed document, a backup
holding far fewer documents than the one before is reported as failed, and the newest
backup that held documents is never pruned. Nor is the last one before the number of
documents fell to under half, until they are back (delete it in Settings → Administration,
or with `docrag backup delete`, when the documents were meant to go). A backup that can't
fit on the disk is refused before anything is written, and reported. `BACKUP_COPY_COMMAND` runs on each new
backup (its path as the last argument) to copy it off the disk, and a failed copy is
tried again on later passes. The Docker image has no `curl` or `rclone`: mount a script
(or use `cp` to a mounted folder) for the copy.

## Moving to another machine

**Moving to another machine:** `docrag migrate pack server.zip` (or Administration →
Move this server) writes one file with every workspace's originals, history, tags,
sources, settings, registers and ratings, plus a Qdrant snapshot of each index; `docrag migrate
unpack server.zip` on the new server puts it back. With the same embedding settings and
empty workspaces the snapshots are used as they are — nothing is embedded again;
otherwise documents are indexed from their originals. The upload is spooled to disk
twice (by the web server, in `TMPDIR`, then into `IMPORT_SPOOL_DIR`). Compose puts both
on the `docrag_data` volume (`/app/data/tmp`, `/app/data/imports`), so a bundle is
bounded by that disk, not by memory; an upload bigger than the room left is refused with
a 507 before it is read. `API_TMPDIR=/tmp` in `.env` keeps uploads on the memory-backed
`/tmp` instead (then raise `API_TMP_SIZE` and `API_MEM_LIMIT` together for a big one).

**Moving a large server:** `docrag migrate pack server.zip --background` has the server
write the bundle in the background and downloads it when done (for a pack that outlasts
a proxy's request timeout), resuming a cut download and checking it against the
server's SHA-256, then removing the server's copy (`DELETE /admin/migrate/export/{id}`;
until then it stays, for a day at most). `docrag migrate verify server.zip` reads a bundle through
(every backup's checksums, each snapshot) before you carry it anywhere.

## Changing the embedding model

**After changing the embedding model** (`DENSE_EMBEDDING_MODEL`/`EMBEDDING_MODEL_TAG`, or the
sparse model) the existing index no longer matches: questions, search and uploads answer
409 with the way out, while listing, exporting, tagging and deleting documents keep
working and `/health/ready` reports `index_compatible: false`. Export a backup, delete
every document, then restore it — the emptied collection is rebuilt for the new model on
the first restore or upload. Without stored originals, delete everything and upload the
files again.

## Upgrading

1. Back up [the whole server](#backup), and note the commit you run (`git rev-parse HEAD`). Both
   are the way back.
2. Get the new version: `git pull && docker compose up -d --build`, or with a published image
   set `DOCRAG_VERSION` to the new release, then `docker compose pull && docker compose up -d`.
3. Read that version's section of [CHANGELOG.md](../CHANGELOG.md). If it asks for a re-index,
   run `docrag reindex --stale` (originals kept), or upload the files again.
4. `docrag doctor` names risky settings and ones that do nothing.

### Upgrading from 0.2.0

Before step 2, look at your `.env`:

- **Keep only the lines you changed.** A copy of 0.2.0's `.env.example` holds
  `PARSE_MEMORY_LIMIT_MB=0`, `QDRANT_IMAGE=qdrant/qdrant:v1.19.1`, `OLLAMA_NUM_CTX=0`,
  `SUMMARY_MAX_TOKENS=1024`, `RERANK_CANDIDATES=50` and an empty `RAW_DOCUMENT_DIR=`. Left in,
  they keep the old behaviour, and nothing is stored to re-index from.
- **`ALLOWED_HOSTS`**: add the names people type to reach the server, e.g.
  `ALLOWED_HOSTS=["docs.example.com"]`. Behind a proxy it is the public name.
- **`ALLOWED_REQUEST_PROVIDERS`**: list `openai` or `anthropic` if people choose them per
  question while another is the default.
- **Rate limits** count a question across several workspaces once for each, and a batch once per
  question.

Then, once it runs:

- Every document is listed as out of date and goes on answering. `docrag reindex --stale` reads
  them again from their originals. **Were originals off** (the default in 0.2.0)? Then there is nothing to read from:
  upload the files again, a whole folder with `docrag ingest FOLDER` (not `docrag sync`, which
  skips files that haven't changed). This time they are kept.
- `docker compose` gives Qdrant's volume to an unprivileged user, once, by itself.
- Upgrade the `docrag` command after the server: `uv tool install --force ./cli`.

**Going back.** Stop the stack, put both copies back, check out the commit you noted (or set the
earlier `DOCRAG_VERSION`), put your old `.env` back and start it. What was uploaded since the copy
is lost that way. In a test with 12 documents and two workspaces, 0.2.0 also read everything 0.3.0
had written, without the copies: documents, uploads, ratings and workspace settings. **Without the
copies, keep the newer Qdrant** (`QDRANT_IMAGE=qdrant/qdrant:v1.20.3`): 0.2.0 runs on it, while
Qdrant 1.19.1 doesn't start any more once a workspace was added after the upgrade, or the index was
made again. 0.2.0 also restores a 0.3.0 backup, without its registers. Browser chats look empty in
0.2.0 and are back after upgrading again.

### Later Qdrant versions

Compose names the Qdrant version it was tested with. To use another (`QDRANT_IMAGE`), change it
on its own, after a backup: Qdrant reads files of the version before, not of a later one.
