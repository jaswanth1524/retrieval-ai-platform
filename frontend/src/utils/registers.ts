import type { RegisterResponse, RegisterRowResponse } from '../api/types';
import { rowNote } from './extraction';

export interface RegisterFilter {
  field: string;
  /** A label of FILTER_OPERATIONS. */
  operation: string;
  value: string;
}

/** What a filter can ask, and the server's sign for it. */
export const FILTER_OPERATIONS: { label: string; sign: string; date?: boolean }[] = [
  { label: 'contains', sign: '~' },
  { label: 'is', sign: '=' },
  { label: 'at least', sign: '>=' },
  { label: 'at most', sign: '<=' },
  { label: 'on or after', sign: '>=', date: true },
  { label: 'on or before', sign: '<=', date: true },
];

export const operationOf = (label: string) =>
  FILTER_OPERATIONS.find((each) => each.label === label) ?? FILTER_OPERATIONS[0];

// api/register_values.py's MAX_FILTERS.
export const MAX_REGISTER_FILTERS = 10;

export interface RegisterView {
  filters: RegisterFilter[];
  sort: string | null;
  descending: boolean;
}

export const PLAIN_VIEW: RegisterView = { filters: [], sort: null, descending: false };

/** The filters and order as the server takes them (the table's and the CSV's alike). */
export function viewQuery(view: RegisterView): URLSearchParams {
  const query = new URLSearchParams();
  for (const each of view.filters) {
    query.append('filter', `${each.field} ${operationOf(each.operation).sign} ${each.value}`);
  }
  if (view.sort !== null) {
    query.set('sort', view.sort);
    if (view.descending) query.set('descending', 'true');
  }
  return query;
}

/** "12 documents, 2 to read, 1 not read": and what it covers, and whether it is kept up. */
export function registerStatus(register: RegisterResponse): string {
  const covers = register.all_documents
    ? 'every document here'
    : register.tags?.length
      ? `documents tagged ${register.tags.join(', ')}`
      : 'the documents it was made from';
  return [
    `${register.documents} document(s): ${covers}`,
    register.waiting ? `${register.waiting} to read` : '',
    register.failed ? `${register.failed} couldn’t be read` : '',
    register.updating ? '' : 'not kept up to date: extraction is off on this server',
  ]
    .filter(Boolean)
    .join(' · ');
}

/** What to know of a row beside its values; a state this page doesn't know says nothing. */
export function registerRowNote(row: RegisterRowResponse): string {
  const state = row.state === 'changed' ? 'the document changed since, to be read again' : '';
  // A failed one with values shows its last good reading.
  const failed = row.state === 'failed' && row.values?.length ? `not read again: ${row.error ?? 'failed'}` : '';
  const { error: _error, ...rest } = row;
  return [state, failed, rowNote({ ...rest, values: [] })].filter(Boolean).join('; ');
}
