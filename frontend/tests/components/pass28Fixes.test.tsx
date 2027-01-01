import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import { useConnectionMonitor } from '../../src/hooks/useConnectionMonitor';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('useConnectionMonitor', () => {
  it('checks at once when the tab comes back into view', async () => {
    vi.useFakeTimers();
    const health = vi.spyOn(api, 'health').mockRejectedValue(new ApiClientError('down'));
    const { result } = renderHook(() => useConnectionMonitor(true));
    expect(health).not.toHaveBeenCalled();
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(health).toHaveBeenCalledTimes(1);
    expect(result.current).toBe(true);
  });
});
