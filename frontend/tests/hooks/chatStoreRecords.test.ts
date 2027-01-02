import 'fake-indexeddb/auto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  clearChatStore,
  loadChatStore,
  resetChatStoreConnection,
  saveChatStore,
} from '../../src/hooks/chatStore';

interface Stored {
  version: number;
  activeConversationId: string | null;
  conversations: Array<{ id: string; title: string; updatedAt: number; turns: unknown[] }>;
  deleted?: Array<{ id: string; at: number }>;
}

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

function raw<T>(work: (store: IDBObjectStore) => IDBRequest<T>, mode: IDBTransactionMode) {
  return new Promise<T>((resolve, reject) => {
    const open = indexedDB.open('docrag', 1);
    open.onsuccess = () => {
      const db = open.result;
      const transaction = db.transaction('chat', mode);
      const request = work(transaction.objectStore('chat'));
      transaction.oncomplete = () => {
        db.close();
        resolve(request.result);
      };
      transaction.onerror = () => reject(transaction.error);
    };
  });
}

const keys = async () => (await raw((s) => s.getAllKeys(), 'readonly')).map(String).sort();
const load = async () => (await loadChatStore()) as Stored;
const titles = (stored: Stored) => stored.conversations.map((c) => c.title);

beforeEach(async () => {
  localStorage.clear();
  resetChatStoreConnection();
  await clearChatStore();
});

afterEach(() => vi.restoreAllMocks());

describe('one record per conversation', () => {
  it('stores each conversation under its own key and reads them back in order', async () => {
    const value = history(conversation('b', 20), conversation('a', 10));
    expect(await saveChatStore(value)).toBe(true);
    expect(await keys()).toEqual(['conversation:a', 'conversation:b', 'index']);
    expect(await load()).toEqual(value);
  });

  it('rewrites only the conversations that changed, and removes the ones gone', async () => {
    await saveChatStore(history(conversation('a', 10), conversation('b', 20), conversation('c', 5)));
    const put = vi.spyOn(IDBObjectStore.prototype, 'put');
    await saveChatStore(history(conversation('a', 30, 'renamed'), conversation('b', 20)));
    const written = put.mock.calls.map(([, key]) => String(key)).sort();
    expect(written).toEqual(['conversation:a', 'index']);
    expect(await keys()).toEqual(['conversation:a', 'conversation:b', 'index']);
  });

  it('moves a history stored as one record to the new layout on the next save', async () => {
    const old = history(conversation('a', 10), conversation('b', 20));
    await raw((s) => s.put(old, 'history'), 'readwrite');
    expect(await load()).toEqual(old);
    await saveChatStore(old, (stored) => stored);
    expect(await keys()).toEqual(['conversation:a', 'conversation:b', 'index']);
    expect(await load()).toEqual(old);
  });

  it('keeps what a tab still on the old code writes afterwards, newest copy first', async () => {
    await saveChatStore(history(conversation('a', 30, 'newer here'), conversation('b', 20)));
    // The old code knows only the single record: it writes its own view there.
    await raw(
      (s) =>
        s.put(
          {
            ...history(conversation('a', 10, 'older there'), conversation('z', 40, 'made there')),
            deleted: [{ id: 'gone', at: 5 }],
          },
          'history',
        ),
      'readwrite',
    );
    const both = await load();
    expect(titles(both).sort()).toEqual(['b', 'made there', 'newer here']);
    expect(both.deleted).toEqual([{ id: 'gone', at: 5 }]);
    let merged: Stored | undefined;
    await saveChatStore(null, (stored) => (merged = stored as Stored));
    expect(titles(merged!)).toHaveLength(3);
    expect(await keys()).not.toContain('history');
  });

  it('writes nothing when the merge throws, and removes all when it keeps nothing', async () => {
    const value = history(conversation('a', 10));
    await saveChatStore(value);
    expect(
      await saveChatStore(history(conversation('b', 1)), () => {
        throw new Error('unreadable');
      }),
    ).toBe(false);
    expect(await load()).toEqual(value);
    await saveChatStore(value, () => undefined);
    expect(await keys()).toEqual([]);
    expect(await loadChatStore()).toBeNull();
  });

  it('asks the browser once to keep the history when space runs short', async () => {
    const persist = vi.fn(async () => true);
    vi.stubGlobal('navigator', { storage: { persist, persisted: async () => false } });
    await saveChatStore(history(conversation('a', 10)));
    await saveChatStore(history(conversation('a', 11)));
    await vi.waitFor(() => expect(persist).toHaveBeenCalled());
    expect(persist).toHaveBeenCalledTimes(1);
    // A reload (a fresh module state) doesn't ask again.
    resetChatStoreConnection();
    await saveChatStore(history(conversation('a', 12)));
    expect(persist).toHaveBeenCalledTimes(1);
    vi.unstubAllGlobals();
  });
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

describe('a save compares only what may have changed', () => {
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
