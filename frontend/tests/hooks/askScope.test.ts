import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useChat } from '../../src/hooks/useChat';
import { isEmptyScope, sanitizeTurn } from '../../src/hooks/chatPersistence';
import type { ChatTurn } from '../../src/components/ChatMessage';
import { ApiClientError, api, setWorkspace } from '../../src/api/client';
import type { QuestionStreamHandlers } from '../../src/api/client';
import type { TimingsResponse } from '../../src/api/types';

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return { ...actual, api: { ...actual.api, askQuestionStream: vi.fn() } };
});

const askQuestionStreamMock = vi.mocked(api.askQuestionStream);

const ZERO_TIMINGS: TimingsResponse = {
  embed_ms: 0,
  search_ms: 0,
  rerank_ms: 0,
  generate_ms: 0,
  total_ms: 0,
  condense_ms: 0,
};

afterEach(() => {
  askQuestionStreamMock.mockReset();
  localStorage.clear();
  setWorkspace('');
});

describe('where a question is asked', () => {
  it('a busy retry asks in the workspace the question was asked in', async () => {
    vi.useFakeTimers();
    try {
      setWorkspace('legal');
      const workspaces: (string | undefined)[] = [];
      askQuestionStreamMock
        .mockImplementationOnce(async (_q, _p, _o, _f, _h, _handlers, _signal, options) => {
          workspaces.push(options?.workspace);
          throw new ApiClientError('Busy', 429, 2);
        })
        .mockImplementationOnce(async (_q, _p, _o, _f, _h, handlers: QuestionStreamHandlers, _s, options) => {
          workspaces.push(options?.workspace);
          handlers.onDone?.('Ten days [1].', [], ZERO_TIMINGS, 't1', false, {});
        });
      const { result } = renderHook(() => useChat());
      let asked!: Promise<void>;
      act(() => {
        asked = result.current.ask('Leave?');
      });
      await act(async () => {
        await Promise.resolve();
      });
      // The reader moves to another workspace during the countdown.
      setWorkspace('archive');
      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
        await asked;
      });
      expect(workspaces).toEqual(['legal', 'legal']);
    } finally {
      vi.useRealTimers();
    }
  });

  it('picked passages left out are kept on the answer, and survive a reload', async () => {
    askQuestionStreamMock.mockImplementationOnce(
      async (_q, _p, _o, _f, _h, handlers: QuestionStreamHandlers) => {
        handlers.onDone?.('Alpha [1].', [], ZERO_TIMINGS, 't1', false, { passagesLeftOut: 3 });
      },
    );
    const { result } = renderHook(() => useChat());
    await act(async () => {
      await result.current.ask('Alpha?');
    });
    const answer = result.current.turns.find((t) => t.role === 'assistant')!;
    expect(answer.passagesLeftOut).toBe(3);
    expect(sanitizeTurn(answer)?.passagesLeftOut).toBe(3);
    expect(sanitizeTurn({ ...answer, passagesLeftOut: -1 } as ChatTurn)?.passagesLeftOut).toBeUndefined();
  });
});

describe('a new chat’s scope', () => {
  it('a new chat over an empty one clears its dates and pages too', () => {
    const { result } = renderHook(() => useChat());
    act(() => {
      result.current.setScope({ filenames: [], tags: [], uploadedBefore: 1_700_000_000 });
    });
    expect(isEmptyScope(result.current.scope)).toBe(false);
    act(() => result.current.newConversation());
    expect(isEmptyScope(result.current.scope)).toBe(true);
  });
});
