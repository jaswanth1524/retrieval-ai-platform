import { render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import AdminTools from '../../src/components/settings/AdminTools';
import { type CommandActions, type CommandState, useCommands } from '../../src/hooks/useCommands';
import { unchangedNote, withoutUnchanged } from '../../src/utils/folderFiles';

afterEach(() => vi.restoreAllMocks());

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

describe('a folder sent again', () => {
  it('leaves out files indexed with the same bytes', async () => {
    const same = new File(['alpha'], 'a.md');
    const changed = new File(['beta'], 'b.md');
    const missing = vi.fn(async (documents: { name: string; sha256: string }[]) => {
      expect(documents[0].sha256).toMatch(/^[0-9a-f]{64}$/);
      return ['b.md'];
    });
    const result = await withoutUnchanged([same, changed], missing);
    expect(result.files).toEqual([changed]);
    expect(result.unchanged).toBe(1);
    expect(unchangedNote(1)).toContain('1 file is indexed already');
  });

  it('sends everything when upload tags are set (the same bytes give them)', async () => {
    const files = [new File(['x'], 'x.md')];
    const missing = vi.fn();
    expect(await withoutUnchanged(files, missing, ['hr'])).toEqual({ files, unchanged: 0 });
    expect(missing).not.toHaveBeenCalled();
  });

  it('sends everything when the server cannot say', async () => {
    const files = [new File(['x'], 'x.md')];
    const result = await withoutUnchanged(files, async () => {
      throw new Error('offline');
    });
    expect(result).toEqual({ files, unchanged: 0 });
  });
});

describe('answer and panel keys', () => {
  const state: CommandState = {
    pending: false,
    configLoaded: true,
    inspectorOpen: false,
    mode: 'reader',
    theme: 'dark',
    hasTurns: true,
    conversations: [],
    activeConversationId: null,
    readOnly: false,
    restoring: false,
    exportingBackup: false,
  };

  it('r c + - press the answer buttons; t s b open panels', () => {
    const run = {
      browseTraces: vi.fn(),
      showSavedAnswers: vi.fn(),
      showCollected: vi.fn(),
      pressAnswerAction: vi.fn(),
    } as unknown as CommandActions;
    const palette = { otherDialogOpen: false, togglePalette: vi.fn(), closePalette: vi.fn() };
    renderHook(() => useCommands(state, run, palette));
    for (const key of ['r', 'c', '+', '-', 't', 's', 'b']) {
      document.body.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }));
    }
    expect(run.pressAnswerAction).toHaveBeenNthCalledWith(1, 'regenerate');
    expect(run.pressAnswerAction).toHaveBeenNthCalledWith(2, 'continue');
    expect(run.pressAnswerAction).toHaveBeenNthCalledWith(3, 'up');
    expect(run.pressAnswerAction).toHaveBeenNthCalledWith(4, 'down');
    expect(run.browseTraces).toHaveBeenCalledTimes(1);
    expect(run.showSavedAnswers).toHaveBeenCalledTimes(1);
    expect(run.showCollected).toHaveBeenCalledTimes(1);
  });
});
