import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import { ApiClientError, cancelledError, networkError } from '../../src/api/errors';

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('a request without an answer', () => {
  it('says whether a request timed out, was cancelled or never reached the server', () => {
    const stopped = new AbortController();
    stopped.abort();
    expect(cancelledError(stopped.signal).kind).toBe('aborted');
    expect(cancelledError(new AbortController().signal).kind).toBe('timeout');
    expect(cancelledError(undefined).kind).toBe('timeout');
    expect(networkError('offline').kind).toBe('network');
    expect(networkError('offline').reason).toBe('offline');
    expect(networkError('offline').message).not.toContain('offline');
    expect(new ApiClientError('Not found', 404).kind).toBeUndefined();
  });
});

describe('what a failed request says', () => {
  it('says plainly why a request got no answer', () => {
    expect(networkError('Failed to fetch').message).toMatch(/^Lost the connection to the server/);
    expect(networkError('Failed to fetch').reason).toBe('Failed to fetch');
    expect(cancelledError(undefined).message).toBe('The server stopped responding.');
    const stopped = new AbortController();
    stopped.abort();
    expect(cancelledError(stopped.signal).message).toBe('The request was cancelled.');
  });
});

describe('a slow answer', () => {
  it('waits for the versions of a long document', async () => {
    vi.useFakeTimers();
    let aborted = false;
    vi.stubGlobal(
      'fetch',
      (_url: string, init: RequestInit) =>
        new Promise((_resolve, reject) => {
          init.signal?.addEventListener('abort', () => {
            aborted = true;
            reject(new DOMException('aborted', 'AbortError'));
          });
        }),
    );
    api.getDocumentVersionText('long.pdf', 'v1').catch(() => undefined);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(120_000);
  });
});
