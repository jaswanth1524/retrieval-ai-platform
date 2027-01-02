import type {
  AnswerCheckResponse,
  AnswerStatus,
  CitationResponse,
  RegisterUseResponse,
  TimingsResponse,
  UsageResponse,
} from './types';
import { ApiClientError } from './errors';

/** One frame of a streamed answer or summary (``/questions/stream``,
 *  ``/questions/summary/stream``). */
export type QuestionStreamEvent =
  | {
      type: 'stage';
      stage: string;
      step?: number;
      steps?: number;
      prompt_tokens?: number;
      eta_ms?: number;
    }
  | { type: 'sources'; sources: CitationResponse[]; trace_id: string | null }
  | { type: 'delta'; text: string }
  | {
      type: 'done';
      answer: string;
      sources: CitationResponse[];
      timings: TimingsResponse;
      trace_id: string | null;
      cached?: boolean;
      answer_status?: AnswerStatus;
      top_rerank_score?: number | null;
      /** The relevance bar the answer was given under (the workspace's, if set). */
      rerank_min_score?: number;
      weak_matches?: boolean;
      truncated?: boolean;
      /** A Continue added nothing: the model replied empty or only repeated the answer. */
      nothing_added?: boolean;
      citation_backfilled?: boolean;
      /** The provider read far less of the prompt than was sent (its window cut it). */
      prompt_cut?: boolean;
      /** The LLM reply came from the server's prompt cache. */
      prompt_cached?: boolean;
      /** Citing sentences no passage of their sources supports. */
      unsupported_claims?: number;
      unsupported_numbers?: number;
      /** Picked passages the prompt had no room for (absent from older servers). */
      passages_left_out?: number;
      /** What a register said on the question (REGISTER_ANSWERS). */
      register_use?: RegisterUseResponse;
      retrieval_query?: string;
      /** Each sentence against the passages it cites (absent when off). */
      verification?: AnswerCheckResponse[];
      /** The answer had more sentences than that check looks at. */
      verification_more?: boolean;
      chunks_read?: number;
      chunks_total?: number;
      /** Summaries: parts left out after failing twice, and notes cut off at the limit. */
      parts_skipped?: number;
      notes_truncated?: number;
      usage?: UsageResponse | null;
    }
  | { type: 'followups'; questions: string[] }
  | { type: 'error'; detail: string; status_code?: number };

/** What an `error` frame says when it says nothing (an empty bubble otherwise). */
export const STREAM_ERROR_FALLBACK = 'The server stopped with an error; ask again.';

/** ``parsed`` as a frame this client can apply, or null to drop it: not an object with a
 *  string `type` (a `null` frame read as a lost connection), or a `delta` without text
 *  (which wrote "undefined" into the answer). An `error` without a detail gets one. */
function streamEvent(parsed: unknown): QuestionStreamEvent | null {
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) return null;
  const event = parsed as { type?: unknown; text?: unknown; detail?: unknown };
  if (typeof event.type !== 'string') return null;
  if (event.type === 'delta' && typeof event.text !== 'string') return null;
  if (event.type === 'error' && (typeof event.detail !== 'string' || !event.detail.trim())) {
    return { ...(parsed as QuestionStreamEvent), detail: STREAM_ERROR_FALLBACK } as QuestionStreamEvent;
  }
  return parsed as QuestionStreamEvent;
}

/** Read a ``text/event-stream`` response, calling ``onEvent`` per frame and
 *  ``onChunk`` per network chunk (the caller's idle timer). ``onNumber`` is given each
 *  frame's number once the frame was applied; with it, a last frame cut off by a lost
 *  connection is left for the next connection to bring whole. */
export async function readSseStream(
  response: Response,
  onEvent: (event: QuestionStreamEvent) => void,
  onChunk?: () => void,
  onNumber?: (number: number) => void,
): Promise<void> {
  if (!response.body) {
    throw new ApiClientError('Streaming response had no body.');
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  // Parsed by the SSE rules, not this server's exact framing: a proxy that rewrites
  // line endings to CRLF, splits one event's data over several `data:` lines or drops
  // the space after the colon used to make frames vanish — and a last frame with no
  // blank line after it (the connection closed) was dropped.
  let dataLines: string[] = [];
  let number: number | null = null;
  const dispatch = () => {
    if (dataLines.length > 0) {
      let parsed: unknown;
      try {
        parsed = JSON.parse(dataLines.join('\n'));
      } catch {
        // The parser's own message ("Unexpected token...") was shown as the error turn.
        dataLines = [];
        throw new ApiClientError('The server sent a broken part of the answer; ask again.');
      }
      const event = streamEvent(parsed);
      if (event !== null) onEvent(event);
      if (number !== null) onNumber?.(number);
    }
    dataLines = [];
    number = null;
  };
  const takeLine = (line: string) => {
    if (line === '') {
      dispatch();
      return;
    }
    if (line.startsWith(':')) return; // a comment: the keepalive ping
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'data') dataLines.push(value);
    else if (field === 'id' && /^\d+$/.test(value)) number = Number(value);
  };
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      onChunk?.();
      buffer += decoder.decode(value, { stream: true });
      // A lone "\r" at the very end may be the first half of a "\r\n": wait for more.
      const lines = buffer.split(/\r\n|\r(?!$)|\n/);
      buffer = lines.pop() ?? '';
      lines.forEach(takeLine);
    }
    buffer += decoder.decode();
    for (const line of buffer.split(/\r\n|\r|\n/)) takeLine(line);
    if (onNumber === undefined) dispatch();
  } finally {
    // Leaving early — a backend `error` event, a malformed frame, an abort — used to
    // leave the body locked to this reader until GC. cancel() releases the lock and
    // tells the browser to stop pulling bytes we will never read.
    await reader.cancel().catch(() => {
      // Already errored or closed; nothing left to release.
    });
  }
}
