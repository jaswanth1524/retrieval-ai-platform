import { useEffect, useRef, useState } from 'react';
import type { Dispatch, MutableRefObject, SetStateAction } from 'react';
import { chatStoreAvailable, readChatStore, saveChatStore } from './chatStore';
import { withoutRegenerateAttempt } from '../utils/answerVersions';
import { announceHistorySaved, onHistorySaved } from '../utils/chatChannel';
import {
  CHAT_STORAGE_KEY,
  LOCAL_STORAGE_MAX_CONVERSATIONS,
  capConversations,
  forChatStore,
  isOnlyEmpty,
  lastEdit,
  mergeConversations,
  parseConversations,
  parseDeleted,
  persistStorage,
} from './chatPersistence';
import { type TabRun, holdCopies, withHeld } from './chat/tabMerge';
import type { ChatStorageV2, Conversation } from './chatPersistence';

// How long IndexedDB writes are held back so a burst of changes is written once.
const CHAT_STORE_SAVE_DELAY_MS = 300;

/** The streaming state ``useChat`` owns that saving reads: the answer being streamed,
 *  where it goes, and its text not yet applied. */
export interface StreamingRefs {
  storageRef: MutableRefObject<ChatStorageV2>;
  streamingTurnIdRef: MutableRefObject<string | null>;
  streamingConversationIdRef: MutableRefObject<string | null>;
  bufferedDeltaRef: MutableRefObject<string>;
  /** The question a Regenerate in flight asked again; null for any other answer. */
  regeneratingRef: MutableRefObject<string | null>;
  /** What this tab asked, by conversation (tabMerge.ts). */
  runsRef: MutableRefObject<Map<string, TabRun>>;
}

/** Whether a stored history holds any conversation with turns. */
function holdsConversations(stored: unknown): boolean {
  return (parseConversations(stored) ?? []).some((c) => c.turns.length > 0);
}

/** What to write to IndexedDB: this tab's history with the conversations another tab
 *  stored there and this one never loaded (it only hears of localStorage's 20 most
 *  recent), deletions on either side respected and the history cap applied. */
export function withStoredConversations(
  mine: ChatStorageV2,
  stored: unknown,
  streamingId: string | null,
  runs?: ReadonlyMap<string, TabRun>,
): unknown {
  const incoming = parseConversations(stored)?.filter((c) => c.turns.length > 0);
  const deleted = parseDeleted(stored);
  if (!incoming?.length && !deleted?.length) return forChatStore(mine);
  // The conversation answered here now, with what another tab stored in it: written as it
  // is here, that tab's question was gone from the store until the answer ended.
  const run = streamingId === null ? undefined : runs?.get(streamingId);
  const copies = run ? (incoming ?? []).filter((each) => each.id === streamingId) : [];
  const local =
    run && copies.length > 0
      ? {
          ...mine,
          conversations: mine.conversations.map((each) =>
            each.id === streamingId ? withHeld(each, copies, run) : each,
          ),
        }
      : mine;
  const merged = mergeConversations(local, incoming ?? [], false, deleted, Date.now(), streamingId, runs);
  if (merged === mine) return forChatStore(mine);
  return forChatStore({ ...merged, conversations: capConversations(merged.conversations) });
}

/** Whether merging ``incoming`` into ``before`` made something neither had: a
 *  conversation asked in here and there, joined. That is this tab's to save. */
function joinedAny(before: ChatStorageV2, after: ChatStorageV2, incoming: Conversation[]): boolean {
  const known = new Map<string, number>();
  for (const each of [...before.conversations, ...incoming]) {
    known.set(each.id, Math.max(known.get(each.id) ?? 0, lastEdit(each)));
  }
  return after.conversations.some((each) => lastEdit(each) > (known.get(each.id) ?? 0));
}

/** Saving and restoring the chat history (``useChat``'s storage): localStorage's
 *  compact copy on every change, IndexedDB's full one coalesced (and never before it
 *  was read), a snapshot of an answer cut off by a reload, and other tabs' changes
 *  merged in. */
export function useChatPersistence(
  storage: ChatStorageV2,
  setStorage: Dispatch<SetStateAction<ChatStorageV2>>,
  pending: boolean,
  {
    storageRef,
    streamingTurnIdRef,
    streamingConversationIdRef,
    bufferedDeltaRef,
    regeneratingRef,
    runsRef,
  }: StreamingRefs,
): {
  persistError: boolean;
  persistPartial: boolean;
  historyReady: boolean;
  historyLoaded: boolean;
} {
  // True when the last persist attempt failed even after the reduced-payload retry
  // below — the session is memory-only from that point on until a write succeeds.
  const [persistError, setPersistError] = useState(false);
  // True when the reduced-payload retry *succeeded*: the active conversation is saved
  // but the others aren't. Distinct from persistError because "some of this survives a
  // reload" and "none of this survives a reload" need different warnings.
  const [persistPartial, setPersistPartial] = useState(false);
  // The next IndexedDB write, held back by CHAT_STORE_SAVE_DELAY_MS (see the save effect).
  const pendingChatStoreRef = useRef<ChatStorageV2 | null>(null);
  // The state a merge of another tab's save produced (not written back; see the save).
  const mergedFromOtherTabRef = useRef<ChatStorageV2 | null>(null);
  // The state the save last dealt with (queued, or skipped as another tab's own).
  const lastWrittenRef = useRef<ChatStorageV2 | null>(null);
  const chatStoreTimerRef = useRef<number | undefined>(undefined);
  // How localStorage's compact copy went: it matters once IndexedDB's fails too.
  const localOutcomeRef = useRef<ReturnType<typeof persistStorage>>('saved');
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);
  const flushChatStore = () => {
    window.clearTimeout(chatStoreTimerRef.current);
    const pendingStorage = pendingChatStoreRef.current;
    pendingChatStoreRef.current = null;
    if (pendingStorage === null) return;
    // Mirrors persistStorage: a lone empty conversation clears the store rather than
    // being saved — unless another tab's conversations are stored there: those are
    // merged in and kept (clearing deleted them, and their tombstones with them).
    void saveChatStore(forChatStore(pendingStorage), (stored) =>
      isOnlyEmpty(pendingStorage) && !holdsConversations(stored)
        ? undefined
        : withStoredConversations(
              pendingStorage,
              stored,
              streamingConversationIdRef.current,
              runsRef.current,
            ),
    ).then(
      (saved) => {
        if (!mountedRef.current) return;
        // The full history is safe in IndexedDB: a localStorage quota miss loses nothing.
        if (saved) {
          // Other tabs read it and merge: an older conversation changed here reaches
          // them now, not at their next reload.
          announceHistorySaved();
          setPersistError(false);
          setPersistPartial(false);
        } else {
          // Only localStorage's compact copy (older passage text and turns dropped) is
          // saved now, if that. This used to pass without a word.
          setPersistError(localOutcomeRef.current === 'failed');
          setPersistPartial(true);
        }
      },
    );
  };
  // IndexedDB holds the full history (see chatStore.ts). Nothing is written there until
  // it has been read: saving first would replace it with localStorage's compact copy.
  const [chatStoreReady, setChatStoreReady] = useState(() => !chatStoreAvailable());
  // Set once the stored history was read (or found empty). After a failed read nothing
  // is written there this session: the full history may still be in it, and the next
  // save would have replaced it with localStorage's 20 most recent conversations.
  const chatStoreWritableRef = useRef(false);
  const [chatStoreUnreadable, setChatStoreUnreadable] = useState(false);

  useEffect(() => {
    if (chatStoreReady) return;
    let cancelled = false;
    void readChatStore().then((read) => {
      if (cancelled) return;
      if (read.status === 'failed') {
        setChatStoreUnreadable(true);
        setChatStoreReady(true);
        return;
      }
      const raw = read.status === 'data' ? read.value : null;
      // An empty conversation holds nothing to restore, and merging one in next to the
      // fresh one this load already made showed two "New chat" rows.
      const incoming = parseConversations(raw)?.filter((c) => c.turns.length > 0);
      const deleted = parseDeleted(raw);
      if ((incoming && incoming.length > 0) || deleted?.length) {
        setStorage((prev) =>
          mergeConversations(
            prev,
            incoming ?? [],
            true,
            deleted,
            Date.now(),
            streamingConversationIdRef.current,
            runsRef.current,
          ),
        );
      }
      chatStoreWritableRef.current = true;
      setChatStoreReady(true);
    });
    return () => {
      cancelled = true;
    };
    // Once, on mount.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // What a reload or a discarded tab would find: the answer being streamed is cut off
  // there, so it is saved as stopped — saved as-is it read as finished after the
  // reload, and went back as history. One with no text yet, and a Regenerate's second
  // copy of its question, are left out, as Stop leaves them out.
  const persistStreamSnapshot = () => {
    const turnId = streamingTurnIdRef.current;
    const streamingId = streamingConversationIdRef.current;
    const current = storageRef.current;
    const pendingText = bufferedDeltaRef.current;
    const again = regeneratingRef.current;
    const cutOff = (conversation: Conversation): Conversation => {
      if (turnId === null) return conversation;
      const turns =
        again !== null
          ? withoutRegenerateAttempt(conversation.turns, turnId, again)
          : conversation.turns
              .map((turn) =>
                turn.id === turnId
                  ? { ...turn, content: turn.content + pendingText, stopped: true }
                  : turn,
              )
              .filter((turn) => turn.id !== turnId || turn.content !== '');
      return { ...conversation, turns };
    };
    const run = streamingId === null ? undefined : runsRef.current.get(streamingId);
    const snapshot =
      streamingId === null
        ? current
        : {
            ...current,
            conversations: current.conversations.map((conversation) => {
              if (conversation.id !== streamingId) return conversation;
              // With what another tab asked in it meanwhile: this is written over that.
              const cut = cutOff(conversation);
              return run ? withHeld(cut, run.held, run) : cut;
            }),
          };
    persistStorage(snapshot);
    // Best effort: the page may be gone before this commits; localStorage has it.
    // This snapshot supersedes any write still waiting on its timer.
    window.clearTimeout(chatStoreTimerRef.current);
    pendingChatStoreRef.current = null;
    // Not before the stored history was read: this would replace it with this copy.
    if (chatStoreAvailable() && chatStoreWritableRef.current) {
      // Merged like any other save: a plain put overwrote what other tabs had stored.
      void saveChatStore(forChatStore(snapshot), (stored) =>
        withStoredConversations(
          snapshot,
          stored,
          streamingConversationIdRef.current,
          runsRef.current,
        ),
      );
    }
  };

  // While an answer streams: the other conversations and the selection as last seen,
  // to tell a delta (skipped) from a rename, pin, delete or switch elsewhere (saved).
  const outsideStreamRef = useRef<{
    others: Conversation[];
    active: string | null;
    deleted: ChatStorageV2['deleted'];
  } | null>(null);

  useEffect(() => {
    // Skip writes while a stream is in flight — the assistant turn's content mutates
    // on every delta, and persisting each one would thrash localStorage. `pagehide`
    // below covers a reload or navigation that lands mid-stream. A change outside the
    // streaming conversation is saved at once, though: conversations stay usable
    // mid-answer, and a rename or delete made then used to wait for the answer to end
    // (other tabs didn't see it, and closing the tab lost it).
    if (pending) {
      const streamingId = streamingConversationIdRef.current;
      const seen = {
        others: storage.conversations.filter((conversation) => conversation.id !== streamingId),
        active: storage.activeConversationId,
        deleted: storage.deleted,
      };
      const before = outsideStreamRef.current;
      outsideStreamRef.current = seen;
      const changed =
        before !== null &&
        (before.active !== seen.active ||
          before.deleted !== seen.deleted ||
          before.others.length !== seen.others.length ||
          before.others.some((conversation, index) => conversation !== seen.others[index]));
      if (changed && chatStoreReady) persistStreamSnapshot();
      return;
    }
    outsideStreamRef.current = null;
    const outcome = persistStorage(storage);
    localOutcomeRef.current = outcome;
    // With IndexedDB, its save decides what is said (flushChatStore): "only partly saved"
    // showed for a moment on every change of a long history that was saved whole.
    if (!chatStoreAvailable() || chatStoreUnreadable) {
      setPersistError(outcome === 'failed');
      // Without IndexedDB, localStorage's copy is all there is, and it holds only the
      // most recent conversations.
      setPersistPartial(
        outcome === 'partial' ||
          chatStoreUnreadable ||
          (outcome === 'saved' && storage.conversations.length > LOCAL_STORAGE_MAX_CONVERSATIONS),
      );
    }
    if (!chatStoreReady || !chatStoreAvailable() || !chatStoreWritableRef.current) return;
    // Merged in from what another tab just saved: that tab wrote the full history
    // already. Writing it back (and announcing it) made every tab rewrite the whole
    // history after each edit anywhere.
    // Not with a write still waiting: it holds this tab's history from before the
    // merge, and would put it back over the other tab's.
    if (storage === mergedFromOtherTabRef.current && pendingChatStoreRef.current === null) {
      lastWrittenRef.current = storage;
      return;
    }
    lastWrittenRef.current = storage;
    // Coalesced: every scope click, rename or rating used to rewrite the whole history
    // in IndexedDB at once; a burst of changes now costs one write. The timer is not
    // cancelled on unmount (the write must still land), and a hidden tab or pagehide
    // flushes it early.
    pendingChatStoreRef.current = storage;
    window.clearTimeout(chatStoreTimerRef.current);
    chatStoreTimerRef.current = window.setTimeout(flushChatStore, CHAT_STORE_SAVE_DELAY_MS);
    // persistStreamSnapshot and flushChatStore only read refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storage, pending, chatStoreReady, chatStoreUnreadable]);

  useEffect(() => {
    const onVisibility = () => {
      if (document.visibilityState !== 'hidden') return;
      // Mid-answer nothing is saved until the answer ends, and a mobile browser can
      // discard a hidden tab without a pagehide: the question and the answer so far
      // were lost. The finished answer replaces this copy when it lands.
      if (streamingTurnIdRef.current !== null) persistStreamSnapshot();
      else flushChatStore();
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => document.removeEventListener('visibilitychange', onVisibility);
    // flushChatStore and persistStreamSnapshot only read refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    // A reload, a link followed in this tab, or a closed tab during a 1-2 minute answer
    // used to lose the question and everything streamed so far.
    window.addEventListener('pagehide', persistStreamSnapshot);
    return () => window.removeEventListener('pagehide', persistStreamSnapshot);
    // persistStreamSnapshot only reads refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Another tab saved the full history: read it and merge what this tab lacks (the
  // conversations localStorage's storage event doesn't carry). Only once this tab's
  // own read is done, and never one it couldn't read.
  useEffect(() => {
    if (!chatStoreReady || chatStoreUnreadable) return;
    let reading = false;
    // Told again while a read was going: that read may have run before the second
    // save committed, so one more follows it (the second change used to wait for the
    // next save or a reload).
    let again = false;
    let closed = false;
    const read = () => {
      reading = true;
      again = false;
      // Settled whatever happens: a read or merge that threw left ``reading`` set, and
      // every later save from another tab was only noted, never read.
      void readChatStore()
        .then((result) => {
          if (closed) return;
          if (result.status === 'data') {
            const incoming = parseConversations(result.value)?.filter((c) => c.turns.length > 0);
            const deleted = parseDeleted(result.value);
            if (incoming?.length || deleted?.length) {
              holdCopies(runsRef.current, streamingConversationIdRef.current, incoming ?? []);
              setStorage((prev) => {
                const next = mergeConversations(
                  prev,
                  incoming ?? [],
                  false,
                  deleted,
                  Date.now(),
                  streamingConversationIdRef.current,
                  runsRef.current,
                );
                // Only the other tab's changes: an edit made here in the same moment
                // (in ``prev``, not yet saved) must still be written, and so must a
                // conversation both tabs asked in, joined here.
                if (next !== prev) {
                  mergedFromOtherTabRef.current =
                    prev === lastWrittenRef.current && !joinedAny(prev, next, incoming ?? [])
                      ? next
                      : null;
                }
                return next;
              });
            }
          }
        })
        .catch(() => undefined)
        .finally(() => {
          reading = false;
          if (!closed && again) read();
        });
    };
    const unsubscribe = onHistorySaved(() => {
      if (reading) {
        again = true;
        return;
      }
      read();
    });
    return () => {
      closed = true;
      unsubscribe();
    };
  }, [chatStoreReady, chatStoreUnreadable, setStorage, streamingConversationIdRef, runsRef]);

  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key !== CHAT_STORAGE_KEY || !event.newValue) return;
      try {
        const payload: unknown = JSON.parse(event.newValue);
        const incoming = parseConversations(payload);
        if (!incoming) return;
        holdCopies(runsRef.current, streamingConversationIdRef.current, incoming);
        setStorage((prev) =>
          mergeConversations(
            prev,
            incoming,
            false,
            parseDeleted(payload),
            Date.now(),
            streamingConversationIdRef.current,
            runsRef.current,
          ),
        );
      } catch {
        // Another tab wrote something unreadable; keep what this tab has.
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
    // All stable (a state setter and refs): registered once, as before.
  }, [setStorage, streamingConversationIdRef, runsRef]);

  return {
    persistError,
    persistPartial,
    // Not after a failed read: what is loaded is only localStorage's partial copy, and
    // App prunes drafts against it (a draft of a conversation only IndexedDB holds).
    historyReady: chatStoreReady && !chatStoreUnreadable,
    // The IndexedDB read has finished, however it went: what is in ``storage`` is all
    // this session will load.
    historyLoaded: chatStoreReady,
  };
}
