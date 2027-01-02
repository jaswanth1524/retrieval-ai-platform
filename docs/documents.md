# Getting documents in

Folders, buckets and mailboxes kept in step, documents in other languages, and hidden Office content.

## Watched folder

With `WATCH_DIR` set, the API indexes that folder into the default workspace (or into
`WATCH_WORKSPACE`, with workspaces on; created at startup if it doesn't exist): on start and
then every `WATCH_INTERVAL_SECONDS` (30), new files and files modified since their document
was indexed go through the same queue as uploads (a full queue waits for the next pass).
Subfolders are included, dotfiles and unsupported types skipped; documents are stored by
file name, so two files with the same name are one document (the second is skipped and
logged). `WATCH_DELETE_MISSING=true` also deletes the document of a file removed from the
folder: only documents the watcher saw there, never other uploads. Some deletions are held
until you allow them, because a network drive that dropped looks the same: all of them while
the folder lists no files; those of a subfolder that is on another device now, became a
symbolic link or (for files last seen before a restart) is empty; and 10 or more
documents, if they are more than half of those seen, gone in one pass. `GET /watch`, the
corpus panel and `docrag watch` name them, `NOTIFY_URL` gets `watch_deletions_held`, and
"Show and delete…" in the documents panel, which names them and asks once more, or
`docrag watch --allow-deletions` lets the next pass delete the ones listed
(`POST /watch/scan` with `{"allow_deletions": true}`, and `names` for only some). A file the server
refuses (a bad name, a conflict) waits until it changes; one whose read or indexing job
fails is tried again after `WATCH_INTERVAL_SECONDS` × 2ⁿ, up to `WATCH_MAX_RETRIES` times
(`WATCH_RETRY_MAX_SECONDS` at most between tries). `GET /watch` reports the last pass
(files, problems, what is retrying or gave up), `POST /watch/scan` (full key) runs one now
and tries again the files given up on because Qdrant, the embedding model or the disk
failed, and the corpus panel shows both. A file only touched is not re-embedded. With Compose, mount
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
only when they are gone from a complete listing (10 or more, if more than half, wait to
be allowed as above). `GET /watch` and the corpus panel show
the bucket as `s3://bucket/prefix`. Use `S3_ADDRESSING=virtual` for a service that wants
`https://bucket.endpoint/key`. Hidden objects and `~$` lock files are skipped, and a key
no document can be named after (a leading space; with `S3_KEEP_PATHS`, `a//b.pdf`) is
listed in `GET /watch`'s problems and left alone, without holding up the rest. When the
service refuses the listing, `GET /watch` shows its own error (`AccessDenied`,
`RequestTimeTooSkewed`: this server's clock is wrong) and what to do about it, as
`docrag doctor` does when it lists the bucket once.

## A mailbox

The same, for one folder of a mailbox over IMAP: each message becomes a document (`.eml`,
named after its subject and a short code), indexed into a workspace of its own.

```bash
IMAP_HOST=imap.example.com
IMAP_USER=docs@example.com
IMAP_PASSWORD=...            # an app password where the provider has them
IMAP_FOLDER=Invoices         # a folder a rule in the mailbox fills; INBOX by default
IMAP_WORKSPACE=mail          # needs WORKSPACES_ENABLED=true
INDEX_EMAIL_ATTACHMENTS=true # read the attached files too
```

- **Nothing in the mailbox changes.** Messages are only read: none is marked as read, moved
  or deleted.
- **Who reads it, who writes it.** Everyone who may use the workspace can read the mail:
  limit it in `API_KEYS_FILE` (`docrag doctor` warns when everyone can). And anyone who can
  write to the address puts text into the index, which answers may then cite: watch a folder
  filled by a rule (known senders), not a whole inbox.
- **What is indexed.** Messages that came in the last `IMAP_SINCE_DAYS` (90; 0 for all), the
  newest 50,000 at most, looked for every `IMAP_INTERVAL_SECONDS` (300). A document stays when
  its message gets older than that, and when it is deleted from the mailbox, unless
  `IMAP_DELETE_MISSING=true`. A document deleted in DocRAG comes back at the next restart
  while its message is in the folder.
- **Encrypted**, with the server's certificate checked: `IMAP_SECURITY=tls` (port 993) or
  `starttls` (143, in `IMAP_PORT`). `none` sends the password in clear: a trusted network
  alone. For a certificate of your own authority, name its file in `SSL_CERT_FILE`.
- **When it can't sign in**, `GET /watch`, the corpus panel and `docrag doctor` say why,
  without the account. It tries again ever later (up to an hour), as repeated refusals lock
  accounts; a restart tries at once.

Providers, by their own pages (January 2027). None was tried with a real account:

| | Password over IMAP | Server |
|---|---|---|
| Gmail | an [app password](https://support.google.com/accounts/answer/185833), which needs 2-Step Verification; a work or school account may not offer them | `imap.gmail.com` |
| iCloud Mail | an [app-specific password](https://support.apple.com/en-me/102525); the user is usually the name before the @ | `imap.mail.me.com` |
| Fastmail | an [app password](https://www.fastmail.com/help/articles/1500000278342); not on Basic plans | `imap.fastmail.com` |
| Yahoo Mail | an [app password](https://help.yahoo.com/kb/SLN4075.html) | `imap.mail.yahoo.com` |
| Microsoft 365, Outlook.com | none: [Exchange Online](https://learn.microsoft.com/en-us/exchange/clients-and-mobile-in-exchange-online/deprecation-of-basic-authentication-exchange-online) and Outlook.com need OAuth, which DocRAG doesn't do. Forward the mail to another mailbox, or save it into a watched folder | |
| Your own server (Dovecot, ...) | the account's password | yours |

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

## Email attachments

`INDEX_EMAIL_ATTACHMENTS=true` reads the files attached to an `.eml`, `.msg` or `.mbox`
message, and the messages forwarded in it, as part of that email: a citation names the
email, the attachment's page and a section such as `invoice.pdf › Totals`. Deleting,
re-uploading, syncing or exporting the email takes them along. Any type DocRAG reads on its
own is read; pictures shown in the message, signatures and archives are not. At most 20
attachments per message, two levels of forwarding and `MAX_UPLOAD_BYTES` in total. One that
can't be read is named in the upload's warnings and the rest is indexed.

Off (the default), the upload's result says how many were left out. Turning it on lists the
emails already indexed as out of date; `docrag reindex --stale` reads them again.

## Tables in Markdown, and code

Every row of a Markdown table is indexed with its column names
(`| Part: Vacuum pump; Supplier: Brightline`), as the rows of web pages and spreadsheets
are, so a passage from the middle of a long table says what its figures are. A table needs
the line of dashes under its header. Tables inside a code block are left as they are.

Source code, configuration files, logs, notebook cells and the code blocks in Markdown keep
their lines and indentation. A passage starts and ends at a line, and a citation quotes the
line it rests on. Only a line longer than a whole passage is cut.

## When a file type is read differently after an upgrade

Only documents of that type are marked as out of date in the documents panel; everything
else stays as it is. `docrag reindex --stale` updates them
from their stored originals (`RAW_DOCUMENT_DIR`); without originals, upload them again.

A stored original that is older than what is indexed (originals were off when the document
last changed) is never re-indexed, because that would bring the old text back: the
request answers 409, and `docrag reindex --stale` and `docrag check` name such documents.
Upload the current file again.

## Renaming a document

`docrag rename OLD NEW`, the pencil on a document's card, or `POST /documents/{name}/rename`
(`{"new_name": "..."}`) gives a document another name or folder. It needs the stored original
(`RAW_DOCUMENT_DIR`): a document's name is part of what is searched, so it is indexed again
under the new name and the old one is deleted last. If that is interrupted, both are there;
delete the one you don't want.

Its tags, upload time, source address, earlier versions, and place in scheduled questions and registers come along.
The file type can't change, nor can only the letter case (rename it twice for that). A
document from a watched folder is renamed there instead. Earlier answers keep citing the old
name, and those citations no longer open; a conversation limited to the old name says it
isn't found.

## Hidden Office content

**Hidden Office content** (hidden XLSX sheets, rows and columns, DOCX and RTF hidden text, hidden
PPTX slides, and their OpenDocument counterparts) is left out of the index, and the parse
says how much; `INDEX_HIDDEN_CONTENT=true` keeps it. A document indexed before this keeps
its hidden text until it is re-indexed (`docrag reindex NAME`). Struck-out text (Word,
PowerPoint, HTML, RTF, OpenDocument) is treated the same way: "~~500~~ 600 EUR" is indexed
as "600 EUR", and the parse says that something was left out.

## Calculating over a spreadsheet

`POST /documents/{name}/calculate` works a figure out over every row of a sheet, with no
model and no search:

```bash
curl -X POST localhost:8000/documents/sales.xlsx/calculate -H 'Content-Type: application/json' \
  -d '{"operation": "sum", "column": "Q1", "group_by": "Region",
       "filters": [{"column": "Status", "test": "equals", "value": "Paid"}]}'
```

Or `docrag calculate sales.xlsx sum Q1 --by Region --where "Status=Paid"`.


- `operation`: `sum`, `average`, `median`, `min`, `max`, `range` (the highest less
  the lowest), `count` (which needs no `column`) or `count_distinct`: how many different
  values the column holds, whatever their capitals, spaces and hyphens; empty cells aren't
  counted.
- `group_by`: one result for each value of that column, the largest first. With
  `group_by_period` (`month`, `quarter` or `year`; `--per` in the CLI) a column of dates is
  grouped by "2026-03", "2026-Q1" or "2026"; rows without a date are the group "(no date)".
- `filters` (at most 5, all must hold): `equals`, `not_equals`, `contains`, `greater`,
  `greater_or_equal`, `less`, `less_or_equal`. Dates are written `2026-03-01` in the
  request; the sheet may also have `31/12/2026`, `31.12.2026` or a month's name
  (`3 March 2026`, `March 3, 2026`, `03-Mar-2026`, also in German, French, Spanish and five
  other languages). A day includes its times. `03-Mar-26` is read only when the column's
  other dates say of which century it is.
- `sheet` may be left out when only one sheet has the columns.

The rows are the ones that are indexed: the same header row, no hidden rows or columns. A
row that is itself a total is left out (`total_rows`): one named after a value above it
("North Total"), or a "Total" that ends the table or adds up the rows above it. Elsewhere
the word is a value like any other. A row the table ends with that says its average, median,
largest, smallest or count is left out too, when every figure in it is right and no total
beside it counts it in. (A rating called "Average" that happens to hold the average of three
or more rows above it is taken for one, `total_rows` says a row was left out; a single `Max`
or `Min` row with no total beside it is read as a name, and added in.) A "Source: …" line under the table is left out too. An
ODS or Excel sheet's numbers are the ones stored, not rounded as shown. Cells without a number are skipped and
counted (`rows_skipped`). The value comes back with its unit and English separators
(`€1,234.50`), whichever way the sheet writes its numbers. It refuses, and says why, when a
column mixes currencies or two ways of writing numbers, when nothing in a text file says
whether `1.234` is a thousand or a decimal, or when a column holds formulas saved without
their value. It needs the stored originals (`RAW_DOCUMENT_DIR`).

**Two tables on one sheet.** An Excel sheet's second table is read under its own column names
when Excel says where it is ("Format as table") or when it starts after a blank row with a
row of names, for sure where both rows of names are bold; it is then called "Data (rows 5-6)". Where only the blank row and the look of
the cells tell the tables apart, and in ODS, CSV and TSV files, no figure is given: put each
table on a sheet of its own. Notes, a source or a total after a blank row are no table. Two
tables that hold words only are not told apart.

Four more fields ask for more than one plain figure:

| Asked | Request | `docrag calculate orders.csv ...` |
|---|---|---|
| The third largest order | `max`, `"top": 3, "nth": true` | `max Amount --top 3 --nth` |
| The five smallest orders | `min`, `"bottom": 5` | `min Amount --bottom 5` |
| The total (or `average`) of the three largest | `sum`, `"top": 3` | `sum Amount --top 3` |
| The two customers who bought the most | `sum`, `"group_by": "Customer", "top": 2` | `sum Amount --by Customer --top 2` |
| How much of all revenue is the North's | `sum`, filter Region=North, `"share_of": []` | `sum Amount --where "Region=North" --share` |
| How many of the West's orders are open | `count`, filters Region=West and Status=Open, `"share_of"`: the first | `count --where "Status=Open" --of "Region=West"` |
| How much more East sold than West | `sum`, `"group_by": "Region", "difference": ["East", "West"]` | `sum Amount --by Region --difference East West` |
| How far the highest and the lowest are apart | `range` | `range Amount` |

Rows and groups that share the last one's value are counted in `tied`, and `text` says the
result in words. A share is refused when an amount is below zero.
