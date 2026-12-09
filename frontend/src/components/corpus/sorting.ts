import { readStored } from '../../utils/safeStorage';
import type { DocCard } from './types';

/** How the corpus panel's cards can be ordered (remembered in this browser). */
// 'listed': the order the corpus arrives in (the server's listing, then this session's
// uploads), as the panel always showed it.
export type SortKey = 'listed' | 'name' | 'newest' | 'largest';
export const SORT_LABELS: Record<SortKey, string> = {
  listed: 'Default',
  name: 'Name',
  newest: 'Newest',
  largest: 'Largest',
};
export const SORT_STORAGE_KEY = 'docrag-corpus-sort';

export function loadSort(): SortKey {
  const stored = readStored(SORT_STORAGE_KEY);
  return stored === 'name' || stored === 'newest' || stored === 'largest' ? stored : 'listed';
}

export function compareCards(sort: SortKey): ((a: DocCard, b: DocCard) => number) | null {
  if (sort === 'listed') return null;
  const byName = (a: DocCard, b: DocCard) =>
    a.filename.localeCompare(b.filename, undefined, { sensitivity: 'base' });
  // Documents indexed before sizes and times were recorded have neither: listed last.
  if (sort === 'newest') {
    return (a, b) => (b.uploadedAt ?? -Infinity) - (a.uploadedAt ?? -Infinity) || byName(a, b);
  }
  if (sort === 'largest') {
    return (a, b) => (b.bytes ?? -Infinity) - (a.bytes ?? -Infinity) || byName(a, b);
  }
  return byName;
}
