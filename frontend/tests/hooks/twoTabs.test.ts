import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { QuestionStreamHandlers } from '../../src/api/client';
import type { ChatTurn } from '../../src/components/ChatMessage';
import type { Conversation } from '../../src/hooks/chatPersistence';
import { useChat } from '../../src/hooks/useChat';

/* Another tab's saves arriving while, and just after, this one answers. The random
   versions of the same are in twoTabsRandom.test.ts. */

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return { ...actual, api: { ...actual.api, askQuestionStream: vi.fn() } };
});

const TIMINGS = { embed_ms: 0, search_ms: 0, rerank_ms: 0, generate_ms: 0, total_ms: 0, condense_ms: 0 };
const askMock = vi.mocked(api.askQuestionStream);

const turn = (id: string, role: ChatTurn['role'], content: string, more: Partial<ChatTurn> = {}): ChatTurn => ({
  id,
  role,
  content,
  sources: [],
  timestamp: Date.now(),
  timings: null,
  traceId: null,
  ...more,
});

const before = () => [
  turn('q0', 'user', 'First question'),
  turn('a0', 'assistant', 'First answer'),
  turn('q1', 'user', 'Second question'),
  turn('a1', 'assistant', 'Second answer'),
];
const theirTurns = () => [turn('q2', 'user', 'Asked there'), turn('a2', 'assistant', 'Answered there')];

function start(turns: ChatTurn[] = before()) {
  const chat: Conversation = { id: 'c', title: 'Chat', createdAt: 1, updatedAt: 2, turns };
  localStorage.setItem(
    'docrag-chat-history',
    JSON.stringify({ version: 2, activeConversationId: 'c', conversations: [chat] }),
  );
  const { result } = renderHook(() => useChat());
  return { result, chat };
}

function otherTabSaves(conversations: Conversation[], deleted: { id: string; at: number }[] = []) {
  act(() => {
    window.dispatchEvent(
      new StorageEvent('storage', {
        key: 'docrag-chat-history',
        newValue: JSON.stringify({ version: 2, activeConversationId: 'c', conversations, deleted }),
      }),
    );
  });
}

/** Begins ``ask`` and leaves its stream open. */
function open(ask: () => Promise<unknown>) {
  let handlers!: QuestionStreamHandlers;
  let resolve!: () => void;
  let reject!: (reason: unknown) => void;
  askMock.mockImplementation((_q, _p, _o, _f, _h, given, signal) => {
    handlers = given as QuestionStreamHandlers;
    return new Promise<void>((yes, no) => {
      resolve = yes;
      reject = no;
      (signal as AbortSignal | undefined)?.addEventListener('abort', () =>
        no(new DOMException('Aborted', 'AbortError')),
      );
    });
  });
  let running!: Promise<unknown>;
  act(() => {
    running = ask();
  });
  act(() => {
    handlers.onSources?.([], 'trace');
    handlers.onDelta?.('Answered');
  });
  return {
    done: async (answer = 'Answered here') => {
      act(() => handlers.onDone?.(answer, [], TIMINGS, 'trace'));
      await act(async () => {
        resolve();
        await running;
      });
    },
    fail: async () => {
      await act(async () => {
        reject(new Error('Connection lost'));
        await running;
      });
    },
    settled: async () => {
      await act(async () => {
        await running;
      });
    },
  };
}

const texts = (turns: ChatTurn[]) => turns.map((each) => each.content);
const savedChat = (id = 'c') =>
  (JSON.parse(localStorage.getItem('docrag-chat-history')!) as { conversations: Conversation[] }).conversations.find(
    (each) => each.id === id,
  )!;

afterEach(() => {
  askMock.mockReset();
  localStorage.clear();
});

describe('another tab asks in the conversation being answered here', () => {
  it('keeps both questions with their answers, in this tab and in storage', async () => {
    const { result, chat } = start();
    const stream = open(() => result.current.ask('Asked here'));
    const later = Date.now() + 5;
    otherTabSaves([{ ...chat, turns: [...chat.turns, ...theirTurns()], updatedAt: later }]);
    await stream.done();

    const all = texts(result.current.turns);
    expect(all.slice(0, 4)).toEqual(texts(chat.turns));
    expect(all.slice(4).sort()).toEqual(['Answered here', 'Answered there', 'Asked here', 'Asked there']);
    expect(all[all.indexOf('Asked here') + 1]).toBe('Answered here');
    expect(all[all.indexOf('Asked there') + 1]).toBe('Answered there');
    expect(texts(savedChat().turns)).toEqual(all);
  });

  it('keeps both when its save comes after the answer here has ended', async () => {
    const { result, chat } = start();
    const stream = open(() => result.current.ask('Asked here'));
    await stream.done();
    otherTabSaves([{ ...chat, turns: [...chat.turns, ...theirTurns()], updatedAt: Date.now() + 60_000 }]);

    const all = texts(result.current.turns);
    expect(all).toHaveLength(8);
    expect(all).toEqual(expect.arrayContaining(['Asked here', 'Answered here', 'Asked there', 'Answered there']));
  });

  it('keeps both when the answer here is stopped', async () => {
    const { result, chat } = start();
    const stream = open(() => result.current.ask('Asked here'));
    otherTabSaves([{ ...chat, turns: [...chat.turns, ...theirTurns()], updatedAt: Date.now() + 60_000 }]);
    act(() => result.current.cancel());
    await stream.settled();

    expect(texts(result.current.turns)).toEqual(
      expect.arrayContaining(['Asked here', 'Answered', 'Asked there', 'Answered there']),
    );
    expect(result.current.turns.find((each) => each.content === 'Answered')?.stopped).toBe(true);
  });

  it('keeps both when the answer here fails', async () => {
    const { result, chat } = start();
    const stream = open(() => result.current.ask('Asked here'));
    otherTabSaves([{ ...chat, turns: [...chat.turns, ...theirTurns()], updatedAt: Date.now() + 60_000 }]);
    await stream.fail();

    expect(texts(result.current.turns)).toEqual(
      expect.arrayContaining(['Asked here', 'Asked there', 'Answered there']),
    );
    expect(result.current.turns.filter((each) => each.role === 'error')).toHaveLength(1);
  });

  it('keeps an answer regenerated here, and what was asked there', async () => {
    const { result, chat } = start();
    const stream = open(() => 
      result.current.ask('Second question', undefined, undefined, undefined, { replacesAnswer: 'a1' }),
    );
    otherTabSaves([{ ...chat, turns: [...chat.turns, ...theirTurns()], updatedAt: Date.now() + 60_000 }]);
    await stream.done('Answered again');

    const all = texts(result.current.turns);
    expect(all.filter((text) => text === 'Second question')).toHaveLength(1);
    expect(all).toContain('Answered again');
    expect(all).not.toContain('Second answer');
    expect(all).toEqual(expect.arrayContaining(['Asked there', 'Answered there']));
  });

  it('keeps a star, a note, labels and a title set there meanwhile', async () => {
    const { result, chat } = start();
    const stream = open(() => result.current.ask('Asked here'));
    const later = Date.now() + 60_000;
    const turns = chat.turns.map((each) => (each.id === 'a0' ? { ...each, saved: true, note: 'Check this' } : each));
    otherTabSaves([{ ...chat, turns, title: 'Renamed', labels: ['work'], pinned: true, editedAt: later }]);
    await stream.done();

    expect(texts(result.current.turns).slice(4)).toEqual(['Asked here', 'Answered here']);
    expect(result.current.turns[1]).toMatchObject({ saved: true, note: 'Check this' });
    expect(savedChat()).toMatchObject({ title: 'Renamed', labels: ['work'], pinned: true });
  });
});

describe('another tab clears or deletes the conversation being answered here', () => {
  it('clears what was in it, and keeps what is asked here', async () => {
    const { result, chat } = start();
    const stream = open(() => result.current.ask('Asked here'));
    const at = Date.now() + 5;
    otherTabSaves([{ ...chat, turns: [], title: 'New chat', updatedAt: at, editedAt: at, clearedAt: at }]);
    await stream.done();

    expect(result.current.activeConversationId).toBe('c');
    expect(texts(result.current.turns)).toEqual(['Asked here', 'Answered here']);
    expect(texts(savedChat().turns)).toEqual(['Asked here', 'Answered here']);
  });

  it('lets a clear made after the answer ended take it all', async () => {
    const { result, chat } = start();
    const stream = open(() => result.current.ask('Asked here'));
    await stream.done();
    const at = Date.now() + 60_000;
    otherTabSaves([{ ...chat, turns: [], title: 'New chat', updatedAt: at, editedAt: at, clearedAt: at }]);

    expect(result.current.turns).toEqual([]);
  });

  it('keeps it deleted, and what is asked here as a conversation of its own', async () => {
    const { result, chat } = start();
    const stream = open(() => result.current.ask('Asked here'));
    otherTabSaves([], [{ id: 'c', at: Date.now() + 5 }]);
    await stream.done();

    expect(result.current.conversations.map((each) => each.id)).not.toContain('c');
    expect(texts(result.current.turns)).toEqual(['Asked here', 'Answered here']);
    const kept = result.current.activeConversationId!;
    expect(texts(result.current.askedTurns)).toEqual(['Asked here', 'Answered here']);

    // Undone there: it comes back beside the kept one, over nothing.
    otherTabSaves([{ ...chat, editedAt: Date.now() + 60_000 }]);
    expect(result.current.conversations.map((each) => each.id).sort()).toEqual([kept, 'c'].sort());
    expect(texts(savedChat(kept).turns)).toEqual(['Asked here', 'Answered here']);
  });
});
