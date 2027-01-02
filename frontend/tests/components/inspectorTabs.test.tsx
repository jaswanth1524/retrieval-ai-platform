import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import TraceTab from '../../src/components/inspector/TraceTab';
import RetrievalTab from '../../src/components/inspector/RetrievalTab';
import type { TraceDetailResponse } from '../../src/api/types';

describe('inspector', () => {
  const detail: TraceDetailResponse = {
    trace_id: 'trace-full-id-123',
    created_at: 1,
    question: 'q',
    mode: 'stream',
    status: 'error',
    config: null,
    candidates: [
      {
        point_id: 'p1',
        filename: 'a.md',
        page: 1,
        section: 'Intro',
        chunk_id: 'c1',
        retrieval_score: 0.5,
        rerank_score: 0.1,
        kept: false,
        drop_reason: 'below_min_score',
        selected_for_context: false,
        neighbor_expanded: false,
      },
    ],
    prompt_messages: null,
    answer: null,
    cited_source_numbers: [],
    timings: {
      embed_ms: 1,
      search_ms: 1,
      rerank_ms: 1,
      generate_ms: 1,
      total_ms: 4,
      condense_ms: 0,
    },
    error: 'The model timed out.',
    query_variants: ['leave days', 'annual leave'],
    request_id: 'req-9',
    usage: { prompt_tokens: 120, completion_tokens: 30 },
  };

  it('shows ids, the error alongside timings, the variants and the token count', () => {
    render(<TraceTab trace={detail} />);
    expect(screen.getByTestId('trace-ids')).toHaveTextContent('trace-full-id-123');
    expect(screen.getByTestId('trace-ids')).toHaveTextContent('req-9');
    expect(screen.getByTestId('trace-error')).toHaveTextContent('The model timed out.');
    expect(screen.getByTestId('trace-variants')).toHaveTextContent('annual leave');
    expect(screen.getByTestId('trace-usage')).toHaveTextContent('120 in');
  });

  it('says why a follow-up was not condensed', () => {
    render(<TraceTab trace={{ ...detail, condense_note: 'standalone' }} />);
    expect(screen.getByTestId('trace-condense-note')).toHaveTextContent('standalone');
    expect(screen.queryByTestId('trace-weak-matches')).toBeNull();
  });

  it('says when the answer came from weak matches', () => {
    render(<TraceTab trace={{ ...detail, weak_matches: true }} />);
    expect(screen.getByTestId('trace-weak-matches')).toHaveTextContent('closest ones');
  });

  it('opens a dropped candidate in the viewer', async () => {
    const onOpenSource = vi.fn();
    render(<RetrievalTab trace={detail} onOpenSource={onOpenSource} />);
    await userEvent.click(screen.getByTestId('retrieval-candidate-open'));
    expect(onOpenSource).toHaveBeenCalledWith('a.md', 'c1', undefined, undefined);
  });

  it('opens a candidate found in another workspace there', async () => {
    const onOpenSource = vi.fn();
    const spanning = {
      ...detail,
      candidates: detail.candidates.map((candidate) => ({ ...candidate, workspace: 'legal' })),
    };
    render(<RetrievalTab trace={spanning} onOpenSource={onOpenSource} />);
    await userEvent.click(screen.getByTestId('retrieval-candidate-open'));
    expect(onOpenSource).toHaveBeenCalledWith('a.md', 'c1', undefined, 'legal');
  });
});

describe('the trace tab', () => {
  it('shows the answer status and history left out of the prompt', () => {
    const trace: TraceDetailResponse = {
      trace_id: 't1',
      created_at: 1,
      question: 'q',
      mode: 'sync',
      status: 'ok',
      config: null,
      candidates: [],
      prompt_messages: null,
      answer: 'a',
      cited_source_numbers: [],
      timings: { embed_ms: 1, search_ms: 1, rerank_ms: 1, generate_ms: 1, total_ms: 4, condense_ms: 0 },
      error: null,
      answer_status: 'uncited',
      truncated: true,
      dropped_history_messages: 2,
    };
    render(<TraceTab trace={trace} />);
    expect(screen.getByTestId('trace-answer-status')).toHaveTextContent(
      'answer uncited · cut off at the token limit',
    );
    expect(screen.getByTestId('trace-dropped-history')).toHaveTextContent('2 of the earliest');
  });
});
