import { useCallback, useEffect, useState } from 'react';
import { spansWorkspaces } from '../utils/savedCheck';
import { api, apiErrorMessage } from '../api/client';
import type { SharedTurn } from '../api/types';
import type { ChatTurn } from '../components/ChatMessage';
import { copyText } from '../utils/clipboard';
import { parseShareLink, sharedTurns, shareLinkUrl } from '../utils/shares';
import { useStableHandler } from './useStableHandler';
import type { UseToastsResult } from './useToasts';
import { sliceWhole } from '../utils/text';

interface SharesOptions {
  /** SHARES_ENABLED: off, nothing is offered (a #s= link still says why it can't open). */
  enabled: boolean;
  turns: ChatTurn[];
  conversationTitle: string;
  pushToast: UseToastsResult['push'];
  /** Takes a refused key (401) to the key banner; false for any other error. */
  onAuthFailure: (err: unknown) => boolean;
}

/** Shared answers: sharing one (or the conversation) by link, and opening a share link
 *  (``#s=<id>``) on load and on every hash change. */
export function useShares({ enabled, turns, conversationTitle, pushToast, onAuthFailure }: SharesOptions) {
  const [openShareId, setOpenShareId] = useState<string | null>(null);
  useEffect(() => {
    const open = () => {
      const id = parseShareLink(window.location.hash);
      if (!id) return;
      // Taken off the address once read, as conversation links are.
      window.history.replaceState(null, '', window.location.pathname + window.location.search);
      setOpenShareId(id);
    };
    open();
    window.addEventListener('hashchange', open);
    return () => window.removeEventListener('hashchange', open);
  }, []);

  const publish = useCallback(
    async (shared: SharedTurn[], title: string) => {
      if (shared.length === 0) {
        pushToast({ tone: 'warn', title: 'Nothing to share yet', body: 'Ask a question first.' });
        return;
      }
      // A share is read in one workspace: answers drawn from several can't be shared.
      if (shared.some((turn) => spansWorkspaces(turn.sources))) {
        pushToast({
          tone: 'warn',
          title: 'Can’t share this conversation',
          body: 'It has answers drawn from several workspaces; a shared link opens in one.',
        });
        return;
      }
      try {
        // The server reads each cited passage's text from the index itself.
        const share = await api.createShare({
          title: sliceWhole(title, 200) || 'Shared answer',
          turns: shared,
        });
        const link = shareLinkUrl(share.id, window.location);
        const copied = await copyText(link);
        pushToast({
          tone: 'good',
          title: copied ? 'Share link copied' : 'Shared',
          body: copied
            ? 'Anyone whose key may use this workspace can open it.'
            : `Copy this link: ${link}`,
        });
      } catch (err) {
        if (onAuthFailure(err)) return;
        pushToast({ tone: 'warn', title: 'Could not share', body: apiErrorMessage(err, 'Try again.') });
      }
    },
    [pushToast, onAuthFailure],
  );

  // Stable: ``turns`` changes with every streamed delta, and a new handler re-rendered
  // every memoized message in the thread.
  const shareAnswer = useStableHandler((turnId: string) => {
    const shared = sharedTurns(turns, turnId);
    void publish(shared, shared[0]?.question || conversationTitle);
  });

  const shareConversation = useStableHandler(() => {
    void publish(sharedTurns(turns), conversationTitle);
  });

  return {
    openShareId,
    closeShare: useCallback(() => setOpenShareId(null), []),
    shareAnswer: enabled ? shareAnswer : undefined,
    shareConversation: enabled ? shareConversation : undefined,
  };
}
