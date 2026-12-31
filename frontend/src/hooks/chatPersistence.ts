/** Saving and restoring chat history.
 *
 * localStorage holds a compact copy (instant first paint, other tabs' `storage` events);
 * IndexedDB (chatStore.ts) holds the full one. This module is the format both share:
 * versioned payloads, sanitizing what is read back, compacting what is written, and
 * merging two copies of the same history.
 */
import type { PassageNarrowing } from '../api/types';
import type { ChatTurn } from '../components/ChatMessage';
import {
  type ChatStorageV2,
  type Conversation,
  type ConversationMatch,
  type ConversationScope,
  byRecentUse,
  deriveTitle,
  lastEdit,
  nextEdit,
} from './chat/model';
import { emptyStorage } from './chat/persist';
import { type TabRun, askedSince, withHeld } from './chat/tabMerge';
export {
  EMPTY_SCOPE,
  isEmptyScope,
  TOMBSTONE_MAX_AGE_MS,
  conversationWorkspace,
  CHAT_STORAGE_KEY,
  CHAT_STORAGE_VERSION,
  CHAT_STORAGE_MAX_TURNS,
  CHAT_STORAGE_FALLBACK_TURNS,
  MAX_CONVERSATIONS,
  LOCAL_STORAGE_MAX_CONVERSATIONS,
  FULL_TEXT_CONVERSATIONS,
  MAX_PINNED_CONVERSATIONS,
  MAX_SAVED_CONVERSATIONS,
  TITLE_MAX_CHARS,
  PERSISTED_SOURCE_TEXT_TURNS,
  lastEdit,
  nextEdit,
  deriveTitle,
  emptyConversation,
  byRecentUse,
  capConversations,
  cleanLabels,
  MAX_LABELS,
  LABEL_MAX_CHARS,
} from './chat/model';
export type {
  ConversationScope,
  Conversation,
  DeletedConversation,
  ConversationSummary,
  ConversationMatch,
  ChatStorageV2,
} from './chat/model';
export {
  isChatTurn,
  validTime,
  cleanFollowups,
  sanitizeTask,
  sanitizeNarrowing,
  coverageWorthShowing,
  sanitizeTurn,
  parseDeleted,
  parseConversations,
  sanitizeConversation,
  sanitizeScope,
} from './chat/sanitize';
export {
  compactForStorage,
  conversationsForLocalStorage,
  forChatStore,
  isOnlyEmpty,
  persistStorage,
  emptyStorage,
  reportUnreadableStorage,
  loadStorage,
} from './chat/persist';
export type { PersistOutcome } from './chat/persist';
export { keepPassageText, keepOlderTurns } from './chat/copies';
export { mergeConversations } from './chat/merge';

const SNIPPET_CONTEXT_CHARS = 40;
/** The first turn of each conversation whose text contains ``query`` (any case), with
 *  a snippet around the match. Titles are matched by the list itself. */
export function searchConversations(
  conversations: readonly Conversation[],
  query: string,
): Map<string, ConversationMatch> {
  const needle = query.trim().toLowerCase();
  const matches = new Map<string, ConversationMatch>();
  if (!needle) return matches;
  for (const conversation of conversations) {
    for (const turn of conversation.turns) {
      if (turn.role === 'error') continue;
      const text = turn.content.replace(/\s+/g, ' ');
      const at = text.toLowerCase().indexOf(needle);
      if (at < 0) continue;
      const start = Math.max(0, at - SNIPPET_CONTEXT_CHARS);
      const end = Math.min(text.length, at + needle.length + SNIPPET_CONTEXT_CHARS);
      matches.set(conversation.id, {
        turnId: turn.id,
        snippet: `${start > 0 ? '…' : ''}${text.slice(start, end).trim()}${end < text.length ? '…' : ''}`,
      });
      break;
    }
  }
  return matches;
}
/** ``storage`` without conversation ``id``, with a tombstone at ``at`` so another tab's
 *  copy of it doesn't bring it back on its next save. */
/** ``storage`` with turn ``turnId`` replaced by ``change(turn)``: in conversation
 *  ``conversationId``, or in every conversation holding it when that is undefined (an
 *  edited question's copy shares the earlier turns' ids). Each conversation changed is
 *  stamped edited at ``now``, so other tabs keep the change. */
export function updateTurn(
  storage: ChatStorageV2,
  conversationId: string | undefined,
  turnId: string,
  change: (turn: ChatTurn) => ChatTurn,
  now: number,
): ChatStorageV2 {
  return {
    ...storage,
    conversations: storage.conversations.map((conversation) =>
      (conversationId === undefined || conversation.id === conversationId) &&
      conversation.turns.some((turn) => turn.id === turnId)
        ? {
            ...conversation,
            turns: conversation.turns.map((turn) => (turn.id === turnId ? change(turn) : turn)),
            editedAt: nextEdit(conversation, now),
          }
        : conversation,
    ),
  };
}
export function withoutConversation(
  storage: ChatStorageV2,
  id: string,
  at: number,
): ChatStorageV2 {
  // Never before its last edit, which another device's clock may have put ahead of this
  // one's: the delete was refused as older, and the conversation came back.
  const gone = storage.conversations.find((conversation) => conversation.id === id);
  const when = gone ? Math.max(at, lastEdit(gone)) : at;
  const deleted = [...(storage.deleted ?? []).filter((entry) => entry.id !== id), { id, at: when }];
  const remaining = storage.conversations.filter((conversation) => conversation.id !== id);
  if (remaining.length === 0) return { ...emptyStorage(), deleted };
  const activeConversationId =
    storage.activeConversationId === id
      ? [...remaining].sort(byRecentUse)[0].id
      : storage.activeConversationId;
  return { ...storage, activeConversationId, conversations: remaining, deleted };
}
/** ``conversation`` (just deleted) put back, its tombstone taken away: an Undo. */
export function withConversationRestored(
  storage: ChatStorageV2,
  conversation: Conversation,
  /** Out of Recently deleted (not the delete's own Undo): counted as used now, so a
   *  full history doesn't drop it again at the next new chat. */
  usedNow = false,
): ChatStorageV2 {
  const deleted = (storage.deleted ?? []).filter((entry) => entry.id !== conversation.id);
  const others = storage.conversations.filter((candidate) => candidate.id !== conversation.id);
  // Re-stamped as edited now: a merge with another tab must take it over the
  // tombstone that tab may already have.
  const tombstone = storage.deleted?.find((entry) => entry.id === conversation.id);
  const now = Math.max(nextEdit(conversation), (tombstone?.at ?? 0) + 1);
  const restored = { ...conversation, editedAt: now, ...(usedNow ? { updatedAt: now } : {}) };
  return {
    ...storage,
    conversations: [...others, restored],
    activeConversationId: conversation.id,
    deleted,
  };
}
/** ``storage`` once the answer streaming into conversation ``id`` is over: joined with
 *  what other tabs did to it meanwhile (``held``, their copies).
 *
 *  Deleted in another tab (at or after ``since``): the delete stands, for everything that
 *  was in it when the question was asked. The question and its answer, which that tab
 *  never saw, are kept as a conversation of their own (``keptAs``, its id): under the old
 *  id, an Undo of the delete there would have replaced them. The tombstone is re-stamped
 *  at ``now``, after the answer's own last edit — left at its original time, this tab's
 *  save of the finished answer counted as an edit after the delete and brought the
 *  conversation back in the tab that deleted it. */
export function settleRun(
  storage: ChatStorageV2,
  id: string,
  run: TabRun,
  held: readonly Conversation[],
  since: number,
  keptAs: string,
  now = Date.now(),
): ChatStorageV2 {
  const mine = storage.conversations.find((conversation) => conversation.id === id);
  if (!mine) return storage;
  if (deletedSince(storage, id, since)) {
    const without = withoutConversation(storage, id, now);
    const turns = askedSince(run.start, mine);
    if (turns.length === 0) return without;
    const kept: Conversation = {
      id: keptAs,
      title: deriveTitle(turns),
      createdAt: now,
      updatedAt: now,
      turns,
      ...(mine.scope ? { scope: mine.scope } : {}),
      ...(mine.workspace ? { workspace: mine.workspace } : {}),
    };
    const others = storage.conversations.filter((conversation) => conversation.id !== id);
    return {
      ...without,
      activeConversationId:
        storage.activeConversationId === id ? kept.id : without.activeConversationId,
      conversations: [kept, ...others],
    };
  }
  const joined = withHeld(mine, held, run);
  if (joined === mine) return storage;
  return {
    ...storage,
    conversations: storage.conversations.map((each) => (each.id === id ? joined : each)),
  };
}
/** Whether conversation ``id`` was deleted (in another tab) at or after ``since``. */
export function deletedSince(storage: ChatStorageV2, id: string, since: number): boolean {
  return Boolean(storage.deleted?.some((entry) => entry.id === id && entry.at >= since));
}
/** The scope as question narrowing: its page range — only while exactly one document is
 *  scoped (a range across several documents means nothing), and in order whichever end
 *  was typed first — and its upload date. */
export function scopeNarrowing(scope: ConversationScope): PassageNarrowing | undefined {
  const narrowing: PassageNarrowing = {};
  if (scope.filenames.length === 1) {
    let { pageMin: min, pageMax: max } = scope;
    if (min !== undefined && max !== undefined && min > max) [min, max] = [max, min];
    if (min !== undefined) narrowing.page_min = min;
    if (max !== undefined) narrowing.page_max = max;
  }
  // In order, whichever end was set first (the server refuses after > before).
  let after = scope.uploadedAfter;
  let before = scope.uploadedBefore;
  if (after !== undefined && before !== undefined && after > before) [after, before] = [before, after];
  if (after !== undefined) narrowing.uploaded_after = after;
  if (before !== undefined) narrowing.uploaded_before = before;
  return Object.keys(narrowing).length > 0 ? narrowing : undefined;
}
