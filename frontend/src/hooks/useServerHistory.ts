import { useCallback, useEffect, useRef, useState } from 'react';
import type { Dispatch, MutableRefObject, SetStateAction } from 'react';
import { flushSync } from 'react-dom';
import { ApiClientError, api, apiErrorMessage, getApiKeyVersion, onApiKeyChange } from '../api/client';
import type { ChatRecordResponse } from '../api/types';
import { readStoredJson, writeStored } from '../utils/safeStorage';
import { addManyToTrash } from '../utils/trash';
import { compactForStorage, lastEdit, PERSISTED_SOURCE_TEXT_TURNS } from './chatPersistence';
import type { ChatStorageV2, Conversation } from './chatPersistence';
import { isAnothers, markIn, markOf, withMark, withServerChanges } from './chat/serverMerge';

export const SERVER_HISTORY_KEY = 'docrag-server-history';
export const SYNC_DELAY_MS = 2_000;
// A tab in the background waits for the one in front, which usually made the change.
export const HIDDEN_SYNC_DELAY_MS = 10_000;
export const POLL_MS = 60_000;
const DAY_MS = 24 * 60 * 60 * 1000;
const HISTORIES_REMEMBERED = 5;

/** Which of this browser's chats go to the server: every one, only those started since
 *  the question was answered, or none (and none are fetched). */
export type HistoryChoice = 'all' | 'new' | 'off';

/** What this browser remembers about one history (a key's, on one server). */
interface HistoryState {
  choice: HistoryChoice | null;
  /** The revision its changes are asked from. */
  since: number;
  /** When it last synced. */
  at: number;
  /** Chats that were here before, and stay here ("Only new ones"). */
  excluded: string[];
  /** Deletes the server was told, as ``id@time``. */
  deletes: string[];
}

interface StoredHistories {
  current?: string;
  histories?: Record<string, HistoryState>;
}

const NEW_STATE: HistoryState = { choice: null, since: 0, at: 0, excluded: [], deletes: [] };

function readHistories(): StoredHistories {
  const stored = readStoredJson<StoredHistories>(SERVER_HISTORY_KEY);
  return stored && typeof stored === 'object' ? stored : {};
}

function readState(history: string): HistoryState {
  return { ...NEW_STATE, ...readHistories().histories?.[history] };
}

function writeState(history: string, change: Partial<HistoryState>): void {
  const stored = readHistories();
  const histories = { ...stored.histories, [history]: { ...readState(history), ...change } };
  const kept = Object.entries(histories)
    .sort(([a, x], [b, y]) => Number(b === history) - Number(a === history) || y.at - x.at)
    .slice(0, HISTORIES_REMEMBERED);
  writeStored(
    SERVER_HISTORY_KEY,
    JSON.stringify({ current: history, histories: Object.fromEntries(kept) }),
  );
}

/** The chat hook's own state, as syncing needs it. */
export interface HistoryPort {
  storageRef: MutableRefObject<ChatStorageV2>;
  setStorage: Dispatch<SetStateAction<ChatStorageV2>>;
  streamingConversationIdRef: MutableRefObject<string | null>;
  /** The full history is loaded and can be saved: never synced from the shortened copy
   *  localStorage holds. */
  ready: boolean;
  /** Conversations were put in Recently deleted. */
  onTrashed: () => void;
}

export interface ServerHistory {
  /** The question this browser has yet to answer: how many chats it would send, and
   *  whether everyone who uses the server would see them. Null: none to ask. */
  question: { count: number; shared: boolean } | null;
  choice: HistoryChoice | null;
  /** Everyone who uses this server sees the same history (one key, or none). */
  shared: boolean;
  /** Whose history it is: the key's name. */
  owner: string | null;
  syncedAt: number | null;
  /** Why the last sync didn't finish, for the reader. */
  problem: string | null;
  choose: (choice: HistoryChoice) => void;
}

/** Another key was saved, or the history turned off, while a sync ran. */
class Superseded extends Error {}

function statusOf(err: unknown): number | undefined {
  return err instanceof ApiClientError ? err.statusCode : undefined;
}

function withLock(work: () => Promise<void>): Promise<void> {
  // One tab at a time, where the browser can say so; two at once only meet refusals
  // that merging settles.
  const locks = typeof navigator === 'undefined' ? undefined : navigator.locks;
  return locks ? locks.request(SERVER_HISTORY_KEY, work) : work();
}

/** Keeps this browser's chats and the server's copy the same (CHAT_HISTORY_ENABLED):
 *  a moment after a change, every minute while the page is in front, and on returning
 *  to it. The browser's own copy stays whole, so chats work offline and are sent once
 *  the server is back.
 *
 *  Nothing is sent before this browser was asked once, when it has chats from before;
 *  on a server whose history everyone shares, nothing is fetched either. */
export function useServerHistory(
  enabled: boolean,
  storage: ChatStorageV2,
  pending: boolean,
  { storageRef, setStorage, streamingConversationIdRef, ready, onTrashed }: HistoryPort,
): ServerHistory {
  const [question, setQuestion] = useState<ServerHistory['question']>(null);
  const [choice, setChoice] = useState<HistoryChoice | null>(null);
  const [whose, setWhose] = useState<{ owner: string; shared: boolean } | null>(null);
  const [syncedAt, setSyncedAt] = useState<number | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const live = enabled && ready;
  const liveRef = useRef(live);
  liveRef.current = live;
  const pendingRef = useRef(pending);
  pendingRef.current = pending;
  // The history in use and the revision read up to. Stored only when the next sync
  // starts: by then what this one fetched is saved. A tab closed in between asks for it
  // again rather than never seeing it.
  const readRef = useRef<{ history: string; since: number } | null>(null);
  // Whose the history in use is; null where everyone shares it.
  const ownerRef = useRef<string | null>(null);
  // Chats the server refused as they stand (too large, a workspace gone), and why: by
  // last edit, so a changed one is tried again.
  const refusedRef = useRef(new Map<string, { edit: number; why: string }>());
  const runningRef = useRef(false);
  const againRef = useRef(false);
  const timerRef = useRef<number | undefined>(undefined);

  const apply = useCallback(
    (records: readonly ChatRecordResponse[], history: string) => {
      if (records.length === 0) return;
      const streaming = streamingConversationIdRef.current;
      const { dropped } = withServerChanges(
        storageRef.current,
        records,
        history,
        ownerRef.current,
        streaming,
      );
      // Into Recently deleted here too: a delete made on another device (or by someone
      // else, where the history is shared) can be taken back.
      if (addManyToTrash(dropped.filter((conversation) => conversation.turns.length > 0)) > 0) {
        onTrashed();
      }
      // At once: what is sent next is read from the result.
      flushSync(() =>
        setStorage(
          (prev) => withServerChanges(prev, records, history, ownerRef.current, streaming).storage,
        ),
      );
    },
    [onTrashed, setStorage, storageRef, streamingConversationIdRef],
  );

  const sync = useCallback(async () => {
    const key = getApiKeyVersion();
    /** Every answer is checked before it is used: one read under another key is
     *  another person's. */
    const still = <T,>(value: T): T => {
      if (!liveRef.current || getApiKeyVersion() !== key) throw new Superseded();
      return value;
    };
    const history = await pull();
    if (history === null) {
      setProblem(null); // nothing is to be kept there
      return;
    }
    await sendDeletes(history);
    await sendChats(history);
    writeState(history, { at: Date.now() });
    setSyncedAt(Date.now());

    /** Read what changed; the history's name, or null when nothing is to be sent. */
    async function pull(): Promise<string | null> {
      if (readRef.current) writeState(readRef.current.history, { since: readRef.current.since });
      let name = readRef.current?.history ?? readHistories().current ?? '';
      let since = readRef.current?.since ?? readState(name).since;
      let page = still(await api.chatChanges(since));
      const changedHands = name !== '' && page.history !== name;
      if (page.history !== name || page.revision < since) {
        // Another history than last time, or one that went back in time.
        const restored = page.history === name;
        name = page.history;
        if (restored) writeState(name, { since: 0 });
        const from = readState(name).since;
        if (from !== since) page = still(await api.chatChanges(from));
        since = from;
      }
      let state = readState(name);
      ownerRef.current = page.shared ? null : page.owner;
      // Away for longer than the server remembers deletes: a chat it no longer has may
      // have been deleted. Read it all, and ask before sending what it lacks.
      const away = state.at > 0 && Date.now() - state.at > page.tombstone_days * DAY_MS;
      if (away) {
        writeState(name, { choice: null, since: 0, excluded: [] });
        state = readState(name);
        if (since !== 0) page = still(await api.chatChanges(0));
        since = 0;
      }
      // Another key was in use here: a chat not yet on any server may be the other
      // person's, who may have kept it in this browser on purpose. Asked about again.
      if (
        changedHands &&
        (state.choice === 'all' || state.choice === 'new') &&
        unsent(name).some((id) => !state.excluded.includes(id))
      ) {
        writeState(name, { choice: null });
        state = readState(name);
      }
      // From here on a choice can be made: it is this history's, and is kept.
      writeState(name, {});
      setWhose({ owner: page.owner, shared: page.shared });
      setChoice(state.choice);
      if (state.choice === 'off') {
        setQuestion(null);
        return null;
      }
      if (state.choice === null && page.shared) {
        setQuestion({ count: 0, shared: true });
        readRef.current = null;
        return null;
      }
      const seen = new Set<string>();
      for (;;) {
        apply(page.chats, name);
        page.chats.forEach((chat) => seen.add(chat.id));
        readRef.current = { history: name, since: page.revision };
        if (!page.more) break;
        page = still(await api.chatChanges(page.revision));
      }
      if (away) {
        for (const conversation of storageRef.current.conversations) {
          if (markIn(conversation, name) && !seen.has(conversation.id)) {
            flushSync(() => setStorage((prev) => withMark(prev, conversation.id, undefined)));
          }
        }
      }
      // Read again: it may have been made while the pages came in.
      const { choice } = readState(name);
      if (choice === 'off') return null;
      if (choice === null) {
        const count = unsent(name).length;
        if (count > 0) setQuestion({ count, shared: false });
        else {
          writeState(name, { choice: 'all' });
          setChoice('all');
          setQuestion(null);
        }
      }
      return name;
    }

    /** This browser's chats the history lacks, but for those known to be another's. */
    function unsent(name: string): string[] {
      return storageRef.current.conversations
        .filter(
          (conversation) =>
            conversation.turns.length > 0 &&
            !markIn(conversation, name) &&
            !isAnothers(conversation, ownerRef.current),
        )
        .map((conversation) => conversation.id);
    }

    async function sendDeletes(name: string): Promise<void> {
      const told = new Set(readState(name).deletes);
      const deletes = (storageRef.current.deleted ?? []).filter((entry) => !entry.room);
      for (const { id, at } of deletes) {
        if (readState(name).choice === 'off') return;
        if (told.has(`${id}@${at}`)) continue;
        try {
          still(await api.deleteChat(id, at));
        } catch (err) {
          // Changed elsewhere after it was deleted here: it stays, and comes back.
          if (statusOf(err) !== 409) throw err;
          apply([still(await api.readChat(id))], name);
        }
        told.add(`${id}@${at}`);
        writeState(name, {
          deletes: deletes.map((entry) => `${entry.id}@${entry.at}`).filter((each) => told.has(each)),
        });
      }
    }

    /** The chat as it stands now, when it has something the server lacks. */
    function toSend(id: string, name: string): Conversation | null {
      const state = readState(name);
      if (state.choice === 'off') return null; // chosen while the others were being sent
      const conversation = storageRef.current.conversations.find((each) => each.id === id);
      if (!conversation || id === streamingConversationIdRef.current) return null;
      const mark = markIn(conversation, name);
      if (mark ? lastEdit(conversation) <= mark.edit : conversation.turns.length === 0) return null;
      if (!mark && (state.choice === null || state.excluded.includes(id))) return null;
      if (!mark && isAnothers(conversation, ownerRef.current)) return null;
      return refusedRef.current.get(id)?.edit === lastEdit(conversation) ? null : conversation;
    }

    async function sendChats(name: string): Promise<void> {
      for (const { id } of [...storageRef.current.conversations]) {
        // Twice: a save refused for a change made elsewhere is merged and tried again.
        for (let attempt = 0; attempt < 2; attempt += 1) {
          const conversation = toSend(id, name);
          if (conversation === null) break;
          try {
            const { revision } = await put(conversation, name);
            const mark = markOf(name, ownerRef.current, revision, conversation);
            flushSync(() => setStorage((prev) => withMark(prev, id, mark)));
            break;
          } catch (err) {
            const status = statusOf(err);
            if (status === 409) {
              await readBack(id, name);
            } else if (status !== undefined && [403, 404, 413, 422, 507].includes(status)) {
              const why = `“${conversation.title}” isn’t kept on the server: ${apiErrorMessage(err, '')}`;
              refusedRef.current.set(id, { edit: lastEdit(conversation), why });
              break;
            } else throw err;
          }
        }
      }
      // Said for as long as it is so: the next sync, which doesn't try it again, took
      // the notice away while the chat still wasn't kept.
      const refused = storageRef.current.conversations
        .map((each) => ({ each, at: refusedRef.current.get(each.id) }))
        .filter(({ each, at }) => at?.edit === lastEdit(each));
      setProblem(refused.at(-1)?.at?.why ?? null);
    }

    async function put(conversation: Conversation, name: string) {
      const base = markIn(conversation, name)?.revision ?? 0;
      const { server: _mark, ...sent } = conversation;
      try {
        return still(await api.saveChat(conversation.id, base, sent));
      } catch (err) {
        if (statusOf(err) !== 413) throw err;
        // Too large with every passage's text: the older answers go without theirs.
        const compact = compactForStorage(sent, Number.MAX_SAFE_INTEGER, PERSISTED_SOURCE_TEXT_TURNS);
        return still(await api.saveChat(conversation.id, base, compact));
      }
    }

    async function readBack(id: string, name: string): Promise<void> {
      try {
        apply([still(await api.readChat(id))], name);
      } catch (err) {
        if (statusOf(err) !== 404) throw err;
        flushSync(() => setStorage((prev) => withMark(prev, id, undefined)));
      }
    }
  }, [apply, setStorage, storageRef, streamingConversationIdRef]);

  const run = useCallback(async () => {
    window.clearTimeout(timerRef.current);
    if (!liveRef.current || pendingRef.current) return;
    if (runningRef.current) {
      againRef.current = true;
      return;
    }
    runningRef.current = true;
    try {
      await withLock(sync);
    } catch (err) {
      if (!(err instanceof Superseded)) {
        // Tried again at the next change or poll; the chats are all still here.
        if (liveRef.current) {
          setProblem(apiErrorMessage(err, 'Could not reach the chat history on the server.'));
        }
      }
    } finally {
      runningRef.current = false;
      if (againRef.current) {
        againRef.current = false;
        void run();
      }
    }
  }, [sync]);

  // A moment after a change (a burst of them is one sync), and once loaded.
  useEffect(() => {
    if (!live || pending) return;
    const wait = document.visibilityState === 'hidden' ? HIDDEN_SYNC_DELAY_MS : SYNC_DELAY_MS;
    timerRef.current = window.setTimeout(() => void run(), wait);
    return () => window.clearTimeout(timerRef.current);
  }, [live, pending, storage.conversations, storage.deleted, run]);

  useEffect(() => {
    if (!live) {
      setQuestion(null);
      return;
    }
    const whenSeen = () => {
      if (document.visibilityState !== 'hidden') void run();
    };
    const poll = window.setInterval(whenSeen, POLL_MS);
    document.addEventListener('visibilitychange', whenSeen);
    window.addEventListener('online', whenSeen);
    const unsubscribe = onApiKeyChange(() => {
      readRef.current = null;
      refusedRef.current.clear();
      setQuestion(null);
      setWhose(null);
      setSyncedAt(null);
      setProblem(null);
      void run();
    });
    return () => {
      window.clearInterval(poll);
      document.removeEventListener('visibilitychange', whenSeen);
      window.removeEventListener('online', whenSeen);
      unsubscribe();
    };
  }, [live, run]);

  const choose = useCallback(
    (next: HistoryChoice) => {
      const history = readHistories().current;
      if (!history) return;
      writeState(history, {
        choice: next,
        excluded:
          next === 'new'
            ? storageRef.current.conversations
                .filter((each) => each.turns.length > 0 && !markIn(each, history))
                .map((each) => each.id)
            : [],
      });
      setChoice(next);
      setQuestion(null);
      refusedRef.current.clear();
      void run();
    },
    [run, storageRef],
  );

  return {
    question,
    choice,
    shared: whose?.shared ?? false,
    owner: whose?.owner ?? null,
    syncedAt,
    problem,
    choose,
  };
}
