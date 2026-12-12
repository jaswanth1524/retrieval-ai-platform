import { useSyncExternalStore } from 'react';

/** Phones and other touch screens (or a very narrow window): a row of small icon
 *  buttons is hard to hit and crowds the name it belongs to, so row actions go into a
 *  "⋯" menu (OverflowMenu) of labelled items. */
export const COMPACT_ACTIONS_QUERY = '(hover: none) and (pointer: coarse), (max-width: 480px)';

// One query list and one listener for every row that asks: each document card used to
// make its own, so a 5,000-document corpus held 5,000 listeners, and crossing the
// breakpoint set state in each. Made by the first subscriber, dropped with the last.
let shared: MediaQueryList | null = null;
const listeners = new Set<() => void>();

function notify() {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) {
    shared = window.matchMedia(COMPACT_ACTIONS_QUERY);
    shared.addEventListener('change', notify);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && shared) {
      shared.removeEventListener('change', notify);
      shared = null;
    }
  };
}

function compactNow(): boolean {
  return (shared ?? window.matchMedia(COMPACT_ACTIONS_QUERY)).matches;
}

export function useCompactActions(): boolean {
  return useSyncExternalStore(subscribe, compactNow);
}
