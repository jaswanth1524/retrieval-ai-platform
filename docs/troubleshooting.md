# Troubleshooting

What goes wrong most often, and what to do. `docrag doctor` lists risky settings.

- **"Cannot reach Ollama"; answers fail but uploads work.** Start Ollama (`ollama serve`) and pull the model (`ollama pull llama3.1:8b`). On Linux see [Containers](operations.md#containers). `/health/ready` says what is down.
- **"The generation provider sent nothing for N s" or "did not finish within LLM_REQUEST_TIMEOUT_SECONDS".** The local model is slow to read a long prompt. Raise `LLM_REQUEST_TIMEOUT_SECONDS`, lower `LLM_PREFILL_TOKENS_PER_SECOND`, or make the prompt smaller with `PROMPT_TOKEN_BUDGET`.
- **"Not enough information", or a "weak match".** Search found no close passage. A smaller, non-default `RERANKER_MODEL` is the usual cause. `GET /traces/{id}`, or the Trace tab beside an answer, shows the scores.
- **409 "Questions and uploads are refused until the index matches the configuration".** The embedding model or its tag changed. Put the old settings back, or [rebuild the index](operations.md#changing-the-embedding-model).
- **The API restarts with exit code 137.** It ran out of memory. Give Docker at least 4 GB and keep `RERANKER_BATCH_SIZE` at or below `RERANK_CANDIDATES`.
- **"API unreachable" in the UI.** Check `docker compose ps` and the API's logs. A blank page after an upgrade is an old tab: reload it.
- **The API won't start: "… needs a writable directory".** Keep the paths of stores you turn on under `./data/`, the only place the container can write.
- **Uploads fail with 413 behind nginx, or answers stop after a minute.** Those are the proxy's limits: see [Behind a reverse proxy](operations.md#behind-a-reverse-proxy).
- **The UI is blank when served from another origin.** The bundled security policy allows its own origin only. A frontend hosted elsewhere needs its own policy, and `CORS_ALLOW_ORIGINS` on the API.
- **`docker compose pull` is denied.** A package new to GHCR can be private: make it public in its settings, or log in to GHCR.
