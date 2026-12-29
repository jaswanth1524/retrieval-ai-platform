import { act, cleanup, renderHook } from '@testing-library/react';
import { useRef, useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api, setApiKey } from '../../src/api/client';
import type { ChatRecordResponse } from '../../src/api/types';
import {
  lastEdit,
  nextEdit,
  withConversationRestored,
  withoutConversation,
  type ChatStorageV2,
  type Conversation,
} from '../../src/hooks/chatPersistence';
import { useChat } from '../../src/hooks/useChat';
import { SERVER_HISTORY_KEY, SYNC_DELAY_MS, useServerHistory } from '../../src/hooks/useServerHistory';
import type { HistoryChoice } from '../../src/hooks/useServerHistory';
import { mergeRegenerated, withVersionRestored } from '../../src/utils/answerVersions';
import { readTrash } from '../../src/utils/trash';

const DAY = 24 * 60 * 60 * 1000;

/** What api/chat_history.py does, for one key. */
class Server {
  rows = new Map<string, { revision: number; edit: number; deleted: number | null; body: string }>();
  revision = 0;
  saves: string[] = [];
  down = false;
  refuse: number | null = null;
  shared = false;
  history: string;
  owner: string;
  constructor(history = 'h1', owner = 'alice') {
    this.history = history;
    this.owner = owner;
  }

  private answer<T>(work: () => T): Promise<T> {
    if (this.down) return Promise.reject(new ApiClientError('offline', undefined, undefined, 'network'));
    try {
      return Promise.resolve(work());
    } catch (err) {
      return Promise.reject(err);
    }
  }
  private record(id: string): ChatRecordResponse {
    const row = this.rows.get(id);
    if (!row) throw new ApiClientError('No such conversation.', 404);
    const conversation = row.deleted === null ? JSON.parse(row.body) : null;
    return { id, revision: row.revision, deleted_at: row.deleted, conversation };
  }
  install() {
    vi.spyOn(api, 'chatChanges').mockImplementation((since) =>
      this.answer(() => ({
        owner: this.owner,
        shared: this.shared,
        history: this.history,
        revision: this.revision,
        more: false,
        tombstone_days: 180,
        chats: [...this.rows]
          .filter(([, row]) => row.revision > since)
          .sort((a, b) => a[1].revision - b[1].revision)
          .map(([id]) => this.record(id)),
      })),
    );
    vi.spyOn(api, 'readChat').mockImplementation((id) => this.answer(() => this.record(id)));
    vi.spyOn(api, 'saveChat').mockImplementation((id, base, conversation) =>
      this.answer(() => {
        this.saves.push(id);
        if (this.refuse) throw new ApiClientError('Refused.', this.refuse);
        const row = this.rows.get(id);
        if (row && row.revision !== base) throw new ApiClientError('changed', 409);
        this.revision += 1;
        this.rows.set(id, {
          revision: this.revision,
          edit: lastEdit(conversation as Conversation),
          deleted: null,
          body: JSON.stringify(conversation),
        });
        return { revision: this.revision };
      }),
    );
    vi.spyOn(api, 'deleteChat').mockImplementation((id, at) =>
      this.answer(() => {
        const row = this.rows.get(id);
        if (!row) return { revision: 0 };
        if (row.edit > at) throw new ApiClientError('changed', 409);
        this.revision += 1;
        this.rows.set(id, { ...row, revision: this.revision, deleted: at, body: '' });
        return { revision: this.revision };
      }),
    );
  }
  chat(id: string): Conversation | null {
    return (this.record(id).conversation as Conversation | null | undefined) ?? null;
  }
}

const turn = (id: string, role: 'user' | 'assistant' = 'user') =>
  ({ id, role, content: id, sources: [], timestamp: 1 }) as unknown as Conversation['turns'][number];

const chat = (id: string, more: Partial<Conversation> = {}): Conversation => ({
  id,
  title: id,
  createdAt: 1,
  updatedAt: Date.now(),
  turns: [turn(`${id}-q1`), turn(`${id}-a1`, 'assistant')],
  ...more,
});

const store = (...conversations: Conversation[]): ChatStorageV2 => ({
  version: 2,
  activeConversationId: conversations[0]?.id ?? null,
  conversations,
});

/** One browser: its own localStorage and chats, open or closed (as after a reload). */
class Device {
  local: Record<string, string> = {};
  storage: ChatStorageV2;
  constructor(storage: ChatStorageV2 = store()) {
    this.storage = storage;
  }

  async use(work?: (page: Page) => Promise<void> | void, streaming: string | null = null, wait = SYNC_DELAY_MS * 3) {
    localStorage.clear();
    for (const [key, value] of Object.entries(this.local)) localStorage.setItem(key, value);
    const { result, unmount } = renderHook(() => {
      const [storage, setStorage] = useState(this.storage);
      const storageRef = useRef(storage);
      storageRef.current = storage;
      const streamingConversationIdRef = useRef(streaming);
      const port = { storageRef, setStorage, streamingConversationIdRef, ready: true, onTrashed: () => {} };
      return { storage, setStorage, history: useServerHistory(true, storage, false, port) };
    });
    const page: Page = {
      get chats() {
        return result.current.storage.conversations;
      },
      get history() {
        return result.current.history;
      },
      choose: (choice) => act(() => result.current.history.choose(choice)),
      change: (update) => act(() => result.current.setStorage(update)),
      settle: () =>
        act(async () => {
          await vi.advanceTimersByTimeAsync(wait);
        }),
    };
    await page.settle();
    if (work) {
      await work(page);
      await page.settle();
    }
    this.storage = result.current.storage;
    this.local = Object.fromEntries(Object.entries({ ...localStorage }));
    unmount();
  }
  ids() {
    return this.storage.conversations.map((each) => each.id).sort();
  }
  get(id: string) {
    return this.storage.conversations.find((each) => each.id === id);
  }
}
interface Page {
  chats: Conversation[];
  history: ReturnType<typeof useServerHistory>;
  choose: (choice: HistoryChoice) => void;
  change: (update: (prev: ChatStorageV2) => ChatStorageV2) => void;
  settle: () => Promise<void>;
}

const edit = (id: string, change: (each: Conversation) => Partial<Conversation>) => (prev: ChatStorageV2) => ({
  ...prev,
  conversations: prev.conversations.map((each) =>
    each.id === id ? { ...each, editedAt: nextEdit(each), ...change(each) } : each,
  ),
});
const ask = (id: string, question: string) =>
  edit(id, (each) => ({
    updatedAt: nextEdit(each),
    turns: [...each.turns, turn(question), turn(`${question}-a`, 'assistant')],
  }));
const turnIds = (conversation: Conversation | null | undefined) => conversation?.turns.map((each) => each.id);

let server: Server;
beforeEach(() => {
  vi.useFakeTimers({ now: 1_800_000_000_000 });
  localStorage.clear();
  server = new Server();
  server.install();
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

/** Two browsers that both have chat c1. */
async function twoDevices(): Promise<[Device, Device]> {
  const [laptop, phone] = [new Device(store(chat('c1'))), new Device()];
  await laptop.use((page) => page.choose('all'));
  await phone.use();
  vi.advanceTimersByTime(1000);
  return [laptop, phone];
}

describe('sending the chats already here', () => {
  it('asks once, and sends nothing before the answer', async () => {
    const laptop = new Device(store(chat('c1'), chat('c2')));
    await laptop.use((page) => {
      expect(page.history.question).toEqual({ count: 2, shared: false });
    });
    expect(server.saves).toEqual([]);
    await laptop.use((page) => page.choose('all'));
    expect([...server.rows.keys()].sort()).toEqual(['c1', 'c2']);
    expect(server.chat('c1')).not.toHaveProperty('server');
    await laptop.use((page) => expect(page.history.question).toBeNull());
    expect(server.saves).toHaveLength(2); // nothing changed: nothing sent again
  });

  it('keeps the old ones here when only new ones were wanted', async () => {
    const laptop = new Device(store(chat('old')));
    await laptop.use(async (page) => {
      page.choose('new');
      page.change((prev) => ({ ...prev, conversations: [chat('new'), ...prev.conversations] }));
      page.change(ask('old', 'more'));
    });
    expect([...server.rows.keys()]).toEqual(['new']);
  });

  it('asks nothing in a browser without chats, and shows the server ones', async () => {
    const [, phone] = await twoDevices();
    expect(phone.ids()).toEqual(['c1']);
    expect(turnIds(phone.get('c1'))).toEqual(['c1-q1', 'c1-a1']);
  });

  it('fetches nothing either while everyone shares the history and nobody agreed', async () => {
    server.shared = true;
    server.rows.set('x', { revision: 1, edit: 1, deleted: null, body: JSON.stringify(chat('x')) });
    server.revision = 1;
    const laptop = new Device();
    await laptop.use((page) => expect(page.history.question).toEqual({ count: 0, shared: true }));
    expect(laptop.ids()).toEqual([]);
    await laptop.use((page) => page.choose('off'));
    expect(laptop.ids()).toEqual([]);
    await laptop.use((page) => page.choose('all'));
    expect(laptop.ids()).toEqual(['x']);
  });
});

describe('two devices', () => {
  it('keeps a name, a star, labels and marks set offline while another device asked', async () => {
    // The newer copy was taken whole: the question was kept, the new name was gone.
    const [laptop, phone] = await twoDevices();
    server.down = true;
    await laptop.use((page) =>
      page.change(
        edit('c1', (each) => ({
          title: 'Budget',
          pinned: true,
          labels: ['hr'],
          turns: each.turns.map((one) => (one.role === 'assistant' ? { ...one, saved: true, note: 'check' } : one)),
        })),
      ),
    );
    server.down = false;
    await phone.use((page) => page.change(ask('c1', 'more')));
    await laptop.use();
    await phone.use();
    for (const copy of [server.chat('c1'), laptop.get('c1'), phone.get('c1')]) {
      expect(copy).toMatchObject({ title: 'Budget', pinned: true, labels: ['hr'] });
      expect(turnIds(copy)).toEqual(['c1-q1', 'c1-a1', 'more', 'more-a']);
      expect(copy?.turns[1]).toMatchObject({ saved: true, note: 'check' });
    }
    // Taken off again on one device, while the other asks: off everywhere.
    server.down = true;
    await phone.use((page) => page.change(edit('c1', () => ({ pinned: undefined, labels: undefined }))));
    server.down = false;
    await laptop.use((page) => page.change(ask('c1', 'last')));
    await phone.use();
    await laptop.use();
    for (const copy of [server.chat('c1'), laptop.get('c1'), phone.get('c1')]) {
      expect(copy?.pinned).toBeUndefined();
      expect(copy?.labels).toBeUndefined();
      expect(copy?.title).toBe('Budget');
      expect(turnIds(copy)).toContain('last');
    }
  });

  it.each([
    ['an earlier answer made the answer again', (each: Conversation) => each.turns.map((one) => (one.id === 'c1-a1' ? withVersionRestored(one, 0) : one))],
    ['an answer continued', (each: Conversation) => each.turns.map((one) => (one.id === 'c1-a1' ? { ...one, content: 'first' } : one))],
    ['an answer written again', (each: Conversation) => mergeRegenerated([...each.turns, { ...each.turns[0], id: 'new-q' }, { ...each.turns[1], id: 'new-a', content: 'first', versions: undefined }], 'c1-a1', 'new-a')],
  ])('keeps %s offline while another device asked', async (_name, change) => {
    const start = chat('c1');
    start.turns[1] = { ...start.turns[1], content: 'second', versions: [{ content: 'first', sources: [], timestamp: 1 }] };
    start.turns.push(turn('c1-q2'), turn('c1-a2', 'assistant'));
    const [laptop, phone] = [new Device(store(start)), new Device()];
    await laptop.use((page) => page.choose('all'));
    await phone.use();
    vi.advanceTimersByTime(1000);
    server.down = true;
    await laptop.use((page) => page.change(edit('c1', (each) => ({ turns: change(each) }))));
    server.down = false;
    await phone.use((page) => page.change(ask('c1', 'more')));
    await laptop.use();
    await phone.use();
    for (const copy of [server.chat('c1'), laptop.get('c1'), phone.get('c1')]) {
      expect(copy?.turns.map((each) => each.content)).toEqual(['c1-q1', 'first', 'c1-q2', 'c1-a2', 'more', 'more-a']);
    }
  });

  it('keeps both of two rewritten answers, and a star set on the one replaced', async () => {
    const [laptop, phone] = await twoDevices();
    const again = (id: string) =>
      edit('c1', (each) => ({
        turns: mergeRegenerated(
          [...each.turns, { ...each.turns[0], id: `${id}-q` }, { ...each.turns[1], id, content: id }],
          each.turns[1].id,
          id,
        ),
      }));
    server.down = true;
    await laptop.use((page) => page.change(again('laptop')));
    server.down = false;
    await phone.use((page) => page.change(again('phone')));
    await laptop.use((page) =>
      page.change(edit('c1', (each) => ({ turns: each.turns.map((one, at) => (at === 1 ? { ...one, saved: true } : one)) }))),
    );
    server.down = true;
    await laptop.use((page) => page.change(ask('c1', 'more')));
    server.down = false;
    await phone.use((page) => page.change(again('later')));
    await laptop.use();
    await phone.use();
    for (const copy of [server.chat('c1'), laptop.get('c1'), phone.get('c1')]) {
      expect(turnIds(copy)).toEqual(['later-q', 'later', 'more', 'more-a']);
      expect(copy?.turns[1].saved).toBe(true);
      expect(copy?.turns[1].versions?.map((each) => each.content).sort()).toEqual(['c1-a1', 'laptop', 'phone']);
    }
  });

  it('knows an answer again after more rewrites than it remembers', async () => {
    const again = (turns: Conversation['turns'], id: string) =>
      mergeRegenerated([...turns, { ...turns[0], id: `${id}-q` }, { ...turns[1], id, content: id, previousIds: undefined }], turns[1].id, id);
    const start = chat('c1');
    for (let time = 1; time <= 20; time += 1) start.turns = again(start.turns, `r${time}`);
    const [laptop, phone] = [new Device(store(start)), new Device()];
    await laptop.use((page) => page.choose('all'));
    await phone.use();
    server.down = true;
    await laptop.use((page) => page.change(edit('c1', (each) => ({ turns: again(each.turns, 'r21') }))));
    server.down = false;
    vi.advanceTimersByTime(1000);
    await phone.use((page) => page.change(ask('c1', 'more')));
    await laptop.use();
    await phone.use();
    for (const copy of [server.chat('c1'), laptop.get('c1'), phone.get('c1')]) {
      expect(turnIds(copy)).toEqual(['r21-q', 'r21', 'more', 'more-a']);
    }
  });

  it('keeps both changes made after one from a device whose clock is ahead', async () => {
    const [laptop, phone] = await twoDevices();
    const now = Date.now();
    // Both next edits are then a millisecond after the last one: the same time.
    vi.setSystemTime(now + 60 * 60 * 1000);
    await phone.use((page) => page.change(edit('c1', () => ({ title: 'from the fast clock' }))));
    vi.setSystemTime(now);
    await laptop.use();
    server.down = true;
    await laptop.use((page) => page.change(edit('c1', () => ({ pinned: true }))));
    server.down = false;
    vi.setSystemTime(now);
    await phone.use((page) => page.change(ask('c1', 'more')));
    await laptop.use();
    await phone.use();
    for (const copy of [server.chat('c1'), laptop.get('c1'), phone.get('c1')]) {
      expect(turnIds(copy)).toEqual(['c1-q1', 'c1-a1', 'more', 'more-a']);
      expect(copy).toMatchObject({ title: 'from the fast clock', pinned: true });
    }
  });

  it('keeps a chat restored here that a device whose clock is ahead deleted since', async () => {
    const [laptop, phone] = await twoDevices();
    const now = Date.now();
    const removed = laptop.get('c1') as Conversation;
    const restore = (page: Page) => page.change((prev) => withConversationRestored(prev, removed, true));
    await laptop.use((page) => page.change((prev) => withoutConversation(prev, 'c1', Date.now())));
    await phone.use(restore);
    vi.setSystemTime(now + 60 * 60 * 1000);
    await phone.use((page) => page.change((prev) => withoutConversation(prev, 'c1', Date.now())));
    vi.setSystemTime(now + 60 * 1000);
    await laptop.use(restore);
    await laptop.use();
    await phone.use();
    expect(server.chat('c1')?.title).toBe('c1');
    expect([laptop.get('c1')?.title, phone.get('c1')?.title]).toEqual(['c1', 'c1']);
  });

  it('takes the later of two new names', async () => {
    const [laptop, phone] = await twoDevices();
    server.down = true;
    await laptop.use((page) => page.change(edit('c1', () => ({ title: 'First' }))));
    vi.advanceTimersByTime(5000);
    server.down = false;
    await phone.use((page) => page.change(edit('c1', () => ({ title: 'Second' }))));
    await laptop.use();
    await phone.use();
    expect([laptop.get('c1')?.title, phone.get('c1')?.title]).toEqual(['Second', 'Second']);
  });

  it('carries a change over', async () => {
    const [laptop, phone] = await twoDevices();
    await phone.use((page) => page.change(edit('c1', () => ({ title: 'Renamed' }))));
    await laptop.use();
    expect(laptop.get('c1')?.title).toBe('Renamed');
    expect(server.saves).toHaveLength(2);
  });

  it('keeps the questions asked on both while one was offline', async () => {
    const [laptop, phone] = await twoDevices();
    server.down = true;
    await laptop.use(async (page) => {
      page.change(ask('c1', 'laptop'));
      await page.settle();
      expect(page.history.problem).toBeTruthy();
    });
    server.down = false;
    vi.advanceTimersByTime(1000);
    await phone.use((page) => page.change(ask('c1', 'phone')));
    await laptop.use();
    await phone.use();
    const both = ['c1-q1', 'c1-a1', 'phone', 'phone-a', 'laptop', 'laptop-a'];
    expect(turnIds(laptop.get('c1'))).toEqual(both);
    expect(turnIds(phone.get('c1'))).toEqual(both);
    expect(turnIds(server.chat('c1'))).toEqual(both);
  });

  it('merges a change it hears of only when its own is refused', async () => {
    const [laptop, phone] = await twoDevices();
    await laptop.use(async (page) => {
      // The other device saves between this one's reading and its sending.
      const read = vi.mocked(api.chatChanges).getMockImplementation()!;
      vi.mocked(api.chatChanges).mockImplementationOnce(async (since) => {
        const answer = await read(since);
        const theirs = ask('c1', 'phone')(phone.storage).conversations[0];
        await api.saveChat('c1', 1, theirs);
        return answer;
      });
      page.change(ask('c1', 'laptop'));
    });
    expect(turnIds(server.chat('c1'))?.sort()).toEqual(
      ['c1-a1', 'c1-q1', 'laptop', 'laptop-a', 'phone', 'phone-a'].sort(),
    );
  });

  it('does not bring back turns that were cleared', async () => {
    const [laptop, phone] = await twoDevices();
    await laptop.use((page) => page.change(edit('c1', () => ({ turns: [] }))));
    await phone.use();
    expect(turnIds(phone.get('c1'))).toEqual([]);
  });

  it('deletes on both, into Recently deleted, and an undo there brings it back', async () => {
    const [laptop, phone] = await twoDevices();
    await phone.use((page) => page.change((prev) => withoutConversation(prev, 'c1', Date.now())));
    vi.advanceTimersByTime(1000);
    let trashed: Conversation | undefined;
    await laptop.use((page) => {
      expect(page.chats.some((each) => each.id === 'c1')).toBe(false);
      trashed = readTrash()[0]?.conversation;
    });
    expect(trashed?.id).toBe('c1');
    await laptop.use((page) => page.change((prev) => withConversationRestored(prev, trashed!)));
    await phone.use();
    expect(phone.ids()).toContain('c1');
  });

  it('keeps a chat changed after it was deleted elsewhere', async () => {
    const [laptop, phone] = await twoDevices();
    server.down = true;
    await phone.use((page) => page.change((prev) => withoutConversation(prev, 'c1', Date.now())));
    server.down = false;
    vi.advanceTimersByTime(1000);
    await laptop.use((page) => page.change(ask('c1', 'later')));
    await phone.use();
    expect(turnIds(phone.get('c1'))).toContain('later');
    expect(server.chat('c1')).not.toBeNull();
  });

  it('honours a delete made months ago, and asks about the rest after a longer absence', async () => {
    const [laptop, phone] = await twoDevices();
    const deletedAt = Date.now();
    await phone.use((page) => page.change((prev) => withoutConversation(prev, 'c1', deletedAt)));
    vi.setSystemTime(Date.now() + 100 * DAY);
    const away = new Device(structuredClone(laptop.storage));
    away.local = { ...laptop.local };
    await laptop.use();
    expect(laptop.ids()).not.toContain('c1');

    // Forgotten by the server since: the chat may have been deleted. Asked, not sent.
    vi.setSystemTime(Date.now() + 100 * DAY);
    server.rows.delete('c1');
    server.saves = [];
    await away.use((page) => expect(page.history.question).toEqual({ count: 1, shared: false }));
    expect(server.saves).toEqual([]);
    expect(away.ids()).toContain('c1');
  });
});

describe('what never loses or leaks a chat', () => {
  it('does not take a chat removed to make room, or one this browser let go, for a delete', async () => {
    const [laptop] = await twoDevices();
    await laptop.use((page) =>
      page.change((prev) => ({
        ...prev,
        conversations: [],
        deleted: [{ id: 'c1', at: Date.now(), room: true }],
      })),
    );
    expect(server.chat('c1')).not.toBeNull();
  });

  it('starts over on another history: a new key, or a lost file', async () => {
    const [laptop] = await twoDevices();
    const other = new Server('h2');
    other.install();
    await laptop.use((page) => {
      expect(page.history.question).toEqual({ count: 1, shared: false });
    });
    expect(other.saves).toEqual([]);
    // Back under the first key: nothing to ask, nothing to send.
    server.install();
    server.saves = [];
    await laptop.use((page) => expect(page.history.question).toBeNull());
    expect(server.saves).toEqual([]);
  });

  it('drops an answer that arrives after the key was changed', async () => {
    let answer: (value: Awaited<ReturnType<typeof api.chatChanges>>) => void = () => {};
    vi.mocked(api.chatChanges).mockImplementation(() => new Promise((resolve) => (answer = resolve)));
    const laptop = new Device();
    await laptop.use(async (page) => {
      const first = answer;
      act(() => setApiKey('another'));
      const record = { id: 'x', revision: 1, conversation: { ...chat('x') } };
      first({ owner: 'a', shared: false, history: 'h1', revision: 1, more: false, tombstone_days: 180, chats: [record] });
      await page.settle();
    });
    setApiKey('');
    expect(laptop.ids()).toEqual([]);
  });

  it('reads the server again when an older copy of its file was restored', async () => {
    const [laptop, phone] = await twoDevices();
    await laptop.use((page) => page.change(edit('c1', () => ({ title: 'Two' }))));
    await laptop.use();
    server.rows.set('c9', { revision: 1, edit: 1, deleted: null, body: JSON.stringify(chat('c9')) });
    server.revision = 1;
    await laptop.use();
    expect(laptop.ids()).toContain('c9');
    expect(phone.ids()).toEqual(['c1']);
  });

  it('says why a chat is not kept, does not repeat it, and tries again once it changes', async () => {
    const laptop = new Device();
    await laptop.use(async (page) => {
      server.refuse = 507;
      page.change((prev) => ({ ...prev, conversations: [chat('c1')] }));
      await page.settle();
      expect(page.history.problem).toContain('c1');
      // Another chat's sync doesn't try it again, and doesn't take the notice away.
      server.refuse = null;
      page.change((prev) => ({ ...prev, conversations: [...prev.conversations, chat('c2')] }));
      await page.settle();
      expect(server.saves).toEqual(['c1', 'c2']);
      expect(page.history.problem).toContain('c1');
      page.change(ask('c1', 'more'));
      await page.settle();
      expect(page.history.problem).toBeNull();
    });
    expect(server.chat('c1')).not.toBeNull();
  });

  it('drops the notice when chats are kept in this browser only', async () => {
    await new Device().use(async (page) => {
      server.refuse = 507;
      page.change((prev) => ({ ...prev, conversations: [chat('c1')] }));
      await page.settle();
      expect(page.history.problem).toContain('c1');
      act(() => page.history.choose('off'));
      await page.settle();
      expect(page.history.problem).toBeNull();
    });
  });

  it('leaves the chat being answered alone', async () => {
    const [laptop, phone] = await twoDevices();
    await phone.use((page) => page.change(edit('c1', () => ({ title: 'Renamed' }))));
    await laptop.use(undefined, 'c1');
    expect(laptop.get('c1')?.title).toBe('c1');
    await laptop.use((page) => page.change(ask('c1', 'streamed')));
    expect(turnIds(server.chat('c1'))).toContain('streamed');
  });

  it('forgets nothing it fetched when the page closes before saving it', async () => {
    const [laptop] = await twoDevices();
    const phone = new Device();
    await phone.use(undefined, null, SYNC_DELAY_MS + 100);
    expect(phone.ids()).toEqual(['c1']);
    phone.storage = store(); // closed before the fetched chat was written
    await phone.use();
    expect(phone.ids()).toEqual(['c1']);
    expect(laptop.local[SERVER_HISTORY_KEY]).toContain('h1');
  });
});

describe('clocks that disagree', () => {
  const TEN_MINUTES = 10 * 60 * 1000;
  /** ``work`` on a device whose clock is ten minutes ahead. */
  const ahead = async (device: Device, work: (page: Page) => void) => {
    vi.setSystemTime(Date.now() + TEN_MINUTES);
    await device.use(work);
    vi.setSystemTime(Date.now() - TEN_MINUTES);
  };

  it.each(['a question', 'a new name'])('sends %s made after an edit from a fast clock', async (what) => {
    const [laptop, phone] = await twoDevices();
    await ahead(laptop, (page) => page.change(ask('c1', 'laptop')));
    await phone.use();
    await phone.use((page) =>
      page.change(what === 'a question' ? ask('c1', 'phone') : edit('c1', () => ({ title: 'Phone' }))),
    );
    await ahead(laptop, (page) => page.change(edit('c1', () => ({ pinned: true }))));
    await phone.use();
    for (const copy of [server.chat('c1'), phone.get('c1'), laptop.get('c1')]) {
      if (what === 'a question') expect(turnIds(copy)).toContain('phone');
      else expect(copy?.title).toBe('Phone');
    }
  });

  it('deletes a chat last changed by a fast clock, and undoes that', async () => {
    const [laptop, phone] = await twoDevices();
    await ahead(laptop, (page) => page.change(ask('c1', 'laptop')));
    await phone.use();
    const kept = phone.get('c1')!;
    await phone.use((page) => page.change((prev) => withoutConversation(prev, 'c1', Date.now())));
    expect(phone.ids()).not.toContain('c1');
    expect(server.chat('c1')).toBeNull();
    await phone.use((page) => page.change((prev) => withConversationRestored(prev, kept)));
    await laptop.use();
    expect(phone.ids()).toContain('c1');
    expect(laptop.ids()).toContain('c1');
  });
});

describe('an edit on top of one from a fast clock', () => {
  const FAST = 1_800_000_000_000 + 60 * 60 * 1000;
  type Chat = ReturnType<typeof useChat>;
  it.each<[string, (page: Chat) => void]>([
    ['a new name', (page) => page.renameConversation('c1', 'Other')],
    ['a pin', (page) => page.setPinned('c1', true)],
    ['a label', (page) => page.setLabels('c1', ['hr'])],
    ['a scope', (page) => page.setScope({ filenames: ['a.pdf'], tags: [] })],
    ['a saved answer', (page) => page.setTurnSaved('c1-a1', true)],
    ['a note', (page) => page.setTurnNote('c1', 'c1-a1', 'check')],
    ['clearing it', (page) => page.clear()],
  ])('%s counts as later', (_, change) => {
    localStorage.setItem('docrag-chat-history', JSON.stringify(store(chat('c1', { updatedAt: FAST }))));
    const { result } = renderHook(() => useChat());
    act(() => change(result.current));
    act(() => window.dispatchEvent(new Event('pagehide')));
    const saved = JSON.parse(localStorage.getItem('docrag-chat-history') ?? '{}') as ChatStorageV2;
    expect(lastEdit(saved.conversations[0])).toBeGreaterThan(FAST);
  });
});

describe('two people in one browser', () => {
  it("never sends one person's chats to the other's history", async () => {
    const [laptop] = await twoDevices();
    const bob = new Server('h2', 'bob');
    bob.install();
    // Bob has used this browser before, and agreed to all chats being kept.
    const own = chat('b1');
    await laptop.use((page) => {
      expect(page.history.question).toBeNull();
      page.change((prev) => ({ ...prev, conversations: [...prev.conversations, own] }));
    });
    expect(bob.saves).toEqual(['b1']);
  });

  it.each<HistoryChoice>(['off', 'new'])(
    'asks again before sending chats the other person kept here (%s)',
    async (choice) => {
      const bob = new Server('h2', 'bob');
      const shared = new Device();
      bob.install();
      await shared.use(); // nothing here yet: Bob's chats are all kept from now on
      // Alice's first time here, with a chat she keeps to this browser.
      server.install();
      shared.storage = store(chat('private'));
      await shared.use((page) => {
        expect(page.history.question).toEqual({ count: 1, shared: false });
        page.choose(choice);
      });
      expect(server.saves).toEqual([]);

      bob.install();
      await shared.use((page) => {
        expect(page.history.question).toEqual({ count: 1, shared: false });
      });
      expect(bob.saves).toEqual([]);
      // "Only new ones" then holds for good, and isn't asked at each change of key.
      await shared.use((page) => page.choose('new'));
      server.install();
      await shared.use();
      bob.install();
      await shared.use((page) => expect(page.history.question).toBeNull());
      expect(bob.saves).toEqual([]);
    },
  );
});

describe('a choice made while a sync runs', () => {
  /** ``method`` answers as it did, but only once the gate is opened. */
  function gate(method: 'chatChanges' | 'saveChat', from = 1) {
    let open = () => {};
    const opened = new Promise<void>((resolve) => (open = resolve));
    const spy = vi.mocked(api[method]);
    const before = spy.getMockImplementation() as (...args: unknown[]) => Promise<unknown>;
    let calls = 0;
    spy.mockImplementation((async (...args: unknown[]) => {
      calls += 1;
      if (calls >= from) await opened;
      return before(...args);
    }) as never);
    return () => open();
  }

  it('is kept when the first read has pages still to come', async () => {
    // Dropped, or overwritten with "all" once the last page was in.
    const page = { owner: 'alice', shared: false, history: 'h1', tombstone_days: 180, chats: [] };
    vi.mocked(api.chatChanges).mockImplementation(async (since) => ({
      ...page,
      revision: since === 0 ? 1 : 2,
      more: since === 0,
    }));
    const open = gate('chatChanges', 2);
    const device = new Device();
    await device.use(async (browser) => {
      browser.choose('off');
      open();
      await browser.settle();
    });
    expect(JSON.parse(device.local[SERVER_HISTORY_KEY]).histories.h1.choice).toBe('off');
  });

  it('to keep chats here only stops the ones not sent yet', async () => {
    const device = new Device(store(chat('a'), chat('b'), chat('c')));
    const open = gate('saveChat');
    await device.use(async (page) => {
      page.choose('all');
      await page.settle();
      page.choose('off');
      open();
      await page.settle();
    });
    expect(server.saves).toHaveLength(1);
  });
});

it('keeps a question asked offline when a third device then edits its older copy', async () => {
  const [a, b, c] = [new Device(store(chat('x'))), new Device(), new Device()];
  const later = () => vi.setSystemTime(Date.now() + 60_000);
  await a.use((page) => page.choose('all'));
  await b.use();
  await c.use();
  await a.use((page) => page.change(ask('x', 'asked meanwhile')));
  await c.use();
  later();
  server.down = true;
  await b.use((page) => page.change(ask('x', 'asked offline')));
  server.down = false;
  await b.use(); // merges the two
  server.down = true;
  later();
  await c.use((page) => page.change(edit('x', () => ({ title: 'renamed' }))));
  server.down = false;
  for (const device of [c, a, b]) await device.use();
  for (const device of [a, b, c]) {
    expect(device.get('x')?.title).toBe('renamed');
    expect(turnIds(device.get('x'))).toEqual(expect.arrayContaining(['asked offline', 'asked meanwhile']));
  }
});
