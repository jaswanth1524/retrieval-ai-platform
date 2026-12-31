import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState, type ComponentProps } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import BatchDialog from '../../src/components/BatchDialog';
import type { ChatTurn } from '../../src/components/ChatMessage';
import ChatThread from '../../src/components/ChatThread';
import CitationCard from '../../src/components/CitationCard';
import Composer from '../../src/components/Composer';
import ConfirmInline from '../../src/components/ConfirmInline';
import DocumentViewer from '../../src/components/DocumentViewer';
import VerifyDialog from '../../src/components/VerifyDialog';
import ExtractionDialog from '../../src/components/corpus/ExtractionDialog';
import ServerActivity from '../../src/components/corpus/ServerActivity';
import SharedLinks from '../../src/components/settings/SharedLinks';
import Backups from '../../src/components/settings/admin/Backups';
import { MoveServer } from '../../src/components/settings/admin/Maintenance';
import * as exportChat from '../../src/utils/exportChat';

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function later<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

describe('pass 47: focus', () => {
  const composer = (pending: boolean, extra: Partial<ComponentProps<typeof Composer>> = {}) => (
    <>
      <input aria-label="Filter documents" />
      <Composer
        onSubmit={vi.fn()}
        disabled={false}
        pending={pending}
        onCancel={vi.fn()}
        scopeLabel="All"
        indexedFilenames={[]}
        selectedFilenames={[]}
        onSelectedFilenamesChange={vi.fn()}
        config={null}
        provider="ollama"
        onProviderChange={vi.fn()}
        providerLabel="llama"
        {...extra}
      />
    </>
  );

  it('an answer ending leaves the keyboard where it is being used', () => {
    const { rerender } = render(composer(true));
    screen.getByLabelText('Filter documents').focus();
    rerender(composer(false));
    expect(screen.getByLabelText('Filter documents')).toHaveFocus();

    rerender(composer(true));
    (document.activeElement as HTMLElement).blur();
    rerender(composer(false));
    expect(document.activeElement?.tagName).toBe('TEXTAREA');
  });

  it('Cancel gives the focus back to the button that asked', async () => {
    function Row() {
      const [asking, setAsking] = useState(false);
      return (
        <div>
          {asking ? (
            <ConfirmInline
              confirmLabel="Delete"
              returnTo="row-delete"
              onConfirm={vi.fn()}
              onCancel={() => setAsking(false)}
            />
          ) : (
            <button type="button" onClick={() => setAsking(true)} data-testid="row-delete">
              Delete
            </button>
          )}
        </div>
      );
    }
    render(<Row />);
    await userEvent.click(screen.getByTestId('row-delete'));
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.getByTestId('row-delete')).toHaveFocus());
    await userEvent.click(screen.getByTestId('row-delete'));
    await userEvent.keyboard('{Escape}');
    await waitFor(() => expect(screen.getByTestId('row-delete')).toHaveFocus());
  });
});

describe('pass 47: work started in a dialog', () => {
  it('a batch closed before its first reply is followed on reopening', async () => {
    const reply = later<{ batch_id: string; total: number }>();
    vi.spyOn(api, 'startBatch').mockReturnValue(reply.promise as never);
    const onStarted = vi.fn();
    const { unmount } = render(<BatchDialog onClose={vi.fn()} onStarted={onStarted} workspace="legal" />);
    await userEvent.type(screen.getByTestId('batch-questions'), 'How many days?');
    await userEvent.click(screen.getByTestId('batch-start'));
    unmount();
    await act(async () => reply.resolve({ batch_id: 'b1', total: 1 }));
    expect(onStarted).toHaveBeenCalledWith('b1', 'legal');
  });

  it('so is an extraction', async () => {
    const reply = later<{ extraction_id: string; total: number }>();
    vi.spyOn(api, 'startExtraction').mockReturnValue(reply.promise as never);
    const onStarted = vi.fn();
    const { unmount } = render(
      <ExtractionDialog filenames={['a.md']} onClose={vi.fn()} onStarted={onStarted} />,
    );
    await userEvent.type(screen.getByTestId('extraction-fields'), 'value');
    await userEvent.click(screen.getByTestId('extraction-start'));
    unmount();
    await act(async () => reply.resolve({ extraction_id: 'x1', total: 1 }));
    expect(onStarted).toHaveBeenCalledWith('x1', undefined);
  });

  it('the server bundle is downloaded after Settings was closed and a poll failed', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    vi.spyOn(api, 'migrateExportStart').mockResolvedValue({ import_id: 'm1' });
    const status = vi
      .spyOn(api, 'backgroundImport')
      .mockRejectedValueOnce(new ApiClientError('Bad gateway', 502))
      .mockResolvedValueOnce({ id: 'm1', state: 'running' } as never)
      .mockResolvedValue({ id: 'm1', state: 'done' } as never);
    const blob = new Blob(['zip']);
    vi.spyOn(api, 'migrateExportDownload').mockResolvedValue({ blob, filename: 'server.zip' });
    vi.spyOn(api, 'migrateExportForget').mockResolvedValue(undefined);
    const saved = vi.spyOn(exportChat, 'downloadFile').mockImplementation(() => undefined);

    const first = render(<MoveServer />);
    await user.click(screen.getByTestId('migrate-pack'));
    await act(async () => vi.advanceTimersByTimeAsync(2100));
    expect(status).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/Bad gateway/)).toBeNull();
    first.unmount();

    render(<MoveServer />);
    expect(screen.getByTestId('migrate-pack')).toHaveTextContent('Writing…');
    await act(async () => vi.advanceTimersByTimeAsync(6500));
    expect(saved).toHaveBeenCalledWith('server.zip', 'application/zip', blob);
    expect(screen.getByTestId('migrate-pack')).toHaveTextContent('Download bundle');
  });
});

describe('pass 47: status', () => {
  const turn = (id: string, role: 'user' | 'assistant', content: string): ChatTurn => ({
    id,
    role,
    content,
    sources: [],
    timestamp: 1,
    timings: null,
    traceId: null,
  });

  it('Continue shows no second answer on its way', () => {
    const turns = [turn('u1', 'user', 'Q'), turn('a1', 'assistant', 'Half an'), turn('u2', 'user', 'Next')];
    const thread = (streamingTurnId: string | null) => (
      <ChatThread turns={turns} pending engineerMode={false} streamingTurnId={streamingTurnId} />
    );
    const { rerender } = render(thread('a1'));
    expect(screen.queryByTestId('chat-pending')).toBeNull();
    rerender(thread(null));
    expect(screen.getByTestId('chat-pending')).toBeInTheDocument();
  });

  it('"Restore only…" says what was left out', async () => {
    vi.spyOn(api, 'listBackups').mockResolvedValue({
      backups: [{ name: 'b.zip', created_at: 1, size: 10, verified: true }],
      interval_hours: 24,
      keep: 3,
    } as never);
    vi.spyOn(api, 'restoreStoredBackup').mockResolvedValue({
      jobs: [],
      skipped: [],
      rejected: [],
      deferred: ['a.pdf'],
      missing_originals: ['b.pdf'],
    } as never);
    render(<Backups />);
    await userEvent.click(await screen.findByTestId('backup-only'));
    await userEvent.type(screen.getByTestId('backup-only-names'), 'a.pdf, b.pdf');
    await userEvent.click(screen.getByTestId('backup-only-confirm'));
    expect(await screen.findByText(/1 not queued .*1 with no original in the backup\./)).toBeInTheDocument();
  });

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

describe('pass 47: the viewer', () => {
  const passage = (n: number) => ({
    chunk_id: `c${n}`,
    page: 1,
    section: 'Intro',
    text: `Passage ${n} about leave.`,
    chunk_ordinal: n,
  });

  function serve() {
    vi.spyOn(api, 'getDocumentContent').mockImplementation(async (filename, _signal, page = {}) => {
      const from = page.start ?? 11;
      const to = page.end ?? 12;
      const chunks = Array.from({ length: to - from + 1 }, (_, i) => passage(from + i));
      return { filename, chunks, total_chunks: 12, target_found: true } as never;
    });
  }

  it('the find counter follows the match when earlier passages are loaded', async () => {
    serve();
    render(<DocumentViewer filename="guide.md" chunkId="c11" onClose={vi.fn()} />);
    await screen.findByText(/Passage 11/);
    await userEvent.click(screen.getByTestId('viewer-find-open'));
    await userEvent.type(screen.getByTestId('viewer-find-input'), 'leave');
    await userEvent.click(screen.getByTestId('viewer-find-next'));
    const shown = () => document.querySelector('mark[data-current="true"]')?.closest('[data-chunk-id]');
    await waitFor(() => expect(shown()?.getAttribute('data-chunk-id')).toBe('c12'));
    expect(screen.getByTestId('viewer-find-count')).toHaveTextContent('2 of 2');

    await userEvent.click(screen.getByTestId('viewer-load-earlier'));
    await screen.findByText(/Passage 10 /);

    await waitFor(() => expect(shown()?.getAttribute('data-chunk-id')).toBe('c12'));
    const count = screen.getByTestId('viewer-find-count').textContent ?? '';
    const [at, of] = [...count.matchAll(/\d+/g)].map((found) => Number(found[0]));
    expect(of).toBeGreaterThan(2);
    expect(at).toBe(of);
  });

  it('"Load more" beside the chat leaves the keyboard where it is', async () => {
    serve();
    const read = vi.mocked(api.getDocumentContent);
    const answer = read.getMockImplementation()!;
    const landed = later<void>();
    render(
      <>
        <input aria-label="Question" />
        <DocumentViewer filename="guide.md" chunkId="c11" onClose={vi.fn()} docked />
      </>,
    );
    await screen.findByText(/Passage 11/);
    read.mockImplementation(async (...args) => {
      await landed.promise;
      return answer(...args);
    });
    await userEvent.click(screen.getByTestId('viewer-load-earlier'));
    screen.getByLabelText('Question').focus();
    await act(async () => landed.resolve());
    await screen.findByText(/Passage 10 /);
    expect(screen.getByLabelText('Question')).toHaveFocus();
  });
});

describe('pass 47: labels', () => {
  it('a citation card names its page and section', () => {
    render(<CitationCard sourceNumber={2} filename="hr.pdf" page={4} section="Leave" onOpen={vi.fn()} />);
    const label = screen.getByTestId('citation-card').getAttribute('aria-label') ?? '';
    expect(label).toContain('4');
    expect(label).toContain('Leave');
  });

  it('"Check text" announces numbers that differ', async () => {
    vi.spyOn(api, 'verifyText').mockResolvedValue({
      sentences: [
        { sentence: 'Staff get 30 days.', status: 'numbers_differ' },
        { sentence: 'Lunch is free.', status: 'unsupported' },
      ],
    } as never);
    render(<VerifyDialog initialText="Staff get 30 days." onClose={vi.fn()} onOpenSource={vi.fn()} />);
    await userEvent.click(screen.getByTestId('verify-run'));
    expect(
      await screen.findByText('2 sentences checked, 1 not found, 1 with numbers that differ.'),
    ).toBeInTheDocument();
  });

  it('a shared link is deleted only once confirmed', async () => {
    vi.spyOn(api, 'listShares').mockResolvedValue({
      shares: [{ id: 's1', title: 'Leave', turns: 1, created_at: 1 }],
    } as never);
    const remove = vi.spyOn(api, 'deleteShare').mockResolvedValue(undefined as never);
    render(<SharedLinks />);
    await userEvent.click(await screen.findByTestId('shared-link-delete'));
    expect(remove).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('shared-link-delete-confirm'));
    expect(remove).toHaveBeenCalledWith('s1');
  });
});
