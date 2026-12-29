import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import FeedbackPanel from '../../src/components/FeedbackPanel';
import ToastRow from '../../src/components/ToastRow';
import TracesPanel from '../../src/components/TracesPanel';
import AdminTools from '../../src/components/settings/AdminTools';
import { useConnectionMonitor } from '../../src/hooks/useConnectionMonitor';
import * as exportChat from '../../src/utils/exportChat';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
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

describe('Move this server', () => {
  it('writes the bundle in the background, downloads it, then removes the server copy', async () => {
    serveAdmin();
    const start = vi.spyOn(api, 'migrateExportStart').mockResolvedValue({ import_id: 'm1' });
    const status = vi
      .spyOn(api, 'backgroundImport')
      .mockResolvedValueOnce({ id: 'm1', kind: 'migrate-export', name: 'b', state: 'running', started_at: 1 })
      .mockResolvedValue({ id: 'm1', kind: 'migrate-export', name: 'b', state: 'done', started_at: 1 });
    const blob = new Blob(['zip']);
    vi.spyOn(api, 'migrateExportDownload').mockResolvedValue({ blob, filename: 'docrag-migrate-1.zip' });
    const forget = vi.spyOn(api, 'migrateExportForget').mockResolvedValue(undefined);
    const saved = vi.spyOn(exportChat, 'downloadFile').mockImplementation(() => undefined);
    render(<AdminTools />);
    await userEvent.click(await screen.findByTestId('migrate-include-shares'));
    await userEvent.click(screen.getByTestId('migrate-pack'));
    expect(start).toHaveBeenCalledWith({ includeShares: true, includeAudit: false, includeChats: false });
    await waitFor(() => expect(saved).toHaveBeenCalledWith('docrag-migrate-1.zip', 'application/zip', blob), {
      timeout: 6000,
    });
    expect(status).toHaveBeenCalledWith('m1', undefined, '');
    await waitFor(() => expect(forget).toHaveBeenCalledWith('m1'));
    expect(screen.getByTestId('migrate-result')).toHaveTextContent('The bundle is downloaded.');
  });

  it('says why a bundle could not be written', async () => {
    serveAdmin();
    vi.spyOn(api, 'migrateExportStart').mockResolvedValue({ import_id: 'm2' });
    vi.spyOn(api, 'backgroundImport').mockResolvedValue({
      id: 'm2',
      kind: 'migrate-export',
      name: 'b',
      state: 'failed',
      started_at: 1,
      problems: ['Another export or backup was being written; start it again.'],
    });
    render(<AdminTools />);
    await userEvent.click(await screen.findByTestId('migrate-pack'));
    expect(await screen.findByText(/Another export or backup/, undefined, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByTestId('migrate-pack')).toBeEnabled();
  });

  it('asks before unpacking a bundle', async () => {
    serveAdmin();
    const unpack = vi.spyOn(api, 'migrateImport').mockResolvedValue({ workspaces: ['default'] } as never);
    render(<AdminTools />);
    const file = new File(['zip'], 'server.zip', { type: 'application/zip' });
    await userEvent.upload(await screen.findByTestId('migrate-file'), file);
    expect(unpack).not.toHaveBeenCalled();
    expect(screen.getByText(/Unpack server.zip\?/)).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('migrate-unpack-confirm'));
    await waitFor(() => expect(unpack).toHaveBeenCalledWith(file));
  });
});

describe('double clicks', () => {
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

  it('saving workspace settings sends one PUT', async () => {
    serveAdmin();
    let saved: () => void = () => undefined;
    const put = vi.spyOn(api, 'putWorkspaceSettings').mockImplementation(
      () =>
        new Promise((resolve) => {
          saved = () => resolve({ settings: {}, effective: {} } as never);
        }),
    );
    render(<AdminTools />);
    const button = await screen.findByTestId('workspace-settings-save');
    await userEvent.click(button);
    expect(button).toBeDisabled();
    expect(button).toHaveTextContent('Saving…');
    await act(async () => saved());
    expect(put).toHaveBeenCalledTimes(1);
    expect(await screen.findByText('Saved. Answers cached before were cleared.')).toBeInTheDocument();
  });
});

describe('rail panel errors', () => {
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

  it('feedback has a retry too', async () => {
    const retry = vi.fn();
    render(<FeedbackPanel feedback={null} error="Could not load feedback." onSelectTrace={() => undefined} onRetry={retry} />);
    await userEvent.click(screen.getByTestId('panel-retry'));
    expect(retry).toHaveBeenCalledTimes(1);
  });
});

describe('toasts with two answers', () => {
  it('run the one pressed and go away', async () => {
    const make = vi.fn();
    const only = vi.fn();
    const dismiss = vi.fn();
    render(
      <ToastRow
        toasts={[
          {
            id: 't1',
            tone: 'warn',
            title: '5 conversations, room for 2',
            action: { label: 'Make room', run: make },
            secondary: { label: 'Import only 2', run: only },
          },
        ]}
        onDismiss={dismiss}
      />,
    );
    await userEvent.click(screen.getByTestId('toast-secondary'));
    expect(only).toHaveBeenCalledTimes(1);
    expect(make).not.toHaveBeenCalled();
    expect(dismiss).toHaveBeenCalledWith('t1');
  });
});

describe('useConnectionMonitor', () => {
  it('checks at once when the tab comes back into view', async () => {
    vi.useFakeTimers();
    const health = vi.spyOn(api, 'health').mockRejectedValue(new ApiClientError('down'));
    const { result } = renderHook(() => useConnectionMonitor(true));
    expect(health).not.toHaveBeenCalled();
    await act(async () => {
      document.dispatchEvent(new Event('visibilitychange'));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(health).toHaveBeenCalledTimes(1);
    expect(result.current).toBe(true);
  });
});
