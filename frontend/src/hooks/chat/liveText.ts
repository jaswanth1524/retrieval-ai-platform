import { useSyncExternalStore } from 'react';

/** The text of the answer streaming now that isn't in the chat history yet.
 *
 * Every 50 ms flush used to write the history (useChat's storage), and with it the
 * whole App re-rendered 20 times a second while an answer came in. The history now
 * takes the text once a second (STREAM_COMMIT_MS); in between, this tail holds what
 * came since, and only the thread reads it. ``base`` is how long the answer's stored
 * text was when the tail was taken: a render that sees the store and the history at
 * different moments shows the tail only when it follows the text it was cut from, so
 * no text shows twice. */
export interface LiveTail {
  turnId: string | null;
  base: number;
  text: string;
}

const EMPTY: LiveTail = { turnId: null, base: 0, text: '' };
let current: LiveTail = EMPTY;
const listeners = new Set<() => void>();

function publish(next: LiveTail): void {
  if (next.turnId === current.turnId && next.base === current.base && next.text === current.text) {
    return;
  }
  current = next;
  listeners.forEach((listener) => listener());
}

export const liveText = {
  get: (): LiveTail => current,
  /** ``turnId``'s uncommitted ``text``, following ``base`` characters already stored. */
  set: (turnId: string, base: number, text: string) => publish({ turnId, base, text }),
  clear: () => publish(EMPTY),
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  },
};

export function useLiveTail(): LiveTail {
  return useSyncExternalStore(liveText.subscribe, liveText.get, liveText.get);
}

/** ``content`` with the live tail added when it belongs to ``turnId`` and follows it. */
export function withLiveTail(turnId: string, content: string, tail: LiveTail): string {
  return tail.turnId === turnId && tail.text && tail.base === content.length
    ? content + tail.text
    : content;
}
