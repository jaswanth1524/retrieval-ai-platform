/** An API call that failed: the server's own (client-safe) message, its status when it
 *  answered, and its Retry-After when it gave one. */
/** Why a request got no answer at all: it ran out of time, the caller cancelled it, or
 *  the network failed. Absent when the server answered (``statusCode`` says how). */
export type ApiErrorKind = 'timeout' | 'aborted' | 'network';

export class ApiClientError extends Error {
  statusCode?: number;
  /** Seconds from the response's Retry-After header (a 503 the server expects to clear). */
  retryAfterSeconds?: number;
  kind?: ApiErrorKind;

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
  return new ApiClientError(
    'Request timed out or was cancelled.',
    undefined,
    undefined,
    callerSignal?.aborted ? 'aborted' : 'timeout',
  );
}

/** The request never reached the server, or its connection broke. */
export function networkError(reason: string): ApiClientError {
  return new ApiClientError(`API request failed: ${reason}`, undefined, undefined, 'network');
}
