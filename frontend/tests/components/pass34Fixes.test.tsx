import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { usePanelList } from '../../src/hooks/usePanelList';
import { readingWriter } from '../../src/utils/readingMemory';

afterEach(() => {
  vi.useRealTimers();
});

describe('pass 34: reading place', () => {
  it('writes the latest place at most every half second, and not the same one twice', () => {
    vi.useFakeTimers();
    const remember = vi.fn();
    const writer = readingWriter(remember);
    writer.remember('', 'a.pdf', 'c1');
    writer.remember('', 'a.pdf', 'c2');
    expect(remember).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    expect(remember).toHaveBeenCalledTimes(1);
    expect(remember).toHaveBeenLastCalledWith('', 'a.pdf', 'c2');
    writer.remember('', 'a.pdf', 'c2');
    vi.advanceTimersByTime(500);
    expect(remember).toHaveBeenCalledTimes(1);
    writer.remember('team', 'a.pdf', 'c3');
    writer.flush();
    expect(remember).toHaveBeenLastCalledWith('team', 'a.pdf', 'c3');
  });
});

describe('pass 34: rail lists', () => {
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
