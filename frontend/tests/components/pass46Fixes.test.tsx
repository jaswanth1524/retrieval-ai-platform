import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import type { BatchJobResponse, ExtractionResponse, TraceDetailResponse, TraceSummaryResponse } from '../../src/api/types';
import BatchDialog from '../../src/components/BatchDialog';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import ChatThread from '../../src/components/ChatThread';
import CollectedPanel from '../../src/components/CollectedPanel';
import Composer from '../../src/components/Composer';
import ConversationList from '../../src/components/ConversationList';
import SearchPanel from '../../src/components/SearchPanel';
import TracesPanel from '../../src/components/TracesPanel';
import ExtractionDialog from '../../src/components/corpus/ExtractionDialog';
import ServerActivity, { ACTIVE_JOBS_POLL_MS } from '../../src/components/corpus/ServerActivity';
import TraceTab from '../../src/components/inspector/TraceTab';
import Backups from '../../src/components/settings/admin/Backups';
import { BACKGROUND_IMPORT_STARTED_EVENT } from '../../src/utils/zipOptions';
import { IMPORT_RUNNING_POLL_MS } from '../../src/components/corpus/useImportPolling';
import { writeDraft } from '../../src/utils/drafts';
import { noLongerHolds, recheckSummary } from '../../src/utils/savedCheck';
import { MAX_QUESTION_CHARS } from '../../src/utils/limits';

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.clear();
});

/** Let what is pending answer, ``ms`` later. */
const pass = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));
const answer = (extra: Partial<ChatTurn> = {}): ChatTurn => ({
  id: 'a',
  role: 'assistant',
  content: 'Ten days.',
  sources: [],
  timestamp: 0,
  timings: null,
  traceId: null,
  ...extra,
});

describe('pass 46: "Why this answer?"', () => {
  const shown = (props: Partial<Parameters<typeof ChatMessage>[0]>) => {
    render(<ChatMessage turn={answer()} engineerMode={false} onRetry={vi.fn()} regenerateQuestion="Q?" {...props} />);
    return screen.getByTestId('chat-message-why');
  };

  it('says a summary read the documents it was asked to', () => {
    const why = shown({ regenerateTask: { mode: 'summarize', filenames: ['a.pdf'] } });
    expect(why).toHaveTextContent('It read the documents it was asked to summarize.');
    expect(why).not.toHaveTextContent('all your documents');
  });

  it('says an answer from picked passages read only those', () => {
    const why = shown({ regenerateNarrowing: { chunk_ids: ['c1'] }, turn: answer({ scoped: true }) });
    expect(why).toHaveTextContent('It read only the passages you picked.');
    expect(why).not.toHaveTextContent('documents selected');
  });

  it('still says where an ordinary question looked', () => {
    // Leaving a passage out isn't picking some.
    expect(shown({ regenerateNarrowing: { exclude_chunk_ids: ['c1'] } })).toHaveTextContent(
      'It looked in all your documents.',
    );
  });
});

describe('pass 46: a failed poll of the server’s activity', () => {
  const job = { job_id: 'j1', filename: 'big.pdf', state: 'embedding', chunks_done: 1, chunks_total: 4 };
  const page = { id: 's1', url: 'https://docs.example.com/sitemap.xml', state: 'running', total: 9, done: 2, queued: 2, unchanged: 0 };
  const zip = { id: 'i1', kind: 'archive', name: 'papers.zip', state: 'running', queued: 3, started_at: 1 };
  const down = new ApiClientError('Bad gateway', 502);

  function setup() {
    vi.useFakeTimers();
    const jobs = vi.spyOn(api, 'listActiveJobs').mockResolvedValue({ jobs: [job] } as never);
    const pages = vi.spyOn(api, 'listSitemapImports').mockResolvedValue({ imports: [page] } as never);
    const zips = vi.spyOn(api, 'listBackgroundImports').mockResolvedValue({ imports: [zip] } as never);
    const onJobsFinished = vi.fn();
    render(
      <ServerActivity
        workspace=""
        followed={new Set()}
        watchEnabled={false}
        canScan
        onJobsFinished={onJobsFinished}
      />,
    );
    return { jobs, pages, zips, onJobsFinished };
  }

  it('keeps the running jobs shown, and still notices one that finished meanwhile', async () => {
    const { jobs, onJobsFinished } = setup();
    await pass();
    expect(screen.getByTestId('active-jobs')).toHaveTextContent('big.pdf');

    jobs.mockRejectedValueOnce(down).mockResolvedValue({ jobs: [] } as never);
    await pass(ACTIVE_JOBS_POLL_MS);
    expect(screen.getByTestId('active-jobs')).toHaveTextContent('big.pdf');
    expect(onJobsFinished).not.toHaveBeenCalled();

    // At the fast interval still: the job ended, so the document list is read again.
    await pass(ACTIVE_JOBS_POLL_MS);
    expect(onJobsFinished).toHaveBeenCalledOnce();
    expect(screen.queryByTestId('active-jobs')).not.toBeInTheDocument();
  });

  it('keeps imports shown and polled fast', async () => {
    const { pages, zips } = setup();
    await pass();
    pages.mockRejectedValueOnce(down).mockResolvedValue({ imports: [{ ...page, done: 5 }] } as never);
    zips.mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValue({
      imports: [{ ...zip, queued: 7 }],
    } as never);

    await pass(IMPORT_RUNNING_POLL_MS);
    expect(screen.getByTestId('sitemap-import')).toHaveTextContent('2 of 9');
    expect(screen.getByTestId('background-import')).toHaveTextContent('3 queued');

    await pass(IMPORT_RUNNING_POLL_MS);
    expect(screen.getByTestId('sitemap-import')).toHaveTextContent('5 of 9');
    expect(screen.getByTestId('background-import')).toHaveTextContent('7 queued');
  });

  it('reads imports once per turn after one is started here mid-read', async () => {
    const { zips } = setup();
    await pass();
    // The read under way ends after the one the new import asked for: each went on with
    // its own timer.
    let slow!: (value: unknown) => void;
    zips.mockReturnValueOnce(new Promise((resolve) => (slow = resolve)) as never);
    await pass(IMPORT_RUNNING_POLL_MS);
    window.dispatchEvent(new Event(BACKGROUND_IMPORT_STARTED_EVENT));
    await pass();
    slow({ imports: [zip] });
    await pass();
    const before = zips.mock.calls.length;
    await pass(IMPORT_RUNNING_POLL_MS);
    expect(zips.mock.calls.length - before).toBe(1);
  });

  it('clears them for a refused key or an older server', async () => {
    const { jobs, pages, zips } = setup();
    await pass();
    jobs.mockRejectedValue(new ApiClientError('No key', 401));
    pages.mockRejectedValue(new ApiClientError('Not found', 404));
    zips.mockRejectedValue(new ApiClientError('Not found', 404));
    await pass(ACTIVE_JOBS_POLL_MS);
    for (const id of ['active-jobs', 'sitemap-imports', 'background-imports']) {
      expect(screen.queryByTestId(id)).not.toBeInTheDocument();
    }
  });
});

describe('pass 46: selecting conversations found by a search', () => {
  it('"All" leaves out the open one, listed though it doesn’t match', async () => {
    const onDeleteMany = vi.fn();
    render(
      <ConversationList
        conversations={[
          { id: 'c1', title: 'Budget', updatedAt: 3, turnCount: 2 },
          { id: 'c2', title: 'Leave rules', updatedAt: 2, turnCount: 2 },
          { id: 'c3', title: 'Leave dates', updatedAt: 1, turnCount: 2 },
          // Enough of them for the search box to be offered.
          ...Array.from({ length: 8 }, (_, i) => ({ id: `d${i}`, title: `Notes ${i}`, updatedAt: 0, turnCount: 2 })),
        ]}
        activeId="c1"
        onSwitch={vi.fn()}
        onRename={vi.fn()}
        onDelete={vi.fn()}
        onDeleteMany={onDeleteMany}
      />,
    );
    await userEvent.type(screen.getByTestId('conversation-search'), 'leave');
    await waitFor(() => expect(screen.getAllByTestId('conversation-item')).toHaveLength(3));
    await userEvent.click(screen.getByTestId('conversation-select-mode'));
    await userEvent.click(screen.getByTestId('conversation-select-all'));
    expect(screen.getByText('2 selected')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('conversation-bulk-delete'));
    await userEvent.click(screen.getByTestId('conversation-bulk-delete-confirm'));
    expect(onDeleteMany).toHaveBeenCalledWith(['c2', 'c3']);
  });
});

describe('pass 46: a passage search that fails', () => {
  it('drops the last one’s picks, weak note and explanation with its results', async () => {
    vi.spyOn(api, 'searchPassages')
      .mockResolvedValueOnce({
        results: [
          { rank: 1, filename: 'a.md', page: 1, section: 'S', chunk_id: 'c1', chunk_ordinal: 0, text: 'T', retrieval_score: 0.1, rerank_score: 0.1 },
        ],
        weak_matches: true,
        explanation: { target: 'any passage of a.md', outcome: 'kept', message: 'It was found.' },
        timings: {},
      } as never)
      .mockRejectedValueOnce(new ApiClientError('Search failed on the server.', 500));
    render(
      <SearchPanel
        filenames={[]}
        tags={[]}
        resetKey={0}
        onOpenSource={vi.fn()}
        onAuthFailure={() => false}
        onAskAboutPassages={vi.fn()}
        onCollect={vi.fn()}
      />,
    );
    await userEvent.type(screen.getByTestId('search-input'), 'leave');
    await userEvent.click(screen.getByTestId('search-submit'));
    await userEvent.click(await screen.findByTestId('search-pick'));
    expect(screen.getByText('1 passage picked')).toBeInTheDocument();
    expect(document.body.textContent).toContain('any passage of a.md');

    await userEvent.click(screen.getByTestId('search-submit'));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.queryByText('1 passage picked')).not.toBeInTheDocument();
    expect(document.body.textContent).not.toContain('any passage of a.md');
  });
});

describe('pass 46: the "Latest" button', () => {
  it('goes once the reader is back at the very bottom', () => {
    const turns = [answer({ id: 'q', role: 'user', content: 'Q?' }), answer()];
    const { rerender } = render(<ChatThread turns={turns} pending={false} engineerMode={false} />);
    const thread = screen.getByTestId('chat-thread');
    // Laid out and clamped as a browser does: 2000 px of answers in a 500 px thread.
    let top = 0;
    Object.defineProperties(thread, {
      scrollHeight: { value: 2000 },
      clientHeight: { value: 500 },
      scrollTop: { get: () => top, set: (value: number) => {
          top = Math.min(value, 1500);
        } },
    });
    const scrollTo = (value: number) => {
      thread.scrollTop = value;
      fireEvent.scroll(thread);
    };
    const latest = () => screen.queryByRole('button', { name: /latest/i });
    rerender(<ChatThread turns={[...turns]} pending={false} engineerMode={false} />);
    expect(top).toBe(1500); // the thread put itself there

    scrollTo(1500);
    scrollTo(600);
    expect(latest()).toBeInTheDocument();
    scrollTo(1500);
    expect(latest()).not.toBeInTheDocument();
  });
});

describe('pass 46: "Back up now"', () => {
  const listing = (...names: string[]) =>
    ({ backups: names.map((name) => ({ name, created_at: 1, size: 10, verified: null })), interval_hours: 24, keep: 3 }) as never;
  const OLD = 'docrag-20261101-000000.zip';
  const NEW = 'docrag-20261102-000000.zip';
  const WRITING = 'A backup is being written…';

  async function setup() {
    vi.useFakeTimers();
    const list = vi.spyOn(api, 'listBackups').mockResolvedValue(listing(OLD));
    vi.spyOn(api, 'runBackup').mockResolvedValue(undefined as never);
    render(<Backups />);
    await pass();
    fireEvent.click(screen.getByTestId('backups-run'));
    await pass();
    expect(screen.getByRole('status')).toHaveTextContent(WRITING);
    return list;
  }

  it('is still followed after a failed read of the list', async () => {
    const list = await setup();
    list.mockRejectedValueOnce(new ApiClientError('Bad gateway', 502)).mockResolvedValue(listing(OLD, NEW));
    await pass(5_000);
    expect(screen.getByRole('status')).toHaveTextContent(WRITING);
    await pass(5_000);
    expect(screen.getByRole('status')).toHaveTextContent('The backup is written.');
  });

  it.each([
    ['a slow backup', () => Promise.resolve(listing(OLD))],
    ['a list that can’t be read', () => Promise.reject(new ApiClientError('Bad gateway', 502))],
  ])('says to look again when it gives up: %s', async (_name, reply) => {
    const list = await setup();
    list.mockImplementation(reply);
    await pass(60_000);
    expect(screen.getByRole('status')).toHaveTextContent(
      'The backup isn’t listed yet. Press Refresh to look again.',
    );
    // Refresh, once it is there, doesn't leave that sentence beside it.
    list.mockResolvedValue(listing(OLD, NEW));
    fireEvent.click(screen.getByTestId('backups-refresh'));
    await pass();
    expect(screen.queryByText(/isn’t listed yet/)).not.toBeInTheDocument();
  });
});

describe('pass 46: messages that outlived what they were about', () => {
  const composer = (extra: Partial<Parameters<typeof Composer>[0]> = {}) => (
    <Composer
      onSubmit={vi.fn()}
      disabled={false}
      pending={false}
      onCancel={vi.fn()}
      scopeLabel="All"
      indexedFilenames={['a.md']}
      selectedFilenames={[]}
      onSelectedFilenamesChange={vi.fn()}
      config={null}
      provider="ollama"
      onProviderChange={vi.fn()}
      providerLabel="m"
      {...extra}
    />
  );
  const pasteTooMuch = async () => {
    screen.getByTestId('question-textarea').focus();
    await userEvent.paste('x'.repeat(MAX_QUESTION_CHARS + 5));
    expect(screen.getByTestId('question-length-note')).toBeInTheDocument();
  };

  it('"Pasted text was cut" goes once the question is sent', async () => {
    render(composer());
    await pasteTooMuch();
    await userEvent.keyboard('{Enter}');
    expect(screen.getByTestId('question-textarea')).toHaveValue('');
    expect(screen.queryByTestId('question-length-note')).not.toBeInTheDocument();
  });

  it('and in another conversation', async () => {
    writeDraft('two', 'short');
    const { rerender } = render(composer({ draftKey: 'one' }));
    await pasteTooMuch();
    rerender(composer({ draftKey: 'two' }));
    expect(screen.getByTestId('question-textarea')).toHaveValue('short');
    expect(screen.queryByTestId('question-length-note')).not.toBeInTheDocument();
  });

  it('"New batch" starts without the last batch’s error', async () => {
    vi.useFakeTimers();
    const running: BatchJobResponse = {
      batch_id: 'b1',
      state: 'running',
      total: 2,
      done: 1,
      created_at: 1,
      answers: [{ question: 'a?', answer: { answer: 'Alpha.', sources: [] } }],
    };
    vi.spyOn(api, 'batch')
      .mockResolvedValueOnce(running)
      .mockRejectedValue(new ApiClientError('No such batch', 404));
    render(<BatchDialog onClose={vi.fn()} resumeBatchId="b1" />);
    await pass();
    await pass(2_000);
    expect(screen.getByRole('alert')).toHaveTextContent('No such batch');
    fireEvent.click(screen.getByTestId('batch-new'));
    expect(screen.getByTestId('batch-questions')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

describe('pass 46: following a job until it ends', () => {
  const batch: BatchJobResponse = { batch_id: 'b1', state: 'running', total: 2, done: 1, created_at: 1, answers: [] };
  const extraction: ExtractionResponse = {
    extraction_id: 'x1', state: 'running', fields: ['value'], total: 2, done: 1, rows: [], created_at: 1,
  };
  const dialogs = [
    {
      name: 'the question batch',
      every: 2_000,
      poll: () => vi.spyOn(api, 'batch').mockResolvedValue(batch),
      done: { ...batch, state: 'done', done: 2 },
      open: (onStarted: () => void) => <BatchDialog onClose={vi.fn()} resumeBatchId="b1" onStarted={onStarted} />,
      progress: 'batch-progress',
      resume: 'batch-resume',
      stop: 'batch-cancel',
      again: 'batch-new',
      form: 'batch-questions',
    },
    {
      name: 'the extraction',
      every: 1_500,
      poll: () => vi.spyOn(api, 'extraction').mockResolvedValue(extraction),
      done: { ...extraction, state: 'done', done: 2 },
      open: (onStarted: () => void) => (
        <ExtractionDialog filenames={['a.pdf']} onClose={vi.fn()} resumeId="x1" onStarted={onStarted} />
      ),
      progress: 'extraction-progress',
      resume: 'extraction-resume',
      stop: 'extraction-stop',
      again: 'extraction-new',
      form: 'extraction-fields',
    },
  ];

  it.each(dialogs)('$name: polls at its own pace, and stops at the end', async (dialog) => {
    vi.useFakeTimers();
    const poll = dialog.poll();
    render(dialog.open(vi.fn()));
    await pass();
    expect(poll).toHaveBeenCalledTimes(1);
    await pass(dialog.every - 1);
    expect(poll).toHaveBeenCalledTimes(1);
    await pass(1);
    expect(poll).toHaveBeenCalledTimes(2);
    poll.mockResolvedValue(dialog.done as never);
    await pass(dialog.every);
    expect(screen.getByTestId(dialog.progress)).toHaveTextContent('2 of 2');
    await pass(60_000);
    expect(poll).toHaveBeenCalledTimes(3);
  });

  it.each(dialogs)('$name: backs off, gives up after five, and resumes', async (dialog) => {
    vi.useFakeTimers();
    const poll = dialog.poll();
    render(dialog.open(vi.fn()));
    await pass();
    poll.mockRejectedValue(new ApiClientError('Busy', 503));
    await pass(dialog.every);
    expect(poll).toHaveBeenCalledTimes(2);
    await pass(dialog.every * 2 - 1);
    expect(poll).toHaveBeenCalledTimes(2);
    await pass(1);
    expect(poll).toHaveBeenCalledTimes(3);
    await pass(dialog.every * (4 + 8 + 16));
    expect(poll).toHaveBeenCalledTimes(6);
    expect(screen.getByRole('alert')).toHaveTextContent('Busy');
    await pass(120_000);
    expect(poll).toHaveBeenCalledTimes(6);

    poll.mockResolvedValue(dialog.done as never);
    fireEvent.click(screen.getByTestId(dialog.resume));
    await pass();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByTestId(dialog.progress)).toHaveTextContent('2 of 2');
  });

  it.each(dialogs)('$name: gone from the server, what it showed stays and isn’t resumed', async (dialog) => {
    vi.useFakeTimers();
    const poll = dialog.poll();
    const onStarted = vi.fn();
    render(dialog.open(onStarted));
    await pass();
    poll.mockRejectedValue(new ApiClientError('No such job', 404));
    await pass(dialog.every);
    expect(onStarted).toHaveBeenCalledWith(null);
    expect(screen.getByRole('alert')).toHaveTextContent('No such job');
    expect(screen.queryByTestId(dialog.stop)).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId(dialog.again));
    expect(screen.getByTestId(dialog.form)).toBeInTheDocument();
    await pass(60_000);
    expect(poll).toHaveBeenCalledTimes(2);
  });

  it.each(dialogs)('$name: nothing is read once it is closed', async (dialog) => {
    vi.useFakeTimers();
    const poll = dialog.poll();
    const { unmount } = render(dialog.open(vi.fn()));
    await pass();
    unmount();
    await pass(60_000);
    expect(poll).toHaveBeenCalledTimes(1);
  });
});

describe('pass 46: traces', () => {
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

it('pass 46: emptying the basket is asked in the panel’s own colours', async () => {
  render(
    <CollectedPanel
      quotes={[]}
      basket={[{ chunkId: 'c', filename: 'a.md', page: 1, section: 'S', snippet: 'T', workspace: '', addedAt: 1 }]}
      workspace=""
      onOpenPassage={vi.fn()}
      onRemoveQuote={vi.fn()}
      onRemovePassages={vi.fn()}
      onClearBasket={vi.fn()}
      onAskAbout={vi.fn()}
      onScopeTo={vi.fn()}
    />,
  );
  await userEvent.click(screen.getByTestId('basket-clear'));
  expect(screen.getByText('Empty the basket?').parentElement).toHaveClass('confirm-inline--rail');
});

it('pass 46: an answer in another language than its passages is said to be uncompared', () => {
  const recheck = (state: string, still_holds: boolean) => ({
    sources: [{ source_number: 1, filename: 'a.md', chunk_id: 'c', state }],
    sentences: [{ sentence: 'Zwei Wochen.', status: 'other_language' }],
    still_holds,
  });
  expect(noLongerHolds(recheck('unchanged', true))).toBe(false);
  expect(recheckSummary(recheck('unchanged', true))).toMatch(/^Its passages haven’t changed\. It is in another/);
  // Its passage changed, and whether the answer still says it can't be told.
  expect(noLongerHolds(recheck('changed', false))).toBe(true);
  expect(recheckSummary(recheck('changed', false))).toBe(
    'Check it: 1 cited passage changed, it is in another language than its passages, so only its figures were compared.',
  );
});
