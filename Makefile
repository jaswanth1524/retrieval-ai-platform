# Local shortcuts for the checks CI runs (.github/workflows/ci.yml).
# `make check` runs the backend and frontend gates as CI does (coverage floor and
# dependency audits included); e2e and Docker stay separate.

.PHONY: help setup lint lint-ci fmt test cli-smoke validate-evals audit verify-image check backend frontend e2e golden openapi settings-docs eval-ingest eval-retrieval eval-paraphrase eval-compound eval-current_year eval-mixed eval-makerspace eval-shapes eval-retrieval-prod eval-multihop-prod eval-multilingual-prod eval-answer eval-extraction eval-calculation eval-record eval-replay eval-ragas eval-diff eval-report bench

check: backend frontend

# The same checks and the browser tests, side by side, each with its own log: about a
# minute instead of four. Names what failed, and runs everything even after a failure.
.PHONY: check-fast
check-fast:
	@scripts/check_fast.sh

# Everything a fresh clone needs for `make check` (Python deps and the frontend's).
setup:
	uv sync --extra dev
	cd frontend && npm ci

help:
	@echo "setup          install backend (uv) and frontend (npm) dependencies"
	@echo "check          the backend and frontend gates, as CI runs them"
	@echo "check-fast     the same and the browser tests, side by side, one log each"
	@echo "lint / fmt     ruff + mypy checks / apply ruff's formatting and fixes"
	@echo "lint-ci        actionlint + shellcheck over .github/workflows (both on PATH)"
	@echo "test           the backend suite with the coverage floor"
	@echo "frontend / e2e the frontend gates / the Playwright suite"
	@echo "live-stack     a throwaway server for live checks (live-stack-down removes it)"
	@echo "golden         regenerate the pinned snapshots (then review the diff)"
	@echo "eval-*         retrieval and answer evals (see the comments in this file)"

# A server with its own Qdrant, ports and data for live checks (scripts/live_stack.sh).
.PHONY: live-stack live-stack-down
live-stack:
	@scripts/live_stack.sh
live-stack-down:
	@scripts/live_stack.sh down $(DIR)

# The quick checks first: a lint error shows in seconds, not after the whole suite.
backend: lint test cli-smoke validate-evals audit

lint:
	uv run ruff check .
	uv run ruff format --check .
	uv run mypy api eval cli

# The GitHub workflows: actionlint, with shellcheck over every run: script (both on PATH;
# CI installs pinned release binaries). Not part of `lint`: neither ships with uv or npm.
lint-ci:
	actionlint -shellcheck "$$(command -v shellcheck)"

# Formats and fixes what ruff can (the CI gates above only check).
fmt:
	uv run ruff format .
	uv run ruff check --fix .

# On four processes: 161 -> 45 s, for 8% more CPU (one file's tests stay together).
# Coverage's core (sysmon) is set in pyproject.toml.
TEST_WORKERS ?= 4
test:
	uv run pytest -n $(TEST_WORKERS) --dist loadfile --cov=api --cov=eval --cov=cli \
		--cov-report=term-missing:skip-covered --cov-fail-under=92

# cli/ is its own distribution: build the wheel, install it in a throwaway venv and
# load the commands it declares, from outside the checkout (`python -I`), so the
# installed copy is the one tested (CI runs this target).
cli-smoke:
	out=$$(mktemp -d) && uv build ./cli --wheel --out-dir "$$out/dist" \
		&& uv venv -q "$$out/venv" \
		&& VIRTUAL_ENV="$$out/venv" uv pip install -q "$$(ls "$$out"/dist/*.whl)[mcp]" \
		&& cd "$$out" && "$$out/venv/bin/docrag" --help > /dev/null \
		&& test -x "$$out/venv/bin/docrag-mcp" \
		&& "$$out/venv/bin/python" -I -c 'import sys, cli; from importlib.metadata import entry_points; [entry_points(group="console_scripts")[name].load() for name in ("docrag", "docrag-mcp")]; assert cli.__file__.startswith(sys.prefix), cli.__file__'; \
		status=$$?; rm -rf "$$out"; exit $$status

# Every eval dataset (CI runs this target): a new *_eval.jsonl is checked without
# being listed here.
validate-evals:
	# ragas has broken on import alone, which --validate-only never touches.
	uv run python -c "import ragas"
	uv run python -m eval.ragas_runner eval/datasets/sample_eval.jsonl --validate-only
	uv run python -m eval.harness validate eval/datasets/retrieval_eval.sample.jsonl \
		$(filter-out eval/datasets/sample_eval.jsonl,$(sort $(wildcard eval/datasets/*_eval.jsonl)))
	uv run python -m eval.make_mixed_corpus --check
	uv run python -m eval.extraction_eval --validate-only
	uv run python -m eval.calculation_eval --validate-only
	uv run python -m eval.calculation_eval --validate-only \
		--dataset eval/datasets/calculation_ranks_questions.jsonl

# Ignored: CVE-2026-137940 (Pillow 13.0.0, no fixed release yet): ImageMath's divide and
# modulo crash on a crafted image; nothing here or in the dependencies calls ImageMath.
# Remove it here and in ci.yml once Pillow ships a fix.
AUDIT_IGNORE = --ignore-vuln CVE-2026-137940
audit:
	req=$$(mktemp) && uv export --frozen --extra ocr --extra mcp --no-hashes --no-emit-project > "$$req" \
		&& uvx pip-audit==2.10.1 --disable-pip --no-deps $(AUDIT_IGNORE) -r "$$req"; \
		status=$$?; rm -f "$$req"; exit $$status

frontend:
	cd frontend && npm run test:coverage
	cd frontend && npm run typecheck:tests
	cd frontend && npm run build
	cd frontend && npm run lint
	cd frontend && npm audit --omit=dev --audit-level=high

e2e:
	cd frontend && npm run e2e

# Regenerate the pinned snapshots after an intended change, then review the diff.
golden: settings-docs
	DOCRAG_UPDATE_GOLDEN=1 uv run pytest tests/test_chunking_golden.py tests/test_openapi_snapshot.py

# docs/settings.md, from the comments above each field in api/settings.py.
settings-docs:
	uv run python -m api.settings_docs

openapi:
	DOCRAG_UPDATE_GOLDEN=1 uv run pytest tests/test_openapi_snapshot.py

# Live evals (need Qdrant on EVAL_QDRANT_URL, the models, and for answers an LLM).
# The handbook corpus goes into its own collection with the settings its baseline was
# measured with (as CI's qdrant job does), so the app's collection is never touched.
# LITELLM_MODE=PRODUCTION stops LiteLLM loading .env into the process; settings still
# read .env, so a different reranker there makes the baseline check refuse (by design).
EVAL_QDRANT_URL ?= http://127.0.0.1:6333
EVAL_DATASET ?= eval/datasets/handbook_eval.jsonl
EVAL_OUT ?= eval-answers.json
EVAL_ARGS ?=
LLM ?= ollama_chat/qwen2.5
# Four threads per model: on every core of a 15-core machine the reranker took the same
# time and up to twice the CPU, for the same scores.
EVAL_THREADS = RERANKER_THREADS=4 EMBEDDING_THREADS=4 FASTEMBED_CACHE_PATH="$(FASTEMBED_CACHE_PATH)"
# Not fastembed's default, a temporary folder: macOS empties that, and every model is
# downloaded again.
FASTEMBED_CACHE_PATH ?= $(HOME)/.cache/fastembed
# How many sets the targets below run at a time (EVAL_JOBS=3: about 12 cores, 4 GB). One
# failing set doesn't stop the others: each says ok or FAILED, and any failure fails make.
EVAL_JOBS ?= 1
EVAL_SETS = $(MAKE) --no-print-directory -k -j $(EVAL_JOBS)
# Where they leave each set's scores, question by question.
EVAL_RESULTS ?= eval-results
# $(call eval_set,NAME,COMMAND): the command's output in one piece, under its result.
define eval_set
	@mkdir -p $(EVAL_RESULTS); out=$$($(2) 2>&1); code=$$?; said=ok; [ $$code -eq 0 ] || said=FAILED; \
		printf '%-6s  %s\n%s\n' "$$said" "$(1)" "$$out"; exit $$code
endef
EVAL_ENV = LITELLM_MODE=PRODUCTION $(EVAL_THREADS) QDRANT_URL=$(EVAL_QDRANT_URL) QDRANT_COLLECTION=eval_handbook \
	CHUNK_SIZE_TOKENS=48 CHUNK_OVERLAP_TOKENS=8 MIN_SECTION_WORDS=0

eval-ingest:
	$(EVAL_ENV) uv run python -m eval.harness ingest eval/corpus_handbook

eval-retrieval: eval-ingest
	$(call eval_set,$@,$(EVAL_ENV) uv run python -m eval.harness retrieval \
		eval/datasets/handbook_eval.jsonl --output $(EVAL_RESULTS)/$@.json \
		--baseline eval/baselines/handbook_reranked.json --max-regression 0.06)

# Three more sets on the handbook: questions in other words than the documents' (8), with
# two or three parts (12), and naming this year or a later one, which must not bring up
# an archived policy (8). One question of each may slip.
eval-paraphrase: MAY_FALL = 0.13
eval-compound: MAY_FALL = 0.09
eval-current_year: MAY_FALL = 0.13
eval-paraphrase eval-compound eval-current_year: eval-%: eval-ingest
	$(call eval_set,$@,$(EVAL_ENV) uv run python -m eval.harness retrieval \
		eval/datasets/$*_eval.jsonl --output $(EVAL_RESULTS)/$@.json \
		--baseline eval/baselines/$*_reranked.json --max-regression $(MAY_FALL))

# The same questions over the handbook rendered as PDF, DOCX, HTML, ODT, PPTX and XLSX
# (eval/make_mixed_corpus.py): what the parsers lose shows up against the Markdown run.
eval-mixed:
	$(EVAL_ENV:eval_handbook=eval_mixed) uv run python -m eval.harness ingest eval/corpus_mixed
	$(call eval_set,$@,$(EVAL_ENV:eval_handbook=eval_mixed) uv run python -m eval.harness retrieval \
		eval/datasets/mixed_eval.jsonl --baseline eval/baselines/mixed_reranked.json \
		--max-regression 0.06 --output $(EVAL_RESULTS)/$@.json)

# A second corpus in another domain (a community workshop), 50 questions: enough that
# one question is 0.02, where the handbook's 19 make it 0.05.
eval-makerspace:
	$(EVAL_ENV:eval_handbook=eval_makerspace) uv run python -m eval.harness ingest eval/corpus_makerspace
	$(call eval_set,$@,$(EVAL_ENV:eval_handbook=eval_makerspace) uv run python -m eval.harness retrieval \
		eval/datasets/makerspace_eval.jsonl --baseline eval/baselines/makerspace_reranked.json \
		--max-regression 0.041 --output $(EVAL_RESULTS)/$@.json)

# Tables in Markdown, source code, YAML and a log (eval/corpus_shapes), 20 questions at the
# default passage size: what a row, a line and its indentation are worth to a search.
eval-shapes:
	$(SHAPES_ENV) uv run python -m eval.harness ingest eval/corpus_shapes
	$(call eval_set,$@,$(SHAPES_ENV) uv run python -m eval.harness retrieval \
		eval/datasets/shapes_eval.jsonl --k 1 --k 3 --baseline eval/baselines/shapes_reranked.json \
		--max-regression 0.051 --output $(EVAL_RESULTS)/$@.json)
SHAPES_ENV = LITELLM_MODE=PRODUCTION $(EVAL_THREADS) QDRANT_URL=$(EVAL_QDRANT_URL) \
	QDRANT_COLLECTION=eval_shapes MIN_SECTION_WORDS=0

# Production chunking (448 tokens, the defaults) with the handbook, the makerspace and
# the pinned distractors (eval/distractors.py) in one collection: ~675 passages, where
# the 48-token sets above are saturated. hard_eval.jsonl (colloquial wording, archived
# versions, questions about the past) has room to move. Needs the full git history.
# The collection is built from scratch each run, so nothing else is in it.
PROD_ENV = LITELLM_MODE=PRODUCTION $(EVAL_THREADS) QDRANT_URL=$(EVAL_QDRANT_URL) QDRANT_COLLECTION=eval_prod
DISTRACTORS_DIR ?= $(or $(TMPDIR),/tmp)/docrag-eval-distractors
PROD_SETS = handbook makerspace hard
.PHONY: eval-distractors eval-prod-ingest $(PROD_SETS:%=eval-prod-%)
eval-retrieval-prod:
	$(EVAL_SETS) $(PROD_SETS:%=eval-prod-%) eval-multihop-prod eval-multilingual-prod

eval-distractors:
	uv run python -m eval.distractors $(DISTRACTORS_DIR)

eval-prod-ingest: eval-distractors
	uv run python -c "from qdrant_client import QdrantClient; \
		QdrantClient(url='$(EVAL_QDRANT_URL)').delete_collection('eval_prod')"
	$(PROD_ENV) uv run python -m eval.harness ingest eval/corpus_handbook eval/corpus_makerspace \
		$(DISTRACTORS_DIR)

$(PROD_SETS:%=eval-prod-%): eval-prod-%: eval-prod-ingest
	$(call eval_set,$@,$(PROD_ENV) uv run python -m eval.harness retrieval eval/datasets/$*_eval.jsonl \
		--baseline eval/baselines/$*_reranked_448.json --max-regression 0.06 --output $(EVAL_RESULTS)/$@.json)

# The multi-hop set (its four documents with the distractors) and the multilingual set
# (es, de, fr, pt, it on their own) at production chunking, each in its own collection
# so the sets above keep theirs. CI runs all of this weekly (the eval-prod job). One
# multi-hop question is 0.067 of its 15, so that set allows one.
eval-multihop-prod: eval-distractors
	uv run python -c "from qdrant_client import QdrantClient; \
		QdrantClient(url='$(EVAL_QDRANT_URL)').delete_collection('eval_prod_multihop')"
	$(PROD_ENV:eval_prod=eval_prod_multihop) uv run python -m eval.harness ingest \
		eval/corpus_multihop $(DISTRACTORS_DIR)
	$(call eval_set,$@,$(PROD_ENV:eval_prod=eval_prod_multihop) uv run python -m eval.harness retrieval \
		eval/datasets/multihop_eval.jsonl --k 1 --k 3 --k 6 --output $(EVAL_RESULTS)/$@.json \
		--baseline eval/baselines/multihop_reranked_448.json --max-regression 0.07)

eval-multilingual-prod:
	uv run python -c "from qdrant_client import QdrantClient; \
		QdrantClient(url='$(EVAL_QDRANT_URL)').delete_collection('eval_prod_multilingual')"
	$(PROD_ENV:eval_prod=eval_prod_multilingual) uv run python -m eval.harness ingest \
		eval/corpus_multilingual
	$(call eval_set,$@,$(PROD_ENV:eval_prod=eval_prod_multilingual) uv run python -m eval.harness retrieval \
		eval/datasets/multilingual_eval.jsonl --output $(EVAL_RESULTS)/$@.json \
		--baseline eval/baselines/multilingual_reranked_448.json --max-regression 0.06)

# Structured extraction over long documents with known values, against a running server
# (EXTRACTION_ENABLED=true and a model). Not in CI: it needs the model.
EXTRACTION_SERVER ?= http://localhost:8000
eval-extraction:
	uv run python -m eval.extraction_eval --server $(EXTRACTION_SERVER) $(EVAL_ARGS)

# SPREADSHEET_CALCULATIONS against known answers: a running server with the setting on.
eval-calculation:
	uv run python -m eval.calculation_eval --server $(EXTRACTION_SERVER) $(EVAL_ARGS)

# e.g. make eval-answer EVAL_DATASET=eval/datasets/followup_eval.jsonl EVAL_ARGS="--resume"
eval-answer: eval-ingest
	$(EVAL_ENV) uv run python -m eval.harness answer $(EVAL_DATASET) --output $(EVAL_OUT) $(EVAL_ARGS)

# The answer sets CI replays: record every model reply again with the configured LLM
# (qwen2.5 for the committed ones) after an intended prompt or retrieval change, and
# rewrite their answer baselines; eval-replay runs them with no LLM, as CI does.
ANSWER_SETS = handbook followup compare unanswerable chain summary
eval-record: eval-ingest
	for set in $(ANSWER_SETS); do \
		$(EVAL_ENV) uv run python -m eval.harness answer eval/datasets/$${set}_eval.jsonl \
			--output answers-$$set.json --record eval/baselines/replies/$$set.jsonl || exit 1; \
		uv run python -m eval.harness baseline-from answers-$$set.json \
			eval/baselines/answers_$$set.json || exit 1; \
	done

.PHONY: $(ANSWER_SETS:%=eval-replay-%)
eval-replay:
	$(EVAL_SETS) $(ANSWER_SETS:%=eval-replay-%)

# How far each set may fall below its baseline: one question of it.
REPLAY_ALLOWED = 0.1
eval-replay-handbook eval-replay-unanswerable: REPLAY_ALLOWED = 0.06
eval-replay-chain: REPLAY_ALLOWED = 0.12
$(ANSWER_SETS:%=eval-replay-%): eval-replay-%: eval-ingest
	$(call eval_set,$@,LLM_PROVIDER=ollama LLM_MODEL=qwen2.5 $(EVAL_ENV) \
		uv run python -m eval.harness answer eval/datasets/$*_eval.jsonl \
		--replay eval/baselines/replies/$*.jsonl --max-regression $(REPLAY_ALLOWED) \
		--baseline eval/baselines/answers_$*.json --output answers-$*.json)

# Every eval a pull request has to pass (CI's qdrant job): six retrieval sets and the six
# replayed ones.
.PHONY: eval-gates
eval-gates:
	$(EVAL_SETS) eval-retrieval eval-paraphrase eval-compound eval-current_year eval-mixed eval-makerspace eval-shapes $(ANSWER_SETS:%=eval-replay-%)

# Scores eval-answer's output with a local judge by default (needs the eval extra).
eval-ragas:
	LITELLM_MODE=PRODUCTION uv run python -m eval.ragas_runner $(EVAL_OUT) --llm $(LLM) \
		--embeddings fastembed --output eval-ragas.json

# Which questions got better or worse between two runs of the same command, e.g.
# make eval-diff BEFORE=old-answers.json AFTER=eval-answers.json
eval-diff:
	uv run python -m eval.harness diff $(BEFORE) $(AFTER)

# Latency (and, with BENCH_ARGS="--pid N" or "--container NAME", memory) of a running
# server: p50/p95 per stage over the first BENCH_LIMIT questions, answer cache bypassed
# (start the server with RERANK_CACHE_SIZE=0 to repeat questions: the rerank cache stays on).
# e.g. make bench BENCH_SERVER=http://127.0.0.1:8000 BENCH_ARGS="--container docrag-api-1"
BENCH_DATASET ?= eval/datasets/handbook_eval.jsonl
BENCH_SERVER ?= http://127.0.0.1:8000
BENCH_LIMIT ?= 10
BENCH_ARGS ?=
bench:
	uv run python -m eval.bench $(BENCH_DATASET) --server $(BENCH_SERVER) --limit $(BENCH_LIMIT) $(BENCH_ARGS)

# One run as an HTML page (with eval-ragas's scores when present).
eval-report:
	uv run python -m eval.harness report $(EVAL_OUT) --output eval-report.html \
		$(if $(wildcard eval-ragas.json),--ragas eval-ragas.json,)

# Check a released image's cosign signature (keyless: signed by release.yml on a v* tag
# of this repository) before running it, e.g. make verify-image DOCRAG_VERSION=0.2.0.
DOCRAG_IMAGE ?= ghcr.io/jaswanth1524/retrieval-ai-platform
DOCRAG_REPO ?= jaswanth1524/retrieval-ai-platform
verify-image:
	@test -n "$(DOCRAG_VERSION)" || { echo "set DOCRAG_VERSION (e.g. 0.2.0)"; exit 2; }
	cosign verify "$(DOCRAG_IMAGE):$(DOCRAG_VERSION)" \
		--certificate-oidc-issuer https://token.actions.githubusercontent.com \
		--certificate-identity-regexp '^https://github\.com/$(DOCRAG_REPO)/\.github/workflows/release\.yml@refs/tags/v'
