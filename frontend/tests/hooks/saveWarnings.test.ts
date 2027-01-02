import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as chatStore from '../../src/hooks/chatStore';
import { useChatPersistence } from '../../src/hooks/useChatPersistence';
import * as persistence from '../../src/hooks/chatPersistence';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('saving the history', () => {
  const chats: persistence.ChatStorageV2 = {
    version: 2,
    activeConversationId: 'c1',
    conversations: [{ id: 'c1', title: 'Leave', createdAt: 1, updatedAt: 2, turns: [
      { id: 'u1', role: 'user', content: 'Q', sources: [], timestamp: 1, timings: null, traceId: null },
    ] }],
  };

  function save(whole: boolean, compact: 'partial' | 'failed' = 'partial') {
    vi.spyOn(chatStore, 'chatStoreAvailable').mockReturnValue(true);
    vi.spyOn(chatStore, 'readChatStore').mockResolvedValue({ status: 'data', value: null } as never);
    const saved = vi.spyOn(chatStore, 'saveChatStore').mockResolvedValue(whole as never);
    vi.spyOn(persistence, 'persistStorage').mockReturnValue(compact);
    const seen: boolean[] = [];
    const refs = {
      storageRef: { current: chats },
      streamingTurnIdRef: { current: null },
      streamingConversationIdRef: { current: null },
      bufferedDeltaRef: { current: '' },
      regeneratingRef: { current: null },
      runsRef: { current: new Map() },
    };
    const { result, rerender } = renderHook(
      (storage) => {
        const state = useChatPersistence(storage, vi.fn(), false, refs);
        seen.push(state.persistPartial);
        return state;
      },
      { initialProps: chats },
    );
    return { result, rerender, saved, seen };
  }

  it('never says "only partly saved" of a history saved whole', async () => {
    const { saved, seen } = save(true);
    await waitFor(() => expect(saved).toHaveBeenCalled());
    await act(async () => {});
    expect(seen).not.toContain(true);
  });

  it('says so once the full copy could not be written', async () => {
    const { result } = save(false);
    await waitFor(() => expect(result.current.persistPartial).toBe(true));
  });

  it('takes the warnings back once a later save holds everything', async () => {
    const { result, rerender, saved } = save(false, 'failed');
    await waitFor(() => expect(result.current.persistError).toBe(true));
    expect(result.current.persistPartial).toBe(true);
    saved.mockResolvedValue(true as never);
    rerender({ ...chats });
    await waitFor(() => expect(result.current.persistPartial).toBe(false));
    expect(result.current.persistError).toBe(false);
  });
});
