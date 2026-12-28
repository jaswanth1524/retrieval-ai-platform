import type { ChatTurn } from '../components/ChatMessage';
import type { CitationResponse, SharedConversationResponse, SharedTurn } from '../api/types';

const SHARE_ID = /^[A-Za-z0-9_-]{8,64}$/;

/** ``#s=<id>``: a shared answer or conversation on this server. */
export function parseShareLink(hash: string): string | null {
  const id = new URLSearchParams(hash.replace(/^#/, '')).get('s');
  return id && SHARE_ID.test(id) ? id : null;
}

export function shareLinkUrl(id: string, location: Pick<Location, 'origin' | 'pathname'>): string {
  return `${location.origin}${location.pathname}#s=${encodeURIComponent(id)}`;
}

function answerStatus(turn: ChatTurn): string {
  if (turn.notFound) return 'insufficient_context';
  if (turn.uncited) return 'uncited';
  return 'answered';
}

function sharedSource(source: CitationResponse): CitationResponse {
  return {
    source_number: source.source_number,
    filename: source.filename,
    page: source.page,
    ...(source.page_end != null ? { page_end: source.page_end } : {}),
    section: source.section,
    chunk_id: source.chunk_id,
    text: source.text,
    ...(source.spans?.length ? { spans: source.spans } : {}),
    // Worked out again by the server, which doesn't take this one's word for it.
    ...(source.calculation ? { calculation: source.calculation } : {}),
    ...(source.rerank_score != null ? { rerank_score: source.rerank_score } : {}),
  };
}

/** The question/answer pairs of ``turns`` as shared: each answer with the question
 *  asked before it, its sources and how it was answered — no notes, ratings, usage or
 *  trace ids. ``onlyTurnId``: just that answer. Stopped or failed answers are left out. */
export function sharedTurns(turns: ChatTurn[], onlyTurnId?: string): SharedTurn[] {
  const shared: SharedTurn[] = [];
  let question = '';
  for (const turn of turns) {
    if (turn.role === 'user') {
      question = turn.content;
      continue;
    }
    if (turn.role !== 'assistant' || !turn.content.trim() || turn.stopped || turn.incomplete) {
      continue;
    }
    if (onlyTurnId && turn.id !== onlyTurnId) continue;
    shared.push({
      question,
      answer: turn.content,
      sources: turn.sources.map(sharedSource),
      answer_status: answerStatus(turn),
      ...(turn.model ? { model: turn.model } : {}),
      asked_at: turn.timestamp / 1000,
      truncated: Boolean(turn.truncated),
    });
  }
  return shared.slice(-100);
}

/** A share as a conversation of this browser ("Import as conversation"): each shared
 *  answer after its question, flagged as it was answered. Ids are given on import. */
export function turnsFromShare(share: SharedConversationResponse): ChatTurn[] {
  const turns: ChatTurn[] = [];
  share.conversation.forEach((shared, index) => {
    const timestamp = Math.round((shared.asked_at ?? share.created_at) * 1000);
    if (shared.question) {
      turns.push({
        id: `q${index}`,
        role: 'user',
        content: shared.question,
        sources: [],
        timestamp,
        timings: null,
        traceId: null,
      });
    }
    const status = shared.answer_status ?? 'answered';
    turns.push({
      id: `a${index}`,
      role: 'assistant',
      content: shared.answer,
      sources: shared.sources,
      timestamp,
      timings: null,
      traceId: null,
      ...(shared.model ? { model: shared.model } : {}),
      ...(status === 'insufficient_context' || status === 'no_context' ? { notFound: true } : {}),
      ...(status === 'uncited' ? { uncited: true } : {}),
      ...(shared.truncated ? { truncated: true } : {}),
    });
  });
  return turns;
}
