/** A question refused because the server is busy (429), waited out and asked again. */
import { ApiClientError } from '../../api/client';

/** Times a question refused with 429 is asked again on its own. */
export const BUSY_RETRY_ATTEMPTS = 3;
const BUSY_RETRY_MAX_SECONDS = 60;

/** How long to wait before asking again after ``err`` on ``attempt``, or null when it
 *  isn't a busy refusal (or the attempts are used up). */
export function busyRetrySeconds(err: unknown, attempt: number): number | null {
  if (!(err instanceof ApiClientError) || err.statusCode !== 429) return null;
  if (attempt > BUSY_RETRY_ATTEMPTS) return null;
  return Math.min(Math.max(1, Math.ceil(err.retryAfterSeconds ?? 5)), BUSY_RETRY_MAX_SECONDS);
}

/** Waits ``seconds``, calling ``onTick`` with the seconds left each second; ends early
 *  (resolving) when ``signal`` aborts. */
export function countDown(
  seconds: number,
  signal: AbortSignal,
  onTick: (left: number) => void,
): Promise<void> {
  return new Promise((resolve) => {
    let left = seconds;
    onTick(left);
    const timer = setInterval(() => {
      left -= 1;
      if (left <= 0) done();
      else onTick(left);
    }, 1000);
    const done = () => {
      clearInterval(timer);
      signal.removeEventListener('abort', done);
      resolve();
    };
    signal.addEventListener('abort', done);
  });
}

/** ``send()``, asked again after a busy refusal (429: every question slot taken, or the
 *  rate limit), up to BUSY_RETRY_ATTEMPTS times: ``onWait`` hears each second of the
 *  wait, ``onResume`` that it is asking again. ``signal`` aborting ends the wait and
 *  rethrows the refusal; any other error is rethrown at once. */
export async function withBusyRetry(
  send: () => Promise<void>,
  signal: AbortSignal,
  onWait: (left: number) => void,
  onResume: () => void,
): Promise<void> {
  for (let attempt = 1; ; attempt += 1) {
    try {
      await send();
      return;
    } catch (err) {
      const waitSeconds = busyRetrySeconds(err, attempt);
      if (waitSeconds === null || signal.aborted) throw err;
      await countDown(waitSeconds, signal, onWait);
      if (signal.aborted) throw err;
      onResume();
    }
  }
}
