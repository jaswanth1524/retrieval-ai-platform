# Monitoring DocRAG

`GET /metrics` serves Prometheus metrics. With `API_KEY` set, give the scraper `METRICS_KEY`
in `X-API-Key`: it opens `/metrics` and nothing else, and is answered while its address is
locked out for wrong keys (the full key works too).

- `grafana-dashboard.json`: import it in Grafana (Dashboards → Import) and pick your
  Prometheus data source. Questions, answer time by stage, grounding, caches, indexing,
  free disk, backups, the watched folder, tokens, failed jobs by kind, overdue URL
  refreshes.
- `alerts.yml`: Prometheus alert rules — a server that is down, failing or stale backups, low disk, indexing
  failures that aren't a bad document, files the watcher gave up on, prompts cut by a
  small context window, questions erroring, URL refreshes falling behind, background
  (URL, watcher, re-index) jobs that keep failing, an index emptied under the server,
  answers whose numbers no passage holds, and someone guessing API keys.

Requests are in `docrag_http_request_seconds` (by method, route template and status
class; the time to the start of the response), and refused API keys in
`docrag_auth_failures_total` (by reason: `missing`, `invalid`, `read_only`, `workspace` for a key kept out
of the workspace asked for, `locked_out` for a client past
`FAILED_KEY_ATTEMPTS_PER_MINUTE` whose key wasn't checked, `cross_site` for requests
the cross-site guard refused, and `proxy_secret` for `TRUSTED_HEADER_USER`'s header sent
without the proxy's secret or with a wrong one). `DocragKeyGuessing` alerts on the `invalid` and
`locked_out` refusals; the dashboard charts both (refused keys by reason, and request
time p95 by route).

`tests/test_observability.py` checks that every metric these files name exists.
