import { act, renderHook, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { TraceDetailResponse } from '../../src/api/types';
import { useTrace } from '../../src/hooks/useTrace';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('pass 37: a trace is read from the workspace it was recorded in', () => {
  it('asks that workspace, and again when it changes', async () => {
    const trace = { trace_id: 't1' } as unknown as TraceDetailResponse;
    const getTrace = vi.spyOn(api, 'getTrace').mockImplementation((_id, _signal, workspace) =>
      workspace === 'legal'
        ? Promise.resolve(trace)
        : Promise.reject(Object.assign(new Error('gone'), { statusCode: 404 })),
    );
    const { result, rerender } = renderHook(({ workspace }) => useTrace('t-pass37', true, workspace), {
      initialProps: { workspace: 'hr' },
    });
    await waitFor(() => expect(result.current.status).not.toBe('loading'));
    rerender({ workspace: 'legal' });
    await waitFor(() => expect(result.current.status).toBe('ready'));
    expect(getTrace).toHaveBeenLastCalledWith('t-pass37', expect.anything(), 'legal');
  });
});

describe('pass 37: a shared conversation is filed where it was shared from', () => {
  it('keeps the share’s workspace, not the one in use', async () => {
    const { useRef, useState } = await import('react');
    const { useConversationActions } = await import('../../src/hooks/useConversationActions');
    const { emptyStorage } = await import('../../src/hooks/chat/persist');
    const { setWorkspace } = await import('../../src/api/client');
    setWorkspace('hr');
    try {
      const { result } = renderHook(() => {
        const [storage, setStorage] = useState(emptyStorage);
        const ref = useRef(storage);
        ref.current = storage;
        const streaming = useRef<string | null>(null);
        return { storage, actions: useConversationActions(setStorage, ref, streaming) };
      });
      const { turnsFromShare } = await import('../../src/utils/shares');
      const turns = turnsFromShare({
        id: 's1',
        title: 'Shared',
        workspace: 'legal',
        created_at: 0,
        created_by: 'full',
        turns: 1,
        conversation: [{ question: 'Leave?', answer: 'Twenty days.', sources: [] }],
      });
      act(() => {
        result.current.actions.importConversations([
          { raw: { turns }, title: 'Shared', workspace: 'legal' },
          { raw: { turns }, title: 'From a file' },
        ]);
      });
      const filed = Object.fromEntries(
        result.current.storage.conversations.map((c) => [c.title, c.workspace]),
      );
      expect(filed).toEqual({ Shared: 'legal', 'From a file': 'hr' });
    } finally {
      setWorkspace('');
    }
  });
});
