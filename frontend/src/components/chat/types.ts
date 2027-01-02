/** A conversation turn and what goes with it, as the chat components and stores share
 *  them (re-exported by ChatMessage, where they used to live). */
import type { FlaggedSentence } from '../../api/client';
import type {
  AnswerFormat,
  CitationResponse,
  DocumentTask,
  FeedbackKind,
  FeedbackRating,
  PassageNarrowing,
  SummaryCoverage,
  TimingsResponse,
} from '../../api/types';

export interface FeedbackPayload {
  turnId: string;
  rating: FeedbackRating;
  question: string;
  answerExcerpt: string;
  citedFilenames: string[];
  traceId: string | null;
  kind: FeedbackKind;
  /** A rating of one cited source (its number) rather than of the whole answer. */
  citationSourceNumber?: number;
}

export interface ChatTurn {
  id: string;
  role: 'user' | 'assistant' | 'error';
  content: string;
  // An answer the reader saved (☆), listed under "Saved" in the conversation list.
  saved?: boolean;
  sources: CitationResponse[];
  timestamp: number;
  timings: TimingsResponse | null;
  traceId: string | null;
  // The question that produced this turn — set on error turns only, so a failed
  // question's text isn't lost and can be resubmitted via the Retry button.
  question?: string;
  // The rating given to this answer, kept on the turn so it survives a reload.
  feedback?: FeedbackRating;
  // Stopped by the user partway: the content is a fragment, not the whole answer.
  stopped?: boolean;
  // Cut off by a failed connection partway: also a fragment (the error turn after it
  // carries the Retry).
  incomplete?: boolean;
  // Served from the server's answer cache rather than generated for this question.
  cached?: boolean;
  // The model that was asked (absent on answers saved before this was recorded).
  model?: string;
  // The server said the documents don't answer it (answer_status insufficient_context
  // or no_context): still an answer, shown with a "not found" flag.
  notFound?: boolean;
  /** Not found because its documents or tags match nothing indexed (a typo'd name). */
  emptyScope?: boolean;
  // The answer cites none of its sources (answer_status uncited): worth checking.
  uncited?: boolean;
  // The provider stopped at the token limit, so the answer ends mid-way.
  truncated?: boolean;
  // The provider read far less of the prompt than was sent: cut to fit its window.
  promptCut?: boolean;
  // A cut-off answer whose trace the server no longer has: Continue isn't offered again.
  cannotContinue?: boolean;
  // Why the last Continue didn't work (this session only); the answer is as it was.
  continueFailed?: string;
  // The last Continue added nothing (the model wrote nothing new): another would most
  // likely do the same, so it isn't offered again.
  continueAddedNothing?: boolean;
  /** Regenerating this answer failed (why); it stays the answer. Not kept on reload. */
  regenerateFailed?: string;
  // A whole-document task (summary, comparison) rather than a question: on the user
  // turn that asked it, and on its error turn, so Retry and Regenerate repeat the task.
  task?: DocumentTask;
  // Where the question looked (picked passages, pages, a section): on the user turn and
  // its error turn, so Retry and Regenerate look there again.
  narrowing?: PassageNarrowing;
  // A summary that read only part of a long document (evenly spaced passages).
  coverage?: SummaryCoverage;
  // Questions the server suggests asking next (FOLLOWUPS_ENABLED).
  followups?: string[];
  // An answer to a question asked with the conversation as history (rated as a
  // "follow_up"; see FeedbackKind).
  followUp?: boolean;
  // Sources marked "not relevant" (their numbers), so each is rated once.
  irrelevantSources?: number[];
  // Best cross-encoder score among the candidates (0-1), for the weak-support badge.
  topRerankScore?: number;
  // The shape or language it was asked for (Reformat); Regenerate asks the same way.
  style?: AnswerStyle;
  // When someone marked it reviewed in the Needs review panel (epoch ms); an answer
  // written since (Regenerate, a restored version) is unreviewed again.
  reviewedAt?: number;
  // Ids of the answers this one replaced (Regenerate, Reformat): a link or a pinned
  // trace naming one of them finds this answer.
  previousIds?: string[];
  // The relevance bar it was answered under (the workspace's when it has one); the
  // weak-support badge is judged against it, else against the server's.
  rerankMinScore?: number;
  // No passage cleared the server's bar: answered from the closest ones, which the
  // model was told match only weakly.
  weakMatch?: boolean;
  // Tokens the provider reported for this answer.
  usage?: { prompt: number; completion: number; costUsd?: number };
  // A "not found" answer's passages: what the model read and found no answer in (text
  // left out; opened by chunk id).
  contextSources?: CitationResponse[];
  // The model cited nothing; its citations were added by matching its sentences to the
  // sources (the server's CITATION_RETRY_MODE).
  autoCited?: boolean;
  // Picked passages ("Ask about these") the answer went without: more than the
  // prompt had room for.
  passagesLeftOut?: number;
  /** What a register said on the question (the server's words): how many documents fit,
   *  and which it couldn't tell. */
  registerNote?: string;
  /** Citing sentences no cited passage supports (no matching sentence in them). */
  unsupportedClaims?: number;
  /** Citing sentences stating a number none of their cited passages contains. */
  unsupportedNumbers?: number;
  /** A follow-up's rewrite into a standalone question: what was searched for. */
  searchedAs?: string;
  /** Sentences the passages it cites don't back (the server's self-check). */
  flaggedSentences?: FlaggedSentence[];
  /** The self-check ran: its list (with neighbour text, as the prompt had it) stands in
   *  for the older per-passage counts, which read only the cited passage itself. */
  selfChecked?: boolean;
  /** The reader's own note on a saved answer (Saved answers panel). */
  note?: string;
  // Asked within some documents or tags, not the whole corpus.
  scoped?: boolean;
  // Earlier answers to the same question, oldest first (Regenerate, Reformat keep them).
  versions?: AnswerVersion[];
}

/** An earlier answer kept on a regenerated one (utils/answerVersions). */
/** The shape or language an answer was asked for (Reformat), when not the default. */
export interface AnswerStyle {
  answerFormat?: AnswerFormat;
  answerLanguage?: string;
}

export interface AnswerVersion {
  content: string;
  sources: CitationResponse[];
  timestamp: number;
  model?: string;
  style?: AnswerStyle;
  /** The trace it was answered under (a pinned trace of it finds the answer now). */
  traceId?: string;
  /** What writing it used: still part of what the conversation cost. */
  usage?: { prompt: number; completion: number; costUsd?: number };
}
