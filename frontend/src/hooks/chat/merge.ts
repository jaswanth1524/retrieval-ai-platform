/** Two copies of the same history (another tab, IndexedDB vs localStorage) merged. */
import {
  type ChatStorageV2,
  type Conversation,
  type DeletedConversation,
  TOMBSTONE_MAX_AGE_MS,
  capConversations,
  lastEdit,
} from './model';
import { filledFrom, keepOlderTurns } from './copies';
import { sameChat } from './details';
import { emptyStorage } from './persist';
import { type TabRun, changedElsewhere, joinTabs, mustJoin } from './tabMerge';

/** Both tabs' deletes, newest per id, without the ones old enough to forget. */
function mergeTombstones(
  mine: DeletedConversation[] | undefined,
  theirs: DeletedConversation[] | undefined,
  now: number,
): DeletedConversation[] {
  const byId = new Map<string, DeletedConversation>();
  for (const entry of [...(mine ?? []), ...(theirs ?? [])]) {
    if (now - entry.at > TOMBSTONE_MAX_AGE_MS) continue;
    const held = byId.get(entry.id);
    if (!held || entry.at > held.at) byId.set(entry.id, entry);
  }
  return [...byId.values()];
}
/** Fold another tab's saved conversations into this tab's, newest copy of each winning.
 *
 * Every tab used to rewrite the whole blob from its own memory, so asking in tab B
 * erased what tab A had just saved. "Newest" is the last edit of any kind (renames
 * included). A conversation deleted in either tab stays deleted unless it was changed
 * after the delete — losing a delete beats losing a conversation still in use.
 *
 * ``streamingId`` names the conversation an answer is streaming into in this tab. The
 * other tab's copy of it lacks the question and the partial answer, so it is never
 * dropped or replaced here: a rename or scope change from the other tab is taken, its
 * turns are not. A delete recorded meanwhile is kept in ``deleted`` and applied when the
 * stream ends (``chatPersistence.settleRun``), and so are the turns asked there meanwhile.
 *
 * ``runs`` are the questions asked in this tab: a copy from another tab that finished its
 * own answer at the same moment lacks them, and is joined with this one's rather than
 * taken in its place. */
export function mergeConversations(
  local: ChatStorageV2,
  incoming: Conversation[],
  // IndexedDB's copy of a conversation is the complete one (localStorage's drops old
  // passage text), so on equal timestamps it wins.
  preferIncomingOnTie = false,
  incomingDeleted?: DeletedConversation[],
  now = Date.now(),
  streamingId: string | null = null,
  runs?: ReadonlyMap<string, TabRun>,
): ChatStorageV2 {
  const deleted = mergeTombstones(local.deleted, incomingDeleted, now);
  const deletedAt = new Map(deleted.map(({ id, at }) => [id, at]));
  const isDeleted = (conversation: Conversation) =>
    conversation.id !== streamingId &&
    (deletedAt.get(conversation.id) ?? -Infinity) >= lastEdit(conversation);
  const byId = new Map(local.conversations.map((conversation) => [conversation.id, conversation]));
  let changed = false;
  for (const conversation of local.conversations) {
    if (isDeleted(conversation)) {
      byId.delete(conversation.id);
      changed = true;
    }
  }
  for (const conversation of incoming) {
    if (isDeleted(conversation)) continue;
    const mine = byId.get(conversation.id);
    const run = runs?.get(conversation.id);
    if (mine && run && conversation.id !== streamingId && mustJoin(mine, conversation, run)) {
      const joined = joinTabs(mine, conversation, run);
      if (joined !== mine) {
        byId.set(conversation.id, joined);
        changed = true;
      }
      continue;
    }
    if (
      !mine ||
      lastEdit(conversation) > lastEdit(mine) ||
      (preferIncomingOnTie && lastEdit(conversation) === lastEdit(mine))
    ) {
      if (mine && conversation.id === streamingId) {
        // The title, star, labels and scope as that tab changed them, not one it had from
        // before a change made here.
        const theirs = changedElsewhere(mine, conversation, run?.start);
        if (theirs === null) continue;
        const { labels: _labels, ...withoutLabels } = mine;
        byId.set(conversation.id, {
          ...withoutLabels,
          title: theirs.title,
          scope: theirs.scope,
          pinned: theirs.pinned,
          ...(theirs.labels?.length ? { labels: theirs.labels } : {}),
          editedAt: Math.max(lastEdit(mine), conversation.editedAt ?? 0),
        });
        changed = true;
        continue;
      }
      byId.set(
        conversation.id,
        mine ? filledFrom(conversation, mine) : conversation,
      );
      changed = true;
    } else if (conversation.id !== streamingId) {
      // The newer copy wins (a rename just before the tab closed), but it may be the
      // compact one: the turns and passage text it dropped are in the other.
      let filled = filledFrom(mine, conversation);
      // The same edit, sent to the server by the other tab: not to be sent again. Not one
      // made in both at once, which can have the same time: this tab's is still to be sent.
      if (
        conversation.server &&
        lastEdit(conversation) === lastEdit(mine) &&
        (mine.server?.in !== conversation.server.in ||
          mine.server.revision < conversation.server.revision) &&
        sameChat(filled, keepOlderTurns(conversation, mine))
      ) {
        filled = { ...filled, server: conversation.server };
      }
      if (filled !== mine) {
        byId.set(conversation.id, filled);
        changed = true;
      }
    }
  }
  const tombstonesChanged =
    deleted.length !== (local.deleted?.length ?? 0) ||
    deleted.some(({ id, at }) => !local.deleted?.some((d) => d.id === id && d.at === at));
  if (!changed && !tombstonesChanged) return local;
  if (!changed) return { ...local, deleted };
  // Past the cap the streaming conversation stays, in place of the least recently used.
  const conversations = capConversations([...byId.values()], streamingId);
  if (conversations.length === 0) return { ...emptyStorage(), deleted };
  const activeConversationId = conversations.some((c) => c.id === local.activeConversationId)
    ? local.activeConversationId
    : conversations[0].id;
  return { ...local, activeConversationId, conversations, deleted };
}
