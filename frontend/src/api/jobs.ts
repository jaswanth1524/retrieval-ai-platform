/** Work the server does in the background: indexing jobs, imports, batches, extractions
 *  and the registers kept from them. */
import { toJson } from '../utils/text';
import { ApiClientError } from './errors';
import { LONG_RUNNING_TIMEOUT_MS, downloadBlob, request } from './transport';
import type {
  BackgroundImportListResponse,
  BackgroundImportResponse,
  BatchJobResponse,
  BatchJobStartedResponse,
  DocumentJobAcceptedResponse,
  DocumentJobListResponse,
  DocumentJobStatusResponse,
  ExtractionRequest,
  ExtractionResponse,
  ExtractionStartedResponse,
  RegisterCreateRequest,
  RegisterListResponse,
  RegisterResponse,
  RegisterRowsResponse,
  SitemapImportListResponse,
  SitemapImportResponse,
} from './types';

// Background ingest job polling: starts at 1s, backs off to 5s. With 2 ingest workers
// a large drop queues most jobs, and a flat 1s interval polled each of them every
// second for the whole wait.
const JOB_POLL_INITIAL_MS = 1_000;

const JOB_POLL_MAX_MS = 5_000;

// Consecutive transient failures (network blip, 5xx) tolerated before the upload is
// reported failed — the job keeps running server-side regardless, so one dropped poll
// used to show "failed" for a file that then appeared indexed. About two minutes: a
// restart loads its models first, and then goes on with the upload under the same job.
const JOB_POLL_MAX_TRANSIENT_FAILURES = 25;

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

export const jobsApi = {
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
};
