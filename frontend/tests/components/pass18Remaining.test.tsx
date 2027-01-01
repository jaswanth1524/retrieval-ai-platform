import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import FilePreview from '../../src/components/corpus/FilePreview';
import AdminTools from '../../src/components/settings/AdminTools';
import { BACKGROUND_IMPORT_STARTED_EVENT } from '../../src/utils/zipOptions';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('cancelling long admin requests', () => {
  it('a file preview can be cancelled, and its late result is not shown', async () => {
    let signal: AbortSignal | undefined;
    vi.spyOn(api, 'previewDocument').mockImplementation((_file, given) => {
      signal = given;
      return new Promise(() => {});
    });
    render(<FilePreview accept={['.md']} workspace="" />);
    const file = new File(['# A'], 'a.md', { type: 'text/markdown' });
    await userEvent.upload(screen.getByTestId('preview-file-input'), file);
    await userEvent.click(screen.getByTestId('preview-cancel'));
    expect(signal?.aborted).toBe(true);
    expect(screen.getByTestId('preview-file')).toHaveTextContent('Preview a file…');
    expect(screen.queryByTestId('preview-error')).toBeNull();
  });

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
