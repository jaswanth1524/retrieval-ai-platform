import type {
  AnswerCheckResponse,
  RecheckRequest,
  RecheckResponse,
  AccessResponse,
  AuditResponse,
  MigrateExportStartedResponse,
  MigrateImportResponse,
  NotifyTestResponse,
  RebuildResponse,
  AnswerStatus,
  CitationResponse,
  DocumentContentResponse,
  DocumentDeleteResponse,
  DocumentJobAcceptedResponse,
  DocumentJobListResponse,
  DocumentJobStatusResponse,
  DocumentPreviewResponse,
  DocumentRefreshResponse,
  DocumentRefreshSettingsResponse,
  DocumentListResponse,
  DocumentReindexAllResponse,
  DocumentTagsResponse,
  DocumentVersionsResponse,
  DocumentVersionTextResponse,
  ExtractionRequest,
  ExtractionResponse,
  ExtractionStartedResponse,
  RegisterCreateRequest,
  RegisterListResponse,
  RegisterResponse,
  RegisterRowsResponse,
  FeedbackListResponse,
  FeedbackRequest,
  FeedbackResponse,
  SearchRequest,
  SearchResponse,
  HealthResponse,
  HistoryMessage,
  ImportResponse,
  LlmProvider,
  PassageNarrowing,
  PublicConfigResponse,
  QueryLogResponse,
  QueryRecheckResponse,
  ReadinessResponse,
  ScoreReportResponse,
  AnswerCacheResponse,
  ArchiveUploadResponse,
  BackupDrillResponse,
  VerifyResponse,
  BatchJobResponse,
  BatchJobStartedResponse,
  BackupCheckResponse,
  BackupListResponse,
  ConsistencyRepairRequest,
  ConsistencyRepairResponse,
  BackgroundImportListResponse,
  BackgroundImportResponse,
  ConsistencyResponse,
  DoctorResponse,
  DocumentOutlineResponse,
  SitemapImportListResponse,
  SitemapImportResponse,
  SitemapIngestResponse,
  TraceRerunRequest,
  TraceWhatIfRequest,
  TraceWhatIfResponse,
  TraceRerunResponse,
  GlossaryItem,
  GlossaryRequest,
  GlossaryResponse,
  WorkspaceSettingsRequest,
  WorkspaceSettingsResponse,
  UsageResponse,
  WatchStatusResponse,
  DocumentTask,
  QuestionOptions,
  QuestionOverrides,
  SummaryCoverage,
  WorkspaceListResponse,
  TimingsResponse,
  TraceDetailResponse,
  TraceDiffResponse,
  TraceListResponse,
  ChatChangesResponse,
  ChatRecordResponse,
  ChatRevisionResponse,
  ChatSaveRequest,
  ShareCreateRequest,
  SharedConversationResponse,
  ScheduleCreateRequest,
  ScheduleListResponse,
  ScheduleResponse,
  ShareListResponse,
  ShareSummaryResponse,
} from './types';
import { readStored, writeStored } from '../utils/safeStorage';

import { ApiClientError, cancelledError, networkError } from './errors';
import { readSseStream } from './sse';
import { toJson } from '../utils/text';
import { noteServerTime } from '../utils/serverClock';

export { ApiClientError };

/** A document's name in a URL path: each part encoded, the `/` between folders kept
 * (a name may carry them: `reports/2024/q1.pdf`). */
export function documentPath(name: string): string {
  return name.split('/').map(encodeURIComponent).join('/')
}

/** The API's own message for a failed call (already client-safe), else ``fallback``
 *  for anything that isn't an API error (a bug, a network stack's raw text). */
export function apiErrorMessage(err: unknown, fallback: string): string {
  return err instanceof ApiClientError ? err.message : fallback;
}

function retryAfterSeconds(response: Response): number | undefined {
  const value = Number(response.headers.get('Retry-After'));
  return Number.isFinite(value) && value > 0 ? value : undefined;
}

const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '';

// Only relevant when the server has API_KEY set (see api/settings.py); with no key
// configured server-side, the header is harmless to send and ignored.
const API_KEY_STORAGE_KEY = 'docrag-api-key';

// The key as set in this tab when storage wouldn't take it (blocked, or full): kept for
// the session, or every request went out without it. Null: storage has it.
let sessionKey: string | null = null;

export function getApiKey(): string {
  return sessionKey ?? readStored(API_KEY_STORAGE_KEY) ?? '';
}

type ApiKeyListener = (elsewhere: boolean) => void;
const apiKeyListeners = new Set<ApiKeyListener>();
// Bumped on every setApiKey: what was read under one key is stale under the next.
let apiKeyVersion = 0;

/** How many times the API key has been set this page; a dependency for what one key
 *  read (lists, traces), so it is read again under the new one. */
export function getApiKeyVersion(): number {
  return apiKeyVersion;
}

/** ``listener`` runs whenever the API key is set (caches of what one key may read), told
 *  whether that was in another tab; returns the unsubscribe. */
export function onApiKeyChange(listener: ApiKeyListener): () => void {
  apiKeyListeners.add(listener);
  return () => apiKeyListeners.delete(listener);
}

export function setApiKey(key: string): void {
  sessionKey = writeStored(API_KEY_STORAGE_KEY, key || null) ? null : key;
  keyChanged(false);
}

// The key in use, as last seen here.
let keyInUse = getApiKey();

function keyChanged(elsewhere: boolean): void {
  keyInUse = getApiKey();
  // Another key may see other documents (or a key that failed saw none): every next
  // listing comes in full.
  forgetListing();
  apiKeyVersion += 1;
  apiKeyListeners.forEach((listener) => listener(elsewhere));
}

// Set or cleared in another tab: this one went on with the new key on what the old one
// read, or with "key required" on screen until a reload. ``key`` is null when all of the
// storage was cleared.
window.addEventListener('storage', (event) => {
  if (event.key !== API_KEY_STORAGE_KEY && event.key !== null) return;
  // One this tab could only keep for itself (setApiKey) gives way to a key set since.
  if (event.key !== null) sessionKey = null;
  if (getApiKey() !== keyInUse) keyChanged(true);
});

// The workspace this browser works in (WORKSPACES_ENABLED); '' is the default one,
// which needs no header — so a server without workspaces never sees it.
const WORKSPACE_STORAGE_KEY = 'docrag-workspace';
// Held per tab: storage only seeds the next tab. Read from storage on every request,
// switching in one tab silently sent the other tab's questions to the new workspace.
let currentWorkspace: string | null = null;

export function getWorkspace(): string {
  currentWorkspace ??= readStored(WORKSPACE_STORAGE_KEY) ?? '';
  return currentWorkspace;
}

export function setWorkspace(name: string): void {
  currentWorkspace = name;
  writeStored(WORKSPACE_STORAGE_KEY, name || null);
}

// Told when a request sent with a workspace's header comes back 404 "No workspace named
// …": that workspace was deleted elsewhere (another tab, the CLI). Given the workspace
// the request was sent with, which needn't be the one in use by then.
const WORKSPACE_MISSING_PREFIX = 'No workspace named';
let workspaceMissingListener: ((workspace: string) => void) | null = null;

export function onWorkspaceMissing(listener: ((workspace: string) => void) | null): void {
  workspaceMissingListener = listener;
}

function noteWorkspaceMissing(sentWorkspace: string, status: number, detail: string): void {
  if (status === 404 && sentWorkspace && detail.startsWith(WORKSPACE_MISSING_PREFIX)) {
    workspaceMissingListener?.(sentWorkspace);
  }
}

/** `workspace`: the one to send instead of the one in use — an operation started in a
 *  workspace keeps going to it after a switch ('' = the default, no header). */
function authHeaders(workspace?: string): Record<string, string> {
  const key = getApiKey();
  workspace ??= getWorkspace();
  return {
    ...(key ? { 'X-API-Key': key } : {}),
    ...(workspace ? { 'X-Workspace': workspace } : {}),
  };
}

// Without a timeout, a hung backend (a stalled Ollama call, a network blip) leaves
// the UI stuck on its loading state for the browser's own default (~300s) with no
// way to cancel. Question-answering routinely takes 70+ seconds, so it gets a much
// longer budget than health/config.
const DEFAULT_TIMEOUT_MS = 15_000;
// A page of chats is a few megabytes, passages' text included.
const CHATS_TIMEOUT_MS = 60_000;

interface RequestOptions extends Omit<RequestInit, 'headers'> {
  timeoutMs?: number;
  headers?: Record<string, string>;
  /** Sent instead of the workspace in use (see authHeaders). */
  workspace?: string;
  /** Called with the response once it arrived and was ok (its headers, e.g. ETag). */
  onResponse?: (response: Response) => void;
}

/** An AbortSignal that fires ``timeoutMs`` after the last ``reset`` (or creation), or
 *  when ``callerSignal`` does. ``dispose`` once the request — its body included — is
 *  over. Shared by every request so each has a timeout and honours its caller's abort:
 *  one without either (the readiness check) hung when the server stopped answering. */
function deadline(
  timeoutMs: number,
  callerSignal?: AbortSignal | null,
): { signal: AbortSignal; reset: () => void; dispose: () => void } {
  const controller = new AbortController();
  let timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  const abortFromCaller = () => controller.abort();
  callerSignal?.addEventListener('abort', abortFromCaller);
  // A signal aborted before the call never fires 'abort' again, so the request ran.
  if (callerSignal?.aborted) controller.abort();
  return {
    signal: controller.signal,
    reset: () => {
      clearTimeout(timeoutId);
      timeoutId = setTimeout(() => controller.abort(), timeoutMs);
    },
    dispose: () => {
      clearTimeout(timeoutId);
      callerSignal?.removeEventListener('abort', abortFromCaller);
    },
  };
}

async function request<T>(path: string, options?: RequestOptions): Promise<T> {
  const {
    timeoutMs = DEFAULT_TIMEOUT_MS,
    signal: callerSignal,
    headers,
    workspace = getWorkspace(),
    onResponse,
    ...init
  } = options ?? {};
  // The caller's own signal (e.g. aborted on unmount) cancels the request too, without
  // losing the timeout's independent ability to cancel it.
  const limit = deadline(timeoutMs, callerSignal);

  // The timeout and the caller's signal stay armed until the body is read: cleared once
  // the headers arrived, a server that then stalled mid-body hung the promise for good,
  // and aborting on unmount did nothing.
  try {
    let response: Response;
    try {
      response = await fetch(`${BASE_URL}${path}`, {
        ...init,
        headers: { ...authHeaders(workspace), ...headers },
        signal: limit.signal,
      });
    } catch (err) {
      if (limit.signal.aborted) {
        throw cancelledError(callerSignal);
      }
      throw networkError((err as Error).message);
    }
    noteServerTime(response);
    if (!response.ok) {
      const elsewhere = response.status === 409 ? await redirectedTo(response.clone()) : undefined;
      const detail = await extractErrorDetail(response);
      noteWorkspaceMissing(workspace, response.status, detail);
      const error = new ApiClientError(detail, response.status, retryAfterSeconds(response));
      error.redirectedTo = elsewhere;
      throw error;
    }
    onResponse?.(response);
    // No content (DELETE /shares/{id}): nothing to parse.
    if (response.status === 204) return undefined as T;
    try {
      return (await response.json()) as T;
    } catch {
      if (limit.signal.aborted) {
        throw cancelledError(callerSignal);
      }
      throw new ApiClientError('API response was not valid JSON.');
    }
  } finally {
    limit.dispose();
  }
}

// The ETag of the last corpus listing per workspace (GET /documents answers an unchanged
// one with a 304). Forgotten whenever what the client holds stops being that listing.
const listingTags = new Map<string, string>();

// The ETag each listing came with, until the caller applies it.
const receivedTags = new WeakMap<DocumentListResponse, string>();

/** ``listing`` (``listDocuments``'s, for ``workspace``) is what the client holds now:
 *  the next listing may be answered with a 304. */
export function rememberListing(workspace: string, listing: DocumentListResponse): void {
  const tag = receivedTags.get(listing);
  if (tag) listingTags.set(workspace, tag);
  else listingTags.delete(workspace);
}

/** Ask for the next listing in full (``workspace``'s, or every one's). */
export function forgetListing(workspace?: string): void {
  if (workspace === undefined) listingTags.clear();
  else listingTags.delete(workspace);
}

/** A file this large goes up with its progress shown. */
export const UPLOAD_PROGRESS_MIN_BYTES = 2 * 1024 * 1024;

/** ``request``'s POST of a form through XMLHttpRequest, which reports the bytes sent
 *  (fetch can't). Same headers, errors and cancellation. */
function sendWithProgress<T>(
  path: string,
  body: FormData,
  options: {
    timeoutMs: number;
    signal?: AbortSignal;
    workspace?: string;
    onSent: (sent: number, total: number) => void;
  },
): Promise<T> {
  const { timeoutMs, signal, workspace = getWorkspace(), onSent } = options;
  const cancelled = () => cancelledError(signal);
  return new Promise<T>((resolve, reject) => {
    if (signal?.aborted) {
      reject(cancelled());
      return;
    }
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    const settle = () => signal?.removeEventListener('abort', abort);
    xhr.open('POST', `${BASE_URL}${path}`);
    for (const [name, value] of Object.entries(authHeaders(workspace))) {
      xhr.setRequestHeader(name, value);
    }
    xhr.timeout = timeoutMs;
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onSent(event.loaded, event.total);
    };
    xhr.onload = () => {
      settle();
      const ok = xhr.status >= 200 && xhr.status < 300;
      if (!ok) {
        // Only an error status is wrapped in a Response (to read its detail): one with a
        // null-body status (204, 304) and a body throws, and the promise never settled.
        let response: Response;
        try {
          response = new Response(xhr.responseText, {
            status: xhr.status,
            headers: { 'Retry-After': xhr.getResponseHeader('Retry-After') ?? '' },
          });
        } catch {
          reject(new ApiClientError(`The server answered ${xhr.status}.`, xhr.status));
          return;
        }
        void extractErrorDetail(response.clone()).then((detail) => {
          noteWorkspaceMissing(workspace, xhr.status, detail);
          reject(new ApiClientError(detail, xhr.status, retryAfterSeconds(response)));
        });
        return;
      }
      if (xhr.status === 204 || !xhr.responseText) {
        resolve(undefined as T);
        return;
      }
      try {
        resolve(JSON.parse(xhr.responseText) as T);
      } catch {
        reject(new ApiClientError('API response was not valid JSON.'));
      }
    };
    xhr.onerror = () => {
      settle();
      reject(networkError('the connection was lost.'));
    };
    xhr.ontimeout = xhr.onabort = () => {
      settle();
      reject(cancelled());
    };
    signal?.addEventListener('abort', abort, { once: true });
    xhr.send(body);
  });
}

async function redirectedTo(response: Response): Promise<string | undefined> {
  try {
    const { redirected_to: address } = (await response.json()) as { redirected_to?: unknown };
    return typeof address === 'string' && address ? address : undefined;
  } catch {
    return undefined;
  }
}

export async function extractErrorDetail(response: Response): Promise<string> {
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    return `API returned HTTP ${response.status}.`;
  }

  if (payload && typeof payload === 'object' && 'detail' in payload) {
    const detail = (payload as { detail: unknown }).detail;

    if (typeof detail === 'string' && detail) {
      return detail;
    }

    // FastAPI's own request-validation errors (422) shape `detail` as an array
    // of {loc, msg, type} objects, distinct from this app's custom handlers,
    // which always return `detail` as a plain string.
    if (Array.isArray(detail) && detail.length > 0) {
      return detail
        .map((item) =>
          item && typeof item === 'object' && 'msg' in item
            ? String((item as { msg: unknown }).msg)
            : JSON.stringify(item),
        )
        .join('; ');
    }
  }

  return `API returned HTTP ${response.status}.`;
}

// Question-answering and upload both run a full ingest/generation pipeline that
// routinely takes 70+ seconds; health/config use the short DEFAULT_TIMEOUT_MS.
const LONG_RUNNING_TIMEOUT_MS = 120_000;

// An upload's budget grows with its size: a fixed 120 s cut off a 50 MB file on any link
// slower than ~3.5 Mbit/s, and Retry failed the same way. 256 KiB/s (~2 Mbit/s) on top
// of the base, capped at 30 minutes.
const UPLOAD_MIN_BYTES_PER_SECOND = 256 * 1024;
const UPLOAD_MAX_TIMEOUT_MS = 30 * 60_000;

// A file downloaded whole (an original, a corpus backup). Without a limit a stalled
// export left "Download a backup" disabled until the page was reloaded.
const DOWNLOAD_TIMEOUT_MS = 10 * 60_000;

/** GET ``path`` as a Blob within DOWNLOAD_TIMEOUT_MS, the body read included. The
 *  caller's ``signal`` cancels it too (closing the viewer stops a 50 MB PDF download). */
async function downloadBlob(
  path: string,
  signal?: AbortSignal,
  workspace: string = getWorkspace(),
): Promise<{ response: Response; blob: Blob }> {
  const limit = deadline(DOWNLOAD_TIMEOUT_MS, signal);
  try {
    let response: Response;
    try {
      response = await fetch(`${BASE_URL}${path}`, {
        headers: authHeaders(workspace),
        signal: limit.signal,
      });
    } catch (err) {
      if (limit.signal.aborted) throw cancelledError(signal);
      throw networkError((err as Error).message);
    }
    if (!response.ok) {
      const detail = await extractErrorDetail(response);
      noteWorkspaceMissing(workspace, response.status, detail);
      throw new ApiClientError(detail, response.status);
    }
    try {
      return { response, blob: await response.blob() };
    } catch {
      throw new ApiClientError('The download was interrupted or timed out.');
    }
  } finally {
    limit.dispose();
  }
}

export function uploadTimeoutMs(sizeBytes: number): number {
  const transferMs = (sizeBytes / UPLOAD_MIN_BYTES_PER_SECOND) * 1000;
  return Math.min(LONG_RUNNING_TIMEOUT_MS + Math.ceil(transferMs), UPLOAD_MAX_TIMEOUT_MS);
}

// A streamed answer can stay silent for a long stretch legitimately — rerank before
// the first frame (measured 46-74s on CPU), prefill before the first token, the
// unstreamed citation retry — so this bounds *silence*, re-armed on every chunk, not
// the whole answer. A fixed cap on the whole stream cut off default-config answers
// that measured 102-122s end to end while they were still streaming.
const STREAM_IDLE_TIMEOUT_MS = 180_000;

// Background ingest job polling: starts at 1s, backs off to 5s. With 2 ingest workers
// a large drop queues most jobs, and a flat 1s interval polled each of them every
// second for the whole wait.
const JOB_POLL_INITIAL_MS = 1_000;
const JOB_POLL_MAX_MS = 5_000;
// Consecutive transient failures (network blip, 5xx) tolerated before the upload is
// reported failed — the job keeps running server-side regardless, so one dropped poll
// used to show "failed" for a file that then appeared indexed.
const JOB_POLL_MAX_TRANSIENT_FAILURES = 3;

// A drop of many files polled each job on its own: 500 queued jobs were ~100 requests
// a second. With two or more jobs watched in a workspace, their polls share one read
// of the workspace's active jobs (GET /documents/jobs) per JOB_SNAPSHOT_MAX_AGE_MS; only
// a job missing from it (finished, or one the server doesn't list) is read on its own.
const JOB_SNAPSHOT_MAX_AGE_MS = 900;
const watchedJobs = new Map<string, number>();
const jobSnapshots = new Map<
  string,
  { at: number; jobs: Promise<Map<string, DocumentJobStatusResponse> | null> }
>();

function activeJobSnapshot(workspace: string | undefined): Promise<Map<string, DocumentJobStatusResponse> | null> {
  const key = workspace ?? '';
  const now = Date.now();
  const cached = jobSnapshots.get(key);
  if (cached && now - cached.at < JOB_SNAPSHOT_MAX_AGE_MS) return cached.jobs;
  // Never aborted by one job's signal: other jobs share the read. A failed read is
  // null, and each job then reads its own status as before.
  const jobs = request<DocumentJobListResponse>('/documents/jobs', { workspace }).then(
    (list) => new Map(list.jobs.map((job) => [job.job_id, job])),
    () => null,
  );
  jobSnapshots.set(key, { at: now, jobs });
  return jobs;
}

function isTransientPollError(err: unknown): boolean {
  if (!(err instanceof ApiClientError)) return false;
  return err.statusCode === undefined || err.statusCode >= 500;
}

export function questionRequestBody(
  question: string,
  llmProvider?: LlmProvider,
  overrides?: QuestionOverrides,
  filenames?: string[],
  history?: HistoryMessage[],
  options?: QuestionOptions,
): Record<string, unknown> {
  // Only include a field when it's set, so an unset value exercises the backend's
  // `| None` default (base provider/settings) rather than pinning a value.
  const body: Record<string, unknown> = { question };
  if (llmProvider) body.llm_provider = llmProvider;
  if (overrides?.rerankTopK != null) body.rerank_top_k = overrides.rerankTopK;
  if (overrides?.maxContextChunks != null) body.max_context_chunks = overrides.maxContextChunks;
  if (overrides?.llmTemperature != null) body.llm_temperature = overrides.llmTemperature;
  if (filenames && filenames.length > 0) body.filenames = filenames;
  if (history && history.length > 0) body.history = history;
  if (options?.tags && options.tags.length > 0) body.tags = options.tags;
  if (options?.workspaces && options.workspaces.length > 1) body.workspaces = options.workspaces;
  if (options?.bypassCache) body.use_cache = false;
  Object.assign(body, narrowingBody(options?.narrowing));
  const answerFormat = options?.answerFormat ?? overrides?.answerFormat;
  if (answerFormat) body.answer_format = answerFormat;
  const answerLanguage = options?.answerLanguage ?? overrides?.answerLanguage;
  if (answerLanguage) body.answer_language = answerLanguage;
  if (overrides?.passagesOnly) body.passages_only = true;
  if (overrides?.strongMatchesOnly) body.strong_matches_only = true;
  return body;
}

/** The narrowing fields that are set, as the server names them (questions and search). */
export function narrowingBody(narrowing: PassageNarrowing | undefined): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  if (!narrowing) return body;
  if (narrowing.page_min != null) body.page_min = narrowing.page_min;
  if (narrowing.page_max != null) body.page_max = narrowing.page_max;
  if (narrowing.section) body.section = narrowing.section;
  if (narrowing.exclude_filenames && narrowing.exclude_filenames.length > 0) {
    body.exclude_filenames = narrowing.exclude_filenames;
  }
  if (narrowing.chunk_ids && narrowing.chunk_ids.length > 0) body.chunk_ids = narrowing.chunk_ids;
  if (narrowing.exclude_chunk_ids && narrowing.exclude_chunk_ids.length > 0) {
    body.exclude_chunk_ids = narrowing.exclude_chunk_ids;
  }
  if (narrowing.uploaded_after != null) body.uploaded_after = narrowing.uploaded_after;
  if (narrowing.uploaded_before != null) body.uploaded_before = narrowing.uploaded_before;
  return body;
}

function summaryRequestBody(
  task: DocumentTask,
  llmProvider?: LlmProvider,
  overrides?: QuestionOverrides,
  options?: QuestionOptions,
): Record<string, unknown> {
  // Only what a summary uses: retrieval overrides, scope and history don't apply to it.
  const body: Record<string, unknown> = { mode: task.mode, filenames: task.filenames };
  if (task.instruction) body.instruction = task.instruction;
  if (task.pageMin !== undefined) body.page_min = task.pageMin;
  if (task.pageMax !== undefined) body.page_max = task.pageMax;
  if (llmProvider) body.llm_provider = llmProvider;
  if (overrides?.llmTemperature != null) body.llm_temperature = overrides.llmTemperature;
  if (options?.bypassCache) body.use_cache = false;
  return body;
}

/** A page of GET /documents/{filename}/content. */
export interface ContentPage {
  /** Read in this workspace (a passage cited from another); the one in use when absent. */
  workspace?: string;
  around?: string;
  radius?: number;
  start?: number;
  end?: number;
}

export interface QuestionStreamHandlers {
  // Which pipeline stage the server just started, before any token exists. Retrieval
  // can run for tens of seconds on a whole-corpus question, so this is the difference
  // between a progress indicator and a frozen one.
  // `progress`: step of steps through a multi-step stage (a summary's parts).
  // `reading`: the prompt the model is about to read — its size, and how long the
  // local model should take to read it (etaMs, once the server has measured it).
  onStage?: (
    stage: string,
    progress?: { step: number; steps: number },
    reading?: { promptTokens?: number; etaMs?: number },
  ) => void;
  onSources?: (sources: CitationResponse[], traceId: string | null) => void;
  onDelta?: (text: string) => void;
  // Suggested next questions, after `done` (FOLLOWUPS_ENABLED on the server).
  onFollowups?: (questions: string[]) => void;
  onDone?: (
    answer: string,
    sources: CitationResponse[],
    timings: TimingsResponse | null,
    traceId: string | null,
    cached?: boolean,
    grounding?: {
      answerStatus?: AnswerStatus;
      topRerankScore?: number | null;
      /** The relevance bar the answer was given under. */
      rerankMinScore?: number;
      /** No passage cleared the server's bar: answered from the closest ones. */
      weakMatches?: boolean;
      truncated?: boolean;
      /** A Continue added nothing (empty, or only what the answer already said). */
      nothingAdded?: boolean;
      /** The provider cut the prompt to fit its window (its grounding rules first). */
      promptCut?: boolean;
      /** The model cited nothing; the citations were matched to its sentences. */
      autoCited?: boolean;
      /** Picked passages the answer went without (no room in the prompt). */
      passagesLeftOut?: number;
      /** Citing sentences no cited passage supports; stating a number none contains. */
      unsupportedClaims?: number;
      unsupportedNumbers?: number;
      /** A follow-up's rewrite: what was searched for. */
      searchedAs?: string;
      /** Sentences its cited passages don't back (ANSWER_SELF_CHECK). */
      flaggedSentences?: FlaggedSentence[];
      /** The server's self-check ran over every sentence (``verification`` was sent),
       *  flagged or not. */
      selfChecked?: boolean;
      /** Summaries only: passages read, of the passages the documents hold. */
      coverage?: SummaryCoverage;
      /** Tokens the provider reported for this answer; absent when it reported none. */
      usage?: UsageResponse | null;
    },
  ) => void;
}

/** A sentence of an answer that its cited passages don't back. */
export interface FlaggedSentence {
  sentence: string;
  /** unsupported, or numbers_differ (with the numbers the passages lack). */
  status: string;
  missingNumbers?: string[];
}

/** The sentences a self-check flagged (``verification``), in answer order. */
export function flaggedFrom(checks: AnswerCheckResponse[] | undefined): FlaggedSentence[] {
  if (!Array.isArray(checks)) return [];
  return checks
    .filter((check) => check.status === 'unsupported' || check.status === 'numbers_differ')
    .map((check) => ({
      sentence: check.sentence,
      status: check.status,
      ...(check.missing_numbers?.length ? { missingNumbers: check.missing_numbers } : {}),
    }));
}

export const api = {
  health: (signal?: AbortSignal) => request<HealthResponse>('/health', { signal }),

  // Open, and 503 with the same body when degraded: that body is the answer here (an
  // index built for another embedding setup), so it is read whatever the status.
  readiness: async (signal?: AbortSignal): Promise<ReadinessResponse> => {
    // Its own fetch (a 503 carries the body to read), with the same timeout as every
    // other request: without one, a server that accepted the connection and never
    // answered left the readiness check, and the notices it drives, pending for good.
    const limit = deadline(DEFAULT_TIMEOUT_MS, signal);
    try {
      let response: Response;
      try {
        response = await fetch(`${BASE_URL}/health/ready`, { signal: limit.signal });
      } catch (err) {
        if (limit.signal.aborted) {
          throw cancelledError(signal);
        }
        throw networkError((err as Error).message);
      }
      if (!response.ok && response.status !== 503) {
        throw new ApiClientError(await extractErrorDetail(response), response.status);
      }
      try {
        return (await response.json()) as ReadinessResponse;
      } catch {
        throw new ApiClientError('API response was not valid JSON.');
      }
    } finally {
      limit.dispose();
    }
  },

  // Neither depends on a workspace, so neither names one: a remembered workspace deleted
  // since would 404 /access (it resolves the request's workspace), which read as an
  // older server and granted full access.
  config: (signal?: AbortSignal) =>
    request<PublicConfigResponse>('/config', { signal, workspace: '' }),

  // Which key this browser holds: "read" hides what the server would refuse (403).
  access: (signal?: AbortSignal) => request<AccessResponse>('/access', { signal, workspace: '' }),

  // What a key not yet saved unlocks (Settings → Test key): 401 for a wrong one.
  accessWithKey: (key: string, signal?: AbortSignal) =>
    request<AccessResponse>('/access', { signal, workspace: '', headers: { 'X-API-Key': key } }),

  // Recorded answer ratings, newest first (full key; 404 when feedback is off).
  listFeedback: (limit = 200, signal?: AbortSignal) =>
    request<FeedbackListResponse>(`/feedback?limit=${limit}`, { signal }),

  // Restores a backup zip from exportCorpus: each document is re-indexed as a job.
  // With ``background``, every document is queued as room frees (none deferred) and the
  // response carries an import id to follow in the import list.
  importBackup: (file: File, signal?: AbortSignal, workspace?: string, background = false) => {
    const form = new FormData();
    form.append('file', file);
    if (background) form.append('background', 'true');
    return request<ImportResponse>('/import', {
      method: 'POST',
      body: form,
      // Scaled to the zip like an upload: a backup is often far larger than one
      // document, and a fixed two minutes failed big restores on a slow link.
      timeoutMs: uploadTimeoutMs(file.size),
      signal,
      workspace,
    });
  },

  // The exact uploaded bytes (RAW_DOCUMENT_DIR on). Fetched, not linked: a plain link
  // can't carry the X-API-Key header.
  getDocumentOriginal: async (filename: string, signal?: AbortSignal, workspace?: string): Promise<Blob> =>
    (await downloadBlob(`/documents/${documentPath(filename)}/original`, signal, workspace)).blob,

  // `workspace` on the corpus calls below: the workspace the operation was started in
  // (see authHeaders); the one in use when absent.
  // null: the listing is the one last returned for this workspace (a 304 to its ETag).
  // The listing's ETag is remembered only once the caller applied it (rememberListing):
  // one whose body never arrived, or that was dropped, must not turn the next into a 304.
  listDocuments: async (signal?: AbortSignal, workspace?: string): Promise<DocumentListResponse | null> => {
    const space = workspace ?? getWorkspace();
    const known = listingTags.get(space);
    let tag: string | null = null;
    try {
      const listing = await request<DocumentListResponse>('/documents', {
        signal,
        workspace: space,
        ...(known ? { headers: { 'If-None-Match': known } } : {}),
        onResponse: (response) => {
          tag = response.headers?.get?.('ETag') ?? null;
        },
      });
      if (tag) receivedTags.set(listing, tag);
      return listing;
    } catch (err) {
      if (err instanceof ApiClientError && err.statusCode === 304) return null;
      throw err;
    }
  },

  // `tags` (optional) replace the document's tags; giving any re-indexes the same bytes.
  // ``onSent``: told the bytes sent as a large file goes up.
  uploadDocument: (
    file: File,
    signal?: AbortSignal,
    workspace?: string,
    tags?: string[],
    onSent?: (sent: number, total: number) => void,
  ) => {
    const form = new FormData();
    // Do NOT set Content-Type manually — the browser sets the multipart boundary.
    form.append('file', file);
    for (const tag of tags ?? []) form.append('tags', tag);
    if (onSent && file.size >= UPLOAD_PROGRESS_MIN_BYTES) {
      return sendWithProgress<DocumentJobAcceptedResponse>('/documents', form, {
        timeoutMs: uploadTimeoutMs(file.size),
        signal,
        workspace,
        onSent,
      });
    }
    return request<DocumentJobAcceptedResponse>('/documents', {
      method: 'POST',
      body: form,
      timeoutMs: uploadTimeoutMs(file.size),
      signal,
      workspace,
    });
  },

  // A text as a new document: 409 when one of that name is indexed already.
  addNewDocument: (name: string, text: string, tags: string[], workspace?: string) => {
    const form = new FormData();
    form.append('file', new File([text], name.split('/').pop() ?? name, { type: 'text/markdown' }));
    form.append('name', name);
    form.append('if_absent', 'true');
    for (const tag of tags) form.append('tags', tag);
    return request<DocumentJobAcceptedResponse>('/documents', { method: 'POST', body: form, workspace });
  },

  // How a file would be indexed (its sections and first passages), indexing nothing.
  previewDocument: (file: File, signal?: AbortSignal, workspace?: string) => {
    const form = new FormData();
    form.append('file', file);
    return request<DocumentPreviewResponse>('/documents/preview', {
      method: 'POST',
      body: form,
      timeoutMs: uploadTimeoutMs(file.size),
      signal,
      workspace,
    });
  },

  // Workspaces besides the default (GET answers {enabled: false} when they are off).
  listWorkspaces: (signal?: AbortSignal) =>
    request<WorkspaceListResponse>('/workspaces', { signal }),

  createWorkspace: (name: string) =>
    request<{ name: string }>('/workspaces', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({ name }),
    }),

  // Shared answers (SHARES_ENABLED): a frozen copy opened by link (#s=<id>) with a key
  // that may use its workspace.
  createShare: (body: ShareCreateRequest) =>
    request<ShareSummaryResponse>('/shares', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
    }),

  listShares: (mine = false, signal?: AbortSignal) =>
    request<ShareListResponse>(`/shares${mine ? '?mine=true' : ''}`, { signal }),

  // From any workspace: a share is found by its id alone.
  readShare: (id: string, signal?: AbortSignal) =>
    request<SharedConversationResponse>(`/shares/${encodeURIComponent(id)}`, {
      signal,
      workspace: '',
    }),

  deleteShare: (id: string) =>
    request<void>(`/shares/${encodeURIComponent(id)}`, { method: 'DELETE', workspace: '' }),

  // Questions the server asks again on its own (SCHEDULED_QUESTIONS_ENABLED).
  schedules: (signal?: AbortSignal) => request<ScheduleListResponse>('/schedules', { signal }),

  createSchedule: (body: ScheduleCreateRequest) =>
    request<ScheduleResponse>('/schedules', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
    }),

  runSchedule: (id: string) =>
    request<ScheduleResponse>(`/schedules/${encodeURIComponent(id)}/run`, { method: 'POST' }),

  deleteSchedule: (id: string) =>
    request<void>(`/schedules/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  // Only an empty one (409 while it holds documents).
  deleteWorkspace: (name: string) =>
    request<{ name: string }>(`/workspaces/${encodeURIComponent(name)}`, { method: 'DELETE' }),

  // The server fetches the URL's document and indexes it like an upload (URL_INGEST_ENABLED);
  // poll the job the same way. 400 names why a URL can't be fetched.
  // The server answers once it has fetched the document (up to URL_INGEST_TIMEOUT_SECONDS,
  // 30 s by default): the 15 s default reported a fetch still running as failed.
  uploadFromUrl: (url: string, signal?: AbortSignal, workspace?: string, tags?: string[]) =>
    request<DocumentJobAcceptedResponse>('/documents/from-url', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(tags && tags.length > 0 ? { url, tags } : { url }),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // Re-chunks and re-embeds a document from its stored original; poll the job like an
  // upload's. 409 when the server keeps no originals, 404 when this one has none.
  reindexDocument: (filename: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobAcceptedResponse>(`/documents/${documentPath(filename)}/reindex`, {
      method: 'POST',
      signal,
      workspace,
    }),

  // Indexed again under the new name, the old one deleted last; the job names the new one.
  renameDocument: (filename: string, newName: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobAcceptedResponse>(`/documents/${documentPath(filename)}/rename`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({ new_name: newName }),
      signal,
      workspace,
    }),

  // Stops an ingest job that is still queued or hasn't written to the index yet (409 once
  // it has: point ids are deterministic, so a half-written document can't be rolled
  // back). The job then ends `failed` with `cancelled: true`; keep polling to see it.
  cancelDocumentJob: (jobId: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobStatusResponse>(`/documents/jobs/${encodeURIComponent(jobId)}`, {
      method: 'DELETE',
      signal,
      workspace,
    }),

  // Runs a failed job again as it was asked for (a URL fetched again, a re-index);
  // 409 for an upload, whose bytes weren't kept.
  retryDocumentJob: (jobId: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobAcceptedResponse>(`/documents/jobs/${encodeURIComponent(jobId)}/retry`, {
      method: 'POST',
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // How often a fetched document is checked again: minutes, 0 = never, null = the
  // server's interval.
  setRefreshInterval: (
    filename: string,
    refreshMinutes: number | null,
    signal?: AbortSignal,
    workspace?: string,
  ) =>
    request<DocumentRefreshSettingsResponse>(
      `/documents/${documentPath(filename)}/refresh-settings`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: toJson({ refresh_minutes: refreshMinutes }),
        signal,
        workspace,
      },
    ),

  // Re-indexes every document chunked by an older chunker that has a stored original.
  reindexStaleDocuments: (signal?: AbortSignal, workspace?: string) =>
    // Long: it lists every document's chunker version before answering. With 15 s a slow
    // server finished the work after the client had already reported a failure.
    request<DocumentReindexAllResponse>('/documents/reindex', {
      method: 'POST',
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // Replaces a document's tags (an empty list clears them). Payload-only on the server.
  setDocumentTags: (filename: string, tags: string[], signal?: AbortSignal, workspace?: string) =>
    request<DocumentTagsResponse>(`/documents/${documentPath(filename)}/tags`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({ tags }),
      // Rewrites the payload of every passage of the document.
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // The whole-corpus backup zip (manifest, stored originals, feedback). Needs the full
  // API key when one is set. Returns the file and the name the server suggested.
  exportCorpus: async (signal?: AbortSignal): Promise<{ blob: Blob; filename: string }> => {
    // With each document's kept earlier versions, when the server keeps any
    // (RAW_DOCUMENT_VERSIONS): a restore puts the history back too.
    const { response, blob } = await downloadBlob('/export?include_versions=true', signal);
    const disposition = response.headers.get('Content-Disposition') ?? '';
    const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? 'docrag-export.zip';
    return { blob, filename };
  },

  deleteDocument: (filename: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentDeleteResponse>(`/documents/${documentPath(filename)}`, {
      method: 'DELETE',
      // A big document's points (and its stored original) take a while: a retry after a
      // client-side timeout met a 404 for a delete that had gone through.
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // Reconstructs a document from its stored chunks (ordinal order) for the source
  // viewer (getDocumentOriginal serves the uploaded bytes themselves).
  // With no page, the whole document; `around` + `radius` for the chunks either side
  // of a cited one, or `start`/`end` (1-based ordinals, inclusive) for a range.
  // A document's sections and page starts (no text), for the viewer's contents.
  documentOutline: (filename: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentOutlineResponse>(`/documents/${documentPath(filename)}/outline`, {
      signal,
      // The viewer's own workspace, for a document cited from another ("Also search").
      workspace,
    }),

  getDocumentContent: (filename: string, signal?: AbortSignal, page: ContentPage = {}) => {
    const query = new URLSearchParams();
    if (page.around !== undefined) query.set('around', page.around);
    if (page.radius !== undefined) query.set('radius', String(page.radius));
    if (page.start !== undefined) query.set('start', String(page.start));
    if (page.end !== undefined) query.set('end', String(page.end));
    // Not query.size: Safari before 17 lacks it, and the page window was dropped there
    // (the whole document, up to 2000 passages, was asked for instead).
    const encoded = query.toString();
    const suffix = encoded ? `?${encoded}` : '';
    return request<DocumentContentResponse>(
      `/documents/${documentPath(filename)}/content${suffix}`,
      // A whole document (up to 2000 passages) on a busy server ran past 15 s.
      { signal, workspace: page.workspace, timeoutMs: LONG_RUNNING_TIMEOUT_MS },
    );
  },

  // Queued and running indexing jobs in this workspace, whoever started them (the
  // watched folder, a restore, another tab).
  listActiveJobs: (signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobListResponse>('/documents/jobs', { signal, workspace }),

  // Finished jobs the server still keeps, newest first: everything, or only failures.
  listFinishedJobs: (failedOnly: boolean, signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobListResponse>(
      `/documents/jobs?state=${failedOnly ? 'failed' : 'recent'}&limit=50`,
      { signal, workspace },
    ),

  // The watched folder (WATCH_DIR) as of its last pass; 404 when none is watched.
  watchStatus: (signal?: AbortSignal) =>
    request<WatchStatusResponse>('/watch', { signal, workspace: '' }),

  // Runs the watcher's next pass now (full key).
  watchScan: () =>
    request<WatchStatusResponse>('/watch/scan', { method: 'POST', workspace: '' }),

  // Fetches a URL-ingested document again: a job to poll, or `unchanged` (304).
  // `acceptRedirect`: take the page its address now leads to (a 409 said which).
  refreshDocument: (
    filename: string,
    signal?: AbortSignal,
    workspace?: string,
    acceptRedirect = false,
  ) =>
    request<DocumentJobAcceptedResponse | DocumentRefreshResponse>(
      `/documents/${documentPath(filename)}/refresh`,
      {
        method: 'POST',
        ...(acceptRedirect
          ? {
              headers: { 'Content-Type': 'application/json' },
              body: toJson({ accept_redirect: true }),
            }
          : {}),
        timeoutMs: LONG_RUNNING_TIMEOUT_MS,
        signal,
        workspace,
      },
    ),

  // Ranked passages without an answer: works with no LLM reachable. 429 when the server
  // is answering its maximum number of questions (it shares their slots).
  searchPassages: (body: SearchRequest, signal?: AbortSignal, workspace?: string) =>
    request<SearchResponse>('/search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      ...(workspace !== undefined ? { workspace } : {}),
    }),

  // A saved answer against the documents now: its cited passages still there, each
  // sentence still backed (no LLM; one question slot).
  recheckAnswer: (body: RecheckRequest, signal?: AbortSignal, workspace?: string) =>
    request<RecheckResponse>('/questions/recheck', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      ...(workspace !== undefined ? { workspace } : {}),
    }),

  submitFeedback: (body: FeedbackRequest, signal?: AbortSignal) =>
    request<FeedbackResponse>('/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      signal,
    }),

  // Trace detail is fetched lazily — only when a debug drawer is actually opened —
  // since the full prompt + candidate list can be tens of KB per question and most
  // turns are never inspected.
  // `workspace`: the one the trace was recorded in, when not the one in use — a trace
  // is read only from its own workspace.
  getTrace: (traceId: string, signal?: AbortSignal, workspace?: string) =>
    request<TraceDetailResponse>(`/traces/${encodeURIComponent(traceId)}`, { signal, workspace }),

  // Lists recent query traces (newest first) for the trace history browser.
  listTraces: (signal?: AbortSignal, answerStatuses: readonly string[] = []) =>
    request<TraceListResponse>(
      answerStatuses.length > 0
        ? `/traces?${answerStatuses.map((status) => `answer_status=${encodeURIComponent(status)}`).join('&')}`
        : '/traces',
      { signal },
    ),

  // Every trace of this workspace as JSON Lines (full key): all archived ones with
  // TRACE_STORE_PATH, else the ones the server still holds in memory.
  exportTraces: async (signal?: AbortSignal): Promise<{ blob: Blob; filename: string }> => {
    const { response, blob } = await downloadBlob('/traces/export', signal);
    const disposition = response.headers.get('Content-Disposition') ?? '';
    const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? 'docrag-traces.jsonl';
    return { blob, filename };
  },

  // Every logged question and summary, newest first (QUERY_LOG_ENABLED; full key; 404
  // when the log is off). The Asked questions panel picks the unanswered ones out;
  // `filename` keeps those drawn from one document.
  listQueryLog: (limit = 500, signal?: AbortSignal, uncovered = false, filename?: string) =>
    request<QueryLogResponse>(
      `/query-log?limit=${limit}${uncovered ? '&uncovered=true' : ''}${
        filename ? `&filename=${encodeURIComponent(filename)}` : ''
      }`,
      { signal },
    ),

  // The latest unanswered questions searched again now (retrieval only, no LLM call).
  recheckUnanswered: (limit = 20, signal?: AbortSignal) =>
    request<QueryRecheckResponse>(`/query-log/recheck?limit=${limit}`, {
      method: 'POST',
      signal,
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
    }),

  // Best rerank scores of answered against unanswered traced questions.
  // POST /admin/calibrate: the suggested bar worked out again on the server (same
  // labels) and, with apply, made this workspace's own (full key).
  calibrate: (body: { apply: boolean; labels: 'model' | 'feedback' }, signal?: AbortSignal) =>
    request<ScoreReportResponse>('/admin/calibrate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      signal,
    }),

  scoreReport: (signal?: AbortSignal, labels: 'model' | 'feedback' = 'model') =>
    request<ScoreReportResponse>(
      labels === 'feedback' ? '/traces/score-report?labels=feedback' : '/traces/score-report',
      { signal },
    ),

  // The latest traced questions searched again under a proposed bar: how many would be
  // answered (no answer written, nothing stored).
  traceWhatIf: (body: TraceWhatIfRequest, signal?: AbortSignal) =>
    request<TraceWhatIfResponse>('/traces/what-if', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
    }),

  // A traced question searched again under other ranking settings (no answer written).
  rerunTrace: (traceId: string, settings: TraceRerunRequest, signal?: AbortSignal) =>
    request<TraceRerunResponse>(`/traces/${encodeURIComponent(traceId)}/rerun`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(settings),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
    }),

  // A workspace's own relevance settings ("default" for the default workspace).
  workspaceSettings: (name: string, signal?: AbortSignal) =>
    request<WorkspaceSettingsResponse>(`/workspaces/${encodeURIComponent(name)}/settings`, {
      signal,
    }),

  putWorkspaceSettings: (name: string, settings: WorkspaceSettingsRequest) =>
    request<WorkspaceSettingsResponse>(`/workspaces/${encodeURIComponent(name)}/settings`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(settings),
    }),

  // A workspace's word list ("PTO" means "annual leave"), replaced whole.
  glossary: (name: string, signal?: AbortSignal) =>
    request<GlossaryResponse>(`/workspaces/${encodeURIComponent(name)}/glossary`, { signal }),

  putGlossary: (name: string, entries: GlossaryItem[]) =>
    request<GlossaryResponse>(`/workspaces/${encodeURIComponent(name)}/glossary`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({ entries } satisfies GlossaryRequest),
    }),

  // The chat history kept on the server (CHAT_HISTORY_ENABLED). One history for every
  // workspace: sent without the one in use.
  chatChanges: (since: number) =>
    request<ChatChangesResponse>(`/chats?since=${since}`, { workspace: '', timeoutMs: CHATS_TIMEOUT_MS }),

  readChat: (id: string) =>
    request<ChatRecordResponse>(`/chats/${encodeURIComponent(id)}`, {
      workspace: '',
      timeoutMs: CHATS_TIMEOUT_MS,
    }),

  saveChat: (id: string, baseRevision: number, conversation: object) =>
    request<ChatRevisionResponse>(`/chats/${encodeURIComponent(id)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({
        base_revision: baseRevision,
        conversation: conversation as Record<string, unknown>,
      } satisfies ChatSaveRequest),
      workspace: '',
      timeoutMs: CHATS_TIMEOUT_MS,
    }),

  deleteChat: (id: string, at: number) =>
    request<ChatRevisionResponse>(`/chats/${encodeURIComponent(id)}?at=${at}`, {
      method: 'DELETE',
      workspace: '',
    }),

  // This workspace's cached answers, and clearing them.
  answerCache: (signal?: AbortSignal) => request<AnswerCacheResponse>('/answer-cache', { signal }),

  clearAnswerCache: () => request<{ removed: number }>('/answer-cache', { method: 'DELETE' }),

  // BACKUP_DIR's backups of this workspace (404 when scheduled backups are off).
  listBackups: (signal?: AbortSignal) => request<BackupListResponse>('/backups', { signal }),

  runBackup: () => request<{ workspace: string }>('/backups/run', { method: 'POST' }),

  verifyStoredBackup: (name: string, signal?: AbortSignal) =>
    request<BackupCheckResponse>(`/backups/${encodeURIComponent(name)}/verify`, {
      method: 'POST',
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
    }),

  // A stored backup downloaded (to keep it elsewhere), or deleted.
  downloadStoredBackup: async (name: string, signal?: AbortSignal): Promise<Blob> =>
    (await downloadBlob(`/backups/${encodeURIComponent(name)}`, signal)).blob,

  deleteStoredBackup: (name: string) =>
    request<{ name: string }>(`/backups/${encodeURIComponent(name)}`, { method: 'DELETE' }),

  // Any backup zip read through (checksums, and what a restore would do with it).
  verifyBackup: (file: File, signal?: AbortSignal) => {
    const form = new FormData();
    form.append('file', file);
    return request<BackupCheckResponse>('/backups/verify', {
      method: 'POST',
      body: form,
      timeoutMs: uploadTimeoutMs(file.size),
      signal,
    });
  },

  // The consistency report's findings put right — only the remedies asked for.
  repairConsistency: (remedies: ConsistencyRepairRequest) =>
    request<ConsistencyRepairResponse>('/admin/consistency/repair', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(remedies),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
    }),

  // ``only``: just these documents; ``dryRun``: what it would restore, nothing changed.
  restoreStoredBackup: (
    name: string,
    background = false,
    options: { only?: string[]; dryRun?: boolean } = {},
  ) => {
    const params = new URLSearchParams();
    if (background) params.set('background', 'true');
    if (options.dryRun) params.set('dry_run', 'true');
    for (const filename of options.only ?? []) params.append('only', filename);
    const query = params.toString();
    return request<ImportResponse>(`/backups/${encodeURIComponent(name)}/restore${query ? `?${query}` : ''}`, {
      method: 'POST',
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
    });
  },

  // A restore rehearsed: ``sample`` of its documents parsed and chunked, nothing indexed.
  drillBackup: (name: string, sample = 20) =>
    request<BackupDrillResponse>(`/backups/${encodeURIComponent(name)}/drill?sample=${sample}`, {
      method: 'POST',
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
    }),

  // How the index and the stored originals agree (a report; nothing changes).
  consistency: (signal?: AbortSignal) =>
    request<ConsistencyResponse>('/admin/consistency', { signal }),

  // Stored audit events, newest first (AUDIT_LOG_PATH; 404 when it is off).
  audit: (options: { event?: string; limit?: number } = {}, signal?: AbortSignal) => {
    const params = new URLSearchParams({ limit: String(options.limit ?? 100) });
    if (options.event) params.set('event', options.event);
    return request<AuditResponse>(`/admin/audit?${params.toString()}`, { signal });
  },

  // Every stored original with no document indexed again, in the background.
  rebuild: () =>
    request<RebuildResponse>('/admin/rebuild', { method: 'POST', timeoutMs: LONG_RUNNING_TIMEOUT_MS }),

  // One notification through NOTIFY_URL now (404 when notifications are off).
  notifyTest: () =>
    request<NotifyTestResponse>('/admin/notify-test', { method: 'POST', timeoutMs: LONG_RUNNING_TIMEOUT_MS }),

  // The whole server (every workspace, with index snapshots) as one file, written in
  // the background: the plain GET held the request open for the whole pack and a
  // proxy's timeout cut big servers off. Followed with backgroundImport, downloaded
  // with migrateExportDownload, then removed with migrateExportForget.
  migrateExportStart: (
    options: { includeShares?: boolean; includeAudit?: boolean; includeChats?: boolean } = {},
  ) => {
    const params = new URLSearchParams();
    if (options.includeShares) params.set('include_shares', 'true');
    if (options.includeAudit) params.set('include_audit', 'true');
    if (options.includeChats) params.set('include_chats', 'true');
    const query = params.toString();
    return request<MigrateExportStartedResponse>(`/admin/migrate/export${query ? `?${query}` : ''}`, {
      method: 'POST',
      workspace: '',
    });
  },

  migrateExportDownload: async (
    importId: string,
    signal?: AbortSignal,
  ): Promise<{ blob: Blob; filename: string }> => {
    const { response, blob } = await downloadBlob(
      `/admin/migrate/export/${encodeURIComponent(importId)}`,
      signal,
      '',
    );
    const disposition = response.headers.get('Content-Disposition') ?? '';
    const filename = /filename="([^"]+)"/.exec(disposition)?.[1] ?? 'docrag-migrate.zip';
    return { blob, filename };
  },

  migrateExportForget: (importId: string) =>
    request<void>(`/admin/migrate/export/${encodeURIComponent(importId)}`, {
      method: 'DELETE',
      workspace: '',
    }),

  migrateImport: (file: File, signal?: AbortSignal) => {
    const form = new FormData();
    form.append('file', file);
    return request<MigrateImportResponse>('/admin/migrate/import', {
      method: 'POST',
      body: form,
      timeoutMs: uploadTimeoutMs(file.size),
      signal,
      // Every workspace: followed from the default one's imports.
      workspace: '',
    });
  },

  // Risky settings: backups with nothing in them, a full disk, a memory budget the
  // models and the ingest backlog can exceed, an open server.
  doctor: (signal?: AbortSignal) => request<DoctorResponse>('/admin/doctor', { signal }),

  // A zip of documents, each indexed as its own.
  uploadArchive: (
    file: File,
    tags?: string[],
    signal?: AbortSignal,
    workspace?: string,
    options: { keepPaths?: boolean; background?: boolean } = {},
  ) => {
    const form = new FormData();
    form.append('file', file);
    for (const tag of tags ?? []) form.append('tags', tag);
    if (options.keepPaths) form.append('keep_paths', 'true');
    if (options.background) form.append('background', 'true');
    return request<ArchiveUploadResponse>('/documents/archive', {
      method: 'POST',
      body: form,
      timeoutMs: uploadTimeoutMs(file.size),
      signal,
      workspace,
    });
  },

  // Zips and backups imported in the background, newest first, and one stopped.
  backgroundImport: (id: string, signal?: AbortSignal, workspace?: string) =>
    request<BackgroundImportResponse>(`/documents/imports/${encodeURIComponent(id)}`, {
      signal,
      workspace,
    }),

  listBackgroundImports: (signal?: AbortSignal, workspace?: string) =>
    request<BackgroundImportListResponse>('/documents/imports', { signal, workspace }),

  cancelBackgroundImport: (id: string, workspace?: string) =>
    request<BackgroundImportResponse>(`/documents/imports/${encodeURIComponent(id)}`, {
      method: 'DELETE',
      workspace,
    }),

  // This workspace's sitemap imports, newest first, and one stopped before its next page.
  listSitemapImports: (signal?: AbortSignal, workspace?: string) =>
    request<SitemapImportListResponse>('/documents/sitemap-imports', { signal, workspace }),

  cancelSitemapImport: (id: string, workspace?: string) =>
    request<SitemapImportResponse>(`/documents/sitemap-imports/${encodeURIComponent(id)}`, {
      method: 'DELETE',
      workspace,
    }),

  // A batch of questions answered in the background, read as it goes, and stopped.
  // ``workspace``: the one the batch was started in (a batch is found only there).
  startBatch: (questions: string[], filenames?: string[], workspace?: string) =>
    request<BatchJobStartedResponse>('/questions/batch/jobs', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(filenames && filenames.length > 0 ? { questions, filenames } : { questions }),
      workspace,
    }),
  batch: (batchId: string, signal?: AbortSignal, workspace?: string) =>
    request<BatchJobResponse>(`/questions/batch/jobs/${encodeURIComponent(batchId)}`, {
      signal,
      workspace,
    }),
  cancelBatch: (batchId: string, workspace?: string) =>
    request<BatchJobResponse>(`/questions/batch/jobs/${encodeURIComponent(batchId)}/cancel`, {
      method: 'POST',
      workspace,
    }),

  // Named fields read out of each document (EXTRACTION_ENABLED), in the background.
  startExtraction: (body: ExtractionRequest, workspace?: string) =>
    request<ExtractionStartedResponse>('/extractions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      workspace,
    }),
  extraction: (extractionId: string, signal?: AbortSignal, workspace?: string) =>
    request<ExtractionResponse>(`/extractions/${encodeURIComponent(extractionId)}`, {
      signal,
      workspace,
    }),
  cancelExtraction: (extractionId: string, workspace?: string) =>
    request<ExtractionResponse>(`/extractions/${encodeURIComponent(extractionId)}/cancel`, {
      method: 'POST',
      workspace,
    }),

  // Extractions kept as tables of the workspace (REGISTER_STORE_PATH).
  registers: (signal?: AbortSignal, workspace?: string) =>
    request<RegisterListResponse>('/registers', { signal, workspace }),
  createRegister: (body: RegisterCreateRequest, workspace?: string) =>
    request<RegisterResponse>('/registers', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      workspace,
    }),
  register: (id: string, query: URLSearchParams, signal?: AbortSignal, workspace?: string) =>
    request<RegisterRowsResponse>(`/registers/${encodeURIComponent(id)}?${query}`, { signal, workspace }),
  registerCsv: async (id: string, query: URLSearchParams, workspace?: string) =>
    (await downloadBlob(`/registers/${encodeURIComponent(id)}/csv?${query}`, undefined, workspace)).blob,
  runRegister: (id: string, workspace?: string) =>
    request<RegisterResponse>(`/registers/${encodeURIComponent(id)}/run`, { method: 'POST', workspace }),
  renameRegister: (id: string, name: string, workspace?: string) =>
    request<RegisterResponse>(`/registers/${encodeURIComponent(id)}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: toJson({ name }),
      workspace,
    }),
  deleteRegister: (id: string, workspace?: string) =>
    request<void>(`/registers/${encodeURIComponent(id)}`, { method: 'DELETE', workspace }),

  // Which of these files aren't indexed with exactly those bytes (a folder sent again).
  missingDocuments: async (documents: { name: string; sha256: string }[]) =>
    (
      await request<{ missing: string[] }>('/documents/missing', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: toJson({ documents }),
      })
    ).missing,

  // Each sentence of ``text`` against the documents (no model call).
  verifyText: (text: string, filenames?: string[], signal?: AbortSignal) =>
    request<VerifyResponse>('/questions/verify', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(filenames && filenames.length > 0 ? { text, filenames } : { text }),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
    }),

  // A zip of documents the server fetches, imported in the background (each member its
  // own document); followed under Imports.
  addArchiveFromUrl: (url: string, tags?: string[], workspace?: string) =>
    request<ArchiveUploadResponse>('/documents/archive-from-url', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(tags && tags.length > 0 ? { url, tags } : { url }),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      workspace,
    }),

  // A site's pages from its sitemap or feed, fetched in the background.
  addFromSitemap: (url: string, tags?: string[], signal?: AbortSignal, workspace?: string) =>
    request<SitemapIngestResponse>('/documents/from-sitemap', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(tags && tags.length > 0 ? { url, tags } : { url }),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      workspace,
    }),

  // What differs between two traces: settings, and candidates that moved.
  diffTraces: (traceId: string, otherId: string, signal?: AbortSignal) =>
    request<TraceDiffResponse>(
      `/traces/${encodeURIComponent(traceId)}/diff/${encodeURIComponent(otherId)}`,
      { signal },
    ),

  // Earlier originals of a document kept when it was replaced (RAW_DOCUMENT_VERSIONS).
  listDocumentVersions: (filename: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentVersionsResponse>(`/documents/${documentPath(filename)}/versions`, {
      signal,
      workspace,
    }),

  // A version's text section by section ("current": the original indexed now), to
  // compare two versions. Parsed on request: 429 while previews take the parse slots.
  getDocumentVersionText: (
    filename: string,
    version: string,
    signal?: AbortSignal,
    workspace?: string,
  ) =>
    request<DocumentVersionTextResponse>(
      `/documents/${documentPath(filename)}/versions/${encodeURIComponent(version)}/text`,
      // Both versions are read again from their originals: a long PDF takes minutes.
      { signal, workspace, timeoutMs: LONG_RUNNING_TIMEOUT_MS },
    ),

  // Puts an earlier version back: indexed like an upload of those bytes; poll the job.
  restoreDocumentVersion: (filename: string, version: string, signal?: AbortSignal, workspace?: string) =>
    request<DocumentJobAcceptedResponse>(
      `/documents/${documentPath(filename)}/versions/${encodeURIComponent(version)}/restore`,
      { method: 'POST', signal, workspace },
    ),

  // Uploads and ingests run in a background job (see api.uploadDocument) — this
  // polls the job status endpoint until it reaches a terminal state, so the caller
  // never has to hold one long-lived request open for a large document's ingest.
  pollDocumentJob: async (
    jobId: string,
    onProgress?: (status: DocumentJobStatusResponse) => void,
    signal?: AbortSignal,
    workspace?: string,
  ): Promise<DocumentJobStatusResponse> => {
    let intervalMs = JOB_POLL_INITIAL_MS;
    let lastProgress = '';
    let lastReported = '';
    let transientFailures = 0;
    const watchKey = workspace ?? '';
    watchedJobs.set(watchKey, (watchedJobs.get(watchKey) ?? 0) + 1);
    try {
      while (true) {
        let status: DocumentJobStatusResponse | null = null;
        const shared = (watchedJobs.get(watchKey) ?? 0) > 1 ? await activeJobSnapshot(workspace) : null;
        if (signal?.aborted) throw new ApiClientError('Upload cancelled.', undefined, undefined, 'aborted');
        status = shared?.get(jobId) ?? null;
        if (!status) {
          try {
            status = await request<DocumentJobStatusResponse>(`/documents/jobs/${encodeURIComponent(jobId)}`, {
              signal,
              workspace,
            });
            transientFailures = 0;
          } catch (err) {
            if (signal?.aborted || !isTransientPollError(err)) throw err;
            transientFailures += 1;
            if (transientFailures > JOB_POLL_MAX_TRANSIENT_FAILURES) throw err;
          }
        } else {
          transientFailures = 0;
        }
        if (status) {
          if (status.state === 'done' || status.state === 'failed') {
            onProgress?.(status);
            return status;
          }
          // Only a change is reported: each report re-renders the upload list, and a
          // job waiting in a long queue reads the same status for minutes.
          const reported = `${status.state}:${status.chunks_done}:${status.chunks_total}`;
          if (reported !== lastReported) {
            lastReported = reported;
            onProgress?.(status);
          }
          // Back to the fastest interval whenever the job moves: the backoff is for a job
          // waiting in the queue, and a finished one was reported up to 5 s late.
          const progress = `${status.state}:${status.chunks_done}`;
          if (progress !== lastProgress) {
            lastProgress = progress;
            intervalMs = JOB_POLL_INITIAL_MS;
          }
        }
        const waitMs = intervalMs;
        intervalMs = Math.min(Math.round(intervalMs * 1.5), JOB_POLL_MAX_MS);
        await new Promise((resolve, reject) => {
          // Cancelled during the status read just made: an abort listener added now
          // never fires, and the cancel waited out the whole interval (up to 5 s).
          if (signal?.aborted) {
            reject(new ApiClientError('Upload cancelled.', undefined, undefined, 'aborted'));
            return;
          }
          // `{ once: true }` only removes the listener if it FIRES. When the timeout wins
          // — which is every tick of a normal ingest — the listener stays attached, so a
          // long upload accumulated one dead listener per second on the caller's signal.
          const onAbort = () => {
            clearTimeout(timeoutId);
            reject(new ApiClientError('Upload cancelled.', undefined, undefined, 'aborted'));
          };
          const timeoutId = setTimeout(() => {
            signal?.removeEventListener('abort', onAbort);
            resolve(undefined);
          }, waitMs);
          signal?.addEventListener('abort', onAbort, { once: true });
        });
      }
    } finally {
      const left = (watchedJobs.get(watchKey) ?? 1) - 1;
      if (left > 0) watchedJobs.set(watchKey, left);
      else watchedJobs.delete(watchKey);
    }
  },

  // Streams sources -> answer deltas -> a final done event over SSE, so the UI can
  // render citations and incremental text instead of waiting the full ~70s+ for a
  // complete answer. Errors (including a mid-stream `error` event from the backend)
  // reject the returned promise.
  askQuestionStream: async (
    question: string,
    llmProvider: LlmProvider | undefined,
    overrides: QuestionOverrides | undefined,
    filenames: string[] | undefined,
    history: HistoryMessage[] | undefined,
    handlers: QuestionStreamHandlers,
    signal?: AbortSignal,
    options?: QuestionOptions,
  ): Promise<void> => {
    // Bounds silence, not the whole answer: reset on every chunk (readSseStream).
    const limit = deadline(STREAM_IDLE_TIMEOUT_MS, signal);
    const resetIdleTimeout = limit.reset;
    let sawDone = false;
    const workspace = options?.workspace ?? getWorkspace();

    try {
      let response: Response;
      try {
        const task = options?.task;
        const continueFrom = options?.continueFrom;
        const path = continueFrom
          ? '/questions/continue'
          : task
            ? '/questions/summary/stream'
            : '/questions/stream';
        response = await fetch(`${BASE_URL}${path}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...authHeaders(workspace) },
          body: toJson(
            continueFrom
              ? { trace_id: continueFrom }
              : task
                ? summaryRequestBody(task, llmProvider, overrides, options)
                : questionRequestBody(question, llmProvider, overrides, filenames, history, options),
          ),
          signal: limit.signal,
        });
      } catch (err) {
        if (limit.signal.aborted) {
          throw cancelledError(signal);
        }
        throw networkError((err as Error).message);
      }

      if (!response.ok) {
        const detail = await extractErrorDetail(response);
        noteWorkspaceMissing(workspace, response.status, detail);
        throw new ApiClientError(detail, response.status, retryAfterSeconds(response));
      }

      // Body reading needs the same error translation the fetch above already has.
      // Once headers arrive, an abort surfaces as a raw DOMException out of
      // reader.read() — outside the try/catch above — so it used to escape unwrapped
      // and every caller saw an unrecognised error instead of a cancellation.
      try {
        await readSseStream(
          response,
          (event) => {
            if (event.type === 'stage') {
              const reading =
                typeof event.prompt_tokens === 'number' || typeof event.eta_ms === 'number'
                  ? {
                      ...(typeof event.prompt_tokens === 'number' ? { promptTokens: event.prompt_tokens } : {}),
                      ...(typeof event.eta_ms === 'number' ? { etaMs: event.eta_ms } : {}),
                    }
                  : undefined;
              const progress =
                typeof event.step === 'number' && typeof event.steps === 'number'
                  ? { step: event.step, steps: event.steps }
                  : undefined;
              if (reading) handlers.onStage?.(event.stage, progress, reading);
              else handlers.onStage?.(event.stage, progress);
            } else if (event.type === 'sources') handlers.onSources?.(event.sources, event.trace_id);
            else if (event.type === 'delta') handlers.onDelta?.(event.text);
            else if (event.type === 'done') {
              try {
                handlers.onDone?.(
                event.answer,
                event.sources,
                event.timings,
                event.trace_id,
                event.cached ?? false,
                {
                  answerStatus: event.answer_status,
                  topRerankScore: event.top_rerank_score,
                  ...(typeof event.rerank_min_score === 'number'
                    ? { rerankMinScore: event.rerank_min_score }
                    : {}),
                  ...(event.weak_matches === true ? { weakMatches: true } : {}),
                  ...(event.citation_backfilled === true ? { autoCited: true } : {}),
                  ...(typeof event.passages_left_out === 'number' && event.passages_left_out > 0
                    ? { passagesLeftOut: event.passages_left_out }
                    : {}),
                  ...(typeof event.unsupported_claims === 'number' && event.unsupported_claims > 0
                    ? { unsupportedClaims: event.unsupported_claims }
                    : {}),
                  ...(typeof event.unsupported_numbers === 'number' && event.unsupported_numbers > 0
                    ? { unsupportedNumbers: event.unsupported_numbers }
                    : {}),
                  ...(typeof event.retrieval_query === 'string' && event.retrieval_query
                    ? { searchedAs: event.retrieval_query }
                    : {}),
                  ...(flaggedFrom(event.verification).length > 0
                    ? { flaggedSentences: flaggedFrom(event.verification) }
                    : {}),
                  ...(Array.isArray(event.verification) && event.verification_more !== true
                    ? { selfChecked: true }
                    : {}),
                  truncated: event.truncated,
                  ...(event.nothing_added === true ? { nothingAdded: true } : {}),
                  ...(event.prompt_cut === true ? { promptCut: true } : {}),
                  ...(event.usage ? { usage: event.usage } : {}),
                  ...(typeof event.chunks_read === 'number' && typeof event.chunks_total === 'number'
                    ? {
                        coverage: {
                          read: event.chunks_read,
                          total: event.chunks_total,
                          ...(event.parts_skipped ? { skipped: event.parts_skipped } : {}),
                          ...(event.notes_truncated ? { cutOff: event.notes_truncated } : {}),
                        },
                      }
                    : {}),
                },
              );
              } catch (handlerError) {
                // Logged, not swallowed: past ``done`` a failure is never the stream's
                // (an error turn would be wrong), but a bug applying it must show.
                console.error('Could not apply the finished answer.', handlerError);
              }
              // The answer is complete: a connection reset after this isn't an error.
              sawDone = true;
            } else if (event.type === 'followups') {
              if (Array.isArray(event.questions)) {
                handlers.onFollowups?.(event.questions.filter((item) => typeof item === 'string'));
              }
            } else if (event.type === 'error') {
              // With the status a response would have had: a Continue whose trace is
              // gone (404) stops offering itself, as it does before the stream starts.
              throw new ApiClientError(
                event.detail,
                typeof event.status_code === 'number' ? event.status_code : undefined,
              );
            }
          },
          resetIdleTimeout,
        );
      } catch (err) {
        // The answer is already complete and delivered: a connection reset while the
        // server closes the stream must not stack an error turn under it.
        if (sawDone) return;
        // A backend `error` event already threw the right thing — don't re-wrap it.
        if (err instanceof ApiClientError) throw err;
        if (limit.signal.aborted) {
          throw cancelledError(signal);
        }
        throw networkError((err as Error).message);
      }
      // A connection that closes cleanly without `done` (a proxy timeout, a server
      // restart) used to resolve as success — an answer with no error and no retry.
      if (!sawDone) {
        throw new ApiClientError('The answer stream ended before the server finished.');
      }
    } finally {
      limit.dispose();
    }
  },
};
