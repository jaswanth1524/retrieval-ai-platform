import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useCorpus } from '../../src/hooks/useCorpus';
import { refreshSummary } from '../../src/utils/urlRefresh';

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });

function corpus() {
  const pushToast = vi.fn();
  const { result } = renderHook(() =>
    useCorpus({
      onAuthFailure: vi.fn(() => false),
      onAuthRestored: vi.fn(),
      pushToast,
      pruneScopes: vi.fn(),
      removeFromScopes: vi.fn(),
    }),
  );
  return { result, pushToast };
}

describe('refreshing a document whose address leads elsewhere', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('says where, and takes the new address only when asked to', async () => {
    const detail = "The address of 'a.html' now leads to another page: https://login.example/x.";
    const fetched = vi
      .fn()
      .mockResolvedValueOnce(json(409, { detail, redirected_to: 'https://login.example/x' }))
      .mockResolvedValueOnce(json(200, { filename: 'a.html', unchanged: true }));
    vi.stubGlobal('fetch', fetched);
    const { result, pushToast } = corpus();

    await act(() => result.current.handleRefreshFromUrl('a.html', 'team'));
    expect(fetched.mock.calls[0][1].body).toBeUndefined();
    const toast = pushToast.mock.calls[0][0];
    expect(`${toast.title} ${toast.body}`).toContain('https://login.example/x');
    expect(toast.sticky).toBe(true);
    expect(toast.action.label).toBe('Use the new address');

    await act(async () => toast.action.run());
    const [url, init] = fetched.mock.calls[1];
    expect(url).toContain('/documents/a.html/refresh');
    expect(JSON.parse(init.body)).toEqual({ accept_redirect: true });
    expect(new Headers(init.headers).get('X-Workspace')).toBe('team');
  });

  it('offers nothing for any other refusal', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(json(409, { detail: 'being indexed' })));
    const { result, pushToast } = corpus();
    await act(() => result.current.handleRefreshFromUrl('a.html'));
    expect(pushToast.mock.calls[0][0].body).toBe('being indexed');
    expect(pushToast.mock.calls[0][0].action).toBeUndefined();
  });

  it("the card doesn't call it unchanged", () => {
    const now = 1_700_000_000_000;
    const said = refreshSummary({ last_checked: now / 1000 - 60, last_outcome: 'redirected' }, now);
    expect(said).toContain('leads to another page');
    expect(said).not.toContain('unchanged');
  });
});
