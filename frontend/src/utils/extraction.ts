/** Structured extraction's fields as typed, and its table as CSV. */
import type { ExtractionResponse, ExtractionRowResponse } from '../api/types';
import { toCsv } from './csv';

/** The server's limit (EXTRACTION_MAX_FIELDS). */
export const MAX_EXTRACTION_FIELDS = 20;

/** A name as the server compares them (``fold_name``): without case, and with "_", "-"
 *  and spaces alike. */
function foldName(name: string): string {
  return name.replace(/[\s_-]+/g, ' ').trim().toLowerCase();
}

/** What a row's table can't show, in words: '' when it was read whole. */
export function rowNote(row: ExtractionRowResponse): string {
  return [
    row.incomplete ?? '',
    row.truncated ? 'reply cut off: fields after the cut may be missing' : '',
    row.prompt_cut ? 'the model read only part of the prompt: fields may be missing' : '',
  ]
    .filter(Boolean)
    .join('; ');
}

/** ``name: what to look for`` lines as fields (a line without a colon is a name). */
export function parseFields(text: string): { name: string; description: string }[] {
  const seen = new Set<string>();
  const fields: { name: string; description: string }[] = [];
  for (const line of text.split('\n')) {
    const [rawName, ...rest] = line.split(':');
    // Letters and digits of any script, as the server's pattern (Python's \w) takes
    // them: without the u flag "Prénom" lost its é and a Chinese name vanished.
    const name = rawName
      .trim()
      .replace(/[^\p{L}\p{M}\p{N}_ -]/gu, '')
      .slice(0, 64)
      .trim();
    const folded = foldName(name);
    if (!folded || seen.has(folded)) continue;
    seen.add(folded);
    fields.push({ name, description: rest.join(':').trim().slice(0, 300) });
  }
  return fields.slice(0, MAX_EXTRACTION_FIELDS);
}

/** Whether a value with this status has something to show. */
export function hasValue(status: string): boolean {
  return status !== 'not_found' && status !== 'not_read';
}

function cell(row: ExtractionRowResponse, field: string): string {
  const value = row.values?.find((item) => item.field === field);
  if (row.error) return '';
  if (!value || !hasValue(value.status)) return '';
  return value.value ?? '';
}

/** The table as CSV: a document per row, a field per column, then each field's pages. */
export function extractionCsv(job: ExtractionResponse): string {
  const headers = ['document', ...job.fields, ...job.fields.map((field) => `${field} (source)`), 'error'];
  const rows = job.rows.map((row) => [
    row.filename,
    ...job.fields.map((field) => cell(row, field)),
    ...job.fields.map((field) => {
      const value = row.values?.find((item) => item.field === field);
      if (value?.status === 'unsupported') return 'no source cited';
      const pages = (value?.sources ?? []).map((source) => `p. ${source.page}`).join('; ');
      return value?.status === 'not_in_source' ? `${pages} doesn’t state it` : pages;
    }),
    row.error ?? rowNote(row),
  ]);
  return toCsv(headers, rows);
}

/** Named field lists saved in this browser, newest first. */
export interface FieldList {
  name: string;
  text: string;
}

const FIELD_LISTS_KEY = 'docrag.extractionFieldLists';
/** Lists kept at most, and the text of each. */
export const MAX_FIELD_LISTS = 30;
const MAX_FIELD_LIST_CHARS = 8000;

export function loadFieldLists(): FieldList[] {
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(FIELD_LISTS_KEY) ?? '[]');
    if (!Array.isArray(raw)) return [];
    return raw
      .filter(
        (item): item is FieldList =>
          typeof item === 'object' &&
          item !== null &&
          typeof (item as FieldList).name === 'string' &&
          typeof (item as FieldList).text === 'string',
      )
      .slice(0, MAX_FIELD_LISTS);
  } catch {
    return [];
  }
}

function storeFieldLists(lists: FieldList[]): FieldList[] {
  const kept = lists.slice(0, MAX_FIELD_LISTS);
  try {
    localStorage.setItem(FIELD_LISTS_KEY, JSON.stringify(kept));
  } catch {
    // Storage full or off (a private window): the lists last for this page only.
  }
  return kept;
}

/** Saves ``text`` as ``name`` (replacing a list of that name), first in the list. */
export function saveFieldList(name: string, text: string): FieldList[] {
  const clean = name.trim().slice(0, 80);
  if (!clean || !text.trim()) return loadFieldLists();
  const others = loadFieldLists().filter((item) => item.name !== clean);
  return storeFieldLists([{ name: clean, text: text.slice(0, MAX_FIELD_LIST_CHARS) }, ...others]);
}

export function deleteFieldList(name: string): FieldList[] {
  return storeFieldLists(loadFieldLists().filter((item) => item.name !== name));
}
