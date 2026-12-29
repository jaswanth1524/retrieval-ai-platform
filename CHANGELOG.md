# Changelog

Every entry says whether existing documents need attention after upgrading:

- **Re-index**: documents must be re-uploaded or re-indexed to get the change.
- **Recommended**: it applies to new uploads; re-indexing brings old ones in line.
- **None**: it applies to the existing corpus as is.

The version is `version` in `pyproject.toml` (served as the API's OpenAPI version).

## Unreleased

Pass 19: maintenance, plus two small fixes found checking it with gpt-5-mini and
gpt-4o-mini — no change to retrieval or stored data. **Re-index: none.**

### Changed
- `GET /health/ready` declares its response (`ReadinessResponse`, 200 and 503) in the
  OpenAPI document; it used to show an empty schema. The response itself is unchanged.

### Fixed
- A cut-off answer continued (Continue, `AUTO_CONTINUE_MAX`) right at a Markdown marker
  is joined without a space there: "**Security Policy:" and "**" became
  "**Security Policy: **", which showed the asterisks as text.
- The answer eval reads a non-breaking hyphen (U+2010/2011/2012, which gpt-5-mini
  writes in "forty‑five") as "-" in `answer_contains` and `answer_excludes`: such an
  answer missed "twenty-eight", and one stating an excluded "forty-five euros" passed.

Pass 20: fixes from a whole-codebase review, then features. **Re-index: recommended**
only for Office files with hidden sheets, hidden text or hidden slides (they are now
left out; see `INDEX_HIDDEN_CONTENT`); nothing else changes stored data.

### Changed (pass 20)
- Hidden Office content is no longer indexed: hidden and very hidden XLSX sheets, DOCX
  text formatted hidden, hidden PPTX slides (as hidden HTML elements already were).
  `INDEX_HIDDEN_CONTENT=true` keeps it. A document already indexed keeps its hidden text
  until it is re-indexed (`POST /documents/{name}/reindex`, `docrag reindex NAME`).
- The compose file sizes the API's `/tmp` (`API_TMP_SIZE`, default 2g). An upload bigger
  than the room left there is refused with a 507 before it is read; before, one big
  enough took the container's memory. Raise `API_TMP_SIZE` (and `API_MEM_LIMIT`) to
  import a bigger backup or migration bundle.
- Wrong API keys are limited to `FAILED_KEY_ATTEMPTS_PER_MINUTE` (30) per client even
  with `RATE_LIMIT_PER_MINUTE` off; past it, 429.
- A server whose default provider can't be used (`LLM_PROVIDER=openai` with no
  `OPENAI_API_KEY`) answers questions with a 503 at once, before any search; it was a
  400 after the search and rerank.
- An uploaded migration bundle (`POST /admin/migrate/import`) and the backups inside it
  get the upload caps (entries, manifest size); the bundle holds at most 4096 entries.
- A scheduled backup holding no documents, or under half of a dozen or more, where the
  one before held them, is reported as failed (once), and pruning always keeps the newest
  backup that held documents.
- Continue shows the answer as it was, with "continuing the answer…", until the joined
  answer arrives: the raw pieces ("butbusiness") no longer flash, on any answer.

### Added (pass 20)
- `POST /questions/verify`, `docrag verify FILE|-` and the MCP tool `verify_text`: a
  text checked against the documents sentence by sentence, with no LLM — the passage
  and words that support each sentence, or that a passage states other numbers, or that
  none does.
- `answer_status` `empty_scope`: the question's `filenames` or `tags` match no indexed
  document (a typo'd name), instead of "the documents don't cover it".
- `retrieval_query` ("Searched as") on the sync `/questions` response, and in the CLI's
  and MCP's notes; `retrieval_query` and `scope` on `GET /query-log` rows.
- Notifications `index_lost`, `import_failed` and `import_finished`. At startup a
  workspace whose index is empty while its originals are kept is reported, and with
  `AUTO_REBUILD_LOST_INDEX=true` rebuilt from them.
- `BACKUP_COPY_COMMAND` (+ `BACKUP_COPY_TIMEOUT_SECONDS`): a command run on each new
  backup, with its path, to copy it off the disk; a failed copy fails the backup.
- `folder` on `POST /documents/from-url` and `/documents/from-sitemap`, and
  `docrag add-url --folder`: documents named `<folder>/<name>`.
- MCP `list_documents` pages (`limit`, `cursor`, `prefix`, `tag`); `add_note` takes
  `replace` and no longer replaces an existing document without it.
- UI: removable scope chips above the question box; Up in an empty box brings the last
  question back; a question sent while the server is unreachable goes once it is back;
  conversations removed to make room for an import go to Recently deleted.
- A backup export includes stored originals that have no indexed document (marked
  `not_indexed`), so a backup taken after the index was lost still holds them.
- Continue works on a stopped or broken-off answer too (its trace now keeps the
  prompt), not only one cut off at the output limit.
- The "not in the documents" answer is written in `ANSWER_LANGUAGE` when it names one of
  12 common languages (German, French, Spanish, Italian, Portuguese, Dutch, Polish,
  Swedish, Japanese, Chinese, Korean, Hindi; by English or native name).
- `POST /admin/migrate/export` writes the bundle in the background (follow it with
  `GET /documents/imports/{id}`, download it once from `GET
  /admin/migrate/export/{id}`); `docrag migrate pack FILE --background`.
- UI: the source viewer can dock beside the conversation on wide windows ("Dock
  beside"; kept per browser); a reminder now and then to export the chat history,
  which lives only in this browser.
- The settings check notes when the temp directory can't hold the largest import or
  migration bundle allowed, and warns when its path is too long for the parser's Unix
  socket (every upload then failed with "AF_UNIX path too long").

### Fixed (pass 20)
- A background restore could overwrite a document uploaded while it waited for room;
  a stale re-index could put an original's old text back over a newer upload.
- The zip entry cap could be bypassed with a zip64 record that zipfile reads.
- Continue checked numbers and citations without the neighbour text the prompt had
  (false "unsupported numbers"); a client leaving while a Continue waited for the model
  was logged as an unexpected error.
- An answer the cache already held got a 429 when every question slot was busy, and so
  did a question identical to one being answered: the run is now claimed as its
  question is admitted, and identical questions sent at the same moment wait for its
  answer without a slot (one that ends with no answer is a 429).
- `POST /questions/verify` stops when its client leaves (499), freeing its slot.
- A migration bundle uploaded without `IMPORT_SPOOL_DIR` is no longer copied a second
  time into the same temp directory; the backups inside a bundle may hold up to
  `MAX_MIGRATE_MEMBERS` (1,000,000) entries, not an upload's 200,000.
- A source header the model echoes inside a sentence ("[ [1] filename=…; page=1 ]") is
  cut back to its `[1]`: it showed in the answer, and its "page=1" was flagged as an
  unsupported number.
- A scheduled backup reads the index as it is (not a cached listing that still showed a
  wiped collection), and its drop check counts documents with their originals.
- A re-index admitted before an upload but applied first no longer makes that upload
  fail as superseded.
- A failed Regenerate keeps the answer it was to replace, with why, instead of a second
  copy of the question and an error row.
- Earlier answers sent as history lost every bracketed number ("the Policy [2024]"),
  not only their citations.
- Answer baselines are refused when the run's setup differs (another model, `--limit`,
  `max_context_chunks`), as retrieval baselines are; the replay gate also holds
  `unsupported_numbers_mean`, `unsupported_claims_mean`, `truncated_rate`,
  `prompt_cut_rate` and `cited_chunk_precision`. RAGAS contexts are the passages as
  the prompt gave them; `harness from-queries` sends follow-ups and scoped questions to
  review.
- Consistency repair treats an index with no document as lost, whatever the corpus
  size; MCP `add_note` retries a full queue and reports an unreachable server.
- Migrated workspace settings are validated; the migrate export's temporary file is
  removed even when the download breaks off; one archive download from a URL at a time;
  temp files left in the originals store's subfolders are swept; `docrag sync` keeps its
  own tag on a document with many tags.
- UI: passage links to documents in folders open; Regenerate and Ask again keep a saved
  answer's note; Ask again from Needs review keeps a summary's task and a question's
  narrowing; a reload during Continue keeps the answer as it was; restoring an earlier
  version drops the replaced answer's warnings; two tabs no longer overwrite each
  other's history in IndexedDB; Undo of a delete brings back the unsent draft; a stopped
  Regenerate leaves no second copy of its question.

Pass 21: fixes from another whole-codebase review, then features. **Re-index:
recommended** only for ODT/ODS/ODP files with hidden text, sheets or slides and XLSX
files with hidden rows or columns (now left out, as pass 20 did for the other Office
hidden content); run `docrag reindex NAME` (or re-index all) to drop it from documents
already indexed. Nothing else changes stored data.

### Added (pass 21)
- **Answer self-check** (`ANSWER_SELF_CHECK`, on): each answer's sentences checked
  against the passages they cite — no LLM call, no search — as `verification` on
  `/questions` and the stream's `done`. The UI lists the sentences no cited passage
  backs, or that state numbers the passages don't.
- `POST /questions/recheck`: a saved answer and the passages it cited against the
  documents now — each passage unchanged, changed or deleted, and each sentence still
  backed (a changed document is searched for it). A **Recheck** button in Saved answers.
- `POST /admin/calibrate`: the workspace's suggested `RERANK_MIN_SCORE` from its own
  traces (the score report's), written into its settings with `apply`;
  `docrag traces report --apply [--labels feedback]`.
- `POST /questions/batch` (up to 20 questions, one scope, one question slot; a failing
  one doesn't stop the rest) and `docrag ask --questions FILE`.
- `POST /backups/{name}/drill`: a restore rehearsed — a sample of a stored backup's
  originals (or all) read, parsed and chunked with this server's parsers, nothing
  indexed; `docrag backup drill NAME [--sample N]`.
- `POST /backups/{name}/restore?only=NAME` (repeatable) restores just those documents;
  `docrag backup restore NAME --only NAME`.
- `docrag dedupe [--delete]`: the documents holding identical bytes, and deleting the
  copies (the listing's `duplicate_groups`).
- A background migration bundle (`GET /admin/migrate/export/{id}`) can be resumed with a
  `Range` request and carries `X-Content-SHA256`; `docrag migrate pack --background`
  resumes a cut download and checks it.
- `POST /documents/from-sitemap` takes `dry_run`: the pages, each new, to check or
  unchanged, with nothing fetched; `docrag add-url --sitemap --dry-run`.
- MCP: `index_status` (readiness, documents, last backup, failing jobs, imports);
  with `--allow-writes`, `tag_document` and `delete_document` (the name repeated in
  `confirm_filename`).
- UI: other tabs pick up a conversation saved here at once (`BroadcastChannel`), even an
  older one only IndexedDB holds; leaving or reloading while an answer is written (or a
  question waits to be sent) asks first; **Select** in the conversation list deletes
  (one Undo), pins or labels several at once; **Templates** in the composer keep
  questions to start from, the first `{blank}` selected when one is put back; the
  document viewer goes **back and forward** through the passages opened.
- `/questions/verify` says `empty_scope` when the files or tags asked for match no
  document, instead of marking every sentence unsupported.
- `QUERY_DECOMPOSITION_ENABLED` (off): a question asking about several things ("the
  leave, expense and IT policies") is split into standalone parts by one LLM call, each
  part searched and reranked on its own, their passages taken in turn so the prompt
  covers every part. Scored against the whole question, the cross-encoder ranked one
  topic's passages under the bar ("not covered"). Only questions that look compound
  (and, a comma, versus, compare, both, between) make the call. Measured on a new set
  of 12 compound questions (`eval/datasets/compound_eval.jsonl`): every fact answered
  8/12 → 11/12 with gpt-5-mini, 9/12 → 10/12 with qwen2.5 (answered 10/12 → 12/12);
  the handbook, compare, follow-up and unanswerable sets unchanged; about 5 s more per
  compound question on qwen2.5. Off until it is turned on.
- `GET /documents/duplicates`: the groups of documents holding identical bytes, each with
  its size, and how many copies deleting them would remove (`docrag dedupe` reads it).
- The sentences the self-check flags are also marked where they stand in the answer
  (a wavy underline), not only listed under it.
- The score report's "Use it for this workspace" goes through `POST /admin/calibrate`:
  the bar applied is the server's suggestion from the same labels.

### Fixed (pass 21)
- Questions waiting for an identical one being answered got a 429 when that one failed
  or wasn't kept, though slots were free: they now take a slot and answer it (one of
  them; the others follow it). Requests waiting that way are capped (4 per question
  slot): a burst of one question behind a slow local model held every request thread.
- A full server answered 429 a second late to questions that couldn't wait for an
  identical run (Regenerate, follow-ups); an answer stored just before admission was run
  again; a lookup that raised after the slot was taken kept it.
- Continue checks the answer's provider (allowed, configured) before the stream starts:
  400 or 503, not an error frame after the sources.
- The stream's "nothing found" `done` carries `weak_matches` and `retrieval_query`, as
  the sync answer does. The sync route continues a cut-off answer as the stream does
  (`AUTO_CONTINUE_MAX`).
- Declines written in Dutch, Polish, Swedish, Japanese, Chinese, Korean or Hindi are
  recognised (no citation retry for them); English is unchanged.
- The eval counts `empty_scope` as a refusal, records `conversation_max_history_messages`
  and `auto_continue_max` in the answer fingerprint, and warns about a baseline with none.
- The zip guard read the zip64 record only where its locator pointed; Python 3.12's
  `zipfile` reads the one right before the locator — a crafted zip claiming millions of
  entries got past the cap. Both are read now.
- `docrag migrate pack --background` failed with a 404 under a workspace. A background
  bundle is kept until it is downloaded whole (a cut download used to delete it), only
  the newest is kept, and it is removed after a day even on an idle server.
- An import waiting behind another reads `waiting` (it said `running`), and can be
  cancelled there; a migration export no longer reports a workspace count as queued.
- A failed `BACKUP_COPY_COMMAND` is tried again on later passes; one past its timeout is
  stopped with every process it started.
- The lost-index check runs every 15 minutes, not only at startup; the notification goes
  out before an automatic rebuild starts; one workspace's error no longer skips the rest.
- A background `/import` no longer copies the upload a second time (it needed room for
  two), nor leaves its copy behind on an error. A zip from a URL is accepted while the
  indexing queue is full (it waits for room as it goes).
- Hidden content in ODT, ODS and ODP files, and hidden XLSX rows and columns, is left out
  like the rest (`INDEX_HIDDEN_CONTENT`), and the parse warns how much was.
- UI: keyboard shortcuts work with the viewer docked; the snapshot saved during a stream
  merges with other tabs' history (it overwrote it), and a save whose merge fails writes
  nothing; a stopped or failed Continue keeps a rating, save or note made meanwhile, and
  the first part's usage when the rest reports none; the background notice says stopped
  or failed after a Continue or Regenerate; an import's "make room" never pushes earlier
  deletes out of Recently deleted and says how many removals are recoverable; focus stays
  on Dock/Undock and moves to the next scope chip; many tags show as a count; a send
  queued offline is dropped when the workspace changes; a document's source address is a
  link only when it is http(s).
- An answer the model had finished, followed by a failure in a later step (the citation
  retry, storing the trace, the client leaving), was offered to Continue as if cut off,
  and Continue appended to a whole answer. Its error trace no longer keeps the prompt.
- A passage link (`#d=…`) opened before the server answered (a key still to enter, the
  app starting) waits for it instead of opening a viewer whose fetch failed.
- Found testing with OpenAI: a continued answer cut just after a word with a comma
  ("… Furthermore,") read "Furthermore, Furthermore," — a repeated word ending in a
  comma, colon or semicolon is joined once now; and the self-check flagged a sentence
  saying the documents don't cover part of the question ("… no information on the
  expense policy") as unsupported — such a sentence is `no_claim`.
- With the self-check on, an answer could read "2 cited sentences match nothing in the
  passages it cites" while the self-check backed every sentence (the older count reads
  the cited passage alone; the self-check reads it with the neighbouring text the model
  was shown). The self-check's list now stands in for those counts.
- On a phone, an answer's source rows pushed "↻ without" past the edge once a section
  name wrapped: the buttons drop below the source instead.
- On a phone (390 px) with workspaces on, the conversation header ran 45 px past the
  edge and cut off the Reader/Engineer switch: its labels are short there ("Read",
  "Eng"; full names kept for assistive technology) and its controls tighter.

Pass 22: fixes from a third whole-codebase review, then features. **Re-index:
recommended** only for ODT/ODP files with hidden text in tables, slide frames or
named styles, ODS files with filtered rows, and XLSX files whose rows carry no number
(that hidden content is now left out, as pass 21 meant); run `docrag reindex NAME` (or
re-index all). Nothing else changes stored data.

### Added (pass 22)
- **Background batches**: `POST /questions/batch/jobs` answers a batch on the server's
  own thread, each question waiting for a slot instead of failing with a 429; `GET
  /questions/batch/jobs/{id}` reads the answers so far (again after a dropped
  connection), `POST …/cancel` stops before the next question. `docrag ask --questions
  FILE --background` follows one (Ctrl-C cancels it); `docrag ask --batch ID` reads one
  already started.
- **Saved answers watched**: when a document a saved answer cites is uploaded again or
  deleted, those answers (up to 10) are rechecked and a notice says how many no longer
  hold, with a link to Saved answers.
- A sentence the self-check flags is a button: it opens the self-check at its own line.
- `BACKUP_DRILL_SAMPLE` (3): each scheduled backup has a few of its originals parsed and
  chunked right after it is written; a backup whose originals don't make documents fails
  (and notifies) the day it is written. 0 turns it off.
- `POST /backups/{name}/restore?dry_run=true` and `docrag backup restore NAME --dry-run`:
  what a restore would bring back, skip and reject, with nothing changed. `docrag backup
  restore NAME --background` restores on the import thread and follows it.
- `docrag dedupe --delete --merge` gives the copy kept every tag its copies had first.
- `docrag migrate verify FILE` reads a migration bundle through (each workspace's backup,
  its checksums, its snapshot) before it is carried anywhere; no server needed.
- Eval: a `decomposed` retrieval arm (reranked with query decomposition on), answer
  metrics per kind of question (`metrics_by_category`: single, scoped, compound,
  follow-up, unanswerable), and a paired bootstrap interval next to the baseline gate's
  verdict ("within noise" / "beyond noise"; the gate itself is unchanged).
- Another tab answering in the conversation shown says so above the question box.
- Tab moves between a template's `{blanks}`; Alt+← / Alt+→ step back and forward through
  the passages opened in the document viewer (focus moves to the other button when the
  one pressed has nowhere further to go, so the next shortcut still reaches the viewer).
- `GET /documents` paged: `stale_total` counts stale documents over the whole listing.
- `RecheckResponse.more`: the answer had more sentences than one recheck looks at.

### Fixed (pass 22)
- The answer self-check held each answer against its sources' 200-character excerpts,
  not the passages: a sentence backed past a passage's first lines was flagged as
  unbacked. It now reads the cited passages whole.
- `/questions/recheck` searched a changed document once per source per sentence (up to
  a thousand searches under one slot), ran on after the client left, and called an
  answer of more than 20 sentences "still holds" from its first 20.
- Followers of a failed identical question each took a question slot and then waited on
  the one that led it, holding theirs; a follower's late slot could also outlive its
  request. Only the new leader takes a slot now.
- The self-check's Qdrant reads ran on the event loop of `/questions` and the batch.
- An answer cut off at the token limit whose continuation came back empty was called
  whole, and kept in the answer cache.
- A `Range` header Starlette refuses (416/400) deleted a background migrate bundle
  nobody had downloaded; an export whose scratch file couldn't be created held the
  export lock (every later export and backup refused) until a restart.
- Hidden ODT text in tables and named or inherited styles, hidden ODP text in slide
  frames, ODS rows hidden by a filter, and XLSX rows without a number were indexed.
- MCP `index_status` reported at most one stale document; `docrag dedupe --delete` could
  keep a partial copy and stopped at the first copy it couldn't delete; migrate's
  originals were written without their write lock, and an upload landing while a bundle
  unpacked was wiped by the snapshot; a rebuild of a lost index that failed to start was
  never tried again; a background archive's spool file leaked when its record couldn't
  be written; `docrag backup restore --only typo.pdf` said "0 queued" and exited 0.
- A restore drill of every original stops at 10 minutes and says how far it got; the
  backup copy's kill waits at most 30 s; the background bundle download counts against
  `RATE_LIMIT_PER_MINUTE`.
- Chinese and Japanese answers are split into sentences and matched by character pairs
  for verify and the self-check (they were one unmatched "sentence"); a sentence citing
  a source the answer doesn't have is flagged.
- Identical questions waiting on one that failed in a way asking again repeats (the
  provider rejecting its key, an unknown model, a model timing out on the prompt) now
  fail with that error at once; each used to ask again in turn, so with a provider that
  took its timeout to fail, the last of N waited N timeouts. A failure worth retrying
  (a rate limit) is still asked again.
- Found reviewing pass 22's own code: the scheduled backup drill failed every backup
  holding a document it has no original of (it samples only documents with one now);
  the saved-answer watch reported every saved answer longer than 20 sentences, dropped
  an earlier change when a second came during its rechecks, and could recheck a document
  still being indexed; a Chinese sentence's `[1]` after 。 became a "sentence" of its
  own; `docrag ask --background` exited 0 when the batch ended before answering all of
  them; a batch whose thread failed to start held one of the two running places until a
  restart; Tab past a template's last blank went back to the first instead of leaving
  the box.
- Eval: `retrieve()` ignored `QUERY_DECOMPOSITION_ENABLED` and fingerprints didn't record
  it; errored rows counted as clean answers in the unsupported-claims and truncated
  means; a chain's errored turn went into the next turn's history as an empty reply.
- UI: a second Recheck left the first stuck on "Rechecking…"; deleting many
  conversations pushed earlier deletes out of Recently deleted; bulk Pin passed the cap
  of 10; bulk actions acted on picked rows a search had hidden; a tab re-read its own
  saves, every tab rewrote the whole history after an edit in any, and a second save
  announced during a read was missed; two quick Backs in the viewer lost a place; a
  self-check mark could land in code, a table row or a link, and screen readers didn't
  hear it; picking a template replaced the question typed; Calibrate could be applied
  twice; focus could jump to a chip or the dock toggle long after a refused change.

### Development
- Version 0.2.0 closes the development section that followed 0.1.0.
- `docs/settings.md` lists every setting by topic with its type, default and limits,
  generated from `api/settings.py` (`make settings-docs`; a test fails when it is out
  of date, or when a setting has no comment or no section). Comments were added to the
  settings that had none, and the summary and URL-ingest comments, which had drifted
  above `WORKSPACES_ENABLED`, are back above their own settings.
- `RagPipeline` is built in layers, each in its own module (`answer_traces`,
  `pipeline_core`, `answer_stream`, with shared parts in `answer_run`,
  `conversation_history`, `answer_events`, `continuation`, `passage_selection` and
  `run_coordination`); `api/pipeline.py` re-exports every name it used to define. The
  trace, question and workspace routes are module-level routers like the document routes.
  The CLI's commands moved to `cli/question_commands.py`, `document_commands.py`,
  `admin_commands.py` and `common.py` (re-exported by `cli/__main__.py`), and the MCP
  server registers its read tools in `_add_read_tools`. Every moved function is
  byte-for-byte the same; the OpenAPI document, the CLI's help pages, its shell
  completions and the MCP tool list are unchanged.
- The UI's `App.tsx` and `useChat.ts` hand quotes and the basket, keyboard navigation,
  the review queue, links, turn marks and the answer lists to their own hooks.
- The sqlite stores add missing columns through one helper
  (`sqlite_store.add_missing_columns`), which also refuses a `NOT NULL` column without a
  default before any old file would need it.
- `tests/test_frontend_contract.py` also compares field types: a field the server may
  send as null typed as non-null, a number typed as a string, a request field the server
  requires left optional, or a nested response type naming the wrong schema.
- Frontend tests run with coverage floors (`npm run test:coverage`, in CI and `make
  check`). The pass-numbered end-to-end specs are grouped by feature.
- `CLAUDE.md` is short again: the pass-by-pass notes moved to `docs/history/PASSES.md`.

Pass 23: fixes from a fourth whole-codebase review, then four additions.
**Re-index: recommended** only for ODS files with hidden columns (now left out, as in
XLSX): `docrag reindex NAME`. Nothing else changes stored data. **Upgrade the server
before the CLI**: the CLI now refuses `ask --background`, `ask --batch` and `backup
restore --dry-run` / `--background` against a server that doesn't list them.

### Added
- `GET /health` lists `features`, for a client to check before relying on one.
- `DELETE /admin/migrate/export/{id}` removes a background export's bundle.
- With two or more question slots, batch jobs leave one free for someone asking. With
  one slot a batch uses it: a question asked meanwhile is told the server is busy, and
  the batch then leaves the slot free long enough for the retry. Two batches may run
  per workspace and six in all; deleting a
  workspace or stopping the server stops its jobs.
- Saved answers show, each on its own row, what the saved-answer watch found no longer
  holding.

### Changed
- **A background export's bundle is no longer removed by downloading it.** It stays until
  `DELETE`d (`docrag migrate pack --background` does so once the checksum matches), a
  newer export replaces it, or a day passes. With another client, delete it yourself:
  in the stock compose file it sits in a RAM-backed `/tmp`.

### Fixed
- The answer self-check flagged correct sentences gpt-5-mini wrote: a year named in a
  cited document's file name or section ("the archived 2019 policy" of
  travel_policy_2019_archived.md), a sentence citing two passages whose numbers come
  from both, and a line introducing a list ("There are two values:"). The first two
  now count as the existing unsupported-numbers check counts them; the last claims
  nothing. A sentence ending inside a bracket or quote ("(… [2].) You can …") is now
  checked on its own, and a number written with a typographic hyphen ("forty‑five")
  is matched as one number.
- `docrag ask` said "revised after the citation check" for any answer that changed
  after streaming; it now says "the answer as saved". `docrag continue` shows the whole
  answer when the saved one differs from the streamed part.
- Continuing a cut-off answer on hosted OpenAI (asked in words, with no prefill): cut part
  way through a citation marker, the next list item could be glued to the "["
  ("…。[3. …"); that half marker is now dropped and the item starts its own line (the
  cut sentence stays without its citation). Chinese and Japanese text is joined without
  a space, and a clause the model repeats there is written once.
- On a phone a source card could show only the first letter of its file name; saved
  answers' last button was cut off at the panel's edge.
- qwen2.5 sometimes puts part of the source line in a citation ("[1, section=Vacation]"):
  it showed as written, cited nothing, and its "1" was flagged as a number the passage
  doesn't state. It is now read as "[1]".
- A model answering in Chinese or Japanese may cite as `【1】` or `［１］` (gpt-4o-mini
  did in 5 of 10 tries): the answer came back uncited, with no sources and no
  self-check. Such markers are now read, and written, as `[1]`. Answers saved before
  the upgrade keep their old markers; ask again to fix them.
- A migration bundle was deleted when its download was cut part-way, or after reading
  only its last bytes. A failed `docrag` download now keeps what arrived.
- `docrag migrate unpack`: an upload arriving while a snapshot was being recovered could
  be wiped (the workspace now refuses uploads for that moment), and the bundle's copy of
  an original could replace a newer upload's.
- A scheduled backup that failed its restore drill still counted as the last good one,
  so pruning could remove every backup that did restore. The drill no longer holds up
  `/export`.
- `docrag backup restore --dry-run` against an older server restored for real.
- A restore dry run now rejects the names a restore would.
- Recheck of an answer citing five or more documents could call it no longer holding
  when one of them changed.
- A Continue that brought nothing marked the cut-off answer complete.
- Chinese and Japanese self-check: numbers with several separators, or decimals spaced
  differently from the document, were misread; Latin words written against characters
  were ignored; some sentences weren't split, or lost their citation to the next one.
- Recheck now calls a sentence citing a nonexistent source unbacked, as the self-check
  does. The self-check no longer credits neighbouring text a `passages_only` or narrowed
  question never had.
- Batches: a finished job could be read with its last answer missing; cancelling threw
  away the question being answered; traces lost their request id.
- Saved-answer watch: one half-written document stopped it for all; a failed run could
  report twice; answers past the first ten were dropped without a word; any listing
  update restarted it; switching workspace didn't stop it.
- UI: Alt+← at the first passage left the app; select mode could get stuck with one
  conversation; a bulk pin over the limit pinned some without saying; a template could
  push a question past the length limit; Tab jumped between any braces in a question;
  unbacked marks did nothing during Continue; a long answer that held read as a failed
  Recheck; the score report didn't update after applying a bar; saving a template into
  full storage looked successful; a local edit could go unsaved when another tab's
  change arrived with it.
- ODS hidden columns are no longer indexed.
- `docrag migrate verify` counts the originals a bundle holds, reports listed ones that
  are missing, and no longer crashes on an odd manifest.
- Eval: the noise note measures the same questions as the gate, per-category metrics use
  passage labels, and a decomposition baseline records the model.

Pass 24: real Office files, named keys, shared answers, and two measured quality items.
**Re-index: recommended** for Word documents with footnotes, text boxes, headers or
footers or merged table cells; spreadsheets with merged cells; slide decks with charts or
merged table cells; and PDFs with ruled tables. With originals kept (`RAW_DOCUMENT_DIR`):
↻ on the card or `docrag reindex FILE`. Without them, delete the document and upload it
again (an identical re-upload is otherwise skipped). `CHUNKER_VERSION` is unchanged, so
they aren't flagged stale on their own (bumping it would re-embed every document: the
owner's call).

### Added
- **Named keys** (`API_KEYS_FILE`): a TOML file of keys, each with a name, a level
  (`full` or `read`) and the workspaces it may use. It holds only each key's SHA-256,
  is read again when it changes (no restart), and works next to `API_KEY` and
  `API_READ_KEY`. A key limited to some workspaces gets a 403 elsewhere — before the
  server says whether a workspace exists — sees only its workspaces in `GET /workspaces`,
  and can't create workspaces or use `/metrics`, `/admin/doctor`, migration or the audit
  log of every workspace. Ratings (`GET /feedback`, and their CSV and backup rows) and the
  query log (`GET /query-log`) record the key's name too (`key_name`; the Feedback panel
  shows a named key's). A file key that is the same key as `API_KEY` or `API_READ_KEY`
  makes the file refused (it would act as that key). Audit events record the key's name
  (`key_name`); `GET /access`
  reports it and the key's workspaces. `docrag new-key NAME [--read] [--allow WS]` prints
  a key and its entry. Settings shows the key's name; Test key names its workspaces. A
  file that doesn't read accepts no key from it and says why in the log and the doctor,
  which also flags a world-readable file.
- **Shared answers** (`SHARES_ENABLED`, off by default): "Share link" under an answer, or
  "Share this conversation by link" in the ⌘K palette, stores a frozen copy — questions,
  answers, sources with their passage excerpts, how each was answered; no notes, ratings,
  usage or trace ids — and copies a `#s=<id>` link. It opens read-only for anyone whose
  key may use the workspace it was shared from (otherwise a 404, as if there were none).
  A source whose passage text this browser had dropped (it keeps the text only for its
  latest answers) is read back from the server before sharing. A share opened from
  its link can be kept as a conversation ("Import as conversation").
  Settings → Shared links lists this key's shares to copy or delete. Shares expire after
  `SHARE_TTL_DAYS` (30), are capped per workspace (`SHARE_MAX_PER_WORKSPACE`) and in size
  (`SHARE_MAX_BYTES`), are deleted with their workspace, and are not in backups.
  `POST/GET /shares`, `GET/DELETE /shares/{id}`.
- In the UI, a named key that may not use the workspace in use (the default, on a first
  visit) is moved to the first one it may; the workspace menu offers Default and New only
  to keys that may use them. A 403 for a workspace no longer marks the browser read-only.
- `SELF_CHECK_MEANING_BAR` (0 = off, the default): the self-check's second look scores a
  sentence the word match finds unsupported against its cited passages with the
  reranker, and counts it as supported at this score. Measured on handbook claims, the
  default reranker scores paraphrases 0.40–0.81 and wrong same-topic claims up to 0.57
  (negations score high), so it stays off; at 0.6 it recovered half the paraphrases and
  passed none of the wrong claims.

### Changed
- Word: footnotes and endnotes are read, under the paragraph that refers to them
  ("Footnote: …"); a text box's text is read once, on its own line (it was read twice,
  glued to the paragraph before it); headers and footers are a last section ("Header and
  footer", each line once); a table cell merged down gives each row its value.
- Excel: a merged cell gives each row it covers its value (only across columns in the
  header row), and a two-row header ("Rates" over "Meal" and "Hotel") reads as one
  ("Rates Meal").
- PowerPoint: charts are read (title, then a line per category with each series' value),
  and a table cell merged down gives each row its value.
- PDF: a ruled table replaces the text layer's copy of its cells where they were, instead
  of being added after the page's text — the cells were indexed twice.
- The startup warning for another reranker at the default `RERANK_MIN_SCORE` names the
  bar measured for it where there is one: 0.004 for `Xenova/ms-marco-MiniLM-L-6-v2`
  (0.15 turned away 5 of 39 answerable eval questions).
- Eval: recorded replies keep a fingerprint of each passage, so a replay whose passages
  were reordered by the int8 reranker's drift renumbers the reply's citations.

Pass 25: fixes from another whole-codebase review, and an optional fallback provider.
**Re-index: none.**

**Before upgrading, check these:**
- An agent using `docrag-mcp --allow-writes` can no longer delete documents. Add
  `--allow-deletes` (or `DOCRAG_MCP_ALLOW_DELETES=1`) to keep that.
- A key without full access (`API_READ_KEY`, or a `read` key of `API_KEYS_FILE`) now
  sees only the traces of its own questions, in `GET /traces`, a trace, a comparison,
  Search again and what-if. Everyone using `API_READ_KEY` shares one name, so they see
  each other's. Traces recorded before this upgrade are shown to the full key only. A
  question answered from the answer cache carries the first asker's trace id, which
  another read key can't open.
- The server refuses to start while another process uses the same data directory
  (`PROCESS_LOCK_PATH`). Two servers run from one directory need their own paths.
- `BACKUP_COPY_COMMAND` no longer gets the server's own keys in its environment
  (`API_KEY`, `API_READ_KEY`, `QDRANT_API_KEY`, the LLM keys, `NOTIFY_URL`). The rest,
  a copy tool's own credentials included, is passed on.

### Added (pass 25)
- **Fallback provider** (`LLM_FALLBACK_PROVIDER`, `LLM_FALLBACK_MODEL`; off by default):
  asked when the provider answers with a 429 or a 5xx before any text of the reply —
  not for connection failures, timeouts or refused requests, and not for a question
  that picked its own provider. The prompt, passages included, goes to it. Its replies
  aren't cached and carry no cost estimate. The trace names it (`fallback_model`).
- **One process per data directory**: startup locks `PROCESS_LOCK_PATH`
  (`./data/docrag.lock`; empty = off). It catches processes on one host (`--workers`, a
  scaled compose service), not replicas on different machines over a network share.

### Changed (pass 25)
- **Shared answers**: each cited passage is now read from the index when it is shared —
  its page, section, excerpt and highlighted words — and one the index doesn't hold
  (re-indexed or deleted since the answer) is left out, with the shared view saying how
  many. A client could store any text as a document's. The question and answer are
  still as the sharer's browser sent them, and the view says so. Shares made before
  this are shown as unchecked.
- Chinese and Japanese answers get the citation checks others do: highlighted passages,
  citations added to an uncited answer, and the count of unsupported sentences (text
  without those characters is matched as before). Pass 22 had done this for the
  self-check only.
- `/admin/notify-test` needs a key for every workspace.
- A request is judged by one reading of the keys file.
- The UI's side panels and dialogs load when first opened (main bundle 354 KB to
  304 KB; 108 to 95 KB gzipped).
- CI also validates `eval/datasets/compound_eval.jsonl` and replays the `summary` answer
  set.

### Fixed (pass 25)
- With `QUERY_DECOMPOSITION_ENABLED`, a follow-up that was split lost the search for the
  question as typed (kept beside the rewrite since it can drop what was asked), and with
  `QUERY_EXPANSION_ENABLED` an expansion call was made and its result thrown away.
- `npm run dev` served the app's HTML for `/workspaces`, `/shares`, `/admin`,
  `/backups`, `/watch`, `/query-log` and `/answer-cache`.
- With `SHARES_ENABLED`, every message of a conversation was re-rendered on each
  streamed update.
- The README said `--allow-writes` could never delete.
- `API_KEY` and `API_READ_KEY` are compared as digests, so timing can't show their
  length; secret settings no longer appear when the settings are printed.

Pass 26: operations, command line and MCP additions, speed and UI work, and answer
options that start off. **Re-index: recommended** only for what the new document-date
filter and header need (PDF and Office files indexed before this have no date until
re-indexed: ↻ or `docrag reindex FILE`). Nothing else changes stored passages.

**Before upgrading, check these:**
- **Rate limits** count a named key of `API_KEYS_FILE` by its name, wherever it calls
  from, and the shared keys by name and address (before: by address alone). IPv6
  addresses are counted by their /64. Downloading an original now counts.
- **Follow-up suggestions** are skipped when another question is waiting for the local
  model, and that answer isn't cached.
- **MCP failures** are marked as errors (`isError`) instead of coming back as ordinary
  text.
- The **settings check** warns about more: `FORWARDED_ALLOW_IPS=*`, an `API_KEY`
  under 16 characters, private addresses allowed for URL ingest, CORS `*` with a key,
  and a remote Qdrant without one.
- **Browser history** is stored one record per conversation. Going back to an earlier
  version makes it look empty there; nothing is lost, and it returns on upgrading
  again. The limit is 300 conversations (was 100). Once, the browser is asked to keep
  the history when space runs short; Firefox shows this as a permission question.
- **Docker**: the image runs as `1000:1000` (the same user, by number), the compose
  file starts it under an init, and the optional Ollama is pinned
  (`ollama/ollama:0.40.19`; set `OLLAMA_IMAGE` to change it).

### Added (pass 26)
- Metrics `docrag_http_request_seconds` (by method, route template and status class;
  to the start of the response) and `docrag_auth_failures_total`; a refused key is
  logged at most once a minute.
- Keys file: `expires`, `disabled`, `rate_per_minute`, and `sha256` as a list of up to
  four hashes for changing a key without a gap. The settings check names expired and
  soon-expiring keys and when each was last used.
- Downloading an original is audited (`document.download`).
- Migration bundles can carry shared answers and the audit log (`include_shares`,
  `include_audit`; `docrag migrate pack --include-shares --include-audit`). Importing
  a bundle twice adds nothing twice.
- `docrag shares [list|show|delete]`, `docrag recheck FILE` (a saved `ask --json`
  answer), and MCP `document_outline` and `document_versions`.
- Large uploads show how much has been sent; app icons for installing the UI.
- Eval: a second corpus and 50 questions (`make eval-makerspace`, in CI); the `chain`
  replay in CI; and a check that a pull request doesn't lower an eval baseline unless
  it is labelled `accept-eval-drop` (create that label in the repository first).
- **Answer options, all off by default** (measured on small sets; see
  `docs/history/PASSES.md`):
  - `SOURCE_DATES_IN_PROMPT`: passage headers give a PDF's or Office file's date.
  - `SOURCE_PAGE_RANGES`: headers name the pages the neighbour text comes from.
  - `RERANK_MAX_PASSAGE_CHARS`: the reranker reads less of each passage (faster, and
    it changes which passages are kept).
  - `PDF_TABLE_ROWS`, `OCR_MIN_CONFIDENCE`, `OCR_READING_ORDER`,
    `OCR_IMAGES_ON_TEXT_PAGES` (PDF only): these change indexed text, so turning one
    on lists every document as older, to re-index.
- Questions and searches take `doc_date_after` / `doc_date_before` (the file's own
  date, now stored for new PDF and Office uploads). Documents without one are left out
  by it.

### Changed (pass 26)
- The browser no longer looks up passage text before sharing: the server has it.
- Checking whether a scope names any document reads one passage, not the whole listing.
- The audit log (`GET /admin/audit`) is listed newest first by each event's time, not
  by when it was stored: events imported from a bundle are older.
- Security lint rules (ruff `S`, `BLE`) are on.
- A **Continue that adds nothing** (the model replies empty, or only repeats what the
  answer already says) is marked `nothing_added` on its `done` frame; the UI then
  stops offering Continue on that answer and says why, and `docrag continue` says so
  instead of suggesting another try. The answer stays marked cut off.
- Files being uploaded, and failed uploads, are listed **above** the indexed documents:
  in a long corpus their progress was far down the list.
- A provider that answers 429 or 5xx is logged on one line (its traceback at DEBUG);
  other provider failures keep their traceback.

Pass 27: fixes from another whole-codebase review, and a smoother interface. No change
to defaults, retrieval or stored data (a continued answer is joined a little better).
**Re-index: none.**

### Changed (pass 27)
- **Motion.** Dialogs (command palette, shortcuts, settings, summary), the document
  viewer, the inspector, toasts and "Jump to latest" fade out instead of vanishing;
  the narrow-screen drawers slide in and back out on their side; menus and the
  selection bar pop in; hover, press and focus changes fade. Only turns asked while a
  conversation is open animate in (opening a conversation used to fade every turn in
  at once), an answer no longer fades in twice, and its actions, follow-ups and "Why
  this answer?" fade in when it finishes. A caret marks the end of an answer while it
  streams. `<details>` sections open and close smoothly where the browser supports it. Upload
  progress moves smoothly, with a moving bar while nothing is measured yet. All of it
  is off with the system's reduced-motion setting.
- **Look.** The rail and close buttons use one set of drawn icons (the Unicode
  symbols differed in size by system, and Saved and Feedback were told apart only by
  fill). One keyboard focus ring everywhere. The open conversation is marked more
  strongly than a hovered one. Panels and lists show placeholder rows while they load
  instead of "Loading…". Shadows, backdrops and the rail's card and hover tints come
  from shared tokens, as do new motion, type-size and spacing scales; the document
  viewer uses them like the other dialogs (it had its own sizes) and the same close
  icon.
- **Phones.** Installed on a phone with a notch or home indicator, the composer and
  drawers keep clear of them.
- **Speed.** The body font is requested with the page (no reflow when it arrives). The
  corpus panel is its own download, fetched right after the page first paints (the
  main bundle is 28 KB smaller). Long conversation, trace and search-result lists draw
  only the rows in view.
  Saving the browser history no longer compares every stored conversation after each
  change, only those that may differ.
- The thread stays at the bottom when a toast appears or the composer grows.

### Fixed (pass 27)
- A **Continue** asked in words (hosted OpenAI) whose reply finishes the word the
  answer was cut in ("reimburse" then "reimbursement is paid") no longer splits it
  ("reimburse ment"). The three ways an answer is continued now join the text in one
  place.
- A Continue that **fails or is abandoned** part way records a trace (status error,
  with the text so far and its own usage; still cut off, so it can be continued, unless
  the model had finished). Before, nothing was recorded.
- With `AUTO_CONTINUE_MAX` and a provider asked in words, a reader who leaves stops
  the continuation as soon as the next words arrive, instead of after the whole reply;
  the stored answer stays marked cut off.
- **Retrying** a failed "restore this version" restores that version again, and a
  failed "refresh from URL" fetches again; both ran a plain re-index of the current
  original.
- The "server busy, asking again in N s" countdown is read aloud once by screen
  readers, not every second.
- `POST /documents/archive-from-url` removes the downloaded zip when its restart
  record can't be written (a full disk), as the upload route already did.
- An import or sitemap started while the server shuts down is refused, not run on a
  new worker that nothing stops (the process waited for it on exit).
- MCP: `list_jobs` no longer fails on a job without a state, and a client that can't
  be set up (a bad `DOCRAG_URL`) is reported as a tool error.
- A rail panel whose code can't load (a tab left open across an upgrade) shows the
  "reload" notice instead of taking the whole page down.

Pass 28: Docker deploy fixes, more bug fixes from a whole-codebase review, and new
features (MCP tools, notifications, file types, batch questions, checking a text,
cross-workspace search). No change to defaults that shape answers, retrieval or stored
data. **Re-index: none** (`.docm`, `.xlsm`, `.pptm` and `.msg` files can now be uploaded).

**Before upgrading, check these:**
- **Docker:** compose now receives uploads on the data volume (`TMPDIR=/app/data/tmp`)
  and sets `IMPORT_SPOOL_DIR=/app/data/imports`, so a migration bundle or backup is
  bounded by the disk, not by memory, and a background import a restart cut off runs
  again. `API_TMPDIR=/tmp` in `.env` keeps the old layout. The image has an
  `ENTRYPOINT` (`docker/entrypoint.sh`) that creates that directory on an existing
  volume and clears what a killed upload left there; a `docker run --entrypoint …`
  override still works.
- **Notifications:** with `NOTIFY_URL` set and `NOTIFY_EVENTS` empty (all events), two
  new events are sent: `ingest_failed` (one document's job: an upload, URL fetch,
  restore or import) and `batch_finished`. List the events you want in `NOTIFY_EVENTS`
  to keep the old set.
- **New dependency:** `olefile` (BSD) for Outlook `.msg` files.

### Added (pass 28)
- **Formats:** Outlook messages (`.msg`: subject, from, to, cc, date, then the body or
  its HTML) and macro-enabled Office files (`.docm`, `.xlsm`, `.pptm`, read like
  `.docx`/`.xlsx`/`.pptx`; macros are never read or run).
- **Cross-workspace search:** `POST /search` takes `workspaces` (up to 10; `"default"`
  is the default one). Each is searched with its own settings and the passages merged
  by rerank score, each naming its `workspace`; the key must be allowed every one.
- **Answers across workspaces:** `/questions` and `/questions/stream` take `workspaces`
  too (the request's workspace sets the model and answer settings). Each citation names
  its `workspace`, and the UI opens it there. In the composer's scope, **Also search**
  picks the workspaces (kept with the conversation). Such an answer is never cached,
  can't be continued, rerun, rated or shared, isn't held by the saved-answer watch or
  Recheck, and its trace is shown only to a key allowed every workspace it drew on; the
  query log keeps its question without the documents it cited.
- `GET /documents?q=` keeps names containing the text, ignoring case; MCP
  `list_documents` takes `contains`.
- `GET /documents` sends an `ETag`; asked with `If-None-Match` for a listing that hasn't
  changed, it answers 304 with no body. The UI's minute-by-minute corpus refresh uses it,
  so a large corpus is no longer downloaded in full each time.
- `POST /documents` takes `if_absent`: refused (409) instead of replacing a document of
  that name, with no window between a check and the upload.
- **MCP:** `continue_answer` (finish an answer cut off at the output limit),
  `explain_answer` (what was searched, which passages were cited, dropped and why) —
  every answer now names its trace id — and, with `--allow-writes`, `rate_answer`
  (thumbs up/down, FEEDBACK_ENABLED) and `add_file` (a local file; `DOCRAG_MCP_FILE_ROOT`
  limits which).
- **UI:** "Ask a batch of questions" (palette): up to 20 questions answered in the
  background, read as they come, stopped, saved as CSV or Markdown. "Check text against
  the documents" (palette, or **Check** on selected text): each sentence with the passage
  that supports it. A zip of documents at a URL (From URL → "zip of documents").
  Backups: **Preview** (what a restore would do), **Drill** (a sample parsed as a
  restore would) and **Restore only…** (named documents). A folder uploaded again sends
  only files whose content changed (not with upload tags, nor without WebCrypto, i.e.
  plain http from another device). Keys `r` regenerate, `c` continue, `+`/`-` rate the
  focused (or latest) answer; `t`, `s`, `b` open Traces, Saved, Collected.
- Release: a `latest` image tag, and `<version>-ocr` / `latest-ocr` images with OCR.

### Changed (pass 28)
- "Download bundle" (Move this server) writes the bundle in the background and
  downloads it when ready (the plain GET held the request for the whole pack, past a
  proxy's timeout on a big server), with Shared links and Audit log options, and removes
  the server's copy once downloaded. "Unpack a bundle…" asks first.
- Importing more conversations than the history has room for asks on a toast with both
  choices, not the browser's confirm.
- `docrag init` also sets `IMPORT_SPOOL_DIR=./data/imports`.
- `docrag doctor` warns when `UV_EXTRAS` asks for OCR and the running image has none;
  OCR install advice inside a container names the image, not `uv sync`.
- The compose API waits for `ollama-pull` with `--profile ollama`.

### Fixed (pass 28)
- `POST /documents/missing` (and so `docrag sync` and the UI's folder upload) listed a
  partly indexed document as present when its hash matched, so it was never sent again.
- A resumable background import refused at shutdown lost its spooled file.
- A read key could read and cancel another key's batch by its id; batches now belong to
  the key that started them, as traces do.
- MCP refusals (an empty note, a name taken, a wrong delete confirmation, summarize with
  no document) came back as successful results; they are errors now.
- An upload larger than a tmpfs `/tmp`'s room left under the memory limit got the
  container killed instead of a 507.
- "Back up now" and "Save workspace settings" could be pressed twice; a workspace's old
  "Saved." stayed after switching. Traces, Feedback, Unanswered and Shared links offer
  **Try again** after a failed load (Traces keeps its filter). The connection state is
  checked as soon as a tab comes back into view.
- An event stream whose source failed to close never ended for its reader.

Pass 29: latency and memory, measured first; two reranking defaults moved with the owner's
approval. **Re-index: none.**

### Added
- `WARMUP_LLM` (default on, used with `WARMUP_MODELS`): with Ollama, the API has Ollama load
  `LLM_MODEL` at boot, in the background, so the first question no longer waits for the
  model to load (3.4 s of a 3.6 s first answer before, qwen2.5 on an Apple-silicon laptop). Readiness shows
  `models.llm: ok` once loaded; a failure is only logged (the first question loads it).
- `RERANKER_IDLE_UNLOAD_SECONDS` (default 0 = off): drops the reranker from memory after
  that long without a question and hands the freed memory back to the OS; the next
  question loads it again first. Measured in the Linux image: 880 MB resident back to
  159 MB.
- `QDRANT_VECTORS_ON_DISK` (default off): Qdrant keeps the full dense vectors memory-mapped
  on disk instead of in RAM, applied to an existing collection in place; same results.
  With `QDRANT_QUANTIZATION=scalar` only the small int8 copy stays in RAM.
- `make bench` / `python -m eval.bench`: p50/p95 of every answer stage (server timings and
  the client's wait for the first token) over a dataset against a running server, with
  the API's memory (idle, peak, after) from `--pid` or `--container`.

### Changed
- `RERANK_CANDIDATES` defaults to 40 (was 50) and `RERANK_MAX_PASSAGE_CHARS` to 800 (was 0):
  the cross-encoder scores fewer, shorter candidates. Measured at the default chunk size
  on ~540 chunks: first token 2.9 s → 1.35 s with qwen2.5 and 4.4 s → 2.8 s with gpt-5-mini,
  the same retrieval scores and answer sets on both models (and at 48-token chunks). This can change which passages
  an answer uses; `RERANK_CANDIDATES=50` and `RERANK_MAX_PASSAGE_CHARS=0` restore the old
  behaviour. Answers cached before the upgrade aren't reused.
- Ingest embeds each document's chunks shortest first, so a batch isn't padded to one long
  chunk: 18.9 s → 16.0 s for 537 chunks at the default chunk size, the same vectors.

### Fixed
- A shared-answer id could start with "-", which `docrag shares show <id>` read as an
  option. New ids never do.

Pass 30: a harder retrieval eval at the default chunk size, two passage-ordering options
it measured — on by default with the owner's approval — background model warmup, and
fixes. **Re-index: none.**

### Added
- `make eval-retrieval-prod`: retrieval at the default chunk size (448 tokens) with the
  handbook, the makerspace and pinned distractor documents (`eval/distractors.py`, the
  project's own docs read from git at a fixed commit; ~675 passages) in one collection,
  against new baselines (`eval/baselines/*_reranked_448.json`). The 48-token CI sets were
  saturated (handbook recall@3 1.0).
- `eval/datasets/hard_eval.jsonl` (26 questions): colloquial wording ("Where's the
  band-aid box?"), questions an archived version would answer wrongly, and questions about
  the past. Today: hit@1 0.50, recall@3 0.73. `python -m eval.harness ingest` takes several
  directories.
- `ARCHIVED_DOCUMENT_PENALTY` (default 0.3; 0 = off): passages from a document whose file or
  folder name says it was replaced ("archived", "superseded", "deprecated", "obsolete",
  "outdated", "legacy", "old", "retired") go after the others; left out for a question
  about the past. At 0.3: hard set archive-trap questions hit@1 0.40 → 1.0, handbook
  hit@1 0.895 → 1.0, makerspace 0.82 → 0.86, past questions unchanged.
- `RERANK_DENSE_BLEND` (default 0.5; 0 = off) and `RERANK_DENSE_BLEND_BELOW` (0.3): when the
  cross-encoder's best score is under the bar, its order is blended with the dense
  search's. At 0.5: hard-set paraphrases recall@3 0.59 → 0.76, makerspace hit@1
  0.82 → 0.88; handbook unchanged; one more Qdrant query per question while on.
- `WARMUP_IN_BACKGROUND` (default off, with `WARMUP_MODELS`): the server answers at once
  and warms the models on a thread; `/health/ready` reports `status: "warming"` (503) and
  each model `"warming"` until loaded, and the UI says the models are still loading.
- `python -m eval.bench --concurrency N`: N questions at once, to see the reranker's
  queue (`rerank_wait_ms`).
- The MCP server's `index_status` lists the models still loading.

### Changed
- Answers use `ARCHIVED_DOCUMENT_PENALTY=0.3` and `RERANK_DENSE_BLEND=0.5` by default:
  this can change which passages an answer is given and in what order. Measured with
  both on: hard-set facts 0.769 → 0.846 with gpt-5-mini (5 better, none worse) and
  0.615 → 0.769 with qwen2.5 (4 better; 2 more questions declined), makerspace facts
  0.86 → 0.88 (qwen2.5), handbook answers unchanged; one more Qdrant query per question.
  Setting both to 0 restores the old behaviour. Answers cached before the upgrade aren't
  reused.
- Readiness shows `models.llm: "warming"` while `WARMUP_LLM`'s preload runs (it was absent
  until loaded), and the UI says the language model is still loading meanwhile.
- A conversation's last answer reads "answering in another tab" instead of "stopped" while
  another tab of the browser is still writing it.
- Traces record `archived_document_penalty`, `rerank_dense_blend` and
  `rerank_dense_blend_below`; a rerun uses them.

### Fixed
- `filelock` 4.2.4 → 4.3.3 in the lockfile (advisories fixed in 4.3.0; pulled in by
  huggingface-hub and fastembed).
- Two requests building a model at the same moment (a question during the warmup) could
  each load their own copy of the reranker or embedding model.

Pass 31: mark a document archived with a tag, search in an answer's order, a provider for
MCP answers, and a fix to how an answer that opens with a refusal is read. **Re-index:
none.**

### Added
- A document tagged `archived` (or `superseded`, `deprecated`, `obsolete`, `outdated`,
  `legacy`, `old`, `retired`; any case) counts as archived for `ARCHIVED_DOCUMENT_PENALTY`
  as one named so does: no rename needed. Search hits now read the document's tags.
- `POST /search` takes `order`: `"relevance"` (the default, the reranker's order) or
  `"answer"` — the order an answer reads the passages in, an archived document after the
  current one unless the query asks about the past. Not with `workspaces`. In the UI:
  "Order as an answer reads them" under Filters; CLI `docrag search --answer-order`; MCP
  `search_passages` `answer_order`.
- The MCP server's `ask` and `summarize` take `llm_provider` (`ollama`, `openai`,
  `anthropic`, `openai_compatible`); left out, the server's default answers.

### Fixed
- An answer that opens "The documents do not contain enough information…" and then gives a
  cited statement before a "but" ("The documents mention that a steward who covers four
  shifts pays no fee [1], but they give no other way") was read as a refusal: marked
  `insufficient_context`, its sources dropped. It is now a partial answer. Only "…mention
  / state / say that <statement> [n]" counts; "[1] mentions the first aid kit, but…" and
  "The context covers travel [1], but…" still read as refusals. qwen2.5 on the hard set:
  answered 0.54 → 0.65 (3 questions, each stating the expected fact), the six committed
  answer sets unchanged.
- A tab that answered in a conversation flagged the other tab's last answer as "answering
  in another tab" even when that answer was a different, genuinely stopped one. Tabs now
  say which answer they are writing; an older tab that doesn't is read as before.

Pass 32: a security fix to the zip entry guard, an opt-in prompt line, and tests.
**Re-index: none.**

### Security
- A zip whose end record gave its entry count as 0xFFFF (the "see the zip64 record"
  marker) with no zip64 record skipped the entry guard on every zip upload
  (`POST /documents/archive`, an archive URL, `POST /import`, `POST /backups/verify`,
  `POST /admin/migrate/import`): `zipfile` ignores the count and built every entry of
  the directory before the route's own member count refused it. A 222 MB upload of 2.5
  million entries held a request for 8 s and 1.5 GB of memory; it is now refused in
  0.2 s. The end record's values stand when there is no zip64 record, so the count and
  the directory-size caps both apply.

### Added
- `ANSWER_PARAPHRASES` (default off): the answer prompt says a source answering the
  question in other words counts ("plaster" for "first aid kit"). Measured, so left off:
  gpt-5-mini answers 3 more hard-set questions (facts 0.885 → 0.923, none worse);
  qwen2.5 declines 2 it answered before. Unanswerable questions stay refused with both.

Pass 33: efficiency, gaps closed across the backend, clients and UI, and hardening.
No change to answers, retrieval order or stored data. **Re-index: none.**

### Changed
- `RERANK_DENSE_BLEND` reads each candidate's dense rank only when the reranker is unsure
  (its best score under `RERANK_DENSE_BLEND_BELOW`), with one more Qdrant query then.
  Before, every search, verify sentence and recheck made that second query. A trace (and
  the Retrieval tab) now shows each passage's dense and sparse ranks only when the blend
  ran or `TRACE_LEG_RANKS` is on, and `/search` results carry `dense_rank`/`sparse_rank`
  (null otherwise) with `explain`, as before pass 30; the Search panel shows them then.
- The self-check that goes out with an answer reads its cited passages, with the
  neighbour text the prompt gave them, from the request itself: no Qdrant read for a
  fresh answer (one per workspace on a cached or continued one; one per document
  before). Verify and recheck read each passage's neighbours once; recheck and Continue
  read their passages in one query, not one per document.
- An answer across workspaces reads neighbour text once, for the passages the merge
  keeps (each workspace widened its whole list before). A decomposed question looks up
  its tags and searches the raw follow-up once for all its parts.
- Webhooks (`NOTIFY_URL`) go to the address checked public, not to a second lookup of
  the name (and not through a proxy from the environment).
- Audit lines of the upload, URL, refresh and job-retry routes are written off the event
  loop.
- The document listing's change log is kept per workspace: a big import in one no
  longer made every other workspace's listing rescan and its scoped cached answers miss.
- A batch (`POST /questions/batch`, `/questions/batch/jobs`) counts each of its questions
  against `RATE_LIMIT_PER_MINUTE` (one request's worth before); a batch bigger than the
  limit takes a full bucket.
- The image's uvicorn stops waiting for open streams after 45 s at shutdown (inside
  compose's 60 s), so the shutdown's cleanup always runs.
- MCP `add_file` without `DOCRAG_MCP_FILE_ROOT` refuses hidden files and files in hidden
  folders (`.env`, `~/.ssh`, `~/.docker/config.json`).
- Compose caps Qdrant's memory (`QDRANT_MEM_LIMIT`, default 4g).
- UI: the request timeout of delete, retag, re-index all and a viewer page is 120 s
  (15 s before: a slow server finished the work after the UI said it failed).
- UI: a streaming answer's text is written into the conversation once a second and
  shown in between from a live tail only the thread reads: the whole app re-rendered on
  every 50 ms flush (a 1.5 s answer: 32 app renders, now 5). Hovering a citation no
  longer re-renders the app either.
- UI: the page behind a modal dialog is `inert` (screen readers' browse mode reached the
  rail, panels and composer); toasts, a dialog under it and a drawer's backdrop and the
  rail behind a drawer stay reachable.

### Added
- `QDRANT_TIMEOUT_SECONDS` (0 = the client's own default).
- `MAX_WAITING_IMPORTS` (default 8): a background import past that many waiting is
  refused with 429 before its file is copied.
- `QUERY_LOG_RETENTION_DAYS` and `FEEDBACK_RETENTION_DAYS` (0 = off): older rows are
  dropped as new ones come in.
- `docrag imports --sitemaps` lists sitemap imports; with `--cancel ID`, stops one.
- CI: gitleaks secret scan on pull requests.

### Fixed
- Continue's checks widened a passage with neighbours outside the first answer's
  narrowing (pages, section, a source left out), so a number from text the prompt never
  had could read as supported.
- Asking about the passage basket while an answer was streaming dropped the question
  silently; the Ask button now waits, and the question stays in the box.
- A new question stops waiting for follow-up suggestions in other conversations too:
  that open stream held the server's question slot (a local model has one), so the new
  question met a 429 countdown.
- The viewer showed the copy from the workspace it was first opened in when the same
  document and passage were opened from another workspace.
- Tab no longer moves into the viewer's PDF preview, where Escape and the dialog's Tab
  trap stopped working. A click into the PDF (whose keys the browser keeps) shows "Keys
  go to the PDF now" with a button back to the viewer.
- An upload answered with no content (204) never settled; a job poll cancelled while
  its status was being read waited out the next interval; a broken stream frame showed
  the JSON parser's message.
- Backups, Maintenance, Answer cache and the batch dialog stayed on their skeletons in
  development (StrictMode mounts twice).
- `docrag backup drill` no longer waits forever on a stalled server (660 s).

Pass 34: security hardening, fixes and speed-ups across the backend, clients and UI.
No change to answers, retrieval order or stored data. **Re-index: none.**

### Changed
- Scheduled backups (and their `.check.json`) and the CLI's resumable downloads are
  written readable by their owner only (0600). A host process or sidecar reading
  `BACKUP_DIR` as another user needs its own access now.
- A DOCX, XLSX, PPTX, ODT, ODS, ODP or EPUB with more than 10,000 entries in its zip is
  refused before it is opened (opening a 50 MB file of empty entries took ~550 MB and
  25 s); DOCX refuses an XML DTD as every other Office format already did.
- `BACKUP_COPY_COMMAND` no longer sees any `*_API_KEY`, nor variables named like a
  token, secret or password (copy tools' own `AWS_*`, `RCLONE_*`, `AZURE_STORAGE_*`,
  `B2_*`, `RESTIC_*` and `GOOGLE_APPLICATION_CREDENTIALS` still pass).
- Verify, recheck and the self-check read the neighbours of the passages a sentence needs
  together (one fetch per document), not one passage at a time; the text each is read
  with is the same.
- A sitemap import past `MAX_WAITING_IMPORTS` waiting ones is refused (429); one that
  waited reads the index's names again when it starts, and a cancel ends its wait for
  room at once (it slept up to 10 s, holding shutdown).
- The migration bundle's snapshot is made over REST with the snapshot timeout (the
  client's 5 s gave up on a big collection, leaving the snapshot on Qdrant's disk); one a
  failed request left is deleted.
- The parse child makes itself the OOM killer's first choice (Linux), so a parser that
  blows up without `PARSE_MEMORY_LIMIT_MB` is killed rather than the API process.
- PDF pictures are sized before OCR decodes them; one over 80 megapixels is skipped.
- `docker-compose.yml` pins Qdrant by digest too, and caps the optional `ollama` service's
  memory (`OLLAMA_MEM_LIMIT`, default 16g); `ollama` and `ollama-pull` run with every Linux
  capability dropped.
- MCP: `job_status` is a read tool (it was only there with `--allow-writes`); `add_file`
  never sends anything under `/proc`, `/sys` or `/dev`, nor anything but a regular file,
  nor a file that says it is empty yet reads bytes (a kernel view mounted elsewhere).
- The traces' what-if reads its traces in one query, not one per trace.
- The CLI and MCP server warn once when the key would go to another machine over plain
  http.
- UI: the batch dialog keeps following a batch through failed polls (offering Resume after
  five), shows it again when reopened, says when stopping failed, and announces only its
  progress line; dialogs load each on their own (a dialog's code loading no longer hides
  an open Inspector), and the batch and verify dialogs are out of the first bundle; Find
  in the viewer is quicker on a long document; the rail lists keep their rows while
  refreshed.

### Added
- `DOCS_ENABLED` (default true): false turns off `/docs` and `/redoc`.
- `BACKUP_DELETED_KEEP_DAYS` (default 0, kept): days a deleted workspace's set-aside
  backups are kept; `doctor` notes ones kept.
- CLI `docrag access` and `docrag shares create`; MCP `access`, `list_shares`,
  `read_share`, `list_traces` and `recheck_answer`.

### Fixed
- An answer across workspaces no longer looks the workspaces up on the event loop, nor
  does creating a workspace write its audit line there.
- A background migration export removed while it was being downloaded is still sent (it
  was a 500).
- The viewer: "Load earlier/later" stayed disabled after jumping to another passage
  mid-load; the contents, the PDF and the reading place of a document cited from another
  workspace were read (or kept) in the workspace in use; a PDF that failed to load can be
  tried again; "Copied" goes back after a moment and is announced; the reading place is
  saved at most twice a second.
- Verify clears its verdicts when the text is edited, and a check is cancelled when the
  dialog closes; Settings shows the key test of the key typed, not an earlier one; the
  connection banner follows the latest health check.
- Cancelling a sitemap import still queued behind another ends it at once (it waited for
  the one ahead to finish).
- A deleted workspace's change log is dropped (it was kept until the process restarted).
- The folder watcher forgets files gone from the folder when it doesn't delete them.
- A legacy document too big to show whole is read only as far as it is shown.
- `eval.bench` reports a stream error's text.

Pass 35: a cross-site guard, security and ops hardening, backend and UI fixes, client
gaps. No change to answers, retrieval order or stored data. **Re-index: none.**

### Upgrading
- **A server reached by a host name other than `localhost` (or an IP address) needs
  `ALLOWED_HOSTS`.** The new cross-site guard (`CROSS_SITE_GUARD`, on) refuses a guarded
  route asked by a name the server doesn't know (400, the detail names the setting).
  Behind a reverse proxy at `docs.example.com`, set `ALLOWED_HOSTS=["docs.example.com"]`;
  a name in `CORS_ALLOW_ORIGINS` also counts, and `["*"]` allows any host name (a
  change's `Origin` must still be the server's own, a CORS origin or a named host). This
  applies to the CLI and MCP too when they reach the server by such a name. IP addresses,
  `localhost`, `*.localhost`, the health checks, `/config` and the UI's static files
  are never affected.

### Security
- A server with no `API_KEY` could be driven by any web page its user opened: a form on
  another site could post to `127.0.0.1:8000/documents` (replacing a document), and DNS
  rebinding could read `/export`. Guarded routes now refuse a host name the server
  isn't known by, and a change (POST, PUT, PATCH, DELETE) whose `Origin` is another
  site's or that the browser marks `Sec-Fetch-Site: cross-site` (403). The CLI, MCP and
  curl send no `Origin`, so only the host name check applies to them.
- The audit log removes reads (downloads, a read-only key's events) before any change
  when it is full: 100,000 downloads by a read key pushed out the record of a delete.
- MCP `add_file` refuses a file whose own type the server doesn't index, whatever
  `name` it is sent under (`name` could send a key file as `x.txt`); `list_shares` marks
  its titles as text written by others.
- CLI: with a profile named (`--profile`, `DOCRAG_PROFILE`), its server gets its own
  `key_env` key or none, never `DOCRAG_API_KEY` (which was sent to the profile's URL).
  `--api-key-file PATH` (or `-` for standard input) reads the key; `--api-key` is visible
  in `ps`.
- URL fetches refuse the deprecated IPv4-compatible IPv6 form (`::7f00:1` is
  127.0.0.1), as they already did NAT64 and 6to4.
- A migration bundle member is refused when it expands past the free disk space or past
  the size it declares.
- Wrong-key guesses from IPv6 count by /48 (a /64 each let one site cycle through
  prefixes for fresh guesses).
- The query log, traces, audit log, shares, feedback, job and settings databases are
  created readable by their owner only (0600).
- `docker-compose.yml`: Qdrant runs with every Linux capability dropped; the API is
  limited to 512 tasks, processes and threads together (`API_PIDS_LIMIT`). CI pins its Qdrant service by digest and checks out without
  keeping the token (`persist-credentials: false`) wherever no later step fetches.

### Fixed
- `/questions/continue` checks the trace's owner as `GET /traces/{id}` does (a read key
  could continue another key's answer), and the continued trace is recorded under the
  key that continued it.
- `POST /questions/batch`: an answer's self-check failing (Qdrant unreachable) is that
  question's error, not a 500 that lost the answers already made; its rate-limit charge
  is taken once a question slot is held (a 429 for busy slots still cost the batch).
- Cancelling a background migration export stops it between blocks; it held the export
  lock (and kept scheduled backups out) until every workspace was written.
- Changing a workspace's settings, or calibrating it, no longer makes the next document
  listing read the whole collection; calibrate merges its bar into the settings in one
  step (a settings change made meanwhile was lost).
- Two scheduled backups in the same second both survive (the second took the next free
  second's name; it replaced the first).
- Sitemap imports still queued at shutdown finish as cancelled (they showed
  "cancelling" for good after a restart in the same process).
- The watched folder forgets the retry of a file deleted while it waited; a document
  found in the folder unchanged is listed as the watcher's at once.
- A job's embedding progress is recorded at most once a second (and its last), and a
  failed progress write no longer fails the indexing.
- An mbox message is split only at a `From ` line after a blank line (CRLF too): a body
  line beginning "From " in an unescaped mailbox split the message in two.
- What-if picks the questions it can ask again in the trace archive's query (it read up
  to `TRACE_STORE_MAX_ROWS` summaries to keep 100); the sqlite job store no longer
  counts its table on every new job; a background batch refused for its rate leaves no
  job behind, and one refused for too many batches costs no tokens; a summary no longer
  counts each document's passages a second time.
- UI: after a workspace switch the corpus panel no longer flashes "Upload a document"
  while a newer listing is on its way.
- UI: the workspace list is read again (backing off) after a failed first read; a batch
  is followed in the workspace it was started in (reopened from another, it was
  forgotten); Start and Resume can't run two poll chains; a folder dropped while the
  workspace changes is not uploaded to the new one, and "Checking N files…" shows while
  it is hashed; dialogs scroll on a short screen; the Traces and Unanswered panels start
  afresh in another workspace; the upload limiter can't run one past its limit; another
  tab clearing the site's storage clears the collected quotes and recently deleted list
  here; history sync from other tabs survives a failed read; the phone document viewer
  keeps clear of the notch and home bar; the command palette moves its highlight off a
  command that becomes disabled; screen readers hear how many traces, ratings or
  commands a filter left.

### Added
- `CROSS_SITE_GUARD` (default `true`) and `ALLOWED_HOSTS` (default `[]`).
- CLI `docrag metrics [--grep TEXT]` (`GET /metrics`, full key).
- MCP: `find_duplicates` (read), and with `--allow-writes` `add_sitemap` and
  `refresh_document`.

Pass 36: Qdrant's browser exposure, a parse blow-up guard, workspace and import fixes,
client and UI fixes. No change to answers, retrieval order or stored data.
**Re-index: none.**

### Upgrading
- `docker-compose.yml` turns Qdrant's CORS off (`QDRANT__SERVICE__ENABLE_CORS: "false"`).
  Nothing in DocRAG used it; a tool of your own calling Qdrant from a browser page
  would need it back.
- `docrag chat` reading questions from a pipe or file exits 1 when any of them failed
  (it went on, and exited 0).

### Security
- Qdrant's loopback port answered browsers from any origin, with no key by default: any
  web page could read every passage or drop the collection, around the API's key and
  pass 35's cross-site guard. CORS is off in the compose file; SECURITY.md shows how to
  require `QDRANT_API_KEY` too.
- A read the browser marks cross-site is refused unless it is a top-level page load
  (`<img src=".../admin/migrate/export">` wrote a bundle on every view of another
  site's page), and an export (`/export`, `/traces/export`, a migration export, a
  backup download) is refused from another site even then. A `CORS_ALLOW_ORIGINS`
  origin's fetch still passes. `ALLOWED_HOSTS=["*"]` now logs at startup that it turns
  DNS-rebinding protection off.
- A document whose text expands past 32 times its size (and 64 MB) is refused: a 1 MB
  CSV with a 64 KB header cell rendered about 1 GB, repeated on every row, and sent it
  whole to the API process. Measured: real documents expand 1.1-1.9 times, a wide
  sparse CSV 15 times.
- The audit log trims downloads first, no longer every row a read key wrote: a read
  key's own share delete could be pushed out by its downloads.
- MCP `add_file` refuses hidden files and folders under `DOCRAG_MCP_FILE_ROOT` too, an
  AI client's settings file (`claude_desktop_config.json`, `mcp.json`, JSON in a Claude,
  Cursor, Windsurf or Zed folder), any file holding `DOCRAG_API_KEY`, and everything
  when the server lists no indexed types.
- CLI: a profile's key goes only to the profile's own server; `--url` or `DOCRAG_URL`
  pointing elsewhere gets the key given for it, or none. `--api-key-file -` reads one
  line, leaving the rest of standard input to `chat` and `verify -`. The chat history
  file is owner-only.
- `GET /watch` shows a key limited to some workspaces only their watched folders, and
  `POST /watch/scan` scans only those. The score report counts a named key's own traces,
  as the trace list does, and needs the full key when decided by ratings.
- Webhooks try each checked address (IPv4 first) and give a hung lookup up after 10 s;
  a `NOTIFY_URL` with a bad port is a clear error, not a 500.

### Fixed
- A workspace can't be deleted while a migration bundle is being unpacked (it lost what
  the bundle had restored into it), and the restored workspace's cached answers are
  dropped as soon as its index is back, not after its originals are stored.
- Cancelling a background import still waiting behind another ends it at once: its slot
  is freed, its spooled file removed, its workspace deletable.
- A restore, rebuild or URL retry that keeps a newer document is a refusal, not a
  failure: no `ingest_failed` notice and no failure metric.
- A second `POST /admin/rebuild` while one runs is a 409 (every original was queued
  twice). Two re-indexes (or version restores) of one document at once: the second is a
  409, decided in the same step that admits the first.
- A URL refresh, a version restore and a URL retry check the free disk space first (the
  scheduled refresh waits for room): a disk too full for the new original left the
  document with none.
- Readiness could fail with a 500 while a backup pass noted a status; a workspace
  deleted mid-pass is no longer backed up again or counted as failing.
- A job cancelled while queued is recorded as cancelled (the stale re-indexer backed off
  an hour from it); repair lists documents that became busy as left; a finished batch
  never reads `done` with no finish time; a shutdown during startup no longer runs the
  lost-index check; a watched folder that fails to start no longer leaves the ones
  started before it running; a document outline lists at most 1000 pages.
- UI: "Ask within these sources" is not offered on an answer across workspaces (it put
  another workspace's passages in this one's basket); a quote saved from a passage of
  another workspace is saved as that workspace's; editing the text in "Check text"
  drops a check still running; closing the viewer stops a "Show all" download; a key
  limited to a deleted workspace no longer switches workspaces in a loop; a lost
  connection or a timeout reads in plain words, not the browser's; a conversation file
  that can't be read says so; a fault applying a finished answer is logged, not lost.
- Accessibility: Escape that ends an input method's composition doesn't close the
  dialog; a closed "Recently deleted" no longer lets Tab leave the drawer; the batch
  dialog keeps focus on its progress line after Start; "Check text" announces a summary,
  not every sentence; on a narrow screen the rail's buttons say whether their drawer is
  open (`aria-expanded`); ⌘/Ctrl shortcuts work on non-Latin keyboard layouts; drawers
  keep clear of a phone's notch; the trace diff and shared answers name drop reasons and
  statuses in words, a new one too.

### Added
- CLI `docrag feedback rate TRACE_ID up|down [--source N]` (`POST /feedback`).
- MCP `create_share` (with `--allow-writes`): a link to a traced answer.

Pass 37: the wrong-key limit, a lost refresh interval, workspace fixes in the UI, and
the review's low findings. No change to answers, retrieval order or stored data.
**Re-index: none.**

### Upgrading
- A client past `FAILED_KEY_ATTEMPTS_PER_MINUTE` now gets 429 for every request until
  its allowance refills, the right key included. Other clients at the same address (or
  the same IPv6 /48) wait with it.
- A server that had lowered `SHARE_TTL_DAYS` closes the older links past the new term at
  once (and the next new share purges them).
- With `RATE_LIMIT_PER_MINUTE` set, `/questions/verify` spends a token per sentence and
  `/traces/what-if` one per question it re-runs: a client checking long texts may now
  get 429.
- `X-Workspace: default` is the default workspace, also with workspaces off (it was a 404,
  or a 400 with them off).
- **A question can no longer switch to a paid provider unasked.** With
  `ALLOWED_REQUEST_PROVIDERS` unset, a per-question `llm_provider` may be `LLM_PROVIDER`,
  `ollama` or `openai_compatible`; `openai` and `anthropic` must be listed (e.g.
  `ALLOWED_REQUEST_PROVIDERS=["ollama","openai"]`). The UI's provider choice follows.
- **MCP `add_file` needs `DOCRAG_MCP_FILE_ROOT`.** Unset, it sends nothing (it used to
  send any file the user could read). Set it to the folder files may come from.
- Docker Compose sets `PARSE_MEMORY_LIMIT_MB=2048` (`0` in `.env` turns it off). Every
  format of the mixed eval corpus (PDF, DOCX, XLSX, PPTX, ODT, HTML, Markdown) indexes
  under it; a document whose parser needs more is refused with a message naming it.
- Publishing the CLI to PyPI now runs in the `pypi` environment: add it to the trusted
  publisher on PyPI (and create it in the repository's settings) before the next release.

### Security
- The wrong-key limit didn't slow guessing: the key was compared before the limit was
  looked at, so a client past it still had every guess judged, and the right one let in
  — only a wrong guess's status changed (401 to 429). The limit is now checked first.
  A client whose allowance is spent is also no longer the first forgotten when 10,000
  other addresses come by (which handed it a fresh allowance). Refusals count in
  `docrag_auth_failures_total{reason="locked_out"}`.
- `API_KEYS_FILE` was read again only when its modification time or size changed, so a
  key swapped for another of the same length with the timestamp kept (`cp -p`,
  `rsync -a`) stayed accepted until a restart. Its inode and change time count too.
- The CLI printed answers, passages and names as stored: a document holding terminal
  escape sequences (`ESC]52;…` sets the clipboard) ran them. On a terminal they are now
  shown as `�`; piped output is unchanged.
- New `METRICS_KEY`: a scrape-only key for `GET /metrics` and nothing else, so Prometheus
  needn't hold a key that can delete or export the corpus.
- MCP: new `DOCRAG_MCP_URL_HOSTS` limits the hosts `add_url` and `add_sitemap` may fetch
  (a URL an agent was talked into can carry data out). SECURITY.md now says the
  key-in-file check reads plain-text files only.
- `GET /admin/migrate/export/{id}` (the whole server in one file) is recorded in the audit
  log (`admin.migrate_download`).
- `docrag migrate verify` caps a bundle's `manifest.json` at 64 MB.
- `/health/ready`, which needs no key, answers from the last second's check instead of
  calling Qdrant and Ollama per request.
- `/questions/verify` and `/traces/what-if` count each sentence or re-run against
  `RATE_LIMIT_PER_MINUTE`, as a batch counts its questions (one token covered up to 20
  and 100 retrievals).
- Release: the CLI's build backend is pinned, and PyPI publishing is its own job in the
  `pypi` environment, holding the OIDC token without building anything. The Docker build
  runs `npm ci --ignore-scripts`.

### Added
- `POST /search` takes `history` (additive): a follow-up is rewritten with its
  conversation before searching, as an answer's retrieval is, and `searched_as` says
  into what. `harness retrieval --server` sends it, so follow-ups are scored as the
  local mode scores them.
- `harness sweep` can vary `fused_top_n` and `rerank_candidates` (one retrieval run per
  value; the other settings are still replayed). Defaults are unchanged.
- `make verify-image DOCRAG_VERSION=X.Y.Z` checks a released image's cosign signature.
- Alert `DocragKeyGuessing` (many wrong-key requests in 10 minutes).
- UI: a greyed-out command palette entry says why; importing a shared conversation from
  another workspace says which one it was filed under; the API key field is kept out of
  the browser's password manager (`autocomplete="off"`).

### Fixed
- A refresh interval changed (`PATCH /documents/{name}/refresh-settings`) while a
  refresh or re-index of that document was fetching or queued was put back to the old
  one when the job wrote. The job now keeps whatever interval the document holds when
  it writes.
- UI: the Inspector's Retrieval and Trace tabs said "no longer on the server" for a
  conversation from another workspace: the trace was asked for in the workspace in use.
- UI: the chat header's workspace select switched on every arrow key (each switch a new
  conversation), offered the default workspace to a key that can't use it, showed the
  wrong name when the workspace in use wasn't listed yet, and stayed usable while an
  answer streamed in another conversation. It now behaves like the workspace bar.
- UI: "Import as conversation" on a shared link filed it under the workspace in use, so
  its citations, Retry and follow-ups went there; it is filed under the share's.
- UI: opening a collected passage or quote from another workspace switched to it,
  replacing the open conversation with a new one; the viewer now reads it there.
- On a freshly started server, two requests arriving together could each build the same
  store (traces, query log, audit, shares…): one failed with a 500 (`database is
  locked` switching SQLite to WAL, or `duplicate column name` upgrading its table), and
  what the discarded store recorded was lost. Stores are now built once, the WAL switch
  waits briefly for a busy database, and a column another process added meanwhile is
  not an error. Found by the live end-to-end run.
- Lowering `SHARE_TTL_DAYS` now shortens links already made (their expiry was fixed
  when each was created).
- Bulk re-index (`POST /documents/reindex`, `AUTO_REINDEX_STALE`, repair) could queue a
  document twice when a manual re-index and the background pass met; each is now
  admitted only while nothing else of the name is in flight (reported as in progress).
- A scheduled URL refresh that downloaded the bytes already indexed (a site sending no
  ETag or Last-Modified) queued an indexing job each pass; it now counts as unchanged.
- `X-Workspace: default` answered 404; it is the default workspace, as everywhere else.
- A sitemap's robots.txt fallback now reads a gzipped robots.txt, as the main path does.
- Eval: the `dense` and `sparse` arms ignored an example's `filenames` and `tags`;
  `harness calibrate` crashed with query expansion or decomposition on, and scored
  follow-ups unrewritten.
- A streamed answer's `error` frame now carries `status_code` when the failure has one
  (additive), so a Continue whose trace is gone stops offering itself.
- UI: a second shared link opened over the first kept showing (and importing) the first;
  the shared view's buttons sat below a phone's screen edge.
- UI: a stage name the UI doesn't know, after text started, showed "retrieving…" under
  the half-written answer; malformed stream frames gave an empty error, "Lost the
  connection" or the word "undefined" in the answer.
- UI: with a citation preview open, the first Escape after ⌘K closed only the preview.
- UI: "answering in another tab" could lapse while that tab, hidden and throttled, was
  still answering; the trace list blanked and lost its scroll on an answer-filter change;
  traces cached under one API key stayed shown under another; and a cached trace showed
  "loading" before appearing.

Pass 38: a whole-codebase review: client path segments, the Docker defaults, the
follow-up search's slot, and workspace, key and scope fixes. No change to answers,
retrieval order or stored data. **Re-index: none.**

### Upgrading
- **Docker Compose runs Qdrant's `-unprivileged` image** (uid 1000, same version). A new
  one-shot `qdrant-storage-owner` service hands the `qdrant_storage` volume to the user
  the Qdrant image runs as before it starts (a `chown` once; it does nothing
  afterwards), so an existing volume carries over. A `.env` whose `QDRANT_IMAGE` still
  names the root image keeps working (the volume is handed back to root); delete that
  line to get the unprivileged one.
- `.env.example` no longer sets `PARSE_MEMORY_LIMIT_MB=0` or `QDRANT_IMAGE`: a `.env`
  copied from it turned compose's 2048 MB parse cap off and froze the Qdrant pin. Check
  a `.env` made that way and delete both lines unless you chose them.
- The API image starts under `tini` (`ENTRYPOINT ["/usr/bin/tini", "-s", "--", ...]`),
  which reaps leftover parse processes without compose's `init: true`. A deployment that
  overrides the entrypoint is unaffected.
- `QDRANT_PIDS_LIMIT` and `OLLAMA_PIDS_LIMIT` (compose, default 1024) cap those
  containers' tasks.
- `METRICS_KEY` must differ from `API_KEY` and `API_READ_KEY` (startup refuses it).
- A failed scheduled backup's webhook (`backup_failed`) no longer carries the copy
  command's output or an exception's text (they can hold bucket paths or signed URLs);
  the server log has them.
- A legacy workspace literally named `default` (made before the name was reserved) keeps
  its scheduled backups in `BACKUP_DIR/_default`; the backups already in
  `BACKUP_DIR/default` stay the default workspace's. `DELETE /workspaces/default` on
  such a workspace is now a 409 (keys, shares and backups can't tell it from the default
  one); export its documents with `X-Workspace: default` and import them elsewhere.
- Releases: a pre-release tag (`v0.3.0-rc.1`) no longer moves `latest`/`latest-ocr` and
  is published as a GitHub pre-release; the tag must match `cli/pyproject.toml` too.

### Security
- The CLI and MCP sent a document name's `..` segments on to the server, and the HTTP
  client resolved them: MCP `delete_document("../backups/<file>")` (with
  `--allow-deletes`) deleted a backup, and other names reached shares, jobs, imports and
  the answer cache. A name or id with an empty, `.` or `..` part is now refused before
  anything is sent.
- `/search` with `history` made its follow-up rewrite (an LLM call) before taking a
  question slot or checking the workspaces asked for: a read key could hold every
  request thread waiting on the model, and a refused workspace still cost the call.
- An address past the wrong-key limit also locked out the Prometheus scrape (one proxy,
  one address for everyone), so the key-guessing alert couldn't fire. `/metrics` with
  `METRICS_KEY` is answered during a lockout; `doctor` warns when `ALLOWED_HOSTS` names
  a public host but `FORWARDED_ALLOW_IPS` is unset, and when `METRICS_KEY` is short.
- A page on another port of this host, or a sibling subdomain (`same-site`), could make
  the server write an export bundle with an `<img>`; such a request to an export route is
  refused unless it is a followed link. A change's `Origin` matched an `ALLOWED_HOSTS`
  name on any port: it must now be that entry's port (or the scheme's default).
- The arm64 OCR image is scanned before it is published, as SECURITY.md says both
  architectures are; the CLI's release jobs pin their `uv`.
- The CLI's plain-http warning skipped any host starting with `127.` (a DNS name such as
  `127.docs.example.com` included): only loopback addresses are skipped now.

### Added
- `docrag search --history-file PATH` and MCP `search_passages(history=)`: a follow-up
  searched as an answer would search it, with the rewrite shown (`searched as: …`).
- `same_host_redirects` on `POST /documents/from-url`, `/documents/archive-from-url` and
  `/documents/from-sitemap` (optional, default false): no fetch follows a redirect to
  another host (the URL's subdomains and parent are allowed). MCP's `add_url` and
  `add_sitemap` set it whenever `DOCRAG_MCP_URL_HOSTS` limits the hosts, so an open
  redirect on an allowed host can no longer carry the URL elsewhere.

### Fixed
- Background sitemap, rebuild and restore imports gave a document up when an upload took
  the queue's room between their check and the reservation (the sitemap after
  downloading the page): they wait for room again, and name what they finally leave out.
- In a batch, a cached answer's self-check could read the previous question's prompt
  passages.
- A what-if refused with 409 (a re-check running) had spent its rate-limit tokens;
  `/query-log/recheck` spent one for up to 100 searches (now one per question).
- `GET /answer-cache` showed a key limited to some workspaces the server-wide totals.
- A manual refresh that found the page unchanged (304) wasn't recorded, so the scheduled
  refresh fetched it again on its next pass.
- `GET /documents` serializes its listing once (it was serialized for the ETag and again
  for the response).
- UI: an edited question dropped "Also search"; "Ask across all documents" and "Ask about
  these" cleared "Also search" (and the latter the upload dates) for the rest of the
  conversation.
- UI: a passage link from another workspace switched the app to it (a new conversation,
  even mid-answer); it opens in the viewer as a collected passage does.
- UI: changing the API key left the old key's traces, unanswered questions, feedback,
  search results and prefetched pages on screen; a trace read under the old key could be
  cached after the change. Saving Settings without changing the key no longer resets it.
- UI: delete and tag-edit failures skipped the key banner and read-only mode, and could
  show a raw error.
- UI: a corpus listing held while history loaded could prune another workspace's
  conversation scopes.
- UI: a batch gone from the server (a restart) left Stop showing; server states are shown
  as words, with a neutral one for a state the UI doesn't know.
- UI accessibility: the composer's hint is tied to the question box and an Enter it held
  back is announced; Inspector's Close is no longer inside its tab list; a closing dialog
  gives focus back (and the page its input) as its exit starts; the selection toolbar can
  be reached with Tab inside the document viewer.
- UI: "Clear history" in the error screen also clears each workspace's recent searches.

Pass 39: speed. Each change was measured before and after, and kept only if it made a
difference. No change to answers, retrieval order, defaults or stored data; the API is
unchanged. **Re-index: none.**

### Changed
- The corpus panel mounts 200 document cards, then 200 more as the end of the list
  comes into view, and filters a moment behind the typing. A finished upload re-renders
  only its own card. Opening a 5,000-document corpus took 21.6 s of main-thread work and
  426k DOM nodes (0.12 s and 24k now); typing 12 characters into its filter took 44 s
  (0.5 s).
- A conversation opens with its latest 20 turns; older ones mount as the view nears
  them, or all at once with "Show N earlier messages". A search hit or a link to an
  older answer mounts down to it. Switching to a 100-turn conversation: 185 → 86 ms.
- Uploads waiting in the queue share one read of the workspace's active jobs
  (`GET /documents/jobs`) instead of each polling its own (50 jobs: 306 → 59 requests),
  and the upload list re-renders only when a job's progress changes. A finished upload
  re-renders only the answers whose sources it changed.
- The API keeps its connection to an OpenAI-protocol LLM (`openai`,
  `openai_compatible`) open for 90 s between calls instead of 5 s: a condense, summary or
  `/questions` call after a pause no longer reconnects (OpenAI, 10 s apart: median 606 →
  459 ms). `openai_compatible` no longer builds a connection pool per call.
- With `WARMUP_MODELS`, the parse server and LiteLLM are warmed at boot too, so the first
  upload and the first question don't pay for them.
- Answer and summary streams are sent from the event loop instead of a worker thread
  per frame (~23 ms of CPU per answer, and a threadpool thread held while waiting).
- A sitemap import waiting for room in a full queue resumes when a document leaves it,
  rather than after a fixed 10 s. URL fetches load the certificate store once (~3 ms a
  page).
- Importing a migration bundle's audit log: 20,000 events 12.9 s → 0.07 s.

### Fixed
- The UI's precompressed `index.html` was downloaded again on every visit: the browser
  revalidated with the compressed copy's ETag, which never matched. It now gets a 304.
- A migration bundle's audit events were checked and added in two transactions, so a
  duplicate could slip in between.
- On a phone, a restored conversation could open about 100 px above its end: the "chat
  history is kept only in this browser" reminder shrank the thread as its answers
  settled, and the browser's scroll clamp read as the reader scrolling up. The thread
  now stays at the bottom when its own height changes; scrolling up still stops it
  following.

Pass 40: fixes from a review of the whole codebase. No change to answers, retrieval,
defaults or stored data; the API's shape is unchanged. **Re-index: none.**

### Fixed
- UI: after Clear on a long conversation, the questions asked next stayed hidden behind
  "Show N earlier messages", which then took a click per two turns. The thread now
  tracks its oldest shown turn by id, and the button shows every earlier turn.
- UI: printing a long conversation (the palette's command or the browser's own) printed
  only its latest 20 turns and the "Show earlier" button; every turn is now mounted
  before the print, and the button isn't printed.
- UI: "Show N earlier messages" pressed from the keyboard dropped focus to the page;
  it now moves to the turn just above where the reader was.
- UI: editing a question asked without a passage searched the page range and dates it
  was first asked with, not the conversation's scope now (Retry and Regenerate already
  used the current one).
- UI: the corpus panel mounts the next 200 cards before the end of the list is reached,
  as intended (the early margin was measured against the page, not the panel that
  scrolls). The command palette's "No matching command" line is no longer an invalid
  list entry, and pointing at a disabled command no longer takes the highlight.
- A URL with a control character in it got a 500 from `/documents/from-url` (and the
  archive and sitemap routes); one such line in a site's robots.txt or sitemap index
  failed the whole sitemap import. It is now a 400, and the import skips that sitemap.
- A fetched page declared as Latin-1 or Windows-1252 could be stored at up to three
  times `MAX_UPLOAD_BYTES` once re-encoded as UTF-8; one that would grow past the limit
  is now kept as downloaded.
- A sitemap page refused because an upload took its name meanwhile sent an
  `ingest_failed` notification and counted as an ingestion failure; it is now a quiet
  refusal, like the other "kept the newer" cases.
- An upload sent without `Content-Length` (chunked) skipped the check for room in the
  temp directory, so it could fill a tmpfs `/tmp` (the container's memory) instead of
  getting a 507. It is now checked as it arrives, and refused once less than 1 MB is
  left.
- `GET /documents/sitemap-imports` showed the full sitemap URL, query string included,
  to read-only keys (a signed URL's token); the query string is now left out there and
  in the audit line of a cancel.
- Reading a sitemap now stops starting child sitemaps after three
  `URL_INGEST_TIMEOUT_SECONDS`, instead of up to twelve in a row while holding a fetch
  slot.
- A sitemap page that never found room in the indexing queue was counted as failed with
  no reason; it now says the queue stayed full.
- A scheduled URL refresh treated an unchanged page as up to date even when
  `CHUNK_SIZE_TOKENS` or the dense model had changed since it was indexed; it now goes
  through a job, which re-indexes it.
- The one-time backfill of document details beside their originals wrote without the
  document's lock, from an older snapshot: a tag change made in between could be
  overwritten. It now takes the lock and leaves details written meanwhile alone.
- CLI: a `Retry-After` of `nan` or `inf` crashed it, and a large one (a proxy's `86400`)
  had it wait a day; waits are now capped at 300 s.

### Development
- `make setup`, `make lint`, `make fmt`, `make help`; `make backend` runs the quick
  lint and type checks before the suite. CI calls `make cli-smoke` and
  `make validate-evals` (every `*_eval.jsonl`, no list to keep in step) and pins uv to
  the release jobs' 0.8.11. vitest is pinned to match its coverage plugin;
  `frontend/.nvmrc` names Node 22. The dev tools' lower bounds match the lock.
- `answers-*.json` and `eval-*-results.json` (written by the eval targets) are ignored.
- `.env.example` lists `OLLAMA_IMAGE` (commented, like `QDRANT_IMAGE`).
- A test that waited a fixed 0.2 s for an identical question to join now waits for it.

Pass 41: dependency updates, Qdrant 1.20, what pass 40 left and two grounding fixes. No change
to answer text, retrieval, defaults or stored data; the API's shape is unchanged. **Re-index: none.**

### Changed
- Qdrant 1.20: compose and CI pin `qdrant/qdrant:v1.20.3` (and `-unprivileged`) by
  digest, and the API needs `qdrant-client` 1.20. A volume written by v1.19.1 opens
  under v1.20.3 as is; set `QDRANT_IMAGE` to stay on the old image.
- Updated: react 19.3, vite 7.3.8, litellm 1.113, uvicorn 0.56, httpx 0.29,
  pydantic-settings 2.16, numpy 2.5.5, python-multipart 0.0.34 and other patch
  releases.

### Fixed
- A scheduled URL refresh treated an unchanged page as up to date when it had been sized
  by the word heuristic (the tokenizer couldn't load when it was indexed), though the
  document list showed it as stale; it now goes through a job, which re-indexes it.
- A sitemap import's status now lists the child sitemaps that couldn't be read, and
  says how many were left unread when reading the index ran out of time; both were only
  in the server log.
- `make eval-ragas` with a local judge (`LLM=ollama_chat/...`) failed before scoring
  anything: the metrics needing reference answers are now left out (with a note) when
  the answers have none, `answer_relevancy` asks an Ollama judge for one completion at a
  time, and the local embeddings give RAGAS the model name it records.
- An answer that declined and then said what its cited sources were about ("[1] and
  [2] are related to company policies …, none of which mention …", "They discuss
  travel and leave [1][2]") was marked `answered`; it is now `insufficient_context`,
  so the badge shows it and it no longer goes back as history like an answer.
- An answer that repeated a year from the question ("Under the 2021 remote work policy,
  …") was flagged as stating a number its sources don't contain; a year the question
  names now counts as supported (other figures are still checked).
- `eval.ragas_runner` turns RAGAS's usage reports to its servers off unless
  `RAGAS_DO_NOT_TRACK` is set.

### Security
- The Docker image now applies Debian's security updates when it is built
  (`apt-get upgrade` in the runtime stage): the pinned `python:3.12-slim-bookworm` base
  carried 20 fixable high-severity issues (apt, glibc, util-linux, pam, openssl, zlib,
  zstd); the built image, OCR variant included, now has none.

### Development
- vitest 5, jsdom 29, jest-dom 8. The frontend coverage floors are re-set for vitest
  5's way of counting (owner-approved; the suite's own coverage is unchanged).
- oxlint 1.97; the React Compiler checks it added are off (this app doesn't use the
  compiler, and they flag its deliberate patterns).
- `with_keepalive` and `with_keepalive_async` share one producer thread.

Pass 42: features (version compare, quotes marked on the PDF, structured extraction, an
S3 bucket watched like a folder), platform options (OpenTelemetry, MCP over HTTP,
sign-in through a reverse proxy), upkeep and four measured experiments. Every new
feature is off until its setting is set; no change to answers, retrieval or stored data
by default; the API only gains paths and fields. **Re-index: none.**

### Added
- **Compare a version with the current original**: the corpus card's version history
  has "Compare with current", showing what changed section by section (removed words
  struck through, added ones marked). `GET /documents/{name}/versions/{version}/text`
  (`current` for the original indexed now) returns a version's text as it parses.
- **The cited quote marked on the original PDF**: opening a citation's original draws
  the page with pdf.js and marks the quoted passage on it, with a note when it isn't in
  the page's text (a table, a picture, a scan) and a button to the browser's viewer.
  pdf.js loads only then; the page's Content-Security-Policy is unchanged.
- **Structured extraction** (`EXTRACTION_ENABLED`): "Extract fields" on the corpus's
  selection reads named fields (a contract's value, its start date, ...) out of each
  selected document in the background, as a table where every value shows its page,
  saved as CSV or JSON. `POST /extractions`, `GET /extractions/{id}`, `docrag extract`.
- **An S3-compatible bucket watched like a folder** (`S3_BUCKET` and the other `S3_*`
  settings): AWS S3, MinIO, Cloudflare R2 or SeaweedFS objects under `S3_PREFIX` are
  indexed into `S3_WORKSPACE` and kept in step (a changed object re-indexed, with
  `S3_DELETE_MISSING` a removed one deleted). `GET /watch` shows it beside watched
  folders. No new dependency; an http endpoint needs `S3_ALLOW_HTTP`.
- **OpenTelemetry traces** (`OTEL_ENABLED`, the `otel` extra): spans for requests, the
  server's outgoing HTTP calls (without their query strings) and each LLM call
  (provider, model and token counts; never the prompt or the answer), over OTLP/HTTP.
- **The MCP server over HTTP**: `docrag-mcp --http` serves its tools at
  `http://127.0.0.1:8765/mcp` behind a bearer token (`DOCRAG_MCP_TOKEN`, 32+
  characters); another host needs `--allow-remote` and `DOCRAG_MCP_ALLOWED_HOSTS`.
  `add_file` isn't offered over HTTP.
- **Sign-in through a reverse proxy** (`TRUSTED_HEADER_USER`, `TRUSTED_HEADER_SECRET`,
  `TRUSTED_HEADER_LEVEL`): behind oauth2-proxy, Authelia and the like, the proxy's user
  is let in (read access by default) and named in the audit log as `user:<name>`; the
  header counts only with the proxy's secret.
- A warning on an upload that is mostly not English while the dense embedding model is
  English-only (the default), pointing at the multilingual model.
- The corpus panel deletes every duplicate copy at once, keeping one of each set.
- The Grafana dashboard charts refused API keys by reason and request time by route.

### Changed
- Updated: FastAPI 0.168 (Starlette 1.10), pypdf 7.3, vite 8, Playwright 1.66, ruff
  0.17, uv 0.13.15, and every GitHub Action to its current version (the old ones ran on
  Node 20). The Docker build stage installs uv into the runtime's own base image (uv
  bookworm images are no longer published).
- Two experiments are available, off and not recommended (measured, no gain):
  `RERANK_PASSAGE_WINDOW=best` and `INSUFFICIENT_CONTEXT_SECOND_HOP`.

### Development
- `api/citations.py` is four modules (`citation_markers`, `citation_checks`,
  `citation_refusals`, `citation_retry`); every name is still importable from
  `api.citations`.

Pass 43: fixes from a read-through of pass 42 (one of them in every OCR install run
with Docker Compose), extraction features, CI guards and measurements. No change to
answers, retrieval or stored data; the API gains one field. **Re-index: none.**

### Fixed
- **Scanned PDFs and images with OCR under Docker Compose** hung until
  `PARSE_TIMEOUT_SECONDS` (300 s) and failed: OCR maps 3-4 GB of address space and
  Compose capped the parse at `PARSE_MEMORY_LIMIT_MB=2048`. Compose's default is now
  4096; a lower cap with OCR installed is warned about at startup and by
  `docrag doctor`, and running out of it fails the document as a memory error
  (Retry once raised) instead of "no extractable text". If your `.env` sets
  `PARSE_MEMORY_LIMIT_MB` below 4096 and you use OCR, raise it.
- **S3 bucket**: an object whose name ingest would store differently (`" lead.md"`,
  with `S3_KEEP_PATHS` `a//b.md`) was indexed under the other name and, with
  `S3_DELETE_MISSING`, deleted again on the next pass. Such objects are now reported
  (`GET /watch`) and left alone; hidden and `~$` lock files are skipped as in a folder.
  A reply that isn't an S3 listing (an HTML page from a proxy, another namespace) no
  longer reads as an empty bucket. The bucket's workspace can't be deleted while it is
  synced, and a bucket and a watched folder feeding one workspace stop startup.
- **OpenTelemetry**: a failed LLM call's span carried the error's message and its
  causes (which can quote the prompt or a provider URL with credentials): only the type
  now. A stopped answer is no longer an error span. A request span keeps its query's
  parameter names, not their values.
- **Structured extraction**: jobs are stopped at shutdown and when their workspace is
  deleted; values read as written (`.5%` kept its point, a JSON `null` was the value
  "None", "NOT FOUND in the sources" counted as found, numbered or code-formatted lines
  and `Start date` for `start_date` were missed); a long field list gets the output room
  it needs, and a reply still cut off is marked (`truncated` on the row, in the table,
  the CSV and the CLI). The dialog keeps following an extraction through a failed poll
  (with Resume), and keeps field names in any script (`Prénom`, `合同金额`).
- The extraction dialog took the dark corpus panel's text colour (grey on cream) and,
  in the narrow-screen drawer, was cut off on the left: it is drawn on the page now.
- The PDF viewer's marked-quote mode came back after a failed load only on reload.

### Added
- Extraction: a value's page opens the document viewer at the passage it was read
  from (the table waits behind it); field lists can be saved by name in the browser;
  reopening the dialog follows the last extraction; MCP tool `extract_fields`.
- `docrag doctor` / `GET /admin/doctor` lists the bucket once with `S3_*` set and says
  what is wrong (wrong secret or key, missing bucket, wrong region, no permission).
- Eval: the multilingual set grew to 36 questions over 12 documents (Portuguese and
  Italian added); a new multi-hop set (`eval/corpus_multihop`, 15 questions needing two
  or three documents, 3 unanswerable).

### Development
- CI: `docker-ocr` had never passed: its scanned PDF was generated by an inline script
  whose own apostrophe ended the shell's quoting, so an empty file was uploaded. The
  generator is `.github/ci/make_scanned_pdf.py`; the job also runs on pull requests
  that touch the image, the parsers or CI; actionlint with shellcheck lints every
  workflow (`make lint-ci`).
- Image builds: the Dockerfile's `apt-get upgrade` (Debian's security fixes) was kept in
  the build cache from the first build that ran it, so CI and release images could ship
  weeks of fixes behind (a fresh build was 24 packages ahead, with fixable HIGH
  advisories). CI and release builds pass `APT_REFRESH` (the day; the release run),
  which re-runs it.
- TypeScript 7.

Pass 44: fixes from a read-through of pass 43, opt-in multi-hop retrieval, upkeep and CI.
No change to answers, retrieval defaults or stored data; no API change. **Re-index: none.**

### Fixed
- **MCP `extract_fields`**: a failed check on the extraction (the server busy or briefly
  gone) ended the tool with the job still running on the server, a model call per
  document with nobody reading it. Busy replies are retried; giving up, or a cancelled
  call, stops the job.
- **Structured extraction**: a line reply whose value held braces (`formula: {"a": 1}`)
  was read as a JSON reply naming none of the fields, so every field read "not found".
  One whose braces held another field's name (`config: {"vendor": "x"}`) replaced that
  field's value.
- **Corpus panel**: a card shrank when it lost focus (its remembered size was dropped
  while focused), moving what sat below it, such as the bulk bar under the pointer.

### Added
- `MULTI_HOP_RETRIEVAL` (`off` by default; `entities` or `model`): before answering, a
  second search for what the best passage points to ("run by the data platform team"
  for "who leads the team that runs Project Kestrel?"), its passages taken in turn with
  the question's. Measured on the
  multi-hop set (production chunking with distractors): `entities` lifts chunk recall@6
  0.644 → 0.678 and cited precision, but not facts stated (0.533 either way, qwen2.5 and
  gpt-4o-mini), at about 1 s more per question; `model` changed nothing. Off by default.

### Development
- CI: secret scanning (gitleaks) and the eval baseline guard also run on pushes to
  `main`; a weekly `eval-prod` job runs the production-chunking retrieval evals
  (`make eval-retrieval-prod`), now with the multi-hop and multilingual sets against
  baselines of their own.
- Dependencies: FastAPI 0.168.3, uvicorn 0.58, pypdf 7.4.2, LiteLLM 1.114.2, mcp 2.4,
  OpenTelemetry 1.46.2, vite 8.4.4, Playwright 1.66.1 and other patch releases.
  `tokenizers` stays at 0.23 (fastembed and LiteLLM require < 1.0).
- The document viewer's passage and the app's file drop and viewer dock moved out of
  `DocumentViewer.tsx` and `App.tsx` into their own modules.

Pass 45: structured extraction on long documents, other fixes from a read-through, and
an extraction test set. No change to answer or retrieval settings; the API gains one field.
**Re-index: recommended** (`docrag reindex --stale`, or by itself with
`AUTO_REINDEX_STALE`): `CHUNKER_VERSION` is 10, so documents indexed before are listed as
stale. They keep answering until then. It matters most for RTF files, OpenDocument texts
with footnotes or text boxes, Word files with non-breaking hyphens and XML files with
elements named `style`, `script` or `template`, whose text was read wrongly (below).

### Changed (pass 45)
- `POST /extractions` refuses (422) two fields whose names differ only in case, spaces,
  `_` or `-` (`start_date` and `Start date`): both columns always got the same value.
- A long document with many fields takes a few model calls instead of one (below). The
  rate limit still counts one per document.

### Fixed (pass 45)
- **Structured extraction on long documents**: the passages for all fields were cut to one
  prompt in document order, so fields stated late in a document read "not found", and the
  prompt could be three times its size limit. Fields are now asked in groups in which
  every field's two best passages fit. On the new test set (qwen2.5, twenty fields at
  once), right values went from 87% to 100%, and those citing the passage that states them
  from 81% to 96%; with ten fields at once the latter went from 70% to 98%.
- **Structured extraction**: a value written as a list under its field's name was read as
  "not found", and so was one whose name came first as a heading, without its value.
  Searching a long document no longer calls the model when query expansion,
  decomposition or multi-hop search is on. A row says when the model server read only
  part of the prompt (`prompt_cut`).
- **`S3_EXCLUDE`** left out files by name but not folders: with `drafts` excluded,
  `drafts/plan.pdf` was still indexed. **Check your bucket's index:** documents already
  indexed from an excluded folder stay until you delete them (the corpus panel, or
  `docrag delete NAME`).
- **`docrag extract`**: Ctrl-C, or an error while following it, left the extraction running
  on the server. It is cancelled now, and a passing error is retried.
- **MCP `extract_fields`** marks its table as document text, not instructions, as the
  other tools do.
- **`BACKUP_COPY_COMMAND`** no longer receives `METRICS_KEY` in its environment.
- **Comparing versions**: one changed word in a section of more than 1,500 words was shown
  as "it was rewritten". The change itself is shown now.
- **Repeated passages**: when the next sentence didn't fit beside the overlap, the end of a
  passage was indexed twice, there and as a passage of its own (about one passage in
  twenty in long Markdown documents). Only the passage of its own holds it now.
- **`docrag sync --delete`** removed the documents of a subfolder it couldn't read (no
  permission, a share that dropped out) as if their files were gone. It now deletes
  nothing, names the folder and exits 1; `--force` deletes anyway.
- **RTF**: dashes, curly quotes and bullets written as RTF words were dropped ("2019–2024"
  was indexed as "20192024", "isn't" as "isnt"), and a file saved by macOS TextEdit had
  its lines run together.
- **OpenDocument text**: a footnote's number and text were read into the line ("40" with
  note 1 became "401"). Notes follow their paragraph now, as in Word files, and a text
  box's paragraphs are separate lines.
- **Word**: a non-breaking hyphen was dropped ("clause 4-5" read as "clause 45").
- **XML**: the text of elements named `style`, `script` or `template` was dropped.
- **Files refused whole for one odd part** are read now: a JSON Lines file with a raw
  U+2028, U+2029 or U+0085 in a string, a PowerPoint deck with a shape without geometry
  or a notes page without a text box, a mail (and the mailbox holding it) with a malformed
  address header, and a web page with a malformed `<![…>`.
- **Sitemaps**: one malformed URL in the list failed the whole import. It is left out.
- A damaged zip sent to `/documents/archive`, `/import`, `/backups/verify` or
  `/admin/migrate/import` could give a 500; it is refused as not a zip, and
  `docrag migrate verify` reports a damaged bundle instead of ending in a traceback.
- `docrag import --background` and the other commands that follow an import no longer give
  up at the first dropped connection.

### Development (pass 45)
- `make eval-extraction` scores structured extraction against documents with known values.

Pass 46: fixes from a full review of the codebase, and a short README. No change to answer
or retrieval settings; the API only gains two routes. **Re-index: recommended** (`docrag
reindex --stale`, or by itself with `AUTO_REINDEX_STALE`): `CHUNKER_VERSION` is 11, so
documents indexed before are listed as stale. They keep answering until then. It matters
most for PDFs, OpenDocument files, CSV files saved by Excel, subtitles, and mail or web
pages in an older character set, whose text was read wrongly (below).

### Added (pass 46)
- `docrag ask --questions FILE --since ANSWERS.json`: shows only the answers that changed
  since an earlier `--json` run and exits 4 when one did, for a nightly job.
- `CHAT_COMPLETIONS_ENABLED` (off by default): `/v1/chat/completions` and `/v1/models`, so
  chat apps and scripts written for the OpenAI format can ask your documents. Answers list
  their sources; the key is sent as `Authorization: Bearer`. See `docs/cli.md`.

### Changed (pass 46)
- The README is an eighth of its length. The rest moved to pages under `docs/`: features,
  architecture, command line, getting documents in, operations, evaluation, development.
- `docrag backup restore` exits 1 when documents were left out because the indexing queue
  was full, and names them; `docrag add-url --sitemap --wait` exits 1 when the time ran
  out or the import was cancelled. Both exited 0.
- `docrag add-url --dry-run` is refused (exit 2) without `--sitemap`: it added the page for
  real. So is `--archive` with `--folder` or `--name`, which were ignored.
- Moving a server keeps the settings of a workspace the target already has, and counts a
  document whose original the bundle doesn't hold as failed.
- With `FRONT_MATTER_TAGS`, re-indexing an unchanged Markdown file keeps the tags edited
  since. Turning the setting on no longer tags files already indexed until they change.

### Fixed (pass 46): data that was lost
- **Deleting a name that is a folder** (`DELETE /documents/reports`) removed the kept
  earlier versions of every document in it.
- **Moving a server** (`docrag migrate`) said "0 failed" for documents it had refused, or
  had no original of. They are counted and named.
- **An import cut off by a restart** was deleted when Qdrant wasn't up yet at the next
  start. The server waits for Qdrant now, and keeps the import if it doesn't answer.
- **`docrag sync --delete`** deleted a document whose file name holds a `"` on every
  second run.
- **A file name that isn't UTF-8** (possible on Linux) stopped a whole watched folder, and
  ended `docrag ingest` or `docrag sync` in a traceback. That file is named and left out;
  the others are indexed.
- **In the browser**: a refused API key emptied the saved scopes of conversations; on load,
  a newer compact copy could replace a long conversation's full history; and a saved
  answer switched off the protection of long conversations across tabs.

### Fixed (pass 46): text read wrongly
- **PDF**: in documents of three pages or more, a first or last line ending in `: 123` or
  `-123` ("Invoice No: 1042", "2024-03-04", "Total: 12") was taken for a page number and
  dropped. A table with a wrapped cell was indexed twice.
- **Web pages** at an address ending in `.php`, `.md` or another code or text suffix were
  indexed as raw HTML. **Delete and add again** a page already stored that way.
- **Older character sets** (`iso-8859-1`, `gb2312`, `shift_jis`, `euc-kr`) are read as
  browsers read them, and an unknown one no longer fails the page or its whole sitemap.
  XML files in a declared encoding other than UTF-8 are read in it. A web page stored
  garbled has to be deleted and added again.
- **Zips made on a Mac** had garbled names for accented letters. Importing one again adds
  the correctly named document beside the garbled one.
- **Email** with a blank plain-text part lost its HTML text, and one without a declared
  character set could be garbled.
- **OpenDocument**: text boxes anchored to the page and numbered paragraphs were dropped,
  comments were read as cell values, and a cell merged downwards lost its value on the
  following rows.
- **CSV**: Excel's `sep=;` line was read as the header, and a quoted value after a comma
  and a space was split. **Subtitles** in YouTube's style were indexed twice.
  **PowerPoint** text boxes sharing the title's id, and **RTF** first-page headers and
  footers, are read.
- **OCR**: transparent pictures and sideways phone photos are read, and a page that fails
  is named in the job's warnings.

### Fixed (pass 46): answers and search
- **Searching several workspaces**: one that found nothing hid the closest passages of the
  others; archived documents came first; a document in another searched workspace was
  called missing; a follow-up search lost its original wording.
- **"Not in your documents"** is also recognised in German, French, Spanish, Italian,
  Portuguese, Dutch, Chinese and Japanese when the refusal cites a source, and a partial
  answer with a real figure is no longer marked as a refusal in them.
- **Checking an answer**: "between twenty and thirty", "9am", "10GB" and a year in a
  Japanese question were flagged as unsupported numbers, and `docrag recheck` said
  unchanged answers no longer held. A check refused as busy no longer counts against the
  rate limit.
- **Continue** could split a number ("1 20" for 120). Chinese and Japanese search results
  are highlighted, and follow-up suggestions ending in "？" are kept.
- An answer in another language than its documents was marked "not backed by its cited
  passages", sentence after sentence, and a saved one said to no longer hold: the check
  compares words, which two languages don't share. Such sentences now have the status
  `other_language` (in `verification` and `/questions/recheck`) and only their figures are
  compared; they are not verified. A recheck still says to look again once a cited passage
  has changed.
- "1.200 Euro" and "48 000 euros" are the same figure as "1,200" and "48,000" when an
  answer's numbers are checked.
- A citation after the full stop ("…25 days. [2]", also "[1], [2]") was checked as a
  sentence of its own, and its sentence against every source instead of the cited one.
  Without a space before it ("…25 days.[1] Next…"), two sentences were checked as one.

### Fixed (pass 46): operations and the command line
- **A refused request** whose text holds half an emoji, or `NaN` as a number, answered 500
  instead of 422, on every route that takes JSON.
- **`docrag reindex --stale`** and the UI's "Re-index" for all out-of-date documents said
  nothing of those with no original kept, which have to be uploaded again. They are named,
  and the command exits 1; with `--json` its notes go to stderr.
- **Continue on an answer cut mid-sentence** went on after the citation added at the cut
  ("with up to [1]5 unused days"); it goes on from the model's own last word, also after a
  Continue that failed part way.
- **The conversation header ran over the Sources panel** when it showed a hosted model's
  cost, on ordinary laptop widths (1360 and 1440 px) too. In a narrow column the token and
  cost label and the scope chip are now hidden; closing a side panel brings them back.
- **The first upload or question on a new server answered a bare 500** when the
  connection to Hugging Face dropped while the models were being downloaded; it says the
  models couldn't be loaded and what to check.
- **A document whose indexing failed because Qdrant went away** said "unexpected server
  error"; it says the vector store is unavailable, and is counted as that in the metrics.
- **A migration bundle written in the background** stayed on disk when the server stopped
  before it was collected, though nothing could download it any more.
- A backup drill crashed on the damaged file it should have reported, and a restart cleared
  the alarm of a failed backup. `docrag doctor` no longer warns that keys can be guessed
  when wrong keys are already limited. Temporary files of a migration cut off by a crash
  are removed at the next start.
- Importing a sitemap again could store a page twice, and lost the `folder` of two pages
  with one name. Refreshing a document with a long name in a folder always failed. The
  real name in `Content-Disposition: filename*=` is used. The page count was one short
  when the last passage ran onto the last page.
- `docrag ask --questions` lost the finished answers when a later request failed, and
  ignored `--format markdown`. `docrag ingest --keep-paths` ignored the flag for a zip.
  `--json` is one JSON value in `extract`, `sync`, `check --repair`, `shares delete` and
  `feedback rate`. A file that isn't UTF-8, and a mistyped `--url`, give a message instead
  of a traceback.
- **Interface**: text in the dark side panels is readable in the light theme; Search,
  Select, All, Delete no longer deletes the open conversation when it doesn't match; one
  failed poll no longer hides running jobs; "Why this answer?" describes summaries and
  picked passages correctly; focus returns to the row after cancelling a delete; and
  several messages that stayed too long are cleared. On a phone, the menu of a
  conversation opened behind the rows below it, so Rename couldn't be tapped; and a
  group's heading ("Pinned") cut off the Delete button of its first conversation.
- Adding a sitemap to a folder a second time reported its unchanged pages as failed.
- Two servers starting at once on a new Qdrant over gRPC (compose's setting): the second
  failed its first request or backup with "already exists".
- MCP: `index_status` names the pages a sitemap import left out; `recheck_answer` marks its
  quotes as untrusted text, as the other tools do; `create_share` says an answer was cut
  off, and when it was asked; notes on an answer name the MCP tools, not `docrag` commands;
  the server no longer logs every request to stderr; `read_document` says
  which passages it shows ("passages 2-3 of 6").

### Development (pass 46)
- `harness diff` scored inventing an answer to an unanswerable question as better than
  refusing it. The committed answer baselines keep their rows, so a small drop is reported
  as within noise when it is.

Pass 47: fixes from another full review, and a README half as long. No change to answer or
retrieval settings, nor to the API. **Re-index: only the files named here.**
`CHUNKER_VERSION` stays 11, so nothing is listed as stale and uploading the same file again
answers "unchanged": run `docrag reindex FILE` (it needs stored originals; without them,
delete the document and upload it again) for

- PDFs with filled-in form fields;
- emails (`.eml`, `.mbox`) sent through a mailing list, or with several text parts;
- CSV and TSV files whose first header cell is empty (pandas writes these);
- HTML with merged table cells or highlighted code, and Word files with merged table cells,
  or text boxes inside a table;
- WebVTT and Teams transcripts;
- PowerPoint files with SmartArt or equations;
- Markdown with embedded pictures (a Google Docs export).

An `.eml` file added by URL whose text shows its own headers was stored damaged: delete it
and add the URL again. So with an `.rtf` or `.mbox` URL that failed to index.

### Changed (pass 47)
- The README is under 700 words. Its troubleshooting entries are in
  `docs/troubleshooting.md`.
- `docrag backup` refuses `--dry-run`, `--only` and `--background` with anything but
  `restore` (exit 2): `backup delete NAME --dry-run` deleted the backup.
- `docrag extract` exits 1 when the job was cancelled. `docrag-mcp` refuses flags it
  doesn't know, and reads `--port=9000`; it ignored both.
- Files in hidden folders of a zip (`.git/`, `.obsidian/`) are left out, as the folder
  watcher leaves them out.
- A key limited to some workspaces no longer sees whole-server moves or can cancel them
  (404), and its audit lines don't name other workspaces.
- The light multilingual model reads 128 tokens of a passage, not 512: the server warns
  when `CHUNK_SIZE_TOKENS` is larger, and `docs/documents.md` gives the sizes to use.
  Changing them marks its documents as stale.
- Deleting a shared link asks first.

### Fixed (pass 47): data that was lost
- A document cut off half way (Qdrant went away while it was written) counted as whole for
  the folder watcher, URL refresh, sitemap import, re-indexing and `docrag sync`, and was
  never repaired.
- Pressing Verify on a backup erased its failed restore drill, and a failed off-site copy
  was forgotten at a restart.
- With the embedding model unavailable at startup, interrupted imports were deleted and
  scheduled backups stopped. Interrupted re-indexing wasn't resumed while Qdrant was still
  starting.
- `docrag sync --adopt` tagged a document as its own though its upload had failed, and a
  later `--delete` removed it. A file renamed only by letter case stayed indexed twice.
- The eval harness sent `DOCRAG_API_KEY` to another server when `--key-env` named a
  variable that wasn't set.
- In the browser: a second tab replaced a long conversation with its shortened copy and
  saved scopes with an older list; a failed listing could prune scopes.

### Fixed (pass 47): text read wrongly
- Emails: every text part is read, not only one (a mailing list's footer took the
  message's place).
- PDFs: the values typed into form fields. CSV and TSV: an empty first header cell moved
  every value one column. HTML: merged cells, captions, words split by inline markup, and
  the lines of highlighted code.
- Word: values after a merged cell, text boxes read three times, a footnote inside a
  heading. PowerPoint: SmartArt and boxes holding an equation. Transcripts: the speakers'
  names, and `&amp;`. Markdown: embedded pictures are no longer indexed as text.
- A file fetched by URL is re-encoded only when it is read as text.
- A model's reply padded with hundreds of spaces no longer holds up the server while its
  extracted fields are read.
- A web page that keeps failing to index is tried less and less often, and notifies once,
  not every hour.

### Fixed (pass 47): answers and search
- `/v1` streaming no longer sends the answer twice when the model repeats a source's
  header. Continue keeps its button when the answer is still cut off, holds the answer to
  the pages the question was limited to, and its trace names the right model.
- With multi-hop search on, a failed second search keeps the finished first answer.
  `CONTEXT_NEIGHBOR_MAX_CHARS` no longer cuts the start of the passage found.
- Fewer false warnings: a list's numbers aren't sentences; "2026-03-01" is "March 1",
  "09:00" is "9:00", "31st" is "31", and "no one" isn't a figure; Polish and Turkish
  answers over English documents aren't compared word for word. "[2] states that …" is
  checked against source 2, not credited to the sentence before.
- "I'm sorry, but the documents do not …" and "do not explicitly state …" are refusals;
  "The policy states that the allowance does not include alcohol" is an answer.
- Citations added afterwards no longer break Markdown tables and code blocks. A retry that
  cites only sources that don't exist no longer replaces the first answer.
- Extraction reads `【1】`; follow-up suggestions in bold are kept; picked passages keep
  their date; `/config` survives a malformed `OLLAMA_BASE_URL`.

### Fixed (pass 47): operations and the command line
- One failed workspace listing no longer reports backups as failing until the next one. A
  notification that couldn't be sent no longer silences its kind for an hour. Workspace
  settings that couldn't be saved don't apply. A rebuild keeps front-matter tags. The
  watcher waits out a workspace that is closed for a moment.
- The document listing answers 304 behind a compressing proxy.
- `docrag migrate verify` also reads the bundle's shares and audit log.
- Error lines instead of tracebacks: a key file saved with a byte-order mark works, a
  `--workspace` with an accent, a file name that isn't UTF-8 with `--skip-unchanged`, a
  missing eval dataset, `| head`.

### Fixed (pass 47): the web UI
- On a phone the Reader/Engineer switch was two blank buttons.
- An API key works where the browser's storage is blocked or full.
- A second citation in the same PDF is marked too. The find counter follows the match when
  more passages load.
- The question box no longer takes the keyboard when an answer ends while you type
  elsewhere. Cancel in a confirm gives focus back to its button.
- A server bundle, batch or extraction started in a dialog goes on being followed when the
  dialog is closed. Comparing versions of a long document no longer times out at 15 s.
- Status: finished jobs that couldn't be read aren't "None kept"; "Restore only…" says what
  was left out; "only partly saved" doesn't flash; a recheck is repeated after a busy
  server; "Check text" announces numbers that differ; a citation's label names its page.
- Printing leaves out a docked document.

### Development (pass 47)
- `harness answer --resume` refuses a partial file written with other settings, and
  `--server` with `--arm` is refused. `make eval-replay` uses CI's model and tolerances.
- The summary eval measures wrong numbers; it dropped the count before.

Pass 48: less memory and CPU, on the server and in development, and long documents that
small models refused to summarize. The API is unchanged. **Re-index: none.**

### Changed (pass 48)
- `OLLAMA_NUM_CTX` defaults to 16384; it was 0, which left the context window to Ollama.
  Where Ollama used its largest, llama3.1:8b took 23 GB and now takes 7; where it used 4096,
  a full prompt lost its beginning, and the model now takes somewhat more memory. A `.env`
  with `OLLAMA_NUM_CTX=0` keeps the old behaviour: remove the line to get the new default.
- `RERANKER_IDLE_UNLOAD_SECONDS` defaults to 1800; it was 0 (never). After half an hour
  without a question the reranker's 0.7 to 0.8 GB are given back, and the next question
  waits about half a second longer. `0` keeps it loaded.
- Indexing gives the embedding model 8 passages at a time, not 64: one document takes about
  a quarter of the memory. Vectors differ from earlier ones by rounding only, so nothing
  needs re-indexing.

### Added (pass 48)
- `docrag doctor` warns when Ollama holds a context window that wastes memory or is too
  small for a full prompt, while `OLLAMA_NUM_CTX` is 0.

### Fixed (pass 48)
- Two documents indexed at once could get the server killed for memory at the compose
  file's default limit of 4 GB.
- A summary of one long document, with no focus given, could answer that the document
  doesn't contain enough information: small models (llama3.1:8b, qwen2.5) took up the
  prompt's offer to call a part irrelevant. It is only offered when the summary has a focus.
- A summary *with* a focus ("the deposit") could say the same of a document that states it:
  llama3.1:8b, the default model, did for 11 of 16 topics. Each part is now asked about the
  focus by name, and it did for none.
- `OLLAMA_NUM_CTX` larger than the model reads (llama3 and gemma2 read 8,192 tokens): Ollama
  lowers it without a word, and a long prompt lost its beginning, the rules for grounded
  answers. The server now reads what the model got when it loads it, and fits prompts to
  that. `docrag doctor` names the number to set.
- `docrag sync` of a file renamed by letter case only failed on every run where originals are
  kept (`RAW_DOCUMENT_DIR`), and the file's changes were never indexed. It keeps the name it
  is indexed under.
- An HTML table whose cells are merged both ways could grow without end: a page of 1.8 MB
  became 49 million characters and took 46 seconds. Merged cells now stop at 1,000 columns.
- `docrag-mcp` told clients an empty version.

### Development (pass 48)
- The backend suite with coverage takes about a fifth of the CPU it did, and no longer loads
  the developer's own Ollama model. The UI tests, `make validate-evals`, `make eval-ingest`
  and `make eval-retrieval` are lighter too.
- CI writes Docker layer caches on `main` only.

Pass 49: files read with their meaning kept, email attachments, a word list, chat
history on the server, and calculations over spreadsheets.
**Re-index: recommended** for spreadsheets, CSV, Word, PowerPoint, OpenDocument, RTF, HTML,
EPUB, email and XML files; only those are listed as out of date
(`docrag reindex --stale`). PDFs, Markdown and every other type are not.

### Added (pass 49)
- `INDEX_EMAIL_ATTACHMENTS` (off) reads the files attached to an email, and messages
  forwarded in it, as part of it: "invoice.pdf › Totals". Off, the upload's result now says
  how many were left out; it was only in the server's log.
- A word list per workspace: "PTO" means "annual leave". A question that uses a term is
  searched and ranked with its meaning too. In Settings → Administration, `docrag glossary`
  and `GET`/`PUT /workspaces/{name}/glossary`; `GLOSSARY_PATH` keeps it across restarts
  (without it, saving says the list lasts only until then: `kept` is false).
- `CHAT_HISTORY_ENABLED` (off) keeps conversations on the server too, so they open on another
  device, each person's apart by their named key or proxy sign-in. With one shared key, or
  none, everyone sees the same history. Each browser is asked once before it sends the chats
  it has, and again when another key is used there. `docrag migrate pack --include-chats` carries them to another server.
- `SPREADSHEET_CALCULATIONS` (off): a question asking for a total, an average, a highest or a
  count is answered from every row of the spreadsheet, not the few an answer reads. The model
  says what to calculate; the server does the arithmetic. The source says "Calculated from
  412 rows; 3 skipped", and a recheck works it out again, as sharing the answer does. Needs
  `RAW_DOCUMENT_DIR`.
- `POST /documents/{name}/calculate` and `docrag calculate`: the same without a model.
- Spreadsheet calculations know the median, and group a column of dates by month, quarter or
  year: "How much did we order per month?", "Which quarter had the most trips?"
  (`group_by_period`; `docrag calculate ... --by "Order date" --per month`).
- `SCHEDULED_QUESTIONS_ENABLED` (off): the server asks a question again every so many hours
  and tells you when the answer changes: a new figure or fact, answered now, or no longer
  answered. Another wording is not a change, and nothing is asked while no document or
  setting changed. In Settings → Scheduled questions, `docrag schedules` and `/schedules`;
  the notice goes to `NOTIFY_URL` as `answer_changed`.

### Changed (pass 49)
- Struck-out text is no longer indexed (Word, PowerPoint, HTML, RTF, OpenDocument): a
  corrected price read "500 600 EUR". The parse says so; `INDEX_HIDDEN_CONTENT=true` keeps it.
- When one file type is read differently, only documents of that type are listed as out of
  date, not the whole corpus.

### Fixed (pass 49)
- A title above a spreadsheet's or CSV file's table was taken for its column names ("Sales
  report 2026: North; col2: 10"). It is kept as text and the real header row is used.
- A title merged across a table (Excel, OpenDocument, HTML, PowerPoint) was put into every
  column's name, and a two-row header lost which column was which: with "Q1" over "Plan"
  and "Actual", rows read "Q1: 10; Q1: 12". They read "Q1 Plan: 10; Q1 Actual: 12", in
  Word tables too, and a calculation can use those names.
- The first row of an Excel list whose headings are each merged over two columns was made
  part of the column names, and a count was one short.
- An HTML table with a single row, a header row, was left out of the index.
- A question asked offline could disappear from every device's chat history when another
  device then changed an older copy of the same chat.
- With chat history on the server, a chat's new name, star, labels, scope or an answer's
  marks (saved, note, rating) set on one device were undone when another device had asked
  something in the same chat before they synced, and so was an answer continued, written
  again or put back to an earlier version. Both are kept; of two rewritten answers, the
  newer one, with the other among its versions.
- A total over a semicolon-separated file whose numbers are all written "65,829" was a
  thousand times too small. Nothing in such a file says whether the comma is a thousand or
  a decimal, so the calculation says that instead.
- A calculation with a condition on words ("Amount is not n/a") could be refused because the
  column's numbers can be read two ways, though the condition compares none.
- A word-list entry was ignored when its meaning was part of another word of the question
  ("rest" in "restaurant"), and "PTO" was replaced inside "PTO bank" when the question
  already said what a PTO bank is.
- A calculated average close to nothing (one fault in 1,000 rows) was given as exactly 0.
- A percentage in an Excel cell was indexed as "0.25" and an amount without its currency;
  they read "25%" and "€1200".
- Excel formulas saved without a value (files written by scripts) vanished without a word;
  the upload's result says how many.
- Word's automatic numbers were lost, so "clause 4.2" found nothing. They are written out;
  a number that can't be worked out is left out rather than guessed.
- A year as a column's name ("Region | 2024 | 2025") under a title, or under merged headings
  ("Sales" over 2024 and 2025), was read as a row of data: rows said "Sales report: North;
  col2: 10", and a calculation had no column "2025" (Excel, CSV, OpenDocument, Word,
  PowerPoint).
- With `PDF_TABLE_ROWS=true`, a PDF table's title and two-row header are read as in the other
  formats. Where it is on, PDFs are listed for re-indexing once.
- `docrag glossary import` reads files separated by semicolons (Excel in much of Europe) or
  tabs, and `docrag glossary set "A=B = meaning"` sets "A=B", as the web editor does.
- A CSV file with a title line and decimal commas ("1,5;2") was split at the commas.
- XML data files lost their field names and attributes: `<total currency="EUR">310.50</total>`
  was indexed as "310.50".
- Half an emoji (text cut or streamed in the middle of one) no longer fails a backup
  restore, a migration, an answer, an extraction, a calculation or a request from the
  browser: the halves are joined, and one alone is shown as "�".
- With `PARSE_TIMEOUT_SECONDS=0`, a damaged Word file is reported as damaged instead of as an
  unexpected server error, which a watched folder kept retrying.
- `docrag delete` with a name that isn't valid UTF-8 goes on with the other names.
- A bucket object listed with a size that isn't a number no longer stops the watched
  bucket's pass.
- MCP `recheck_answer` works a spreadsheet figure out again instead of reporting a right
  answer as "No longer holds"; `ask` shows the calculation to pass on.
- "Which region had the largest Q1 in total?" adds each region up; llama3.1:8b had it answered
  with a region's largest single row.
- A right calculated answer that says how it was worked out ("calculated from every row of the
  sheet") is no longer counted as a sentence with no supporting passage.
- An answer cut off just after an opening quote continues without a stray space, and one cut
  off inside a file name or a figure no longer gets its citation in the middle of it
  ("sales [1].csv").
- Small local models (llama3.1:8b) answer from what is in front of them more often:
  - *One row of a spreadsheet* ("At which site is machine M-121?"): rows holding a value the
    question names are repeated after the passages. Without that, "not enough information".
    Of two rows asked about, each is repeated, and the model is told to answer for both.
    Where the question names none of the columns ("What does M-121 weigh?"), it is told what
    the rows hold, or for two rows isn't given them: llama3.1:8b gave their prices instead.
    It still does now and then for one row.
  - *Counts* ("How many lathes are there?", "How often was M-110 serviced?"), with
    `SPREADSHEET_CALCULATIONS`: a list with no column of quantities is counted by its rows,
    and a question that repeats the file's name ("the workshop machines") no longer gets a
    made-up condition and a wrong figure.
  - *Summaries with a focus* go through the document section by section.
  - *Comparisons* take one subject at a time and give both documents' side of it. Asked for
    "what both say", models gave one document's facts to both.
  - *Long documents*: the notes on each part have a line for every section, room to finish
    (`SUMMARY_MAX_TOKENS`), and all reach the final step when the model's window holds them.
    A comparison of two long documents kept 10 of 36 figures on llama3.1:8b and 9 on
    gpt-4o-mini.
- Comparing or briefing long documents no longer puts made-up figures in the answer. Each part
  was read with a task naming every document, and gpt-4o-mini invented the ones it wasn't shown
  (26 amounts in 20 answers; now none, with every real figure kept).
- A comparison with a focus leaves out points neither document covers.
- A spreadsheet calculation no longer adds in the "Average", "Median", "Maximum", "Minimum" or
  "Count" row under a table: 5, 7 and 9 with an "Average" of 7 summed to 28.
- An XML file of a single element (`<price currency="EUR">310.50</price>`) is read again.
- An email that is nothing but one attached text file (a report's CSV) or one forwarded
  message is read, or listed as left out; it was dropped without a word.
- Notes on a long document's parts that had to be cut to fit the final step are reported
  like notes the model didn't finish. A short part's unused room goes to the longer ones.
- The notice that a chat isn't kept on the server stays until it is, and goes when chats are
  kept in the browser only. The next sync used to take it away.
- `docrag new-key --json` prints JSON.
- MCP `create_share` keeps the calculation behind a spreadsheet figure, as sharing from the UI
  does; the share showed the figure beside rows that don't hold it. `read_share` and
  `docrag shares show` say that a figure was calculated.
- The CLI and the MCP server say that a text holds half a character instead of showing a
  codec error.
- With chat history on the server, a change could be lost between devices whose clocks
  differ, and a chat taken out of Recently deleted could go again.
- RTF text deleted with Track Changes is left out: "~~500~~ 600 EUR" was indexed as
  "500600 EUR". Text formatted hidden is left out too, as in Word files
  (`INDEX_HIDDEN_CONTENT=true` keeps it).
- `docrag glossary set` and `import` change an entry whose accents are typed another way,
  where they were refused with "listed twice".
- A Word clause moved away under Track Changes is no longer counted, which made the numbers
  after it one too high.
- An email attachment whose name has no file extension is read by its type. In the Docker
  image, Word, Excel and PowerPoint files without one were left out.
- Accented letters match however they are typed: in the word list, in a sheet's columns and
  values, and in the row a question names.
- Saving a chat with a workspace name that can't exist is refused; it was a server error.
- A server address with an IPv6 host keeps its brackets in error messages.
- Asked for a median, a spreadsheet calculation could give the average as if it were one.
- "Which depot delivered the most parcels?" could be answered from the largest single row: a
  spreadsheet calculation compares the totals now. "Fewest", "busiest" and the German and
  French words for the most and the least start one too.
- An answer given right after an upload was marked "document changed since" when the
  browser's clock ran behind the server's.
- `make eval-calculation`'s documented `--parallel 5` lost a question to "too many at once":
  the default limit is 4.

Pass 51: spreadsheet figures that are right or not given, units and dates in spreadsheets,
and two upload fixes. No change to stored data. **Re-index: none.**

### Added (pass 51)
- Spreadsheet calculations (`SPREADSHEET_CALCULATIONS`, off by default):
  - *Units*: `10 kg` and `20 kg` are 30 kg, and `£1.2m`, `£800k` and `1.5k` are read in full.
    A plain number in a column with one unit takes that unit.
  - *Dates* written `31/12/2026` or `31.12.2026`. The whole column shows whether the day or
    the month comes first.
  - *The latest or earliest date*: "When was the last inspection?".

### Changed (pass 51)
- Search scores the same passages in the same order every time, so asking again agrees more
  often. Search quality is the same.
- `SUMMARY_MAX_TOKENS` is 2048 by default (was 1024): a summary of a long list is no longer cut
  off (90 of 90 entries of a log, where 56 to 73 were kept). With a model window under 8,192
  tokens the default is lowered to a quarter of it, not under 1024. A `.env` with the old
  value keeps it.

### Fixed (pass 51)
- A spreadsheet calculation left out cells it couldn't read and still called the figure exact:
  the total of `500` and `£1.2m` was 500. It now reads them, or gives no figure: for different
  units or ways of writing dates in one column, and for cells such as `12-15`. Words with a
  number in them (`see note 3`) are left out by name.
- Several people called Max or Min at the end of a list are counted in its total.
- A document can be re-indexed or uploaded again the moment its job says "done". Now and then
  that was refused with "is already being indexed".
- Deleting a document stops its first upload if that is still waiting. The delete said "not
  found", and the document was indexed afterwards.
- `[ 1 ]` in an answer is a citation, like `[1]`.
- `make check-fast` removes its folder of logs when everything passed.

Pass 52: fixes from another bug hunt. **Re-index: recommended** only for text files in another
alphabet that aren't UTF-8 (the first entry).

### Fixed (pass 52)
- Text files in Cyrillic, Greek, Hebrew, Arabic, Thai, Chinese, Japanese or Korean saved in an
  encoding older than UTF-8 are read. They were indexed as "Ïðèâåò", without a word, and never
  found. Western text is read as before. Documents already indexed that way aren't listed as
  out of date: re-index them, or without stored originals delete them and upload them again (the
  same file sent again is skipped as unchanged).
- A spreadsheet calculation leaves out a "Total" row above the rows it adds up, as exported
  reports have it: 1 and 2 under a "Total" of 3 summed to 6.
- The latest or earliest of a column of years is 2024, not "2,024".

Pass 53: fixes from a third bug hunt. **Re-index: Excel files** (.xlsx and .xlsm are listed as out of
date once); nothing else.

### Fixed (pass 53)
- Checks of an answer's figures: "2,000,000" is backed by "2 million", "2:30 pm" by "14:30", and
  "50%", "2 times" and "12" by "half of", "twice" and "a dozen". They were flagged as other
  numbers. "5%" is no longer backed by "0.5%".
- Excel: a code shown as 00007 is indexed so, not as 7, and a duration of 30 hours as 30:00:00,
  not "1 day, 6:00:00".
- Extraction: values are found when the model replies with a table or a list, or names its source
  as "[1]" or "Source 1" in JSON. "N/A" without a source and "not specified" are "not found", not values. No comma
  is left after a value with two citations.
- Archived documents stay behind the current ones for "How old must I be to join?" or "Do I need
  the original receipt?": "old" and "original" there were read as asking about the past.
- "M-102" is found, and calculated over, when it is typed or written with a non-breaking hyphen.
- Feeds: a page linked once for each of its parts (`/changelog#v2`) is added once, not once for
  each, and an item with only a permalink (`guid`) is listed.
- `docrag extract` no longer writes a cell that a spreadsheet would run as a formula, and a
  negative number stays a number in the UI's CSV files.
- A downloaded chat keeps the letters of its title in every alphabet ("Договор" was "-").
- A date of another year says which in the UI's lists, and a date filter's last day is whole when
  the clocks go back.

## 0.2.0 — 2026-11-17

Everything since 0.1.0: the latency and features pass, then two improvement passes (fixes, security, accessibility,
features), then a follow-up retrieval and chunking pass (pass 8), then a local-model and
text-extraction pass (pass 9), then a correctness pass (pass 10), then a features pass
(pass 11), then seven fixes-and-features passes (passes 12 to 18). **Re-index:
recommended** — chunker version 9 (see Changed). Every document
is listed as "older chunking" until it is re-indexed (↻ on its card, or "Re-index all
stale" with `RAW_DOCUMENT_DIR` set) or uploaded again; until then it keeps working as
before. No embedding change: the index stays compatible, and nothing is refused. The
re-index also picks up the parser fixes below (a mis-detected CSV delimiter, hidden HTML
text no longer indexed, an HTML-only email labelled by its subject, a web page's
navigation and a PDF's running headers left out).

**Upgrading with Compose:** the API's `/app/data` volume is now mounted by default, as
`docrag_data`. If you had uncommented the old `docrag_job_store` line, copy that volume
into the new one first (`docker run --rm -v <project>_docrag_job_store:/from -v
<project>_docrag_data:/to busybox cp -a /from/. /to/`).

### Changed
- Pass 18: `docrag sync` tags what it indexes `sync:<folder>-<8 hex of the folder's
  path>` (two folders with one name no longer share a tag); documents carrying the old
  `sync:<folder>` tag are taken over on the next sync of that folder. `--delete` removes
  only documents of this folder whose file is gone from disk — not ones left out by
  `--include`/`--exclude` or a type no longer accepted — and deletes nothing from an
  empty or unreadable folder without `--force`. A same-named document from elsewhere is
  left alone (exit 1) unless `--adopt`; tags set by hand survive a changed file. Symbolic
  links are skipped unless `--follow-symlinks` (`ingest` too). **Re-index: none.**
- Pass 18: a parser that fails on a file's content (rather than the server's
  surroundings) is a permanent document error: the folder watcher and the scheduled
  re-index wait for the file to change instead of retrying it forever.
- Pass 18: citation markers past the last source (`[12]` with four sources, `matrix[7]`)
  stay in the answer text and simply aren't citations (pass 17 removed them, which cut
  real text).
- Pass 18: deleting a workspace moves its scheduled backups to `BACKUP_DIR/.deleted/`
  (kept, never listed or restored into a new workspace of that name).
- Pass 18: an uploaded backup may hold 200,000 entries (was 10,000); a backup this server
  wrote has no entry limit. A zip's entry count is read from its end record before it is
  opened, so a zip of millions of empty entries is refused at once.
- Pass 18: stored names may carry folders (`reports/2024/q1.pdf`) when a source asks
  for them; document routes take the name as a path (`/documents/reports/2024/q1.pdf`).
  Names without folders are unchanged. **Re-index: none.**
- Pass 18: the details that a rebuild needs (tags, upload time, source, watched folder)
  are kept beside each original in `RAW_DOCUMENT_DIR/.meta/`; written for existing
  originals at the next document listing. **Re-index: none.**
- Pass 18: with `RECENCY_BOOST_WEIGHT` set, a question about an earlier state of things
  (a year, "previous", "old", "original", "former"…) is answered without the boost: it
  put the newest document first, the one such a question isn't about. Measured on
  `eval/corpus_recency` (weight 1.0): the new `recency_history_eval.jsonl` set, file
  hit@1 0.33 → 1.00; the current-state set keeps its 1.00 (0.50 unboosted). Boosting
  only questions that say "current" or "latest" was measured too and lost the gain.
- Pass 18: the retrieval eval reports k = 6 as well (`MAX_CONTEXT_CHUNKS`' default: what
  the model reads); the handbook, mixed and sample baselines were re-measured — every
  earlier number identical.
- Pass 18, measured and left as it is: the passages placed before the question in the
  answering prompt (a new question over the same passages got its first token in 1.2 s
  instead of 13.9 s on Ollama, but qwen2.5 then answered one follow-up from an archived
  policy: chain fact hit 1.0 → 0.889); starting the raw follow-up's search during the
  rewrite (it already runs beside the rewrite's: ~1 ms to win).
- Pass 18: `harness from-queries` labels only the documents an answer cited
  (`filenames_cited` on `GET /query-log`); an answer citing none goes to the review file
  with its documents as a draft, not as an `expect_no_context` row.
- Pass 17: `POST /documents/from-url` no longer replaces a document of the same name
  that came from somewhere else (an upload, another URL) when the name comes from the
  URL itself: that is a 409, and `replace: true` (CLI `add-url --replace`) replaces it.
  Naming the document (`filename`) still replaces it, as documented; the same URL still
  updates its own document. **Re-index: none.**
- Pass 17: the prompt cache is on (`PROMPT_CACHE_SIZE=256`): a question whose retrieval
  finds the same passages reuses the model's earlier reply — even after unrelated
  uploads, which empty the answer cache. Retrieval, citations and the trace still run;
  Regenerate always asks the model. Measured with qwen2.5 on the handbook set: 95 of 95
  re-asks after 5 unrelated uploads reused (identical answers), 128 s → 0.3 s for 19
  questions; an upload relevant to 2 questions made exactly those 2 ask again. Set 0 to
  turn it off. **Re-index: none.**
- Pass 17: a cut-off answer (it hit `LLM_MAX_TOKENS`) is never cached; nor is one whose
  prompt the model read only part of. A streamed answer whose follow-up suggestions
  failed is dropped from the cache, as the non-streamed one already was.
- Pass 17: a blank question is a 400 before it takes a question slot, on both question
  routes (the stream answered 200 and then an error frame).
- Pass 17: a parse that fails on the server's surroundings rather than the file (a full
  temp folder, a permission error, a missing module) is error type `parse_failed`, retried
  by the watcher, the re-indexer and the URL refresher instead of given up on.
- Pass 17: unchanged pages (a 304, or the same bytes) no longer count against the URL
  refresher's per-pass batch (`URL_REFRESH_BATCH` counts documents re-queued).
- Pass 17: a restored document keeps its watched-folder mark only when its file is in
  that folder here: a backup restored into another instance with the same watch path
  would otherwise have had its documents deleted by `WATCH_DELETE_MISSING`.
- Pass 17: dependencies: `soupsieve` 2.9 → 4.1 (a major version; two advisories) and
  `opentelemetry-api` 1.45.1 → 1.45.2 (one advisory).
- Pass 16: tables in OpenDocument files (ODS sheets, and tables in ODT and ODP) keep a
  value after a run of blank cells under its own column: a row "Ann, (two blanks), 9"
  under "Name | Q1 | Q2 | Total" read "Q2: 9" and now reads "Total: 9". **Re-index:
  recommended** for those formats only (chunker version unchanged, so only ↻ on their
  cards, or a changed upload, applies it).
- Pass 16: `POST /traces/{id}/rerun` repeats the question as it was asked — its passage
  count, prompt budget, fallback, floor, recency weight and bar from the trace (the
  server's only where an older trace has none) — so a re-run with nothing changed shows
  no difference; before, it used the server's current settings and reported changes
  nobody made.
- Pass 16: the query log keeps each question's scope (documents, tags, page range), and
  a re-check searches only there; a scoped question with no candidates is a question,
  not a summary. A cached or joined answer is logged too (`cached`), so the log counts
  every time a question was asked.
- Pass 16: answer cache keys include the relevance bar, recency weight, relative floor
  and follow-up setting; summary keys the answer language and format (a workspace's own
  settings could otherwise be served an answer given under the old ones).
- Pass 16: a summary of a page range is counted and read through the index's filter:
  the passage limit counts the range, and a range with nothing on it is a 400.
- Pass 16: a summary part is tried again only when another try could help (not after a
  local model timed out, not for bad credentials or an unknown model, not once the
  reader left). Failed follow-up suggestions keep the answer out of the cache.
- Pass 16: `verify_backup` (POST /backups/verify, the scheduled check) applies
  restore's own rules: documents a restore would refuse (a name it wouldn't store, an
  original past MAX_UPLOAD_BYTES, bad tags) are listed in `rejected`, with
  `would_restore` counting the rest. They are reported, not counted as damage: an
  intact backup stays "verified".
- Pass 16: running out of `PARSE_MEMORY_LIMIT_MB` is error type `parse_memory`,
  retried (watcher, re-indexer, Retry) like a parse timeout, not given up on.
- Pass 16: the MCP `add_url` tool keeps a document from another source under the same
  name unless asked (`replace`), and says it may replace one (`destructive_hint`).
- Pass 16: Regenerate or Reformat on an earlier answer replaces that answer where it is,
  asked with the conversation as it stood then and in the style it was asked for; a
  saved answer stays saved; a link or pinned trace to the old answer finds the new one.
- Pass 16: viewer find goes to the first match as you type and steps through each
  occurrence ("2 of 5 in 3 passages"), the current one outlined.
- Pass 15: a comparison or brief with no focus no longer offers each part the
  "NOTHING RELEVANT" reply (every part is about a document the task covers whole), and
  that marker followed by citations ("NOTHING RELEVANT [5-8]") is dropped like the bare
  one. Measured on the handbook briefs and comparisons (6 jobs × 2 runs): qwen2.5 gave
  8 of 32 document parts as "nothing relevant", whose briefs then said those documents
  didn't cover the topic; now 0, with every document's content in the answer (twice
  under a wrong source number). gpt-5-mini: 0 before and after, every document cited.
  The combining step of a comparison or brief now also sees which source numbers are
  each document's ("Notes on b.md, part 1 of 1 (sources [5]-[8])"): qwen2.5's two
  misnumbered citations went (31 of 31 documents cited in the runs measured, 30 of 32
  before); gpt-5-mini 32 of 32.
- Pass 15: streamed answer text is applied every 50 ms (`STREAM_FLUSH_MS`), not every
  animation frame; the first text still shows at once. Production build, 400 deltas
  over ~5 s: main-thread scripting per answer 197 → 68 ms, task time 436 → 182 ms, the
  view still following the end.
- Pass 15: `ANSWER_FORMAT=table` (and Reformat → table) asks for a table even for a
  single fact, and for a plain sentence when the sources don't answer. "Where the content
  allows it" let gpt-5-mini answer a one-fact question in prose after a table was asked
  for; "say so in prose instead" still got refusals as a one-row table, "write no
  table" didn't (2 of 2 each). Answers already cached keep their old form until they
  expire.
- Pass 15: a parse stopped at `PARSE_TIMEOUT_SECONDS`, or whose process died, is a
  transient failure (job `error_type` `parse_timeout`), no longer "the file is bad": the
  folder watcher retries it with its back-off, the background re-index backs off instead
  of waiting for a new original, and Retry is offered. New `PARSE_MEMORY_LIMIT_MB` (0 =
  off; Linux) caps the parse process's address space. **None.**
- Pass 15: a refresh that brings back the same bytes under a new ETag, or a changed
  refresh interval, no longer empties the workspace's answer cache (no answer reads
  them); the document listing still shows the change. **None.**
- Pass 15: a job the job history dropped before a background worker saw it end counts
  as a failed attempt (back-off and give-up for the folder watcher, back-off for the
  re-index): a file that kept failing was sent again on every pass. **None.**
- Pass 15: the query log records what was searched (a follow-up's rewrite), whether a
  row is a summary, and the best passage's document; the documents a logged question
  "drew on" are now the ones its answer cited. `POST /query-log/recheck` skips
  summaries, searches the rewrite, counts a question as covered only when something
  changed (a better score, another document), reports a failed search per question,
  and stops after `RECHECK_TIME_BUDGET_SECONDS` (45) with `stopped_early`. **None.**
- Pass 15: the score report reads every archived trace (it read the newest hundred)
  and leaves out, with a count, traces scored by another reranker, questions about
  picked passages and summaries. Trace comparisons see six more ranking settings and
  score changes. **None.**
- Pass 15: an answer whose citation retry or query expansion failed is not cached, nor
  a summary that left a part out. A summary part whose call fails is tried again, then
  left out (`parts_skipped`; `notes_truncated` for notes cut off) instead of failing
  the whole summary. **None.**
- Pass 15: follow-up suggestions are written in the answer's language
  (`ANSWER_LANGUAGE` or the question's). **None.**
- Pass 15 (UI): Regenerate and Retry use the current scope's page range with the
  question's own exclusions (a page range kept from another document searched the
  wrong one). **None.**
- Pass 14: a document fetched from a URL is downloaded with only gzip allowed, decoded
  here with its size counted after decoding: a few kilobytes of chained gzip used to
  expand to gigabytes inside the API before the upload limit was checked. Any other
  content coding (brotli, zstd, deflate, gzip twice) is refused with a 400. **None.**
- Pass 14: one very long run of characters with no spaces (a base64 value in a JSON
  file, say) is split into passages in linear time; it used to re-read the whole rest
  of the run for every passage, holding an ingest worker for minutes. Ordinary words
  split exactly as before; a run longer than 32 × the chunk budget may split at
  slightly different points. **None.**
- Pass 14: the background re-index (`AUTO_REINDEX_STALE`) remembers a document whose
  re-index failed: one whose original no longer parses waits until the original
  changes, other failures are tried again after 1 h, doubling up to a day. The first
  few failing documents used to take the whole batch every pass, so the rest never
  ran. **None.**
- Pass 14: a scheduled refresh whose new version can't be indexed counts as a failure
  and backs off, instead of being downloaded, parsed and failed again every interval.
  **None.**
- Pass 14: deleting a workspace also removes its feedback, logged questions, traces and
  finished jobs, so one created again under the same name starts empty (its next backup
  carried the old ratings). **None.**
- Pass 14: documents the watched folder indexed carry its path (payload
  `watched_from`), so with `WATCH_DELETE_MISSING` a file deleted while the API was down
  is removed after the restart; the usual guards still hold (nothing is deleted while
  the folder lists no files or can't be read). Documents indexed before this are marked
  the next time the watcher sees their file. **None.**
- Pass 14: a summary whose reader leaves gives up its slot within half a second, and
  its parts not yet started never run (it used to wait for every part in flight). An
  `openai_compatible` server gets summary parts one at a time, as Ollama does. **None.**
- Pass 14: the conversation history sent with a question always starts with a question:
  an odd history cap, or the window fitter dropping the oldest message, could leave an
  answer with no question before it (which Anthropic's API refuses). **None.**
- Pass 14: the citation retry is held to `PROMPT_TOKEN_BUDGET` too, as the first prompt
  was. **None.**
- Pass 14: `/questions/stream` refuses a `rerank_top_k` above `fused_top_n` with a 400
  before streaming, as `/questions` does (it was an error frame after the 200). **None.**
- Pass 14: answers to questions about named documents (no tags) stay cached while other
  documents are added, changed or removed; only a change to one of those documents (or
  one the change log can't name) drops them. Measured: 20 file-scoped questions asked
  again after each of 5 unrelated uploads were cache hits 100 times of 100 (0 before),
  every answer identical, and a change to the asked-about document was never served
  from the cache. Summaries follow the same rule. Whole-corpus and tag-scoped questions
  are dropped on any change, as before. **None.**
- Pass 14 (UI): "Export all conversations" keeps each conversation's dates, so importing
  it no longer marks every one as used just now; making room for an import never
  removes a conversation holding saved answers; a busy-server retry asks in the
  workspace the question was asked in; a new chat over an empty one clears its date and
  page limits too; on a phone, a dropped file, folder or restore opens the corpus
  drawer. **None.**
- Pass 13: a refresh from a URL (scheduled or `POST /documents/{f}/refresh`) checks,
  just before it writes, that the document is still the one it started from: a delete,
  an upload or a version restore that landed during the fetch is no longer undone or
  overwritten (the job fails as "changed or deleted while its refresh was being
  fetched"). **None.**
- Pass 13: restoring an earlier version of a fetched document keeps its URL but not its
  ETag/Last-Modified, so the next refresh fetches the page in full rather than getting a
  304 and keeping the restored version for good. **None.**
- Pass 13: the same bytes refreshed under a new ETag or Last-Modified (a dynamic page, a
  CDN re-stamping it) only update the stored validators; the document was re-embedded on
  every refresh. **None.**
- Pass 13: the scheduled refresh queues nothing while `URL_REFRESH_BATCH` of its own jobs
  are still indexing, checks the earliest due documents first, and counts one deferral
  per pass in `docrag_url_refresh_total` (it counted one per due document). A failing
  document waits twice as long after each failure, up to a day. **None.**
- Pass 13: `default` can no longer be created as a workspace name (every client calls
  the default workspace that), and `WATCH_WORKSPACE=default` stops startup with a note to
  leave it empty. An existing workspace of that name still works. **None.**
- Pass 13: a deleted workspace's `docrag_corpus_documents` series is removed. **None.**
- Pass 13: a question about picked passages (`chunk_ids`) keeps every passage picked, best
  first: two adjacent ones were deduplicated as neighbours and the second never reached
  the prompt, and one under the score floor was dropped. **None.**
- Pass 13: neighbouring text added to a passage stays inside the question's page range,
  section and left-out passages; the next page's text could be cited as this page's.
  **None.**
- Pass 13: citation backfill and quote spans ignore Spanish, German, French, Portuguese
  and Italian function words, and backfill needs one shared word of four or more
  letters (or a number): "el", "de", "que" were enough to cite an unrelated source.
  Measured on qwen2.5 answers: English spans and backfill identical; multilingual, one
  correct backfill gained and one lost. **None.**
- Pass 13: the answer cache and in-flight keys treat passage lists (`chunk_ids`,
  `exclude_chunk_ids`, `exclude_filenames`) as sets: the same ones in another order were
  another answer. **None.**
- Pass 13: a summary's `generate_ms` no longer includes the time it waited for the local
  model (`OLLAMA_MAX_PARALLEL`). **None.**
- Pass 13 (UI): "Ask about this" in the viewer, asking about passages picked in Search,
  and retrying or editing such a question send the passages as the whole scope; the
  conversation's documents and tags were AND-ed with them, so a passage of another
  document found nothing. **None.**
- Pass 13 (UI): the Asked questions panel's Unanswered view lists questions not answered
  the last time they were asked, and reads the unanswered ones from the whole query log,
  not only the latest 500 asks. **None.**
- Pass 12: a question's page range (`page_min`/`page_max`, on questions and
  `POST /search`) matches a passage that runs onto the range from an earlier page, not
  only one that starts in it (`page_end` is now an indexed payload field). **None.**
- Pass 12: `usage` on an answer (`/questions`, the stream's `done`, summaries and the
  trace) covers the work up to the answer: the condense, query expansion, the answer and
  its citation retry. Pass 11 added the follow-up suggestions on `/questions` only, so
  the same question reported different tokens by endpoint; follow-up tokens are still
  in `docrag_llm_tokens_total` and the cost metric. The stream's "nothing found" `done`
  now carries `usage` too. **None.**
- Pass 12: `docrag_corpus_documents` has a `workspace` label; it showed whichever
  workspace was listed last. A scrape config or dashboard reading the unlabelled series
  needs the label. **None.**
- Pass 12: new upload types: JSON (a section per top-level key, one `path › key: value`
  line per value), source code and config files (`.py .js .ts .go .java .rs .rb .c .cpp
  .h .sh .sql .yaml .yml .toml`, split at blank lines), ODT, and — only when the `ocr`
  extra is installed — images (`.png .jpg .jpeg .tif .tiff`, each TIFF frame a page). A
  watched folder now also picks up files of these types. **None.**
- **Chunker version 9** (pass 10). A line break inside a table cell (CSV, XLSX, HTML,
  PPTX, DOCX) becomes a space: one quoted multi-line cell gave its section more lines
  than row numbers, and every chunk of it was then labelled with the whole range
  ("Rows 2-31") instead of its own rows. A PDF page whose tables pdfplumber can't read
  loses only its own tables (every table already read was dropped). A scanned page with
  only a stamp of text keeps the stamp when OCR doesn't read it (`MAX_OCR_PAGES=0`, or
  past the limit); a PDF of only such pages was refused as empty. Eval baselines
  re-measured: identical. **Recommended.**
- Pass 10: "Import all conversations" keeps each conversation's own dates and fills the
  room the history has left (100 conversations). When the file holds more, it asks
  first: remove the least recently used conversations (never pinned ones, the open one,
  or one being answered) to import them all, or import only what fits. Before, every
  import was stamped "now" and an import of 100 silently pushed every older
  conversation out. **None.**
- Pass 10, CLI: `delete` goes on past a file it can't delete and exits 1 at the end
  (`--json`: `{"deleted": [...], "failed": [{filename, error, status}]}`, was
  `{"deleted": [...]}`); Ctrl-C exits 130 (in `chat` it stops the answer and keeps the
  conversation); `export --json`. **None.**
- **Chunker version 8** (pass 9). Every parsed document has ligature characters written
  out ("ﬁnance") and soft hyphens and zero-width spaces removed — they split a word in
  two for BM25 — and questions get the same clean-up (no NFKC: superscripts, fractions
  and full-width forms stay). PDF: a font whose `/ToUnicode` map contradicts the ligature
  glyphs its `/Differences` names is read by the glyphs (a published book came out as
  "speci!c", "!rst", "\"oor" in every extractor); words broken over a line end are
  rejoined, guided by the document's own words ("pur-chase" → "purchase", "cost-effective"
  kept); a book's running head with its page number ("26 Chapter 1: Prerequisites",
  "1.2 About Your App 27", alternating between left and right pages) is dropped, and a
  head that changes with each subsection loses its page number but stays as the page's
  section label ("1.2 About Your App"); a
  scanned page carrying only a stamp of text is OCR'd (its stamp kept when OCR can't run);
  a `|` inside a table cell no longer splits it. DOCX: text inside content controls,
  tracked insertions and simple fields is read (tracked deletions are not), a merged cell
  is read once, and a table with a header row labels its rows ("Grade: A; Days: 20").
  A binary file renamed to `.txt` is refused instead of indexed as control characters.
  Eval baselines re-measured: identical. **Recommended.**
- Pass 9: an uncited answer on a local model gets its citations by
  matching its sentences to the passages instead of a second generation
  (`CITATION_RETRY_MODE=auto`; `llm` restores the retry, `backfill`/`off` the others);
  hosted providers keep the LLM retry. **None.**
- **Chunker version 7** (pass 8). Short Markdown/HTML sections are no longer folded into
  their neighbours: a run of them becomes a chunk of its own, labelled by its first
  heading and cut once it reaches `MIN_SECTION_WORDS` (a policy's short "Receipts" and
  "Reimbursement" sections had been one chunk with its boilerplate introduction, cited as
  "About this policy", and the reranker scored the mileage rule 0.35 there and 0.64 on
  its own; a page of short FAQ answers had been one chunk under the last question). Only
  a scrap (a bare heading) still folds into the next section. PDF: a page's first or
  last line is matched across pages with its digits ignored only when it reads as a page
  number — "Article 3", "Notice period is 3 days" and "Total 180" were dropped from every
  page as if they were; a line repeated one in from the edge (a table's header row under
  the running header) keeps its first copy, where it had gone from every page, and isn't
  taken for that page's section label. HTML: a `<main>` or lone `<article>` is the page's content only
  when it holds at least half its text (a sidebar teaser `<article>` or a `<main>` with a
  welcome line had the real text in a `<div>` dropped), and `<header>`/`<aside>` inside
  `<main>`, `<article>` or `<section>` are kept. The token estimate used when the dense
  model's tokenizer can't be fetched counts CJK characters, digits and punctuation, so a
  chunk of unspaced Japanese or of figures no longer runs past the 512 tokens the model
  reads. Both retrieval baselines score the same as with version 6. **Recommended.**
- **Chunker version 6** (pass 7). HTML: only the page's content is indexed — `<main>`,
  or its single `<article>`, else the body without `<nav>`, `<header>`, `<footer>` and
  `<aside>` (kept inside an article; a page whose content area is empty is read whole);
  block elements end a line, so headings and list items no longer run together; a table
  is rows of `column: value` pairs (`| Grade: A; Budget: 500`); a charset declared only
  in a `<meta>` tag or the server's `Content-Type` (URL ingest) is honoured (a BOM still
  wins). PDF: lines repeated at the top or bottom of most pages (three pages or more) —
  running headers, footers, "Page 3 of 40" — are dropped; a page left empty by that is
  skipped, not sent to OCR. Both retrieval baselines score the same as with version 5.
- Pass 7: a summary too long for one call reads its parts side by side with a hosted
  provider (`SUMMARY_PARALLEL_PARTS`, 4; Ollama still one at a time), in document order
  and with every part's tokens counted. **None.**
- Pass 7: with `LLM_CONTEXT_WINDOW` unset, an OpenAI or Anthropic model's context window
  comes from LiteLLM's model table, so the prompt fitter and the citation retry's budget
  apply to them too (Ollama still uses `OLLAMA_NUM_CTX`; unknown models stay unfitted).
  Chinese, Japanese and Korean text is estimated at a token per character (it was a
  third of that), for prompts and summary parts. **None.**
- Pass 7: with `CONTEXT_NEIGHBOR_MAX_CHARS` set, the diversity filter keeps adjacent
  chunks (expansion no longer brings them back whole); the setting is in the eval
  fingerprint. Unchanged at the default (0). **None.**
- Pass 7: the chat keeps 100 conversations (was 20; history lives in IndexedDB now),
  with localStorage keeping a compact copy of the 20 most recent, and passage text kept
  in IndexedDB for the 20 most recently used — older conversations keep their citations.
  A notice says when the history fills. **None.**
- Pass 7: ∑, Compare and the palette's summary ask for an optional focus first. The
  corpus panel stays usable while an answer streams in another conversation. **None.**
- Pass 7: the cached answers and document listing are invalidated per workspace: an
  upload to one workspace no longer empties every workspace's answer cache. **None.**
- Pass 7: `MAX_CONCURRENT_SUMMARIES` (2) — summaries take one of their own slots as well
  as a question slot, so long summaries can't hold every slot. **None.**
- Internal: `api/pipeline.py` split into `api/context_expansion.py` (neighbour expansion)
  and `api/ingest_service.py` (`IngestService`), re-exported from `api.pipeline`; the
  corpus panel's card, bulk bar, tag editor and types moved to `components/corpus/`, and
  App's helpers and connection monitor to `appHelpers.ts` / `useConnectionMonitor`, its
  boot to `useAppBoot`, its workspace handling to `useWorkspaces`, backups to
  `useBackupActions`, the inspector's open/close rule to `useInspectorVisibility`, and the
  traces and feedback panels share `usePanelList`. No behaviour change (the OpenAPI
  document only gained the additions below).
- `GET /config` always reports the app's own settings (never a workspace's), so the UI
  boots even when the workspace it remembers was deleted.
- **Chunker version 5.** Table rows (CSV, XLSX and Markdown tables, which PDF tables are
  rendered as) are never split across chunks, and a table chunk is labelled with the
  rows it actually holds (`Rows 4-17`, not its whole 50-row group). A chunk that runs
  onto the next page records it (`page_end`, shown as "p.3–4" and given to the model as
  `page=3-4`). A short section is folded into its neighbour only on the same page (a
  short EPUB chapter was cited as the next chapter). Chunk ids come from the content,
  not the position, so an edit near the top of a document no longer gives every later
  passage a new id — a re-index keeps saved citations pointing at their passages. The
  handbook and sample retrieval evals score the same as with version 4.
- Uploads are parsed in a child process stopped after `PARSE_TIMEOUT_SECONDS` (300): a
  pathological file used to hold an ingest worker indefinitely, and parsing competed
  with questions for the GIL. `PARSE_TIMEOUT_SECONDS=0` restores in-process parsing.
- The document listing is re-read in full after `DOCUMENT_LISTING_TTL_SECONDS` (300; it
  was 30). Changes made by the API itself apply at once as before; the setting only
  bounds how long another process's writes go unseen.

### Added
- Pass 18: "Why this answer?" under each answer in Reader mode: what was searched (a
  follow-up's rewrite), where, how well the best passage scored against the bar, and
  which passages it cites — from the answer itself, no request.
- Pass 18: on touch screens a conversation's and a document card's actions are one "⋯"
  menu of labelled items (arrow keys, Escape); Read and Ask stay on the card.
- Pass 18: Settings → Administration restores a stored backup in the background on
  request (as zip uploads can); the palette's "Restore a backup" follows the corpus
  panel's "import in the background" choice. Backup checks, file previews and the
  unanswered re-check can be cancelled.
- Pass 18: earlier answer versions can be compared word by word while side by side.
- Pass 18: `docrag_backup_enabled` and the `DocragBackupNeverRecorded` alert (backups on,
  none on record); after a restart the newest backup on disk counts as the last success.
- Pass 18: **Rebuild from originals** (`POST /admin/rebuild`, `docrag rebuild`,
  Settings → Administration): every kept original with no document is indexed again in
  the background, with its tags, upload time and source — the way back from a lost Qdrant
  volume. The consistency check and the rebuild read the index as it is, not the cached
  listing (a lost collection stayed listed for five minutes and the rebuild found nothing).
- Pass 18: **Move a whole server** (`docrag migrate pack|unpack`, `GET
  /admin/migrate/export`, `POST /admin/migrate/import`, Administration): one file with
  every workspace's originals, versions, tags, sources, settings, ratings and a Qdrant
  snapshot of each index. Unpacked where the embedding setup matches and the workspace is
  empty, the index comes back as it was — measured: 17 documents in about a second,
  nothing embedded; otherwise the documents are indexed from their originals.
  `MAX_MIGRATE_BYTES` (8 GiB).
- Pass 18: **Failure notifications** (`NOTIFY_URL`, `NOTIFY_EVENTS`, `NOTIFY_FORMAT`
  json/text for ntfy, `NOTIFY_ALLOW_PRIVATE`, `NOTIFY_MIN_INTERVAL_SECONDS`): a failed
  backup, a file the watcher gave up on, a scheduled re-index that failed on the file, a
  URL refresh that keeps failing, a settings warning at startup. `POST
  /admin/notify-test`, `docrag notify-test`. Never blocks the work it reports.
- Pass 18: **Resumable background imports** (`IMPORT_SPOOL_DIR`): a zip or backup imported
  in the background keeps its file there, and an import a restart (or a crash) cut off
  runs again at startup — measured: a 450-document zip killed at 48 resumed and finished.
- Pass 18: **Folder paths in names**, opt-in: `WATCH_KEEP_PATHS`, `docrag ingest|sync
  --keep-paths`, `keep_paths` on a zip upload, `name` on `POST /documents`. A name and a
  folder of the same name can't both be stored.
- Pass 18: `MIN_FREE_BYTES` (507 before an upload, import or backup writes to a nearly
  full disk); `MAX_CHUNKS_PER_DOCUMENT`; `POST /documents/preview` gives
  `estimated_seconds` (from the embedding speed measured here) and `over_chunk_limit`.
- Pass 18: the settings check and `/metrics` (`docrag_index_points`,
  `docrag_index_vector_bytes`) report the index's size; `docrag init` writes a starting
  `.env` (a generated `API_KEY`, originals kept, durable jobs, backups, audit log); a
  compose `ollama` profile runs and pulls the model.
- Pass 18: `GET /documents` takes `limit`/`cursor`/`prefix`/`tag` (one page, with `total`
  and `next_cursor`); `POST /documents/missing` says which of a client's files (name +
  SHA-256) aren't indexed with those bytes; `docrag ingest --skip-unchanged`; sync
  compares sizes first and remembers file hashes.
- Pass 18: `unsupported_numbers` (answers, traces, `docrag_unsupported_numbers_total`,
  the UI's note): citing sentences stating a number none of their cited passages
  contains. Measured on the recorded handbook answers: 0 of 40 correct answers flagged,
  22 of 23 answers with one number changed caught.
- Pass 18: `AUTO_CONTINUE_MAX` (0 = off): a streamed answer cut off at the output limit
  is continued in the same answer. `retrieval_query` on `done`: what a follow-up was
  searched as (shown under the answer).
- Pass 18: recorded answer evals in CI (`harness answer --record/--replay`, `make
  eval-record`/`eval-replay`, `eval/baselines/replies/`): condense, prompt fitting,
  citations, status and spans run against the real index with every model reply
  replayed, held to answer baselines. `answer_excludes` (a stale value fails the row),
  `chain` (multi-turn with the run's own answers) and `task` (summaries) dataset rows;
  `chain_eval.jsonl`, `summary_eval.jsonl`; `harness calibrate` (the bar that separates
  answerable questions), `harness models` (a table of runs), `--provider/--model`.
- Pass 18: formats `.tsv`, `.jsonl`, `.xml` (DTDs refused), `.org`, and `.ini .conf .cfg
  .log .css .php .cs .kt .swift .lua` as text; `FRONT_MATTER_TAGS`; `POST
  /documents/archive-from-url` (a zip at a URL, imported in the background; CLI `add-url
  --archive`).
- Pass 18: CLI `export --include-versions`, `imports [--cancel]`, `settings get|set`,
  `cache [--clear]`, `outline`, `continue`; MCP `list_jobs`, `add_note` (with
  `--allow-writes`), and document text marked as data, not instructions.
- Pass 18 (UI): **Quotes & passages** (save a selection as a quote with a link back;
  collect passages from Search, the viewer or an answer's sources and ask about them
  together; export both); "Ask within these sources"; "Ask again" from Saved answers and
  Needs review (the old answer kept as a version to compare); notes on saved answers
  (exported); passage links in Markdown exports; the workspace in the chat header; zip
  options (keep folder names, import in the background); Administration: rebuild, audit
  log, notification test, move this server; Share (where the browser has a share sheet);
  a web app manifest; the viewer reopens a document where you left it; 24 px citation
  chips on touch screens.
- Pass 17: **Continue** for an answer cut off at the token limit
  (`POST /questions/continue` with its `trace_id`): the model carries on from where it
  stopped (the partial answer is passed as its own message to continue — asked in words,
  qwen2.5 started over every time) and the two are joined, citations worked out over the
  whole. The button shows under a cut-off answer.
- Pass 17: `prompt_cut` on answers, traces and `docrag_prompt_cuts_total`: the model read
  far less of the prompt than was sent — its context window cut it, grounding rules
  first (measured: 1026 tokens read of ~12k sent at a 2048 window). The answer says so.
- Pass 17: `unsupported_claims` (answers, traces, `docrag_unsupported_claims_total`, the
  answer eval's `unsupported_claims_mean`): citing sentences no cited passage supports.
- Pass 17: follow-up rewrites are remembered (`CONDENSE_CACHE_SIZE`, 256): Retry, an
  edited follow-up asked again or another tab skip the 2-7 s rewrite call.
- Pass 17: tuning and eval — `harness sweep --grid` (passage-selection settings scored
  over one retrieval run); `POST /search` `explain` with `expect_chunk_id` /
  `expect_filename` says where a passage was lost (CLI `search --explain --expect`, a
  Search panel option); `harness generate` (eval questions written from sampled
  passages) and `harness from-queries` (a dataset drafted from the query log); the score
  report can take its sides from people's ratings (`labels=feedback`); `harness diff`
  gives a 95% interval for each change; dataset rows can carry `filenames` / `tags`; the
  answer eval reports `cited_chunk_precision`.
- Pass 17: ingest and ops — background imports of a zip or a backup (`background=true`
  on `/documents/archive`, `/import`, `/backups/{name}/restore`; `GET/DELETE
  /documents/imports[/{id}]`; CLI `import --background`): every document is queued as
  room frees instead of being deferred; `GET /admin/doctor` / `docrag doctor` / Settings
  check (risky settings: backups, disk, memory, access); a stored audit trail
  (`AUDIT_LOG_PATH`, `GET /admin/audit`, `docrag audit`); `docrag sync DIR [--delete]`
  (with `content_sha256s` in `GET /documents`); `INGEST_WORKERS`; RTF, SRT/VTT subtitles
  (a section per minute) and reStructuredText/AsciiDoc/LaTeX as plain text; gauges for
  backups, free disk and the watched folder, with a Grafana dashboard and Prometheus alert
  rules in `docs/observability/`.
- Pass 17: `docrag_url_refresh_overdue` (URL-fetched documents a refresh pass left
  unchecked) and `docrag_ingest_job_failures_total{kind}` (failed jobs by what started
  them), with an alert and a dashboard panel each; `/health/ready`'s `last_backup` has
  `originals_missing` (documents that backup can't restore); `docrag ingest --background`
  sends a zip as a background import and waits until every document is queued.
- Pass 17: chat and UI — Recently deleted conversations (kept 30 days in this browser,
  Restore or Delete now); "Check against the documents" for saved answers; "Ask <model>"
  in Reformat and versions side by side; the viewer's Contents and Go to page
  (`GET /documents/{f}/outline`) and Copy with citation; Ask about / Similar passages /
  Copy as quote on selected text; Search grouped by document, recent searches, CSV
  download and `j`/`k`; a switch for the single-key shortcuts; Test key in Settings.
- Pass 16, tuning: `POST /traces/what-if` (UI: "Try a bar" in the score report; CLI
  `docrag traces what-if --min-score`) searches the latest traced questions again under
  a proposed bar, floor or fallback and says how many would be answered. Workspaces can
  also set `rerank_fallback_count`, `rerank_relative_floor`, `max_context_chunks` and
  `followups_enabled`. `GET /traces/score-report?since=&bar=` counts only traces asked
  since then, or under that bar. Answers carry the `rerank_min_score` they were given
  under, so the weak-support badge follows a workspace's own bar.
- Pass 16, sources: a sitemap import has an id (`import_id`), a status
  (`GET /documents/sitemap-imports[/{id}]`: queued, unchanged, failed, skipped, the first
  problems) and Cancel (`DELETE`), shown under server activity; CLI `add-url --sitemap
  --wait`. A page already indexed from its URL is skipped when the sitemap's
  `<lastmod>` isn't newer, else fetched conditionally (a 304 is "unchanged"). Gzipped
  child sitemaps are read, and a site's address or `robots.txt` gives its `Sitemap:`
  lines. Pages whose names clash (`/docs/intro/` and `/blog/intro/`), or whose name
  another source's document holds, are named from their URL
  (`example.com_blog_intro.html`). `WATCH_DIRS` entries take their own patterns
  (`path=>ws|include=*.pdf|exclude=drafts/*`). A job result lists what indexing left
  out (`warnings`: pages past MAX_OCR_PAGES, OCR failing on a page, a mailbox's message
  cap, a cut notebook cell), shown on the upload toast and by `docrag ingest`.
- Pass 16, ops: `GET`/`DELETE /backups/{name}` (download or delete a stored backup;
  CLI `docrag backup download|delete`), `POST /admin/consistency/repair` (delete
  orphaned originals or version folders, re-index incomplete documents — each only when
  asked; CLI `docrag check --repair`), and in Administration: the cached questions with
  their age, a backup file checked before restoring it, Download/Delete, and Repair.
  `harness retrieval --server URL --workspace NAME` records the server's reported
  ranking settings, so a `--baseline` from another server run can judge it.
- Pass 16, chat: an earlier answer version can be compared word by word with the
  current one and made the answer again; versions are labelled with their style.
  "Needs review" answers can be marked reviewed (hidden unless shown), with a count on
  the rail. Passage links (`#d=<file>&k=<passage>&w=<workspace>`, "Copy link" in the
  viewer) open a document at a passage for anyone using the same server. Labels can be
  renamed or removed everywhere, suggested while typing, and their conversations
  exported.
- Pass 15: backups admin (full key) — `GET /backups` lists `BACKUP_DIR`'s backups of
  the workspace, each verified when written; `POST /backups/run` writes one now;
  `POST /backups/{name}/verify` and `POST /backups/verify` (an upload) read a backup
  through without restoring; `POST /backups/{name}/restore` restores one as `/import`
  would. `GET /admin/consistency` reports, and never fixes, originals with no document,
  documents with no original, leftover earlier versions, incomplete, stale and
  duplicate documents. CLI `docrag backup list|run|verify|restore`, `docrag check`;
  Settings → Administration.
- Pass 15: tuning — `POST /traces/{id}/rerun` (read key) searches a traced question
  again under another bar or passage count and compares the ranking (no answer written;
  CLI `docrag traces rerun ID --min-score`, Trace tab "Search again"); relevance
  settings per workspace (`GET`/`PUT /workspaces/{name}/settings`: bar, recency weight,
  answer language and format; `WORKSPACE_SETTINGS_PATH` keeps them across restarts;
  the score report's "Use it for this workspace"); `GET`/`DELETE /answer-cache` (full
  key); each trace candidate's prompt number, whether it was cited, and its dense and
  BM25 rank (`TRACE_LEG_RANKS` adds one query when Qdrant fuses; off by default).
  A trace comparison's moved passages carry their `section` (the Trace tab, the score
  report and `docrag traces diff|rerun` show it), so two on one page read apart.
- Pass 15: ingest — `POST /documents/from-sitemap` adds the pages a sitemap, sitemap
  index, RSS or Atom feed lists (same host by default, at most `SITEMAP_MAX_PAGES`,
  fetched one by one in the background through the guarded URL fetch; CLI `add-url
  --sitemap`); `POST /documents/archive` indexes each document in a zip as its own
  (`MAX_ARCHIVE_MEMBERS`; the UI and `docrag ingest` take `.zip`); `.ods`, `.odp`,
  `.mbox` and `.ipynb` documents; `WATCH_DIRS="path=>workspace;..."` watches several
  folders. **None** (new formats need no re-index).
- Pass 15: a summary of part of one document (`page_min`/`page_max`/`section` on
  `/questions/summary*`; the summary dialog's page fields; CLI `summarize --page-min`).
- Pass 15: MCP write tools behind `docrag-mcp --allow-writes`: `add_url`, `reindex`,
  `retry_job`, `job_status` (the full key). `harness retrieval --server URL` scores a
  running DocRAG through its `/search`.
- Pass 15 (UI): Undo after deleting a conversation; links back to a conversation or an
  answer (`#c=…&t=…`, this browser only); a conversation's tokens and cost in its
  header and export; Regenerate keeps the earlier answers (‹ n/m ›) and a Reformat menu
  asks again as bullets, a table, shorter or in another language; a "Needs review"
  panel (not found, weak match, uncited, auto-cited, cut off, a source changed);
  "keep this, delete the others" on duplicate documents; find in the document viewer
  (⌘F); conversation labels with a filter.
- Pass 14: relevance tuning — `GET /traces/score-report` (read key) sets each traced
  question's best rerank score, answered against not answered, as a histogram, and
  suggests a `RERANK_MIN_SCORE` midway across the gap once there are at least 20 of
  each; `GET /traces/{a}/diff/{b}` lists the settings that differ and the candidates
  whose rank, selection or drop reason moved between two traces; `POST
  /query-log/recheck` (full key) searches the latest unanswered logged questions again,
  retrieval only, and says which now find a passage above the bar. CLI `docrag traces
  report|diff A B`, `docrag queries --recheck`.
- Pass 14: scheduled backups — `BACKUP_DIR` (empty = off), `BACKUP_INTERVAL_HOURS` (24),
  `BACKUP_KEEP` (7): the `/export` zip of every workspace written to
  `BACKUP_DIR/<workspace>/docrag-<time>.zip`, the newest few kept, never alongside a
  running `/export`; `/health/ready` reports `last_backup`.
- Pass 14: backups can carry each document's kept earlier originals
  (`RAW_DOCUMENT_VERSIONS`): `GET /export?include_versions=true` (the UI's "Download a
  backup" and every scheduled backup ask for them) writes `versions/<file>/<id>` and
  lists the ids in the manifest; `/import` puts them back under the same ids where
  versions are kept (`versions_restored` in its response). Older backups and older
  servers ignore both; the manifest version is unchanged.
- Pass 14: `REQUEUE_INTERRUPTED_JOBS` (on): with the sqlite job store, a re-index or URL
  fetch a restart cut off is started again once at startup, as its Retry would
  (audited `job.retry` with `scheduled`).
- Pass 14: a finished job says what it changed — `chunks_reused` (vectors kept),
  `chunks_removed` (previous version's chunks) — and `duplicate_of` when another indexed
  document has exactly the same bytes; `GET /documents` lists `duplicate_groups`.
- Pass 14: an answer about picked passages says how many it had no room for
  (`passages_left_out` on `done` and `QuestionResponse`; a note under the answer).
- Pass 14 (UI): a citation whose document was deleted, or uploaded again after the
  answer, says so on its card and in Saved answers (only for the workspace being
  listed); "Export cited sources (CSV)" in ⌘K; keys 1–9 open that source of the focused
  (or latest) answer; named scope presets in the composer's scope popover (per
  workspace, at most 20); "Questions that cited this" on each document card (this
  browser's answers, plus the query log's count when it is on); the Traces panel's
  score report and "compare…" of two traces; Re-check in the Asked questions panel;
  "same content as …" on duplicate documents; a note after an upload or refresh saying
  what it kept, removed or duplicated; the last scheduled backup in Settings.
- Pass 14: the query log records the documents each answer was drawn from;
  `GET /query-log?filename=` lists the questions that drew on one document.
- Pass 13: trace list filters — `GET /traces?answer_status=` (repeatable) and
  `answer_status`/`top_rerank_score` on each row. With `TRACE_STORE_PATH` the archive
  keeps the list's columns beside each trace (an older file is filled in once at
  startup), so the list no longer parses every prompt. UI: the Traces panel's "answers"
  filter; CLI: `docrag traces --status`. **None.**
- Pass 13: "more like this" — `POST /search` with `like_chunk_id` (the query may then be
  empty): the passage's own stored dense and sparse vectors drive both search legs, RRF
  as usual, and the reranker scores each candidate against the passage; the passage is
  left out, the narrowing applies. UI: "similar" on Search results and "Similar" in the
  document viewer; CLI `docrag search --like`; MCP `search_passages(like_chunk_id=)`.
  **None.**
- Pass 13: stricter answers per question — `passages_only` (no neighbouring text in the
  prompt) and `strong_matches_only` (no answer from weak matches; "not found" instead).
  Both only take something away; they are in the cache key and the trace
  (`context_neighbor_radius`, `rerank_fallback_count`). UI: Settings → Answers; CLI
  `--passages-only`/`--strong-only`; MCP `ask`. **None.**
- Pass 13: scheduled-refresh state that survives a restart — `URL_REFRESH_STATE_PATH` (a
  sqlite file; empty = in memory, as before), with backoff for failing documents.
  `GET /documents` lists `url_refresh` (last check, outcome, failures, next due) for
  each fetched document. **None.**
- Pass 13: a fetched document's own refresh interval — `refresh_minutes` on
  `POST /documents/from-url` and `PATCH /documents/{f}/refresh-settings` (minutes, 0 =
  never, null = the server's), payload-only, kept by re-index and backups. UI: a "how
  often" menu and a "checked … · next in …" line on the card; CLI `add-url
  --refresh-minutes`, `refresh FILE --every`. **None.**
- Pass 13: `POST /documents/jobs/{id}/retry` runs a failed job again as it was asked for:
  a URL fetched again (its tags kept), a re-index run again from the stored original.
  An upload's bytes are never kept, so it is a 409 that says to send the file again.
  Jobs record `kind` (upload, url, reindex, restore, import, watch); job status has
  `kind` and `retryable`. UI: Retry in the corpus panel's recent jobs (which can now show
  finished ones too, and show without a watched folder); CLI `docrag jobs --retry`.
  **None.**
- Pass 13: `WATCH_INCLUDE` / `WATCH_EXCLUDE` — glob patterns for which files under
  `WATCH_DIR` are watched (a name, "*.py", or a path, "drafts/*"; an excluded directory
  name leaves its tree out). Excluded files are never deleted. Pass 12 added code and
  config files to the supported types; a folder that holds code can leave them out with
  `WATCH_EXCLUDE=*.py,*.js,*.ts,*.json,*.yaml`. CLI: `docrag ingest --include/--exclude`
  and `--tag`; `add-url --tag`. **None.**
- Pass 13: `POST /documents/preview` — how a file would be indexed (sections, passages,
  pages and the first 20 passages), parsed as an upload is and indexing nothing; at most
  two at once (429). UI "Preview a file…", CLI `docrag preview`. **None.**
- Pass 13: `RECENCY_BOOST_WEIGHT` (0 = off) orders the passages kept for an answer by
  rerank score plus the weight times how recent the document is (1 for the newest kept,
  0 a year or more older); nothing is added or dropped and fusion is untouched. Measured
  on a new set of superseded policies (`eval/corpus_recency`, `recency_eval.jsonl`):
  newest-version hit@1 0.50 → 0.67 at 0.1–0.2, 0.83 at 0.5, 1.00 at 1.0; the handbook,
  paraphrase, follow-up, compare, unanswerable and mixed sets were identical at every
  weight — but their documents were all uploaded within seconds, so the boost had
  nothing to act on there. Off by default: turn it on only where newer documents
  supersede older ones. **None.**
- Pass 13 (UI): a Saved answers panel (☆ on the rail, and in ⌘K) listing every saved
  answer across conversations, to open, unsave, filter or export as Markdown; "uploaded
  up to" in the composer's scope and in Search's filters, and a tag filter in Search;
  CSV export of the Asked questions and Feedback panels (cells that would start a
  spreadsheet formula are prefixed with '). **None.**
- Pass 13 (eval): retrieval runs over several formats break their scores down by format
  (`by_format`, beside the aggregates; shown by `harness report` and `harness diff`).
  CI runs the mixed-format set against its baseline, and `python -m
  eval.make_mixed_corpus --check` (CI, `make check`) tells when the committed corpus
  reads differently from a fresh build. A corpus can stamp upload dates with a
  `.uploaded_at.json`. **None.**
- Pass 12: questions and `POST /search` take `exclude_chunk_ids` (leave passages out; a
  left-out passage doesn't come back as another's neighbour text) and
  `uploaded_after`/`uploaded_before` (Unix seconds; `uploaded_at` is now an indexed
  payload field — documents indexed before upload times were recorded have none and are
  left out by a date filter). Citations carry the passage's `rerank_score` (null for a
  summary's passages, which are read in order); `POST /search` results carry `spans`,
  the sentences sharing the most words with the query. UI: "↻ without" on a citation
  asks again without that passage, its score is shown, Search marks the matching
  sentence (and in the viewer), has filters (section, documents left out, pages, upload
  date, result count) and follows the conversation's page range; the composer's scope
  takes "Uploaded since". CLI: `ask`/`chat`/`search --exclude-chunk/--uploaded-after/
  --uploaded-before`, and `search` takes `ask`'s page/section/exclude flags; MCP the
  same. **None.**
- Pass 12: tags on upload: a `tags` form field on `POST /documents` and `tags` on
  `POST /documents/from-url` (checked before the 202); giving tags re-indexes even the
  same bytes, so the tags are written. UI "Tag uploads" in the corpus panel (every
  upload, drop and URL from the tab until changed). **None.**
- Pass 12: `URL_REFRESH_INTERVAL_MINUTES` (0 = off; needs `URL_INGEST_ENABLED`) fetches
  URL-ingested documents again in the background, conditionally (a 304 or the same bytes
  re-index nothing), at most `URL_REFRESH_BATCH` per one-minute pass, in every workspace,
  through the same fetch slots and backlog as the routes. `docrag_url_refresh_total`.
  **None.**
- Pass 12: `GET /documents` lists `incomplete_filenames`: points from two ingests side by
  side, or fewer than the ingest meant to write (a container killed mid-write, a failed
  clean-up of the previous version). Bulk re-index and `AUTO_REINDEX_STALE` repair them;
  the card says "incomplete — re-index". Documents indexed before chunk totals were
  recorded are never flagged. **None.**
- Pass 12: `GET /documents/jobs?state=recent|failed` lists finished jobs the server
  still keeps (newest first, `limit`): a watcher's or an import's failures nobody
  polled. Traces carry `answer_status`, `truncated` and `dropped_history_messages`.
  **None.**
- Pass 12, UI: the Asked questions panel (was Unanswered) reads the whole query log: the
  answer rate, unanswered / all / most asked, identical questions grouped with a count,
  a filter, and buttons that name their question. Server activity shows the watched
  folder's skipped and waiting files and its recent failures, and cancels a job started
  elsewhere (full key). Settings shows readiness (Qdrant, the LLM provider, the index,
  each model), and a notice says when Qdrant or the LLM provider goes away mid-session.
  Answers can be saved (☆; a "Saved" filter in the conversation list, kept when the
  history is full like pinned ones, up to 20 conversations); `j`/`k` move between
  answers (each turn is an article for screen readers); the conversation list groups by
  day and filters by workspace, and `]`/`[` follow its order; the document viewer asks
  a question about one passage. An empty corpus (or a watched one) is listed again
  every 15 s (60 s) so a document added by the CLI or the watcher enables the composer.
  **None.**
- Pass 12, CLI and MCP: `docrag status` reads `/health/ready` (Qdrant, the provider,
  models, the index) and exits 1 when degraded; `docrag traces [list|show ID|export
  FILE]`, `docrag feedback`, `docrag original FILE -o PATH`, `docrag jobs --recent
  |--failed`; every MCP tool takes an optional `workspace`. **None.**
- Pass 12, eval: `eval/corpus_mixed` (`eval/make_mixed_corpus.py`) is the handbook with
  six documents rendered as PDF, DOCX, HTML, ODT, PPTX and XLSX, scored by
  `eval/datasets/mixed_eval.jsonl` (the handbook questions) against
  `eval/baselines/mixed_reranked.json` (`make eval-mixed`); measured identical to the
  Markdown run question by question. Retrieval runs record per-question and p50/p95
  latency, which `harness diff` and `harness report` show (never judged). **None.**
- Pass 11: questions take the narrowing `POST /search` has — `page_min`/`page_max`,
  `section`, `exclude_filenames` — and `chunk_ids` (both endpoints), so a question can be
  asked over passages picked in the Search panel ("Ask about these"), a page range of the
  one scoped document (the composer's scope popover), or away from some documents.
  Picked passages are the context exactly (no neighbour text is added). Every
  narrowing filters the same hybrid search, fusion and rerank, on every search leg (a
  follow-up's rewrite and raw question, expansion variants). Answers can be laid out
  (`ANSWER_FORMAT`, or `answer_format` per question: `bullets`, `table`, `brief`) and
  written in a language per question (`answer_language`, over `ANSWER_LANGUAGE`); one
  fixed sentence after the grounding rules, never replacing them. Settings → Answers
  sets both in the UI; the CLI has `ask --page-min/--page-max/--section/--exclude/
  --answer-format/--language`, MCP `ask` the same. All in the answer cache key and the
  trace. **None.**
- Pass 11: identical questions (and summaries) asked while one is running wait for it
  and replay its answer (`cached: true`, same trace id) instead of running retrieval,
  the rerank and the LLM again — at a local model the second used to queue behind the
  first for its whole generation. A stream shows `joining_identical_question`. Only
  without history and with the answer cache on; Regenerate never joins; a leader that
  fails leaves the follower to ask itself. `docrag_answer_inflight_joins_total`.
  **None.**
- Pass 11: estimated cost per answer (`usage.cost_usd` on responses, `done`, traces) at
  the hosted model's list price from LiteLLM's bundled table, and
  `docrag_llm_cost_usd_total{provider,model}`; local models cost nothing. Usage now
  counts every LLM call of a question (the condense and query expansion; on
  `POST /questions` the follow-ups too). Traces record the model (`config.llm_model`).
  **None.**
- Pass 11: `TRACE_STORE_PATH` (off) also keeps traces in sqlite (`TRACE_STORE_MAX_ROWS`,
  5000): a cached answer's or a feedback row's trace still opens after the in-memory ring
  moved on or the server restarted. `GET /traces/export` (full key) downloads a
  workspace's traces as JSON Lines; the Traces panel has "export JSONL". **None.**
- Pass 11: a re-upload, re-index, URL refresh or watched-folder change embeds only the
  chunks that changed; the rest keep their stored vectors (same point id — filename,
  page, section, text — and same chunking fingerprint). An 800-chunk document with one
  page edited re-indexed in 0.8 s instead of 109 s (M1, bge-small). After a chunker or
  chunk-setting change the chunks' text changes too, so nothing is reused there. A
  re-index therefore no longer re-embeds unchanged chunks; `INGEST_REUSE_VECTORS=false`
  embeds every chunk again. The embedding setup itself (dense and sparse models, BM25
  language, passage prefix) is checked on the collection before any write, as before.
  `docrag_ingest_vectors_reused_total`, ingest stage `reuse`. **None.**
- Pass 11: `AUTO_REINDEX_STALE` (off; needs `RAW_DOCUMENT_DIR`) re-indexes stale
  documents in the background, every workspace, at most `AUTO_REINDEX_BATCH` (4) jobs at
  a time so uploads still get through; it skips an index built for another embedding
  setup and waits for the tokenizer. `docrag_stale_documents`. **None.**
- Pass 11: `/health/ready` reports each model the startup warmup loaded (`models`): one
  that failed makes it `degraded` (503) until a background retry (once a minute, when
  readiness is asked) loads it; the UI says which. A tokenizer falling back to the
  heuristic counter is shown, never degraded. **None.**
- Pass 11: an audit line on `api.audit` (an `audit` object under `LOG_FORMAT=json`) for
  every document delete, tag change, re-index, refresh, version restore, job cancel,
  backup import and workspace create/delete, with the workspace, the key used
  (full/read/open; "system" for the folder watcher) and the client address. Kept at any
  `LOG_LEVEL`. Not per-user: there is one shared key. **None.**
- Pass 11, UI: an "Unanswered questions" panel (`QUERY_LOG_ENABLED`, full key) lists what
  the documents didn't answer, each with Ask / Search / Trace; a document's earlier
  versions (`RAW_DOCUMENT_VERSIONS`) are listed and restored from its card (⧗); totals
  for the corpus (documents, passages, pages, size, stale); "Upload a folder…" and
  dropped folders (one file per name, other types left out and named, at most 500);
  export a conversation as a self-contained web page, print it (only the conversation
  is printed), and the Markdown export has the title and each source's quotes; right-
  to-left text (Arabic, Hebrew) is laid out by its own direction; the answer footer
  shows tokens and cost. **None.**
- Pass 11, CLI: profiles in `~/.config/docrag/config.toml` (`--profile`,
  `DOCRAG_PROFILE`; a key is named by the variable holding it, `key_env`, never written
  in the file); `docrag completion bash|zsh`; `ask --format markdown` (sources as
  footnotes with their quotes); `chat` edits lines and remembers questions at a
  terminal. **None.**
- Pass 11, eval: `harness diff A.json B.json` lists every question that got better or
  worse between two runs (`--fail-on-regression`), `harness report` writes a run (with
  RAGAS scores, and a diff against a base) as one HTML page; `make eval-diff`,
  `make eval-report`. Datasets may name several facts the answer must all state
  (`answer_contains_all`); `eval/datasets/compare_eval.jsonl` asks two-sided questions
  of the handbook corpus. **None.**
- Pass 10: `POST /documents/reindex` lists `in_progress` (already being indexed; not
  queued a second time) and `failed` (could not be queued; the others were), and
  `POST /documents/{filename}/reindex` is a 409 while that document is being indexed. The
  CLI's `reindex --stale` prints both. **None.**
- Pass 9: stream `stage` frames `waiting_for_model` (another question has the local
  model) and `reading` (`prompt_tokens`, and `eta_ms` once this server's prompt-reading
  speed is measured); `citation_backfilled` on answers, `done`, traces and the answer
  cache ("auto-cited" in the UI), `docrag_citation_backfills_total`. The UI shows the
  time a question has waited and the reading estimate, keeps "checking citations…" in
  view under text that has already streamed, explains each badge in words, and on a
  "not found" answer lists the passages it read and offers "Ask across all documents"
  (when it was scoped) and "Search the passages". Opt-in prompt trimming:
  `PROMPT_TOKEN_BUDGET`, `RERANK_RELATIVE_FLOOR` (trace drop reason `relative_cut`) and
  `GENERATION_HISTORY_ASSISTANT_CHARS`, all 0 (off). CLI: `docrag chat` (questions with
  the conversation as history), `ask --strict` (exit 3 when the documents don't answer),
  plain-language status notes and a progress tick every 15 s; MCP `ask` takes `history`.
  Eval: `answer` mode goes through `RagPipeline.answer` (history included), rows can carry
  `answer_contains` (`fact_hit_rate`, no judge model), rows are saved as they finish
  (`--resume`, `--limit`), and `make eval-retrieval|eval-answer|eval-ragas`. **None.**
- Pass 8: traces carry `condense_note` (why a follow-up wasn't rewritten, or its rewrite
  was cleaned or rejected; shown in the Trace tab) and the reranker model in `config`. The
  server warns at startup when `RERANKER_MODEL` is changed and `RERANK_MIN_SCORE` is not:
  the floor is on the default model's score scale. `eval/datasets/paraphrase_eval.jsonl`
  (questions worded unlike their passage) and six elliptical rows in
  `followup_eval.jsonl`. **None.**
- Pass 7: identical re-sends are left alone. A document uploaded (or watched, or fetched)
  again with the same bytes, under current chunking, finishes `done` with `unchanged:
  true` and nothing re-embedded; a watched file that was only touched takes its new time.
  Chunks carry `content_sha256`. **Recommended** (documents indexed before have no hash,
  so their next identical upload still re-indexes once).
- Pass 7: URL-ingested documents keep their source (`source_url`, with the server's
  ETag/Last-Modified): `source_urls` on `GET /documents`, a link on the card, and
  `POST /documents/{filename}/refresh` (and `docrag refresh`) to fetch again —
  conditionally, so an unchanged page costs a 304 and no job. Re-index keeps the source.
- Pass 7: `GET /documents/jobs` lists the jobs queued or running in a workspace, whoever
  started them; the corpus panel shows the ones this tab didn't start.
- Pass 7: the watched folder retries a file whose read or indexing job failed, with
  backoff (`WATCH_MAX_RETRIES`, `WATCH_RETRY_MAX_SECONDS`), and stops retrying a refused
  one until it changes. `GET /watch` reports its last pass and `POST /watch/scan` runs
  one now; the corpus panel shows both (`watch_enabled` on `/config`).
- Pass 7: `POST /search` narrows by `page_min`/`page_max`, `section` and
  `exclude_filenames`.
- Pass 7: `ANSWER_LANGUAGE` (`match`, or a language name) for answers and summaries.
- Pass 7: token usage the provider reported, per answer: `usage` on `QuestionResponse`,
  `SummaryResponse`, the `done` frame and the trace (generation and the citation retry;
  not condensing, query expansion or follow-ups).
- Pass 7: `/health/ready` reports `originals_kept`; the UI shows a banner when the index
  doesn't match the embedding setup (with the way out that works on this server), shows
  the server version in Settings, and offers a reload when the server is updated.
- Pass 7 UI: "Ask again" on a question left without an answer; a 429 is waited out with
  a countdown and asked again (up to three times); "weakly supported" on answers whose
  best passage only just cleared `RERANK_MIN_SCORE`; "not relevant" feedback on a single
  cited source (`citation_source_number`); "Ask about these" on documents; a jump to the
  latest turn; a question box that grows with the text; palette entries to read or
  summarize each document, copy the last answer and export every conversation (importing
  that file restores them all); ⌘⇧F search, ⌘\\ inspector, `]`/`[` between
  conversations and `?` for the list; clickable retrieval candidates; the trace's full
  id, request id, query variants, token usage and error; Traces and Feedback filters.
- Pass 7 CLI/MCP: `docrag read`, `delete`, `tags`, `reindex`, `refresh`, `jobs`,
  `workspaces`, `watch`, and `--tag` on `ask`/`search`; MCP `list_workspaces`, `tags`
  on `ask`/`search_passages`, `read_document(around_chunk_id=)`, and answers that list
  the exact sentences each citation rests on.
- Pass 7: briefs — one cited overview of 3 to `SUMMARY_MAX_DOCUMENTS` (5; at most 10,
  and never more than `SUMMARY_MAX_BATCHES`, since each document takes a part)
  documents, organised by theme: `mode: "brief"` on `/questions/summary*`, "Brief" for
  three or more selected documents in the corpus panel, `docrag summarize` with three
  or more files, and MCP `summarize`. **None.**
- Pass 7: a query log (`QUERY_LOG_ENABLED`, off by default; `QUERY_LOG_PATH`,
  `QUERY_LOG_MAX_ROWS` 20 000): one row per question or summary — text, workspace,
  outcome, best passage score — kept in its own sqlite file beyond the trace buffer.
  `GET /query-log` (full key; `?uncovered=true` for what the documents didn't answer)
  and `docrag queries`. **None.**
- Pass 7: document versions (`RAW_DOCUMENT_VERSIONS`, 0 = off; needs
  `RAW_DOCUMENT_DIR`): a re-upload keeps the previous original (up to that many);
  `GET /documents/{filename}/versions`, `POST /documents/{filename}/versions/{version}/restore`
  (full key; a job indexing those bytes like an upload, which keeps the version it
  replaces) and `docrag versions FILE [--restore VERSION]`. Deleting the
  document deletes its versions; backups hold only the current original. **None.**
- Pass 7: `QDRANT_QUANTIZATION=scalar` stores int8 copies of the dense vectors in RAM
  (about a quarter of the memory) and rescores the best `QDRANT_QUANTIZATION_OVERSAMPLING`
  (2.0) × limit candidates with the original vectors. Applied to an existing collection
  in place at startup, and removed again with `none`; in the eval fingerprint.
  **Re-index: none.**
- Pass 7 eval: answer-mode runs report `cited_relevant_rate`, `answered_rate`,
  `uncited_rate` and, on unanswerable rows, `refused_unanswerable_rate`; rows can carry
  a `history` and are scored on the rewritten follow-up, as the API retrieves it
  (`eval/datasets/followup_eval.jsonl`, handbook corpus).
- Pass 7 eval: datasets can hold unanswerable questions (`expect_no_context`), scored as
  `no_context_rate`; `eval/datasets/unanswerable_eval.jsonl` against the handbook corpus.
- Workspaces (`WORKSPACES_ENABLED`, off by default): separate corpora, one Qdrant
  collection (`<QDRANT_COLLECTION>__ws_<name>`) and originals folder each, chosen per
  request with `X-Workspace`; `GET/POST /workspaces`, `DELETE /workspaces/{name}` (empty
  only). The answer cache, the filename lock and the ingest sequencer are per workspace.
  The UI has a workspace menu in the corpus panel, and each conversation belongs to the
  workspace of its first question: choosing another workspace opens a fresh chat, and
  opening a conversation switches back to its workspace (the list names it). The
  workspace in use is held per browser tab. Answer feedback is kept per workspace too:
  `GET /feedback`, a backup and a restore cover only the request's workspace (the
  feedback file gains a `workspace` column in place, its rows in the default one), and
  `eval.harness from-feedback --store` takes `--workspace`. **Re-index: none** — the
  default workspace is the existing collection.
- `POST /documents/from-url` (`URL_INGEST_ENABLED`, off by default): the server fetches a
  document and indexes it like an upload; public addresses only unless
  `URL_INGEST_ALLOW_PRIVATE`, the checked address pinned for the connection, redirects
  re-checked, `MAX_UPLOAD_BYTES` and `URL_INGEST_TIMEOUT_SECONDS` apply. **Re-index: none.**
- A watched folder (`WATCH_DIR`, `WATCH_INTERVAL_SECONDS`, `WATCH_DELETE_MISSING`): new and
  changed files are indexed as they appear, into the default workspace or
  `WATCH_WORKSPACE` (created at startup when missing; a bad name, or workspaces off,
  stops startup naming the setting). **Re-index: none.**
- The `docrag` command (status, documents, ingest, add-url, ask, search, summarize,
  export, import) and an MCP server, `docrag-mcp`, both over the REST API. They are their
  own small package (`uv tool install ./cli`, `./cli[mcp]` for the server; httpx only,
  none of the server's dependencies); `python -m cli` / `python -m cli.mcp_server` run
  them from the repository. CI builds the wheel and runs it. **Re-index: none.**
- A multilingual profile: `SPARSE_LANGUAGE` (BM25 stemming) and `DENSE_PASSAGE_PREFIX`
  (e5-style models), both recorded with the collection and checked like the dense model;
  README "Multilingual documents" lists the supported models. A small Spanish/German/
  French fixture (`eval/corpus_multilingual/`, `eval/datasets/multilingual_eval.jsonl`,
  including English questions about the non-English documents) has its format and
  labels checked in CI (the labelled files and passages exist in the corpus); no model
  runs on it there and it has no baseline yet. **Re-index: none** for the defaults; switching to the profile is
  a new vector space (re-index).
- Whole-document summaries and comparisons: `POST /questions/summary` and
  `/questions/summary/stream` read every passage of one document (or two, to compare),
  in parts of `SUMMARY_BATCH_CHARS`, as cited notes combined into one answer; at most
  `SUMMARY_MAX_BATCHES` parts (a longer document is read at evenly spaced passages,
  reported as `chunks_read`/`chunks_total`), with `SUMMARY_MAX_TOKENS` for the answer.
  Same key, slot, rate limit, citation retry and answer cache as a question. The UI has
  ∑ on each document card, Compare for two selected documents, and a ⌘K command for a
  scoped document; Retry and Regenerate repeat the summary. **Re-index: none.**
- Suggested follow-up questions (`FOLLOWUPS_ENABLED`, off by default; `FOLLOWUP_COUNT`,
  `FOLLOWUP_MAX_TOKENS`): one extra LLM call after an answer that cited its sources,
  sent as `followups` on `/questions` and a `followups` frame after `done` on the
  stream, and shown as one-click questions under the latest answer. **Re-index: none.**
- Anthropic (Claude) generation: `LLM_PROVIDER=anthropic` or per question, with
  `ANTHROPIC_API_KEY` and `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`). Optional like
  OpenAI; embeddings stay local. `GET /config` reports `anthropic_available`/
  `anthropic_model`. **Re-index: none.**
- `eval/harness.py from-feedback`: drafts a labeled retrieval dataset from answer
  ratings (the feedback store or a backup zip) — thumbs-up questions labeled with their
  cited documents, thumbs-down questions written to a review file. **Re-index: none.**
- Excel (`.xlsx`) and PowerPoint (`.pptx`) uploads (`openpyxl`, `python-pptx`). Each
  sheet is a page, its rows rendered like a CSV's and labelled with spreadsheet row
  numbers (`Costs · Rows 2-51`); each slide is a page titled by its slide title, with
  its tables and speaker notes. A slide or a sheet's row range is never merged into its
  neighbour, so even a one-line slide is cited as itself. `MAX_SPREADSHEET_CELLS`
  (200 000) caps a workbook; XML DTDs and zip bombs are refused as for DOCX and EPUB.
- `answer_status` gains `uncited` (an answer that cites none of its sources, even after
  the citation retry — it used to read as `answered`), and answers carry `truncated`
  when the model stopped at its token limit. The UI flags both ("no sources cited",
  "cut off").
- Metrics: `docrag_answers_total{status}`, `docrag_answers_truncated_total`,
  `docrag_citation_retries_total`, `docrag_feedback_total{rating}`,
  `docrag_llm_tokens_total{provider,kind}` (what the provider reports),
  `docrag_question_slots_in_use`, `docrag_ingest_backlog_bytes`/`_jobs`,
  `docrag_corpus_documents` and `docrag_build_info{version}`. `/health` reports the
  version. Under `LOG_FORMAT=json` each request gets one JSON access line with its
  request id (uvicorn's plain-text access line is silenced then).
- A cancelled or refused upload no longer empties the answer cache (only an ingest that
  started writing does). Passage search keeps adjacent passages it used to drop as
  neighbours of a better one (only answers expand neighbours back in).
- The README has a reverse-proxy guide (nginx, Caddy, `FORWARDED_ALLOW_IPS`,
  `--root-path`), curl examples and a Prometheus scrape config.
- EPUB and email (`.eml`) uploads. EPUB chapters are read in reading order, through the
  HTML parser; the chapter's position is its page. An email's headers (subject, sender,
  recipients, date) are a section of their own, then the plain-text body (or the HTML one
  when there is none). Attachments are not indexed. No new dependencies.
- `GET /config` lists the accepted upload types (`supported_extensions`); the UI's file
  picker, drop check and dropzone label follow it.
- Answers say how well they are grounded: `answer_status` (`answered`,
  `insufficient_context` — the model said the documents don't cover it and cited none —
  or `no_context` — nothing cleared the rerank bar) and `top_rerank_score`, on
  `/questions` and the stream's `done` frame, cached answers included. The UI marks such
  an answer "not in your documents".
- Pinned conversations: listed first and never dropped by the 20-conversation cap (at
  most 10 pins). Pin from the conversation row or ⌘K.
- Conversation search matches question and answer text, not just titles; a match shows
  where it was, and opening it scrolls to that turn.
- The source viewer can show a stored PDF original at the cited page (with
  `RAW_DOCUMENT_DIR` set, up to 50 MB), using the browser's own PDF viewer.
- Latency observability: `first_token_ms` (request to first streamed token) and
  `rerank_wait_ms` (time queued behind another question's rerank) in timings, traces and
  `docrag_question_stage_seconds`; `docrag_ingest_stage_seconds{stage=parse|chunk|embed|write}`.
- `INGEST_UPSERT_BATCH_SIZE` (default 256).
- `CONTEXT_NEIGHBOR_MAX_CHARS` (default 0, off): keep only that many characters of
  neighbour text on each side of a retrieved chunk. At `CHUNK_SIZE_TOKENS=96`, 300 cut
  about 1 s of prefill on qwen2.5 (M1) with the same answers and citations on 11
  questions; not measured at the default chunk size.
- Citations point at the passage an answer rests on: each cited source carries `spans`
  (`start`, `end`, `quote` within the chunk's text), matched from the answer's citing
  sentences without any model call (numbers match as digits or words: "45" finds
  "forty-five"). On `/questions` and the `done` frame (the `sources`
  frame, sent before the answer, has none). The viewer marks the passage and the hover
  preview quotes it instead of the chunk's opening.
- Corpus panel: read a document from its card (the viewer from its first passage);
  select several to delete, tag or re-index at once; filter by tag; sort by name, upload
  time or size (remembered).
- Other conversations can be opened, started, imported or deleted while an answer
  streams; it keeps writing to the conversation it was asked in, and the open one holds
  sending until it finishes.
- An unsent question is kept per conversation, across switches and reloads.
- An empty conversation offers example questions about the newest documents, or an
  upload button when there are none.
- The search panel keeps its query and results when another panel is opened.
- "API unreachable" retries on its own (2 s doubling to 30 s) and offers Retry now; a
  trace that failed to load can be retried from the inspector.
- `make check` runs the backend and frontend gates CI runs; `make golden` regenerates
  the pinned snapshots.
- `RATE_LIMIT_PER_MINUTE` (default 0, off): requests per minute per client that change
  something (questions, searches, uploads, feedback, deletes…) or carry a wrong API key;
  past it, 429 + `Retry-After`. Reads and upload progress polls are never limited.
  Counted in `docrag_rate_limited_total`.

### Faster
- Pass 10: matching an answer's sentences to its sources (citation backfill and spans)
  works out each source's sentence words once: ~180 ms of CPU per local-model answer
  became ~12 ms (15 sentences, 6 sources). Id and metadata scrolls read 2048 points a
  page (was 256): a 50k-point document's ids 2.5-3.5x and its metadata ~2x faster. A
  re-upload with dedupe checks one point's hash before scanning the document under its
  lock (2 ms instead of 0.06-0.6 s when the file changed). A tag-scoped question's
  stored-tag lookup runs on its own small pool: on the shared one, a few cold lookups
  (a whole-collection scan each) held every worker and other questions' searches
  waited behind them. An ingest already refused
  (cancelled, superseded, its original deleted while queued) stops before parsing.
  Deleting a document removes its points by filter in one call (0.24 s instead of
  0.48 s at 50k points, under the document's lock).
- The reranker scores candidates shortest first, so each batch pads to similar lengths:
  about 22% faster over 50 candidates (jina int8, M1). The int8 model's scores depend
  slightly on which passages share a batch, so low-scoring candidates can trade places
  (measured: top result unchanged on 10 of 10 questions, handbook eval metrics identical);
  that was already true of the order fusion happened to produce.
- Search returns only the six payload fields a candidate is built from; neighbour
  expansion only two.
- A tag-scoped question gets its tags' stored spellings from one facet call, alongside
  embedding, instead of a full scan of the collection whenever the listing cache was cold.
- Repeated query text (Regenerate, Retry) reuses its embedding.
- Condensing a follow-up sends the last four messages, with long answers clipped, instead
  of the whole history.
- The manual-fusion fallback sends both retrieval legs in one Qdrant call.
- Ingest writes 256 points per upsert instead of 64, so the filename lock is held through
  fewer round trips.
- The UI boots with `/config`, `/access` and the document list in parallel (no `/health`
  first) and says "Connecting…" instead of "Upload a document" until the list arrives;
  the question box can be typed in meanwhile.
- Built JS and CSS ship precompressed (`.br`, `.gz`) and are served with a year of
  caching under `/assets/`; `index.html` is revalidated. About 70% fewer bytes on a cold
  load.
- Uploads: two files are sent at a time, but an accepted file no longer holds its slot
  while it is indexed; job polling drops back to 1 s whenever a job moves.
- Fewer re-renders while an answer streams (memoized panels, stable handlers), a
  reloaded chat stays scrolled to the bottom as it renders, a hovered citation prefetches
  the viewer, and switching conversations is a transition.
- `GET /export` streams its zip as it is written (bounded memory, nothing spooled to the
  container's tmpfs), and reads feedback a page at a time.
- After an upload, delete or tag change the document listing re-reads only the
  documents that changed instead of scanning the whole collection; a restore reads it
  once rather than once per document.
- The listing finds stored originals with one directory read; an upload with a known
  size is read in one call (it used to be held twice); ingest holds sparse vectors as
  arrays; feedback pruning runs only past the cap.
- The corpus panel re-renders only the card an upload poll changed; a long conversation
  lays out only the turns near the viewport.

### Fixed
- Pass 18 (found testing with gpt-5-mini): a continued answer from a provider that
  can't be prefilled (OpenAI; `AUTO_CONTINUE_MAX` and Continue) no longer repeats the
  words, list marker or list item it picked up from ("It also It also states");
  a cut just after "(" isn't followed by a space. The wrong-number check counts a cited
  source's file name and section ("the 2019 file [7]" of
  `travel_policy_2019_archived.md`), reads "forty‑five" with a typographic hyphen,
  takes "thirty cents" as "€0.30", and ignores a count of the documents themselves
  ("all three policies"). Live with gpt-5-mini over the handbook: 9 continuations with
  no repeated words; the compare and brief false positives gone.
- Pass 18: a sitemap is read as a stream and at most 50,000 entries (the protocol's
  limit) are taken from one listing: a 50 MB sitemap of short entries peaked near 1 GB
  (now 9 MB). The folder watcher waits on a nearly full disk (`MIN_FREE_BYTES`) as it
  does on a full queue, instead of giving up on the file. A prompt is no longer taken for
  cut when it is padded (a Markdown table of `------` cells read whole on Ollama was
  flagged): a cut is now judged against the smaller of two estimates — characters, and
  words and punctuation runs; a real cut (num_ctx 2048) is still flagged. Recent
  searches are kept per workspace, and a prefetched passage page is never handed to
  another workspace. Conversations the history cap lets go, and a cleared
  conversation's turns, go to Recently deleted. Unsaving an answer keeps keyboard focus
  in the list.
- Pass 18: a cut-off summary isn't cached; Continue refuses a summary's trace; a
  summary not streamed stops when its client leaves; Regenerate replaces the reply kept
  in the prompt cache; search `explain` judges a file by its best passage. An original
  dated before 1980 no longer breaks every export. Background imports clean up their
  temporary files and say `failed` when they end on an error; a cancelled restore leaves
  feedback alone. Captions starting with NOTE or STYLE are kept; RTF emoji are read.
  `replace` on a URL the remote server names now replaces. Repair refuses to delete the
  originals of a lost index. The settings check doesn't warn on a stock install and says
  when Ollama lacks `LLM_MODEL`. Child sitemaps stay on the sitemap's host. Background
  imports leave a quarter of the indexing queue to uploads. UI: Continue writes into the
  same answer; "Ask about this" closes the viewer first; a prefill no longer replaces a
  draft; token totals count replaced answers; Search keys and "Ask about these" after a
  similar search; Recently deleted confirms before deleting for good; the saved-answer
  check searches as the answer was asked; light-theme contrast; viewer contents focus.
- Pass 17: `/questions` (not streamed) stops when its client leaves, before its next
  expensive stage, as the stream does; its rewrite and query-expansion calls wait their
  turn at a local model. Citation markers past the last source are removed. "Insufficient"
  and "does not contain" count as a refusal only when the sentence is about the sources.
  Chinese and Japanese questions no longer always pay for a rewrite call. OpenAI-compatible
  streams report token usage. A sitemap page no longer replaces a document uploaded after
  the import began. Backup checks don't decompress past a cap, one at a time. Old-backup
  pruning keeps the newest one that passed its check. The watcher stops reading files once
  the queue is full, and skips Office lock files. Ratings, "not relevant" and "use this
  version" stay in their own conversation, not an edited copy of it. The server's
  settings are read again when its health changes. Stopped answers can't be rated. The
  corpus panel keeps staged files across panel switches. Undo after a delete lasts 10 s.
  Older Safari shows citations as plain text instead of a blank page.
- Pass 16: two pages of one sitemap import with the same file name no longer replace
  each other (or an upload of that name); two watched folders into one workspace are
  refused at startup (they re-indexed each other's files forever, and a delete in one
  removed the other's document); a workspace can't be deleted while a sitemap import
  still adds pages to it; a zip upload is budgeted as an import (MAX_IMPORT_BYTES, not
  MAX_UPLOAD_BYTES), its member cap counts documents (not Finder's `__MACOSX` entries),
  and a damaged bzip2 or LZMA member is listed instead of failing the request (also in
  `/import` and verify); a Latin-1 sitemap keeps its accented URLs; a retried URL job
  keeps its refresh interval; ODP text in custom shapes and grouped shapes is read; a
  notebook code cell holding a fence stays code; `PUT` passes CORS (workspace
  settings from another origin); the backup restore audit names the stored backup,
  and "Back up now" is audited as a request.
- Pass 16: error and closed-early traces keep the passages retrieval found and the
  tokens spent; leg ranks are fetched only for answers that are traced (not for search,
  re-checks or the eval harness), without losing the best rank to a race; the cached
  answers list names a summary's mode and documents and matches workspaces by their
  key, not any matching value; summary cache hits are counted.
- Pass 16, UI: labels added in another tab during an answer are kept; an edited copy
  keeps its conversation's labels; Undo after a delete resets the inspector; the trace
  re-run form resets per trace and aborts a search left behind; "keep this, delete the
  others" stops naming deleted copies; restoring a stored backup follows its jobs in
  the corpus panel; saving workspace settings re-reads the cache count; a zip shows a
  card while it uploads (Cancel stops it) and an empty one says so; focus returns to
  Reformat, the version toggle and Find when they close; a deep link focuses its turn;
  the viewer's header wraps at 390 px and small chips get 24 px touch targets.
- Pass 15: a backup's check survives a restart. Each check is kept beside its file
  (`.docrag-….zip.check.json`, keyed on size and modification time, so a file changed
  since reads as unchecked), written by the scheduled write and by `POST
  /backups/{name}/verify`, and removed with the backup when it is pruned; it used to be
  memory only, so after a restart every backup listed "not checked".
- Pass 15: a summary answered from the cache over the stream reports `parts_skipped`
  and `notes_truncated` (0: only whole summaries are cached), as the first answer did.
- Pass 15: retrying a failed URL job (or re-queuing one after a restart) no longer
  replaces a document uploaded under that name since: a 409. **None.**
- Pass 15: an original that can't be saved (a full disk) no longer takes the document's
  earlier versions with it. **None.**
- Pass 15: scheduled backups clean up the partial file a killed process left, report
  each workspace's last attempt (`backups_failing` on `/health/ready`), and a backup
  removed meanwhile no longer stops the pass. **None.**
- Pass 15: a gzip download cut off without a length is refused instead of indexed
  half-way; one of several gzip members is read whole. **None.**
- Pass 15: importing the same backup again while its documents are still indexing no
  longer queues them twice. Bulk re-index names stale documents with no original
  (`no_original`). A backup carries the watched-folder marker. **None.**
- Pass 15 (UI): an unchanged document listing no longer re-renders every answer and
  card; Enter in the edit box while an answer streams keeps the edit; the conversation
  search box stays while it filters; a send queued during startup no longer goes to
  another conversation; "Questions that cited this" lists this workspace's answers only;
  Escape on a citation preview no longer stops the answer; a second citation into the
  open viewer no longer cancels "Load more". **None.**
- Pass 14: `POST /documents/{f}/refresh` is a 409 while the document is being indexed
  (a second click fetched again and queued a job that could only fail). **None.**
- Pass 14: deleting an orphaned original that can't be removed is a 500 naming
  `RAW_DOCUMENT_DIR`, not an unhandled error. **None.**
- Pass 14: a backup whose manifest or feedback is nested deeper than the JSON parser
  allows is a bad manifest (400) or one skipped row; it was a 500, or every later
  feedback row dropped. **None.**
- Pass 14: a summary with a misconfigured provider leaves an error trace. **None.**
- Pass 14 (UI): scope pruning waits for the stored history to load (it could make the
  short localStorage copy win over IndexedDB's full one); the palette's "Copy answer"
  carries the source footnotes and works on plain HTTP; the inspector forgets a pinned
  trace on a workspace switch; Tab from outside an open dialog goes back into it; an
  error is announced once, not again each time its conversation is reopened.
- Pass 13: a non-ASCII ETag (from a server, or a backup's manifest) made every refresh of
  that document fail before it was sent (a 500 on the manual refresh); validators that
  can't be sent back are no longer kept or sent. **None.**
- Pass 13: malformed ODT files — a non-numeric repeat count, a space run of two billion,
  nesting past the recursion limit — no longer crash the parse or exhaust memory. An
  image is refused below Pillow's own bomb threshold with its size named, and each TIFF
  page is size-checked before it is decoded. A JSON number too long to read is a clear
  error. **None.**
- Pass 13: a malformed file that trips a parsing library (a bad number, deep nesting, a
  huge declared size) fails as a document error, so the folder watcher stops retrying it
  instead of retrying it on every pass. **None.**
- Pass 13: search highlights work for a query with ligatures (it is highlighted as it was
  searched). **None.**
- Pass 13 (CLI, MCP): `--uploaded-before 2024-05-31` (and MCP's `uploaded_before`) means
  through that day, as the web UI's "uploaded up to" does; it was that day's midnight,
  which left out everything uploaded on it. A date-time is still exactly that moment.
  **None.**
- Pass 13: the background re-index (`AUTO_REINDEX_STALE`) writes a `document.reindex`
  audit line (with `scheduled`), and the add-from-URL audit line names its tags.
  **None.**
- Pass 13 (UI): saving an answer no longer saves it in an edited copy of its
  conversation as well; conversations holding a saved answer, and the saved answers'
  passages, are kept in the browser's local copies. The corpus panel's job and watcher
  polls pause while the tab is hidden; the Traces, Asked questions and Feedback lists
  reload when the workspace changes; upload tags are cleared with it; Search marks
  results from another scope; the Search page filter no longer mixes its range with the
  conversation's; a long matched sentence is still marked in its snippet, and a snippet
  never splits an emoji. Light-theme contrast of the corpus panel's small controls,
  24 px tap targets, reduced motion for j/k, and focus back on "Ask about this" after
  Escape. **None.**
- Pass 12: a summary the documents couldn't support is traced as
  `insufficient_context` (it was always "ok"), so the query log lists it as unanswered.
- Pass 12: a `/questions` answer with nothing to answer from no longer waits for another
  question's generation at a local model (it makes no LLM call).
- Pass 12: a backup keeps where a URL-fetched document came from (`source_url`, ETag,
  Last-Modified in the manifest), so a restored copy can still be refreshed; older
  backups still import.
- Pass 12: restoring an earlier version 409s while the document is indexing, checks the
  indexing queue's room before reading the file, and keeps the document's source URL.
- Pass 12: uploads, URL ingests, watched-folder ingests, `GET /export` and
  `POST /watch/scan` are audited too.
- Pass 12: a citation of a table row (CSV, XLSX, a Markdown or PDF table) quotes that
  row: rows are joined by line breaks in the chunk text, so a data table with no full
  stops was one "sentence" and the quote was the whole chunk (measured on a 40-row CSV
  at the default chunk size: 1,044 characters on average, now 55). Chunk boundaries and
  every other chunk's text are unchanged, so `CHUNKER_VERSION` stays 9 and nothing is
  listed as stale. **Recommended** for documents with tables — but a same-bytes
  re-upload, the watcher and a URL refresh leave a document as indexed: use ↻ re-index
  (or upload it with tags, or after a change). A bulleted answer is also backfilled
  bullet by bullet.
- Pass 12: citation quotes no longer start with a Markdown heading's `#` marker; the
  chunk's own heading title (and a setext underline) stays off the quote, and a quote
  never joins the sentence before a heading. **None.**
- Pass 12, UI: editing a question keeps the page range (and passages it was asked
  about or without); a page range typed back to front is read in order (it was a 422
  on every question); removing a tag or document from the scope keeps the page range
  while its one document stays; Search uses the conversation's page range.
- Pass 10: a follow-up's rewrite and every summary call wait their turn at a local model
  (`OLLAMA_MAX_PARALLEL`) the way an answer does: announced (`waiting_for_model`), and
  given up when the reader leaves. They used to wait up to 15 minutes silently, holding
  the question's slot after the reader had gone. Opt-in query expansion does the same.
- Pass 10: a streamed question or summary whose reader leaves stops at once. Starlette
  heard the disconnect, but its cleanup waited for the stream's step in flight, which
  on a quiet stream (waiting for the local model) blocked until the next 15 s keepalive:
  the question kept its slot that long (measured live: freed after ~1 s now, was held
  for the whole of the other answer). Summaries also report `citation_backfilled`. `/questions`
  holds the model through the answer, its citation retry and follow-ups, as the stream
  does, and its `total_ms` includes the follow-ups.
- Pass 10: summaries get citation backfill on local models like answers do (`backfill`
  mode used to show "checking citations…" and add none); an answer whose only marker sat
  in an echoed source-header line now announces its citation retry; a combined summary's
  notes are cut by weighted length (CJK) with no per-note floor that could overrun a
  small context window.
- Pass 10: the learned prompt-reading rate ignores one cold model load (the next slow read
  is believed) and is also learned from non-streamed calls.
- Pass 10: "Re-index all" no longer fails with a 500, leaving queued jobs without ids, when
  an original is deleted mid-loop or one job can't be queued, and doesn't queue a
  document a second time while its first re-index runs; a single re-index of an
  original that vanished is a 404. A backup listing one name twice queues it once. A
  watched-folder deletion that fails (Qdrant down) is retried next pass instead of ending
  the pass. A parse child that can't start no longer leaks its pipe, and one that dies
  reports its exit code.
- Pass 10: the browser never saves over a chat history it failed to read (one IndexedDB
  read error used to replace the full history with the 20-conversation localStorage
  copy); a conversation renamed or pinned in one tab reaches the others (it wasn't in
  that copy when it was old, and the next tab's save undid the rename); "Ask about these"
  scopes at most 500 documents (more made every question a 422); the corpus list
  refreshes when a background job ends even if another started meanwhile; a finished
  upload shows its chunk count at once.
- Pass 10, CLI and eval: a job poll that fails briefly (a restart, a 502) no longer
  reports a still-running upload as failed; `chat` and the MCP `ask` trim history to
  what the server accepts (a long earlier answer was a 422); an upload waiting on a full
  queue stops at `--timeout`. `eval.harness answer` exits 1 when every question failed,
  `--resume` survives a half-written last line and re-scores kept rows, and its output
  feeds `ragas_runner` (rows with an error or no context are skipped and counted). The
  retrieval baseline gate compares every level the baseline has (`unanswerable` too).
- Pass 10: the UI's readiness check times out like every other request (a server that
  accepted the connection and never answered left it pending). Deleting a workspace
  forgets only its own cached listing (every workspace's was dropped). A workspace seen
  to exist still counts as existing while Qdrant is briefly unreachable, so requests
  that need nothing from Qdrant (job polls during an upload) don't fail with a 503.
- Pass 10: `QDRANT_COLLECTION` is checked at startup against what Qdrant refuses
  (empty, over 255 characters, `< > : " / \ | ? *`); `CHUNK_SIZE_TOKENS` past 512 and
  `RAW_DOCUMENT_VERSIONS` without `RAW_DOCUMENT_DIR` are warned about.
- Pass 9: long questions on a local model timed out before the first token.
  `LLM_REQUEST_TIMEOUT_SECONDS` reached httpx as the longest silence allowed (LiteLLM
  turns an `httpx.Timeout` back into one number for Ollama), and Ollama is silent while
  it reads the prompt: an 8.5k-token prompt failed at 60 s on an M1. A local call's
  timeout now adds the prompt's estimated tokens over `LLM_PREFILL_TOKENS_PER_SECOND`
  (40, or the slower rate measured), and Ollama's non-streamed calls are streamed and
  joined so the timeout bounds a silence, not the whole answer; the same prompt answers
  (first token at 79 s). The timeout message names the time it allowed. **None.**
- Pass 9: a second question asked while Ollama answered another timed out without ever
  being read — Ollama answers one request at a time, and the queued one's timeout ran.
  Calls wait in DocRAG for `OLLAMA_MAX_PARALLEL` (1) places, and their timeout starts
  when they are sent; both questions answer. **None.**
- Pass 9: Ollama streams reported no token usage (`usage` was always empty); streams now
  ask for it. **None.**
- Pass 9: an uncited refusal ("The documents do not mention X.") was `uncited`, and
  went to a second generation asking for citations — on the weak-match path, against a
  prompt that had said not to cite. It is `insufficient_context`, and a weak-match
  refusal is never retried. An answer with a caveat ("Mileage is thirty cents per
  kilometre, but the document does not give the currency [1]", "… — it does not specify
  the days") is `answered`, not a refusal; "does not include" and a refusal that lists
  the sections it had are refusals. **None.**
- Pass 9: the eval's `answer` mode ignored a row's `history`, so a follow-up was asked
  as a standalone question. **None.**
- Pass 8: a question the documents answer was refused ("I do not have enough
  information…") whenever the reranker scored every passage under `RERANK_MIN_SCORE`.
  The floor is on one model's score scale: "what are foundational models" against a
  passage starting "Foundation models: You have trained your own model…" scored 0.006
  with `Xenova/ms-marco-MiniLM-L-6-v2` and 0.154 with the default jina reranker, so the
  answer depended on which side of 0.15 a score fell. Now the `RERANK_FALLBACK_COUNT`
  (3) best-ranked passages go to the model anyway, and the prompt tells it they match
  only weakly: answer only if they state the answer, else say the documents don't cover
  it. Such an answer carries `weak_matches: true` (`QuestionResponse`, the `done`
  frame, the answer cache) and is marked "weak match" in the UI; a refusal is still
  `insufficient_context`. `RERANK_FALLBACK_COUNT=0` restores the instant refusal. A
  question nothing clears the bar for now costs one LLM call. Measured on 42
  answerable and 12 unanswerable questions: gpt-5-mini answered 41/42 (jina) and 40/42
  (MiniLM), up from 37 and 35; qwen2.5 37/42 with either, up from 37 and 35; every
  configuration still refused 12/12. Refusals that cite the sources they looked at are
  recognised in more of the ways gpt-5-mini and qwen2.5 phrase them (a refusal after
  ", but", sentences that only say what the sources are about, a trailing run of bare
  markers). **None.**
- Pass 8: traces carry `weak_matches` (shown in the Trace tab), and `docrag ask` and the
  MCP `ask` tool say when an answer rests on weak matches. **None.**
- Pass 8: a line copying a source's header ("[1] filename=…; page=…; section=…"), which
  qwen2.5 appended to answers despite the prompt, is removed from the answer. **None.**
- Pass 8: a second question in a conversation was often answered "not enough
  information" although the documents held the answer. Follow-ups such as "Explain in
  more detail", "Give me more details", "List all the steps", "Elaborate on the second
  point" or "How about driving a private car?" were judged standalone and searched as
  typed; with no topic, nothing cleared `RERANK_MIN_SCORE`. Such follow-ups (words like
  more, details, explain, second, steps; openings like "and …", "what about …") are now
  rewritten from the conversation first, and the raw follow-up is searched next to the
  rewrite (fused with the same RRF `k=60`), so a rewrite that lost what was asked no
  longer loses its matches. The rewrite is cleaned (an echoed "Standalone question:"
  label, a preamble, quotes, a second line) and not used when it ran into
  `CONDENSE_MAX_TOKENS`, is far longer than a question, or answers instead of asking.
  The answering prompt shows the question as asked plus how it was read. Measured on
  `followup_eval.jsonl`: hit@3 0.5 → 1.0. **None.**
- Pass 8: an exchange answered "not enough information" (no citation) is left out of the
  history sent with the next question, by the server and by the UI: the rewrite folded
  the refusal into the next search ("What if they miss it?" became "… miss the key
  points?") and the model refused again. **None.**
- Pass 8: an answer that cites sources only to say they don't answer the question ("The
  provided documents do not contain enough information to determine how many sick days
  contractors get [1][2].") read as `answered`: no "not in your documents" badge, and it
  went back as history. Its `answer_status` is `insufficient_context` now, so it is
  flagged and left out of history like an uncited refusal. An answer that gives
  something after what is missing ("…, but days carry over [1]", or a later cited
  sentence) is still `answered`. **None.**
- Pass 8: a summary or comparison answer went back as history at up to 4000 characters
  (half the history budget); it is clipped to 1500. New chat on an empty conversation
  kept the document scope set on it ("Ask about these"), so the first question of the
  new chat was searched in those documents only; it starts unscoped now. **None.**
- Pass 8: a trace whose answer said the documents don't cover the question was recorded
  `ok`; it is `insufficient_context` now (and counted as uncovered by the query log).
  **None.**
- Pass 7: earlier answers went back to the model as history with their `[n]` markers,
  which numbered the previous turn's sources: the model could copy a stale number onto
  an unrelated source. They are stripped from history now.
- Pass 7: a German, Spanish, French, Portuguese or Italian follow-up ("Und wie lange
  dauert das?") was never rewritten into a standalone query (the check knew English words
  only), and a "not enough information" answer in those languages cost a citation retry
  and read as uncited.
- Pass 7: the citation retry could push the prompt past the context window (it adds the
  first answer and a reminder to a prompt already fitted): it drops the history, then
  clips the first answer, then skips the retry.
- Pass 7: a summary stream left as `done` arrived was not cached.
- Pass 7: with `RAW_DOCUMENT_DIR` unset, the index-mismatch message still advised
  "export, delete every document, import" — which restores nothing without originals.
  It names only what works, and a backup says what it lacks (`originals_missing`,
  `complete` in the manifest, `X-DocRAG-Originals-Missing`).
- Pass 7: the watched folder marked a refused or failed file as sent and never tried it
  again until it changed or the process restarted.
- Pass 7: a conditional URL fetch answered 304 was handled as a redirect.
- Pass 7: a comparison (or brief) too long for one call answered that the documents
  don't contain enough information: each part shows one document while the task names
  all of them, and the model replied "NOTHING RELEVANT" for every part. The notes prompt
  now says the other documents are read separately.
- Pass 7 UI: "Preparing backup… the download starts when it is ready" stayed up for
  seconds after the download had started, and a backup slower than 4 s lost the note
  while it was still being built. It now stays until the backup is ready and goes the
  moment the download starts, fails or is cancelled.
- Pass 7: the watched folder gives up at once on a file that can't be parsed (it is
  retried when it changes), instead of re-reading it `WATCH_MAX_RETRIES` times.
- Pass 7 UI: the document list was read at startup only — documents added by the watched
  folder, the CLI or another tab appeared after a reload. It is re-read when the tab
  comes back into view (at most every 30 s) and when the connection returns.
- A question sent (Enter) while the page was still starting up was dropped without a
  word, left in the box; it is now sent as soon as DocRAG is ready, with a "Sending as
  soon as DocRAG is ready…" note meanwhile (not when sending waits for another
  conversation's answer). The watched folder's "lists no files at all" / "could not be
  read" warnings are logged once when deletions start being held back, not every
  interval.
- A one- or two-word search (`POST /search`, the Search panel, `docrag search`, MCP
  `search_passages`) often found nothing although documents held the words: the
  cross-encoder scores a bare keyword low even against a passage containing it
  ("laptop": 0.11 for the IT equipment policy, which it still ranks first), under the
  0.15 `RERANK_MIN_SCORE` an answer's sources must clear. When nothing clears it, a
  search now returns the closest passages with `weak_matches: true`, and the panel, the
  CLI and the MCP tool say they are only the closest. Answers are unchanged: they never
  use passages under the bar. **Re-index: none.**
- The stronger multilingual profile (`intfloat/multilingual-e5-large`) failed to load
  from a fresh download ("External data path escapes model directory"): its weights are
  a separate `model.onnx_data` file, huggingface_hub 1.x links each file into a shared,
  hash-sharded blob store, and ONNX Runtime 1.27 refuses external data outside the
  directory the model resolves into. Model files are now hard-linked into the model's
  own directory after download (same files, no extra disk) — dense, sparse and reranker
  models alike. Measured on `eval/datasets/multilingual_eval.jsonl` the default, light
  and stronger profiles all ingest and retrieve (chunk hit@1 0.83, MRR 0.92, recall@3
  1.0 each; a small set). **Re-index: none.**
- Corpus panel: the URL field's placeholder no longer runs out of room, and the workspace
  label sits on its own line so Delete doesn't wrap alone. A card's actions move under
  its file name when they don't fit beside it (with ∑ added, names broke mid-word). On a
  phone, the composer's provider menu spans the control row instead of running off the
  right edge. `docrag status` names the model of the provider in use (it always showed
  Ollama's).
- Review of the roadmap features, all with regression tests:
  - **Watched folder (security):** only regular files are read — a symbolic link (to
    `/proc/self/environ`, `/dev/zero`), FIFO or device is skipped, and the read is bounded
    and refuses a file swapped for a link after the listing. `WATCH_DELETE_MISSING`
    deletes nothing in a pass that couldn't read the whole folder (an unreadable
    subfolder, a dropped mount) or that lists nothing at all. A file is read once it has
    been unchanged for one interval (not half-copied), documents are stamped with the
    file's mtime and re-indexed whenever it differs (a `cp -p` replacement was missed),
    and a name differing only by case from a stored one is refused as uploads are. Watched
    documents indexed before this are re-indexed once.
  - **URL ingest:** checks the indexing queue before connecting and the declared size
    before the body (503 + Retry-After), at most 4 fetches at once (429), one deadline for
    the whole fetch, bad or non-ASCII URLs are a 400 not a 500 (hosts IDNA-encoded), IPv4
    is tried first with fallback to the next address, NAT64/6to4/IPv4-mapped addresses are
    checked by the IPv4 inside, and logged URLs drop their query string. The deadline
    now covers the DNS lookup too, and is exact: when it passes, the connection is shut
    down under whatever read was waiting (a single slow read could run past it by up to
    the whole timeout again). A name
    the remote server picked (its `Content-Disposition`, or the path of a URL it
    redirected to) that differs from the URL's own and is already indexed is a 409
    instead of replacing that document; giving a `filename` replaces it on purpose, and
    re-adding the same URL still replaces its own document.
  - **Workspaces:** traces and ingest jobs belong to the workspace they ran in (404 from
    another); deleting a workspace with work in flight is a 409 (the check and the delete
    are now one step: an upload or delete into the workspace meanwhile is a 409, and an
    import defers those documents, where they could slip in between), a deleted
    workspace is never recreated by a request or job that found it just before the
    delete (404 "No workspace named …"; only creating it makes it), the watched folder's
    `WATCH_WORKSPACE` can't be deleted while it is configured (409), leftover temp files no
    longer block it, and a re-created workspace stores originals again; `/health/ready`
    ignores `X-Workspace` (it could reveal workspace names without a key); a collection
    name containing `__ws_` is refused at startup; `FEEDBACK_MAX_ROWS` applies per
    workspace. The UI clears the previous workspace's cards, selection and search on a
    switch, sends each upload, delete, tag change, re-index and URL ingest to the
    workspace it started in, refreshes the workspace list after Settings or a key change,
    and falls back to the default workspace when the current one was deleted elsewhere.
    Arrowing through the closed workspace menu (Windows, Linux) switches once, when the
    keys stop, on Enter or when focus leaves, not at every workspace passed.
  - **Answers:** a streamed answer shows as finished at `done`, with follow-ups arriving
    afterwards (Regenerate, feedback and the next question no longer wait for them), and
    is cached at `done`; Anthropic temperatures above 1 are a 400 before any work;
    equivalent `SPARSE_LANGUAGE` values ("", "English") are no longer refused.
  - **Summaries:** refused with the same 409 as questions when the index was built for
    another embedding setup (they read stored text, but a mismatched index is rebuilt
    before it answers anything); notes mentioning "nothing relevant" in passing are kept, a cut passage
    leaves room for its header, comparing a document with no readable text is a 400
    naming it, and a short document's unused parts go to the other one.
  - **Feedback** records its `kind` (`question`, `follow_up`, `summary`); `from-feedback`
    labels only questions, reads the store read-only, and defaults to the default
    workspace (`--all-workspaces` for all).
  - **CLI:** files with the same name in different folders are uploaded once and the
    rest reported, an error after the answer finished no longer discards it, `export`
    never truncates an existing backup, `import` exits 1 when anything failed, local
    errors are `error:` lines (no tracebacks), global flags work after the subcommand,
    output can't crash a cp1252 console, 429 is retried, `add-url` no longer treats the
    page as the server address, and MCP `read_document` output is capped. CI's wheel
    smoke test imports the installed wheel, not the source checkout. `ingest` keeps up to
    8 files indexing at once (the server indexes them side by side) instead of one after
    another; `ingest`, `add-url` and `import` stop waiting after `--timeout`
    (default 3600 s, 0 = no limit) and report what is still indexing; `ingest` and
    `add-url` honour `--json`. A cancelled MCP `ask` or `summarize` closes its stream
    (within one keepalive, 15 s), so the answer stops on the server and frees its
    question slot. The dependency audit (CI, `make check`) covers the `mcp` extra.
- A client that left a streamed answer kept the pipeline running to the end of the
  answer (Starlette never closes a plain iterator): the question slot and the LLM stayed
  busy until garbage collection. The same for `/original` downloads, whose file stayed
  open. Both now stop as soon as the client leaves.
- A per-request provider that isn't configured (`openai` with no key) is refused with a
  400 before any retrieval, instead of failing after the rerank — on the stream, after
  the sources had been sent.
- Backup restores no longer fail with a 500 halfway through on a damaged, encrypted or
  unsupported zip member: that member is listed in `rejected` and the rest goes on.
- A huge `citation_source_number` on `/feedback`, or a 400-digit `start`/`end` on
  `/documents/{f}/content`, was a 500 (now a 422).
- Neighbour expansion could miss a neighbouring chunk next to leftover copies from an
  interrupted re-index.
- The UI kept a remembered Ollama selected while Ollama was down (every question
  failed) instead of switching to a provider that could answer; the stored preference
  is kept for when it is back.
- A failed first document listing (a 500, a timeout) was shown as an empty corpus,
  disabling the question box under "Upload a document to start"; it is retried now.
- Settings opened before the server's config loaded blocked every shortcut and popped
  up by itself later; clearing a conversation didn't reach other tabs (their next save
  brought it back); bulk actions could include documents hidden by the filter, a bulk
  delete dropped focus, and a bulk re-index refreshed the listing once per document;
  a re-index or restore blocked uploads; toasts shown while the API was unreachable
  were lost; a large backup restore timed out after two minutes, and a backup download
  can now be cancelled (the same palette command); the viewer's "passage changed" note
  stayed up for a later citation that was found; drafts could be pruned before the
  history had loaded; switching between conversations of the same length kept the
  scroll position; an inspector opened on a wide window became a focus-trapping drawer
  when the window narrowed.
- The UI notices when the server goes away after boot (it said "api ok" for the rest of
  the session): `/health` is checked every 30 s while the page is visible, and the
  browser's offline event is believed at once. Renames, pins, deletes and switches made
  in other conversations while an answer streams are saved straight away. The theme
  follows the OS live until one is picked, and a pick in one tab applies to the others.
- `QDRANT_GRPC_PORT` is used by the API's Qdrant client (it always dialled 6334). A
  default LLM provider that isn't configured is warned about at startup. The release
  gate fails within minutes for a tag on a commit CI never ran for, instead of after an
  hour, and `## 0.2.0` no longer matches a `## 0.2.0-rc.1` CHANGELOG heading.
- The answer stream is read by the SSE rules: a proxy that rewrites line endings, splits
  an event's data over several lines or drops the space after `data:` no longer makes
  frames vanish, and a last frame with no blank line after it is kept.
- A pasted question cut at the length limit says so; ⌘K's arrow keys skip commands that
  can't run; a message from another day shows its date (exports always do).
- The PDF "Original" view broke after switching to Passages and back (its blob URL was
  freed on the switch), and stayed on "Loading" when switched away mid-download. The
  download is now cancelled when the viewer closes.
- With the markdown renderer unavailable, answers showed `[1](#docrag-cite-1)`.
- A citation marker with an absurdly long number (`[999…9]`) turned a finished answer
  into a server error.
- The CSV parser could pick a letter as the delimiter of a one-column file of prose.
- Re-indexing one document read its original into memory before checking the indexing
  queue had room.
- Restoring feedback could fail the whole import on a `NaN` timestamp and held the file
  twice in memory; rows the API couldn't have stored are now skipped.
- Retried uploads bypassed the two-at-a-time send limit; finished upload cards piled up
  for the session; a hovered citation's preview stayed up after switching conversation
  from the keyboard.
- The eval harness stopped at the first non-document file (`.DS_Store`) in a corpus
  directory.
- "Show all" (and Load earlier) in the source viewer threw the reader far from the
  passage they were reading; it now stays in place.

### Security
- Pass 15: with `API_KEY` set, `/health/ready` (which needs no key) no longer shows a
  backup's workspace, file name or error text. **None.**
- Pass 14: pypdf 6.21.4 (at least 6.21.4, was 6.21.2), for CVE-2026-119203 to
  CVE-2026-119209: crafted PDFs could loop forever or use large amounts of memory
  (a missing trailer, cloned dictionaries, shared page resources, cross-reference
  streams, page labels, a wrong page count in an encrypted file). Uploads are untrusted
  input, so these applied. PDF text extraction is unchanged on the golden documents.
  **None.**
- Pass 13: LiteLLM 1.103.10 (at least 1.103, was 1.89.7), for GHSA-g5ff-637f-6q2m and
  CVE-2026-114612. Both are in LiteLLM's proxy server, which DocRAG doesn't run (it calls
  the SDK), but the audit gates on them. 1.103.10 is the newest release that still
  accepts filelock 4: from 1.104 LiteLLM caps filelock<4, and filelock 3.x carries the
  advisories fixed only in 4.2.1. It brings boto3/botocore in as required dependencies.
  Checked live against Ollama: plain and streamed answers, finish reason, usage, the
  unreachable-host message; and reasoning-model detection and prices from the bundled
  table. **None.**
- Pass 10: filelock 4.2.4 (was 3.29.4), for three advisories fixed in 4.2.1. It comes in
  through huggingface-hub (model downloads and the tokenizer) and datasets (the eval
  extra); nothing caps it, and DocRAG doesn't use it directly. Checked: a fresh model
  download into an empty cache, and the embedding model, reranker and tokenizer loading.
- Pass 9: Pillow 13.0.0, for the two dozen advisories against 12.3.0 fixed only in 13.
  fastembed (every release, 0.9.0 included) caps pillow<13, so the lock overrides it
  (`[tool.uv] override-dependencies`): fastembed uses Pillow for its image models only,
  and DocRAG loads text models. The PDF, PPTX and OCR parsers run on Pillow 13. The
  audit's ignore list (and its test) is gone, having no entries left. **None.**
- Pass 8: pypdf 6.21.2 (at least 6.20.1), for CVE-2026-113792 to CVE-2026-113795 in
  6.19.0. PDF text extraction is unchanged on the golden documents. **None.**
- Pass 7: aiohttp 3.14.5 (through LiteLLM) and certifi 2026.10.19, for advisories
  published since the last bump. Eight Pillow 12.3.0 advisories are fixed only in Pillow
  13, which no fastembed release accepts yet: the dependency audit skips them, listed
  with that reason in `.github/ci/pip-audit-ignore.txt`, and a test fails once the
  lockfile moves past Pillow 12 so the skips are removed then.
- Pass 7: the query log keeps what users typed — off by default, read only with the full
  key, capped, and never in a backup; kept versions are earlier originals on disk, removed
  with the document. SECURITY.md says both.
- Pass 7: SECURITY.md covers URL ingest, the watched folder, workspaces (not access
  control), the MCP server's key and every hosted provider's data flow.
- Behind `uvicorn --root-path`, the request guard compared the prefixed path and let
  every guarded route through unchecked (no early 401, no body cap, no rate limit, open
  API docs). It now matches the path the routes see.
- Section labels and file names get the same `[n] filename=` rewriting as source text
  in the prompt (a heading could still start a fake source on the real header's line).
- HTML text hidden from readers (`hidden`, `aria-hidden="true"`, inline
  `display:none`/`visibility:hidden`) is no longer indexed — it was a channel for
  instructions aimed at the model that nobody reviewing the page would see. Applies to
  HTML, EPUB and HTML email.
- `GET /export` runs one at a time (a second is a 409) and counts against
  `RATE_LIMIT_PER_MINUTE`: each export reads every stored original.
- Narrowed: `citation_source_number` at most 1000, `/content` `start`/`end` at most
  1 000 000.
- Qdrant's anonymous telemetry is turned off in the Compose file.
- OCR renders each page within a pixel budget (`OCR_MAX_PAGE_PIXELS`, 40 MP): a tiny PDF
  declaring a page hundreds of inches wide asked for gigabytes. Large pages are rendered
  at a lower resolution, and a page too large even at 72 dpi is skipped.
- The XML DTD check for XLSX, PPTX and EPUB also catches UTF-16 and UTF-32 encoded
  members.
- The UI is served with a Content-Security-Policy (scripts, styles, fonts and requests
  from its own origin only; frames only for the viewer's PDF; no other site may frame
  it) and `X-Frame-Options: DENY`; every response carries `X-Content-Type-Options:
  nosniff` and `Referrer-Policy: no-referrer`. A frontend served from another origin is
  not covered by this policy. Checked in Chromium and WebKit (`frame-ancestors 'self'`:
  with `'none'` WebKit refused the viewer's own PDF frame).
- Runtime base image bumped (`python:3.12-slim-bookworm`, same Python 3.12.15): its
  `perl-base` had three fixable CRITICAL CVEs (CVE-2026-13221, CVE-2026-42496,
  CVE-2026-8376), caught by the new CI image scan.
- Request lists are capped per item, not only in count: `trace_id` 64 characters, file
  names 1024, tags 128 (on `/questions*`, `/search` and `/feedback`). Longer values are a
  422 where they used to be accepted.
- A document's text can no longer open a fake `[n] filename=…` source in the prompt:
  header-like text anywhere in a source is rewritten as `(ref) filename=…` in the prompt
  only (with gpt-5-mini, a planted `[2] filename=payroll.xlsx` line was cited as source
  2; rewritten, it is cited as part of the document it is in), and section labels are
  kept to one line. One sentence was added to the system prompt saying where a source
  starts.

### Accessibility
- Pass 15: a citation card's label includes its match score and "changed since" /
  "deleted"; "Not relevant" and ∑ keep focus (`aria-disabled`), and the summary dialog
  hands focus back to its card. **None.**
- Pass 10: Regenerate, Retry, Ask again, the rating buttons and follow-up suggestions
  stay focusable while they can't act (`aria-disabled`): pressing one used to drop
  keyboard focus to the page for the whole answer. Copying an answer is announced on
  the thread's status line ("Answer copied."). An open document viewer is no longer
  re-rendered on every streamed frame (~17 ms a frame with 2000 passages).
- Pass 7: "Load earlier/later" in the viewer moves focus to the first passage it loaded
  once the button goes; the composer's scope menu closes when focus leaves it; on touch
  screens Enter adds a line (send with the button) and the keyboard hint is hidden; the
  viewer fills the screen on phones, and dialogs fit between mobile browser bars
  (`dvh`, with a `vh` fallback).
- The citation preview closes with Escape, and the inline `[n]` markers behave like the
  citation cards (no reopening when focus returns from the viewer, no stuck preview on
  touch). Answer headings start at `<h3>`, below the page's own; wide tables scroll
  inside the answer; long words wrap. The feedback filters' emoji are no longer read
  aloud; held-down shortcuts don't repeat. The citation being previewed points screen
  readers at the preview (`aria-describedby`, `role="tooltip"`). Light theme `--accent`
  is darker (it was 4.2:1 on `--sunk`); the contrast test now checks every text colour.
- Focus returns to the control that opened an inline editor (rename, edit question,
  tags) and to the next card after a delete; the viewer's focus trap includes the PDF
  frame and skips hidden controls; "Skip to question" link; pinned conversations are
  announced as pinned; focus outlines show in Windows high-contrast mode; failures and
  confirmations are announced from separate live regions; passage search announces how
  many it found.

### Development
- Pass 15: the Qdrant server tests give their client a 30 s timeout: under load
  (average ~15) gRPC calls hit the default deadline and passed on a re-run.
- Pass 15, measured and not done: moving the chat region out of `App`. In the
  production build a 400-delta answer streamed over ~5 s costs ~0.5 s of scripting
  (flat from the 1st to the 10th turn of a thread, no long tasks); React's share is
  ~110 ms (~0.37 ms a frame, the streaming message included), App's own code ~60 ms.
  The largest parts are the markdown renderer (~165 ms) and `scrollHeight` reads for
  pinning the view to the bottom (~120 ms). Scrolling only from the ResizeObserver (no
  read in the layout effect) was tried: the read went, the layout it forced moved to
  the next step, total time unchanged, so it was left as it was. The 50 ms flush above
  is what cut the cost.
- Pass 15: code moved, behaviour unchanged (an identical before/after capture of answer
  and summary streams, traces and cache state; the OpenAPI document unchanged by it):
  one enqueue for every fetch of a known URL (`document_ops.enqueue_refreshed`), one
  `WorkspaceTarget` for the background workers, `api/backoff.py`, `pipeline.cached_run`
  for answers and summaries, `summarize._run` in three steps over a `SummaryRun`,
  `sqlite_store.CappedRowLog` under the query log and trace archive, one SSE response
  helper; on the frontend `QuestionTurn`/`AnswerFlags`/`AnswerSources`,
  `ScopePopover`, `hooks/streamHandlers.ts` and `hooks/chat/{model,sanitize,persist,
  merge}.ts` behind `chatPersistence`. Measured and left: moving the chat region out of
  App (≈2.3 ms of App per streamed frame in a jsdom dev build).
- Pass 14: code moved, behaviour unchanged (checked with a before/after capture of 30
  answer and summary scenarios, and an unchanged OpenAPI document):
  `api/routes/documents.py` is split into `documents_read`, `documents_write`,
  `documents_jobs` and `backup` routers (`documents_common` holds their helpers);
  `api/ingest_jobs.py` keeps the job runtime (`IngestRequest` replaces a dozen repeated
  parameters), with `api/document_ops.py` (re-index, refresh, delete, retry rules) and
  `api/document_names.py` (stored names, near-duplicates, names in flight);
  `api/background.py` (`BackgroundLoop`, `OwnedJobs`) is the loop the watcher, the
  stale re-indexer, the URL refresher and the scheduled backup share; the streamed
  answer is three steps around one `AnswerRun`; `CachedAnswer.from_grounded` /
  `from_done` / `as_grounded` are the one way answers are cached and served; the
  frontend's `App.tsx` hands scope, asking, exports, the inspector target, the citation
  preview, the theme and the rail lists to hooks of their own. Tests check that every
  `CachedAnswer` field survives each way it is cached and that every `AnswerOverrides`
  field changes the cache key. `prompting.condense_question` is gone
  (`condense_question_detailed(...).text`).
- Pass 7: `tests/test_frontend_contract.py` checks that every field the frontend's API
  types read exists in the OpenAPI schema. CI loads the embedding and reranker models
  inside the hardened compose container (read-only filesystem, dropped capabilities)
  and embeds and reranks one query; the release starts the arm64 image (imports the
  app) before pushing it, and builds the `docrag-cli` wheel and sdist, attaching them
  to the release and publishing to PyPI only when the `PUBLISH_CLI` repository variable
  is `true` (trusted publishing, which needs setting up on PyPI first).
- Pass 7: the eval baselines record `rrf_k`, the retrieval limits, the query-expansion
  count, the reranker batch size, `sparse_language` and `dense_passage_prefix`, so a
  change to any of them is a refused comparison rather than a silent pass (both
  baselines re-measured: identical aggregates). `make check` imports ragas, as CI does. Tests for the
  restore guards and URL-fetch edge cases; two wall-clock assertions made robust.
- `make check` runs what CI runs, coverage floor, dataset validation and dependency
  audits included. CI can be started by hand; lint and typecheck run once (on 3.12);
  dependency review skips with a notice while the repository's Dependency graph is
  off; the OCR image is also booted (its engine imported) and scanned; e2e fails on a
  test that only passed on retry.
- An enabled store (`RAW_DOCUMENT_DIR`, sqlite jobs, feedback) that can't write its
  directory stops startup with the setting named, instead of a 500 on first use.
  `FORWARDED_ALLOW_IPS` is documented in `.env.example`.
- `tests/golden/openapi.json` pins the API schema; its test names any breaking change
  before the diff (`make openapi` regenerates it).
- `httpx`, `numpy` and `grpcio`, imported by `api/` directly, are declared.
- Frontend tests are type-checked in CI (`npm run typecheck:tests`); backend coverage
  must stay at or above 92%.
- The eval fingerprint also records `rrf_k`, the retrieval limits, the query expansion
  count, the reranker batch size and the machine (the machine is never a refusal).
- Releases run only for a tag on a commit that is on `main` and passed CI, and both the
  amd64 and arm64 images must pass the fixable-CRITICAL scan before anything is pushed
  (only amd64 was scanned). CI scans its image with the same gate, reviews the
  dependencies a pull request adds, and runs weekly on `main` so new advisories against
  the pinned versions are noticed without a push.

## 0.1.0 — 2026-10-10

The first release. It collects everything below: four review passes and the work before
them. If you are upgrading from a development build:

- **Re-index: Recommended.** `CHUNKER_VERSION` is now 4 (section labels are capped,
  Markdown code fences no longer split sections, CSV sections name spreadsheet rows, and
  a long filename can no longer shrink the chunks). Every existing document is listed
  as stale once; with `RAW_DOCUMENT_DIR` set, the corpus panel's "Re-index all" applies it.
  Documents now also record which chunk settings made them, so changing
  `CHUNK_SIZE_TOKENS`, the overlap or the dense model lists them as stale too.
- **Changed the embedding model or `EMBEDDING_MODEL_TAG`?** Listing, exporting, tagging
  and deleting documents keep working, and `/health/ready` reports `index_compatible:
  false`. Questions and uploads are refused until the index matches again: download a
  backup (`GET /export`), delete every document, then `POST /import` it (an emptied
  collection is rebuilt for the new model), or delete everything and upload again.
- **Docker Compose now publishes the API on `127.0.0.1` only.** Set `API_BIND=0.0.0.0` in
  `.env` to reach it from other devices, and set `API_KEY` when you do.

### Changed in the fourth review pass
- Docker Compose publishes the API on `127.0.0.1` only. Set `API_BIND=0.0.0.0` in `.env`
  to open it to other devices, and set `API_KEY` when you do.
- An upload into an index built for another embedding setup is refused up front (409)
  instead of being accepted and failing in the background.
- A collection whose recorded dense model differs from `DENSE_EMBEDDING_MODEL` is treated
  as mismatched even when `EMBEDDING_MODEL_TAG` was left unchanged.
- With `API_KEY` set, `/docs`, `/redoc` and `/openapi.json` need the key too.
- `LLM_PROVIDER` must be `ollama`, `openai` or `openai_compatible`, and
  `CHUNK_OVERLAP_TOKENS` must be below `CHUNK_SIZE_TOKENS`; both are checked at startup.
- The UI fonts are bundled, so the app makes no third-party requests.

### Fixes from the fourth review pass
- Rebuilding an empty mismatched collection re-checks under the lock, so a collection
  that gained points meanwhile is never deleted.
- A misspelled embedding or reranker model gives a named error; at warmup it is logged
  and the app still boots.
- An ingest job that crashed outside its own error handling is marked failed instead
  of staying in progress.
- `POST /import` rejects one document with a bad tag instead of stopping partway.
- The raw-store startup sweep only removes its own temporary files.
- Traces label a chunk cut by `max_context_chunks` as `context_limit`.
- LiteLLM no longer fetches its model price list from GitHub at import (Docker, tests).
- UI:
  - An answer keeps streaming into the conversation it was asked in, even when another
    tab renames or deletes it; a delete from another tab applies once the answer ends.
  - Adjacent citations (`[1][2]`) are clickable.
  - A corrupt timestamp in imported history can't crash the page.
  - The Settings sliders can't build a request the server rejects.
  - History sent with a question leaves out unanswered and repeated questions.
  - Deleted tags drop out of conversation scopes, and the scope picker stops at the
    server's limits.
  - An answer streaming in a hidden tab is saved, and a closed IndexedDB connection
    is reopened.
  - Enter in the command palette always runs the highlighted row.
  - Failure toasts stay for 10 s, and focus, labels and contrast are fixed in a few
    places.
- Eval: a passage-only dataset row searches every file. The RAGAS runner fails when any
  metric scored nothing, and writes NaN as `null`.

### Fixes
- Deleting a document no longer removes a newer upload of it that won the race for the
  document's lock (409 instead); a failure removing the stored original after the
  points are gone is logged, not a 500.
- Embedding a document no longer holds the document's lock: tag changes and deletes of
  it are not blocked for minutes behind a large re-index, and a cancel now works
  throughout embedding, not just before its first batch.
- A Markdown heading of any length no longer multiplies a document's chunks (a
  2000-character heading made 4351 chunks); `# comments` inside fenced code blocks are
  not headings; a window overlap larger than the budget no longer advances one sentence
  at a time; CSV sections are labelled with spreadsheet row numbers.
- `/documents` listing: concurrent requests share one scan of the collection, and a
  scan slower than the 30 s TTL still caches.
- A wrong `QDRANT_DENSE_VECTOR_SIZE` is named at boot and at the first upload, not
  reported as "retry the upload"; Qdrant's own error statuses (a rejected key, a 5xx)
  are 503s with a fixed message, and one failed hybrid query no longer switches
  server-side hybrid search off for the process.
- A client that leaves mid-answer now closes the HTTP stream to the model server, so
  Ollama stops generating for nobody.
- The tokenizer is retried after a failed fetch (it stayed on the word heuristic for the
  life of the process); documents record which counter sized them.
- With stored originals, `Report.pdf` and `report.pdf` (or two Unicode forms of one
  name) can no longer share one original: the second upload is a 409.
- Question tags match stored tags regardless of case; request ids reach the worker
  threads of query expansion and embedding; restored feedback keeps its original
  order; a busy `/search` is not counted as a question; two `X-API-Key` headers are a
  400; leftover `.upload-*` temp files are swept; a reranker that can't load names
  `RERANKER_MODEL` instead of the library's error text.
- Frontend: a clicked trace shows that trace (not the latest answer's); Cancel aborts an
  upload still being sent and large uploads get a time budget that grows with their
  size; a drop on the corpus panel during an upload is kept; other tabs' renames,
  deletes and long histories no longer revert, resurrect or truncate each other; a bad
  imported conversation can't crash the app on every load (and there is a recovery
  page if anything does); light-theme text meets 4.5:1 contrast; ⌘ shortcuts no longer
  take Ctrl+K from text fields on a Mac; IME Enter no longer submits; sizes show as
  KB/MB/GB; a rating that failed to send can be sent again; downloads time out
  instead of leaving "Download a backup" disabled; many smaller accessibility and layout
  fixes.
- The Docker image reported version 0.0.0; it now reports the release's.

### Features
- Passage search in the UI (rail panel and palette): the passages a question would be
  answered from, with scores, scoped like questions and working with no LLM reachable.
- Stale documents are detected from the chunk settings they were made with, not only
  the chunker version.

### Operations
- Release: a fixable CRITICAL vulnerability stops the release before anything is
  pushed; images are published for linux/amd64 and linux/arm64; the CHANGELOG must have
  this version's section. Compose can run a released image (`DOCRAG_VERSION`,
  `DOCRAG_PULL_POLICY=always`).
- CI: pushes to main no longer cancel each other; actions are pinned by commit; the
  image is booted through compose with its hardening and a real Qdrant, and must report
  the pyproject version; the OCR image build runs on main; the model cache is keyed on
  what is downloaded; the eval baseline refuses a run made with different ranking
  settings and its results are uploaded.
- Compose waits 60 s for running ingests when stopping.
- Dependabot version-update config removed; dependencies are bumped by hand.

## History before 0.1.0

What the development builds each added, newest first.

## Second review pass (`feat/review-pass-2`)

Re-index: **None**. No chunker or embedding change. New settings default to today's
behaviour except the PDF caps (`MAX_PDF_PAGES=2000`, `MAX_OCR_PAGES=100`).

### Fixes
- A client that disconnects mid-question no longer frees its question slot while the
  retrieval and rerank it started keep running; an abandoned stream stops before the
  rerank or the LLM call.
- An upload queued before a `DELETE` of the same document no longer indexes it back.
- A delete whose stored original can't be removed still invalidates cached answers.
- A filename over 255 bytes is refused at upload; one already indexed no longer makes
  `GET /documents` fail with `RAW_DOCUMENT_DIR` set (Python 3.12).
- Citations written `[1, 2]` or `[1-3]` count as citations (no needless retry call).
- PDFs over `MAX_PDF_PAGES` are refused; OCR stops after `MAX_OCR_PAGES` scanned pages.
- `/content` without paging returns at most 2000 chunks (`total_chunks` stays exact).
- `/export` skips an original deleted while it runs instead of failing.
- Model and Qdrant errors no longer put internal exception text in responses, job
  errors or traces.
- UTF-16/UTF-32 text files (with a BOM) are decoded correctly.
- Frontend: a partly streamed answer whose connection fails is marked incomplete and
  kept out of history; dropping a file outside the corpus panel no longer navigates
  away; no duplicate empty "New chat" after a reload; iOS layout uses `100dvh`; the
  composer no longer pops the keyboard after each answer on touch screens; the
  conversation delete confirm's Cancel button is visible in the light theme.

### Features
- `POST /search`: ranked passages without an answer (works with the LLM down).
- `DELETE /documents/jobs/{id}`: cancel an ingest job before it writes anything; the
  corpus panel's indexing cards have a Cancel button (also stops an upload still waiting
  for room in the queue).
- `POST /import`: restore a `/export` backup (originals, tags, upload times, feedback).
- `GET /access`: which key the caller holds; the UI hides what the read-only key
  can't do.
- `ALLOWED_REQUEST_PROVIDERS`: restrict per-question provider switching.
- `X-Request-ID` on every response, in every log line and in traces; `LOG_FORMAT=json`.
- UI: clickable `[n]` citations, download the original document, restore from the
  palette, a Feedback panel, a tab-title badge (and optional notification) when an
  answer finishes in the background, the answering model recorded per answer, the
  chosen provider remembered.

### Performance
- While streaming, only the markdown block still growing is re-parsed per token.
- The corpus panel and conversation list no longer re-render on every token.
- History writes to IndexedDB are coalesced; uploads go two at a time.
- The markdown renderer is loaded after the first paint, not with the app: the first
  load fetches 280 KB of JavaScript instead of 435 KB (88 KB gzipped instead of 135 KB).
- The chat header no longer re-renders on every token.
- Screen readers hear answer progress from one status line for the thread instead of
  one region per message (and "Answer ready." only for an answer they watched arrive).

### Operations
- Docker: the runtime stage is plain `python:3.12-slim` (no uv); base images pinned
  by digest; compose rotates container logs (10 MB x 3).
- Release workflow: GHCR image with provenance and SBOM, cosign signature, Trivy scan,
  GitHub release from this file, on a `v*` tag.
- CI runs the handbook retrieval eval against its baseline; tests time out after 120 s
  and report coverage.

### Code layout
- `api/main.py` split into `api/routes/*`, `api/ingest_jobs.py`, `api/sse.py` and
  `api/error_handlers.py`; `api/generation.py` into `api/llm.py`, `api/prompting.py`
  and `api/citations.py`; format parsers into `api/parsers/*`. No API change.
- Removed `retrieve_candidates`, `rerank_candidates` and `filename_chunk_counts`, used
  only by tests (which now exercise the production paths); test settings are built by
  `tests/factories.py`.
- Frontend: `useCommands` (palette list and shortcuts), `ConfirmInline` (the three
  inline delete/clear confirms), one metadata record per document in `useCorpus`.

### Evaluation
- `relevant_passages` labels (resolved to chunk ids at run time) and nDCG@k.
- The handbook corpus gained three distractor documents and is scored with small
  chunks, so it is no longer saturated (reranked chunk hit@1 0.95, fused 0.74).

## Full review pass (after PR #12)
Re-index: **None**. The BM25 IDF modifier is enabled on an existing collection in place
the first time the API touches it — no re-embedding. Tags start empty.

#### Retrieval
- BM25 is scored with Qdrant's IDF modifier, so rare terms outweigh common ones (it was
  term frequency only). Existing collections are migrated automatically.
- The reranker scores `filename › section` + text, the same string that is embedded.
- With `OLLAMA_NUM_CTX` or `LLM_CONTEXT_WINDOW` set, the prompt is fitted to the model's
  window (lowest-ranked sources first, then the oldest history); traces mark what was dropped.

#### Features
- Answer cache for repeat questions (`ANSWER_CACHE_SIZE`, `ANSWER_CACHE_TTL_SECONDS`).
- Document tags: `PATCH /documents/{filename}/tags`, `tags` on `/questions*`, tag chips in
  the corpus panel and the scope popover.
- `LLM_PROVIDER=openai_compatible` for vLLM, llama.cpp, LM Studio and similar servers.
- Chat: edit a question into a forked conversation, JSON import, conversation search,
  per-conversation scope, copy with citation footnotes, `/` and Esc shortcuts, OS theme
  by default, stopped and cached answers labelled, trace status in the traces panel.

#### Fixes
- The app no longer crashes on first load over plain HTTP on a LAN address.
- Browser history: old answers' passage text is no longer saved (it filled the quota),
  conversations are pruned by last use, two tabs merge instead of overwriting, and a
  question in flight survives a reload.
- Bulk re-index and large drops no longer hand back job ids that already 404.
- A queued re-index, or a slower older upload, can no longer overwrite a newer upload.
- `DELETE`/`/content`/`/original` refuse names that were never stored as given.
- Password-protected PDFs are a 400; one broken PDF page no longer fails the document.
- CSV cells with line breaks, and HTML comments, are handled correctly.
- Streaming answers survive proxies (keepalives, no buffering); `/health` answers under load.

#### Security and operations
- Unauthorized or oversized requests are rejected before their body is read.
- Provider error messages no longer reach clients verbatim; URLs are shown without credentials.
- Qdrant is published on 127.0.0.1 only; `QDRANT_API_KEY` is supported.
- Feedback rows are capped (`FEEDBACK_MAX_ROWS`).
- Compose: restart policy, API memory cap, a real Qdrant readiness check, `UV_EXTRAS=ocr`.
- CI: `uv sync --locked`, the image is booted, server-only Qdrant tests, eval typechecked.

#### Also in this release
- Read-only API key (`API_READ_KEY`); `MAX_CONCURRENT_QUESTIONS` (429 past it); uploads
  retry by themselves when the indexing queue is full.
- `GET /export` backup zip; paged `/documents/{filename}/content` (`around`, `start`/`end`).
- Chat history in IndexedDB; the prompt fitter drops sources before history.
- CJK sentence splitting and cutting of over-long unspaced "words" (re-upload CJK or
  base64-heavy documents to benefit); PDF pages with no drawn lines skip the table finder.
- A Qdrant collection deleted under a running API is recreated instead of failing.
- `GET /documents` is served from a cache between corpus changes.
- The API container is read-only with no capabilities; CI covers Python 3.13 and
  `ruff format`; `drop_reason` is declared an extensible enum.

#### Evaluation
- The harness measures the retrieval path the API runs, per stage (`--arm`), against a
  committed fixture corpus and baseline; mismatched baselines are refused.
- RAGAS can judge with a local model (`--llm`, `--embeddings fastembed`); all-NaN runs fail.

## PR #12 — review follow-ups

Re-index: **Recommended** to use re-index at all: every chunk now records its
`chunker_version`, so documents indexed earlier show as stale.

- Re-index from stored originals (`POST /documents/{filename}/reindex`, bulk variant).
- Narrow-screen drawers, lazy-loaded dialogs, accessibility pass, upload retry/dismiss.
- LLM timeout messages, OCR failure handling, DOCX zip-bomb guard, shutdown handling.

## PR #10 / #11 — latency pass

Re-index: **Recommended** (`CHUNKER_VERSION` 3: token counts exclude special tokens).

- Ollama via `ollama_chat/` (keep-alive now works), int8 jina reranker by default,
  prompt and context trimming, rerank score cache, Playwright E2E in CI.
