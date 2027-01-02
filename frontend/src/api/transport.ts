/** Sending a request: headers, time limits, uploads with progress, downloads, errors. */
import { noteServerTime } from '../utils/serverClock';
import { ApiClientError, cancelledError, networkError } from './errors';
import { getApiKey, getWorkspace, noteWorkspaceMissing } from './session';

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

export function retryAfterSeconds(response: Response): number | undefined {
  const value = Number(response.headers.get('Retry-After'));
  return Number.isFinite(value) && value > 0 ? value : undefined;
}

export const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '';

/** `workspace`: the one to send instead of the one in use — an operation started in a
 *  workspace keeps going to it after a switch ('' = the default, no header). */
export function authHeaders(workspace?: string): Record<string, string> {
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
export const DEFAULT_TIMEOUT_MS = 15_000;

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
export function deadline(
  timeoutMs: number,
  callerSignal?: AbortSignal | null,
): { signal: AbortSignal; reset: (ms?: number) => void; dispose: () => void } {
  const controller = new AbortController();
  let timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  const abortFromCaller = () => controller.abort();
  callerSignal?.addEventListener('abort', abortFromCaller);
  // A signal aborted before the call never fires 'abort' again, so the request ran.
  if (callerSignal?.aborted) controller.abort();
  return {
    signal: controller.signal,
    reset: (ms = timeoutMs) => {
      clearTimeout(timeoutId);
      timeoutId = setTimeout(() => controller.abort(), ms);
    },
    dispose: () => {
      clearTimeout(timeoutId);
      callerSignal?.removeEventListener('abort', abortFromCaller);
    },
  };
}

export async function request<T>(path: string, options?: RequestOptions): Promise<T> {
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

/** A file this large goes up with its progress shown. */
export const UPLOAD_PROGRESS_MIN_BYTES = 2 * 1024 * 1024;

/** ``request``'s POST of a form through XMLHttpRequest, which reports the bytes sent
 *  (fetch can't). Same headers, errors and cancellation. */
export function sendWithProgress<T>(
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
export const LONG_RUNNING_TIMEOUT_MS = 120_000;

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
export async function downloadBlob(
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
