import { useCallback, useEffect, useRef, useState } from 'react';

/** How long a question waits for the stored history before it goes without. */
const HISTORY_WAIT_MS = 10_000;

/** Questions wait here for the stored history to load: until then a conversation may be
 *  localStorage's short copy, and one asked in it replaced the whole one. Not for ever:
 *  a read that never ends (a locked database) would leave nothing to ask with. */
export function useHistoryGate(historyLoaded: boolean) {
  const [waitedOut, setWaitedOut] = useState(false);
  const ready = historyLoaded || waitedOut;
  const readyRef = useRef(ready);
  readyRef.current = ready;
  const waitingRef = useRef<(() => void)[]>([]);
  useEffect(() => {
    if (ready) {
      // After the commit, so whoever waited reads the loaded history.
      for (const go of waitingRef.current.splice(0)) go();
      return undefined;
    }
    const timer = window.setTimeout(() => setWaitedOut(true), HISTORY_WAIT_MS);
    return () => window.clearTimeout(timer);
  }, [ready]);
  /** Resolves once a question can be asked, or ``signal`` is aborted. */
  const opened = useCallback(
    (signal: AbortSignal) =>
      new Promise<void>((resolve) => {
        waitingRef.current.push(resolve);
        signal.addEventListener('abort', () => resolve(), { once: true });
      }),
    [],
  );
  return { ready, readyRef, opened };
}
