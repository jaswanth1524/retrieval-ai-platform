import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ApiClientError } from '../../src/api/client';
import { usePanelList } from '../../src/hooks/usePanelList';

describe('usePanelList', () => {
  it('loads each time the panel opens, and a Refresh beats the load it replaces', async () => {
    const resolvers: ((items: string[]) => void)[] = [];
    const signals: AbortSignal[] = [];
    const fetchItems = vi.fn(
      (signal: AbortSignal) =>
        new Promise<string[]>((resolve) => {
          signals.push(signal);
          resolvers.push(resolve);
        }),
    );
    const { result, rerender } = renderHook(
      ({ active }) => usePanelList(active, fetchItems, vi.fn(), 'Could not load.'),
      { initialProps: { active: false } },
    );
    expect(fetchItems).not.toHaveBeenCalled();

    rerender({ active: true });
    expect(fetchItems).toHaveBeenCalledTimes(1);
    act(() => result.current.load());
    expect(signals[0].aborted).toBe(true);
    // The first (aborted) load answering late doesn't overwrite the second.
    await act(async () => {
      resolvers[1](['new']);
      resolvers[0](['stale']);
    });
    expect(result.current.items).toEqual(['new']);

    // Closing the panel aborts what is in flight; reopening loads again.
    rerender({ active: false });
    rerender({ active: true });
    expect(fetchItems).toHaveBeenCalledTimes(3);
    rerender({ active: false });
    expect(signals[2].aborted).toBe(true);
  });

  it("shows the server's message and passes the error on", async () => {
    const onError = vi.fn();
    const { result } = renderHook(() =>
      usePanelList(true, () => Promise.reject(new ApiClientError('Missing key.', 401)), onError, 'Could not load.'),
    );
    await waitFor(() => expect(result.current.error).toBe('Missing key.'));
    expect(onError).toHaveBeenCalledWith(expect.any(ApiClientError));
    expect(result.current.items).toBeNull();
  });
});

describe('rail lists', () => {
  it('keep their rows while a Refresh reads them again', async () => {
    let finish: (items: string[]) => void = () => undefined;
    const fetchItems = vi
      .fn()
      .mockResolvedValueOnce(['one'])
      .mockImplementationOnce(() => new Promise<string[]>((resolve) => (finish = resolve)));
    const { result } = renderHook(() => usePanelList(true, fetchItems, vi.fn(), 'Could not load.'));
    await waitFor(() => expect(result.current.items).toEqual(['one']));
    act(() => result.current.load());
    expect(result.current.items).toEqual(['one']);
    expect(result.current.refreshing).toBe(true);
    await act(async () => finish(['two']));
    expect(result.current.items).toEqual(['two']);
    expect(result.current.refreshing).toBe(false);
  });

  it('drop another workspace’s rows at once', async () => {
    const fetchItems = vi.fn().mockResolvedValueOnce(['a']).mockImplementation(() => new Promise(() => undefined));
    const { result, rerender } = renderHook(
      ({ space }) => usePanelList(true, fetchItems, vi.fn(), 'Could not load.', space),
      { initialProps: { space: 'one' } },
    );
    await waitFor(() => expect(result.current.items).toEqual(['a']));
    rerender({ space: 'two' });
    expect(result.current.items).toBeNull();
  });
});

describe('the trace list keeps its rows while a filter re-reads it', () => {
  it('blanks only for another workspace', async () => {
    let calls = 0;
    const fetchItems = vi.fn(async () => [`row-${++calls}`]);
    const { result, rerender } = renderHook(
      ({ filter, workspace }) => usePanelList(true, fetchItems, () => undefined, 'x', `${workspace}/${filter}`, workspace),
      { initialProps: { filter: 'any', workspace: 'hr' } },
    );
    await waitFor(() => expect(result.current.items).toEqual(['row-1']));
    rerender({ filter: 'unanswered', workspace: 'hr' });
    expect(result.current.items).toEqual(['row-1']);
    await waitFor(() => expect(result.current.items).toEqual(['row-2']));
    rerender({ filter: 'unanswered', workspace: 'legal' });
    expect(result.current.items).toBeNull();
  });
});
