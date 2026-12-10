# Monitoring DocRAG

`GET /metrics` serves Prometheus metrics (with `API_KEY` set, the scrape needs the full key
in `X-API-Key`).

- `grafana-dashboard.json`: import it in Grafana (Dashboards → Import) and pick your
  Prometheus data source. Questions, answer time by stage, grounding, caches, indexing,
  free disk, backups, the watched folder, tokens, failed jobs by kind, overdue URL
  refreshes.
- `alerts.yml`: Prometheus alert rules — failing or stale backups, low disk, indexing
  failures that aren't a bad document, files the watcher gave up on, prompts cut by a
  small context window, questions erroring, URL refreshes falling behind, background
  (URL, watcher, re-index) jobs that keep failing.

Requests are in `docrag_http_request_seconds` (by method, route template and status
class; the time to the start of the response), and refused API keys in
`docrag_auth_failures_total` (by reason: `missing`, `invalid`, `read_only`, `workspace` for a key kept out
of the workspace asked for, `locked_out` for a client past
`FAILED_KEY_ATTEMPTS_PER_MINUTE` whose key wasn't checked, and `cross_site` for requests
the cross-site guard refused). The dashboard and alerts don't use these two yet.

`tests/test_observability.py` checks that every metric these files name exists.
