import { startTransition, useCallback, useMemo, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import type { CitationResponse } from '../api/types';
import { addManyToTrash, addToTrash, removeFromTrash } from '../utils/trash';
import type { Conversation } from './chatPersistence';
import type { ConversationSummary } from './chat/model';
import type { UseChatResult } from './useChat';
import type { ToastInput } from './useToasts';

interface ConversationLifecycleDeps {
  conversations: ConversationSummary[];
  clearTurns: UseChatResult['clear'];
  createConversation: UseChatResult['newConversation'];
  selectConversation: UseChatResult['switchConversation'];
  removeConversation: UseChatResult['deleteConversation'];
  restoreConversation: UseChatResult['restoreConversation'];
  setPinnedTraceId: (traceId: string | null) => void;
  setHoveredCitation: (citation: CitationResponse | null) => void;
  setPanelDrawerOpen: Dispatch<SetStateAction<boolean>>;
  pushToast: (toast: ToastInput) => string;
}

/** Clearing, opening, deleting (with Undo and Recently deleted) and restoring a
 *  conversation, as App wires them: each also releases the inspector's pinned trace and
 *  the hovered citation, which belong to the conversation being left. Moved out of
 *  App.tsx (pass 27) unchanged. */
export function useConversationLifecycle({
  conversations,
  clearTurns,
  createConversation,
  selectConversation,
  removeConversation,
  restoreConversation,
  setPinnedTraceId,
  setHoveredCitation,
  setPanelDrawerOpen,
  pushToast,
}: ConversationLifecycleDeps) {
  // A pinned trace belongs to one conversation's turns, so anything that replaces the
  // turns array has to release it. Otherwise inspectedTurn's lookup finds nothing, the
  // Retrieval/Trace tabs fall back to the stale pinnedTraceId and keep rendering the
  // previous conversation's trace, while the Sources tab (which reads the live turn)
  // correctly goes empty — one inspector showing two different questions. The hovered
  // citation goes too: its button unmounts without a mouseleave/blur (a switch from the
  // keyboard or palette), which left its preview on screen over the next conversation.
  // Stable (useChat's actions are), so the memoized conversation list skips re-rendering
  // on every streamed token.
  const clear = useCallback(() => {
    setPinnedTraceId(null);
    setHoveredCitation(null);
    clearTurns();
  }, [clearTurns, setPinnedTraceId, setHoveredCitation]);
  const newConversation = useCallback(() => {
    setPinnedTraceId(null);
    setHoveredCitation(null);
    createConversation();
  }, [createConversation, setPinnedTraceId, setHoveredCitation]);
  const switchConversation = useCallback(
    (id: string) => {
      setPinnedTraceId(null);
      setHoveredCitation(null);
      // A transition: a long conversation mounts up to 100 rendered answers, and the
      // list's highlight and the drawer closing shouldn't wait for all of them.
      startTransition(() => selectConversation(id));
    },
    [selectConversation, setPinnedTraceId, setHoveredCitation],
  );
  const [trashVersion, setTrashVersion] = useState(0);
  const restoreFromTrash = useCallback(
    (conversation: Conversation) => {
      setPinnedTraceId(null);
      setHoveredCitation(null);
      restoreConversation(conversation, true);
      // As opening it from the list does: on a phone the drawer would stay over it.
      setPanelDrawerOpen(false);
      pushToast({ tone: 'good', title: 'Conversation restored', body: conversation.title });
    },
    [restoreConversation, setPinnedTraceId, setHoveredCitation, setPanelDrawerOpen, pushToast],
  );
  const liveConversationIds = useMemo(
    () => new Set(conversations.map((conversation) => conversation.id)),
    [conversations],
  );
  const deleteConversation = useCallback(
    (id: string) => {
      setPinnedTraceId(null);
      setHoveredCitation(null);
      const removed = removeConversation(id);
      // A delete is easy to make by mistake and used to be final: offered back for a
      // while, as long as the toast shows, and after that from Recently deleted.
      if (removed && removed.turns.length > 0) {
        addToTrash(removed);
        setTrashVersion((version) => version + 1);
        pushToast({
          id: `deleted-${removed.id}`,
          tone: 'info',
          title: `Deleted “${removed.title}”`,
          action: {
            label: 'Undo',
            run: () => {
              // Back to it as any switch is: the inspector no longer pinned elsewhere.
              setPinnedTraceId(null);
              setHoveredCitation(null);
              removeFromTrash(removed.id);
              setTrashVersion((version) => version + 1);
              restoreConversation(removed);
            },
          },
        });
      }
    },
    [removeConversation, restoreConversation, pushToast, setPinnedTraceId, setHoveredCitation],
  );
  // Several deleted at once (the list's Select): into Recently deleted, as any delete,
  // with one Undo for them all instead of a toast each.
  const deleteConversations = useCallback(
    (ids: string[]) => {
      setPinnedTraceId(null);
      setHoveredCitation(null);
      const removed = ids
        .map((id) => removeConversation(id))
        .filter((conversation): conversation is Conversation => !!conversation && conversation.turns.length > 0);
      if (removed.length === 0) return;
      // One write, as far as Recently deleted has room: one write per conversation
      // pushed out the oldest entries (earlier deletes too) past its 20.
      const kept = addManyToTrash(removed);
      setTrashVersion((version) => version + 1);
      pushToast({
        id: `deleted-many-${removed[0].id}`,
        tone: 'info',
        title: `Deleted ${removed.length} conversation${removed.length === 1 ? '' : 's'}`,
        ...(kept < removed.length
          ? {
              body:
                kept === 0
                  ? 'Recently deleted is full: Undo now is the only way back.'
                  : `${kept} can be restored from Recently deleted; Undo now brings back all ${removed.length}.`,
            }
          : {}),
        action: {
          label: 'Undo',
          run: () => {
            setPinnedTraceId(null);
            setHoveredCitation(null);
            for (const conversation of removed) {
              removeFromTrash(conversation.id);
              restoreConversation(conversation);
            }
            setTrashVersion((version) => version + 1);
          },
        },
      });
    },
    [removeConversation, restoreConversation, pushToast, setPinnedTraceId, setHoveredCitation],
  );
  // A conversation search hit names the turn it matched: the thread scrolls to it.
  const [focusTurn, setFocusTurn] = useState<{ turnId: string } | null>(null);
  const switchConversationFromList = useCallback(
    (id: string, turnId?: string) => {
      switchConversation(id);
      setFocusTurn(turnId ? { turnId } : null);
      setPanelDrawerOpen(false);
    },
    [switchConversation, setPanelDrawerOpen],
  );

  return {
    clear,
    newConversation,
    switchConversation,
    trashVersion,
    restoreFromTrash,
    liveConversationIds,
    deleteConversation,
    deleteConversations,
    focusTurn,
    switchConversationFromList,
  };
}
