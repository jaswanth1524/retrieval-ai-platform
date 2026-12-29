import type { CitedCalculation } from '../api/types';

/** "Calculated from 412 rows; 3 skipped". */
export function calculationNote({ rows_used, rows_skipped }: CitedCalculation): string {
  const rows = `${rows_used.toLocaleString('en-US')} ${rows_used === 1 ? 'row' : 'rows'}`;
  const skipped = rows_skipped > 0 ? `; ${rows_skipped.toLocaleString('en-US')} skipped` : '';
  return `Calculated from ${rows}${skipped}`;
}
