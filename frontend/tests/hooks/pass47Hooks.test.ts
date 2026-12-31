import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api, getApiKey, setApiKey, setWorkspace } from '../../src/api/client';
import type { DocumentMeta } from '../../src/components/corpus/types';
import * as chatStore from '../../src/hooks/chatStore';
import { useChatPersistence } from '../../src/hooks/useChatPersistence';
import * as persistence from '../../src/hooks/chatPersistence';
import { useSavedAnswerWatch } from '../../src/hooks/useSavedAnswerWatch';
import { useWorkspaces } from '../../src/hooks/useWorkspaces';

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  setApiKey('');
  setWorkspace('');
  localStorage.clear();
});

describe('pass 47: the API client', () => {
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

  it('waits for the versions of a long document', async () => {
    vi.useFakeTimers();
    let aborted = false;
    vi.stubGlobal(
      'fetch',
      (_url: string, init: RequestInit) =>
        new Promise((_resolve, reject) => {
          init.signal?.addEventListener('abort', () => {
            aborted = true;
            reject(new DOMException('aborted', 'AbortError'));
          });
        }),
    );
    api.getDocumentVersionText('long.pdf', 'v1').catch(() => undefined);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(120_000);
  });
});

describe('pass 47: saving the history', () => {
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

describe('pass 47: saved answers', () => {
  it('are rechecked again after a busy server', async () => {
    vi.useFakeTimers();
    const recheck = vi
      .spyOn(api, 'recheckAnswer')
      .mockRejectedValueOnce(new ApiClientError('Busy', 429))
      .mockResolvedValue({
        sources: [],
        sentences: [{ sentence: 'x', status: 'unsupported' }],
        still_holds: false,
      } as never);
    const told = vi.fn();
    const meta = (uploadedAt: number) => ({ chunks: 1, uploadedAt, tags: [] }) as unknown as DocumentMeta;
    const answers = [
      {
        conversationId: 'c',
        conversationTitle: 'Leave',
        workspace: '',
        question: 'Leave?',
        turn: {
          id: 't',
          role: 'assistant' as const,
          content: '28 days [1].',
          sources: [{ source_number: 1, filename: 'a.md', page: 1, section: 'x', chunk_id: 'c1', text: 'x' }],
          timestamp: 1,
          timings: null,
          traceId: null,
          saved: true,
        },
      },
    ];
    const { rerender } = renderHook(
      ({ at }: { at: number }) =>
        useSavedAnswerWatch({
          answers,
          documents: { 'a.md': meta(at) },
          ready: true,
          workspace: '',
          onNoLongerHold: told,
        }),
      { initialProps: { at: 1 } },
    );
    rerender({ at: 2 });
    await act(async () => vi.advanceTimersByTimeAsync(10));
    expect(recheck).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTimeAsync(31_000));
    expect(recheck).toHaveBeenCalledTimes(2);
    expect(told).toHaveBeenCalledWith(1, ['a.md'], 0);
  });
});

describe('pass 47: a key kept out of the default workspace', () => {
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
