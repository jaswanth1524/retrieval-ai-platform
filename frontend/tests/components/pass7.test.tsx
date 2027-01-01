import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import ServerNotices from '../../src/components/ServerNotices';
import SummaryDialog from '../../src/components/SummaryDialog';
import TracesPanel from '../../src/components/TracesPanel';
import FeedbackPanel from '../../src/components/FeedbackPanel';
import DocumentCard from '../../src/components/corpus/DocumentCard';
import ServerActivity from '../../src/components/corpus/ServerActivity';
import TraceTab from '../../src/components/inspector/TraceTab';
import RetrievalTab from '../../src/components/inspector/RetrievalTab';
import type { DocCard } from '../../src/components/corpus/types';
import type { TraceDetailResponse } from '../../src/api/types';
import {
  CORPUS_REFRESH_MIN_INTERVAL_MS,
  useCorpusAutoRefresh,
} from '../../src/hooks/useCorpusAutoRefresh';
import { useServerHealth } from '../../src/hooks/useServerHealth';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe('useCorpusAutoRefresh', () => {
  it('re-lists when the tab comes back, at most once per interval, and after an outage', () => {
    vi.useFakeTimers();
    const refresh = vi.fn(async () => {});
    let visibility: DocumentVisibilityState = 'visible';
    vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
    const { rerender } = renderHook(
      ({ lost }: { lost: boolean }) => useCorpusAutoRefresh(true, lost, refresh),
      { initialProps: { lost: false } },
    );
    const show = () => {
      visibility = 'visible';
      document.dispatchEvent(new Event('visibilitychange'));
    };
    show();
    expect(refresh).not.toHaveBeenCalled(); // boot has just listed
    vi.advanceTimersByTime(CORPUS_REFRESH_MIN_INTERVAL_MS + 1);
    show();
    expect(refresh).toHaveBeenCalledTimes(1);
    show();
    expect(refresh).toHaveBeenCalledTimes(1);

    rerender({ lost: true });
    rerender({ lost: false });
    expect(refresh).toHaveBeenCalledTimes(2);
  });
});

describe('server health', () => {
  it('reports an index built for another setup, and a version change', async () => {
    vi.spyOn(api, 'readiness').mockResolvedValue({
      status: 'ok',
      qdrant: true,
      generation_provider: true,
      llm_provider: 'ollama',
      index_compatible: false,
      index_detail: 'tag differs',
      originals_kept: false,
    });
    vi.spyOn(api, 'health').mockResolvedValue({ status: 'ok', version: '0.1.0' });
    const { result } = renderHook(() => useServerHealth(true));
    await waitFor(() => expect(result.current.indexProblem).not.toBeNull());
    expect(result.current.indexProblem).toEqual({ detail: 'tag differs', originalsKept: false });
    expect(result.current.version).toBe('0.1.0');
    expect(result.current.updatedTo).toBeNull();
  });

  it('names only the way out that works with this server', () => {
    const { rerender } = render(
      <ServerNotices
        indexProblem={{ detail: 'tag differs', originalsKept: false }}
        updatedTo={null}
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('index-mismatch')).toHaveTextContent('tag differs');
    // The server's detail names the way out; a backup can't help without originals.
    expect(screen.getByTestId('index-mismatch')).not.toHaveTextContent('backup');
    rerender(
      <ServerNotices
        indexProblem={{ detail: 'tag differs', originalsKept: true }}
        updatedTo="0.2.0"
        onReload={vi.fn()}
      />,
    );
    expect(screen.getByTestId('index-mismatch')).toHaveTextContent('Restore documents from a backup');
    expect(screen.getByTestId('server-updated')).toHaveTextContent('0.2.0');
  });
});

describe('SummaryDialog', () => {
  it('runs with the focus typed, or a general summary when empty', async () => {
    const onRun = vi.fn();
    const { unmount } = render(
      <SummaryDialog filenames={['a.md']} onRun={onRun} onClose={vi.fn()} />,
    );
    await userEvent.type(screen.getByTestId('summary-focus-input'), 'deadlines{Enter}');
    expect(onRun).toHaveBeenLastCalledWith('deadlines');
    unmount();

    render(<SummaryDialog filenames={['a.md', 'b.md']} onRun={onRun} onClose={vi.fn()} />);
    expect(screen.getByRole('dialog', { name: 'Compare a.md and b.md' })).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('summary-run'));
    expect(onRun).toHaveBeenLastCalledWith(undefined);
  });
});

describe('TracesPanel and FeedbackPanel filters', () => {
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

  it('filters feedback by what was rated', async () => {
    const row = (id: string, kind: 'question' | 'summary', citation: number | null) => ({
      id,
      trace_id: null,
      question: `Q${id}`,
      answer_excerpt: '',
      cited_filenames: [],
      rating: 'down' as const,
      citation_source_number: citation,
      created_at: 1,
      kind,
    });
    render(
      <FeedbackPanel
        feedback={[row('1', 'question', null), row('2', 'summary', null), row('3', 'question', 2)]}
        error={null}
        onSelectTrace={vi.fn()}
      />,
    );
    await userEvent.selectOptions(screen.getByTestId('feedback-kind-filter'), 'citation');
    expect(screen.getByText('Q3')).toBeInTheDocument();
    expect(screen.queryByText('Q1')).toBeNull();
    await userEvent.selectOptions(screen.getByTestId('feedback-kind-filter'), 'summary');
    expect(screen.getByText('Q2')).toBeInTheDocument();
    expect(screen.queryByText('Q3')).toBeNull();
  });
});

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

describe('corpus panel additions', () => {
  const card: DocCard = {
    key: 'doc:policy.html',
    filename: 'policy.html',
    status: 'indexed',
    detail: '3 chunks',
    pct: 100,
    tags: [],
    sourceUrl: 'https://example.com/policy.html',
  };

  it('links a URL document to its source, refreshes it, and scopes a chat to it', async () => {
    const onRefresh = vi.fn();
    const onAskAbout = vi.fn();
    render(
      <DocumentCard
        card={card}
        readOnly={false}
        confirming={false}
        deleting={false}
        selectable={false}
        selected={false}
        onToggleSelect={vi.fn()}
        onAskDelete={vi.fn()}
        onCancelDelete={vi.fn()}
        onConfirmDelete={vi.fn()}
        onRefreshFromUrl={onRefresh}
        onAskAbout={onAskAbout}
      />,
    );
    const link = screen.getByTestId('corpus-source-link');
    expect(link).toHaveAttribute('href', 'https://example.com/policy.html');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(link).toHaveTextContent('example.com');
    await userEvent.click(screen.getByTestId('corpus-refresh-url'));
    expect(onRefresh).toHaveBeenCalledWith('policy.html');
    await userEvent.click(screen.getByTestId('corpus-ask-about'));
    expect(onAskAbout).toHaveBeenCalledWith(['policy.html']);
  });

  it('lists jobs this tab is not following and the watched folder, and starts a pass', async () => {
    vi.spyOn(api, 'listActiveJobs').mockResolvedValue({
      jobs: [
        {
          job_id: 'j1',
          filename: 'mine.pdf',
          state: 'embedding',
          chunks_total: 4,
          chunks_done: 1,
          error: null,
          result: null,
        },
        {
          job_id: 'j2',
          filename: 'watched.md',
          state: 'queued',
          chunks_total: 0,
          chunks_done: 0,
          error: null,
          result: null,
        },
      ],
    });
    const status = {
      folder: '/data/inbox',
      last_scan_at: null,
      files: 2,
      problems: [],
      deferred: [],
      retrying: [
        { filename: 'broken.pdf', attempts: 1, next_attempt_at: 0, error: 'Qdrant is down' },
      ],
      gave_up: [],
    };
    vi.spyOn(api, 'watchStatus').mockResolvedValue(status);
    const scan = vi.spyOn(api, 'watchScan').mockResolvedValue(status);
    render(
      <ServerActivity
        workspace=""
        followed={new Set(['mine.pdf'])}
        watchEnabled
        canScan
        onJobsFinished={vi.fn()}
      />,
    );
    expect(await screen.findByTestId('active-jobs')).toHaveTextContent('watched.md');
    expect(screen.getByTestId('active-jobs')).not.toHaveTextContent('mine.pdf');
    expect(await screen.findByTestId('watch-status')).toHaveTextContent('/data/inbox');
    expect(screen.getByTestId('watch-status')).toHaveTextContent('retrying broken.pdf');
    await act(async () => {
      await userEvent.click(screen.getByTestId('watch-scan'));
    });
    expect(scan).toHaveBeenCalled();
  });
});

describe('briefs', () => {
  it('offers a brief for three or more selected documents, up to the server limit', async () => {
    const { default: BulkBar } = await import('../../src/components/corpus/BulkBar');
    const onCompare = vi.fn();
    const props = { reindexable: [], onCompare, onClear: vi.fn(), maxBrief: 3 };
    const { rerender } = render(<BulkBar {...props} selected={['a', 'b', 'c']} />);
    await userEvent.click(screen.getByTestId('corpus-bulk-brief'));
    expect(onCompare).toHaveBeenCalledWith(['a', 'b', 'c']);
    rerender(<BulkBar {...props} selected={['a', 'b', 'c', 'd']} />);
    expect(screen.queryByTestId('corpus-bulk-brief')).toBeNull();
    rerender(<BulkBar {...props} selected={['a', 'b']} />);
    expect(screen.queryByTestId('corpus-bulk-brief')).toBeNull();
    expect(screen.getByTestId('corpus-bulk-compare')).toBeInTheDocument();
  });

  it('keeps a brief task on a saved turn', async () => {
    const { sanitizeTask } = await import('../../src/hooks/chatPersistence');
    expect(sanitizeTask({ mode: 'brief', filenames: ['a', 'b', 'c'] })).toEqual({
      mode: 'brief',
      filenames: ['a', 'b', 'c'],
    });
    expect(sanitizeTask({ mode: 'brief', filenames: ['a'] })).toBeNull();
  });
});
