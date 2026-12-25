# Getting documents in

Folders and buckets kept in step, documents in other languages, and hidden Office content.

## Watched folder

With `WATCH_DIR` set, the API indexes that folder into the default workspace (or into
`WATCH_WORKSPACE`, with workspaces on; created at startup if it doesn't exist): on start and
then every `WATCH_INTERVAL_SECONDS` (30), new files and files modified since their document
was indexed go through the same queue as uploads (a full queue waits for the next pass).
Subfolders are included, dotfiles and unsupported types skipped; documents are stored by
file name, so two files with the same name are one document (the second is skipped and
logged). `WATCH_DELETE_MISSING=true` also deletes the document of a file removed from the
folder — only documents the watcher saw there, never other uploads. A file the server
refuses (a bad name, a conflict) waits until it changes; one whose read or indexing job
fails is tried again after `WATCH_INTERVAL_SECONDS` × 2ⁿ, up to `WATCH_MAX_RETRIES` times
(`WATCH_RETRY_MAX_SECONDS` at most between tries). `GET /watch` reports the last pass
(files, problems, what is retrying or gave up), `POST /watch/scan` (full key) runs one now,
and the corpus panel shows both. A file only touched is not re-embedded. With Compose, mount
the folder read-only and point `WATCH_DIR` at it (see the commented line in
`docker-compose.yml`). More folders, each into its own workspace:
`WATCH_DIRS="/srv/hr=>hr;/srv/legal=>legal"` (the same folder twice, one inside
another, or two folders into one workspace stops startup); `GET /watch` lists each under
`folders`. A folder can have its own patterns after a `|`:
`/srv/legal=>legal|include=*.pdf,*.docx|exclude=drafts/*`. `WATCH_KEEP_PATHS=true`
names each document by its path under the folder (`reports/2024/q1.pdf`), so same-named
files in different subfolders are all indexed (`docrag sync --keep-paths` and the zip
upload's "keep folder names" do the same).

## An S3-compatible bucket

The same, for a bucket (AWS S3, MinIO, Cloudflare R2, SeaweedFS): set `S3_BUCKET`,
`S3_ENDPOINT` (`https://s3.eu-west-1.amazonaws.com`, or `http://minio:9000` with
`S3_ALLOW_HTTP=true` on a trusted network), `S3_ACCESS_KEY_ID` and `S3_SECRET_ACCESS_KEY`
(a key that can list and read the bucket, nothing more), and optionally `S3_PREFIX`,
`S3_WORKSPACE`, `S3_INCLUDE`/`S3_EXCLUDE` (a folder's name leaves out everything in it)
and `S3_DELETE_MISSING`. Objects are named by
their key below the prefix (`reports/q1.pdf`; `S3_KEEP_PATHS=false` for the last part
only), listed every `S3_INTERVAL_SECONDS` (300) and handled as watched files are: read
once unchanged across two listings, re-indexed when they change, retried, and deleted
only when they are gone from a complete listing. `GET /watch` and the corpus panel show
the bucket as `s3://bucket/prefix`. Use `S3_ADDRESSING=virtual` for a service that wants
`https://bucket.endpoint/key`. Hidden objects and `~$` lock files are skipped, and a key
no document can be named after (a leading space; with `S3_KEEP_PATHS`, `a//b.pdf`) is
listed in `GET /watch`'s problems and left alone. `docrag doctor` lists the bucket once
and says what is wrong when it can't (a wrong secret, region or bucket name).

## Multilingual documents

The defaults are English-first: `BAAI/bge-small-en-v1.5` for dense retrieval and English
stemming for BM25 (the jina reranker is multilingual already). For a corpus in other
languages, switch both — a new vector space, so set a new `EMBEDDING_MODEL_TAG` and
re-index (download a backup, delete every document, restore it):

| Setting | Light (~50 languages) | Stronger (~100 languages, 2.2 GB) |
|---|---|---|
| `DENSE_EMBEDDING_MODEL` | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | `intfloat/multilingual-e5-large` |
| `QDRANT_DENSE_VECTOR_SIZE` | `384` | `1024` |
| `DENSE_QUERY_INSTRUCTION` | empty | `query: ` |
| `DENSE_PASSAGE_PREFIX` | empty | `passage: ` |
| `EMBEDDING_MODEL_TAG` | e.g. `fastembed:paraphrase-multilingual-MiniLM-L12-v2` | e.g. `fastembed:multilingual-e5-large` |
| `CHUNK_SIZE_TOKENS` | `112` | default (`448`) |
| `CHUNK_OVERLAP_TOKENS` | `24` | default (`100`) |

The light model reads only the first 128 tokens of a passage. With the default 448 the
rest of each passage is left out of its vector and only BM25 finds it (the server warns
about it at startup). On the small set below, whose documents are shorter than that
limit, 112 found the right document first for 33 of 36 questions and 448 for 34.

Set `SPARSE_LANGUAGE` to the corpus's main language (`german`, `french`, `spanish`,
`italian`, `dutch`, …) for BM25's stemmer. The collection records the dense model, the
sparse language and the passage prefix, and refuses questions and uploads that would mix
them with another setup. The evaluation baselines are English. To measure a multilingual
setup, `eval/corpus_multilingual/` and `eval/datasets/multilingual_eval.jsonl` are a
small Spanish/German/French starting point (with an archived distractor and English
questions about the non-English documents): `python -m eval.harness ingest
eval/corpus_multilingual`, then `python -m eval.harness retrieval
eval/datasets/multilingual_eval.jsonl`. Its baseline is
`eval/baselines/multilingual_reranked_448.json` (`make eval-retrieval-prod`); measure on
your own documents too before relying on it.

## Hidden Office content

**Hidden Office content** (hidden XLSX sheets, rows and columns, DOCX hidden text, hidden
PPTX slides, and their OpenDocument counterparts) is left out of the index, and the parse
says how much; `INDEX_HIDDEN_CONTENT=true` keeps it. A document indexed before this keeps
its hidden text until it is re-indexed (`docrag reindex NAME`).
