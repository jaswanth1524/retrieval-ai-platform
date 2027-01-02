/** A conversation two tabs asked in at once, joined.
 *
 * The newer copy used to win whole: a question asked in one tab while another was
 * answering took the other's question and answer with it, in both tabs and in storage.
 * A tab now remembers what it asked (``TabRun``): it holds the other tabs' copies while
 * its own answer streams, joins them when that ends, and joins a copy that arrives later
 * without its question, too. */
import { sanitizeScope } from './sanitize';
import { filledFrom } from './copies';
import { firstId } from './details';
import { type Conversation, deriveTitle, lastEdit } from './model';
import { joinCopies, markOf } from './serverMerge';

/** What this tab asked in one conversation. */
export interface TabRun {
  /** The conversation as the last question here (or Regenerate, or Continue) found it. */
  start: Conversation;
  /** Every question and answer written here since the page loaded, by turn id. */
  wrote: Set<string>;
  /** Other tabs' copies heard of while the answer streams. */
  held: Conversation[];
  /** When the last answer ended; null while it streams. */
  endedAt: number | null;
}

/** The ids ``conversation``'s turns go by, those of the answers they replaced included. */
function idsOf(conversation: Conversation): Set<string> {
  return new Set(
    conversation.turns.flatMap((turn) => [turn.id, firstId(turn), ...(turn.previousIds ?? [])]),
  );
}

/** Whether ``theirs`` was cleared since ``mine`` was last; an older version's tab says it
 *  only by holding nothing. */
function clearedSince(mine: Conversation, theirs: Conversation, run: TabRun): boolean {
  return (
    (theirs.clearedAt ?? 0) > (mine.clearedAt ?? 0) ||
    (theirs.turns.length === 0 && run.start.turns.length > 0 && lastEdit(theirs) > lastEdit(run.start))
  );
}

/** ``theirs`` without what this tab cleared since that copy was made. */
function afterClear(theirs: Conversation, mine: Conversation): Conversation {
  const cleared = mine.clearedAt ?? 0;
  if (cleared <= (theirs.clearedAt ?? 0)) return theirs;
  const known = idsOf(mine);
  return {
    ...theirs,
    clearedAt: cleared,
    turns: theirs.turns.filter((turn) => turn.timestamp > cleared || known.has(turn.id)),
  };
}

/** ``conversation`` without the questions it has no answer to that ``other`` asked again,
 *  whether by Regenerate or by asking the same once more: that takes the first one's
 *  place (``useChat``'s ``runAsk``). */
function withoutAskedAgain(conversation: Conversation, other: Conversation): Conversation {
  const replaced = new Set(other.turns.flatMap((turn) => turn.previousIds ?? []));
  const known = idsOf(conversation);
  const theirs = idsOf(other);
  const again = new Set(
    other.turns
      .filter((turn, index) => turn.role === 'user' && !known.has(turn.id) && other.turns[index + 1])
      .map((turn) => turn.content),
  );
  const { turns } = conversation;
  const kept = turns.filter((turn, index) => {
    const next = turns[index + 1];
    if (turn.role !== 'user' || (next && next.role !== 'user')) return true;
    return !replaced.has(turn.id) && (next || theirs.has(turn.id) || !again.has(turn.content));
  });
  return kept.length === turns.length ? conversation : { ...conversation, turns: kept };
}

/** ``conversation`` without the answers another in it was written in place of: the two
 *  copies had them at different places. */
function withoutReplaced(conversation: Conversation): Conversation {
  const replaced = new Set(
    conversation.turns.flatMap((turn) => (turn.previousIds ?? []).filter((id) => id !== turn.id)),
  );
  const turns = conversation.turns.filter((turn) => !replaced.has(turn.id));
  return turns.length === conversation.turns.length ? conversation : { ...conversation, turns };
}

/** ``mine`` with the turns ``theirs`` has before the first one both have, in their place:
 *  asked in the short copy of a long conversation, whose earlier turns arrived later. */
function withTurnsBefore(mine: Conversation, theirs: Conversation): Conversation {
  const here = idsOf(mine);
  const shared = theirs.turns.findIndex((turn) => here.has(turn.id));
  if (shared < 1) return mine;
  return { ...mine, turns: [...theirs.turns.slice(0, shared), ...mine.turns] };
}

/** The turns asked here since ``start``: what is left of a conversation another tab
 *  cleared or deleted meanwhile. The answers an answer replaced went with the rest. */
export function askedSince(start: Conversation, mine: Conversation): Conversation['turns'] {
  const before = new Set(start.turns.map((turn) => turn.id));
  return mine.turns
    .filter((turn) => !before.has(turn.id))
    .map(({ versions: _versions, previousIds: _previousIds, ...turn }) => turn);
}

/** Whether ``theirs``, another tab's copy, is to be joined with ``mine`` rather than the
 *  newer of the two taken: it lacks something asked here, or has something this one lacks. */
export function mustJoin(mine: Conversation, theirs: Conversation, run: TabRun): boolean {
  if (clearedSince(mine, theirs, run)) {
    // After the answer ended here: that went with the rest.
    return run.endedAt !== null && (theirs.clearedAt ?? lastEdit(theirs)) < run.endedAt;
  }
  const copy = afterClear(theirs, mine);
  const known = idsOf(filledFrom(copy, mine));
  if (mine.turns.some((turn) => run.wrote.has(turn.id) && !known.has(turn.id))) return true;
  if (lastEdit(copy) > lastEdit(mine)) return false; // it has everything, and wins
  const here = idsOf(mine);
  return copy.turns.some((turn) => !here.has(turn.id) && !here.has(firstId(turn)));
}

/** ``mine`` with what another tab's copy has that it lacks: the questions asked there and
 *  the details (title, star, labels, notes) changed there since ``run.start``.
 *
 *  Cleared there, it stays cleared: what was in it when this tab asked goes, and what was
 *  asked here since stays. */
export function joinTabs(mine: Conversation, theirs: Conversation, run: TabRun): Conversation {
  const { start } = run;
  if (clearedSince(mine, theirs, run)) {
    const left = { ...mine, turns: askedSince(start, mine), title: theirs.title, clearedAt: theirs.clearedAt };
    const joined = joinTabs(left, theirs, { ...run, start: { ...start, turns: [], title: theirs.title } });
    const title = theirs.title === 'New chat' ? deriveTitle(joined.turns) : joined.title;
    return { ...joined, title, editedAt: Math.max(lastEdit(mine), lastEdit(theirs)) + 1 };
  }
  const copy = afterClear(theirs, mine);
  const ours = withoutAskedAgain(withTurnsBefore(filledFrom(mine, copy), copy), copy);
  const others = withoutAskedAgain(filledFrom(copy, mine), mine);
  // No last shared turn named: whatever one copy lacks was asked since (only Clear
  // removes turns, and says so). A copy from before this tab's question says nothing
  // new of the title, the stars and the rest.
  const was = lastEdit(theirs) > lastEdit(start) ? markOf('', null, 0, start).was : undefined;
  let joined = withoutReplaced(joinCopies(ours, others, { was }));
  const same =
    joined.turns.length === mine.turns.length &&
    joined.turns.every((turn, index) => turn === mine.turns[index]);
  if (joined === ours && same) joined = mine;
  // Both copies are in it, so it is made from the later of the server's revisions.
  const [own, other] = [mine.server, theirs.server];
  if (other && joined.server !== other && (!own || (own.in === other.in && own.revision < other.revision))) {
    joined = { ...joined, server: other };
  }
  return joined;
}

/** ``held`` with ``copy``: in place of the ones from before it was cleared, and of those
 *  whose every turn it has. */
function withCopy(held: Conversation[], copy: Conversation): Conversation[] {
  const known = idsOf(copy);
  const current = held.filter(
    (each) => lastEdit(each) > lastEdit(copy) || (each.clearedAt ?? 0) >= (copy.clearedAt ?? 0),
  );
  const replaced = (each: Conversation) =>
    lastEdit(each) <= lastEdit(copy) && each.turns.every((turn) => known.has(turn.id));
  // An answer it holds only the beginning of may be whole in one of those.
  const whole = current.filter(replaced).reduce((filled, each) => filledFrom(filled, each), copy);
  return [...current.filter((each) => !replaced(each)), whole];
}

/** Keep the other tabs' copies of the conversation being answered here, for the end of
 *  the answer. Called outside state updaters: it changes ``runs``. */
export function holdCopies(
  runs: ReadonlyMap<string, TabRun>,
  streamingId: string | null,
  incoming: readonly Conversation[],
): void {
  const run = streamingId === null ? undefined : runs.get(streamingId);
  if (!run) return;
  for (const copy of incoming) {
    if (copy.id === streamingId) run.held = withCopy(run.held, copy);
  }
}

/** ``mine`` joined with every copy in ``held``. */
export function withHeld(mine: Conversation, held: readonly Conversation[], run: TabRun): Conversation {
  return held.reduce((joined, copy) => joinTabs(joined, copy, run), mine);
}

type Details = Pick<Conversation, 'title' | 'scope' | 'pinned' | 'labels'>;

/** The title, star, labels and scope for ``mine`` while an answer streams into it: each
 *  as ``theirs`` has it, unless it is still what it was at ``start`` there. Null when
 *  that changes nothing. */
export function changedElsewhere(
  mine: Conversation,
  theirs: Conversation,
  start: Conversation | undefined,
): Details | null {
  const text = (value: unknown) => JSON.stringify(value ?? null);
  const values = (each: Conversation) => ({
    title: each.title,
    scope: text(sanitizeScope(each.scope)),
    pinned: Boolean(each.pinned),
    labels: text(each.labels?.length ? each.labels : null),
  });
  const [now, then, was] = [values(mine), values(theirs), start && values(start)];
  const takes = (name: keyof typeof now) =>
    then[name] !== now[name] && (was === undefined || then[name] !== was[name]);
  const from = (name: keyof typeof now) => (takes(name) ? theirs : mine);
  if (!(['title', 'scope', 'pinned', 'labels'] as const).some(takes)) return null;
  return {
    title: from('title').title,
    // A copy without one says nothing about it.
    scope: theirs.scope ? from('scope').scope : mine.scope,
    pinned: from('pinned').pinned,
    labels: from('labels').labels,
  };
}
