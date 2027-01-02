import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, ApiClientError } from '../../src/api/client';
import type { ScheduleResponse } from '../../src/api/types';
import ChatMessage, { type ChatTurn } from '../../src/components/ChatMessage';
import ScheduledQuestions from '../../src/components/settings/ScheduledQuestions';

const now = () => Date.now() / 1000;

function schedule(over: Partial<ScheduleResponse> = {}): ScheduleResponse {
  return {
    id: 's1',
    question: 'What is the notice period?',
    every_hours: 24,
    created_at: now(),
    created_by: 'bob',
    next_run_at: now() + 3600,
    answer: {
      answer: 'It is 30 days [1].',
      answer_status: 'answered',
      sources: [
        { source_number: 1, filename: 'contract.md', page: 2, section: 'Terms', chunk_id: 'c1', text: '30 days' },
      ],
    },
    changes: [],
    ...over,
  };
}

let list: ScheduleResponse[] = [];

beforeEach(() => {
  list = [];
  vi.spyOn(api, 'schedules').mockImplementation(async () => ({ schedules: list }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('ScheduledQuestions', () => {
  it('adds a question and shows it being asked until its answer is there', async () => {
    const create = vi.spyOn(api, 'createSchedule').mockImplementation(async (body) => {
      list = [schedule({ question: body.question, due: true, answer: null })];
      return list[0];
    });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<ScheduledQuestions />);
    await screen.findByText(/No scheduled questions/);
    expect(screen.getByTestId('schedule-add')).toBeDisabled();
    await user.type(screen.getByTestId('schedule-question'), '  Who signs?  ');
    await user.selectOptions(screen.getByTestId('schedule-every'), 'every week');
    await user.click(screen.getByTestId('schedule-add'));
    expect(create).toHaveBeenCalledWith({ question: 'Who signs?', every_hours: 168 });
    expect(await screen.findByText(/being asked/)).toBeInTheDocument();
    expect(screen.getByTestId('schedule-question')).toHaveValue('');
    expect(screen.getByTestId('schedule-run')).toBeDisabled();

    list = [schedule({ question: 'Who signs?' })];
    await vi.advanceTimersByTimeAsync(2100);
    expect(await screen.findByText(/no change so far/)).toBeInTheDocument();
    const calls = vi.mocked(api.schedules).mock.calls.length;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(api.schedules).toHaveBeenCalledTimes(calls);
  });

  it('takes the server’s word on what is being asked, not this computer’s clock', async () => {
    // A minute behind the server, a question just added looked as if it was not due, and its
    // answer never came; ahead of it, one that was answered was "being asked" for ever.
    list = [
      schedule({ question: 'Just added?', next_run_at: now() + 60, due: true, answer: null }),
      schedule({ id: 's2', question: 'Answered?', next_run_at: now() - 60, due: false }),
    ];
    render(<ScheduledQuestions />);
    const [added, answered] = await screen.findAllByTestId('scheduled-question');
    expect(added).toHaveTextContent('being asked');
    expect(answered).toHaveTextContent('no change so far');
    expect(within(answered).getByTestId('schedule-run')).toBeEnabled();
  });

  it('shows how an answer changed, a reason it does not know included', async () => {
    list = [
      schedule({
        every_hours: 36,
        filenames: ['contract.md'],
        tags: ['law'],
        error: 'The model is not reachable.',
        changes: [
          { at: now() - 60, why: 'other_figures', before: 'It is 30 days [1].', after: 'It is 60 days [1].' },
          { at: now() - 7200, why: 'something_new', before: 'a', after: 'b' },
        ],
      }),
    ];
    render(<ScheduledQuestions />);
    const row = await screen.findByTestId('scheduled-question');
    expect(row).toHaveTextContent('every 36 hours');
    expect(row).toHaveTextContent('other figures');
    expect(row).toHaveTextContent('Only from: contract.md, #law');
    expect(row).toHaveTextContent('[1] contract.md, p. 2');
    expect(row).toHaveTextContent('Last run failed: The model is not reachable.');
    const [latest, older] = within(row).getAllByTestId('schedule-change');
    expect(latest).toHaveTextContent('Before: It is 30 days [1].');
    expect(latest).toHaveTextContent('After: It is 60 days [1].');
    expect(older).toHaveTextContent('another answer');
  });

  it('says why the server refused, and keeps the question typed', async () => {
    vi.spyOn(api, 'createSchedule').mockRejectedValue(new ApiClientError('This needs the full key.', 403));
    render(<ScheduledQuestions />);
    await userEvent.type(screen.getByTestId('schedule-question'), 'Who signs?');
    await userEvent.click(screen.getByTestId('schedule-add'));
    expect(await screen.findByRole('status')).toHaveTextContent('full key');
    expect(screen.getByTestId('schedule-question')).toHaveValue('Who signs?');
  });

  it('deletes after asking, and offers a failed list again', async () => {
    vi.mocked(api.schedules).mockRejectedValueOnce(new ApiClientError('Server error', 500));
    list = [schedule()];
    const remove = vi.spyOn(api, 'deleteSchedule').mockImplementation(async () => {
      list = [];
    });
    render(<ScheduledQuestions />);
    await userEvent.click(await screen.findByTestId('panel-retry'));
    await userEvent.click(await screen.findByTestId('schedule-delete'));
    expect(remove).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('schedule-delete-confirm'));
    await waitFor(() => expect(screen.queryByTestId('scheduled-question')).not.toBeInTheDocument());
    expect(remove).toHaveBeenCalledWith('s1');
  });
});

describe('a question brought from an answer', () => {
  const from = { question: 'What is the notice period?', filenames: ['a.pdf', 'b.pdf'], tags: ['legal'] };

  it('is in the form with the documents and tags it was asked of, and is added with them', async () => {
    const create = vi.spyOn(api, 'createSchedule').mockResolvedValue(schedule());
    render(<ScheduledQuestions from={from} />);
    const box = await screen.findByTestId('schedule-question');
    expect(box).toHaveValue(from.question);
    await waitFor(() => expect(box).toHaveFocus());
    expect(screen.getByTestId('schedule-within')).toHaveTextContent('Only from: a.pdf, b.pdf, #legal');

    await userEvent.click(screen.getByTestId('schedule-add'));
    expect(create).toHaveBeenCalledWith({
      question: from.question,
      every_hours: 24,
      filenames: ['a.pdf', 'b.pdf'],
      tags: ['legal'],
    });
    // The next one typed is of all documents again.
    await waitFor(() => expect(box).toHaveValue(''));
    expect(screen.queryByTestId('schedule-within')).toBeNull();
    await userEvent.type(box, 'Another?{Enter}');
    expect(create).toHaveBeenLastCalledWith({ question: 'Another?', every_hours: 24 });
  });

  it('can be asked of all documents instead, and says what a schedule leaves out', async () => {
    const create = vi.spyOn(api, 'createSchedule').mockResolvedValue(schedule());
    const many = Array.from({ length: 8 }, (_, index) => `${index}.pdf`);
    render(<ScheduledQuestions from={{ ...from, filenames: many, tags: [], alsoNarrowed: true }} />);
    expect(screen.getByTestId('schedule-within')).toHaveTextContent('4.pdf, 3 more');
    expect(screen.getByText(/page range and dates aren’t part/)).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('schedule-everywhere'));
    await userEvent.click(screen.getByTestId('schedule-add'));
    expect(create).toHaveBeenCalledWith({ question: from.question, every_hours: 24 });
  });
});

describe('“Ask this on a schedule” under an answer', () => {
  const answer = (over: Partial<ChatTurn> = {}): ChatTurn => ({
    id: 'a',
    role: 'assistant',
    content: 'Sixty days.',
    sources: [],
    timestamp: 1,
    timings: null,
    traceId: null,
    ...over,
  });
  const show = (props: Partial<Parameters<typeof ChatMessage>[0]>, over: Partial<ChatTurn> = {}) =>
    render(
      <ChatMessage
        turn={answer(over)}
        engineerMode={false}
        regenerateQuestion="And for contractors?"
        onRetry={vi.fn()}
        {...(props as object)}
      />,
    );
  const button = () => screen.queryByTestId('chat-message-schedule');

  it('carries the question, a follow-up as it was searched', async () => {
    const onSchedule = vi.fn();
    const { unmount } = show({ onSchedule });
    await userEvent.click(button()!);
    expect(onSchedule).toHaveBeenLastCalledWith('And for contractors?');
    unmount();
    show({ onSchedule }, { searchedAs: 'What is the notice period for contractors?' });
    await userEvent.click(button()!);
    expect(onSchedule).toHaveBeenLastCalledWith('What is the notice period for contractors?');
  });

  it('is only there where a schedule could ask the same', () => {
    for (const props of [
      {},
      { onSchedule: vi.fn(), regenerateTask: { mode: 'summarize' as const, filenames: ['a.pdf'] } },
      { onSchedule: vi.fn(), regenerateNarrowing: { chunk_ids: ['c1'] } },
      { onSchedule: vi.fn(), regenerateQuestion: undefined },
    ]) {
      const { unmount } = show(props);
      expect(button()).toBeNull();
      unmount();
    }
  });
});
