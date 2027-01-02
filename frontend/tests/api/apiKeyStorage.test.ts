import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, getApiKey, setApiKey, setWorkspace } from '../../src/api/client';

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  setApiKey('');
  setWorkspace('');
  localStorage.clear();
});

describe('an API key storage would not take', () => {
  it('uses a key that storage would not take', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError');
    });
    const sent = vi.fn(async (_url: string, _init?: RequestInit) => new Response('{"enabled": false, "workspaces": []}'));
    vi.stubGlobal('fetch', sent);
    setApiKey('secret');
    expect(getApiKey()).toBe('secret');
    await api.listWorkspaces();
    expect(new Headers(sent.mock.calls[0][1]?.headers).get('X-API-Key')).toBe('secret');
    setApiKey('');
    expect(getApiKey()).toBe('');
  });
});
