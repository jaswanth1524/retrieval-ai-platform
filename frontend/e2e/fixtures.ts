import { test as base, expect, type Page, type Route } from '@playwright/test';

/** Frames for POST /questions/stream, in the server's SSE wire format. */
export function sse(...events: object[]): string {
  return events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join('');
}

export const TIMINGS = {
  embed_ms: 5,
  search_ms: 5,
  rerank_ms: 50,
  generate_ms: 400,
  total_ms: 460,
  condense_ms: 0,
  query_expansion_ms: 0,
  context_expansion_ms: 2,
  citation_retry_ms: 0,
};

/** A GET /traces row, as the trace browser lists it. */
export function traceSummary(traceId = 'trace-1', question = 'What is DocRAG?') {
  return {
    trace_id: traceId,
    created_at: Date.now() / 1000,
    question,
    mode: 'stream',
    status: 'ok',
    llm_provider: 'ollama',
    total_ms: 460,
    candidate_count: 12,
    kept_count: 6,
  };
}

export const GUIDE_SOURCE = {
  source_number: 1,
  filename: 'guide.md',
  page: 1,
  section: 'Retrieval',
  chunk_id: 'c1',
  text: 'DocRAG fuses dense and BM25 results with Reciprocal Rank Fusion.',
};

/** A complete, successful answer stream citing GUIDE_SOURCE. */
export function answerStream(
  answer = 'DocRAG uses hybrid retrieval [1].',
  /** More fields for the `done` frame (answer_status, weak_matches, …). */
  done: Record<string, unknown> = {},
): string {
  return sse(
    { type: 'stage', stage: 'searching' },
    { type: 'sources', sources: [GUIDE_SOURCE], trace_id: 'trace-1' },
    { type: 'delta', text: answer.slice(0, 10) },
    { type: 'delta', text: answer.slice(10) },
    { type: 'done', answer, sources: [GUIDE_SOURCE], timings: TIMINGS, trace_id: 'trace-1', ...done },
  );
}

const CONFIG = {
  qdrant_collection: 'docrag_documents',
  dense_embedding_model: 'BAAI/bge-small-en-v1.5',
  sparse_embedding_model: 'Qdrant/BM25',
  reranker_model: 'jinaai/jina-reranker-v2-base-multilingual',
  embedding_model_tag: 'fastembed:BAAI/bge-small-en-v1.5',
  llm_provider: 'ollama',
  llm_model: 'llama3.1:8b',
  llm_temperature: 0,
  openai_model: 'gpt-4o-mini',
  openai_available: false,
  ollama_available: true,
  rrf_k: 60,
  dense_retrieval_limit: 50,
  sparse_retrieval_limit: 50,
  fused_top_n: 50,
  rerank_top_k: 8,
  max_context_chunks: 6,
  rerank_min_score: 0.15,
  max_upload_bytes: 52_428_800,
  rerank_top_k_limit: 50,
  max_context_chunks_limit: 20,
  llm_temperature_max: 2,
  feedback_enabled: false,
  raw_documents_enabled: false,
  query_log_enabled: false,
  document_versions_enabled: false,
  extraction_enabled: false,
  registers_enabled: false,
  watch_enabled: false,
  workspaces_enabled: false,
  shares_enabled: false,
  chat_history_enabled: false,
  scheduled_questions_enabled: false,
};

type JobStep = { status: number; body?: object };

interface SavedChat {
  title: string;
  updatedAt: number;
  editedAt?: number;
  turns: { content: string }[];
}

/**
 * In-memory stand-in for the DocRAG API, installed with page.route before the app
 * loads. Tests adjust the public fields (or the handlers) to shape each scenario.
 */
export class MockApi {
  documents: string[] = ['guide.md'];
  /** Rows for GET /traces (the trace browser). */
  traces: object[] = [];
  /** Merged over the default /config body (e.g. raw_documents_enabled). */
  config: Partial<typeof CONFIG> = {};
  /** When set, every guarded route answers 401 unless X-API-Key matches. */
  apiKey: string | null = null;
  /** Indexed by an older chunker / have a stored original (GET /documents). */
  staleFilenames: string[] = [];
  reindexableFilenames: string[] = [];
  /** Each tagged document's tags (GET /documents, PATCH /documents/{f}/tags). */
  tags: Record<string, string[]> = {};
  /** Chunks for GET /documents/{f}/content; null serves the default two (incl. GUIDE_SOURCE). */
  contentChunks: object[] | null = null;
  /** GET /documents/{f}/original bodies, by filename (a markdown stand-in otherwise). */
  originals: Record<string, Buffer> = {};
  /** Every POST /questions/stream body the app sent, oldest first. */
  readonly questionBodies: Record<string, unknown>[] = [];
  /** Body for POST /questions/stream, or a function for held/custom streams. */
  stream: string | ((route: Route) => Promise<void>) = answerStream();
  /** Bodies of the next GETs of /questions/streams/{id} (an answer picked up again after
   *  its connection dropped); null: the connection fails. With none left: 404. */
  resumed: (string | null)[] = [];
  /** `after` of every such GET, and the ids of answers stopped (DELETE). */
  readonly resumedAfter: number[] = [];
  readonly stoppedStreams: string[] = [];
  /** Body for POST /questions/continue (the rest of a cut-off answer). */
  continueStream: string = answerStream();
  /** Every POST /questions/continue body the app sent. */
  readonly continueBodies: Record<string, unknown>[] = [];
  /** Response for POST /documents; default accepts the upload as job "job-1". */
  uploadResponse: JobStep | null = null;
  /** How many uploads to turn away first with 503 + Retry-After (a full indexing queue). */
  uploadsQueueFull = 0;
  /** Successive GET /documents/jobs/{id} responses; the last one repeats. */
  jobSteps: JobStep[] = [];
  /** What GET /access reports the browser's key unlocks. */
  access: 'full' | 'read' | 'open' = 'open';
  /** GET /feedback rows (newest first). */
  feedbackItems: object[] = [];
  /** Shares by id (POST /shares adds one; GET /shares/{id} reads it). */
  shares: Record<string, { title: string; conversation: object[] }> = {};
  /** Every POST /shares body the app sent. */
  readonly shareBodies: Record<string, unknown>[] = [];
  /** Passages POST /search returns, best first; null makes it answer 429 (all slots busy). */
  searchResults: object[] | null = [
    {
      rank: 1,
      filename: 'guide.md',
      page: 1,
      section: 'Retrieval',
      chunk_id: 'c1',
      chunk_ordinal: 1,
      text: 'DocRAG fuses dense and BM25 results with Reciprocal Rank Fusion.',
      retrieval_score: 0.03,
      rerank_score: 0.93,
    },
  ];
  /** POST /admin/rebuild calls, and what GET /admin/audit lists. */
  rebuilds = 0;
  readonly rebuildBodies: unknown[] = [];
  /** GET /admin/lost-indexes (the notice needs readiness.lost_indexes too). */
  lostIndexes: object[] = [];
  auditEntries: object[] = [];
  /** Bodies of every POST /search, for a spec to inspect. */
  readonly searches: object[] = [];
  /** Filenames a POST /import restores (each becomes a job). */
  importFilenames: string[] = [];
  /** Bodies of every POST /import, for a spec to inspect. */
  readonly imports: string[] = [];
  /** DELETE /documents/jobs/{id} answers 409 "already writing" instead of cancelling. */
  cancelTooLate = false;
  /** The server's version on GET /health; change it mid-test to simulate an update. */
  version = '0.1.0';
  /** GET /health/ready beyond "all up" (an index built for another embedding setup). */
  readiness: Record<string, unknown> = {};
  /** GET /documents/jobs: jobs indexing that the page didn't start. */
  activeJobs: ({ job_id: string } & Record<string, unknown>)[] = [];
  /** GET /documents/jobs?state=failed|recent: finished jobs the server keeps. */
  finishedJobs: object[] = [];
  /** Every POST /documents multipart body, as text (file and form fields). */
  readonly uploadBodies: string[] = [];
  /** Ids of failed jobs the page asked to retry (POST /documents/jobs/{id}/retry). */
  readonly retriedJobs: string[] = [];
  /** Files POST /documents/preview was sent (by name). */
  readonly previews: string[] = [];
  /** GET /documents source_urls and url_refresh (documents fetched by URL). */
  sourceUrls: Record<string, string> = {};
  urlRefresh: Record<string, object> = {};
  /** Every PATCH /documents/{f}/refresh-settings, as "filename=minutes". */
  readonly refreshSettings: string[] = [];
  /** The answer_status filters GET /traces was asked with, one list per request. */
  readonly traceQueries: string[][] = [];
  /** Ids of jobs started elsewhere that the page asked to cancel. */
  readonly cancelledOutsideJobs: string[] = [];
  /** GET /watch (needs config.watch_enabled); null answers 404. */
  watchStatus: object | null = null;
  /** Bodies of every POST /watch/scan; what a pass with them leaves is watchStatusAfter. */
  readonly watchScans: unknown[] = [];
  watchStatusAfter: object | null = null;
  /** GET /query-log rows (needs config.query_log_enabled). */
  unanswered: object[] = [];
  /** GET /documents/{f}/versions, by filename (needs config.document_versions_enabled). */
  versions: Record<string, object[]> = {};
  /** POST /extractions bodies, and the rows GET /extractions/{id} answers with. */
  readonly extractionBodies: object[] = [];
  extractionRows: object[] = [];
  /** The registers kept, their rows, and the query each reading of one was sent with. */
  registers: { id: string; name: string; [key: string]: unknown }[] = [];
  registerRows: object[] = [];
  registerBodies: object[] = [];
  readonly registerQueries: string[] = [];
  /** GET /documents/{f}/versions/{v}/text sections, by "filename@version" ("current" too). */
  versionTexts: Record<string, object[]> = {};
  /** Every POST /documents/{f}/versions/{v}/restore, as "filename@version". */
  readonly restoredVersions: string[] = [];
  /** GET /documents uploaded_ats (Unix seconds) and duplicate_groups. */
  uploadedAts: Record<string, number> = {};
  duplicateGroups: string[][] = [];
  /** GET /traces/score-report and GET /traces/{a}/diff/{b} answers. */
  scoreReport: object | null = null;
  traceDiff: object | null = null;
  /** The filename each GET /query-log?filename= was asked for. */
  readonly queryLogFilenames: string[] = [];
  /** POST /query-log/recheck's answer; how many times it was asked. */
  recheck: object = { checked: 0, covered_now: 0, items: [] };
  rechecks = 0;
  /** POST /questions/recheck's answer (a saved answer against the documents now). */
  answerRecheck: object = { sources: [], sentences: [], still_holds: true };
  readonly answerRecheckBodies: Record<string, unknown>[] = [];
  verifyResult: object = { sentences: [], more: false, empty_scope: false };
  readonly verifyBodies: Record<string, unknown>[] = [];
  batchQuestions: string[] = [];
  /** GET /backups (null answers 404: BACKUP_DIR unset); POST /backups/run count. */
  backups: object | null = null;
  backupRuns = 0;
  /** GET /admin/consistency, GET /answer-cache, and DELETE /answer-cache count. */
  consistency: object | null = null;
  answerCache: object = { enabled: true, entries: [], total_entries: 0, max_entries: 256, ttl_seconds: 3600, in_flight: 0 };
  cacheClears = 0;
  /** GET /documents/imports: zips and backups imported in the background. */
  backgroundImports: object[] = [];
  /** GET /documents/sitemap-imports, and every import cancelled by id. */
  sitemapImports: object[] = [];
  readonly sitemapCancels: string[] = [];
  /** POST /traces/what-if's answer, and every body it was asked with. */
  whatIf: object = { settings: {}, checked: 0, would_answer: 0, newly_answered: 0, newly_unanswered: 0, items: [] };
  readonly whatIfs: object[] = [];
  /** POST /admin/consistency/repair bodies; DELETE /backups/{name} names. */
  readonly repairs: object[] = [];
  readonly backupDeletes: string[] = [];
  /** POST /traces/{id}/rerun's answer, and the settings each was asked with. */
  rerun: object | null = null;
  readonly reruns: object[] = [];
  /** /chats: the server's copy of the chat history, one row per conversation. */
  readonly chats = new Map<string, { revision: number; deleted_at: number | null; conversation: SavedChat | null }>();
  chatsRevision = 0;
  /** GET/POST /schedules; asked "at once", as a due time a day away. */
  schedules: Record<string, unknown>[] = [];
  /** GET/PUT /workspaces/{name}/glossary. */
  glossary: { term: string; meaning: string }[] = [];
  /** GET/PUT /workspaces/{name}/settings: the stored settings, and every PUT body. */
  workspaceSettings: Record<string, unknown> = {};
  /** GET /workspaces: the named workspaces (with config.workspaces_enabled). */
  workspaceNames: string[] = [];
  readonly settingsPuts: object[] = [];
  /** In-flight ingest jobs by id: the file each one indexes, how often it was polled and
   *  whether it was cancelled. Every job walks `jobSteps` on its own, so a bulk re-index
   *  runs several at once. */
  private readonly jobs = new Map<string, { filename: string; polls: number; cancelled: boolean }>();
  /** URLs a test deliberately answered with a 4xx/5xx. */
  readonly intentionalFailures = new Set<string>();
  /** API requests nothing here handles — a spec or app regression, never expected. */
  readonly unmocked: string[] = [];

  async install(page: Page): Promise<void> {
    await page.route(
      (url) =>
        /^\/(health|config|access|documents|questions|traces|feedback|import|export|search|watch|query-log|backups|admin|answer-cache|shares|schedules|chats|workspaces|extractions|registers)(\/|$)/.test(
          url.pathname,
        ),
      (route) => this.handle(route),
    );
  }

  private json(route: Route, status: number, body: object): Promise<void> {
    return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
  }

  /** Serve a response a test configured; an error status there is the scenario. */
  private configured(route: Route, status: number, body: object): Promise<void> {
    if (status >= 400) this.intentionalFailures.add(route.request().url());
    return this.json(route, status, body);
  }

  private async handle(route: Route): Promise<void> {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();

    // As the server does: a JSON body that doesn't say so is no JSON to it. A call that
    // forgot the header passed here and was refused for real.
    const type = request.headers()['content-type'] ?? '';
    if (request.postData() && !/application\/json|multipart\/form-data/.test(type)) {
      return this.json(route, 422, { detail: 'The body has no content type the API reads.' });
    }

    if (path === '/health') return this.json(route, 200, { status: 'ok', version: this.version });
    if (path === '/health/ready') {
      return this.json(route, 200, {
        status: 'ok',
        qdrant: true,
        generation_provider: true,
        llm_provider: 'ollama',
        index_compatible: true,
        index_detail: null,
        originals_kept: false,
        ...this.readiness,
      });
    }
    if (path === '/config') return this.json(route, 200, { ...CONFIG, ...this.config });
    if (this.apiKey !== null && request.headers()['x-api-key'] !== this.apiKey) {
      return this.configured(route, 401, { detail: 'Missing or invalid API key.' });
    }
    if (path === '/access') return this.json(route, 200, { access: this.access });
    if (path === '/traces') {
      const statuses = new URL(request.url()).searchParams.getAll('answer_status');
      this.traceQueries.push(statuses);
      const traces = this.traces as { answer_status?: string }[];
      return this.json(route, 200, {
        traces: statuses.length ? traces.filter((t) => statuses.includes(t.answer_status ?? '')) : traces,
      });
    }
    if (path === '/traces/export') {
      return route.fulfill({
        status: 200,
        contentType: 'application/x-ndjson',
        headers: { 'Content-Disposition': 'attachment; filename="docrag-traces-test.jsonl"' },
        body: this.traces.map((trace) => JSON.stringify(trace)).join('\n') + (this.traces.length ? '\n' : ''),
      });
    }
    if (path === '/query-log') {
      if (!this.config.query_log_enabled) return this.configured(route, 404, { detail: 'The query log is not enabled.' });
      const filename = new URL(request.url()).searchParams.get('filename');
      if (filename !== null) {
        this.queryLogFilenames.push(filename);
        const rows = this.unanswered as { filenames?: string[] }[];
        return this.json(route, 200, { queries: rows.filter((row) => row.filenames?.includes(filename)) });
      }
      return this.json(route, 200, { queries: this.unanswered });
    }
    if (path === '/traces/what-if' && method === 'POST') {
      this.whatIfs.push(request.postDataJSON() as object);
      return this.json(route, 200, this.whatIf);
    }
    if (path === '/query-log/recheck' && method === 'POST') {
      this.rechecks += 1;
      return this.json(route, 200, this.recheck);
    }
    if (path === '/backups') {
      if (this.backups === null) return this.configured(route, 404, { detail: 'Scheduled backups are off (BACKUP_DIR).' });
      return this.json(route, 200, this.backups);
    }
    if (path === '/backups/run' && method === 'POST') {
      this.backupRuns += 1;
      return this.json(route, 202, { workspace: 'default' });
    }
    if (path === '/admin/lost-indexes') return this.json(route, 200, { lost: this.lostIndexes });
    if (path === '/admin/rebuild' && method === 'POST') {
      this.rebuildBodies.push(request.postDataJSON());
      this.rebuilds += 1;
      return this.json(route, 202, { import_id: 'rebuild-1', originals: 2 });
    }
    if (path === '/admin/audit') return this.json(route, 200, { entries: this.auditEntries });
    if (path === '/admin/notify-test' && method === 'POST') {
      return this.configured(route, 404, { detail: 'Notifications are off (NOTIFY_URL).' });
    }
    if (path === '/admin/consistency') {
      return this.json(route, 200, this.consistency ?? {
        documents: this.documents.length,
        originals_kept: true,
        problems: 0,
        originals_without_document: [],
        documents_without_original: [],
        versions_without_document: [],
        incomplete: [],
        stale: [],
        duplicate_groups: [],
        in_flight: [],
      });
    }
    if (path === '/answer-cache') {
      if (method === 'DELETE') {
        this.cacheClears += 1;
        const removed = (this.answerCache as { entries: unknown[] }).entries.length;
        this.answerCache = { ...this.answerCache, entries: [] };
        return this.json(route, 200, { removed });
      }
      return this.json(route, 200, this.answerCache);
    }
    if (path === '/workspaces' && method === 'GET') {
      return this.json(route, 200, {
        enabled: Boolean(this.config.workspaces_enabled),
        workspaces: this.workspaceNames,
      });
    }
    if (path === '/chats' || path.startsWith('/chats/')) return this.chatHistory(route);
    if (/^\/workspaces\/[^/]+\/glossary$/.test(path)) {
      if (method === 'PUT') this.glossary = JSON.parse(request.postData() ?? '{}').entries;
      return this.json(route, 200, { workspace: 'default', entries: this.glossary });
    }
    if (/^\/workspaces\/[^/]+\/settings$/.test(path)) {
      const empty = { rerank_min_score: null, recency_boost_weight: null, answer_language: null, answer_format: null };
      if (method === 'PUT') {
        const body = JSON.parse(request.postData() ?? '{}');
        this.settingsPuts.push(body);
        this.workspaceSettings = body;
      }
      const own = { ...empty, ...this.workspaceSettings };
      return this.json(route, 200, {
        workspace: 'default',
        settings: own,
        effective: { ...own, rerank_min_score: own.rerank_min_score ?? 0.15 },
      });
    }
    if (/^\/traces\/[^/]+\/rerun$/.test(path) && method === 'POST') {
      this.reruns.push(JSON.parse(request.postData() ?? '{}'));
      return this.json(route, 200, this.rerun ?? {
        query: 'q',
        settings: {},
        would_answer: true,
        weak_matches: false,
        diff: { question_a: 'q', question_b: 'q', same_answer: false, settings: [], candidates: [] },
        candidates: [],
      });
    }
    if (path === '/admin/calibrate' && method === 'POST') {
      const body = JSON.parse(request.postData() ?? '{}') as { apply?: boolean };
      const report = this.scoreReport as { suggested_min_score?: number | null } | null;
      if (body.apply && report?.suggested_min_score == null) {
        return this.json(route, 409, { detail: 'Nothing to apply: too few traces.' });
      }
      return this.json(route, 200, { ...(this.scoreReport ?? {}), applied: Boolean(body.apply) });
    }
    if (path === '/traces/score-report') {
      return this.json(route, 200, this.scoreReport ?? {
        current_min_score: 0.15,
        bin_edges: Array.from({ length: 21 }, (_, index) => index / 20),
        answered: Array(20).fill(0),
        unanswered: Array(20).fill(0),
        answered_count: 0,
        unanswered_count: 0,
        suggested_min_score: null,
        note: 'Needs at least 20 answered and 20 unanswered questions with scores.',
        would_change: 0,
      });
    }
    if (/^\/traces\/[^/]+\/diff\/[^/]+$/.test(path)) {
      return this.json(route, 200, this.traceDiff ?? {
        question_a: '',
        question_b: '',
        same_answer: true,
        settings: [],
        candidates: [],
      });
    }
    if (path.startsWith('/traces/')) {
      return this.json(route, 200, {
        trace_id: path.slice('/traces/'.length),
        created_at: 0,
        question: '',
        mode: 'stream',
        status: 'ok',
        config: null,
        candidates: [],
        prompt_messages: null,
        answer: null,
        cited_source_numbers: [],
        timings: null,
        error: null,
      });
    }

    if (path === '/questions/continue' && method === 'POST') {
      this.continueBodies.push(JSON.parse(request.postData() ?? '{}') as Record<string, unknown>);
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body: this.continueStream });
    }

    if (path.startsWith('/questions/streams/')) {
      if (method === 'DELETE') {
        this.stoppedStreams.push(path.slice('/questions/streams/'.length));
        return route.fulfill({ status: 204 });
      }
      this.resumedAfter.push(Number(new URL(request.url()).searchParams.get('after')));
      const body = this.resumed.shift();
      if (body === null) return route.abort('connectionreset');
      if (body === undefined) {
        return this.configured(route, 404, { detail: "This answer can't be picked up again." });
      }
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body });
    }

    if (path === '/questions/stream' && method === 'POST') {
      this.questionBodies.push(JSON.parse(request.postData() ?? '{}') as Record<string, unknown>);
      if (typeof this.stream === 'function') return this.stream(route);
      return route.fulfill({ status: 200, contentType: 'text/event-stream', body: this.stream });
    }

    if (path === '/documents' && method === 'GET') {
      const counts = Object.fromEntries(this.documents.map((name) => [name, 1]));
      return this.json(route, 200, {
        filenames: this.documents,
        chunk_counts: counts,
        stale_filenames: this.staleFilenames.filter((name) => this.documents.includes(name)),
        reindexable_filenames: this.reindexableFilenames.filter((name) =>
          this.documents.includes(name),
        ),
        tags: this.tags,
        source_urls: this.sourceUrls,
        url_refresh: this.urlRefresh,
        uploaded_ats: this.uploadedAts,
        duplicate_groups: this.duplicateGroups,
      });
    }

    if (path === '/documents/preview' && method === 'POST') {
      const filename = /filename="([^"]+)"/.exec(request.postData() ?? '')?.[1] ?? 'upload.txt';
      this.previews.push(filename);
      return this.json(route, 200, {
        filename,
        section_count: 1,
        chunk_count: 2,
        page_count: 1,
        section_labels: ['Overview'],
        first_chunks: [{ ordinal: 1, page: 1, section: 'Overview', text: 'What the parser read.' }],
      });
    }

    if (path === '/documents' && method === 'POST') {
      this.uploadBodies.push(request.postData() ?? '');
      const body = request.postData() ?? '';
      const filename =
        /name="name"\r\n\r\n([^\r]+)/.exec(body)?.[1] ?? /filename="([^"]+)"/.exec(body)?.[1] ?? 'upload.txt';
      if (body.includes('name="if_absent"') && this.documents.includes(filename)) {
        return this.configured(route, 409, { detail: `'${filename}' is already indexed; nothing was changed.` });
      }
      if (this.uploadResponse) {
        const { status, body } = this.uploadResponse;
        return this.configured(route, status, body ?? {});
      }
      if (this.uploadsQueueFull > 0) {
        this.uploadsQueueFull -= 1;
        this.intentionalFailures.add(request.url());
        return route.fulfill({
          status: 503,
          contentType: 'application/json',
          headers: { 'Retry-After': '1' },
          body: JSON.stringify({ detail: 'Too many documents are already waiting to be indexed.' }),
        });
      }
      return this.json(route, 202, this.startJob(filename));
    }

    if (path === '/documents/jobs' && method === 'GET') {
      const state = new URL(request.url()).searchParams.get('state');
      if (state === 'failed' || state === 'recent') return this.json(route, 200, { jobs: this.finishedJobs });
      return this.json(route, 200, { jobs: this.activeJobs });
    }
    if (path === '/documents/imports' && method === 'GET') {
      return this.json(route, 200, { imports: this.backgroundImports });
    }

    if (path === '/documents/sitemap-imports' && method === 'GET') {
      return this.json(route, 200, { imports: this.sitemapImports });
    }
    const sitemapImport = /^\/documents\/sitemap-imports\/([^/]+)$/.exec(path);
    if (sitemapImport && method === 'DELETE') {
      this.sitemapCancels.push(sitemapImport[1]);
      const found = this.sitemapImports.find((item) => (item as { id: string }).id === sitemapImport[1]);
      return this.json(route, 202, { ...(found ?? {}), state: 'cancelling' });
    }
    if (path === '/admin/consistency/repair' && method === 'POST') {
      this.repairs.push(request.postDataJSON() as object);
      return this.json(route, 200, { originals_deleted: [], versions_deleted: [], reindex_jobs: [], left: [] });
    }
    const storedBackup = /^\/backups\/(docrag-[^/]+\.zip)$/.exec(path);
    if (storedBackup && method === 'DELETE') {
      this.backupDeletes.push(storedBackup[1]);
      return this.json(route, 200, { name: storedBackup[1] });
    }
    if (path === '/watch' || path === '/watch/scan') {
      if (this.watchStatus === null) return this.configured(route, 404, { detail: 'No folder is watched.' });
      if (path === '/watch') return this.json(route, 200, this.watchStatus);
      const before = this.watchStatus;
      this.watchScans.push(request.postDataJSON());
      this.watchStatus = this.watchStatusAfter ?? before;
      return this.json(route, 202, before);
    }
    const retryRoute = /^\/documents\/jobs\/([^/]+)\/retry$/.exec(path);
    if (retryRoute && method === 'POST') {
      const jobId = decodeURIComponent(retryRoute[1]);
      this.retriedJobs.push(jobId);
      const failed = (this.finishedJobs as { job_id: string; filename: string }[]).find(
        (job) => job.job_id === jobId,
      );
      return this.json(route, 202, this.startJob(failed?.filename ?? 'retried.txt'));
    }
    if (path.startsWith('/documents/jobs/')) {
      const jobId = path.slice('/documents/jobs/'.length);
      const outside = this.activeJobs.find((candidate) => candidate.job_id === jobId);
      if (outside && method === 'DELETE') {
        this.cancelledOutsideJobs.push(jobId);
        this.activeJobs = this.activeJobs.filter((candidate) => candidate.job_id !== jobId);
        return this.json(route, 202, { ...outside, state: 'queued', cancelled: true });
      }
      const job = this.jobs.get(jobId);
      if (!job) return this.configured(route, 404, { detail: `Unknown job '${jobId}'.` });
      if (method === 'DELETE') {
        if (this.cancelTooLate) {
          return this.configured(route, 409, {
            detail: "This job is already writing to the index and can't be cancelled cleanly.",
          });
        }
        job.cancelled = true;
        return this.json(route, 202, { ...this.jobBody('queued'), job_id: jobId, filename: job.filename });
      }
      if (job.cancelled) {
        return this.json(route, 200, {
          ...this.jobBody('failed', 'Cancelled before anything was indexed; the document is unchanged.'),
          cancelled: true,
          job_id: jobId,
          filename: job.filename,
        });
      }
      const step = this.jobSteps[Math.min(job.polls, this.jobSteps.length - 1)] ?? {
        status: 200,
        body: this.jobBody('done'),
      };
      job.polls += 1;
      const body: Record<string, unknown> = { ...step.body, job_id: jobId, filename: job.filename };
      if (body.state === 'done') {
        if (!this.documents.includes(job.filename)) this.documents = [...this.documents, job.filename];
        this.staleFilenames = this.staleFilenames.filter((name) => name !== job.filename);
      }
      return this.configured(route, step.status, body);
    }

    if (path === '/documents/reindex' && method === 'POST') {
      const due = this.staleFilenames.filter(
        (name) => this.documents.includes(name) && this.reindexableFilenames.includes(name),
      );
      return this.json(route, 202, { jobs: due.map((name) => this.startJob(name)), deferred: [] });
    }

    const versionText = /^\/documents\/([^/]+)\/versions\/([^/]+)\/text$/.exec(path);
    if (versionText) {
      const filename = decodeURIComponent(versionText[1]);
      const version = decodeURIComponent(versionText[2]);
      const sections = this.versionTexts[`${filename}@${version}`];
      if (!sections) return this.json(route, 404, { detail: 'No such version.' });
      return this.json(route, 200, { filename, version, sections, truncated: false });
    }

    const versionRoute = /^\/documents\/([^/]+)\/versions(?:\/([^/]+)\/restore)?$/.exec(path);
    if (versionRoute) {
      const filename = decodeURIComponent(versionRoute[1]);
      if (versionRoute[2] && method === 'POST') {
        this.restoredVersions.push(`${filename}@${decodeURIComponent(versionRoute[2])}`);
        return this.json(route, 202, this.startJob(filename));
      }
      return this.json(route, 200, { filename, versions: this.versions[filename] ?? [] });
    }

    // A name may have folders ("reports/q1.pdf", sent a segment at a time).
    const documentRoute = /^\/documents\/(.+?)(?:\/(content|outline|reindex|rename|tags|original|refresh-settings))?$/.exec(
      path,
    );
    if (documentRoute) {
      const filename = documentRoute[1].split('/').map(decodeURIComponent).join('/');
      const action = documentRoute[2];
      if (!this.documents.includes(filename)) {
        return this.configured(route, 404, { detail: `No indexed document named '${filename}'.` });
      }
      if (!action && method === 'DELETE') {
        this.documents = this.documents.filter((name) => name !== filename);
        return this.json(route, 200, { filename, points_deleted: 1 });
      }
      if (action === 'outline' && method === 'GET') {
        const entries = [
          { section: 'Intro', page: 1, chunk_id: 'c0' },
          { section: GUIDE_SOURCE.section, page: 1, chunk_id: GUIDE_SOURCE.chunk_id },
        ];
        return this.json(route, 200, {
          filename,
          total_chunks: 2,
          sections: entries,
          pages: [entries[0]],
          truncated: false,
        });
      }
      if (action === 'content' && method === 'GET') {
        const all = (this.contentChunks ?? [
          { chunk_id: 'c0', page: 1, section: 'Intro', text: 'DocRAG overview.', chunk_ordinal: 1 },
          { chunk_id: GUIDE_SOURCE.chunk_id, page: 1, section: GUIDE_SOURCE.section, text: GUIDE_SOURCE.text, chunk_ordinal: 2 },
        ]) as { chunk_id: string; chunk_ordinal: number }[];
        // Pages like the server: `around` + `radius`, or `start`/`end` ordinals.
        const params = new URL(request.url()).searchParams;
        const around = params.get('around');
        if (around === null && !params.has('start') && !params.has('end')) {
          return this.json(route, 200, { filename, chunks: all, total_chunks: all.length });
        }
        let first: number;
        let last: number;
        let targetFound: boolean | null = null;
        if (around !== null) {
          const hit = all.find((chunk) => chunk.chunk_id === around);
          targetFound = hit !== undefined;
          const radius = Number(params.get('radius') ?? 30);
          first = Math.max(1, (hit?.chunk_ordinal ?? 1) - radius);
          last = (hit?.chunk_ordinal ?? 1) + radius;
        } else {
          first = Number(params.get('start') ?? 1);
          last = Number(params.get('end') ?? first + 200);
        }
        return this.json(route, 200, {
          filename,
          chunks: all.filter((chunk) => chunk.chunk_ordinal >= first && chunk.chunk_ordinal <= last),
          total_chunks: all.length,
          target_found: targetFound,
        });
      }
      if (action === 'tags' && method === 'PATCH') {
        const { tags } = JSON.parse(request.postData() ?? '{}') as { tags: string[] };
        if (tags.length > 0) this.tags[filename] = tags;
        else delete this.tags[filename];
        return this.json(route, 200, { filename, tags });
      }
      if (action === 'refresh-settings' && method === 'PATCH') {
        const { refresh_minutes: minutes } = JSON.parse(request.postData() ?? '{}') as {
          refresh_minutes: number | null;
        };
        this.refreshSettings.push(`${filename}=${minutes}`);
        this.urlRefresh[filename] = { ...(this.urlRefresh[filename] ?? {}), refresh_minutes: minutes };
        return this.json(route, 200, { filename, refresh_minutes: minutes });
      }
      if (action === 'reindex' && method === 'POST') {
        return this.json(route, 202, this.startJob(filename));
      }
      if (action === 'rename' && method === 'POST') {
        const { new_name: newName } = JSON.parse(request.postData() ?? '{}') as { new_name: string };
        if (this.documents.includes(newName)) {
          return this.configured(route, 409, {
            detail: `There is already a document named '${newName}'; nothing changed.`,
          });
        }
        this.documents = this.documents.filter((name) => name !== filename);
        return this.json(route, 202, this.startJob(newName));
      }
      if (action === 'original' && method === 'GET') {
        const original = this.originals[filename];
        if (original) return route.fulfill({ status: 200, contentType: 'application/pdf', body: original });
        return route.fulfill({ status: 200, contentType: 'text/markdown', body: `# ${filename}` });
      }
    }

    // Pass 28: a folder sent again, a text checked, a batch, a zip at a URL, a backup
    // drilled, a server bundle written in the background.
    if (path === '/extractions' && method === 'POST') {
      const body = JSON.parse(request.postData() ?? '{}') as { fields: { name: string }[]; filenames: string[] };
      this.extractionBodies.push(body);
      return this.json(route, 202, { extraction_id: 'x1', total: body.filenames.length });
    }
    if (/^\/extractions\/[^/]+(\/cancel)?$/.test(path) && (method === 'GET' || path.endsWith('/cancel'))) {
      const body = (this.extractionBodies.at(-1) ?? { fields: [], filenames: [] }) as {
        fields: { name: string }[];
        filenames: string[];
      };
      return this.json(route, 200, {
        extraction_id: 'x1',
        state: 'done',
        fields: body.fields.map((field) => field.name),
        total: body.filenames.length,
        done: this.extractionRows.length,
        rows: this.extractionRows,
        created_at: Date.now() / 1000,
        finished_at: Date.now() / 1000,
      });
    }

    if (path === '/registers' && method === 'GET') {
      return this.json(route, 200, { registers: this.registers });
    }
    if (path === '/registers' && method === 'POST') {
      const body = JSON.parse(request.postData() ?? '{}') as { name: string };
      this.registerBodies.push(body);
      const made = {
        id: `g${this.registerBodies.length}`,
        name: body.name,
        fields: [{ name: 'value' }],
        filenames: this.documents,
        created_at: Date.now() / 1000,
        created_by: 'open',
        documents: this.registerRows.length,
        waiting: 0,
        failed: 0,
        updating: true,
      };
      this.registers.unshift(made);
      return this.json(route, 201, made);
    }
    const register = /^\/registers\/([^/]+)(\/csv|\/run)?$/.exec(path);
    if (register) {
      const kept = this.registers.find((each) => each.id === register[1]);
      if (!kept) return this.json(route, 404, { detail: 'No such register here.' });
      if (register[2] === '/csv') {
        return route.fulfill({ status: 200, contentType: 'text/csv', body: 'document,value\r\n' });
      }
      if (register[2] === '/run' && method === 'POST') return this.json(route, 202, kept);
      if (method === 'PATCH') {
        Object.assign(kept, JSON.parse(request.postData() ?? '{}'));
        return this.json(route, 200, kept);
      }
      if (method === 'DELETE') {
        this.registers = this.registers.filter((each) => each !== kept);
        return route.fulfill({ status: 204 });
      }
      this.registerQueries.push(new URL(request.url()).search);
      return this.json(route, 200, {
        register_info: kept,
        rows: this.registerRows,
        total: this.registerRows.length,
        uncertain: this.registerRows.filter((row) => 'uncertain' in row).length,
      });
    }

    if (path === '/documents/missing' && method === 'POST') {
      const body = JSON.parse(request.postData() ?? '{}') as { documents?: { name: string }[] };
      const indexed = new Set(this.documents);
      return this.json(route, 200, {
        missing: (body.documents ?? []).map((document) => document.name).filter((name) => !indexed.has(name)),
      });
    }
    if (path === '/questions/verify' && method === 'POST') {
      this.verifyBodies.push(JSON.parse(request.postData() ?? '{}'));
      return this.json(route, 200, this.verifyResult);
    }
    if (path === '/questions/batch/jobs' && method === 'POST') {
      const body = JSON.parse(request.postData() ?? '{}') as { questions?: string[] };
      this.batchQuestions = body.questions ?? [];
      return this.json(route, 202, { batch_id: 'batch-1', total: this.batchQuestions.length });
    }
    const batchJob = /^\/questions\/batch\/jobs\/([^/]+)(\/cancel)?$/.exec(path);
    if (batchJob) {
      return this.json(route, 200, {
        batch_id: batchJob[1],
        state: batchJob[2] ? 'cancelled' : 'done',
        total: this.batchQuestions.length,
        done: this.batchQuestions.length,
        created_at: 1,
        finished_at: 2,
        answers: this.batchQuestions.map((question) => ({
          question,
          answer: { answer: `Answer to ${question}`, answer_status: 'answered', sources: [] },
        })),
      });
    }
    if (path === '/documents/archive-from-url' && method === 'POST') {
      return this.json(route, 202, { jobs: [], skipped: [], deferred: [], import_id: 'zip-url-1' });
    }
    const drill = /^\/backups\/([^/]+)\/drill$/.exec(path);
    if (drill && method === 'POST') {
      return this.json(route, 200, {
        name: decodeURIComponent(drill[1]),
        ok: true,
        listed: 1,
        checked: 1,
        failed: 0,
        documents: [{ filename: 'a.md', ok: true, chunks: 2 }],
        problems: [],
      });
    }
    if (path === '/admin/migrate/export' && method === 'POST') {
      return this.json(route, 202, { import_id: 'migrate-1' });
    }
    if (path === '/documents/imports/migrate-1' && method === 'GET') {
      return this.json(route, 200, { id: 'migrate-1', kind: 'migrate-export', name: 'server bundle', state: 'done', started_at: 1 });
    }
    if (path === '/admin/migrate/export/migrate-1') {
      if (method === 'DELETE') return route.fulfill({ status: 204, body: '' });
      return route.fulfill({
        status: 200,
        contentType: 'application/zip',
        headers: { 'Content-Disposition': 'attachment; filename="docrag-migrate-1.zip"' },
        body: 'PK',
      });
    }

    if (path === '/questions/recheck' && method === 'POST') {
      this.answerRecheckBodies.push(JSON.parse(request.postData() ?? '{}'));
      return this.json(route, 200, this.answerRecheck);
    }
    if (path === '/search' && method === 'POST') {
      this.searches.push(JSON.parse(request.postData() ?? '{}'));
      if (this.searchResults === null) {
        return this.configured(route, 429, { detail: 'Too many questions at once.' });
      }
      return this.json(route, 200, {
        results: this.searchResults,
        timings: { embed_ms: 1, search_ms: 1, rerank_ms: 1 },
      });
    }
    if (path === '/schedules') {
      if (method === 'GET') return this.json(route, 200, { schedules: this.schedules });
      const now = Date.now() / 1000;
      const schedule = {
        id: `schedule${this.schedules.length + 1}`,
        filenames: [],
        tags: [],
        ...(request.postDataJSON() as object),
        created_at: now,
        created_by: 'bob',
        next_run_at: now + 86_400,
        checked_at: now,
        asked_at: now,
        answer: { answer: 'The notice period is 30 days [1].', answer_status: 'answered', sources: [] },
        changes: [],
        error: null,
      };
      this.schedules.unshift(schedule);
      return this.json(route, 201, schedule);
    }
    const scheduled = /^\/schedules\/([^/]+)(\/run)?$/.exec(path);
    if (scheduled) {
      if (method === 'DELETE') {
        this.schedules = this.schedules.filter((each) => each.id !== scheduled[1]);
        return route.fulfill({ status: 204 });
      }
      const schedule = this.schedules.find((each) => each.id === scheduled[1])!;
      schedule.changes = [
        {
          at: Date.now() / 1000,
          why: 'other_figures',
          before: 'The notice period is 30 days [1].',
          after: 'The notice period is 60 days [1].',
        },
      ];
      return this.json(route, 202, schedule);
    }
    if (path === '/shares' && method === 'POST') {
      const body = request.postDataJSON() as { title: string; turns: object[] };
      this.shareBodies.push(body);
      const id = `share${String(this.shareBodies.length).padStart(6, '0')}`;
      this.shares[id] = { title: body.title, conversation: body.turns };
      return this.json(route, 201, {
        id,
        title: body.title,
        workspace: 'default',
        created_at: 1_700_000_000,
        expires_at: null,
        created_by: 'bob',
        turns: body.turns.length,
      });
    }
    if (path === '/shares' && method === 'GET') {
      return this.json(route, 200, {
        shares: Object.entries(this.shares).map(([id, share]) => ({
          id,
          title: share.title,
          workspace: 'default',
          created_at: 1_700_000_000,
          created_by: 'bob',
          turns: share.conversation.length,
        })),
      });
    }
    const shareMatch = /^\/shares\/([^/]+)$/.exec(path);
    if (shareMatch && method === 'GET') {
      const share = this.shares[decodeURIComponent(shareMatch[1])];
      if (!share) return this.configured(route, 404, { detail: 'No such share (or it has expired).' });
      return this.json(route, 200, {
        id: shareMatch[1],
        title: share.title,
        workspace: 'default',
        created_at: 1_700_000_000,
        expires_at: null,
        created_by: 'bob',
        turns: share.conversation.length,
        conversation: share.conversation,
      });
    }
    if (shareMatch && method === 'DELETE') {
      delete this.shares[decodeURIComponent(shareMatch[1])];
      return route.fulfill({ status: 204 });
    }
    if (path === '/feedback' && method === 'POST') {
      return this.json(route, 201, { id: 1 });
    }
    if (path === '/feedback' && method === 'GET') {
      return this.json(route, 200, { feedback: this.feedbackItems });
    }
    if (path === '/import' && method === 'POST') {
      this.imports.push(request.postData() ?? '');
      return this.json(route, 202, {
        jobs: this.importFilenames.map((name) => this.startJob(name)),
        deferred: [],
        skipped: [],
        missing_originals: [],
        rejected: [],
        feedback_imported: 2,
        feedback_skipped: 0,
      });
    }

    this.unmocked.push(`${method} ${path}`);
    return this.json(route, 404, { detail: `Unmocked ${method} ${path}` });
  }

  /** As api/chat_history.py: a save over a revision it wasn't made from is refused. */
  private chatHistory(route: Route): Promise<void> {
    const request = route.request();
    const url = new URL(request.url());
    const id = url.pathname.split('/')[2];
    const row = id ? this.chats.get(id) : undefined;
    if (!id) {
      const since = Number(url.searchParams.get('since') ?? 0);
      return this.json(route, 200, {
        owner: 'alice',
        shared: false,
        history: 'history-1',
        revision: this.chatsRevision,
        more: false,
        tombstone_days: 180,
        chats: [...this.chats]
          .map(([each, value]) => ({ id: each, ...value }))
          .filter((each) => each.revision > since)
          .sort((a, b) => a.revision - b.revision),
      });
    }
    if (request.method() === 'GET') {
      return row
        ? this.json(route, 200, { id, ...row })
        : this.configured(route, 404, { detail: 'No such conversation.' });
    }
    const edited = Math.max(row?.conversation?.updatedAt ?? 0, row?.conversation?.editedAt ?? 0);
    if (request.method() === 'DELETE') {
      if (!row) return this.json(route, 200, { revision: 0 });
      const at = Number(url.searchParams.get('at'));
      if (edited > at) return this.configured(route, 409, { detail: 'Changed.' });
      this.chatsRevision += 1;
      this.chats.set(id, { revision: this.chatsRevision, deleted_at: at, conversation: null });
      return this.json(route, 200, { revision: this.chatsRevision });
    }
    const body = request.postDataJSON() as { base_revision: number; conversation: SavedChat };
    if (row && row.revision !== body.base_revision) {
      return this.configured(route, 409, { detail: 'Changed.' });
    }
    this.chatsRevision += 1;
    this.chats.set(id, { revision: this.chatsRevision, deleted_at: null, conversation: body.conversation });
    return this.json(route, 200, { revision: this.chatsRevision });
  }

  private startJob(filename: string) {
    const jobId = `job-${this.jobs.size + 1}`;
    this.jobs.set(jobId, { filename, polls: 0, cancelled: false });
    return { job_id: jobId, filename, state: 'queued' as const };
  }

  /** A job-status body; the handler fills in the polled job's own id and filename. */
  jobBody(state: 'queued' | 'parsing' | 'embedding' | 'done' | 'failed', error: string | null = null) {
    return {
      state,
      chunks_total: 4,
      chunks_done: state === 'done' ? 4 : 1,
      error,
      result: null,
    };
  }
}

type Fixtures = { api: MockApi; consoleErrors: string[] };

export const test = base.extend<Fixtures>({
  // Every spec fails on a console error or uncaught exception, not just on its own
  // assertions — a green run should mean the page stayed clean the whole time.
  consoleErrors: [
    async ({ page, api }, provide) => {
      const errors: string[] = [];
      page.on('console', (message) => {
        if (message.type() !== 'error') return;
        // The browser logs its own line for every 4xx/5xx. Only the responses a test
        // configured as failures are exempt — an unexpected 401/404 still fails.
        const resourceStatus = /^Failed to load resource: the server responded with a status of \d+/;
        if (resourceStatus.test(message.text()) && api.intentionalFailures.has(message.location().url)) {
          return;
        }
        errors.push(message.text());
      });
      page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
      await provide(errors);
      expect(errors, 'console errors during the test').toEqual([]);
      expect(api.unmocked, 'API requests the mock does not handle').toEqual([]);
    },
    { auto: true },
  ],
  api: async ({ page }, provide) => {
    const api = new MockApi();
    await api.install(page);
    await provide(api);
  },
});

export { expect };
