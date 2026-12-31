import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/api/client';
import ScheduledQuestions from '../../src/components/settings/ScheduledQuestions';
import SharedLinks from '../../src/components/settings/SharedLinks';
import AnswerCache from '../../src/components/settings/admin/AnswerCache';
import Backups from '../../src/components/settings/admin/Backups';
import { Rebuild } from '../../src/components/settings/admin/Maintenance';

/* Where the keyboard is after an "are you sure?" was answered yes: the buttons it was on
   are gone, and the next Tab started from the top of the page. */

afterEach(() => vi.restoreAllMocks());

const schedule = (id: string) => ({
  id,
  question: `Question ${id}`,
  every_hours: 24,
  due: false,
  changes: [],
  answer: null,
});
const section = (title: string, body: React.ReactNode) =>
  render(
    <section>
      <h3>{title}</h3>
      {body}
    </section>,
  );

/** Deletes the row holding ``text`` with the keyboard alone. */
async function deleteRow(row: string, text: string, button: string) {
  const item = screen.getAllByTestId(row).find((each) => each.textContent?.includes(text))!;
  item.querySelector<HTMLElement>(`[data-testid="${button}"]`)!.focus();
  await userEvent.keyboard('{Enter}');
  act(() => screen.getByTestId(`${button}-confirm`).focus());
  await userEvent.keyboard('{Enter}');
}

describe('after a confirmed delete', () => {
  it('in Scheduled questions, focus is on the next row, the one before at the end, then the heading', async () => {
    let left = ['1', '2', '3'];
    vi.spyOn(api, 'schedules').mockImplementation(async () => ({ schedules: left.map(schedule) }) as never);
    vi.spyOn(api, 'deleteSchedule').mockImplementation(async (id: string) => {
      left = left.filter((each) => each !== id);
      return undefined as never;
    });
    section('Scheduled questions', <ScheduledQuestions />);
    await screen.findAllByTestId('scheduled-question');

    for (const [gone, next] of [['2', 'Question 3'], ['3', 'Question 1']]) {
      await deleteRow('scheduled-question', `Question ${gone}`, 'schedule-delete');
      await waitFor(() => expect(screen.queryByText(new RegExp(`Question ${gone}`))).toBeNull());
      await waitFor(() => expect(document.activeElement?.tagName).toBe('LI'));
      expect(document.activeElement).toHaveTextContent(next);
    }
    await deleteRow('scheduled-question', 'Question 1', 'schedule-delete');
    await screen.findByText(/No scheduled questions/);
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Scheduled questions' })).toHaveFocus());
  });

  it('in Shared links', async () => {
    const share = (id: string) => ({ id, title: `Share ${id}`, turns: 1, created_at: 1 });
    vi.spyOn(api, 'listShares').mockResolvedValue({ shares: [share('a'), share('b')] } as never);
    vi.spyOn(api, 'deleteShare').mockResolvedValue(undefined as never);
    section('Shared links', <SharedLinks />);
    await screen.findAllByTestId('shared-link');
    await deleteRow('shared-link', 'Share a', 'shared-link-delete');
    await waitFor(() => expect(screen.queryByText(/Share a/)).toBeNull());
    await waitFor(() => expect(document.activeElement?.tagName).toBe('LI'));
    expect(document.activeElement).toHaveTextContent('Share b');
    await deleteRow('shared-link', 'Share b', 'shared-link-delete');
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Shared links' })).toHaveFocus());
  });

  it('in Backups; a restore keeps its row', async () => {
    const backup = (name: string) => ({ name, created_at: 1, size: 10, verified: true });
    let left = ['one.zip', 'two.zip'];
    vi.spyOn(api, 'listBackups').mockImplementation(
      async () => ({ backups: left.map(backup), interval_hours: 24, keep: 3 }) as never,
    );
    vi.spyOn(api, 'deleteStoredBackup').mockImplementation(async (name: string) => {
      left = left.filter((each) => each !== name);
      return undefined as never;
    });
    vi.spyOn(api, 'restoreStoredBackup').mockResolvedValue({ jobs: [], skipped: [] } as never);
    render(<Backups />);
    await screen.findAllByTestId('backup-item');
    await deleteRow('backup-item', 'one.zip', 'backup-delete');
    await waitFor(() => expect(screen.getAllByTestId('backup-item')).toHaveLength(1));
    await waitFor(() => expect(document.activeElement?.tagName).toBe('LI'));
    expect(document.activeElement).toHaveTextContent('two.zip');
    await deleteRow('backup-item', 'two.zip', 'backup-restore');
    await waitFor(() => expect(screen.getByTestId('backup-restore')).toHaveFocus());
  });
});

describe('after a delete that failed', () => {
  it('focus stays on the row that is still there', async () => {
    vi.spyOn(api, 'schedules').mockResolvedValue({ schedules: ['1', '2'].map(schedule) } as never);
    vi.spyOn(api, 'deleteSchedule').mockRejectedValue(new Error('offline'));
    section('Scheduled questions', <ScheduledQuestions />);
    await screen.findAllByTestId('scheduled-question');
    await deleteRow('scheduled-question', 'Question 1', 'schedule-delete');
    await waitFor(() => expect(screen.queryByTestId('schedule-delete-confirm')).toBeNull());
    await waitFor(() => expect(screen.getAllByTestId('schedule-delete')[0]).toHaveFocus());
  });

  it('and moves on when a slow delete goes through, unless it was moved elsewhere', async () => {
    let left = ['1', '2', '3'];
    let done!: () => void;
    vi.spyOn(api, 'schedules').mockImplementation(async () => ({ schedules: left.map(schedule) }) as never);
    vi.spyOn(api, 'deleteSchedule').mockImplementation(
      (id: string) =>
        new Promise((resolve) => {
          done = () => {
            left = left.filter((each) => each !== id);
            resolve(undefined as never);
          };
        }),
    );
    section('Scheduled questions', <ScheduledQuestions />);
    await screen.findAllByTestId('scheduled-question');
    const nap = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 60)));

    await deleteRow('scheduled-question', 'Question 1', 'schedule-delete');
    await nap();
    expect(document.activeElement?.closest('li')).toHaveTextContent('Question 1');
    await act(async () => done());
    await waitFor(() => expect(document.activeElement).toHaveTextContent('Question 2'));
    expect(document.activeElement?.tagName).toBe('LI');

    await deleteRow('scheduled-question', 'Question 2', 'schedule-delete');
    await nap();
    screen.getByTestId('schedule-question').focus();
    await act(async () => done());
    await waitFor(() => expect(screen.getAllByTestId('scheduled-question')).toHaveLength(1));
    await nap();
    expect(screen.getByTestId('schedule-question')).toHaveFocus();
  });

  it('in Shared links and Backups too', async () => {
    vi.spyOn(api, 'listShares').mockResolvedValue({
      shares: ['a', 'b'].map((id) => ({ id, title: `Share ${id}`, turns: 1, created_at: 1 })),
    } as never);
    vi.spyOn(api, 'deleteShare').mockRejectedValue(new Error('offline'));
    const { unmount } = section('Shared links', <SharedLinks />);
    await screen.findAllByTestId('shared-link');
    await deleteRow('shared-link', 'Share a', 'shared-link-delete');
    await waitFor(() => expect(screen.getAllByTestId('shared-link-delete')[0]).toHaveFocus());
    unmount();

    vi.spyOn(api, 'listBackups').mockResolvedValue({
      backups: ['one.zip', 'two.zip'].map((name) => ({ name, created_at: 1, size: 10, verified: true })),
      interval_hours: 24,
      keep: 3,
    } as never);
    vi.spyOn(api, 'deleteStoredBackup').mockRejectedValue(new Error('offline'));
    render(<Backups />);
    await screen.findAllByTestId('backup-item');
    await deleteRow('backup-item', 'one.zip', 'backup-delete');
    await waitFor(() => expect(screen.getAllByTestId('backup-delete')[0]).toHaveFocus());
  });
});

describe('after another confirmed action', () => {
  it('focus is on its button, or the heading when that is gone or can’t be pressed', async () => {
    let answer!: (value: unknown) => void;
    vi.spyOn(api, 'rebuild').mockReturnValue(new Promise((resolve) => (answer = resolve)) as never);
    const { unmount } = render(<Rebuild />);
    await userEvent.click(screen.getByTestId('rebuild-run'));
    await userEvent.click(screen.getByRole('button', { name: 'Rebuild' }));
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Rebuild from originals' })).toHaveFocus());
    await act(async () => answer({ originals: 0 }));
    unmount();

    vi.spyOn(api, 'answerCache')
      .mockResolvedValueOnce({ enabled: true, entries: [{ question: 'q', age_seconds: 1 }], total_entries: 1 } as never)
      .mockResolvedValue({ enabled: true, entries: [], total_entries: 0 } as never);
    vi.spyOn(api, 'clearAnswerCache').mockResolvedValue(undefined as never);
    render(<AnswerCache version={0} />);
    await userEvent.click(await screen.findByTestId('answer-cache-clear'));
    await userEvent.click(screen.getByTestId('answer-cache-clear-confirm'));
    await waitFor(() => expect(screen.queryByTestId('answer-cache-entries')).toBeNull());
    await waitFor(() => expect(document.activeElement).not.toBe(document.body));
  });

  it('is left where the caller put it', async () => {
    const { default: ConfirmInline } = await import('../../src/components/ConfirmInline');
    const { useState } = await import('react');
    function Box() {
      const [asking, setAsking] = useState(true);
      return (
        <section>
          <h3>Things</h3>
          <input aria-label="elsewhere" />
          {asking && (
            <ConfirmInline
              confirmLabel="Yes"
              onCancel={vi.fn()}
              onConfirm={() => {
                setAsking(false);
                screen.getByLabelText('elsewhere').focus();
              }}
            />
          )}
        </section>
      );
    }
    render(<Box />);
    await userEvent.click(screen.getByRole('button', { name: 'Yes' }));
    await act(() => new Promise<void>((resolve) => setTimeout(resolve, 50)));
    expect(screen.getByLabelText('elsewhere')).toHaveFocus();
  });
});
