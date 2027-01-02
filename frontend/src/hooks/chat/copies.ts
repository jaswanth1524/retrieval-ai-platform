/** One copy of a conversation filled in from another: what a storage cap, or a page left
 *  mid-answer, cut from it. */
import type { ChatTurn } from '../../components/ChatMessage';
import {
  CHAT_STORAGE_FALLBACK_TURNS,
  CHAT_STORAGE_MAX_TURNS,
  type Conversation,
} from './model';

/** ``incoming`` with passage text (and quoted spans) put back from ``mine`` where it
 *  was stripped.
 *
 * Another tab's localStorage copy drops old passage text; merged over this tab's full
 * copy as-is, the next IndexedDB save would have stored the stripped version. */
export function keepPassageText(incoming: Conversation, mine: Conversation): Conversation {
  const mineById = new Map(mine.turns.map((turn) => [turn.id, turn]));
  let restored = false;
  const turns = incoming.turns.map((turn) => {
    const own = mineById.get(turn.id);
    if (!own || turn.sources.length !== own.sources.length) return turn;
    if (!turn.sources.some((source, index) => !source.text && own.sources[index].text)) return turn;
    restored = true;
    return {
      ...turn,
      sources: turn.sources.map((source, index) =>
        source.text
          ? source
          : // The quoted passages were stripped with the text (compactForStorage).
            { ...source, text: own.sources[index].text, spans: own.sources[index].spans },
      ),
    };
  });
  return restored ? { ...incoming, turns } : incoming;
}

/** ``incoming`` with this tab's older turns put back where a storage cap cut them.
 *
 * localStorage keeps the last CHAT_STORAGE_MAX_TURNS turns (fewer on a quota fallback).
 * Merged over this tab's longer copy as-is, the next IndexedDB save stored the cut copy
 * and the older turns were gone for good. A cut copy is a cap's last turns, after any
 * saved answers (with their questions) kept from further back; anything else is whole. */
export function keepOlderTurns(incoming: Conversation, mine: Conversation): Conversation {
  for (const cap of [CHAT_STORAGE_MAX_TURNS, CHAT_STORAGE_FALLBACK_TURNS]) {
    const extra = incoming.turns.length - cap;
    if (extra < 0) continue;
    const early = incoming.turns.slice(0, extra);
    const onlySaved = early.every(
      (turn, index) => turn.saved || (turn.role === 'user' && incoming.turns[index + 1]?.saved),
    );
    if (!onlySaved) continue;
    const start = mine.turns.findIndex((turn) => turn.id === incoming.turns[extra]?.id);
    // No turns between them that this tab has and the copy lacks: nothing was cut.
    if (start <= extra) continue;
    const kept = new Map(early.map((turn) => [turn.id, turn]));
    // Two tabs' questions can stand in another order in each: what the copy has further
    // on, or has written again, is no part of what was cut.
    const tail = new Set(incoming.turns.slice(extra).flatMap((turn) => [turn.id, ...(turn.previousIds ?? [])]));
    const cut = mine.turns.slice(0, start).filter((turn) => !tail.has(turn.id));
    const older = cut.map((turn) => {
      const theirs = kept.get(turn.id);
      if (theirs || !turn.saved) return theirs ?? turn;
      // A cut copy keeps every saved answer: one missing from it was unsaved there.
      const { saved: _saved, ...unsaved } = turn;
      return unsaved;
    });
    return { ...incoming, turns: [...older, ...incoming.turns.slice(extra)] };
  }
  return incoming;
}

/** ``incoming`` with the answers it lacks, or holds only the beginning of, from ``mine``.
 *
 * A tab hidden or left mid-answer saves what it has so far: the question, perhaps with an
 * answer marked stopped. Another tab that joined that into its own copy sent it back as
 * the newer one, over the whole answer. */
export function keepFinishedAnswers(incoming: Conversation, mine: Conversation): Conversation {
  const indexes = new Map(mine.turns.map((turn, index) => [turn.id, index]));
  // Written again since: the fragment's place is the new answer's.
  const again = new Map(
    mine.turns.flatMap((turn, index) => (turn.previousIds ?? []).map((id) => [id, index] as const)),
  );
  const cutOff = (turn: ChatTurn | undefined) => Boolean(turn?.stopped && again.has(turn.id));
  const known = new Set(incoming.turns.map((turn) => turn.id));
  let finished = false;
  const turns = incoming.turns.flatMap((turn, index) => {
    const next = incoming.turns[index + 1];
    if (cutOff(turn) || (turn.role === 'user' && again.has(turn.id) && cutOff(next))) {
      finished = true;
      return [mine.turns[again.get(turn.id)!]];
    }
    const at = indexes.get(turn.id);
    if (at === undefined) return [turn];
    if (turn.role === 'user' && (!next || next.role === 'user')) {
      const answer: ChatTurn[] = [];
      for (const own of mine.turns.slice(at + 1)) {
        if (own.role === 'user' || known.has(own.id)) break;
        answer.push(own);
      }
      finished ||= answer.length > 0;
      return [turn, ...answer];
    }
    const own = mine.turns[at];
    if (!turn.stopped || (own.stopped && own.content.length <= turn.content.length)) return [turn];
    finished = true;
    // Saved or noted there meanwhile.
    return [{ ...own, ...(turn.saved ? { saved: true } : {}), ...(turn.note ? { note: turn.note } : {}) }];
  });
  return finished ? { ...incoming, turns } : incoming;
}

/** ``incoming`` with all that a cap or a page left mid-answer cut from it, from ``mine``. */
export function filledFrom(incoming: Conversation, mine: Conversation): Conversation {
  // The cap first: it is told by the number of turns.
  return keepFinishedAnswers(keepPassageText(keepOlderTurns(incoming, mine), mine), mine);
}
