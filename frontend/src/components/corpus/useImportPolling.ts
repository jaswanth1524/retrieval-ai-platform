import { useEffect, useState, type Dispatch, type SetStateAction } from 'react';
import { ApiClientError } from '../../api/client';

/** How often imports are read while one runs, and otherwise. */
export const IMPORT_RUNNING_POLL_MS = 2_000;
export const IMPORT_IDLE_POLL_MS = 30_000;
/** A finished import stays listed this long. */
const FINISHED_SHOWN_MS = 10 * 60_000;

/** The imports going on in ``workspace`` and those just finished, read again as they
 *  progress; ``startedEvent`` (on window) reads them at once. ``list`` must keep its
 *  identity between renders. */
export function useImportPolling<T extends { finished_at?: number | null }>(
  list: (signal: AbortSignal, workspace: string) => Promise<{ imports: T[] }>,
  startedEvent: string,
  workspace: string,
): [T[], Dispatch<SetStateAction<T[]>>] {
  const [imports, setImports] = useState<T[]>([]);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    // Kept through a failed poll: one running is still read at the fast pace.
    let running = false;
    // The read under way: one asked for meanwhile takes its place, or both went on
    // polling, each with its own timer.
    let latest = 0;
    const poll = async () => {
      const mine = ++latest;
      if (document.visibilityState !== 'hidden') {
        try {
          const response = await list(controller.signal, workspace);
          if (controller.signal.aborted || mine !== latest) return;
          const cutoff = Date.now() - FINISHED_SHOWN_MS;
          const shown = response.imports.filter(
            (item) => item.finished_at == null || item.finished_at * 1000 >= cutoff,
          );
          setImports(shown);
          running = shown.some((item) => item.finished_at == null);
        } catch (err) {
          if (controller.signal.aborted || mine !== latest) return;
          // An older server (404) or a refused key: nothing to show. A dropped connection
          // keeps what is shown — a running import and its Cancel button used to vanish
          // on one failed poll.
          const status = err instanceof ApiClientError ? err.statusCode : undefined;
          if (status !== undefined && status < 500) {
            setImports([]);
            running = false;
          }
        }
      }
      timer = setTimeout(() => void poll(), running ? IMPORT_RUNNING_POLL_MS : IMPORT_IDLE_POLL_MS);
    };
    // An import started here: shown now, not at the next idle poll.
    const now = () => {
      clearTimeout(timer);
      void poll();
    };
    window.addEventListener(startedEvent, now);
    void poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
      window.removeEventListener(startedEvent, now);
    };
  }, [list, startedEvent, workspace]);
  return [imports, setImports];
}
