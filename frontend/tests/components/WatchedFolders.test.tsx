import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, api } from '../../src/api/client';
import type { WatchFolderStatusResponse, WatchStatusResponse } from '../../src/api/types';
import WatchedFolders, { WATCH_RESULT_DELAY_MS } from '../../src/components/corpus/WatchedFolders';

const folder = (over: Partial<WatchFolderStatusResponse>): WatchFolderStatusResponse => ({
  folder: '/inbox',
  workspace: 'default',
  last_scan_at: null,
  files: 3,
  problems: [],
  deferred: [],
  retrying: [],
  gave_up: [],
  ...over,
});
const inbox = folder({});
const legal = folder({
  folder: '/legal',
  workspace: 'legal',
  files: 0,
  held_deletions: ['a.pdf', 'b.pdf'],
  held_reason: 'the folder lists no files at all',
});
const both: WatchStatusResponse = { ...inbox, folders: [inbox, legal] };

beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }));
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function show(watch: WatchStatusResponse, canScan = true) {
  const onStatus = vi.fn();
  const onDeleted = vi.fn();
  const view = render(
    <WatchedFolders watch={watch} canScan={canScan} onStatus={onStatus} onDeleted={onDeleted} />,
  );
  const update = (next: WatchStatusResponse) =>
    view.rerender(
      <WatchedFolders watch={next} canScan={canScan} onStatus={onStatus} onDeleted={onDeleted} />,
    );
  return { onStatus, onDeleted, update };
}

describe('watched folders', () => {
  it('shows every one, not only the first', () => {
    show(both);
    const [first, second] = screen.getAllByTestId('watch-folder');
    expect(first).toHaveTextContent('watching /inbox (default) · 3 files');
    expect(second).toHaveTextContent('watching /legal (legal) · 0 files');
    expect(within(second).getByTestId('watch-held')).toHaveTextContent(
      '2 documents kept, though the files are gone (the folder lists no files at all)',
    );
  });

  it('deletes exactly the names shown, after asking once more', async () => {
    const scan = vi.spyOn(api, 'watchScan').mockResolvedValue(both);
    const after = { ...both, folders: [inbox, { ...legal, held_deletions: [] }] };
    vi.spyOn(api, 'watchStatus').mockResolvedValue(after);
    const { onStatus, onDeleted, update } = show(both);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await user.click(screen.getByTestId('watch-held-delete'));
    expect(screen.getByTestId('watch-held-names')).toHaveTextContent('a.pdfb.pdf');
    expect(scan).not.toHaveBeenCalled();

    // One more goes missing while the question is open: not shown, so not part of the yes.
    update({ ...both, folders: [inbox, { ...legal, held_deletions: ['a.pdf', 'b.pdf', 'c.pdf'] }] });
    expect(screen.getByTestId('watch-held-names')).not.toHaveTextContent('c.pdf');
    await user.click(screen.getByRole('button', { name: 'Delete 2 documents' }));
    expect(scan).toHaveBeenCalledWith({
      allow_deletions: true,
      workspace: 'legal',
      names: ['a.pdf', 'b.pdf'],
    });
    expect(screen.getByTestId('watch-held-delete')).toBeDisabled();
    expect(onDeleted).not.toHaveBeenCalled();
    await act(() => vi.advanceTimersByTimeAsync(WATCH_RESULT_DELAY_MS));
    expect(onStatus).toHaveBeenCalledWith(after);
    expect(onDeleted).toHaveBeenCalledOnce();
  });

  it('keeps them when backed out of, and says why when refused', async () => {
    const scan = vi.spyOn(api, 'watchScan').mockRejectedValue(new ApiClientError('Not this key.', 403));
    show(both);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await user.click(screen.getByTestId('watch-held-delete'));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(scan).not.toHaveBeenCalled();
    await user.click(screen.getByTestId('watch-held-delete'));
    await user.click(screen.getByTestId('watch-held-confirm'));
    expect(await screen.findByRole('alert')).toHaveTextContent('Not this key.');
    expect(screen.getByTestId('watch-held-delete')).toBeEnabled();
  });

  it('names them without a button for a read-only key, and reads an older server', () => {
    show({ ...legal }, false);
    expect(screen.getByTestId('watch-held')).toHaveTextContent('a.pdf, b.pdf');
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.getByTestId('watch-folder')).not.toHaveTextContent('(default)');
  });
});
