import { useCallback, useEffect, useRef, useState } from 'react';
import { newId } from '../utils/id';
import { exitDelay } from './usePresence';

export type ToastTone = 'info' | 'good' | 'warn' | 'bad';

export interface Toast {
  id: string;
  title: string;
  body?: string;
  tone: ToastTone;
  /** One button on the toast ("Undo"); pressing it also dismisses the toast. */
  action?: { label: string; run: () => void };
  /** A second choice beside ``action`` (a question with two answers); it dismisses too. */
  secondary?: { label: string; run: () => void };
  /** Dismissed, fading out (gone after its exit animation). */
  leaving?: boolean;
}

export type ToastInput = Omit<Toast, 'id'> & { id?: string; sticky?: boolean };

export interface UseToastsResult {
  toasts: Toast[];
  /** Show a toast; returns its id so a caller can dismiss it early. A `sticky` toast
   * stays until dismissed — for warnings that must not vanish while the user looks away. */
  push: (toast: ToastInput) => string;
  dismiss: (id: string) => void;
  /** Pause a toast's auto-dismiss while it is hovered or focused; ``release`` restarts it. */
  hold: (id: string) => void;
  release: (id: string) => void;
}

export const TOAST_TIMEOUT_MS = 4200;
// Warnings and failures carry the reason something didn't happen ("Restore failed: …"),
// which took longer to read than 4.2 s allowed.
export const FAILURE_TOAST_TIMEOUT_MS = 10_000;

export function useToasts(): UseToastsResult {
  const [toasts, setToasts] = useState<Toast[]>([]);
  // Every live auto-dismiss timer, so unmount can clear them all. Without this a
  // pending timer fires into an unmounted tree.
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const exitTimers = useRef(new Set<ReturnType<typeof setTimeout>>());
  // How long each auto-dismissing toast lives, for restarting its timer after a hold.
  const durations = useRef(new Map<string, number>());

  useEffect(() => {
    const pending = timers.current;
    const exiting = exitTimers.current;
    return () => {
      pending.forEach(clearTimeout);
      pending.clear();
      exiting.forEach(clearTimeout);
      exiting.clear();
    };
  }, []);

  const stopTimer = useCallback((id: string) => {
    const timer = timers.current.get(id);
    if (timer !== undefined) {
      clearTimeout(timer);
      timers.current.delete(id);
    }
  }, []);

  // Out with a short fade (and the row closing up), not a jump: marked leaving, then
  // removed. A toast pushed again under the same id meanwhile replaces it, and stays.
  const remove = useCallback((id: string) => {
    const delay = exitDelay();
    if (delay === 0) {
      setToasts((prev) => prev.filter((candidate) => candidate.id !== id));
      return;
    }
    setToasts((prev) =>
      prev.map((candidate) => (candidate.id === id ? { ...candidate, leaving: true } : candidate)),
    );
    // Tracked with the toasts' own timers, so an unmount clears it too.
    const leaving = setTimeout(() => {
      exitTimers.current.delete(leaving);
      setToasts((prev) => prev.filter((candidate) => candidate.id !== id || !candidate.leaving));
    }, delay);
    exitTimers.current.add(leaving);
  }, []);

  const startTimer = useCallback((id: string, ms: number) => {
    timers.current.set(
      id,
      setTimeout(() => {
        timers.current.delete(id);
        durations.current.delete(id);
        remove(id);
      }, ms),
    );
  }, [remove]);

  const dismiss = useCallback((id: string) => {
    stopTimer(id);
    durations.current.delete(id);
    remove(id);
  }, [stopTimer, remove]);

  const hold = useCallback((id: string) => stopTimer(id), [stopTimer]);

  const release = useCallback((id: string) => {
    const ms = durations.current.get(id);
    if (ms === undefined || timers.current.has(id)) return;
    startTimer(id, ms);
  }, [startTimer]);

  const push = useCallback(
    (toast: ToastInput) => {
      // A caller-supplied id makes a toast idempotent: a persistence failure that
      // re-renders repeatedly should replace its own notice, not stack up dozens.
      const id = toast.id ?? newId();
      stopTimer(id);
      durations.current.delete(id);

      setToasts((prev) => [
        ...prev.filter((candidate) => candidate.id !== id),
        {
          id,
          title: toast.title,
          body: toast.body,
          tone: toast.tone,
          ...(toast.action ? { action: toast.action } : {}),
          ...(toast.secondary ? { secondary: toast.secondary } : {}),
        },
      ]);
      if (toast.sticky) return id;
      // A toast offering an action (Undo) lasts as long as a failure's: 4.2 s was
      // barely time to read "Deleted …", let alone reach the button.
      const ms =
        toast.tone === 'warn' || toast.tone === 'bad' || toast.action
          ? FAILURE_TOAST_TIMEOUT_MS
          : TOAST_TIMEOUT_MS;
      durations.current.set(id, ms);
      startTimer(id, ms);
      return id;
    },
    [stopTimer, startTimer],
  );

  return { toasts, push, dismiss, hold, release };
}
