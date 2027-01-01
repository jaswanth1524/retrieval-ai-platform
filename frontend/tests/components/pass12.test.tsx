import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { TraceDetailResponse } from '../../src/api/types';
import ServerNotices from '../../src/components/ServerNotices';
import TraceTab from '../../src/components/inspector/TraceTab';

describe('server notices', () => {
  it('say which service the server can no longer reach', () => {
    render(
      <ServerNotices
        indexProblem={null}
        servicesDown={['qdrant', 'llm']}
        llmProvider="ollama"
        updatedTo={null}
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('qdrant-down')).toHaveTextContent('vector store');
    expect(screen.getByTestId('llm-down')).toHaveTextContent('(ollama)');
  });

  it('say which model Ollama has yet to download, and how', () => {
    render(
      <ServerNotices
        indexProblem={null}
        missingModel="llama3.1:8b"
        updatedTo={null}
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('llm-missing')).toHaveTextContent('Ollama has no llama3.1:8b');
    expect(screen.getByTestId('llm-missing')).toHaveTextContent('ollama pull llama3.1:8b');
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
