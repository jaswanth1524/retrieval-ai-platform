import { afterEach, describe, expect, it, vi } from 'vitest';
import { safeFilename } from '../../src/utils/exportChat';

describe('pass 53: names of downloads', () => {
  it('keep the letters of every alphabet', () => {
    expect(safeFilename('docrag-Договор аренды.md')).toBe('docrag-Договор-аренды.md');
    expect(safeFilename('docrag-Größe & Maß.md')).toBe('docrag-Größe-Maß.md');
    expect(safeFilename('docrag-契約/賃貸?.md')).toBe('docrag-契約-賃貸-.md');
    expect(safeFilename('docrag-हिन्दी.md')).toBe('docrag-हिन्दी.md');
  });
});
