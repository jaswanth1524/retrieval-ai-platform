import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, ApiClientError } from '../../src/api/client';
import AdminTools from '../../src/components/settings/AdminTools';
import Backups from '../../src/components/settings/admin/Backups';
import { BACKGROUND_IMPORT_STARTED_EVENT } from '../../src/utils/zipOptions';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  localStorage.clear();
});

describe('a stored backup', () => {
  function serve() {
    vi.spyOn(api, 'workspaceSettings').mockResolvedValue({ settings: {}, effective: {} } as never);
    vi.spyOn(api, 'answerCache').mockResolvedValue({ enabled: false } as never);
    vi.spyOn(api, 'listBackups').mockResolvedValue({
      backups: [{ name: 'b.zip', created_at: 1, size: 10, verified: true }],
      interval_hours: 24,
      keep: 3,
    } as never);
  }

  it('can be previewed, drilled and restored in part', async () => {
    serve();
    const restore = vi.spyOn(api, 'restoreStoredBackup').mockImplementation(async (_name, _bg, options) =>
      options?.dryRun
        ? ({ jobs: [], deferred: [], skipped: ['x'], missing_originals: [], rejected: [], feedback_imported: 0, feedback_skipped: 0, dry_run: true, would_restore: ['a.md', 'b.md'] } as never)
        : ({ jobs: [{ job_id: 'j', filename: 'a.md' }], deferred: [], skipped: [], missing_originals: [], rejected: [], feedback_imported: 0, feedback_skipped: 0 } as never),
    );
    vi.spyOn(api, 'drillBackup').mockResolvedValue({
      name: 'b.zip',
      ok: false,
      listed: 5,
      checked: 2,
      failed: 1,
      documents: [{ filename: 'bad.pdf', ok: false, chunks: 0, error: 'encrypted' }],
      problems: [],
    });
    const onRestored = vi.fn();
    render(<AdminTools onRestored={onRestored} />);
    await userEvent.click(await screen.findByTestId('backup-preview'));
    expect(await screen.findByText(/2 would be restored, 1 already here/)).toBeInTheDocument();
    expect(restore).toHaveBeenLastCalledWith('b.zip', false, { dryRun: true });

    await userEvent.click(screen.getByTestId('backup-drill'));
    expect(await screen.findByText(/Drill of b.zip: failed — 2 of 5 documents read, 1 failed \(bad.pdf: encrypted\)/)).toBeInTheDocument();

    await userEvent.click(screen.getByTestId('backup-only'));
    await userEvent.type(screen.getByTestId('backup-only-names'), 'a.md, ');
    await userEvent.click(screen.getByTestId('backup-only-confirm'));
    await waitFor(() => expect(restore).toHaveBeenLastCalledWith('b.zip', false, { only: ['a.md'] }));
    expect(onRestored).toHaveBeenCalledWith([{ job_id: 'j', filename: 'a.md' }]);
  });
});

/** Let what is pending answer, ``ms`` later. */
const pass = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

describe('"Back up now"', () => {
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

function serveAdmin(): void {
  vi.spyOn(api, 'workspaceSettings').mockResolvedValue({
    settings: {},
    effective: { rerank_min_score: 0.15 },
  } as never);
  vi.spyOn(api, 'answerCache').mockResolvedValue({
    enabled: true,
    entries: [],
    total_entries: 0,
    max_entries: 100,
    ttl_seconds: 600,
    in_flight: 0,
  } as never);
  vi.spyOn(api, 'listBackups').mockResolvedValue({
    backups: [],
    interval_hours: 24,
    keep: 3,
  } as never);
}

describe('a double click', () => {
  it('"Back up now" starts one backup', async () => {
    serveAdmin();
    let started: () => void = () => undefined;
    const run = vi.spyOn(api, 'runBackup').mockImplementation(
      () => new Promise((resolve) => (started = () => resolve({ started: true } as never))),
    );
    render(<AdminTools />);
    const button = await screen.findByTestId('backups-run');
    await userEvent.click(button);
    expect(button).toBeDisabled();
    await userEvent.click(button);
    expect(run).toHaveBeenCalledTimes(1);
    await act(async () => started());
    await waitFor(() => expect(button).toBeEnabled());
  });
});

describe('restoring some of a backup', () => {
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
});

describe('checking and restoring a backup', () => {
  it('a stored backup check can be cancelled; a restore can run in the background', async () => {
    vi.spyOn(api, 'workspaceSettings').mockResolvedValue({ settings: {}, effective: {} } as never);
    vi.spyOn(api, 'answerCache').mockResolvedValue({ enabled: false, entries: [], total_entries: 0 } as never);
    vi.spyOn(api, 'listBackups').mockResolvedValue({
      backups: [{ name: 'docrag-20261101-000000.zip', created_at: 1, size: 10, verified: null }],
      interval_hours: 24,
      keep: 3,
    } as never);
    let signal: AbortSignal | undefined;
    vi.spyOn(api, 'verifyStoredBackup').mockImplementation((_name, given) => {
      signal = given;
      return new Promise(() => {});
    });
    const restore = vi.spyOn(api, 'restoreStoredBackup').mockResolvedValue({
      jobs: [],
      deferred: [],
      skipped: [],
      missing_originals: [],
      rejected: [],
      feedback_imported: 0,
      feedback_skipped: 0,
      import_id: 'imp1',
    });
    const started = vi.fn();
    window.addEventListener(BACKGROUND_IMPORT_STARTED_EVENT, started);
    try {
      render(<AdminTools />);
      await userEvent.click(await screen.findByTestId('backup-verify'));
      await userEvent.click(screen.getByTestId('backup-verify-cancel'));
      expect(signal?.aborted).toBe(true);
      expect(screen.getByText('Check cancelled.')).toBeInTheDocument();
      expect(screen.getByTestId('backup-verify')).toBeEnabled();

      await userEvent.click(screen.getByTestId('backups-restore-background'));
      await userEvent.click(screen.getByTestId('backup-restore'));
      await userEvent.click(screen.getByTestId('backup-restore-confirm'));
      expect(restore).toHaveBeenCalledWith('docrag-20261101-000000.zip', true);
      await waitFor(() => expect(screen.getByText(/Restoring docrag-20261101-000000.zip in the background/)).toBeInTheDocument());
      expect(started).toHaveBeenCalled();
    } finally {
      window.removeEventListener(BACKGROUND_IMPORT_STARTED_EVENT, started);
    }
  });
});
