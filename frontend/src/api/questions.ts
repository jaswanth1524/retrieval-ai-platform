/** Questions, search, and checking a text or an answer. */
import { toJson } from '../utils/text';
import { ApiClientError, cancelledError, networkError } from './errors';
import { getWorkspace, noteWorkspaceMissing } from './session';
import { readSseStream } from './sse';
import {
  BASE_URL,
  LONG_RUNNING_TIMEOUT_MS,
  authHeaders,
  deadline,
  extractErrorDetail,
  request,
  retryAfterSeconds,
} from './transport';
import type {
  AnswerCheckResponse,
  AnswerStatus,
  CitationResponse,
  DocumentTask,
  FeedbackRequest,
  FeedbackResponse,
  HistoryMessage,
  LlmProvider,
  PassageNarrowing,
  QuestionOptions,
  QuestionOverrides,
  RecheckRequest,
  RecheckResponse,
  SearchRequest,
  SearchResponse,
  SummaryCoverage,
  TimingsResponse,
  UsageResponse,
  VerifyResponse,
} from './types';

// A streamed answer can stay silent for a long stretch legitimately — rerank before
// the first frame (measured 46-74s on CPU), prefill before the first token, the
// unstreamed citation retry — so this bounds *silence*, re-armed on every chunk, not
// the whole answer. A fixed cap on the whole stream cut off default-config answers
// that measured 102-122s end to end while they were still streaming.
const STREAM_IDLE_TIMEOUT_MS = 180_000;

export function questionRequestBody(
  question: string,
  llmProvider?: LlmProvider,
  overrides?: QuestionOverrides,
  filenames?: string[],
  history?: HistoryMessage[],
  options?: QuestionOptions,
): Record<string, unknown> {
  // Only include a field when it's set, so an unset value exercises the backend's
  // `| None` default (base provider/settings) rather than pinning a value.
  const body: Record<string, unknown> = { question };
  if (llmProvider) body.llm_provider = llmProvider;
  if (overrides?.rerankTopK != null) body.rerank_top_k = overrides.rerankTopK;
  if (overrides?.maxContextChunks != null) body.max_context_chunks = overrides.maxContextChunks;
  if (overrides?.llmTemperature != null) body.llm_temperature = overrides.llmTemperature;
  if (filenames && filenames.length > 0) body.filenames = filenames;
  if (history && history.length > 0) body.history = history;
  if (options?.tags && options.tags.length > 0) body.tags = options.tags;
  if (options?.workspaces && options.workspaces.length > 1) body.workspaces = options.workspaces;
  if (options?.bypassCache) body.use_cache = false;
  Object.assign(body, narrowingBody(options?.narrowing));
  const answerFormat = options?.answerFormat ?? overrides?.answerFormat;
  if (answerFormat) body.answer_format = answerFormat;
  const answerLanguage = options?.answerLanguage ?? overrides?.answerLanguage;
  if (answerLanguage) body.answer_language = answerLanguage;
  if (overrides?.passagesOnly) body.passages_only = true;
  if (overrides?.strongMatchesOnly) body.strong_matches_only = true;
  return body;
}

/** The narrowing fields that are set, as the server names them (questions and search). */
export function narrowingBody(narrowing: PassageNarrowing | undefined): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  if (!narrowing) return body;
  if (narrowing.page_min != null) body.page_min = narrowing.page_min;
  if (narrowing.page_max != null) body.page_max = narrowing.page_max;
  if (narrowing.section) body.section = narrowing.section;
  if (narrowing.exclude_filenames && narrowing.exclude_filenames.length > 0) {
    body.exclude_filenames = narrowing.exclude_filenames;
  }
  if (narrowing.chunk_ids && narrowing.chunk_ids.length > 0) body.chunk_ids = narrowing.chunk_ids;
  if (narrowing.exclude_chunk_ids && narrowing.exclude_chunk_ids.length > 0) {
    body.exclude_chunk_ids = narrowing.exclude_chunk_ids;
  }
  if (narrowing.uploaded_after != null) body.uploaded_after = narrowing.uploaded_after;
  if (narrowing.uploaded_before != null) body.uploaded_before = narrowing.uploaded_before;
  return body;
}

function summaryRequestBody(
  task: DocumentTask,
  llmProvider?: LlmProvider,
  overrides?: QuestionOverrides,
  options?: QuestionOptions,
): Record<string, unknown> {
  // Only what a summary uses: retrieval overrides, scope and history don't apply to it.
  const body: Record<string, unknown> = { mode: task.mode, filenames: task.filenames };
  if (task.instruction) body.instruction = task.instruction;
  if (task.pageMin !== undefined) body.page_min = task.pageMin;
  if (task.pageMax !== undefined) body.page_max = task.pageMax;
  if (llmProvider) body.llm_provider = llmProvider;
  if (overrides?.llmTemperature != null) body.llm_temperature = overrides.llmTemperature;
  if (options?.bypassCache) body.use_cache = false;
  return body;
}

export interface QuestionStreamHandlers {
  // Which pipeline stage the server just started, before any token exists. Retrieval
  // can run for tens of seconds on a whole-corpus question, so this is the difference
  // between a progress indicator and a frozen one.
  // `progress`: step of steps through a multi-step stage (a summary's parts).
  // `reading`: the prompt the model is about to read — its size, and how long the
  // local model should take to read it (etaMs, once the server has measured it).
  onStage?: (
    stage: string,
    progress?: { step: number; steps: number },
    reading?: { promptTokens?: number; etaMs?: number },
  ) => void;
  onSources?: (sources: CitationResponse[], traceId: string | null) => void;
  onDelta?: (text: string) => void;
  // Suggested next questions, after `done` (FOLLOWUPS_ENABLED on the server).
  onFollowups?: (questions: string[]) => void;
  onDone?: (
    answer: string,
    sources: CitationResponse[],
    timings: TimingsResponse | null,
    traceId: string | null,
    cached?: boolean,
    grounding?: {
      answerStatus?: AnswerStatus;
      topRerankScore?: number | null;
      /** The relevance bar the answer was given under. */
      rerankMinScore?: number;
      /** No passage cleared the server's bar: answered from the closest ones. */
      weakMatches?: boolean;
      truncated?: boolean;
      /** A Continue added nothing (empty, or only what the answer already said). */
      nothingAdded?: boolean;
      /** The provider cut the prompt to fit its window (its grounding rules first). */
      promptCut?: boolean;
      /** The model cited nothing; the citations were matched to its sentences. */
      autoCited?: boolean;
      /** Picked passages the answer went without (no room in the prompt). */
      passagesLeftOut?: number;
      /** Citing sentences no cited passage supports; stating a number none contains. */
      unsupportedClaims?: number;
      unsupportedNumbers?: number;
      /** A follow-up's rewrite: what was searched for. */
      searchedAs?: string;
      /** Sentences its cited passages don't back (ANSWER_SELF_CHECK). */
      flaggedSentences?: FlaggedSentence[];
      /** The server's self-check ran over every sentence (``verification`` was sent),
       *  flagged or not. */
      selfChecked?: boolean;
      /** Summaries only: passages read, of the passages the documents hold. */
      coverage?: SummaryCoverage;
      /** Tokens the provider reported for this answer; absent when it reported none. */
      usage?: UsageResponse | null;
    },
  ) => void;
}

/** A sentence of an answer that its cited passages don't back. */
export interface FlaggedSentence {
  sentence: string;
  /** unsupported, or numbers_differ (with the numbers the passages lack). */
  status: string;
  missingNumbers?: string[];
}

/** The sentences a self-check flagged (``verification``), in answer order. */
export function flaggedFrom(checks: AnswerCheckResponse[] | undefined): FlaggedSentence[] {
  if (!Array.isArray(checks)) return [];
  return checks
    .filter((check) => check.status === 'unsupported' || check.status === 'numbers_differ')
    .map((check) => ({
      sentence: check.sentence,
      status: check.status,
      ...(check.missing_numbers?.length ? { missingNumbers: check.missing_numbers } : {}),
    }));
}

export const questionsApi = {
  // Ranked passages without an answer: works with no LLM reachable. 429 when the server
  // is answering its maximum number of questions (it shares their slots).
  searchPassages: (body: SearchRequest, signal?: AbortSignal, workspace?: string) =>
    request<SearchResponse>('/search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      ...(workspace !== undefined ? { workspace } : {}),
    }),

  // A saved answer against the documents now: its cited passages still there, each
  // sentence still backed (no LLM; one question slot).
  recheckAnswer: (body: RecheckRequest, signal?: AbortSignal, workspace?: string) =>
    request<RecheckResponse>('/questions/recheck', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
      ...(workspace !== undefined ? { workspace } : {}),
    }),

  submitFeedback: (body: FeedbackRequest, signal?: AbortSignal) =>
    request<FeedbackResponse>('/feedback', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(body),
      signal,
    }),

  // Each sentence of ``text`` against the documents (no model call).
  verifyText: (text: string, filenames?: string[], signal?: AbortSignal) =>
    request<VerifyResponse>('/questions/verify', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: toJson(filenames && filenames.length > 0 ? { text, filenames } : { text }),
      timeoutMs: LONG_RUNNING_TIMEOUT_MS,
      signal,
    }),

  // Streams sources -> answer deltas -> a final done event over SSE, so the UI can
  // render citations and incremental text instead of waiting the full ~70s+ for a
  // complete answer. Errors (including a mid-stream `error` event from the backend)
  // reject the returned promise.
  askQuestionStream: async (
    question: string,
    llmProvider: LlmProvider | undefined,
    overrides: QuestionOverrides | undefined,
    filenames: string[] | undefined,
    history: HistoryMessage[] | undefined,
    handlers: QuestionStreamHandlers,
    signal?: AbortSignal,
    options?: QuestionOptions,
  ): Promise<void> => {
    // Bounds silence, not the whole answer: reset on every chunk (readSseStream).
    const limit = deadline(STREAM_IDLE_TIMEOUT_MS, signal);
    const resetIdleTimeout = limit.reset;
    let sawDone = false;
    const workspace = options?.workspace ?? getWorkspace();

    try {
      let response: Response;
      try {
        const task = options?.task;
        const continueFrom = options?.continueFrom;
        const path = continueFrom
          ? '/questions/continue'
          : task
            ? '/questions/summary/stream'
            : '/questions/stream';
        response = await fetch(`${BASE_URL}${path}`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', ...authHeaders(workspace) },
          body: toJson(
            continueFrom
              ? { trace_id: continueFrom }
              : task
                ? summaryRequestBody(task, llmProvider, overrides, options)
                : questionRequestBody(question, llmProvider, overrides, filenames, history, options),
          ),
          signal: limit.signal,
        });
      } catch (err) {
        if (limit.signal.aborted) {
          throw cancelledError(signal);
        }
        throw networkError((err as Error).message);
      }

      if (!response.ok) {
        const detail = await extractErrorDetail(response);
        noteWorkspaceMissing(workspace, response.status, detail);
        throw new ApiClientError(detail, response.status, retryAfterSeconds(response));
      }

      // Body reading needs the same error translation the fetch above already has.
      // Once headers arrive, an abort surfaces as a raw DOMException out of
      // reader.read() — outside the try/catch above — so it used to escape unwrapped
      // and every caller saw an unrecognised error instead of a cancellation.
      try {
        await readSseStream(
          response,
          (event) => {
            if (event.type === 'stage') {
              const reading =
                typeof event.prompt_tokens === 'number' || typeof event.eta_ms === 'number'
                  ? {
                      ...(typeof event.prompt_tokens === 'number' ? { promptTokens: event.prompt_tokens } : {}),
                      ...(typeof event.eta_ms === 'number' ? { etaMs: event.eta_ms } : {}),
                    }
                  : undefined;
              const progress =
                typeof event.step === 'number' && typeof event.steps === 'number'
                  ? { step: event.step, steps: event.steps }
                  : undefined;
              if (reading) handlers.onStage?.(event.stage, progress, reading);
              else handlers.onStage?.(event.stage, progress);
            } else if (event.type === 'sources') handlers.onSources?.(event.sources, event.trace_id);
            else if (event.type === 'delta') handlers.onDelta?.(event.text);
            else if (event.type === 'done') {
              try {
                handlers.onDone?.(
                event.answer,
                event.sources,
                event.timings,
                event.trace_id,
                event.cached ?? false,
                {
                  answerStatus: event.answer_status,
                  topRerankScore: event.top_rerank_score,
                  ...(typeof event.rerank_min_score === 'number'
                    ? { rerankMinScore: event.rerank_min_score }
                    : {}),
                  ...(event.weak_matches === true ? { weakMatches: true } : {}),
                  ...(event.citation_backfilled === true ? { autoCited: true } : {}),
                  ...(typeof event.passages_left_out === 'number' && event.passages_left_out > 0
                    ? { passagesLeftOut: event.passages_left_out }
                    : {}),
                  ...(typeof event.unsupported_claims === 'number' && event.unsupported_claims > 0
                    ? { unsupportedClaims: event.unsupported_claims }
                    : {}),
                  ...(typeof event.unsupported_numbers === 'number' && event.unsupported_numbers > 0
                    ? { unsupportedNumbers: event.unsupported_numbers }
                    : {}),
                  ...(typeof event.retrieval_query === 'string' && event.retrieval_query
                    ? { searchedAs: event.retrieval_query }
                    : {}),
                  ...(flaggedFrom(event.verification).length > 0
                    ? { flaggedSentences: flaggedFrom(event.verification) }
                    : {}),
                  ...(Array.isArray(event.verification) && event.verification_more !== true
                    ? { selfChecked: true }
                    : {}),
                  truncated: event.truncated,
                  ...(event.nothing_added === true ? { nothingAdded: true } : {}),
                  ...(event.prompt_cut === true ? { promptCut: true } : {}),
                  ...(event.usage ? { usage: event.usage } : {}),
                  ...(typeof event.chunks_read === 'number' && typeof event.chunks_total === 'number'
                    ? {
                        coverage: {
                          read: event.chunks_read,
                          total: event.chunks_total,
                          ...(event.parts_skipped ? { skipped: event.parts_skipped } : {}),
                          ...(event.notes_truncated ? { cutOff: event.notes_truncated } : {}),
                        },
                      }
                    : {}),
                },
              );
              } catch (handlerError) {
                // Logged, not swallowed: past ``done`` a failure is never the stream's
                // (an error turn would be wrong), but a bug applying it must show.
                console.error('Could not apply the finished answer.', handlerError);
              }
              // The answer is complete: a connection reset after this isn't an error.
              sawDone = true;
            } else if (event.type === 'followups') {
              if (Array.isArray(event.questions)) {
                handlers.onFollowups?.(event.questions.filter((item) => typeof item === 'string'));
              }
            } else if (event.type === 'error') {
              // With the status a response would have had: a Continue whose trace is
              // gone (404) stops offering itself, as it does before the stream starts.
              throw new ApiClientError(
                event.detail,
                typeof event.status_code === 'number' ? event.status_code : undefined,
              );
            }
          },
          resetIdleTimeout,
        );
      } catch (err) {
        // The answer is already complete and delivered: a connection reset while the
        // server closes the stream must not stack an error turn under it.
        if (sawDone) return;
        // A backend `error` event already threw the right thing — don't re-wrap it.
        if (err instanceof ApiClientError) throw err;
        if (limit.signal.aborted) {
          throw cancelledError(signal);
        }
        throw networkError((err as Error).message);
      }
      // A connection that closes cleanly without `done` (a proxy timeout, a server
      // restart) used to resolve as success — an answer with no error and no retry.
      if (!sawDone) {
        throw new ApiClientError('The answer stream ended before the server finished.');
      }
    } finally {
      limit.dispose();
    }
  },
};
