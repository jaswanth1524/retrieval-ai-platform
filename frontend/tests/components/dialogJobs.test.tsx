import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import type { BatchJobResponse, ExtractionResponse } from '../../src/api/types';
import BatchDialog from '../../src/components/BatchDialog';
import ExtractionDialog from '../../src/components/corpus/ExtractionDialog';
import { MoveServer } from '../../src/components/settings/admin/Maintenance';
import * as exportChat from '../../src/utils/exportChat';

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  localStorage.clear();
});

/** Let what is pending answer, ``ms`` later. */
const pass = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

describe('following a job until it ends', () => {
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

function later<T>(): { promise: Promise<T>; resolve: (value: T) => void } {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

describe('work started in a dialog', () => {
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
