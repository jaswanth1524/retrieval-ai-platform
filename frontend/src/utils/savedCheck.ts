import type { RecheckRequest, RecheckResponse, SearchRequest, SearchResponse } from '../api/types';
import type { SavedAnswer } from '../hooks/useChat';
import { sliceWhole } from './text';

/** What searching a saved answer's question again found (no LLM: POST /search):
 *  - ``found``: a passage it cited still ranks among the results;
 *  - ``moved``: none of its passages ranks any more (re-indexed, changed or deleted
 *    documents, or other documents now outrank them) — worth asking again;
 *  - ``weak``: nothing clears the relevance bar any more. */
export type SavedCheck = 'found' | 'moved' | 'weak';

export const SAVED_CHECK_TOP_K = 8;

export const SAVED_CHECK_LABELS: Record<SavedCheck, string> = {
  found: 'Still found: its passages rank for the question.',
  moved: 'Its passages no longer rank for the question — ask it again.',
  weak: 'Only weak matches now — the documents may have changed.',
};

/** Whether ``item`` can be checked: a question (not a summary, whose "question" is a
 *  label; not a follow-up, which was searched as the server rewrote it), cited
 *  passages, this workspace's. */
export function checkable(item: SavedAnswer, workspace: string): boolean {
  return (
    Boolean(item.question) &&
    !item.task &&
    !item.turn.followUp &&
    item.turn.sources.length > 0 &&
    item.workspace === workspace
  );
}

/** The search that looks where the answer's question looked: its page/section/date
 *  narrowing, and — asked within some documents or tags (which aren't kept on the
 *  turn) — within the documents it cited. Picked passages aren't a search at all. */
export function savedCheckRequest(item: SavedAnswer): SearchRequest {
  const { chunk_ids: _picked, ...narrowing } = item.narrowing ?? {};
  const cited = [...new Set(item.turn.sources.map((source) => source.filename))];
  return {
    query: item.question ?? '',
    rerank_top_k: SAVED_CHECK_TOP_K,
    ...narrowing,
    ...(item.turn.scoped ? { filenames: cited.slice(0, 20) } : {}),
  };
}

export function judgeSaved(item: SavedAnswer, response: SearchResponse): SavedCheck {
  if (response.weak_matches || response.results.length === 0) return 'weak';
  const cited = new Set(item.turn.sources.map((source) => source.chunk_id));
  return response.results.some((result) => cited.has(result.chunk_id)) ? 'found' : 'moved';
}

/** Whether an answer was drawn from several workspaces ("Also search"): its sources
 *  name theirs. A recheck or a share reads one workspace's passages, so neither applies
 *  to it (a recheck of a part of its sources would misjudge the sentences citing the
 *  rest). */
export function spansWorkspaces(sources: readonly { workspace?: string | null }[]): boolean {
  return sources.some((source) => typeof source.workspace === 'string');
}

/** POST /questions/recheck's body for a saved answer: its text and cited passages. */
export function recheckRequest(item: SavedAnswer): RecheckRequest {
  return {
    answer: sliceWhole(item.turn.content, 8000),
    sources: item.turn.sources.slice(0, 50).map(({ source_number, filename, chunk_id, calculation, register_row }) => ({
      source_number,
      filename,
      chunk_id,
      // A figure worked out over the sheet is in no passage: the server works it out again.
      ...(calculation ? { calculation: calculation.query } : {}),
      ...(register_row && register_row.length <= 4000 ? { register_row } : {}),
    })),
  };
}

/** One saved answer among them all. */
export function savedKey(item: SavedAnswer): string {
  return `${item.conversationId}:${item.turn.id}`;
}

/** Sentences in another language than their passages: only their figures were compared. */
function inAnotherLanguage(response: RecheckResponse): number {
  return response.sentences.filter((sentence) => sentence.status === 'other_language').length;
}

/** What a recheck found wrong: a cited document gone, a sentence it read that is no
 *  longer backed, or a changed passage it can't hold the answer against (another
 *  language than the answer's). Not ``still_holds``: that is false for any answer longer than one
 *  recheck reads (``more``). */
export function noLongerHolds(response: RecheckResponse): boolean {
  return (
    response.sources.some((source) => source.state === 'deleted') ||
    (response.sources.some((source) => source.state === 'changed') && inAnotherLanguage(response) > 0) ||
    response.sentences.some(
      (sentence) => sentence.status === 'unsupported' || sentence.status === 'numbers_differ',
    )
  );
}

/** A recheck in one line: holds, or what changed and what no longer is backed. */
export function recheckSummary(response: RecheckResponse): string {
  const uncompared = inAnotherLanguage(response);
  if (!noLongerHolds(response) && uncompared > 0) {
    return 'Its passages haven’t changed. It is in another language than they are, so only its figures were compared.';
  }
  if (response.still_holds) return 'Still holds: its passages back every sentence.';
  if (response.more && !noLongerHolds(response)) {
    return `Holds so far: its first ${response.sentences.length} sentences are backed (the rest weren’t checked).`;
  }
  const count = (state: string) => response.sources.filter((s) => s.state === state).length;
  const unbacked = response.sentences.filter(
    (s) => s.status === 'unsupported' || s.status === 'numbers_differ',
  ).length;
  const parts = [
    unbacked ? `${unbacked} sentence${unbacked === 1 ? '' : 's'} no longer backed` : '',
    count('changed') ? `${count('changed')} cited passage${count('changed') === 1 ? '' : 's'} changed` : '',
    count('deleted') ? `${count('deleted')} cited document${count('deleted') === 1 ? '' : 's'} deleted` : '',
    uncompared ? 'it is in another language than its passages, so only its figures were compared' : '',
    response.more ? `only its first ${response.sentences.length} sentences were checked` : '',
  ].filter(Boolean);
  return `Check it: ${parts.join(', ')}.`;
}
