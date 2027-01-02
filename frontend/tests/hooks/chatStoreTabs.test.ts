import 'fake-indexeddb/auto';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ChatTurn } from '../../src/components/ChatMessage';
import type { ChatStorageV2 } from '../../src/hooks/chatPersistence';
import { loadChatStore, resetChatStoreConnection, saveChatStore } from '../../src/hooks/chatStore';
import { withStoredConversations } from '../../src/hooks/useChatPersistence';

function stored(id: string, content: string) {
  return {
    version: 2,
    activeConversationId: id,
    conversations: [
      {
        id,
        title: id,
        createdAt: 1,
        updatedAt: 50,
        turns: [
          { id: `${id}-q`, role: 'user', content, sources: [], timestamp: 1, timings: null, traceId: null },
        ],
      },
    ],
  };
}

beforeEach(async () => {
  resetChatStoreConnection();
  await saveChatStore(null);
});

// What another tab's announcement looks like (pass 22: a tab skips its own).
function otherTabSaved(): void {
  const channel = new BroadcastChannel('docrag-chat');
  channel.postMessage({ type: 'saved', from: 'another-tab' });
  channel.close();
}

describe('chat store saves', () => {
  it('writes nothing when the merge throws, instead of this tab’s copy', async () => {
    const theirs = stored('other-tab', 'kept');
    await saveChatStore(theirs);

    const saved = await saveChatStore(stored('mine', 'mine'), () => {
      throw new Error('unreadable');
    });

    expect(saved).toBe(false);
    expect(await loadChatStore()).toEqual(theirs);
  });

  it('removes the history only when a merge says nothing is worth keeping', async () => {
    await saveChatStore(stored('a', 'x'));
    expect(await saveChatStore({}, () => undefined)).toBe(true);
    expect(await loadChatStore()).toBeNull();
  });

  it('keeps another tab’s conversations when this tab holds only an empty one', () => {
    const lonelyEmpty = {
      version: 2 as const,
      activeConversationId: 'e',
      conversations: [{ id: 'e', title: 'New chat', createdAt: 1, updatedAt: 1, turns: [] }],
    };
    const merged = withStoredConversations(lonelyEmpty as never, stored('other-tab', 'kept'), null) as {
      conversations: { id: string }[];
    };
    expect(merged.conversations.map((c) => c.id)).toContain('other-tab');
  });
});

describe('another tab’s save', () => {
  it('is announced and heard, but not by the tab that saved', async () => {
    const { announceHistorySaved, onHistorySaved } = await import('../../src/utils/chatChannel');
    let heard = 0;
    const stop = onHistorySaved(() => {
      heard += 1;
    });
    announceHistorySaved();
    otherTabSaved();
    await vi.waitFor(() => expect(heard).toBe(1));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(heard).toBe(1);
    stop();
  });

  it('brings a conversation only IndexedDB holds into this tab', async () => {
    const { renderHook, waitFor } = await import('@testing-library/react');
    const { useChat } = await import('../../src/hooks/useChat');
    const { result } = renderHook(() => useChat());
    await waitFor(() => expect(result.current.historyReady).toBe(true));
    await saveChatStore(stored('other-tab', 'asked elsewhere'));
    otherTabSaved();
    await waitFor(() =>
      expect(result.current.conversations.map((c) => c.id)).toContain('other-tab'),
    );
  });
});

function turn(id: string, role: ChatTurn['role'], content: string, extra: Partial<ChatTurn> = {}): ChatTurn {
  return { id, role, content, sources: [], timestamp: 1, timings: null, traceId: null, ...extra };
}

describe('IndexedDB writes from two tabs', () => {
  it("keep the other tab's conversations instead of overwriting them", async () => {
    resetChatStoreConnection();
    const conversation = (id: string) => ({
      id,
      title: id,
      createdAt: 1,
      updatedAt: 5,
      turns: [turn(`${id}-q`, 'user', 'Q'), turn(`${id}-a`, 'assistant', 'A')],
    });
    const otherTab = { version: 2, activeConversationId: 'b', conversations: [conversation('b')] };
    await saveChatStore(otherTab);
    const mine = { version: 2, activeConversationId: 'a', conversations: [conversation('a')] };
    await saveChatStore(mine, (stored) => {
      const kept = (stored as typeof otherTab).conversations;
      return { ...mine, conversations: [...mine.conversations, ...kept] };
    });
    const saved = (await loadChatStore()) as typeof otherTab;
    expect(saved.conversations.map((c) => c.id).sort()).toEqual(['a', 'b']);
  });
});

describe('what a tab writes to IndexedDB', () => {
  it("adds the other tab's conversations and never brings back one deleted here", async () => {
    const { withStoredConversations } = await import('../../src/hooks/useChatPersistence');
    const conversation = (id: string, updatedAt = 5) => ({
      id,
      title: id,
      createdAt: 1,
      updatedAt,
      turns: [turn(`${id}-q`, 'user', 'Q'), turn(`${id}-a`, 'assistant', 'A')],
    });
    const mine = {
      version: 2,
      activeConversationId: 'a',
      conversations: [conversation('a')],
      deleted: [{ id: 'gone', at: Date.now() }],
    } as unknown as ChatStorageV2;
    const stored = {
      version: 2,
      activeConversationId: 'b',
      conversations: [conversation('b'), conversation('gone', 4)],
    };
    const written = withStoredConversations(mine, stored, null) as ChatStorageV2;
    expect(written.conversations.map((c) => c.id).sort()).toEqual(['a', 'b']);
  });
});
