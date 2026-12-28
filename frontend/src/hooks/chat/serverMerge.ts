/** This browser's chats and the server's copy of them (CHAT_HISTORY_ENABLED), merged.
 *
 * Each conversation the server has carries a mark (``server``): the revision this copy
 * came from, and how it stood then. It is saved with the conversation, so whichever
 * tab, reload or merge a copy went through, a save names the revision that copy was
 * really made from, and the server can refuse to overwrite a change it hasn't seen. */
import type { ChatRecordResponse } from '../../api/types';
import type { ChatTurn } from '../../components/ChatMessage';
import { MAX_ANSWER_VERSIONS, asVersion } from '../../utils/answerVersions';
import { keepPassageText } from './merge';
import {
  type ChatStorageV2,
  type Conversation,
  type ServerMark,
  capConversations,
  isEmptyScope,
  lastEdit,
} from './model';
import { emptyStorage } from './persist';
import { sanitizeConversation, sanitizeScope } from './sanitize';

/** Whether ``conversation`` was synced as someone else than ``owner`` (null: where everyone
 *  shares one history). Two people with a key each in one browser: what one's key fetched
 *  isn't the other's to send. */
export function isAnothers(conversation: Conversation, owner: string | null): boolean {
  const of = conversation.server?.of;
  return of !== undefined && of !== owner;
}

/** The mark ``conversation`` has in the history ``history`` names, if it is that one's. */
export function markIn(conversation: Conversation, history: string): ServerMark | undefined {
  return conversation.server?.in === history ? conversation.server : undefined;
}

export function markOf(
  history: string,
  owner: string | null,
  revision: number,
  stored: Conversation,
): ServerMark {
  return {
    in: history,
    ...(owner ? { of: owner } : {}),
    revision,
    edit: lastEdit(stored),
    last: stored.turns.at(-1)?.id,
    was: Object.fromEntries([...details(stored)].map(([name, value]) => [name, fingerprint(value)])),
  };
}

// The reader's own words on an answer, and what they said of its text, which goes with it.
const OWN_MARKS = ['saved', 'note'] as const;
const TEXT_MARKS = ['reviewedAt', 'feedback', 'irrelevantSources'] as const;
const TURN_MARKS = [...OWN_MARKS, ...TEXT_MARKS] as const;

/** An answer's first id: one written again has a new one (``mergeRegenerated``), and is
 *  still the same answer to two copies being merged. */
function firstId(turn: ChatTurn): string {
  return turn.previousIds?.[0] ?? turn.id;
}

/** What a reader can change of a conversation without asking anything new, by name: a
 *  turn's mark as "id:mark", and its answer (written again, continued, or an earlier
 *  version made it again) as "id:answer". What isn't set is left out. */
function details(conversation: Conversation): Map<string, unknown> {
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

function fingerprint(value: unknown): number {
  let hash = 0;
  for (const character of JSON.stringify(value)) {
    hash = (Math.imul(hash, 31) + (character.codePointAt(0) ?? 0)) | 0;
  }
  return hash;
}

/** ``turn`` with ``from``'s own value of each of ``marks``, or without it. */
function withMarks(
  turn: ChatTurn,
  from: ChatTurn,
  marks: readonly (typeof TURN_MARKS)[number][],
): ChatTurn {
  const marked = { ...turn };
  for (const mark of marks) {
    if (from[mark] === undefined) delete marked[mark];
    else Object.assign(marked, { [mark]: from[mark] });
  }
  return marked;
}

/** ``answer`` with ``lost``, another device's, and its versions among its own. */
function withVersions(answer: ChatTurn, lost: ChatTurn): ChatTurn {
  const versions = [...(answer.versions ?? [])];
  const known = new Set([answer, ...versions].map((each) => each.content));
  for (const version of [...(lost.versions ?? []), asVersion(lost)]) {
    if (known.has(version.content)) continue;
    known.add(version.content);
    versions.push(version);
  }
  if (versions.length === (answer.versions?.length ?? 0)) return answer;
  return { ...answer, versions: versions.slice(-MAX_ANSWER_VERSIONS) };
}

/** ``newer`` with the details changed only in ``older`` since ``was``. Taken whole, the
 *  newer copy undid a chat's new name, a star or a rewritten answer when another device
 *  had asked something. Of two rewritten answers the newer stays, the other as a version. */
function withOlderDetails(
  newer: Conversation,
  older: Conversation,
  was: Record<string, number> | undefined,
): Conversation {
  if (!was) return newer;
  const [now, then] = [details(newer), details(older)];
  const changed = (from: Map<string, unknown>, name: string) =>
    (from.has(name) ? fingerprint(from.get(name)) : undefined) !== was[name];
  const takes = (name: string) => changed(then, name) && !changed(now, name);
  let taken = false;
  const merged: Conversation = { ...newer };
  for (const name of ['title', 'pinned', 'labels', 'scope'] as const) {
    if (!takes(name)) continue;
    taken = true;
    if (then.has(name)) Object.assign(merged, { [name]: older[name] });
    else delete (merged as Partial<Conversation>)[name];
  }
  const olderAt = new Map(older.turns.map((turn, index) => [firstId(turn), index]));
  const turns = [...newer.turns];
  newer.turns.forEach((turn, index) => {
    const at = olderAt.get(firstId(turn));
    if (at === undefined) return;
    const other = older.turns[at];
    const marks = (among: readonly (typeof TURN_MARKS)[number][]) =>
      among.filter((mark) => takes(`${firstId(turn)}:${mark}`));
    const name = `${firstId(turn)}:answer`;
    let result = turn;
    if (takes(name)) {
      const kept = OWN_MARKS.filter((mark) => !marks(OWN_MARKS).includes(mark));
      result = withMarks(other, turn, kept);
      // Its question was asked again with it.
      if (other.id !== turn.id && turns[index - 1]?.role === 'user' && older.turns[at - 1]?.role === 'user') {
        turns[index - 1] = older.turns[at - 1];
      }
    } else {
      const both = changed(then, name) && changed(now, name) && name in was;
      const mine = other.id === turn.id ? TURN_MARKS : OWN_MARKS;
      if (marks(mine).length > 0) result = withMarks(turn, other, marks(mine));
      if (both) result = withVersions(result, other);
    }
    if (result !== turn) {
      turns[index] = result;
      taken = true;
    }
  });
  return taken ? { ...merged, turns } : newer;
}

/** Two copies of a conversation, each changed since ``base`` (the last turn both had):
 *  the newer one, with the questions asked and the details changed only in the other. Taking
 *  the newer one alone lost what was asked on the other device.
 *
 *  The server's (``theirs``) come before this browser's. A third device looks for new
 *  turns after the last one it knew of: ours put ahead of theirs were never found there,
 *  and its next edit dropped them everywhere. */
export function joinCopies(
  mine: Conversation,
  theirs: Conversation,
  base: Pick<ServerMark, 'last' | 'was'> | undefined,
): Conversation {
  const [newer, older] = lastEdit(mine) > lastEdit(theirs) ? [mine, theirs] : [theirs, mine];
  const has = new Set(newer.turns.flatMap((turn) => [turn.id, firstId(turn)]));
  const last = base?.last;
  const shared = older.turns.findIndex(
    (turn) => last !== undefined && (turn.id === last || turn.previousIds?.includes(last)),
  );
  const missing = older.turns.slice(shared + 1).filter((turn, index, after) => {
    // A question goes with its answer, which may be one the newer copy has, rewritten.
    const answer = turn.role === 'user' && after[index + 1]?.role === 'assistant' ? after[index + 1] : turn;
    return !has.has(turn.id) && !has.has(answer.id) && !has.has(firstId(answer));
  });
  // From a question on: an answer alone is another version of one the newer copy has.
  const first = missing.findIndex((turn) => turn.role === 'user');
  const extra = first < 0 ? [] : missing.slice(first);
  const filled = keepPassageText(newer, older);
  const kept = withOlderDetails(filled, older, base?.was);
  // An edit of its own whenever it is neither copy, or it would never be sent.
  if (extra.length === 0) return kept === filled ? kept : { ...kept, editedAt: lastEdit(newer) + 1 };
  let at = kept.turns.length;
  if (newer === mine) {
    const known = new Set(theirs.turns.map(firstId));
    at = kept.turns.findLastIndex((turn) => known.has(firstId(turn))) + 1;
    // Not between a question and an answer written again here.
    while (at > 0 && at < kept.turns.length && kept.turns[at].role !== 'user') at += 1;
  }
  const turns = [...kept.turns.slice(0, at), ...extra, ...kept.turns.slice(at)];
  return { ...kept, turns, editedAt: lastEdit(newer) + 1 };
}

/** What the server's changes do to this browser's chats. ``dropped``: the ones deleted
 *  on another device. The conversation being answered (``streamingId``) is left alone:
 *  its save is refused later, and merged then. */
export function withServerChanges(
  storage: ChatStorageV2,
  records: readonly ChatRecordResponse[],
  history: string,
  owner: string | null,
  streamingId: string | null,
): { storage: ChatStorageV2; dropped: Conversation[] } {
  const byId = new Map(storage.conversations.map((conversation) => [conversation.id, conversation]));
  const deletedAt = new Map((storage.deleted ?? []).map((entry) => [entry.id, entry]));
  const dropped: Conversation[] = [];
  let changed = false;
  for (const record of records) {
    if (record.id === streamingId) continue;
    const mine = byId.get(record.id);
    const mark = mine && markIn(mine, history);
    if (mark && mark.revision >= record.revision) continue;
    if (record.deleted_at != null) {
      if (!mine) continue;
      changed = true;
      if (lastEdit(mine) <= record.deleted_at) {
        byId.delete(record.id);
        deletedAt.set(record.id, { id: record.id, at: record.deleted_at });
        dropped.push(mine);
      } else {
        // Changed here after the delete: it stays, and goes back over the delete.
        byId.set(record.id, {
          ...mine,
          server: { ...markOf(history, owner, record.revision, mine), edit: record.deleted_at },
        });
      }
      continue;
    }
    const theirs = sanitizeConversation(record.conversation);
    if (theirs === null) continue;
    // Deleted here since: the delete is on its way to the server.
    if ((deletedAt.get(record.id)?.at ?? -Infinity) >= lastEdit(theirs)) continue;
    if (!mine && theirs.turns.length === 0) continue;
    const server = markOf(history, owner, record.revision, theirs);
    const merged = !mine
      ? theirs
      : mark && lastEdit(mine) <= mark.edit
        ? keepPassageText(theirs, mine)
        : lastEdit(mine) === lastEdit(theirs)
          ? mine
          : joinCopies(mine, theirs, mark);
    byId.set(record.id, { ...merged, server });
    changed = true;
  }
  if (!changed) return { storage, dropped };
  const deleted = [...deletedAt.values()];
  const conversations = capConversations([...byId.values()], streamingId);
  if (conversations.length === 0) return { storage: { ...emptyStorage(), deleted }, dropped };
  const active = conversations.some((c) => c.id === storage.activeConversationId)
    ? storage.activeConversationId
    : conversations[0].id;
  return { storage: { ...storage, activeConversationId: active, conversations, deleted }, dropped };
}

/** ``storage`` with ``change`` made to one conversation (no edit: nothing the reader did). */
export function withMark(
  storage: ChatStorageV2,
  id: string,
  server: ServerMark | undefined,
): ChatStorageV2 {
  return {
    ...storage,
    conversations: storage.conversations.map((conversation) => {
      if (conversation.id !== id) return conversation;
      const { server: _old, ...rest } = conversation;
      return server ? { ...rest, server } : rest;
    }),
  };
}
