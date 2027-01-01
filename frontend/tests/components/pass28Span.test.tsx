import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';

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
