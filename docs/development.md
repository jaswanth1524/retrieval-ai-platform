# Development

Commands, continuous integration and releases.

## Commands

For local iteration without a full container rebuild:

```bash
uv sync --extra dev
uv run uvicorn api.main:app --reload      # API alone, against localhost Qdrant/Ollama
npm --prefix frontend run dev             # Vite dev server, proxies API calls to :8000
```

Backend (`uv`-managed, from repo root):

```bash
uv sync --extra dev            # install backend + test + lint + typecheck deps
uv run pytest -n 4 --dist loadfile   # run backend test suite, on four processes
uv run ruff check .            # lint
uv run ruff format .           # format (CI checks it)
uv run mypy api eval cli         # typecheck (strict mode)
make check                     # the backend and frontend gates CI runs, coverage floor and audits included (not e2e)
make check-fast                # the same and the browser tests, side by side in about a minute; each check's output goes to its own file
make golden                    # regenerate the chunking and OpenAPI snapshots, then review the diff
make settings-docs             # regenerate docs/settings.md after changing a setting or its comment
make live-stack                # a throwaway server with its own Qdrant, ports and data (LLM_MODEL=... make live-stack)
make live-stack-down           # stop and delete it (DIR=<folder> when several run)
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
npm run e2e                    # Playwright E2E: prod build + mocked API (desktop + mobile smoke); E2E_PORT=4180 beside another checkout's
npm run e2e:smoke              # @smoke specs only
```

## Continuous integration

CI (`.github/workflows/ci.yml`) runs on every pull request and push to `main` (each job below says when it differs), with a read-only token and superseded runs cancelled. It also runs weekly on `main` (Monday 05:23 UTC), so a new advisory against a pinned dependency or base image is noticed without a push, and can be started by hand from the Actions tab (with **eval_prod_only** ticked, it runs the eval-prod job alone). The jobs run side by side.

- **backend** (Python 3.12 and 3.13): `uv sync --locked` (a lockfile that drifted from `pyproject.toml` fails) → pytest on four processes (with coverage on 3.12, which must stay at or above 92%; each test times out after 120 s; `tests/test_openapi_snapshot.py` names any breaking API change) → import the eval extra.
- **checks** (Python 3.12): ruff check → ruff format --check → actionlint and shellcheck over the workflows (`make lint-ci`) → mypy → build the CLI wheel and run its commands from a throwaway venv (`make cli-smoke`) → on pull requests and pushes to `main`, check that no eval baseline was lowered (`eval.baseline_guard`; the `accept-eval-drop` label allows it) → validate the eval datasets (`make validate-evals`) → `pip-audit` of the runtime dependencies (core, the `ocr` extra and the CLI's `mcp` extra).
- **qdrant**, in two halves, each with its own `qdrant/qdrant:v1.20.3` service container and models cached between runs. **retrieval**: the server-only tests (`tests/test_qdrant_server.py`: server-side hybrid query, IDF, payload indexes, tags) — they skip locally unless `DOCRAG_TEST_QDRANT_URL` is set — and the retrieval evals on the mixed-format, makerspace and shapes (tables and code) sets. **answers**: the retrieval eval on the handbook set and the answer evals of six sets replayed from recorded model replies (handbook, unanswerable, followup, compare, summary, chain). Every eval is compared with its committed baseline.
- **frontend**: vitest → build → lint → type-check the tests → `npm audit --omit=dev`.
- **dependency-review** (pull requests): fails on a newly added dependency with a known high-severity vulnerability. It needs the repository's Dependency graph (Settings → Code security); while that is off the job is skipped with a notice.
- **secret-scan** (pull requests and pushes to `main`): gitleaks over the new commits fails on a committed key, token or password.
- **e2e**: Playwright against the production build with a mocked API; a test that passes only on its retry fails the run.
- **docker**: builds the image (layer cache in GitHub Actions), boots it through Compose with the hardened settings and a real Qdrant, checks `/health`, `/health/ready`, the served UI and the reported version, loads the models in the hardened container, uploads a document and searches it, and scans the image with Trivy (a fixable CRITICAL vulnerability fails).

- **eval-prod** (weekly and by hand): `make eval-retrieval-prod`, the retrieval evals at the default chunk size plus the multi-hop and multilingual sets, each against its baseline.
- **docker-ocr** (pushes, the weekly run, by hand, and pull requests that touch the image, the parsers or CI): builds the image with `UV_EXTRAS=ocr`, imports its OCR engine inside it, OCRs a scanned PDF in the compose stack and scans it with Trivy like the default image.

## Releases

Releases (`.github/workflows/release.yml`): pushing a tag `vX.Y.Z` that matches `version` in `pyproject.toml`, on a commit that is on `main` and whose CI passed (the release waits up to an hour for that run), publishes `ghcr.io/<owner>/<repo>:X.Y.Z` (linux/amd64 and linux/arm64) with build provenance and an SBOM, signs it with cosign (keyless), scans it with Trivy (a fixable CRITICAL vulnerability in either the amd64 or the arm64 image stops the release before the push; HIGH findings go to the Security tab) and creates the GitHub release from that version's `CHANGELOG.md` section, which must exist and be non-empty (`tests/test_release_metadata.py` checks it, and that `frontend/package.json` and the Qdrant pins agree). The first push of a package to GHCR may start private: set it to public in the package settings if you want anonymous pulls. To check a pulled image was signed by that workflow, install [cosign](https://docs.sigstore.dev/cosign/system_config/installation/) and run `make verify-image DOCRAG_VERSION=X.Y.Z` (a fork sets `DOCRAG_IMAGE` and `DOCRAG_REPO`).
