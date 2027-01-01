import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import ConfirmInline from '../../src/components/ConfirmInline';
import Backups from '../../src/components/settings/admin/Backups';

afterEach(() => {
  vi.restoreAllMocks();
});

describe('pass 47: focus', () => {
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

describe('pass 47: status', () => {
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
