import type { QuestionStreamHandlers } from '../../api/client';
import type { ChatTurn } from '../../components/ChatMessage';
import { newId } from '../../utils/id';
import { coverageWorthShowing } from '../chatPersistence';

export function makeTurn(role: ChatTurn['role'], content: string, sources: ChatTurn['sources'] = []): ChatTurn {
  return {
    id: newId(),
    role,
    content,
    sources,
    timestamp: Date.now(),
    timings: null,
    traceId: null,
  };
}

type DoneArgs = Parameters<NonNullable<QuestionStreamHandlers['onDone']>>;

/** The answer ``turn`` becomes at the stream's `done` frame. */
export function answeredTurn(
  turn: ChatTurn,
  answer: DoneArgs[0],
  sources: DoneArgs[1],
  timings: DoneArgs[2],
  traceId: DoneArgs[3],
  cached: DoneArgs[4],
  grounding: DoneArgs[5],
): ChatTurn {
  const status = grounding?.answerStatus;
  const emptyScope = status === 'empty_scope';
  const notFound = status === 'insufficient_context' || status === 'no_context' || emptyScope;
  return {
    ...turn,
    content: answer,
    sources,
    // The passages it was given, kept when it found nothing in them, so the reader can
    // see what was looked at (text dropped: CitationCard opens the passage by chunk id).
    ...(notFound && turn.sources.length > 0 && sources.length === 0
      ? {
          contextSources: turn.sources.map(({ spans: _spans, ...source }) => ({
            ...source,
            text: '',
          })),
        }
      : {}),
    ...(grounding?.autoCited ? { autoCited: true } : {}),
    ...(grounding?.registerNote ? { registerNote: grounding.registerNote } : {}),
    ...(grounding?.passagesLeftOut ? { passagesLeftOut: grounding.passagesLeftOut } : {}),
    ...(grounding?.unsupportedClaims ? { unsupportedClaims: grounding.unsupportedClaims } : {}),
    ...(grounding?.unsupportedNumbers ? { unsupportedNumbers: grounding.unsupportedNumbers } : {}),
    ...(grounding?.searchedAs ? { searchedAs: grounding.searchedAs } : {}),
    ...(grounding?.flaggedSentences?.length ? { flaggedSentences: grounding.flaggedSentences } : {}),
    ...(grounding?.selfChecked ? { selfChecked: true } : {}),
    timings,
    traceId,
    ...(cached ? { cached: true } : {}),
    ...(notFound ? { notFound: true } : {}),
    ...(emptyScope ? { emptyScope: true } : {}),
    ...(status === 'uncited' ? { uncited: true } : {}),
    ...(grounding?.weakMatches ? { weakMatch: true } : {}),
    ...(grounding?.truncated ? { truncated: true } : {}),
    ...(grounding?.nothingAdded ? { continueAddedNothing: true } : {}),
    ...(grounding?.promptCut ? { promptCut: true } : {}),
    ...(grounding?.coverage && coverageWorthShowing(grounding.coverage)
      ? { coverage: grounding.coverage }
      : {}),
    ...(typeof grounding?.topRerankScore === 'number'
      ? { topRerankScore: grounding.topRerankScore }
      : {}),
    ...(typeof grounding?.rerankMinScore === 'number'
      ? { rerankMinScore: grounding.rerankMinScore }
      : {}),
    ...(grounding?.usage
      ? {
          usage: {
            prompt: grounding.usage.prompt_tokens,
            completion: grounding.usage.completion_tokens,
            ...(typeof grounding.usage.cost_usd === 'number'
              ? { costUsd: grounding.usage.cost_usd }
              : {}),
          },
        }
      : {}),
  };
}
