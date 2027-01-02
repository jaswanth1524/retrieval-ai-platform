/** The server itself: health, configuration, traces, ratings, backups, maintenance. */
import { toJson } from '../utils/text';
import { ApiClientError, cancelledError, networkError } from './errors';
import {
  BASE_URL,
  DEFAULT_TIMEOUT_MS,
  LONG_RUNNING_TIMEOUT_MS,
  deadline,
  downloadBlob,
  extractErrorDetail,
  request,
  uploadTimeoutMs,
} from './transport';
import type {
  AccessResponse,
  AuditResponse,
  BackupCheckResponse,
  BackupDrillResponse,
  BackupListResponse,
  ConsistencyRepairRequest,
  ConsistencyRepairResponse,
  ConsistencyResponse,
  DoctorResponse,
  FeedbackListResponse,
  HealthResponse,
  ImportResponse,
  MigrateExportStartedResponse,
  MigrateImportResponse,
  NotifyTestResponse,
  PublicConfigResponse,
  QueryLogResponse,
  QueryRecheckResponse,
  ReadinessResponse,
  LostIndexesResponse,
  RebuildResponse,
  ScoreReportResponse,
  TraceDetailResponse,
  TraceDiffResponse,
  TraceListResponse,
  TraceRerunRequest,
  TraceRerunResponse,
  TraceWhatIfRequest,
  TraceWhatIfResponse,
  WatchScanRequest,
  WatchStatusResponse,
} from './types';

export const adminApi = {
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

  // The watched folder (WATCH_DIR) as of its last pass; 404 when none is watched.
  watchStatus: (signal?: AbortSignal) =>
    request<WatchStatusResponse>('/watch', { signal, workspace: '' }),

  // Runs the watchers' next pass now (full key); with ``allow_deletions`` that pass
  // deletes the held documents named.
  watchScan: (body?: WatchScanRequest) =>
    request<WatchStatusResponse>('/watch/scan', {
      method: 'POST',
      ...(body && { headers: { 'Content-Type': 'application/json' }, body: toJson(body) }),
      workspace: '',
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
  rebuild: (workspace?: string) =>
    request<RebuildResponse>('/admin/rebuild', {
      method: 'POST',
      // Named in the body: a workspace whose collection is gone can't be named by the
      // header, nor can any request of this tab's while that one is chosen.
      ...(workspace === undefined ? {} : {
            headers: { 'Content-Type': 'application/json' },
            body: toJson({ workspace }),
            workspace: '',
          }),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
    }),

  // Workspaces whose index is empty while their originals are kept (full key).
  lostIndexes: (signal?: AbortSignal) =>
    request<LostIndexesResponse>('/admin/lost-indexes', { signal, workspace: '' }),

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

  // What differs between two traces: settings, and candidates that moved.
  diffTraces: (traceId: string, otherId: string, signal?: AbortSignal) =>
    request<TraceDiffResponse>(
      `/traces/${encodeURIComponent(traceId)}/diff/${encodeURIComponent(otherId)}`,
      { signal },
    ),
};
