import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError } from '../../src/api/client';
import { useCorpus } from '../../src/hooks/useCorpus';

const api = vi.hoisted(() => ({
  listDocuments: vi.fn(),
  pollDocumentJob: vi.fn(),
  reindexDocument: vi.fn(),
  restoreDocumentVersion: vi.fn(),
  refreshDocument: vi.fn(),
}));
vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>(
    '../../src/api/client',
  );
  return { ...actual, api };
});

function setup() {
  return renderHook(() =>
    useCorpus({
      onAuthFailure: vi.fn(() => false),
      onAuthRestored: vi.fn(),
      pushToast: vi.fn(),
      pruneScopes: vi.fn(),
      removeFromScopes: vi.fn(),
    }),
  );
}

const done = { job_id: 'j', filename: 'a.pdf', state: 'done', chunks_total: 1, chunks_done: 1, error: null, result: null };

describe('pass 27: retrying a failed restore or refresh', () => {
  beforeEach(() => {
    for (const mock of Object.values(api)) mock.mockReset();
    api.listDocuments.mockResolvedValue({ filenames: ['a.pdf'] });
    api.pollDocumentJob.mockResolvedValue(done);
  });

  it('restores the same version again, not a plain re-index of the current original', async () => {
    api.restoreDocumentVersion
      .mockRejectedValueOnce(new ApiClientError('Service unavailable', 500))
      .mockResolvedValueOnce({ job_id: 'j', filename: 'a.pdf', state: 'queued' });
    const { result } = setup();
    await act(() => result.current.handleRestoreVersion('a.pdf', 'v2', ''));
    const failed = result.current.uploads[0];
    expect(failed).toMatchObject({ status: 'error', restoreVersion: 'v2' });

    await act(() => result.current.handleRetryUpload(failed.id));
    expect(api.restoreDocumentVersion).toHaveBeenCalledTimes(2);
    expect(api.restoreDocumentVersion).toHaveBeenLastCalledWith('a.pdf', 'v2', expect.anything(), '');
    expect(api.reindexDocument).not.toHaveBeenCalled();
  });

  it('fetches a refreshed document again rather than re-indexing the stored copy', async () => {
    api.refreshDocument
      .mockResolvedValueOnce({ job_id: 'j1', filename: 'a.pdf', state: 'queued' })
      .mockResolvedValueOnce({ job_id: 'j2', filename: 'a.pdf', state: 'queued' });
    api.pollDocumentJob
      .mockResolvedValueOnce({ ...done, state: 'failed', error: 'Fetch failed.' })
      .mockResolvedValue(done);
    const { result } = setup();
    await act(() => result.current.handleRefreshFromUrl('a.pdf', ''));
    const failed = result.current.uploads[0];
    expect(failed).toMatchObject({ status: 'error', refreshFromUrl: true });

    await act(() => result.current.handleRetryUpload(failed.id));
    expect(api.refreshDocument).toHaveBeenCalledTimes(2);
    expect(api.reindexDocument).not.toHaveBeenCalled();
  });
});
