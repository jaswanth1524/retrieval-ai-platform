import { afterEach, describe, expect, it, vi } from 'vitest';
import { csvCell } from '../../src/utils/csv';
import { safeFilename } from '../../src/utils/exportChat';
import { formatRelativeTime } from '../../src/utils/relativeTime';

describe('pass 53: names of downloads', () => {
  it('keep the letters of every alphabet', () => {
    expect(safeFilename('docrag-Договор аренды.md')).toBe('docrag-Договор-аренды.md');
    expect(safeFilename('docrag-Größe & Maß.md')).toBe('docrag-Größe-Maß.md');
    expect(safeFilename('docrag-契約/賃貸?.md')).toBe('docrag-契約-賃貸-.md');
    expect(safeFilename('docrag-हिन्दी.md')).toBe('docrag-हिन्दी.md');
  });
});

describe('pass 53: a number in a CSV', () => {
  it('stays a number when it is negative, and a formula stays text', () => {
    expect(['-5', '-1,200.50', '-5.5%', -7].map(csvCell)).toEqual(['-5', '"-1,200.50"', '-5.5%', '-7']);
    expect(['=1+1', '-1+2', '@SUM(A1)', '+44 20 7946', '-'].map(csvCell)).toEqual([
      "'=1+1",
      "'-1+2",
      "'@SUM(A1)",
      "'+44 20 7946",
      "'-",
    ]);
  });
});

describe('pass 53: dates', () => {
  it('from another year say which', () => {
    const now = new Date(2026, 0, 20).getTime();
    expect(formatRelativeTime(new Date(2025, 2, 5).getTime(), now)).toContain('2025');
    expect(formatRelativeTime(new Date(2026, 0, 5).getTime(), now)).not.toContain('2026');
  });
});
