import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import AdminTools from '../../src/components/settings/AdminTools';
import { recallReading, rememberReading } from '../../src/utils/readingMemory';
import { readZipOptions, writeZipOptions } from '../../src/utils/zipOptions';

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe('settings and options', () => {
  it('remembers zip options and the reading place per workspace', () => {
    expect(readZipOptions()).toEqual({ keepPaths: false, background: false });
    writeZipOptions({ keepPaths: true, background: true });
    expect(readZipOptions()).toEqual({ keepPaths: true, background: true });
    rememberReading('', 'a.pdf', 'c9');
    expect(recallReading('', 'a.pdf')).toBe('c9');
    expect(recallReading('legal', 'a.pdf')).toBeNull();
  });

  it('starts a rebuild, reads the audit log and tests notifications', async () => {
    vi.spyOn(api, 'workspaceSettings').mockResolvedValue({ settings: {}, effective: {} } as never);
    vi.spyOn(api, 'answerCache').mockResolvedValue({
      enabled: false,
      entries: [],
      total_entries: 0,
      max_entries: 0,
      ttl_seconds: 0,
      in_flight: 0,
    } as never);
    vi.spyOn(api, 'listBackups').mockRejectedValue(new Error('off'));
    vi.spyOn(api, 'rebuild').mockResolvedValue({ import_id: 'i1', originals: 3 });
    vi.spyOn(api, 'audit').mockResolvedValue({
      entries: [
        {
          created_at: Date.now() / 1000,
          workspace: 'default',
          event: 'document.delete',
          key: 'full',
          fields: { filename: 'a.pdf' },
        },
      ],
    });
    vi.spyOn(api, 'notifyTest').mockResolvedValue({ sent: false, error: 'hooks.example.com answered 403' });
    render(<AdminTools />);
    await userEvent.click(screen.getByTestId('rebuild-run'));
    await userEvent.click(screen.getByRole('button', { name: 'Rebuild' }));
    await waitFor(() => expect(screen.getByTestId('rebuild-result')).toHaveTextContent('Indexing 3 documents'));
    await userEvent.click(screen.getByTestId('audit-load'));
    expect(await screen.findByTestId('audit-entry')).toHaveTextContent('document.delete (full) filename=a.pdf');
    await userEvent.click(screen.getByTestId('notify-test-run'));
    expect(await screen.findByTestId('notify-test-result')).toHaveTextContent('Not sent: hooks.example.com answered 403');
  });
});
