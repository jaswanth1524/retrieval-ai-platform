import { useCallback, useEffect, useRef, type Dispatch, type SetStateAction } from 'react';
import { getWorkspace } from '../../api/client';
import { EMPTY_SCOPE, conversationWorkspace, nextEdit } from '../chatPersistence';
import type { ChatStorageV2, ConversationScope } from '../chatPersistence';

export interface ConversationScopes {
  /** The open conversation's scope, replaced or updated. */
  setScope: (next: ConversationScope | ((prev: ConversationScope) => ConversationScope)) => void;
  /** Drop documents and tags the corpus no longer has from every conversation's scope
   *  (in the workspace in use); held until the stored history has loaded. */
  pruneScopes: (indexedFilenames: string[], indexedTags?: string[]) => void;
  /** Drop these deleted documents from the scopes of ``workspace``'s conversations. */
  removeFromScopes: (filenames: string[], workspace?: string) => void;
}

/** The conversations' search scopes kept in step with the corpus (useChat's part). */
export function useConversationScopes(
  setStorage: Dispatch<SetStateAction<ChatStorageV2>>,
  historyLoaded: boolean,
): ConversationScopes {
  const setScope = useCallback(
    (next: ConversationScope | ((prev: ConversationScope) => ConversationScope)) => {
      setStorage((prev) => ({
        ...prev,
        conversations: prev.conversations.map((conversation) =>
          conversation.id === prev.activeConversationId
            ? {
                ...conversation,
                scope: typeof next === 'function' ? next(conversation.scope ?? EMPTY_SCOPE) : next,
                editedAt: nextEdit(conversation),
              }
            : conversation,
        ),
      }));
    },
    [setStorage],
  );

  const keepInScopes = useCallback((
    keep: (filename: string) => boolean,
    keepTag: (tag: string) => boolean = () => true,
    current = getWorkspace(),
  ) => {
    // Only the conversations of the workspace the change was seen in: another
    // workspace's documents are simply not in its listing.
    setStorage((prev) => {
      let changed = false;
      const conversations = prev.conversations.map((conversation) => {
        const bound = conversationWorkspace(conversation);
        // One with no questions yet belongs to the workspace in use, so a delete that
        // ends after a switch away from its workspace leaves it alone.
        if (bound === null ? current !== getWorkspace() : bound !== current) return conversation;
        const filenames = conversation.scope?.filenames ?? [];
        const tags = conversation.scope?.tags ?? [];
        const kept = filenames.filter(keep);
        const keptTags = tags.filter(keepTag);
        if (kept.length === filenames.length && keptTags.length === tags.length) return conversation;
        changed = true;
        // The page range and upload date stay; a page range only while its one
        // document does.
        const { pageMin, pageMax, uploadedAfter, uploadedBefore, workspaces } =
          conversation.scope ?? EMPTY_SCOPE;
        const pagesStay = kept.length === filenames.length;
        return {
          ...conversation,
          scope: {
            tags: keptTags,
            filenames: kept,
            ...(pagesStay && pageMin !== undefined ? { pageMin } : {}),
            ...(pagesStay && pageMax !== undefined ? { pageMax } : {}),
            ...(uploadedAfter !== undefined ? { uploadedAfter } : {}),
            ...(uploadedBefore !== undefined ? { uploadedBefore } : {}),
            // "Also search" isn't about these documents: it stays.
            ...(workspaces?.length ? { workspaces } : {}),
          },
          editedAt: nextEdit(conversation),
        };
      });
      return changed ? { ...prev, conversations } : prev;
    });
  }, [setStorage]);

  // A listing that lands before the stored history has loaded is held, not applied:
  // pruning then stamped edits on the compact localStorage copies, which then won the
  // merge with IndexedDB's full ones (older turns and passage text lost).
  const historyLoadedRef = useRef(historyLoaded);
  historyLoadedRef.current = historyLoaded;
  // With the workspace it was listed in: applied after a switch, it pruned the new
  // workspace's conversations by the old one's documents.
  const heldPruneRef = useRef<[string[], string[] | undefined, string] | null>(null);

  const pruneScopes = useCallback(
    (indexedFilenames: string[], indexedTags?: string[], workspace = getWorkspace()) => {
      if (!historyLoadedRef.current) {
        heldPruneRef.current = [indexedFilenames, indexedTags, workspace];
        return;
      }
      const indexed = new Set(indexedFilenames);
      // A tag no document carries filtered every question down to nothing, while the
      // header still named it and the popover (which lists tags in use) couldn't untick
      // it. Matched like the server matches question tags: ignoring case.
      const tags = indexedTags && new Set(indexedTags.map((tag) => tag.toLowerCase()));
      keepInScopes(
        (name) => indexed.has(name),
        tags ? (tag) => tags.has(tag.toLowerCase()) : undefined,
        workspace,
      );
    },
    [keepInScopes],
  );

  useEffect(() => {
    if (!historyLoaded || heldPruneRef.current === null) return;
    const [indexedFilenames, indexedTags, workspace] = heldPruneRef.current;
    heldPruneRef.current = null;
    pruneScopes(indexedFilenames, indexedTags, workspace);
  }, [historyLoaded, pruneScopes]);

  const removeFromScopes = useCallback(
    (filenames: string[], workspace?: string) => {
      const removed = new Set(filenames);
      keepInScopes((name) => !removed.has(name), undefined, workspace);
    },
    [keepInScopes],
  );

  return { setScope, pruneScopes, removeFromScopes };
}
