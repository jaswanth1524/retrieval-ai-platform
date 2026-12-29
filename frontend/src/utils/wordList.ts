import type { GlossaryItem } from '../api/types';

/** The list as the editor shows it: one "term = meaning" per line. */
export function wordListText(entries: readonly GlossaryItem[]): string {
  return entries.map((entry) => `${entry.term} = ${entry.meaning}`).join('\n');
}

/** The editor's text as entries, or the first line that isn't one (counted from 1). Split
 *  at the first " = ", as the list is written: a term may hold a "=" of its own. */
export function parseWordList(text: string): { entries: GlossaryItem[]; badLine: number | null } {
  const entries: GlossaryItem[] = [];
  for (const [index, line] of text.split('\n').entries()) {
    if (!line.trim()) continue;
    const at = line.indexOf('=', line.search(/\S\s+=\s/) + 1);
    const term = line.slice(0, Math.max(at, 0)).trim();
    const meaning = line.slice(at + 1).trim();
    if (at < 0 || !term || !meaning) return { entries: [], badLine: index + 1 };
    entries.push({ term, meaning });
  }
  return { entries, badLine: null };
}
