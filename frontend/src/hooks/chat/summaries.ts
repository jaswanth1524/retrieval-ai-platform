/** What the conversation list shows of each conversation. */
import { useMemo, useRef } from 'react';
import { turnCounts } from './answers';
import { type Conversation, type ConversationSummary, byRecentUse } from './model';

/** ``conversations`` as the list shows them, most recently used first. */
export function useConversationSummaries(conversations: Conversation[]): ConversationSummary[] {
  // Keeps the previous array when nothing the list shows changed: `conversations` is a
  // new array on every streamed frame, and a new summaries array re-rendered the list.
  const summariesRef = useRef<ConversationSummary[]>([]);
  return useMemo(() => {
    const next = [...conversations].sort(byRecentUse).map((conversation) => ({
      id: conversation.id,
      title: conversation.title,
      updatedAt: conversation.updatedAt,
      ...(conversation.pinned ? { pinned: true } : {}),
      ...(conversation.labels?.length ? { labels: conversation.labels } : {}),
      ...(conversation.workspace && conversation.turns.length > 0
        ? { workspace: conversation.workspace }
        : {}),
      ...turnCounts(conversation.turns),
    }));
    const prev = summariesRef.current;
    const same =
      prev.length === next.length &&
      prev.every(
        (summary, index) =>
          summary.id === next[index].id &&
          summary.title === next[index].title &&
          summary.updatedAt === next[index].updatedAt &&
          summary.turnCount === next[index].turnCount &&
          summary.pinned === next[index].pinned &&
          summary.labels === next[index].labels &&
          summary.workspace === next[index].workspace &&
          summary.savedCount === next[index].savedCount &&
          summary.firstSavedTurnId === next[index].firstSavedTurnId,
      );
    if (same) return prev;
    summariesRef.current = next;
    return next;
  }, [conversations]);
}
