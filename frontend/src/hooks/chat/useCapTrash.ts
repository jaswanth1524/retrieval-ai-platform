import { useCallback, useEffect, useRef, useState } from 'react';
import { addManyToTrash, addToTrash } from '../../utils/trash';
import type { ChatStorageV2, Conversation } from '../chatPersistence';

/** Puts the conversations the history cap let go into Recently deleted; the version is
 *  bumped whenever something was put there (``onTrashed``: by the caller). */
export function useCapTrash(
  storage: ChatStorageV2,
  historyLoaded: boolean,
): { trashedVersion: number; onTrashed: () => void } {
  const { conversations } = storage;
  // Conversations the history cap (MAX_CONVERSATIONS) let go go to Recently deleted, as
  // a delete does: dropped silently, a month-old conversation was simply gone. One that
  // left with a tombstone was deleted (here, in another tab, or to make room for an
  // import the user confirmed) and is the deleter's to trash. Watched only once the
  // full history has loaded: the first-paint copy is a subset of it.
  const [trashedVersion, setTrashedVersion] = useState(0);
  const onTrashed = useCallback(() => setTrashedVersion((version) => version + 1), []);
  const watchedConversationsRef = useRef<Conversation[] | null>(null);
  useEffect(() => {
    if (!historyLoaded) {
      watchedConversationsRef.current = null;
      return;
    }
    const previous = watchedConversationsRef.current;
    watchedConversationsRef.current = conversations;
    if (previous === null || previous === conversations) return;
    const live = new Set(conversations.map((conversation) => conversation.id));
    const tombstoned = new Set((storage.deleted ?? []).map((entry) => entry.id));
    const dropped = previous.filter(
      (conversation) =>
        !live.has(conversation.id) && !tombstoned.has(conversation.id) && conversation.turns.length > 0,
    );
    if (dropped.length === 0) return;
    // Several at once (another device's chats came in) never push out earlier deletes.
    if (dropped.length === 1) addToTrash(dropped[0]);
    else addManyToTrash(dropped);
    setTrashedVersion((version) => version + 1);
  }, [conversations, historyLoaded, storage.deleted]);
  return { trashedVersion, onTrashed };
}
