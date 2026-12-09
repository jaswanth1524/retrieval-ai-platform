import { useEffect, useRef, useState } from 'react';
import { api } from '../api/client';

// /health while the page is up: how often, and how often once it has failed.
const HEALTH_POLL_MS = 30_000;
const HEALTH_RETRY_MS = 5_000;

/** True while the API has stopped answering since boot (polled only once `booted`). */
export function useConnectionMonitor(
  booted: boolean,
  /** Each successful poll's reported version (undefined from an older server). */
  onVersion?: (version: string | undefined) => void,
): boolean {
  const onVersionRef = useRef(onVersion);
  onVersionRef.current = onVersion;
  // The server can go away after boot (a restart, a laptop's network dropping). The
  // footer said "api ok" for the rest of the session, and the first sign was a failed
  // question. /health is polled while the page is visible — every 30 s, every 5 s once
  // it has failed — and the browser's offline/online events are taken at their word.
  const [connectionLost, setConnectionLost] = useState(false);
  const connectionLostRef = useRef(false);
  connectionLostRef.current = connectionLost;
  useEffect(() => {
    if (!booted) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const schedule = () => {
      clearTimeout(timer);
      timer = setTimeout(
        () => void check(),
        connectionLostRef.current ? HEALTH_RETRY_MS : HEALTH_POLL_MS,
      );
    };
    const markLost = (lost: boolean) => {
      // The ref too, at once: the next check is scheduled before React re-renders.
      connectionLostRef.current = lost;
      setConnectionLost(lost);
    };
    // Only the latest check counts: waking a laptop fires "online" and
    // "visibilitychange" together, and a slow failure landing after a newer success
    // put the "Can't reach the server" banner back up.
    let latest = 0;
    const check = async () => {
      const run = ++latest;
      if (document.visibilityState !== 'hidden') {
        try {
          const health = await api.health();
          if (!cancelled && run === latest) {
            markLost(false);
            onVersionRef.current?.(health.version);
          }
        } catch {
          if (!cancelled && run === latest) markLost(true);
        }
      }
      if (!cancelled && run === latest) schedule();
    };
    const goneOffline = () => {
      markLost(true);
      schedule();
    };
    const backOnline = () => void check();
    // Checks are skipped while the tab is hidden: back in view (a laptop woken, a tab
    // switched to), what the footer says was up to 30 s old. Checked at once instead.
    const backInView = () => {
      if (document.visibilityState === 'visible') {
        clearTimeout(timer);
        void check();
      }
    };
    window.addEventListener('offline', goneOffline);
    window.addEventListener('online', backOnline);
    document.addEventListener('visibilitychange', backInView);
    schedule();
    return () => {
      cancelled = true;
      clearTimeout(timer);
      window.removeEventListener('offline', goneOffline);
      window.removeEventListener('online', backOnline);
      document.removeEventListener('visibilitychange', backInView);
    };
  }, [booted]);
  return connectionLost;
}
