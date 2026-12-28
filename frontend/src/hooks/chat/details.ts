/** What a conversation holds, for telling whether two copies of it are the same and
 *  which of them changed what. */
import type { ChatTurn } from '../../components/ChatMessage';
import { type Conversation, isEmptyScope } from './model';
import { sanitizeScope } from './sanitize';

// The reader's own words on an answer, and what they said of its text, which goes with it.
export const OWN_MARKS = ['saved', 'note'] as const;
const TEXT_MARKS = ['reviewedAt', 'feedback', 'irrelevantSources'] as const;
export const TURN_MARKS = [...OWN_MARKS, ...TEXT_MARKS] as const;

/** An answer's first id: one written again has a new one (``mergeRegenerated``), and is
 *  still the same answer to two copies being merged. */
export function firstId(turn: ChatTurn): string {
  return turn.previousIds?.[0] ?? turn.id;
}

/** What a reader can change of a conversation without asking anything new, by name: a
 *  turn's mark as "id:mark", and its answer (written again, continued, or an earlier
 *  version made it again) as "id:answer". What isn't set is left out. */
export function details(conversation: Conversation): Map<string, unknown> {
  const found = new Map<string, unknown>([['title', conversation.title]]);
  if (conversation.pinned) found.set('pinned', true);
  if (conversation.labels?.length) found.set('labels', conversation.labels);
  const scope = sanitizeScope(conversation.scope); // its keys always in the same order
  if (scope && !isEmptyScope(scope)) found.set('scope', scope);
  for (const turn of conversation.turns) {
    for (const mark of TURN_MARKS) {
      if (turn[mark] !== undefined) found.set(`${firstId(turn)}:${mark}`, turn[mark]);
    }
    if (turn.role === 'assistant') {
      const versions = (turn.versions ?? []).map((version) => version.content);
      found.set(`${firstId(turn)}:answer`, [turn.id, turn.content, turn.timestamp, versions]);
    }
  }
  return found;
}

/** Whether two copies hold the same: what was asked, and every detail. The time of the last
 *  edit doesn't say: after one from a device whose clock is ahead, the next edits on two
 *  others are each a millisecond later, and one of them was taken for the other. */
export function sameChat(one: Conversation, other: Conversation): boolean {
  const all = (each: Conversation) =>
    JSON.stringify([each.turns.map((turn) => turn.id), [...details(each)].sort(([a], [b]) => (a < b ? -1 : 1))]);
  return all(one) === all(other);
}
