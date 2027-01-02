/** Why a request got no answer at all: it ran out of time, the caller cancelled it, or
 *  the network failed. Absent when the server answered (``statusCode`` says how). */
export type ApiErrorKind = 'timeout' | 'aborted' | 'network';

/** An API call that failed: the server's own (client-safe) message, its status when it
 *  answered, and its Retry-After when it gave one. */
export class ApiClientError extends Error {
  statusCode?: number;
  /** Seconds from the response's Retry-After header (a 503 the server expects to clear). */
  retryAfterSeconds?: number;
  kind?: ApiErrorKind;
  /** A refused refresh: the page the document's address now leads to. */
  redirectedTo?: string;
  /** The browser's own reason for a network failure, for debugging. */
  reason?: string;

  constructor(
    message: string,
    statusCode?: number,
    retryAfterSeconds?: number,
    kind?: ApiErrorKind,
  ) {
    super(message);
    this.name = 'ApiClientError';
    this.statusCode = statusCode;
    this.retryAfterSeconds = retryAfterSeconds;
    this.kind = kind;
  }
}

/** A request stopped before its answer: ``aborted`` when ``callerSignal`` (the caller's
 *  own: Stop, an unmount) was, else its timeout ran out. */
export function cancelledError(callerSignal?: AbortSignal | null): ApiClientError {
  // Said apart: a stream gone quiet past its timeout read "was cancelled" to someone
  // who cancelled nothing.
  return callerSignal?.aborted
    ? new ApiClientError('The request was cancelled.', undefined, undefined, 'aborted')
    : new ApiClientError('The server stopped responding.', undefined, undefined, 'timeout');
}

/** The request never reached the server, or its connection broke. ``reason`` is the
 *  browser's own wording ("Failed to fetch", "Load failed", "NetworkError when…"),
 *  kept on the error (``reason``) rather than shown. */
export function networkError(reason: string): ApiClientError {
  const error = new ApiClientError(
    'Lost the connection to the server. Check that it is running and try again.',
    undefined,
    undefined,
    'network',
  );
  error.reason = reason;
  return error;
}
