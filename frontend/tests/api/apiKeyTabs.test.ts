import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, getApiKey, getApiKeyVersion, onApiKeyChange, rememberListing, setApiKey } from '../../src/api/client';

/* The API key set, changed or cleared in another tab. */

const KEY = 'docrag-api-key';

/** What the browser does in this tab when another one writes localStorage. */
function elsewhere(key: string | null, change: () => void) {
  change();
  window.dispatchEvent(new StorageEvent('storage', { key, newValue: key && localStorage.getItem(key) }));
}

afterEach(() => {
  setApiKey('');
  localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('the API key changed in another tab', () => {
  it('is told to whoever keeps what the old key read', () => {
    setApiKey('old');
    const version = getApiKeyVersion();
    const told = vi.fn();
    const stop = onApiKeyChange(told);
    elsewhere(KEY, () => localStorage.setItem(KEY, 'new'));
    stop();

    expect(getApiKey()).toBe('new');
    expect(getApiKeyVersion()).toBe(version + 1);
    expect(told).toHaveBeenCalledExactlyOnceWith(true);
  });

  it('counts when all of this site’s storage is cleared there', () => {
    setApiKey('old');
    const told = vi.fn();
    const stop = onApiKeyChange(told);
    elsewhere(null, () => localStorage.clear());
    expect(getApiKey()).toBe('');
    expect(told).toHaveBeenCalledTimes(1);

    // Cleared again with no key there: nothing changed.
    elsewhere(null, () => localStorage.clear());
    elsewhere('docrag-theme', () => localStorage.setItem('docrag-theme', 'dark'));
    stop();
    expect(told).toHaveBeenCalledTimes(1);
  });

  it('replaces a key this tab could only keep for itself', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementationOnce(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    setApiKey('mine only');
    expect(getApiKey()).toBe('mine only');
    elsewhere(KEY, () => localStorage.setItem(KEY, 'new'));
    expect(getApiKey()).toBe('new');
  });

  it('asks for the whole listing again, not whether the old one changed', async () => {
    const sent: (string | null)[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_url: string, init?: RequestInit) => {
        sent.push(new Headers(init?.headers).get('If-None-Match'));
        return new Response(JSON.stringify({ filenames: [] }), { status: 200, headers: { ETag: '"one"' } });
      }),
    );
    rememberListing('', (await api.listDocuments())!);
    await api.listDocuments();
    elsewhere(KEY, () => localStorage.setItem(KEY, 'new'));
    await api.listDocuments();
    expect(sent).toEqual([null, '"one"', null]);
  });
});
