import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  CORPUS_REFRESH_MIN_INTERVAL_MS,
  useCorpusAutoRefresh,
} from '../../src/hooks/useCorpusAutoRefresh';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('useCorpusAutoRefresh', () => {
  it('re-lists when the tab comes back, at most once per interval, and after an outage', () => {
    vi.useFakeTimers();
    const refresh = vi.fn(async () => {});
    let visibility: DocumentVisibilityState = 'visible';
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
    const { rerender } = renderHook(
      ({ lost }: { lost: boolean }) => useCorpusAutoRefresh(true, lost, refresh),
      { initialProps: { lost: false } },
    );
    const show = () => {
      visibility = 'visible';
      document.dispatchEvent(new Event('visibilitychange'));
    };
    show();
    expect(refresh).not.toHaveBeenCalled(); // boot has just listed
    vi.advanceTimersByTime(CORPUS_REFRESH_MIN_INTERVAL_MS + 1);
    show();
    expect(refresh).toHaveBeenCalledTimes(1);
    show();
    expect(refresh).toHaveBeenCalledTimes(1);

    rerender({ lost: true });
    rerender({ lost: false });
    expect(refresh).toHaveBeenCalledTimes(2);
  });
});
