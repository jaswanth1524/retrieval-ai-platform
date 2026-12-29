import { useEffect, useState } from 'react';
import { api, apiErrorMessage } from '../../api/client';
import type { ScheduleResponse } from '../../api/types';
import { formatRelativeTimeAgo } from '../../utils/relativeTime';
import ConfirmInline from '../ConfirmInline';
import SkeletonRows from '../SkeletonRows';

const EVERY = [
  { hours: 1, label: 'every hour' },
  { hours: 24, label: 'every day' },
  { hours: 24 * 7, label: 'every week' },
  { hours: 24 * 30, label: 'every 30 days' },
];

/** A change's reason in words; one a newer server adds reads as a change. */
const REASONS: Record<string, string> = {
  answered_now: 'answered now',
  no_longer_answered: 'no longer answered',
  other_figures: 'other figures',
  other_facts: 'says something else',
};

/** Between two looks at the list while a question is being asked. */
const POLL_MS = 2000;

function everyLabel(hours: number): string {
  return EVERY.find((each) => each.hours === hours)?.label ?? `every ${hours} hours`;
}

function ago(seconds: number): string {
  return formatRelativeTimeAgo(seconds * 1000);
}

/** Its time has come: being asked, or within a minute. */
function isDue(schedule: ScheduleResponse): boolean {
  return schedule.next_run_at * 1000 <= Date.now();
}

function scope(schedule: ScheduleResponse): string {
  return [...(schedule.filenames ?? []), ...(schedule.tags ?? []).map((tag) => `#${tag}`)].join(', ');
}

function state(schedule: ScheduleResponse): string {
  if (isDue(schedule)) return 'being asked…';
  const [latest] = schedule.changes;
  if (latest) return `changed ${ago(latest.at)}: ${REASONS[latest.why] ?? 'another answer'}`;
  return schedule.answer ? 'no change so far' : 'no answer yet';
}

/** Settings → Scheduled questions: what the server asks again on its own, and how the
 *  answers changed. Adding, asking now and deleting need the full key (the server says). */
export default function ScheduledQuestions() {
  const [schedules, setSchedules] = useState<ScheduleResponse[] | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [look, setLook] = useState(0);
  const [question, setQuestion] = useState('');
  const [hours, setHours] = useState(24);
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    api.schedules(controller.signal).then(
      (answer) => {
        if (controller.signal.aborted) return;
        setFailed(false);
        setSchedules(answer.schedules);
        if (answer.schedules.some(isDue)) timer = setTimeout(() => setLook((n) => n + 1), POLL_MS);
      },
      (err: unknown) => {
        if (controller.signal.aborted) return;
        setFailed(true);
        setNote(apiErrorMessage(err, 'Could not list the scheduled questions.'));
      },
    );
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [look]);

  const act = async (work: () => Promise<unknown>, failure: string): Promise<boolean> => {
    setBusy(true);
    setNote(null);
    try {
      await work();
      setLook((n) => n + 1);
      return true;
    } catch (err) {
      setNote(apiErrorMessage(err, failure));
      return false;
    } finally {
      setBusy(false);
    }
  };
  const add = async () => {
    const asked = question.trim();
    if (!asked) return;
    const added = await act(
      () => api.createSchedule({ question: asked, every_hours: hours }),
      'Could not add the question.',
    );
    if (added) setQuestion('');
  };

  return (
    <div data-testid="scheduled-questions">
      <p className="settings__hint">
        Asked again on their own when a document changed. A different answer is kept here beside the one
        before, and reported to the server’s notification address if it has one.
      </p>
      <form
        className="settings__schedule-form"
        onSubmit={(event) => {
          event.preventDefault();
          void add();
        }}
      >
        <input
          type="text"
          aria-label="Question to ask on a schedule"
          placeholder="What is the notice period?"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          data-testid="schedule-question"
        />
        <select
          aria-label="How often"
          value={hours}
          onChange={(event) => setHours(Number(event.target.value))}
          data-testid="schedule-every"
        >
          {EVERY.map((each) => (
            <option key={each.hours} value={each.hours}>
              {each.label}
            </option>
          ))}
        </select>
        <button type="submit" disabled={busy || !question.trim()} data-testid="schedule-add">
          Add
        </button>
      </form>
      {note && (
        <p className="settings__hint" role="status">
          {note}
        </p>
      )}
      {failed && (
        <button
          type="button"
          onClick={() => {
            setNote(null);
            setLook((n) => n + 1);
          }}
          data-testid="panel-retry"
        >
          Try again
        </button>
      )}
      {schedules === null && !failed && <SkeletonRows rows={2} />}
      {schedules?.length === 0 && (
        <p className="settings__hint">No scheduled questions in this workspace yet.</p>
      )}
      {schedules && schedules.length > 0 && (
        <ul className="settings__list">
          {schedules.map((schedule) => (
            <li key={schedule.id} data-testid="scheduled-question">
              <details>
                <summary>
                  {schedule.question}{' '}
                  <span className="settings__hint">
                    · {everyLabel(schedule.every_hours)} · {state(schedule)}
                  </span>
                </summary>
                {scope(schedule) && <p className="settings__hint">Only from: {scope(schedule)}</p>}
                {schedule.answer && (
                  <>
                    <p className="settings__schedule-answer">{schedule.answer.answer}</p>
                    {schedule.answer.sources.length > 0 && (
                      <p className="settings__hint">
                        {schedule.answer.sources
                          .map((source) => `[${source.source_number}] ${source.filename}, p. ${source.page}`)
                          .join(' · ')}
                      </p>
                    )}
                  </>
                )}
                {schedule.changes.map((change) => (
                  <div key={change.at} className="settings__schedule-change" data-testid="schedule-change">
                    <p className="settings__hint">
                      {ago(change.at)}: {REASONS[change.why] ?? 'another answer'}
                    </p>
                    <p className="settings__schedule-answer">
                      <strong>Before:</strong> {change.before}
                    </p>
                    <p className="settings__schedule-answer">
                      <strong>After:</strong> {change.after}
                    </p>
                  </div>
                ))}
              </details>
              {schedule.error && <p className="settings__hint">Last run failed: {schedule.error}</p>}
              <button
                type="button"
                disabled={busy || isDue(schedule)}
                onClick={() => void act(() => api.runSchedule(schedule.id), 'Could not ask it now.')}
                data-testid="schedule-run"
              >
                Ask now
              </button>{' '}
              {deleting === schedule.id ? (
                <ConfirmInline
                  tone="main"
                  prompt="Delete it, with the answers kept here?"
                  confirmLabel="Delete"
                  returnTo="schedule-delete"
                  onCancel={() => setDeleting(null)}
                  onConfirm={() => {
                    setDeleting(null);
                    void act(() => api.deleteSchedule(schedule.id), 'Could not delete it.');
                  }}
                  confirmTestId="schedule-delete-confirm"
                />
              ) : (
                <button type="button" onClick={() => setDeleting(schedule.id)} data-testid="schedule-delete">
                  Delete
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
