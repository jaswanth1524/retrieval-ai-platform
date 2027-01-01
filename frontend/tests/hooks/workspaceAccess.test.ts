import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, setWorkspace } from '../../src/api/client';
import { useWorkspaces } from '../../src/hooks/useWorkspaces';

afterEach(() => {
  vi.restoreAllMocks();
  setWorkspace('');
  localStorage.clear();
  vi.useRealTimers();
});

describe('a key kept out of the default workspace', () => {
  it('opens an old chat of the default workspace without going there', async () => {
    vi.spyOn(api, 'listWorkspaces').mockResolvedValue({ enabled: true, workspaces: ['legal'] });
    setWorkspace('legal');
    const pushToast = vi.fn();
    const { result } = renderHook(() =>
      useWorkspaces({
        enabled: true,
        apiStatus: 'ok',
        conversationWorkspace: '',
        activeConversationId: 'c1',
        defaultAllowed: false,
        newConversation: vi.fn(),
        relistCorpus: vi.fn(async () => {}),
        noteAuthFailure: vi.fn(() => false),
        pushToast,
      }),
    );
    await waitFor(() => expect(pushToast).toHaveBeenCalledTimes(1));
    expect(result.current.workspace).toBe('legal');
    expect(pushToast.mock.calls[0][0].body).toContain('new questions go to legal');
  });
});

describe('workspace list', () => {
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
