# Evaluation

Optional tools that measure retrieval and answers.

## RAGAS

`eval/ragas_runner.py` scores a set of question/answer/context examples with
[RAGAS](https://github.com/explodinggradients/ragas) metrics (faithfulness, answer
relevancy, context precision, context recall by default). It's independent of the
running API — you supply the question, the answer DocRAG produced, and the context
chunks it was grounded in, as a dataset file. A sample dataset ships at
`eval/datasets/sample_eval.jsonl` (questions about DocRAG's own architecture) so the
command below is runnable out of the box.

Install the optional extra first:

```bash
uv sync --extra eval
```

Dataset format — a JSON list, a JSON object with an `examples` key, or JSONL (one
object per line), each example shaped like:

```json
{
  "question": "What is the refund window?",
  "answer": "Refunds must be requested within 30 days of purchase.",
  "contexts": ["Refund requests must be submitted within 30 days of purchase..."]
}
```

Run it:

```bash
uv run python -m eval.ragas_runner eval/datasets/sample_eval.jsonl --output results.json
```

RAGAS metrics are themselves LLM-judged. By default RAGAS uses OpenAI and needs
`OPENAI_API_KEY`; to keep scoring local, pass a LiteLLM model and local embeddings:
`--llm ollama_chat/qwen2.5 --embeddings fastembed`. A run in which every judge call
failed exits 1 instead of reporting all-NaN scores as a result.

`--metrics` accepts a comma-separated list to override the default four metrics.
`--validate-only` loads and shape-checks a dataset without running RAGAS (no LLM
calls, no `ragas`/`datasets` import) — this is what CI runs on every push to keep
the shipped sample dataset honest.

## Live retrieval harness

`eval/harness.py` drives the real pipeline against a labeled dataset. Unlike the
RAGAS runner it needs a running Qdrant with an ingested corpus (and, for `answer`
mode, an LLM). A labeled dataset row adds relevance labels to the RAGAS shape:

```json
{"question": "How does retrieval work?", "reference": "...", "relevant_filenames": ["hybrid.md"], "relevant_passages": ["fused with Reciprocal Rank Fusion"]}
```

`relevant_passages` is text the right chunk contains (whitespace- and case-insensitive),
resolved to chunk ids against the indexed corpus when the run starts — so chunk-level
labels survive chunking changes that would change every chunk id. A passage that is in
no chunk fails the run. (`relevant_chunk_ids` still works for fixed ids.)

`eval/corpus/` holds the documents the sample dataset is labeled against. Ingest them
into an empty collection, then score retrieval (hit@k, recall@k, MRR, nDCG@k — no LLM unless
query expansion is on) exactly as the API retrieves (`RagPipeline.retrieve`: rerank,
diversity filter, neighbour expansion), optionally gating against the committed baseline:

```bash
export QDRANT_COLLECTION=docrag_eval LITELLM_MODE=PRODUCTION   # see the note below
uv run python -m eval.harness ingest eval/corpus
uv run python -m eval.harness retrieval eval/datasets/retrieval_eval.sample.jsonl \
  --baseline eval/baselines/sample_reranked.json --max-regression 0.05   # gate
uv run python -m eval.harness retrieval eval/datasets/retrieval_eval.sample.jsonl \
  --arm sparse                                   # score one stage: fused, dense, sparse
```

A baseline records what it was measured with (arm, models, chunker version); the gate
refuses a baseline with other cutoffs, another question count or another arm instead of
passing on no evidence, and notes any setting that changed. A second, harder set lives in
`eval/corpus_handbook/` (15 policy documents sharing boilerplate, five of them
distractors — including an archived policy and a contractor handbook with conflicting
numbers) with `eval/datasets/handbook_eval.jsonl` (19 questions, passage-labeled) and
`eval/baselines/handbook_reranked.json`. It is scored with small chunks so each section
is its own chunk, which is also what CI runs:

```bash
export QDRANT_COLLECTION=eval_handbook LITELLM_MODE=PRODUCTION \
  CHUNK_SIZE_TOKENS=48 CHUNK_OVERLAP_TOKENS=8 MIN_SECTION_WORDS=0
uv run python -m eval.harness ingest eval/corpus_handbook
uv run python -m eval.harness retrieval eval/datasets/handbook_eval.jsonl \
  --baseline eval/baselines/handbook_reranked.json
```

Measured with the default models on macOS arm64, chunk hit@1 is 0.95 after rerank
against 0.74 for the fused list, 0.68 dense-only and 0.79 sparse-only. CI allows a drop
of 0.06, i.e. one question. The int8 reranker scores a little differently on x86-64 than on
arm64, so borderline questions can change places between a Mac and CI; a baseline's
fingerprint names the machine it is from. They are from arm64, except
`hard_reranked_448.json` and `makerspace_reranked_448.json`, which are from CI (x86-64: chunk
hit@1 0.62 and 0.86, against 0.65 to 0.69 and 0.92 on arm64). The small sample set still scores 1.0,
so it only catches breakage. `LITELLM_MODE=PRODUCTION` stops LiteLLM loading the repo's
`.env` on import (and `LITELLM_LOCAL_MODEL_COST_MAP=True`, set in the Docker image and the tests, stops it fetching its model price list from GitHub); run from a directory without a `.env` (or unset what it sets) so the
run uses exactly the settings you exported.

`answer` mode answers each question the way the API does (`RagPipeline.answer`: a
follow-up's `history` is condensed, retrieval, prompt fitting, generation, citations and
status) and writes rows the RAGAS runner consumes. Each row is saved as it finishes —
at a minute per answer on a local model a run is long — so `--resume` picks an
interrupted run up, and `--limit N` answers only the first N:

```bash
uv run python -m eval.harness answer eval/datasets/retrieval_eval.sample.jsonl --output answers.json
uv run python -m eval.ragas_runner answers.json
make eval-answer EVAL_DATASET=eval/datasets/followup_eval.jsonl EVAL_ARGS=--resume
make eval-retrieval      # handbook corpus vs its baseline, as CI runs it
make eval-retrieval-prod # default chunk size, ~675 passages with distractors, 3 sets; then multi-hop, multilingual
make eval-gates EVAL_JOBS=3 # the twelve sets a pull request has to pass, three at a time
make eval-ragas LLM=ollama_chat/qwen2.5
```

Targets that run several sets run all of them, whichever fail: each set says `ok` or
`FAILED` with its regressions, and its scores go to `eval-results/`. `EVAL_JOBS=3` runs three
at a time, for the same scores (about 12 cores and 4 GB; the default is one).

The Makefile targets index the handbook corpus into its own `eval_handbook` collection
with the settings its baseline was measured with (`EVAL_QDRANT_URL`, default
`http://127.0.0.1:6333`). `eval-retrieval-prod` measures what users get instead: the
default chunk size, with the handbook, the makerspace corpus and long distractor documents
(the project's own docs at a pinned commit, `eval/distractors.py`) in one `eval_prod`
collection, rebuilt each run. Its `hard_eval.jsonl` set (colloquial wording, archived
versions, questions about the past) is where retrieval changes show; the 48-token sets
are saturated. A row's `answer_contains` (any of a few ways of stating the fact:
`["sixty euros", "60 euros"]`) scores `fact_hit_rate` without a judge model.

`answer` mode also prints how the answers went: `cited_relevant_rate` (an answer cited a
labeled document), `answered_rate`, `uncited_rate`, `fact_hit_rate`, `error_rate` (a
question the pipeline failed on is kept as an error row, not the end of the run) and, for rows marked
`expect_no_context`, `refused_unanswerable_rate` (the answer said the documents don't
cover it). A row can carry a `history` (the earlier turns, as the UI sends them); it is
scored on the follow-up as the API rewrites it. `eval/datasets/followup_eval.jsonl` and
`unanswerable_eval.jsonl` are such sets for the handbook corpus.

With `FEEDBACK_ENABLED`, the answer ratings people give can seed a dataset of your own
questions. `from-feedback` reads the feedback store (or a backup zip) and writes each
thumbs-up answer's question labeled with the documents it cited; thumbs-down questions go
to a review file, to label by hand, since a bad rating says the answer was wrong but not
which documents were right. Only the latest rating of a question counts, and ratings of a
single citation are skipped. The output is validated like `validate` before it is kept:

```bash
uv run python -m eval.harness from-feedback --store data/feedback.db \
  --output eval/datasets/from_feedback.jsonl --review review.jsonl
# or from a backup: --export docrag-backup.zip
```

A comparison has more than one fact to state: `answer_contains_all` lists one group per
side (`[["sixty euros", "60 euros"], ["forty-five euros", "45 euros"]]`), and the answer
must state one of each. `eval/datasets/compare_eval.jsonl` is such a set.

Two runs of the same command compare question by question — every question that got
better or worse, with what moved — and a run becomes one HTML page (with RAGAS scores
and a diff against a base run when given):

```bash
uv run python -m eval.harness diff before.json after.json [--fail-on-regression]
uv run python -m eval.harness report answers.json --ragas ragas.json --diff before.json \
  --output report.html
make eval-diff BEFORE=old-answers.json AFTER=eval-answers.json
make eval-report         # eval-answers.json (+ eval-ragas.json) as eval-report.html
```

Retrieval runs also record each question's latency and p50/p95 (shown by `diff` and
`report`, never judged: it depends on the machine). `make eval-mixed` runs the handbook
questions over `eval/corpus_mixed`, the handbook with six documents rendered as PDF,
DOCX, HTML, ODT, PPTX and XLSX (`uv run python -m eval.make_mixed_corpus` regenerates
it; `--check` says whether the committed copy still reads as a fresh build), against its
own baseline: what a parser loses shows up next to the Markdown run, and a run over
several formats breaks its scores down by format (`by_format`, in `report` and `diff`).
CI runs it too. `make eval-shapes` asks 20 questions whose answers are in a row of a long
Markdown table, in YAML, source code, a log or a code block (`eval/corpus_shapes`, at the
default passage size), and CI runs that as well. A corpus can say when its documents were uploaded with a
`.uploaded_at.json` (`{"policy.md": "2021-03-01"}`): `eval/corpus_recency` and
`recency_eval.jsonl` (superseded policy versions) and `recency_history_eval.jsonl`
(questions about the older versions) measure `RECENCY_BOOST_WEIGHT`, and
`recency_current_eval.jsonl` those that name this year or a later one. The harness always
runs as on `EVAL_DAY`, so what counts as an earlier year doesn't change with the calendar.

Structured extraction has a set of its own: `make eval-extraction` uploads three invented
documents longer than one prompt (`eval/corpus_extraction`) to a running server
(`EXTRACTION_SERVER`, started with `EXTRACTION_ENABLED=true`), asks for
each one's twenty fields in lists of 1, 5, 10 and 20
(`eval/datasets/extraction_fields.jsonl`), and reports how many values are
right, cited from the passage that states them, missed, or invented.

Spreadsheet calculations have one too: `make eval-calculation EVAL_ARGS="--provider openai
--parallel 4"` asks a running server (`SPREADSHEET_CALCULATIONS=true` and `RAW_DOCUMENT_DIR`)
47 questions over two lists, a workbook and a page of rules
(`eval/datasets/calculation_questions.jsonl`): 32 need a figure from every row, 15 must not
lead to a calculation. Run it with the setting off for the comparison.
`--dataset eval/datasets/calculation_ranks_questions.jsonl` asks 23 more about the same
files: 20 for a second or third place, the top few, a share or a difference, and 3 that only
sound like one.

`harness sweep DATASET --grid rerank_min_score=0.1,0.15,0.2 rerank_fallback_count=0,3` ranks
each question once and replays passage selection under every combination, printing hit@k
and the no-context rate per row and the `.env` lines of the best (`--rank-by`). `harness
generate --corpus DIR --count N` drafts labeled rows (one question per sampled passage,
asked of the configured LLM) and `harness from-queries` drafts rows from the query log
(only documents an answer cited become a label; an answer citing none goes to the review
file); review both before using them. `harness diff` gives a paired bootstrap interval per
metric, so a small move can be read as noise. Dataset rows may carry `filenames`/`tags`
to scope a question, and answer runs report `cited_chunk_precision` and
`unsupported_claims_mean`. `GET /traces/score-report?labels=feedback` builds the score
report from 👍/👎 ratings instead of the model's own refusals.

The metric math and the harness logic (ranking per arm, passage resolution, the
baseline checks) are unit-tested with fakes; the handbook eval runs for real in CI.

> **Upgrading?** The token-aware chunker changes chunk contents versus older word-based
> chunking. The vector space is unchanged, so old and new chunks stay mutually
> queryable and no re-ingest is *required* — but re-uploading documents is recommended
> so a corpus is chunked consistently. Re-uploading replaces a document's chunks
> automatically.

## Recorded answer evals (no LLM)

`harness answer --record replies.jsonl` keeps every model reply of a run, keyed by the
exact messages sent; `--replay replies.jsonl` answers each call from that file instead, so
everything around the model — the follow-up rewrite, prompt fitting, citation retry and
backfill, answer status and spans — runs for real with no LLM. CI replays the handbook,
follow-up, compare, unanswerable, chain and summary sets this way against `eval/baselines/answers_*.json`
(`--baseline`, `--max-regression`). A call whose passages merely moved (int8 reranker
scores differ slightly between CPUs) gets the reply recorded for the same question and
instructions; a changed question, rewrite or prompt is a miss, and that question an
error row: after an intended change, `make eval-record` (with
Ollama and qwen2.5, as recorded) records them again and rewrites the baselines; `make
eval-replay` runs them as CI does. Datasets can also say what an answer must not state
(`answer_excludes`), chain questions into a conversation (`chain`), or ask for a summary
(`task`). `harness calibrate DATASET…` reports the rerank bar that best separates
answerable questions from `expect_no_context` ones; `harness models RUN…` tables several
answer runs (facts, uncited, seconds, cost) — e.g. one per `--provider/--model`.
