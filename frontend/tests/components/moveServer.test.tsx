import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import AdminTools from '../../src/components/settings/AdminTools';
import * as exportChat from '../../src/utils/exportChat';

afterEach(() => {
  vi.restoreAllMocks();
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
