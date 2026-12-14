/** Structured extraction's fields as typed, and its table as CSV. */
import type { ExtractionResponse, ExtractionRowResponse } from '../api/types';
import { toCsv } from './csv';

/** The server's limit (EXTRACTION_MAX_FIELDS). */
export const MAX_EXTRACTION_FIELDS = 20;

/** ``name: what to look for`` lines as fields (a line without a colon is a name). */
export function parseFields(text: string): { name: string; description: string }[] {
  const seen = new Set<string>();
  const fields: { name: string; description: string }[] = [];
  for (const line of text.split('\n')) {
    const [rawName, ...rest] = line.split(':');
    const name = rawName.trim().replace(/[^\w -]/g, '').slice(0, 64).trim();
    if (!name || seen.has(name.toLowerCase())) continue;
    seen.add(name.toLowerCase());
    fields.push({ name, description: rest.join(':').trim().slice(0, 300) });
  }
  return fields.slice(0, MAX_EXTRACTION_FIELDS);
}

function cell(row: ExtractionRowResponse, field: string): string {
  const value = row.values?.find((item) => item.field === field);
  if (row.error) return '';
  if (!value || value.status === 'not_found') return '';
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
      return (value?.sources ?? []).map((source) => `p. ${source.page}`).join('; ');
    }),
    row.error ?? '',
  ]);
  return toCsv(headers, rows);
}
