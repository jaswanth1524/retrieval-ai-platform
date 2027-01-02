import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import ServerActivity, { ACTIVE_JOBS_POLL_MS } from '../../src/components/corpus/ServerActivity';
import { BACKGROUND_IMPORT_STARTED_EVENT } from '../../src/utils/zipOptions';
import { IMPORT_RUNNING_POLL_MS } from '../../src/components/corpus/useImportPolling';

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.clear();
});

/** Let what is pending answer, ``ms`` later. */
const pass = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

describe('a failed poll of the server’s activity', () => {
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

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('server activity', () => {
  afterEach(() => setVisibility('visible'));

  it('lists recent failures without a watched folder', async () => {
    vi.spyOn(api, 'listActiveJobs').mockResolvedValue({ jobs: [] });
    render(
      <ServerActivity workspace="" followed={new Set()} watchEnabled={false} canScan onJobsFinished={vi.fn()} />,
    );
    expect(await screen.findByText('Recent failures')).toBeInTheDocument();
  });

  it('polls nothing while the tab is hidden, and at once when it is shown', async () => {
    const jobs = vi.spyOn(api, 'listActiveJobs').mockResolvedValue({ jobs: [] });
    const watch = vi.spyOn(api, 'watchStatus').mockResolvedValue({
      folder: '/inbox',
      last_scan_at: null,
      files: 0,
      problems: [],
      deferred: [],
      retrying: [],
      gave_up: [],
    });
    setVisibility('hidden');
    render(
      <ServerActivity workspace="" followed={new Set()} watchEnabled canScan={false} onJobsFinished={vi.fn()} />,
    );
    await act(async () => {});
    expect(jobs).not.toHaveBeenCalled();
    const watchReads = watch.mock.calls.length;

    await act(async () => setVisibility('visible'));
    expect(jobs).toHaveBeenCalledTimes(1);
    expect(watch.mock.calls.length).toBeGreaterThan(watchReads);
  });

  it('retries a failed job the server can run again, and lists finished ones on request', async () => {
    vi.spyOn(api, 'listActiveJobs').mockResolvedValue({ jobs: [] });
    const finished = vi.spyOn(api, 'listFinishedJobs').mockResolvedValue({
      jobs: [
        { job_id: 'u', filename: 'page.html', state: 'failed', error: 'timed out', retryable: true } as never,
        { job_id: 'p', filename: 'upload.pdf', state: 'failed', error: 'bad', retryable: false } as never,
      ],
    });
    const retry = vi
      .spyOn(api, 'retryDocumentJob')
      .mockResolvedValue({ job_id: 'n', filename: 'page.html', state: 'queued' });
    render(
      <ServerActivity workspace="" followed={new Set()} watchEnabled={false} canScan onJobsFinished={vi.fn()} />,
    );
    const details = (await screen.findByText('Recent failures')).closest('details')!;
    await act(async () => {
      details.open = true;
      fireEvent(details, new Event('toggle'));
    });
    await screen.findAllByTestId('finished-job-retry');
    // jsdom fires its own toggle event for the opened details: let that read settle.
    await act(async () => {});
    const buttons = await screen.findAllByTestId('finished-job-retry');
    expect(buttons).toHaveLength(1);
    await userEvent.click(buttons[0]);
    expect(retry).toHaveBeenCalledWith('u', undefined, '');

    await userEvent.click(screen.getByTestId('finished-show-all'));
    expect(finished).toHaveBeenLastCalledWith(false, undefined, '');
    expect(screen.getByText('Recent jobs')).toBeInTheDocument();
  });
});

describe('jobs from elsewhere', () => {
  it('shows skipped files, cancels a job from elsewhere and lists recent failures', async () => {
    vi.spyOn(api, 'listActiveJobs').mockResolvedValue({
      jobs: [
        {
          job_id: 'j1',
          filename: 'watched.md',
          state: 'embedding',
          chunks_total: 4,
          chunks_done: 1,
          error: null,
          result: null,
        } as never,
      ],
    });
    vi.spyOn(api, 'watchStatus').mockResolvedValue({
      folder: '/inbox',
      last_scan_at: null,
      files: 3,
      problems: ['/inbox/link.pdf: not a regular file'],
      deferred: ['big.pdf'],
      retrying: [],
      gave_up: [],
      held_deletions: ['kept.pdf'],
      held_reason: 'share is empty',
    });
    const cancel = vi
      .spyOn(api, 'cancelDocumentJob')
      .mockRejectedValue(new ApiClientError('It has started writing; it has to finish.', 409));
    vi.spyOn(api, 'listFinishedJobs').mockResolvedValue({
      jobs: [{ job_id: 'j0', filename: 'broken.pdf', state: 'failed', error: 'Unreadable PDF.' } as never],
    });
    render(
      <ServerActivity workspace="" followed={new Set()} watchEnabled canScan onJobsFinished={vi.fn()} />,
    );
    expect(await screen.findByTestId('watch-problem')).toHaveTextContent('link.pdf');
    expect(screen.getByTestId('watch-deferred')).toHaveTextContent('big.pdf');
    expect(screen.getByTestId('watch-held')).toHaveTextContent('1 document kept, though the file is gone (share is empty)');
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel indexing watched.md' }));
    expect(cancel).toHaveBeenCalledWith('j1', undefined, '');
    expect(await screen.findByTestId('active-job-cancel-error')).toHaveTextContent('has to finish');
    const details = screen.getByText('Recent failures').closest('details')!;
    // Closed, nothing is read.
    expect(api.listFinishedJobs).not.toHaveBeenCalled();
    await act(async () => {
      details.open = true;
      fireEvent(details, new Event('toggle'));
    });
    expect(await screen.findByTestId('failed-job')).toHaveTextContent('broken.pdf: Unreadable PDF.');
    const reads = vi.mocked(api.listFinishedJobs).mock.calls.length;
    // Read again each time it is opened.
    await act(async () => {
      details.open = false;
      fireEvent(details, new Event('toggle'));
      details.open = true;
      fireEvent(details, new Event('toggle'));
    });
    await screen.findByTestId('failed-job');
    expect(vi.mocked(api.listFinishedJobs).mock.calls.length).toBeGreaterThan(reads);
  });
});

describe('jobs and the watched folder', () => {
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

describe('a job that ends as another starts', () => {
  it('re-lists the documents when a job ends even if another one started meanwhile', async () => {
    vi.useFakeTimers();
    try {
      const { default: ServerActivity, ACTIVE_JOBS_POLL_MS } = await import(
        '../../src/components/corpus/ServerActivity'
      );
      const job = (id: string) => ({
        job_id: id,
        filename: `${id}.md`,
        state: 'embedding' as const,
        chunks_total: 0,
        chunks_done: 0,
        error: null,
        result: null,
      });
      const listed = vi
        .spyOn(api, 'listActiveJobs')
        .mockResolvedValueOnce({ jobs: [job('a')] })
        .mockResolvedValueOnce({ jobs: [job('b')] });
      const finished = vi.fn();
      render(
        <ServerActivity
          workspace=""
          followed={new Set()}
          watchEnabled={false}
          canScan={false}
          onJobsFinished={finished}
        />,
      );
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(finished).not.toHaveBeenCalled();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ACTIVE_JOBS_POLL_MS);
      });
      expect(listed).toHaveBeenCalledTimes(2);
      expect(finished).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('finished jobs', () => {
  const activity = () => (
    <ServerActivity workspace="" followed={new Set()} watchEnabled={false} canScan onJobsFinished={vi.fn()} />
  );
  const job = { job_id: 'j1', filename: 'page.html', state: 'failed', error: 'timed out', retryable: true };

  it('finished jobs that could not be read are not "None kept"', async () => {
    vi.spyOn(api, 'listActiveJobs').mockResolvedValue({ jobs: [] } as never);
    vi.spyOn(api, 'listFinishedJobs')
      .mockRejectedValueOnce(new ApiClientError('The server is starting.', 503))
      .mockResolvedValue({ jobs: [job] } as never);
    render(activity());
    await userEvent.click(screen.getByText('Recent failures'));
    const said = await screen.findByTestId('finished-jobs-error');
    expect(said).toHaveTextContent('The server is starting.');
    expect(screen.queryByText('None kept.')).toBeNull();
    await userEvent.click(within(said).getByRole('button'));
    expect(await screen.findByTestId('failed-job')).toHaveTextContent('page.html');
  });

  it('a job retried can be retried again', async () => {
    vi.spyOn(api, 'listActiveJobs').mockResolvedValue({ jobs: [] } as never);
    vi.spyOn(api, 'listFinishedJobs').mockResolvedValue({ jobs: [job] } as never);
    const retry = vi.spyOn(api, 'retryDocumentJob').mockResolvedValue({} as never);
    render(activity());
    await userEvent.click(screen.getByText('Recent failures'));
    await userEvent.click(await screen.findByTestId('finished-job-retry'));
    await waitFor(() => expect(retry).toHaveBeenCalled());
    await waitFor(() => expect(screen.getByTestId('finished-job-retry')).toBeEnabled());
  });
});
