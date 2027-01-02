# Command line, MCP and REST API

`docrag` on the command line, `docrag-mcp` for AI clients, and the API both use.

## The docrag command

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
docrag rename old.pdf policies/2026.pdf  # tags, history and source stay; needs RAW_DOCUMENT_DIR
docrag reindex --stale                   # or one document; needs RAW_DOCUMENT_DIR
docrag refresh policy.html               # a URL-ingested document, fetched again
docrag refresh policy.html --accept-redirect   # its address leads to another page: take that one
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
docrag glossary [list]                   # the workspace's word list
docrag glossary set "PTO=annual leave" ["WFH=working from home" ...]
docrag glossary import words.csv [--replace] [--name WORKSPACE]
docrag calculate sales.xlsx sum Q1 --where "Region=North" [--by Region] [--sheet 2026]  # over every row
docrag calculate orders.csv sum Amount --by "Order date" --per month  # or quarter, year
docrag calculate orders.csv count_distinct Customer   # how many different ones
docrag calculate orders.csv max Amount --top 3        # the three largest; --nth for the third alone
docrag calculate orders.csv count --where "Status=Open" --share   # as a percentage of all rows
docrag calculate orders.csv sum Amount --by Region --difference East West
docrag rebuild [WORKSPACE]               # index the stored originals again after losing the index
docrag schedules [list | show ID]        # questions asked again on their own (SCHEDULED_QUESTIONS_ENABLED)
docrag schedules add "What is the notice period?" --every 24 [--file contract.pdf] [--tag legal]
docrag schedules run ID | delete ID      # ask it now (full key)
docrag extract --doc a.pdf --field "value=the total" --keep-as Contracts [--keep-tag supplier | --keep-all]
docrag registers [show NAME]             # extractions kept as tables (REGISTER_STORE_PATH)
docrag registers show Contracts --filter "value >= 40,000 EUR" --sort value [--desc] [--csv]
docrag registers rename NAME NEW | run NAME | delete NAME   # run: read what waits or failed now
docrag watch [--scan | --allow-deletions]  # the watched folder's state; delete what is held
docrag versions handbook.pdf [--restore VERSION]   # needs RAW_DOCUMENT_VERSIONS
docrag shares [show ID | delete ID] [--mine]       # shared answers (SHARES_ENABLED)
docrag shares create ANSWER.json [--title T] [--question Q]  # share a saved `ask --json` answer
docrag access                                     # what this key unlocks, and its workspaces
docrag metrics --grep docrag_questions            # the server's Prometheus metrics (full key)
docrag ask "..." --json > a.json && docrag recheck a.json   # does it still hold?
docrag ask --questions q.txt --since last.json   # which answers changed since that run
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
eval "$(docrag completion zsh)"          # in ~/.zshrc; bash works the same way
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

Also worth knowing in a script:

- With `--json`, one JSON value goes to stdout and every note goes to stderr.
- `backup restore` exits 1 when documents were left out because the indexing queue was
  full; the same command run again queues them. `add-url --sitemap --wait` exits 1 when
  the time ran out or the import was cancelled.
- A flag that would do nothing in that combination is refused with exit code 2, and nothing is
  sent: `add-url --dry-run` without `--sitemap`, say, or `--archive` with `--folder`.
- `ask --questions` prints the answers it has when a later request fails, or after Ctrl-C, and
  marks the rest as not asked. `extract` keeps the rows already read the same way.
- `ask --questions q.txt --since last.json` prints only the answers that changed since that
  file (an earlier run's `--json` output), as they were and as they are, and exits 4 when
  one did. An answer the model merely words differently, with the same figures and from the
  passages it cited before, isn't counted. With `--json` too, all the new answers go to
  stdout and the changes to stderr, so a nightly job can keep the last run:

  ```bash
  docrag --json ask --questions q.txt > last.json      # once, to start
  # From cron: tell someone, and keep the new answers unless a question failed.
  docrag --json ask --questions q.txt --since last.json > new.json 2> changes.txt
  case $? in
    0) mv new.json last.json ;;
    4) mv new.json last.json; mail -s "Answers changed" you@example.com < changes.txt ;;
  esac
  ```

## The MCP server

The MCP server offers `list_documents`, `search_passages`, `ask`, `summarize`,
`read_document`, `document_outline`, `document_versions`, `verify_text`, `index_status`,
`list_jobs`, `job_status`, `list_workspaces`, `continue_answer` (finish an answer cut off at the output
limit), `explain_answer` (how an answer was found; both take the trace id `ask`
prints), `access` (what the key unlocks: whether write tools would work), `list_shares`
and `read_share` (shared answers), `list_traces` (recent questions and their trace ids)
`calculate` (a figure over every row of a spreadsheet), `recheck_answer` (whether an earlier answer still holds; pass the `calculation` `ask`
printed under a source, and the figure is worked out again) and `find_duplicates`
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

## MCP over HTTP

Over HTTP instead of stdio (an agent in another process, or on another machine behind
HTTPS): `DOCRAG_MCP_TOKEN=$(openssl rand -hex 32) docrag-mcp --http` serves the same tools
at `http://127.0.0.1:8765/mcp` (`--host`, `--port`); every request needs
`Authorization: Bearer <that token>`, and requests naming another Host or Origin are
refused. A non-loopback `--host` needs `--allow-remote` and the names clients use in
`DOCRAG_MCP_ALLOWED_HOSTS`. `add_file` is never offered over HTTP (it reads the server
machine's files), and `--allow-writes`/`--allow-deletes` work as on stdio.

## The REST API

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

## Chat clients that speak the OpenAI format

With `CHAT_COMPLETIONS_ENABLED=true`, any client that takes an OpenAI base URL can ask your
documents: set the URL to `http://127.0.0.1:8000/v1`, the model to `docrag`, and the key to
`API_KEY` or any other key of this server (any text when none is set).

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="your DocRAG key")
reply = client.chat.completions.create(
    model="docrag",
    messages=[{"role": "user", "content": "How many days of leave do I get?"}],
    extra_body={"filenames": ["handbook.pdf"]},  # optional; "tags" works too
)
print(reply.choices[0].message.content)  # the answer, its sources listed under it
print(reply.model_extra["sources"])  # file, page, section, chunk_id and text of each
```

- `GET /v1/models` and `POST /v1/chat/completions` (streamed or not) are what it serves.
  Each message is asked exactly as `POST /questions` asks it: same search, same rules, same
  limits. The last message is the question; the newest 12 before it are its history.
- System messages, `model`, `temperature`, `max_tokens`, tools and the format's other
  options are accepted and not used: the server's settings decide. Images are refused.
- Text already streamed can't be taken back. In the rare case that the finished answer
  reads differently, it is sent again under "Corrected answer:".
- `X-Workspace` picks the workspace, as elsewhere. Errors carry the
  format's `error` object beside this API's own `detail`.
- A client in another container or on another machine reaches the server by a name: add it
  to `ALLOWED_HOSTS` (`["host.docker.internal"]`). An address or `localhost` needs nothing.
- With `FOLLOWUPS_ENABLED`, each answer still makes the extra model call for suggested
  questions, which this format has no place for.
- Some chat apps also ask the model to write a title or tags for each chat. Those requests
  are searched and answered like questions; switch them off in the app, or give it another
  model for them.
