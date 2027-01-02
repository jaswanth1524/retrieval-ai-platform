import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { DocumentMeta } from '../../src/components/corpus/types';
import { keepUnchanged } from '../../src/hooks/useCorpus';

afterEach(() => vi.restoreAllMocks());

describe('the corpus listing', () => {
  it('is not sent again when unchanged, until what is held changes', async () => {
    const { forgetListing } = await import('../../src/api/client');
    forgetListing();
    const seen: (string | null)[] = [];
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => {
      const sent = new Headers((init as RequestInit).headers).get('If-None-Match');
      seen.push(sent);
      if (sent === '"v1"') return new Response(null, { status: 304, headers: { ETag: '"v1"' } });
      return new Response(JSON.stringify({ filenames: ['a.md'] }), {
        status: 200,
        headers: { ETag: '"v1"', 'Content-Type': 'application/json' },
      });
    });
    const { rememberListing } = await import('../../src/api/client');
    const first = await api.listDocuments(undefined, '');
    expect(first?.filenames).toEqual(['a.md']);
    // Not applied (dropped, or its body never came): the next is asked in full.
    expect((await api.listDocuments(undefined, ''))?.filenames).toEqual(['a.md']);
    rememberListing('', first!);
    expect(await api.listDocuments(undefined, '')).toBeNull();
    forgetListing('');
    expect((await api.listDocuments(undefined, ''))?.filenames).toEqual(['a.md']);
    expect(seen).toEqual([null, null, '"v1"', null]);
    fetchMock.mockRestore();
  });
});

const meta = (chunks: number, tags: string[] = []): DocumentMeta => ({
  chunks,
  stale: false,
  reindexable: false,
  tags,
});

describe('a listing that says the same', () => {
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
