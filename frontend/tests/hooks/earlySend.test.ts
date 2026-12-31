import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { ChatTurn } from '../../src/components/ChatMessage';
import * as chatStore from '../../src/hooks/chatStore';
import type { Conversation } from '../../src/hooks/chatPersistence';
import { useChat } from '../../src/hooks/useChat';

/* Asking before the stored history has been read: localStorage's short copy of the
   conversation was asked in, and what came of it replaced the full one (150 turns became
   102). */

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return { ...actual, api: { ...actual.api, askQuestionStream: vi.fn() } };
});

const TIMINGS = { embed_ms: 0, search_ms: 0, rerank_ms: 0, generate_ms: 0, total_ms: 0, condense_ms: 0 };
const askMock = vi.mocked(api.askQuestionStream);
const texts = (turns: ChatTurn[]) => turns.map((turn) => turn.content);

const turns: ChatTurn[] = Array.from({ length: 150 }, (_, index) => ({
  id: `t${index}`,
  role: index % 2 ? 'assistant' : 'user',
  content: `Turn ${index}`,
  sources: [],
  timestamp: 1,
  timings: null,
  traceId: null,
}));
const chat: Conversation = { id: 'c', title: 'Chat', createdAt: 1, updatedAt: 5, turns };
const history = (conversation: Conversation) => ({
  version: 2 as const,
  activeConversationId: 'c',
  conversations: [conversation],
});

let answerRead!: (read: chatStore.ChatStoreRead) => void;

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.spyOn(chatStore, 'chatStoreAvailable').mockReturnValue(true);
  vi.spyOn(chatStore, 'saveChatStore').mockResolvedValue(true);
  vi.spyOn(chatStore, 'readChatStore').mockImplementation(
    () =>
      new Promise((resolve) => {
        answerRead = resolve;
      }),
  );
  // What localStorage keeps of it.
  localStorage.setItem('docrag-chat-history', JSON.stringify(history({ ...chat, turns: turns.slice(50) })));
  askMock.mockImplementation(async (_q, _p, _o, _f, _h, handlers) => {
    handlers.onDone?.('Answered', [], TIMINGS, 'trace');
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  askMock.mockReset();
  localStorage.clear();
});

const loaded = () =>
  act(async () => {
    answerRead({ status: 'data', value: history(chat) });
  });

describe('a question sent before the history has loaded', () => {
  it('waits for it, saying so, and is asked in the whole conversation', async () => {
    const { result } = renderHook(() => useChat());
    let asking!: Promise<unknown>;
    await act(async () => {
      asking = result.current.ask('Early');
    });
    expect(askMock).not.toHaveBeenCalled();
    expect(result.current.pending).toBe(true);
    expect(result.current.stage).toBe('loading your earlier messages…');

    await loaded();
    await act(async () => {
      await asking;
    });
    expect(askMock).toHaveBeenCalledTimes(1);
    expect(texts(result.current.turns)).toEqual([...texts(turns), 'Early', 'Answered']);
    expect(result.current.pending).toBe(false);
  });

  it('is asked in the conversation open when it was sent', async () => {
    const { result } = renderHook(() => useChat());
    let asking!: Promise<unknown>;
    await act(async () => {
      asking = result.current.ask('Early');
    });
    act(() => result.current.newConversation());
    await loaded();
    await act(async () => {
      await asking;
    });
    expect(result.current.turns).toEqual([]);
    act(() => result.current.switchConversation('c'));
    expect(texts(result.current.turns).slice(-2)).toEqual(['Early', 'Answered']);
  });

  it('keeps every turn when an answer is regenerated or a question edited', async () => {
    const { result } = renderHook(() => useChat());
    let asking!: Promise<unknown>;
    await act(async () => {
      asking = result.current.ask('Turn 148', undefined, undefined, undefined, { replacesAnswer: 't149' });
    });
    await loaded();
    await act(async () => {
      await asking;
    });
    expect(texts(result.current.turns)).toEqual([...texts(turns).slice(0, 149), 'Answered']);
  });

  it('keeps every turn before a question edited', async () => {
    const { result } = renderHook(() => useChat());
    let asking!: Promise<unknown>;
    await act(async () => {
      asking = result.current.editAndResend('t100', 'Edited');
    });
    expect(result.current.conversations).toHaveLength(1);
    await loaded();
    await act(async () => {
      await asking;
    });
    expect(texts(result.current.turns)).toEqual([...texts(turns).slice(0, 100), 'Edited', 'Answered']);
  });

  it('is not asked at all once stopped', async () => {
    const { result } = renderHook(() => useChat());
    let asking!: Promise<unknown>;
    await act(async () => {
      asking = result.current.ask('Early');
    });
    await act(async () => {
      result.current.cancel();
      await asking;
    });
    expect(result.current.pending).toBe(false);
    await loaded();
    expect(askMock).not.toHaveBeenCalled();
    expect(texts(result.current.turns)).toEqual(texts(turns));
  });

  it('goes after a few seconds when the history never loads, and a late one is joined in order', async () => {
    const { result } = renderHook(() => useChat());
    let asking!: Promise<unknown>;
    await act(async () => {
      asking = result.current.ask('Early');
    });
    expect(result.current.readyToAsk).toBe(false);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(result.current.readyToAsk).toBe(true);
    await act(async () => {
      await asking;
    });
    expect(askMock).toHaveBeenCalledTimes(1);

    await loaded();
    expect(texts(result.current.turns)).toEqual([...texts(turns), 'Early', 'Answered']);
  });

  it('goes at once when the history cannot be read', async () => {
    const { result } = renderHook(() => useChat());
    let asking!: Promise<unknown>;
    await act(async () => {
      asking = result.current.ask('Early');
    });
    await act(async () => {
      answerRead({ status: 'failed' });
    });
    await act(async () => {
      await asking;
    });
    expect(askMock).toHaveBeenCalledTimes(1);
  });
});
