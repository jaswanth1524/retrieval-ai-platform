import { useEffect, useRef, useState } from 'react';

/** How long a closing element stays mounted: --dur-2 in tokens.css. */
export const EXIT_MS = 180;

export function exitDelay(): number {
  // Unit tests assert a dialog is gone the moment it closes; reduced motion has no
  // animation to wait for.
  if (import.meta.env.MODE === 'test') return 0;
  const still = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
  return still ? 0 : EXIT_MS;
}

/** Keeps something mounted for its exit animation after ``show`` turns false.
 *
 *  ``mounted``: render it. ``closing``: it is on its way out (play the exit, take no
 *  input). Shown again while closing, it simply stays. ``value`` is the last value seen
 *  while shown, so content that depends on what was shown (a dialog's document) does
 *  not empty out as it fades. */
export function usePresence<T>(value: T): { mounted: boolean; closing: boolean; value: T } {
  const show = Boolean(value);
  const [mounted, setMounted] = useState(show);
  const last = useRef(value);
  if (show) last.current = value;

  useEffect(() => {
    if (show) {
      setMounted(true);
      return;
    }
    const delay = exitDelay();
    if (delay === 0) {
      setMounted(false);
      return;
    }
    const timer = window.setTimeout(() => setMounted(false), delay);
    return () => window.clearTimeout(timer);
  }, [show]);

  const visible = show || mounted;
  return { mounted: visible, closing: visible && !show, value: show ? value : last.current };
}
