import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useCorpus } from '../../src/hooks/useCorpus';

const api = vi.hoisted(() => ({
  listDocuments: vi.fn(),
  deleteDocument: vi.fn(),
  setDocumentTags: vi.fn(),
  reindexStaleDocuments: vi.fn(),
}));
vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>(
    '../../src/api/client',
  );
  return { ...actual, api };
});

const listing = (filenames: string[], tags: Record<string, string[]> = {}) => ({
  filenames,
  chunk_counts: {},
  tags,
});

async function setup(first: unknown, pushToast = vi.fn()) {
  const callbacks = {
    onAuthFailure: vi.fn(() => false),
    onAuthRestored: vi.fn(),
    pushToast,
    pruneScopes: vi.fn(),
    removeFromScopes: vi.fn(),
  };
  const { result } = renderHook(() => useCorpus(callbacks));
  api.listDocuments.mockResolvedValueOnce(first);
  await act(() => result.current.refreshDocuments());
  return result;
}

/** A listing asked for now and answered later. */
function slowListing(result: Awaited<ReturnType<typeof setup>>) {
  let answer!: (value: unknown) => void;
  api.listDocuments.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
  let done!: Promise<void>;
  act(() => {
    done = result.current.refreshDocuments();
  });
  return async (value: unknown) => {
    answer(value);
    await act(() => done);
  };
}

describe('a change made while the list is being read', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset();
  });

  it('new tags are not replaced by the older ones that listing carries', async () => {
    const result = await setup(listing(['a.md'], { 'a.md': ['old'] }));
    const answerOldListing = slowListing(result);
    api.setDocumentTags.mockResolvedValue({ filename: 'a.md', tags: ['new'] });
    await act(() => result.current.handleSetTags('a.md', ['new']));
    api.listDocuments.mockResolvedValueOnce(listing(['a.md'], { 'a.md': ['new'] }));

    await answerOldListing(listing(['a.md'], { 'a.md': ['old'] }));

    expect(result.current.documents['a.md'].tags).toEqual(['new']);
    expect(api.listDocuments).toHaveBeenCalledTimes(3);
  });

  it('an "unchanged" answer to the older listing is read again too', async () => {
    const result = await setup(listing(['a.md'], { 'a.md': ['old'] }));
    const answerOldListing = slowListing(result);
    api.setDocumentTags.mockResolvedValue({ filename: 'a.md', tags: ['new'] });
    await act(() => result.current.handleSetTags('a.md', ['new']));
    api.listDocuments.mockResolvedValueOnce(listing(['a.md', 'b.md'], { 'a.md': ['new'] }));

    await answerOldListing(null);

    expect(result.current.indexedFilenames).toEqual(['a.md', 'b.md']);
  });

  it('a delete reads the list again, so a document added elsewhere shows', async () => {
    const result = await setup(listing(['a.md', 'gone.md']));
    const answerOldListing = slowListing(result);
    api.deleteDocument.mockResolvedValue({ filename: 'gone.md', points_deleted: 1 });
    await act(() => result.current.handleDeleteDocument('gone.md'));
    api.listDocuments.mockResolvedValueOnce(listing(['a.md', 'new.md']));

    await answerOldListing(listing(['a.md', 'gone.md', 'new.md']));

    expect(result.current.indexedFilenames).toEqual(['a.md', 'new.md']);
  });
});

describe('re-indexing every out-of-date document', () => {
  it('names the ones no original is kept of', async () => {
    const pushToast = vi.fn();
    const result = await setup(listing(['a.md', 'b.md']), pushToast);
    api.listDocuments.mockResolvedValue(listing(['a.md', 'b.md']));
    api.reindexStaleDocuments.mockResolvedValue({ jobs: [], deferred: [], no_original: ['a.md'] });

    await act(() => result.current.handleReindexAllStale());

    expect(pushToast).toHaveBeenCalledTimes(1);
    expect(pushToast.mock.calls[0][0]).toMatchObject({
      tone: 'warn',
      title: '1 document must be uploaded again',
      body: 'No original is kept to re-index from: a.md',
    });
  });

  it('names the ones whose original is older than what is indexed', async () => {
    const pushToast = vi.fn();
    const result = await setup(listing(['a.md', 'b.md']), pushToast);
    api.listDocuments.mockResolvedValue(listing(['a.md', 'b.md']));
    api.reindexStaleDocuments.mockResolvedValue({ jobs: [], deferred: [], originals_outdated: ['b.md'] });

    await act(() => result.current.handleReindexAllStale());

    expect(pushToast.mock.calls.map(([toast]) => [toast.tone, toast.body])).toEqual([
      ['warn', 'The original kept is older than what is indexed: b.md'],
    ]);
  });
});

describe('two listings at once', () => {
  beforeEach(() => {
    api.listDocuments.mockReset();
  });

  it('a listing replaced by one that failed has failed too', async () => {
    const callbacks = {
      onAuthFailure: vi.fn(() => false),
      onAuthRestored: vi.fn(),
      pushToast: vi.fn(),
      pruneScopes: vi.fn(),
      removeFromScopes: vi.fn(),
    };
    const { result } = renderHook(() => useCorpus(callbacks));
    let answer!: (value: unknown) => void;
    api.listDocuments.mockReturnValueOnce(new Promise((resolve) => (answer = resolve)));
    api.listDocuments.mockRejectedValueOnce(new Error('500'));

    await act(async () => {
      const older = result.current.refreshDocuments();
      const newer = result.current.refreshDocuments();
      const outcomes = Promise.allSettled([older, newer]);
      answer({ filenames: ['a.md'], chunk_counts: {}, tags: {} });
      expect((await outcomes).map((outcome) => outcome.status)).toEqual(['rejected', 'rejected']);
    });
  });
});
