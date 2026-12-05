import type { ChatTurn } from './types';

/** What the reader should know about how an answer was grounded, in words: the flags
 *  above say it in one or two, as a tooltip a touch or keyboard user never sees. */
export function groundingNotes(turn: ChatTurn): string[] {
  const notes: string[] = [];
  if (turn.emptyScope) {
    notes.push('None of the documents or tags this was limited to are indexed here — check the scope.');
  } else if (turn.notFound) {
    notes.push(
      turn.scoped
        ? 'Nothing in the selected documents answers this.'
        : 'Nothing in your documents answers this.',
    );
  } else if (turn.weakMatch) {
    notes.push(
      'No passage matched this question closely; the answer comes from the nearest ones — check it against its sources.',
    );
  }
  if (turn.uncited) notes.push('This answer cites none of its sources — check it against your documents.');
  if (turn.autoCited) {
    notes.push(
      "The model didn't cite its sources; the citations were added by matching its sentences to the passages.",
    );
  }
  if (turn.truncated) notes.push('The model reached its output limit and stopped mid-answer.');
  if (turn.cannotContinue) {
    notes.push("This answer can't be continued any more (the server no longer has its prompt). Regenerate asks it again.");
  } else if (turn.continueAddedNothing) {
    notes.push(
      'Continuing added nothing: the model wrote nothing new. Regenerate asks again; a higher output limit (LLM_MAX_TOKENS) lets it finish.',
    );
  } else if (turn.continueFailed) {
    notes.push(`Continuing didn't work: ${turn.continueFailed}`);
  }
  if (turn.regenerateFailed) {
    notes.push(`Asking again didn't work: ${turn.regenerateFailed}`);
  }
  if (turn.promptCut) {
    notes.push(
      "The model read only part of what it was sent (its context window is too small), so it may have missed its sources or its instructions — check this answer.",
    );
  }
  // The self-check's list says it sentence by sentence, reading what the model was
  // shown; the counts below, from the cited passage alone, contradicted it ("2 cited
  // sentences match nothing" over an answer whose every sentence it backed).
  if (turn.selfChecked) {
    // The list under the answer says it.
  } else if (turn.unsupportedNumbers) {
    const count = turn.unsupportedNumbers;
    notes.push(
      `${count === 1 ? 'One sentence states a number' : `${count} sentences state numbers`} ` +
        'that the passages it cites don’t contain — check the figures against the sources.',
    );
  } else if (turn.unsupportedClaims) {
    const count = turn.unsupportedClaims;
    notes.push(
      `${count === 1 ? 'One cited sentence matches' : `${count} cited sentences match`} ` +
        'nothing in the passages it cites — check it against the sources.',
    );
  }
  if (turn.passagesLeftOut) {
    const count = turn.passagesLeftOut;
    notes.push(
      `${count} of the passages you picked ${count === 1 ? "wasn't" : "weren't"} read: ` +
        'more than one answer has room for. Ask about fewer at a time.',
    );
  }
  return notes;
}
