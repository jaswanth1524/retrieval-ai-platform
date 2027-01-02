import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError } from '../../src/api/client';
import { useState } from 'react';
import Inspector, { type InspectorTab } from '../../src/components/Inspector';
import { clearTraceCache } from '../../src/hooks/useTrace';
import type { CitationResponse, TraceCandidateResponse, TraceDetailResponse } from '../../src/api/types';

const getTrace = vi.fn();
vi.mock('../../src/api/client', async () => {
  const actual = await vi.importActual<typeof import('../../src/api/client')>(
    '../../src/api/client',
  );
  return { ...actual, api: { getTrace: (...args: unknown[]) => getTrace(...args) } };
});

function makeSource(overrides: Partial<CitationResponse> = {}): CitationResponse {
  return {
    source_number: 1,
    filename: 'guide.md',
    page: 3,
    section: 'Setup',
    chunk_id: 'chunk-a',
    text: 'Run docker compose up to start Qdrant and the API.',
    ...overrides,
  };
}

function makeCandidate(overrides: Partial<TraceCandidateResponse> = {}): TraceCandidateResponse {
  return {
    point_id: 'p1',
    filename: 'guide.md',
    page: 3,
    section: 'Setup',
    chunk_id: 'chunk-a',
    retrieval_score: 0.5,
    rerank_score: 0.91,
    kept: true,
    drop_reason: null,
    selected_for_context: true,
    neighbor_expanded: false,
    ...overrides,
  };
}

function makeTrace(overrides: Partial<TraceDetailResponse> = {}): TraceDetailResponse {
  return {
    trace_id: '9f31c0aa',
    created_at: 0,
    question: 'How do I run it?',
    mode: 'stream',
    status: 'ok',
    config: null,
    candidates: [makeCandidate()],
    prompt_messages: null,
    answer: 'Run docker compose up [1].',
    cited_source_numbers: [1],
    timings: {
      embed_ms: 20,
      search_ms: 30,
      rerank_ms: 400,
      generate_ms: 1800,
      total_ms: 2310,
      condense_ms: 0,
      query_expansion_ms: 0,
      context_expansion_ms: 60,
    },
    error: null,
    ...overrides,
  };
}

function setup(props: Partial<Parameters<typeof Inspector>[0]> = {}) {
  const merged = {
    engineerMode: true,
    tab: 'sources' as const,
    onTabChange: vi.fn(),
    onClose: vi.fn(),
    sources: [makeSource()],
    traceId: 'trace-1',
    ...props,
  };
  render(<Inspector {...merged} />);
  return merged;
}

describe('Inspector', () => {
  beforeEach(() => {
    getTrace.mockReset();
    getTrace.mockResolvedValue(makeTrace());
    clearTraceCache();
  });

  it('shows only the Sources tab in reader mode', () => {
    setup({ engineerMode: false });

    expect(screen.getByTestId('inspector-tab-sources')).toBeInTheDocument();
    expect(screen.queryByTestId('inspector-tab-retrieval')).not.toBeInTheDocument();
    expect(screen.queryByTestId('inspector-tab-trace')).not.toBeInTheDocument();
  });

  it('adds Retrieval and Trace in engineer mode', () => {
    setup({ engineerMode: true });

    expect(screen.getByTestId('inspector-tab-retrieval')).toBeInTheDocument();
    expect(screen.getByTestId('inspector-tab-trace')).toBeInTheDocument();
  });

  it('falls back to Sources when leaving engineer mode on a hidden tab', () => {
    // Otherwise the panel is stranded on a tab its own tab bar no longer offers.
    const props = setup({ engineerMode: false, tab: 'trace' });

    expect(props.onTabChange).toHaveBeenCalledWith('sources');
    expect(screen.getByTestId('sources-tab')).toBeInTheDocument();
  });

  it('renders source cards with their rerank score once the trace loads', async () => {
    setup({ tab: 'sources' });

    expect(screen.getByTestId('sources-tab-card')).toHaveTextContent('guide.md');
    // The score comes from the trace candidate matched by chunk_id — citations carry none.
    expect(await screen.findByText('0.91')).toBeInTheDocument();
  });

  it('opens the source viewer when a source card is clicked', async () => {
    const onOpenSource = vi.fn();
    setup({ tab: 'sources', onOpenSource });

    await userEvent.click(screen.getByTestId('sources-tab-card'));

    expect(onOpenSource).toHaveBeenCalledWith('guide.md', 'chunk-a', undefined, undefined);
  });

  it('renders retrieval stat tiles and the candidate list', async () => {
    setup({ tab: 'retrieval' });

    expect(await screen.findByTestId('retrieval-tab')).toBeInTheDocument();
    expect(screen.getByText('2.31s')).toBeInTheDocument();
    expect(screen.getByText('1/1')).toBeInTheDocument();
    expect(screen.getByText('0.91')).toBeInTheDocument();
    expect(screen.getByTestId('retrieval-candidate')).toHaveTextContent('guide.md');
  });

  it('renders trace spans in pipeline order, skipping stages that did not run', async () => {
    setup({ tab: 'trace' });

    expect(await screen.findByTestId('trace-tab')).toBeInTheDocument();
    const spans = screen.getAllByTestId('trace-span');
    // condense and query expansion are 0ms here, so they are omitted rather than drawn
    // as zero-width bars. Context expansion sits AFTER rerank, not before embed.
    expect(spans.map((s) => s.textContent?.split('ms')[0])).toEqual([
      expect.stringContaining('embed'),
      expect.stringContaining('search'),
      expect.stringContaining('rerank'),
      expect.stringContaining('context expansion'),
      expect.stringContaining('generate'),
    ]);
  });

  it('labels drop reasons, including ones this client does not know', async () => {
    getTrace.mockResolvedValue(
      makeTrace({
        candidates: [
          makeCandidate({ point_id: 'p1', drop_reason: 'context_limit', selected_for_context: false }),
          makeCandidate({ point_id: 'p2', drop_reason: 'some_new_reason', kept: false }),
          makeCandidate({ point_id: 'p3' }),
        ],
      }),
    );
    setup({ tab: 'retrieval' });

    const rows = await screen.findAllByTestId('retrieval-candidate');
    expect(rows[0]).toHaveTextContent('beyond context limit');
    expect(rows[1]).toHaveTextContent('some new reason');
    // In words, not only in how the row is drawn.
    expect(rows[0]).toHaveTextContent('Not used');
    expect(rows[2]).not.toHaveTextContent('Not used');
  });

  it('draws the citation retry as its own span, so the bars add up to the total', async () => {
    getTrace.mockResolvedValue(
      makeTrace({
        citation_retry_used: true,
        timings: {
          embed_ms: 20,
          search_ms: 30,
          rerank_ms: 400,
          generate_ms: 1000,
          citation_retry_ms: 800,
          total_ms: 2250,
          condense_ms: 0,
        },
      }),
    );
    setup({ tab: 'trace' });

    expect(await screen.findByTestId('trace-tab')).toBeInTheDocument();
    const spans = screen.getAllByTestId('trace-span').map((span) => span.textContent ?? '');
    expect(spans.at(-2)).toContain('no citations, retried');
    expect(spans.at(-1)).toMatch(/^citation retry800ms/);
  });

  it('shows time to first token and time queued behind another rerank', async () => {
    getTrace.mockResolvedValue(
      makeTrace({
        timings: {
          embed_ms: 20,
          search_ms: 30,
          rerank_ms: 400,
          rerank_wait_ms: 150,
          generate_ms: 1000,
          first_token_ms: 900,
          total_ms: 1450,
          condense_ms: 0,
        },
      }),
    );
    setup({ tab: 'trace' });

    expect(await screen.findByTestId('trace-tab')).toHaveTextContent('first token 0.90s');
    const rerank = screen.getAllByTestId('trace-span').find((span) => span.textContent?.startsWith('rerank'));
    expect(rerank).toHaveTextContent('150ms queued');
  });

  it('degrades to an empty state when the trace was evicted', async () => {
    getTrace.mockRejectedValue(new ApiClientError('gone', 404));
    setup({ tab: 'trace' });

    expect(await screen.findByTestId('inspector-trace-unavailable')).toBeInTheDocument();
    expect(screen.queryByTestId('trace-tab')).not.toBeInTheDocument();
  });

  it('degrades to an empty state when the turn has no trace at all', async () => {
    // TRACE_ENABLED=false means the stream never carried a trace id.
    setup({ tab: 'retrieval', traceId: null });

    expect(await screen.findByTestId('inspector-trace-unavailable')).toBeInTheDocument();
    expect(getTrace).not.toHaveBeenCalled();
  });

  it('shows a pending state and fetches nothing while the turn is still streaming', () => {
    // Regression coverage for a real bug found via live Ollama generation: trace_id is
    // known (sent with the `sources` SSE event) well before generation finishes, but
    // the trace itself isn't written server-side until the terminal event. Fetching in
    // that gap 404s, and since traceId never changes across the gap, it would never
    // retry — permanently mislabeling a real trace as evicted.
    setup({ tab: 'retrieval', traceReady: false });

    expect(screen.getByTestId('inspector-trace-pending')).toBeInTheDocument();
    expect(getTrace).not.toHaveBeenCalled();
  });

  it('fetches once the turn finishes, using the same traceId that was already known', async () => {
    const { rerender } = render(
      <Inspector
        engineerMode
        tab="trace"
        onTabChange={vi.fn()}
        onClose={vi.fn()}
        sources={[makeSource()]}
        traceId="trace-1"
        traceReady={false}
      />,
    );
    expect(screen.getByTestId('inspector-trace-pending')).toBeInTheDocument();
    expect(getTrace).not.toHaveBeenCalled();

    rerender(
      <Inspector
        engineerMode
        tab="trace"
        onTabChange={vi.fn()}
        onClose={vi.fn()}
        sources={[makeSource()]}
        traceId="trace-1"
        traceReady
      />,
    );

    expect(await screen.findByTestId('trace-tab')).toBeInTheDocument();
    expect(getTrace).toHaveBeenCalledTimes(1);
  });

  it('still shows sources when the trace is unavailable', async () => {
    getTrace.mockRejectedValue(new ApiClientError('gone', 404));
    setup({ tab: 'sources' });

    // Sources come from the turn itself, so they must not depend on the trace.
    expect(screen.getByTestId('sources-tab-card')).toBeInTheDocument();
    await waitFor(() => expect(getTrace).toHaveBeenCalled());
    expect(screen.getByTestId('sources-tab-card')).toBeInTheDocument();
  });

  it('closes via the close button', async () => {
    const props = setup();

    await userEvent.click(screen.getByTestId('inspector-close'));

    expect(props.onClose).toHaveBeenCalled();
  });
});

describe('Inspector tabs keyboard', () => {
  beforeEach(() => {
    getTrace.mockReset();
    clearTraceCache();
  });

  function StatefulInspector({ overlay = false, onClose = vi.fn() }) {
    const [tab, setTab] = useState<InspectorTab>('sources');
    return (
      <Inspector
        engineerMode
        tab={tab}
        onTabChange={setTab}
        onClose={onClose}
        sources={[makeSource()]}
        traceId={null}
        overlay={overlay}
      />
    );
  }

  it('moves between tabs with the arrow keys and keeps one tab stop', async () => {
    render(<StatefulInspector />);
    const sources = screen.getByRole('tab', { name: 'sources' });
    expect(sources).toHaveAttribute('tabindex', '0');
    expect(screen.getByRole('tab', { name: 'trace' })).toHaveAttribute('tabindex', '-1');
    // The panel names the tab that labels it.
    expect(screen.getByRole('tabpanel')).toHaveAccessibleName('sources');

    sources.focus();
    await userEvent.keyboard('{ArrowRight}');
    expect(screen.getByRole('tab', { name: 'retrieval' })).toHaveFocus();
    expect(screen.getByRole('tab', { name: 'retrieval' })).toHaveAttribute('aria-selected', 'true');
    await userEvent.keyboard('{ArrowLeft}{ArrowLeft}');
    expect(screen.getByRole('tab', { name: 'trace' })).toHaveFocus();
    await userEvent.keyboard('{Home}');
    expect(sources).toHaveFocus();
  });

  it('is a modal dialog when shown as a narrow-screen overlay', async () => {
    const onClose = vi.fn();
    render(<StatefulInspector overlay onClose={onClose} />);

    expect(screen.getByRole('dialog', { name: 'Inspector' })).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('inspector-backdrop'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
