import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useChat } from '../../src/hooks/useChat';
import type { ChatTurn } from '../../src/components/ChatMessage';

vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>('../../src/api/client');
  return { ...actual, api: { ...actual.api, askQuestionStream: vi.fn() } };
});

afterEach(() => {
  localStorage.clear();
});

const turn = (id: string, role: ChatTurn['role'], content: string, extra?: Partial<ChatTurn>): ChatTurn => ({
  id,
  role,
  content,
  sources: [],
  timestamp: 1,
  timings: null,
  traceId: null,
  ...extra,
});

describe('conversations imported from a file', () => {
  it('an "export all" file keeps each conversation\'s dates through an import', () => {
    const { result } = renderHook(() => useChat());
    const old = Date.now() - 30 * 86_400_000;
    act(() => {
      result.current.importConversations([
        { raw: { turns: [turn('q', 'user', 'Old?'), turn('a', 'assistant', 'Old.')], createdAt: old, updatedAt: old } },
      ]);
    });

    const exported = JSON.parse(result.current.allConversationsJson());
    const [item] = exported.docrag_conversations;
    expect(item.updatedAt).toBe(old);
    localStorage.clear();
    const fresh = renderHook(() => useChat()).result;
    act(() => {
      fresh.current.importConversations(
        exported.docrag_conversations.map((raw: { title: string }) => ({ raw, title: raw.title })),
      );
    });
    const imported = fresh.current.conversations.find((c) => c.title === item.title);
    // Still a month old, not "used just now".
    expect(imported?.updatedAt).toBe(old);
  });

  it('making room for an import never removes a conversation holding a saved answer', () => {
    const { result } = renderHook(() => useChat());
    const now = Date.now();
    act(() => {
      for (let n = 0; n < 99; n += 1) {
        result.current.importConversations([
          {
            raw: {
              turns: [
                turn(`q${n}`, 'user', `Q ${n}?`),
                turn(`a${n}`, 'assistant', `A ${n}.`, n === 0 ? { saved: true } : {}),
              ],
              createdAt: now - 1_000_000 + n,
              updatedAt: now - 1_000_000 + n,
            },
          },
        ]);
      }
    });
    const saved = result.current.conversations.find((c) =>
      c.savedCount ? c.savedCount > 0 : false,
    );
    expect(saved).toBeDefined();

    const items = [1, 2, 3].map((n) => ({
      raw: { turns: [turn(`x${n}`, 'user', `New ${n}?`), turn(`y${n}`, 'assistant', 'New.')] },
    }));
    act(() => {
      result.current.importConversations(items, { makeRoom: true });
    });

    expect(result.current.conversations.some((c) => c.id === saved!.id)).toBe(true);
  });
});
