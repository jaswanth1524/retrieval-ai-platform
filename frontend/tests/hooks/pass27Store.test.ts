import 'fake-indexeddb/auto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  clearChatStore,
  loadChatStore,
  resetChatStoreConnection,
  saveChatStore,
} from '../../src/hooks/chatStore';

const conversation = (id: string, updatedAt: number, title = id) => ({
  id,
  title,
  createdAt: 1,
  updatedAt,
  turns: [{ id: `${id}-q`, role: 'user', content: title }],
});

const history = (...conversations: ReturnType<typeof conversation>[]) => ({
  version: 2,
  activeConversationId: conversations[0]?.id ?? null,
  conversations,
});

function putRaw(key: string, value: unknown) {
  return new Promise<void>((resolve, reject) => {
    const open = indexedDB.open('docrag', 1);
    open.onsuccess = () => {
      const db = open.result;
      const transaction = db.transaction('chat', 'readwrite');
      transaction.objectStore('chat').put(value, key);
      transaction.oncomplete = () => {
        db.close();
        resolve();
      };
      transaction.onerror = () => reject(transaction.error);
    };
  });
}

// How many conversations were serialized to be compared during a save.
function countComparisons(ids: string[]) {
  const stringify = vi.spyOn(JSON, 'stringify');
  return () =>
    stringify.mock.calls.filter(([value]) => ids.includes((value as { id?: string } | null)?.id ?? ''))
      .length;
}

beforeEach(async () => {
  localStorage.clear();
  resetChatStoreConnection();
  await clearChatStore();
});

afterEach(() => vi.restoreAllMocks());

describe('pass 27: a save compares only what may have changed', () => {
  it('skips the conversations this tab wrote and nothing else has touched', async () => {
    const a = conversation('a', 1);
    const b = conversation('b', 1);
    await saveChatStore(history(a, b));
    const counted = countComparisons(['a', 'b']);
    const a2 = { ...a, title: 'a renamed', updatedAt: 2 };
    expect(await saveChatStore(history(a2, b))).toBe(true);
    // Only the changed one (it and its stored copy), not the untouched b.
    expect(counted()).toBe(2);
    const stored = (await loadChatStore()) as ReturnType<typeof history>;
    expect(stored.conversations.map((c) => c.title)).toEqual(['a renamed', 'b']);
  });

  it('compares everything again once another tab has written', async () => {
    const a = conversation('a', 1);
    const b = conversation('b', 1);
    await saveChatStore(history(a, b));
    // Another tab rewrote b (its own index revision).
    await putRaw('conversation:b', { ...b, title: 'b from the other tab', updatedAt: 5 });
    await putRaw('index', { rest: { version: 2, activeConversationId: 'a' }, order: ['a', 'b'], revision: 'other' });
    // This tab saves its old copy of b without a merge: b differs from what is stored,
    // so it is compared and written (the merge, when given, is what keeps the newer one).
    const counted = countComparisons(['b']);
    await saveChatStore(history(a, b));
    expect(counted()).toBe(2);
  });

  it('keeps the other tab’s newer conversation through a merge', async () => {
    const a = conversation('a', 1);
    const b = conversation('b', 1);
    await saveChatStore(history(a, b));
    const theirs = { ...b, title: 'b from the other tab', updatedAt: 5 };
    await putRaw('conversation:b', theirs);
    await putRaw('index', { rest: { version: 2, activeConversationId: 'a' }, order: ['a', 'b'], revision: 'other' });
    await saveChatStore(history(a, b), (stored) => stored);
    const stored = (await loadChatStore()) as ReturnType<typeof history>;
    expect(stored.conversations.find((c) => c.id === 'b')?.title).toBe('b from the other tab');
  });
});
