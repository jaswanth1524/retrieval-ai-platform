/** One streamed answer, picked up again when its connection drops (api/answer_streams.py).
 *
 *  Each answer is asked for with an id of its own. A server that can hold it says for how
 *  long (X-Resume-Seconds) and numbers its events; after a drop the rest is asked for by
 *  that id. Closing the connection then no longer stops it, so stopping has a request. */
import { newId } from '../utils/id';
import { ApiClientError, cancelledError, networkError } from './errors';
import { readSseStream, type QuestionStreamEvent } from './sse';
import { BASE_URL, deadline } from './transport';

/** Silence after which a connection that can be picked up again counts as dead. The
 *  server says something every 15 s; a phone that changed networks is never told. */
export const RESUMABLE_IDLE_MS = 40_000;
/** How long each try to pick an answer up waits for the server, which replies at once.
 *  Short at first: the browser may send it down another idle connection that died with
 *  the first one, and only giving up on it makes the browser open a new one. */
const PICK_UP_TIMEOUTS_MS = [2000, 2000, 3000, 3000, 5000, 10_000];
const PICK_UP_DELAYS_MS = [300, 1000, 2000, 3000];
const nth = (list: number[], index: number) => list[Math.min(index, list.length - 1)];
/** Tries in a row that brought nothing new: something between cuts every connection. */
const MAX_FRUITLESS_PICK_UPS = 20;

/** Wait ``ms``, or less when the browser is back online or its tab is shown again. */
function pause(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const over = () => {
      clearTimeout(timer);
      window.removeEventListener('online', over);
      document.removeEventListener('visibilitychange', shown);
      signal?.removeEventListener('abort', over);
      resolve();
    };
    const shown = () => {
      if (document.visibilityState === 'visible') over();
    };
    const timer = setTimeout(over, ms);
    window.addEventListener('online', over);
    document.addEventListener('visibilitychange', shown);
    signal?.addEventListener('abort', over);
    if (signal?.aborted) over();
  });
}

export interface AnswerStreamOptions {
  /** Ask for the answer: ``headers`` go with the request. Throws when it is refused. */
  ask: (headers: Record<string, string>, signal: AbortSignal) => Promise<Response>;
  /** The key and workspace it is asked with, for every later request about it. */
  headers: Record<string, string>;
  /** Silence allowed on a connection that can't be picked up again. */
  idleMs: number;
  onEvent: (event: QuestionStreamEvent) => void;
  /** Whether the answer is complete: a connection lost after that is no failure. */
  isDone: () => boolean;
  /** The connection was lost and is being looked for (true), or found again (false). */
  onReconnecting?: (reconnecting: boolean) => void;
  signal?: AbortSignal;
}

export async function streamAnswer(options: AnswerStreamOptions): Promise<void> {
  const { headers, signal, isDone } = options;
  const id = newId();
  const address = `${BASE_URL}/questions/streams/${id}`;
  let over = false;
  let after = 0;
  let fruitless = 0;

  const stop = () => {
    if (over) return;
    over = true;
    // `keepalive`: it must leave even when the page is going away.
    void fetch(address, { method: 'DELETE', headers, keepalive: true }).catch(() => {
      // Not reached: the server stops by itself when nobody comes back.
    });
  };
  const leaving = (event: PageTransitionEvent) => {
    if (!event.persisted) stop();
  };
  // Before the response too: a question still waiting to be let in would otherwise
  // start after Stop, and go on with nobody reading.
  signal?.addEventListener('abort', stop);
  window.addEventListener('pagehide', leaving);

  let limit = deadline(options.idleMs, signal);
  /** Read one connection to its end: why it was lost, or null when all is said. */
  const read = async (response: Response, resumable: boolean): Promise<ApiClientError | null> => {
    let failure: unknown = null;
    try {
      await readSseStream(
        response,
        (event) => {
          try {
            options.onEvent(event);
          } catch (err) {
            failure = err;
            throw err;
          }
        },
        () => limit.reset(resumable ? RESUMABLE_IDLE_MS : undefined),
        resumable
          ? (number) => {
              if (number > after) fruitless = 0;
              after = number;
            }
          : undefined,
      );
    } catch (err) {
      if (isDone()) {
        stop(); // what may follow (suggestions) has no reader any more
        return null;
      }
      // The server's own `error` event (or a broken frame) already threw the right thing.
      if (err instanceof ApiClientError) throw err;
      if (signal?.aborted) throw cancelledError(signal);
      // Applying an event failed: no other connection would help.
      if (failure !== null) throw networkError((err as Error).message);
      return limit.signal.aborted ? cancelledError(signal) : networkError((err as Error).message);
    }
    // A connection that closes cleanly without `done` (a proxy timeout, a server
    // restart) used to resolve as success — an answer with no error and no retry.
    return isDone() ? null : new ApiClientError('The answer stream ended before the server finished.');
  };

  /** The rest of the answer on a new connection, or null when it can't be had. */
  const pickUp = async (seconds: number): Promise<Response | null> => {
    const lostAt = Date.now();
    for (let attempt = 0; ; attempt += 1) {
      await pause(nth(PICK_UP_DELAYS_MS, attempt), signal);
      if (signal?.aborted) return null;
      limit.dispose();
      limit = deadline(nth(PICK_UP_TIMEOUTS_MS, attempt), signal);
      try {
        const response = await fetch(`${address}?after=${after}`, { headers, signal: limit.signal });
        if (response.ok) {
          limit.reset(RESUMABLE_IDLE_MS);
          return response;
        }
        void response.body?.cancel().catch(() => undefined);
        // It is over, or was never this key's: asking again changes nothing.
        if (response.status < 500 && response.status !== 429) return null;
      } catch {
        // Still no connection.
      }
      // After the try: a laptop that slept longer than this gets one, and the server,
      // which knows, says whether the answer is still there.
      if (Date.now() - lostAt > seconds * 1000) return null;
    }
  };

  try {
    let response = await options.ask({ 'X-Stream-Id': id }, limit.signal).catch((err: unknown) => {
      // No answer at all: the server may have got the question all the same.
      if (!(err instanceof ApiClientError && err.statusCode)) stop();
      throw err;
    });
    const seconds = Number(response.headers.get('X-Resume-Seconds')) || 0;
    if (seconds > 0) limit.reset(RESUMABLE_IDLE_MS);
    for (;;) {
      const lost = await read(response, seconds > 0);
      if (lost === null) return;
      if (seconds <= 0 || fruitless >= MAX_FRUITLESS_PICK_UPS) throw lost;
      fruitless += 1;
      options.onReconnecting?.(true);
      const next = await pickUp(seconds);
      // Why it was lost, never the 404 of an answer that is over: a Continue reads a 404
      // as "this answer can't be continued at all".
      if (next === null) throw signal?.aborted ? cancelledError(signal) : lost;
      options.onReconnecting?.(false);
      response = next;
    }
  } finally {
    over = true;
    signal?.removeEventListener('abort', stop);
    window.removeEventListener('pagehide', leaving);
    limit.dispose();
  }
}
