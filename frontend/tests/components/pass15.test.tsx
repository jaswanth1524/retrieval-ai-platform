import { describe, expect, it } from 'vitest';
import type { DocumentMeta } from '../../src/components/corpus/types';
import { keepUnchanged } from '../../src/hooks/useCorpus';

const meta = (chunks: number, tags: string[] = []): DocumentMeta => ({
  chunks,
  stale: false,
  reindexable: false,
  tags,
});

describe('pass 15', () => {
  it('an unchanged listing keeps its objects, and a changed record only that one', () => {
    const prev = { 'a.md': meta(3, ['hr']), 'b.md': meta(5) };
    expect(keepUnchanged(prev, { 'a.md': meta(3, ['hr']), 'b.md': meta(5) })).toBe(prev);

    const next = keepUnchanged(prev, { 'a.md': meta(3, ['hr']), 'b.md': meta(6) });
    expect(next).not.toBe(prev);
    expect(next['a.md']).toBe(prev['a.md']);
    expect(next['b.md'].chunks).toBe(6);
    expect(keepUnchanged(prev, { 'a.md': meta(3, ['hr']) })).not.toBe(prev);
  });
});
