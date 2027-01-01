import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import { useWorkspaces } from '../../src/hooks/useWorkspaces';
import { createLimiter } from '../../src/utils/pool';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('pass 35: upload limiter', () => {
  it('never runs more than its limit, even when a run starts as a slot is handed on', async () => {
    const limiter = createLimiter(1);
    let running = 0;
    let most = 0;
    const releases: Array<() => void> = [];
    const task = () =>
      new Promise<void>((resolve) => {
        running += 1;
        most = Math.max(most, running);
        releases.push(() => {
          running -= 1;
          resolve();
        });
      });
    const first = limiter.run(task);
    const second = limiter.run(task);
    await Promise.resolve();
    releases.shift()?.();
    // Started in the same tick the first one's slot went to the second.
    const third = limiter.run(task);
    await waitFor(() => expect(releases).toHaveLength(1));
    releases.shift()?.();
    await waitFor(() => expect(releases).toHaveLength(1));
    releases.shift()?.();
    await Promise.all([first, second, third]);
    expect(most).toBe(1);
  });
});

describe('pass 35: workspace list', () => {
  it('reads the list again after a failed first read', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const list = vi
      .spyOn(api, 'listWorkspaces')
      .mockRejectedValueOnce(new Error('blip'))
      .mockResolvedValue({ enabled: true, workspaces: ['team'] } as never);
    const { result } = renderHook(() =>
      useWorkspaces({
        enabled: true,
        apiStatus: 'ok',
        conversationWorkspace: undefined,
        activeConversationId: null,
        newConversation: vi.fn(),
        relistCorpus: vi.fn(),
        noteAuthFailure: vi.fn(() => false),
        pushToast: vi.fn(),
        onSwitched: vi.fn(),
      } as never),
    );
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2500);
    });
    await waitFor(() => expect(result.current.workspaces).toEqual(['team']));
  });
});
