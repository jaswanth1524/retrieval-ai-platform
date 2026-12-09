/** Where the reader was in each document (the first passage in view when they left),
 *  so "Read" opens it there again. Kept in this browser, the newest MAX_DOCUMENTS. */
import { readStored, writeStored } from './safeStorage';

export const READING_STORAGE_KEY = 'docrag-reading';
const MAX_DOCUMENTS = 200;

type Places = Record<string, { chunkId: string; at: number }>;

function key(workspace: string, filename: string): string {
  return `${workspace}\u0000${filename}`;
}

function read(): Places {
  try {
    const raw: unknown = JSON.parse(readStored(READING_STORAGE_KEY) ?? '{}');
    return raw && typeof raw === 'object' && !Array.isArray(raw) ? (raw as Places) : {};
  } catch {
    return {};
  }
}

export function rememberReading(workspace: string, filename: string, chunkId: string): void {
  const places = read();
  places[key(workspace, filename)] = { chunkId: chunkId.slice(0, 64), at: Date.now() };
  const kept = Object.entries(places)
    .filter(([, place]) => place && typeof place.chunkId === 'string' && typeof place.at === 'number')
    .sort((a, b) => b[1].at - a[1].at)
    .slice(0, MAX_DOCUMENTS);
  writeStored(READING_STORAGE_KEY, JSON.stringify(Object.fromEntries(kept)));
}

/** The passage to reopen ``filename`` at, or null to start from the top. */
export function recallReading(workspace: string, filename: string): string | null {
  const place = read()[key(workspace, filename)];
  return place && typeof place.chunkId === 'string' && place.chunkId ? place.chunkId : null;
}

/** ``remember`` batched: a place is written at most every ``delayMs`` (the latest one),
 *  and not at all when it is the passage written last. ``flush`` writes a pending one
 *  now (the viewer closing, the page being left). */
export function readingWriter(
  remember: (workspace: string, filename: string, chunkId: string) => void,
  delayMs = 500,
) {
  let pending: [string, string, string] | null = null;
  let written = '';
  let timer: ReturnType<typeof setTimeout> | undefined;
  const flush = () => {
    clearTimeout(timer);
    timer = undefined;
    if (!pending) return;
    const [workspace, filename, chunkId] = pending;
    pending = null;
    const place = key(workspace, filename) + '\u0000' + chunkId;
    if (place === written) return;
    written = place;
    remember(workspace, filename, chunkId);
  };
  return {
    remember(workspace: string, filename: string, chunkId: string) {
      pending = [workspace, filename, chunkId];
      timer ??= setTimeout(flush, delayMs);
    },
    flush,
  };
}
