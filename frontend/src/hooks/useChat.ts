import { useCallback, useMemo, useRef, useState } from 'react';
import type { FeedbackRating, LlmProvider, QuestionOptions, QuestionOverrides } from '../api/types';
import type { ChatTurn } from '../components/ChatMessage';
import { buildHistory, historyForQuestion } from '../utils/history';
import { newId } from '../utils/id';
import { sliceWhole } from '../utils/text';
import { addToTrash } from '../utils/trash';
import { useAnswerQueries, type SavedAnswer } from './chat/answers';
import { conversationsJson } from './chat/persist';
import type { StageTiming } from './chat/stageLabels';
import { useConversationSummaries } from './chat/summaries';
import { useTurnMarks } from './chat/turnMarks';
import { useAskRun } from './chat/useAskRun';
import { useCapTrash } from './chat/useCapTrash';
import { useConversationScopes } from './chat/useConversationScopes';
import { useHistoryGate } from './chat/useHistoryGate';
import {
  EMPTY_SCOPE,
  TITLE_MAX_CHARS,
  capConversations,
  conversationWorkspace,
  loadStorage,
  nextEdit,
  searchConversations as searchStoredConversations,
  withConversationRestored,
  withoutConversation,
} from './chatPersistence';
import type {
  ChatStorageV2,
  Conversation,
  ConversationMatch,
  ConversationScope,
  ConversationSummary,
} from './chatPersistence';
import { chatStoreAvailable } from './chatStore';
import { withCurrentScope } from './useAskActions';
import type { AnswerOutcome } from './useBackgroundNotice';
import { useChatPersistence } from './useChatPersistence';
import { useConversationActions } from './useConversationActions';
import type { ImportItem } from './useConversationActions';
import type { HistoryPort } from './useServerHistory';

// Re-exported for the components and tests that import them from here. One question's run
// (asking, streaming, its stage) is chat/useAskRun.ts.
export type { SavedAnswer } from './chat/answers';
export { answeredTurn } from './chat/answeredTurn';
export { BUSY_RETRY_ATTEMPTS, busyRetrySeconds, countDown, withBusyRetry } from './chat/busyRetry';
export { stageLabel } from './chat/stageLabels';
export type { StageTiming } from './chat/stageLabels';
export { STREAM_COMMIT_MS, STREAM_FLUSH_MS } from './chat/useAskRun';
export { mergeConversations } from './chatPersistence';
export type {
  Conversation,
  ConversationMatch,
  ConversationScope,
  ConversationSummary,
} from './chatPersistence';
export type { ImportItem } from './useConversationActions';
export { buildHistory, historyForQuestion };
export { withoutRegenerateAttempt } from '../utils/answerVersions';

export interface UseChatResult {
  /** For useServerHistory: the stored history and how to change it. */
  historyPort: HistoryPort & { storage: ChatStorageV2 };
  turns: ChatTurn[];
  /** False until the full history has loaded from IndexedDB (true where there is none). */
  historyReady: boolean;
  /** False while a question sent now would wait for the history to load. */
  readyToAsk: boolean;
  /** Bumped when this hook put conversations into Recently deleted itself: one the
   *  history cap let go, or a conversation's turns before a Clear. */
  trashedVersion: number;
  /** Any answer in flight, in whichever conversation. */
  pending: boolean;
  /** The conversation the answer in flight is written to; null when none is. */
  streamingConversationId: string | null;
  /** The answer a Continue is writing into, while it runs (null otherwise). */
  continuingTurnId: string | null;
  /** The new answer in flight, by turn id (null when none, or for a Continue). */
  answeringTurnId: string | null;
  /** How the last run ended (answered, stopped, failed); null before any. */
  lastOutcome: AnswerOutcome | null;
  /** The turns of the conversation asked in last (the active one's before any ask). */
  askedTurns: ChatTurn[];
  // Human-readable label for the stage the in-flight question is on, or null when
  // nothing is in flight. Driven by real server `stage` events rather than a hardcoded
  // string, so a 30s retrieval no longer looks identical to a frozen UI.
  stage: string | null;
  /** Timing of the question in flight (null when none is): drives the elapsed time. */
  stageTiming: StageTiming | null;
  persistError: boolean;
  persistPartial: boolean;
  conversations: ConversationSummary[];
  /** Every saved answer across the conversations, newest first. */
  savedAnswers: SavedAnswer[];
  /** Answers citing `filename` in conversations asked in `workspace` ('' = default),
   *  newest first. */
  answersCiting: (filename: string, workspace: string) => SavedAnswer[];
  /** Every answer in ``workspace``'s conversations, newest first, with its question. */
  answersIn: (workspace: string) => SavedAnswer[];
  activeConversationId: string | null;
  // The active conversation's search scope.
  scope: ConversationScope;
  /** The workspace the active conversation's questions went to ('' = default), or null
   *  while it has none and so belongs to whichever workspace asks first. */
  conversationWorkspace: string | null;
  /** A scope, or an updater of the current one — updaters compose, so two setters
   *  called in the same tick (clear files, then clear tags) don't undo each other. */
  setScope: (scope: ConversationScope | ((prev: ConversationScope) => ConversationScope)) => void;
  /** Drop names that are no longer indexed, and tags no document carries any more
   *  (when ``indexedTags`` is given), from every conversation's scope. */
  pruneScopes: (indexedFilenames: string[], indexedTags?: string[]) => void;
  /** Drop just these filenames from every conversation's scope. Unlike pruneScopes it
   *  needs no snapshot of the whole corpus, which can be stale by the time it runs.
   *  `workspace`: the one they were deleted from (the one in use when absent). */
  removeFromScopes: (filenames: string[], workspace?: string) => void;
  ask: (
    question: string,
    provider?: LlmProvider,
    overrides?: QuestionOverrides,
    filenames?: string[],
    options?: QuestionOptions,
  ) => Promise<void>;
  /** Ask `question` in place of an earlier user turn, in a new conversation forked
   *  just before it — the original conversation stays as it was. */
  editAndResend: (
    turnId: string,
    question: string,
    provider?: LlmProvider,
    overrides?: QuestionOverrides,
    filenames?: string[],
    options?: QuestionOptions,
  ) => Promise<void>;
  /** Add a conversation from a JSON export; false when the file holds no turns. */
  importConversation: (raw: unknown, title?: string) => boolean;
  /** Add the conversations of an "Export all" file, with their own dates, into the
   *  room the history has left. Existing conversations are pushed out to make room only
   *  with ``makeRoom`` (the least recently used, never a pinned, the active or the
   *  answering one); ``removed`` counts those, ``skipped`` the valid ones that didn't fit. */
  importConversations: (
    items: readonly ImportItem[],
    options?: { makeRoom?: boolean },
  ) => { imported: number; skipped: number; removed: number };
  /** How many of ``items`` are valid conversations, and how many fit without removing
   *  any (asked before importing, to offer making room). */
  importPreview: (items: readonly ImportItem[]) => { valid: number; room: number; recoverable: number };
  cancel: () => void;
  clear: () => void;
  newConversation: () => void;
  switchConversation: (id: string) => void;
  renameConversation: (id: string, title: string) => void;
  /** The deleted conversation (null when it couldn't be: an answer streams into it). */
  deleteConversation: (id: string) => Conversation | null;
  /** Put a just-deleted conversation back (the delete's Undo). */
  restoreConversation: (conversation: Conversation, usedNow?: boolean) => void;
  /** Pin or unpin; false (nothing changes) past MAX_PINNED_CONVERSATIONS pins. */
  setPinned: (id: string, pinned: boolean) => boolean;
  /** Replace a conversation's labels (cleaned; an empty list removes them). */
  setLabels: (id: string, labels: string[]) => void;
  /** Rename a label on every conversation (``to`` null: remove it everywhere). */
  renameLabel: (from: string, to: string | null) => void;
  /** Conversations whose question or answer text contains `query`, by id. Reads the
   *  latest history, so call it from an effect or a memo keyed on `conversations`. */
  searchConversations: (query: string) => Map<string, ConversationMatch>;
  /** `undefined` takes a rating back (it could not be sent). */
  setTurnFeedback: (
    turnId: string,
    rating: FeedbackRating | undefined,
    conversationId?: string,
  ) => void;
  /** Every conversation with turns, as one JSON document (Export all conversations);
   *  importConversations reads it back. */
  allConversationsJson: (label?: string) => string;
  /** Mark (or, after a failed send, unmark) one cited source of a turn not relevant. */
  setSourceIrrelevant: (
    turnId: string,
    sourceNumber: number,
    marked: boolean,
    conversationId?: string,
  ) => void;
  /** Save (or unsave) an answer of ``conversationId`` (the open one when omitted). */
  setTurnSaved: (turnId: string, saved: boolean, conversationId?: string) => void;
  /** The reader's note on a saved answer ("" removes it). */
  setTurnNote: (conversationId: string, turnId: string, note: string) => void;
  /** Make an answer's earlier version (by index) the answer again. */
  restoreAnswerVersion: (turnId: string, index: number) => void;
  /** Mark an answer looked at in the Needs review panel (or not). */
  setTurnReviewed: (conversationId: string, turnId: string, reviewed: boolean) => void;
}


const NO_TURNS: ChatTurn[] = [];

export function useChat(): UseChatResult {
  const [storage, setStorage] = useState<ChatStorageV2>(loadStorage);
  const { conversations, activeConversationId } = storage;
  const activeConversation =
    conversations.find((conversation) => conversation.id === activeConversationId) ??
    conversations[0];
  const turns = activeConversation?.turns ?? [];
  // Kept in sync every render (not inside an effect — it must be current before ask's
  // first read, not one render behind) so `ask` below can be a stable useCallback
  // identity: reading through the ref instead of closing over `activeConversation`
  // directly means `ask`'s reference doesn't change on every delta, which matters
  // because it's passed down as ChatMessage's onRetry prop and an unstable onRetry
  // defeats React.memo(ChatMessage) — see App.tsx's askQuestion.
  const activeConversationRef = useRef(activeConversation);
  activeConversationRef.current = activeConversation;

  const storageRef = useRef(storage);
  storageRef.current = storage;
  const {
    runAsk,
    pending,
    stage,
    stageTiming,
    streamingConversationId,
    continuingTurnId,
    answeringTurnId,
    lastOutcome,
    askedConversationId,
    setPending,
    setStage,
    setStreamingConversationId,
    setAskedConversationId,
    streamingTurnIdRef,
    streamingConversationIdRef,
    bufferedDeltaRef,
    regeneratingRef,
    runsRef,
    inflightRef,
  } = useAskRun(setStorage, storageRef, activeConversationRef);
  // The conversation asked in last, for what the background notice says once it ends.
  const askedTurns = useMemo(
    () =>
      conversations.find((conversation) => conversation.id === askedConversationId)?.turns ??
      activeConversation?.turns ??
      NO_TURNS,
    [conversations, askedConversationId, activeConversation],
  );
  const { persistError, persistPartial, historyReady, historyLoaded } = useChatPersistence(storage, setStorage, pending, {
    storageRef,
    streamingTurnIdRef,
    streamingConversationIdRef,
    bufferedDeltaRef,
    regeneratingRef,
    runsRef,
  });
  const { trashedVersion, onTrashed } = useCapTrash(storage, historyLoaded);
  const {
    importConversation,
    importPreview,
    importConversations,
    newConversation,
    switchConversation,
    renameConversation,
    setPinned,
    setLabels,
    renameLabel,
  } = useConversationActions(setStorage, storageRef, streamingConversationIdRef);

  const gate = useHistoryGate(historyLoaded);
  const { readyRef: readyToAskRef, opened: historyOpened } = gate;
  const pendingRef = useRef(pending);
  pendingRef.current = pending;

  /** Waits for the stored history to load, for a question sent before. False when
   *  another is on its way already, or this one was stopped. */
  const historyThere = useCallback(async (): Promise<boolean> => {
    if (inflightRef.current) return false;
    const waiting = new AbortController();
    inflightRef.current = waiting;
    const active = activeConversationRef.current?.id ?? null;
    // Shown as an answer on its way (Stop included), without holding the conversation as
    // one being written to: the history loads into it.
    setStreamingConversationId(active);
    setAskedConversationId(active);
    setPending(true);
    setStage('loading your earlier messages…');
    await historyOpened(waiting.signal);
    inflightRef.current = null;
    if (!waiting.signal.aborted) return true;
    setStreamingConversationId(null);
    setPending(false);
    setStage(null);
    return false;
  }, [historyOpened, inflightRef, setAskedConversationId, setPending, setStage, setStreamingConversationId]);

  const ask = useCallback(
    async (
      question: string,
      provider?: LlmProvider,
      overrides?: QuestionOverrides,
      filenames?: string[],
      options?: QuestionOptions,
    ) => {
      const askedIn = activeConversationRef.current?.id;
      if (!readyToAskRef.current && !(await historyThere())) return;
      const conversation =
        storageRef.current.conversations.find((each) => each.id === askedIn) ??
        activeConversationRef.current;
      const turns = conversation?.turns ?? [];
      // Regenerating (or reformatting) an answer: with the conversation as it stood
      // when its question was asked — an earlier answer's later turns are no part of
      // it — and in the style it was asked for, unless another is asked for now.
      const replacing = options?.replacesAnswer
        ? turns.findIndex((turn) => turn.id === options.replacesAnswer)
        : -1;
      const replaced = replacing >= 0 ? turns[replacing] : undefined;
      const history =
        replacing >= 1 ? buildHistory(turns.slice(0, replacing - 1)) : historyForQuestion(turns, question);
      const restyled =
        replaced?.style && options && !options.answerFormat && !options.answerLanguage
          ? { ...options, ...replaced.style }
          : options;
      await runAsk(
        conversation ?? null,
        question,
        history,
        provider,
        overrides,
        filenames,
        restyled,
      );
    },
    [runAsk, historyThere, readyToAskRef],
  );

  const editAndResend = useCallback(
    async (
      turnId: string,
      question: string,
      provider?: LlmProvider,
      overrides?: QuestionOverrides,
      filenames?: string[],
      options?: QuestionOptions,
    ) => {
      const editedIn = activeConversationRef.current?.id;
      if (!readyToAskRef.current && !(await historyThere())) return;
      if (inflightRef.current) return;
      const source = storageRef.current.conversations.find((each) => each.id === editedIn);
      const index = source?.turns.findIndex((turn) => turn.id === turnId) ?? -1;
      if (!source || index < 0 || source.turns[index].role !== 'user') {
        // Shown as waiting for the history until now.
        setStreamingConversationId(null);
        setPending(false);
        setStage(null);
        return;
      }
      // Passages the question was asked about (or without) stay with it when it is
      // edited; otherwise the conversation's scope applies, as for any new question.
      const asked = source.turns[index].narrowing;
      // Picked passages are the whole scope, as when they were first asked about.
      const picked = Boolean(asked?.chunk_ids?.length);
      // Picked passages name one workspace's chunks: no "Also search" with them.
      const { workspaces: _alsoSearch, ...withoutWorkspaces } = options ?? {};
      // Left-out passages keep the scope as it is now (its page range and dates), as
      // Retry and Regenerate do — not the one stored on the turn.
      const editedOptions = picked
        ? { ...withoutWorkspaces, narrowing: asked, tags: [] }
        : asked?.exclude_chunk_ids
          ? { ...options, narrowing: withCurrentScope(asked, options?.narrowing) }
          : options;
      // The copy's earlier answers aren't saved again: a saved one stays saved where it
      // was, rather than listed once per edit.
      const prior = source.turns.slice(0, index).map((turn) => {
        if (!turn.saved) return turn;
        const { saved: _saved, ...rest } = turn;
        return rest;
      });
      const now = Date.now();
      const fork: Conversation = {
        id: newId(),
        title: prior.some((turn) => turn.role === 'user')
          ? sliceWhole(`${source.title} (edited)`, TITLE_MAX_CHARS)
          : 'New chat',
        createdAt: now,
        updatedAt: now,
        turns: prior,
        scope: source.scope,
        ...(source.workspace ? { workspace: source.workspace } : {}),
        // Filed with the conversation it was edited from.
        ...(source.labels?.length ? { labels: [...source.labels] } : {}),
      };
      setStorage((prev) => ({
        ...prev,
        activeConversationId: fork.id,
        conversations: capConversations([fork, ...prev.conversations], fork.id),
      }));
      await runAsk(
        fork,
        question,
        buildHistory(prior),
        provider,
        overrides,
        picked ? undefined : filenames,
        editedOptions,
      );
    },
    [
      runAsk,
      historyThere,
      readyToAskRef,
      inflightRef,
      setPending,
      setStage,
      setStreamingConversationId,
    ],
  );

  const { setScope, pruneScopes, removeFromScopes } = useConversationScopes(setStorage, historyLoaded);

  // Stable identities (pending is read through a ref) so components receiving these
  // don't re-render on every streamed delta.
  const cancel = useCallback(() => {
    inflightRef.current?.abort();
  }, [inflightRef]);

  // While an answer streams, only the conversation it is written to is held: the others
  // can be opened, started, cleared and deleted (the answer goes to its own by id).
  const isStreamingInto = useCallback(
    (id: string | undefined | null) =>
      pendingRef.current && id != null && id === streamingConversationIdRef.current,
    [streamingConversationIdRef],
  );

  const clear = useCallback(() => {
    const active = activeConversationRef.current;
    if (isStreamingInto(active?.id)) return;
    // Cleared here: a copy from before is not to be joined back in.
    if (active) runsRef.current.delete(active.id);
    if (active && active.turns.length > 0) {
      // Its turns can be had back from Recently deleted, as a copy of their own (the
      // conversation itself stays, empty, so its id is live).
      addToTrash({ ...active, id: newId(), title: `${active.title} (cleared)`, pinned: false });
      onTrashed();
    }
    setStorage((prev) => ({
      ...prev,
      conversations: prev.conversations.map((conversation) => {
        if (conversation.id !== prev.activeConversationId) return conversation;
        // The title came from the first question, which is gone now. An edit (not just
        // activity), so the empty version wins over other tabs' copies.
        const at = nextEdit(conversation);
        return { ...conversation, turns: [], title: 'New chat', updatedAt: at, editedAt: at, clearedAt: at };
      }),
    }));
  }, [isStreamingInto, onTrashed, runsRef]);

  // Returns what was deleted, so the caller can offer it back (restoreConversation).
  const deleteConversation = useCallback((id: string): Conversation | null => {
    if (isStreamingInto(id)) return null;
    const removed = storageRef.current.conversations.find((conversation) => conversation.id === id);
    setStorage((prev) => withoutConversation(prev, id, Date.now()));
    return removed ?? null;
  }, [isStreamingInto]);

  const restoreConversation = useCallback((conversation: Conversation, usedNow = false) => {
    setStorage((prev) => withConversationRestored(prev, conversation, usedNow));
  }, []);

  const searchConversations = useCallback(
    (query: string) => searchStoredConversations(storageRef.current.conversations, query),
    [],
  );

  const allConversationsJson = useCallback(
    (label?: string) => conversationsJson(storageRef.current.conversations, label),
    [],
  );

  // These change one conversation's turn (the active one unless named): an edited
  // question's copy shares the earlier turns' ids, so matching the id alone rated,
  // marked or swapped the answer in both conversations.
  const {
    setSourceIrrelevant,
    setTurnSaved,
    setTurnNote,
    setTurnReviewed,
    restoreAnswerVersion,
    setTurnFeedback,
  } = useTurnMarks(setStorage);

  const { savedAnswers, answersIn, answersCiting } = useAnswerQueries(conversations, storageRef);

  const summaries = useConversationSummaries(conversations);

  return {
    turns,
    historyReady,
    readyToAsk: gate.ready,
    trashedVersion,
    streamingConversationId,
    answeringTurnId,
    continuingTurnId,
    lastOutcome,
    askedTurns,
    scope: activeConversation?.scope ?? EMPTY_SCOPE,
    conversationWorkspace: activeConversation ? conversationWorkspace(activeConversation) : null,
    setScope,
    pruneScopes,
    removeFromScopes,
    editAndResend,
    importConversation,
    importConversations,
    importPreview,
    pending,
    stage,
    stageTiming,
    persistError,
    persistPartial,
    conversations: summaries,
    savedAnswers,
    answersCiting,
    answersIn,
    activeConversationId: activeConversation?.id ?? null,
    ask,
    cancel,
    clear,
    newConversation,
    switchConversation,
    renameConversation,
    deleteConversation,
    restoreConversation,
    setPinned,
    setLabels,
    renameLabel,
    searchConversations,
    setTurnFeedback,
    setSourceIrrelevant,
    setTurnSaved,
    setTurnNote,
    restoreAnswerVersion,
    setTurnReviewed,
    allConversationsJson,
    historyPort: {
      storage,
      storageRef,
      setStorage,
      streamingConversationIdRef,
      // Without IndexedDB this browser holds only the shortened copy: never sent.
      ready: historyReady && chatStoreAvailable(),
      onTrashed,
    },
  };
}
