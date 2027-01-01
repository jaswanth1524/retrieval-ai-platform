import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, ApiClientError } from '../../src/api/client';
import type { BatchJobResponse } from '../../src/api/types';
import BatchDialog from '../../src/components/BatchDialog';
import { batchCsv, batchMarkdown, batchQuestions } from '../../src/utils/batch';

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  localStorage.clear();
});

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

const running: BatchJobResponse = {
  batch_id: 'b1',
  state: 'running',
  total: 2,
  done: 1,
  created_at: 1,
  answers: [{ question: 'a?', answer: { answer: 'Alpha.', sources: [] } }],
};

describe('batch dialog', () => {
  it('announces only the progress line, and keeps following after a failed poll', async () => {
    const poll = vi
      .spyOn(api, 'batch')
      .mockRejectedValueOnce(new ApiClientError('Server busy', 503))
      .mockResolvedValue(running);
    render(<BatchDialog onClose={vi.fn()} resumeBatchId="b1" />);
    expect(await screen.findByText('Alpha.', undefined, { timeout: 6000 })).toBeInTheDocument();
    expect(poll.mock.calls.length).toBeGreaterThanOrEqual(2);
    const status = screen.getByRole('status');
    expect(status).toHaveTextContent('1 of 2 answered');
    expect(status).not.toHaveTextContent('Alpha.');
  }, 10_000);

  it('says the batch is gone when it is no longer kept, and starts afresh', async () => {
    vi.spyOn(api, 'batch').mockRejectedValue(new ApiClientError('Not found', 404));
    render(<BatchDialog onClose={vi.fn()} resumeBatchId="gone" />);
    expect(await screen.findByTestId('batch-questions')).toBeInTheDocument();
  });

  it('tells the batch started to whoever opens it again', async () => {
    vi.spyOn(api, 'startBatch').mockResolvedValue({ batch_id: 'b9', total: 1 });
    vi.spyOn(api, 'batch').mockResolvedValue({ ...running, batch_id: 'b9' });
    const started = vi.fn();
    render(<BatchDialog onClose={vi.fn()} onStarted={started} />);
    await userEvent.type(screen.getByTestId('batch-questions'), 'a?');
    await userEvent.click(screen.getByTestId('batch-start'));
    expect(started).toHaveBeenCalledWith('b9', undefined);
  });
});

describe('the workspace a batch is asked in', () => {
  it('starts, reads and stops the batch in the workspace it was opened in', async () => {
    const start = vi.spyOn(api, 'startBatch').mockResolvedValue({ batch_id: 'b2', total: 1 });
    const poll = vi.spyOn(api, 'batch').mockResolvedValue({
      batch_id: 'b2',
      state: 'running',
      total: 1,
      done: 0,
      created_at: 1,
      answers: [],
    });
    render(<BatchDialog onClose={vi.fn()} workspace="team" />);
    await userEvent.type(screen.getByTestId('batch-questions'), 'a?');
    await userEvent.click(screen.getByTestId('batch-start'));
    expect(start).toHaveBeenCalledWith(['a?'], undefined, 'team');
    await waitFor(() => expect(poll).toHaveBeenCalledWith('b2', undefined, 'team'), {
      timeout: 4000,
    });
  });
});

/** Let what is pending answer, ``ms`` later. */
const pass = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

describe('a new batch', () => {
  it('"New batch" starts without the last batch’s error', async () => {
    vi.useFakeTimers();
    const running: BatchJobResponse = {
      batch_id: 'b1',
      state: 'running',
      total: 2,
      done: 1,
      created_at: 1,
      answers: [{ question: 'a?', answer: { answer: 'Alpha.', sources: [] } }],
    };
    vi.spyOn(api, 'batch')
      .mockResolvedValueOnce(running)
      .mockRejectedValue(new ApiClientError('No such batch', 404));
    render(<BatchDialog onClose={vi.fn()} resumeBatchId="b1" />);
    await pass();
    await pass(2_000);
    expect(screen.getByRole('alert')).toHaveTextContent('No such batch');
    fireEvent.click(screen.getByTestId('batch-new'));
    expect(screen.getByTestId('batch-questions')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
