import { render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import type { BatchJobResponse } from '../../src/api/types';
import BatchDialog from '../../src/components/BatchDialog';
import VerifyDialog from '../../src/components/VerifyDialog';
import UrlIngestForm from '../../src/components/corpus/UrlIngestForm';
import AdminTools from '../../src/components/settings/AdminTools';
import { type CommandActions, type CommandState, useCommands } from '../../src/hooks/useCommands';
import { batchCsv, batchMarkdown, batchQuestions } from '../../src/utils/batch';
import { unchangedNote, withoutUnchanged } from '../../src/utils/folderFiles';

afterEach(() => vi.restoreAllMocks());

describe('batch questions', () => {
  it('reads one question per line, up to twenty', () => {
    expect(batchQuestions(' a? \n\n b?\n')).toEqual(['a?', 'b?']);
    expect(batchQuestions(Array.from({ length: 25 }, (_, i) => `q${i}`).join('\n'))).toHaveLength(20);
  });

  it('save as CSV and Markdown with their sources', () => {
    const job: BatchJobResponse = {
      batch_id: 'b',
      state: 'done',
      total: 2,
      done: 2,
      created_at: 1,
      answers: [
        {
          question: 'Leave, "annual"?',
          answer: {
            answer: '28 days [1].',
            answer_status: 'answered',
            sources: [{ source_number: 1, filename: 'leave.md', page: 2, chunk_id: 'c' }],
          },
        },
        { question: 'Moon?', error: 'model down' },
      ],
    };
    expect(batchCsv(job)).toBe(
      'question,answer,status,sources\r\n"Leave, ""annual""?",28 days [1].,answered,leave.md\r\nMoon?,,error: model down,\r\n',
    );
    // A cell that would start a spreadsheet formula is defused.
    const poisoned = { ...job, answers: [{ question: '=HYPERLINK("https://x")', answer: { answer: '+1' } }] };
    expect(batchCsv(poisoned)).toContain(`"'=HYPERLINK(""https://x"")",'+1`);
    expect(batchMarkdown(job)).toContain('## Leave, "annual"?\n\n28 days [1].\n\n[1] leave.md p.2');
    expect(batchMarkdown(job)).toContain('_Not answered: model down_');
  });

  it('starts a batch, shows the answers as they come and can stop it', async () => {
    const start = vi.spyOn(api, 'startBatch').mockResolvedValue({ batch_id: 'b1', total: 2 });
    vi.spyOn(api, 'batch').mockResolvedValue({
      batch_id: 'b1',
      state: 'running',
      total: 2,
      done: 1,
      created_at: 1,
      answers: [{ question: 'a?', answer: { answer: 'Alpha.', sources: [] } }],
    });
    const cancel = vi.spyOn(api, 'cancelBatch').mockResolvedValue({
      batch_id: 'b1',
      state: 'cancelled',
      total: 2,
      done: 1,
      created_at: 1,
      answers: [{ question: 'a?', answer: { answer: 'Alpha.', sources: [] } }],
    });
    render(<BatchDialog filenames={['a.md']} onClose={() => undefined} />);
    await userEvent.type(screen.getByTestId('batch-questions'), 'a?{enter}b?');
    await userEvent.click(screen.getByTestId('batch-start'));
    expect(start).toHaveBeenCalledWith(['a?', 'b?'], ['a.md'], undefined);
    expect(await screen.findByText('Alpha.', undefined, { timeout: 4000 })).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('batch-cancel'));
    expect(cancel).toHaveBeenCalledWith('b1', undefined);
    await waitFor(() => expect(screen.getByTestId('batch-progress')).toHaveTextContent('cancelled'));
    expect(screen.getByTestId('batch-export-csv')).toBeInTheDocument();
  });
});

describe('check text against the documents', () => {
  it('shows each sentence with the passage to read, and opens it', async () => {
    vi.spyOn(api, 'verifyText').mockResolvedValue({
      sentences: [
        {
          sentence: 'Staff get 28 days.',
          status: 'supported',
          filename: 'leave.md',
          page: 1,
          chunk_id: 'c1',
          quote: 'twenty-eight days',
        },
        { sentence: 'Staff work from the moon.', status: 'unsupported' },
      ],
    });
    const open = vi.fn();
    render(<VerifyDialog initialText="Staff get 28 days. Staff work from the moon." onClose={() => undefined} onOpenSource={open} />);
    await userEvent.click(screen.getByTestId('verify-run'));
    const rows = await screen.findAllByTestId('verify-sentence');
    expect(rows[0]).toHaveTextContent('Supported');
    expect(rows[1]).toHaveTextContent('Not found');
    await userEvent.click(screen.getByTestId('verify-source'));
    expect(open).toHaveBeenCalledWith('leave.md', 'c1', ['twenty-eight days']);
  });
});

describe('a zip at a URL', () => {
  it('is sent to its own handler', async () => {
    const archive = vi.fn();
    const plain = vi.fn();
    render(<UrlIngestForm onSubmit={plain} onSubmitSitemap={vi.fn()} onSubmitArchive={archive} />);
    await userEvent.type(screen.getByTestId('url-ingest-input'), 'https://example.com/docs.zip');
    await userEvent.click(screen.getByTestId('url-ingest-archive'));
    expect(screen.getByTestId('url-ingest-submit')).toHaveTextContent('Import the zip');
    await userEvent.click(screen.getByTestId('url-ingest-submit'));
    expect(archive).toHaveBeenCalledWith('https://example.com/docs.zip');
    expect(plain).not.toHaveBeenCalled();
  });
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
