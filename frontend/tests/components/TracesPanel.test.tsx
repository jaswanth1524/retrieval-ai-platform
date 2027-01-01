import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import TracesPanel from '../../src/components/TracesPanel';
import type { TraceDetailResponse, TraceSummaryResponse } from '../../src/api/types';
import TraceTab from '../../src/components/inspector/TraceTab';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

function makeTrace(overrides: Partial<TraceSummaryResponse> = {}): TraceSummaryResponse {
  return {
    trace_id: 't1',
    created_at: Date.now() / 1000,
    question: 'liability cap acme msa',
    mode: 'sync',
    status: 'ok',
    llm_provider: 'ollama',
    total_ms: 2310,
    candidate_count: 24,
    kept_count: 8,
    ...overrides,
  };
}

describe('TracesPanel', () => {
  it('shows a loading message while traces is null', () => {
    render(<TracesPanel traces={null} error={null} onSelect={vi.fn()} />);
    expect(screen.getByText('Loading…')).toBeInTheDocument();
  });

  it('shows an empty state when there are no traces', () => {
    render(<TracesPanel traces={[]} error={null} onSelect={vi.fn()} />);
    expect(screen.getByText('No traces yet.')).toBeInTheDocument();
  });

  it('shows the error message when loading fails', () => {
    render(<TracesPanel traces={null} error="Could not load traces." onSelect={vi.fn()} />);
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load traces.');
  });

  it('renders a row per trace with latency colored by threshold', () => {
    const traces = [
      makeTrace({ trace_id: 'fast', total_ms: 1740 }),
      makeTrace({ trace_id: 'warn', total_ms: 4080 }),
      makeTrace({ trace_id: 'slow', total_ms: 9120 }),
    ];
    render(<TracesPanel traces={traces} error={null} onSelect={vi.fn()} />);

    const rows = screen.getAllByTestId('traces-panel-row');
    expect(rows).toHaveLength(3);
    expect(rows[0].querySelector('.traces-panel__latency--good')).not.toBeNull();
    expect(rows[1].querySelector('.traces-panel__latency--warn')).not.toBeNull();
    expect(rows[2].querySelector('.traces-panel__latency--bad')).not.toBeNull();
  });

  it('fires onSelect with the trace id when a row is clicked', async () => {
    const onSelect = vi.fn();
    render(<TracesPanel traces={[makeTrace({ trace_id: 'abc123' })]} error={null} onSelect={onSelect} />);

    await userEvent.click(screen.getByTestId('traces-panel-row'));
    expect(onSelect).toHaveBeenCalledWith('abc123');
  });

  it('flags traces that errored or found no context', () => {
    render(
      <TracesPanel
        traces={[
          makeTrace({ trace_id: 'a', status: 'ok' }),
          makeTrace({ trace_id: 'b', status: 'error' }),
          makeTrace({ trace_id: 'c', status: 'insufficient_context' }),
        ]}
        error={null}
        onSelect={vi.fn()}
      />,
    );

    expect(screen.getAllByTestId('traces-panel-status').map((node) => node.textContent)).toEqual([
      'error',
      'no context',
    ]);
  });
});

describe('its filters', () => {
  const trace = (id: string, question: string, status: 'ok' | 'error') => ({
    trace_id: id,
    created_at: 1,
    question,
    mode: 'stream' as const,
    status,
    llm_provider: 'ollama',
    total_ms: 1000,
    candidate_count: 1,
    kept_count: 1,
  });

  it('filters traces by question text and by trouble', async () => {
    render(
      <TracesPanel
        traces={[trace('1', 'leave policy', 'ok'), trace('2', 'expense limit', 'error')]}
        error={null}
        onSelect={vi.fn()}
      />,
    );
    await userEvent.type(screen.getByTestId('traces-filter'), 'leave');
    expect(screen.getAllByTestId('traces-panel-row')).toHaveLength(1);
    await userEvent.clear(screen.getByTestId('traces-filter'));
    await userEvent.click(screen.getByTestId('traces-problems-only'));
    expect(screen.getAllByTestId('traces-panel-row')).toHaveLength(1);
    expect(screen.getByTestId('traces-panel-row')).toHaveTextContent('expense limit');
  });
});

describe('its answer filter', () => {
  const trace = (id: string, answerStatus: string): TraceSummaryResponse => ({
    trace_id: id,
    created_at: 1,
    question: `question ${id}`,
    mode: 'stream',
    status: 'ok',
    llm_provider: 'ollama',
    total_ms: 1000,
    candidate_count: 1,
    kept_count: 1,
    answer_status: answerStatus,
    top_rerank_score: 0.42,
  });

  it('asks for traces answered one way, and marks uncited ones', async () => {
    const onAnswerFilter = vi.fn();
    render(
      <TracesPanel
        traces={[trace('a', 'answered'), trace('u', 'uncited')]}
        error={null}
        onSelect={vi.fn()}
        onAnswerFilter={onAnswerFilter}
      />,
    );
    expect(screen.getAllByTestId('traces-panel-status')).toHaveLength(1);
    expect(screen.getAllByText('0.42')).toHaveLength(2);
    await userEvent.selectOptions(screen.getByTestId('traces-answer-filter'), 'unanswered');
    expect(onAnswerFilter).toHaveBeenCalledWith('unanswered');
  });
});

describe('TracesPanel export', () => {
  it('offers the JSON Lines download', async () => {
    const onExport = vi.fn();
    render(
      <TracesPanel
        traces={[
          {
            trace_id: 't',
            created_at: 1,
            question: 'q',
            mode: 'sync',
            status: 'ok',
            llm_provider: 'ollama',
            total_ms: 10,
            candidate_count: 1,
            kept_count: 1,
          },
        ]}
        error={null}
        onSelect={vi.fn()}
        onExport={onExport}
      />,
    );
    await userEvent.click(screen.getByTestId('traces-export'));
    expect(onExport).toHaveBeenCalled();
  });
});

describe('traces', () => {
  const summary = (id: string): TraceSummaryResponse => ({
    trace_id: id, created_at: 1, question: `Question ${id}`, mode: 'sync', status: 'ok',
    llm_provider: 'ollama', total_ms: 10, candidate_count: 1, kept_count: 1,
  });
  const detail = (id: string): TraceDetailResponse => ({
    trace_id: id, created_at: 1, question: 'q', mode: 'sync', status: 'ok', config: null, candidates: [],
    prompt_messages: null, answer: 'a', cited_source_numbers: [], error: null,
    timings: { embed_ms: 1, search_ms: 1, rerank_ms: 1, generate_ms: 1, total_ms: 4, condense_ms: 0 },
  });

  it('with two picked the button stops comparing, and a third pick starts a new pair', async () => {
    vi.spyOn(api, 'getTrace').mockImplementation(async (id) => detail(id));
    render(<TracesPanel traces={['a', 'b', 'c'].map(summary)} error={null} onSelect={vi.fn()} />);
    const button = screen.getByTestId('traces-compare');
    const rows = screen.getAllByTestId('traces-panel-row');
    await userEvent.click(button);
    expect(button).toHaveTextContent('pick two…');
    await userEvent.click(rows[0]);
    expect(button).toHaveTextContent('pick one more…');
    await userEvent.click(rows[1]);
    expect(button).toHaveTextContent('stop comparing');

    await userEvent.click(rows[2]);
    expect(rows.map((row) => row.getAttribute('aria-pressed'))).toEqual(['false', 'false', 'true']);
    expect(button).toHaveTextContent('pick one more…');
  });

  it('a trace id can be copied over plain HTTP, and "copied" is that trace’s own', async () => {
    const clipboard = Object.getOwnPropertyDescriptor(navigator, 'clipboard');
    const execCommand = document.execCommand;
    const copied: string[] = [];
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
    document.execCommand = () => {
      copied.push(document.querySelector<HTMLTextAreaElement>('textarea[readonly]')!.value);
      return true;
    };
    try {
      const { rerender } = render(<TraceTab trace={detail('trace-1')} />);
      fireEvent.click(screen.getByTestId('trace-copy-id'));
      await waitFor(() => expect(screen.getByTestId('trace-copy-id')).toHaveTextContent('copied'));
      expect(copied).toEqual(['trace-1']);
      rerender(<TraceTab trace={detail('trace-2')} />);
      expect(screen.getByTestId('trace-copy-id')).toHaveTextContent(/^copy$/);
    } finally {
      if (clipboard) Object.defineProperty(navigator, 'clipboard', clipboard);
      else delete (navigator as { clipboard?: unknown }).clipboard;
      document.execCommand = execCommand;
    }
  });
});

describe('a list that could not be read', () => {
  it('offer a retry, and the traces filter stays', async () => {
    const retry = vi.fn();
    render(
      <TracesPanel
        traces={null}
        error="Could not load traces."
        onSelect={() => undefined}
        onAnswerFilter={() => undefined}
        onRetry={retry}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load traces.');
    expect(screen.getByTestId('traces-answer-filter')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('panel-retry'));
    expect(retry).toHaveBeenCalledTimes(1);
  });
});
