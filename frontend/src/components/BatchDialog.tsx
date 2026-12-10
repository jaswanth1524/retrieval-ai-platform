import { useEffect, useRef, useState } from 'react';
import { ApiClientError, api, apiErrorMessage } from '../api/client';
import type { BatchJobResponse } from '../api/types';
import { useDialog } from '../hooks/useDialog';
import { batchCsv, batchMarkdown, batchQuestions, MAX_BATCH_QUESTIONS } from '../utils/batch';
import { downloadFile } from '../utils/exportChat';
import './SummaryDialog.css';
import './VerifyDialog.css';
import { batchStateLabel } from '../utils/stateLabels';

const POLL_MS = 2000;
// Polls that may fail in a row (backing off) before the dialog stops and offers Resume.
const MAX_POLL_FAILURES = 5;
const FINISHED = new Set(['done', 'cancelled', 'failed']);

interface BatchDialogProps {
  /** Documents the conversation is scoped to: the questions are asked of those. */
  filenames?: string[];
  onClose: () => void;
  /** The batch last started here: reopening the dialog follows it again (it goes on
   *  running on the server after the dialog closes). */
  resumeBatchId?: string | null;
  /** A batch was started (its id, for ``resumeBatchId`` next time), or the one kept
   *  is done with (null: New batch, or the server no longer has it). */
  onStarted?: (batchId: string | null, workspace?: string) => void;
  /** The workspace the dialog was opened in: the batch is started, read and stopped
   *  there, whatever the app switches to meanwhile. */
  workspace?: string;
}

/** A list of questions (an FAQ, a checklist) answered one after another in the
 *  background, each with its sources; read as they come, stopped at any point, and
 *  saved as CSV or Markdown. Closing the dialog doesn't stop the batch on the server. */
export default function BatchDialog({
  filenames,
  onClose,
  resumeBatchId,
  onStarted,
  workspace: openedIn,
}: BatchDialogProps) {
  // Fixed when the dialog opens: a switch meanwhile mustn't send its reads elsewhere.
  const [workspace] = useState(openedIn);
  const dialogRef = useDialog(true, onClose);
  const [text, setText] = useState('');
  const [job, setJob] = useState<BatchJobResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const alive = useRef(true);
  useEffect(() => {
    // Set again on mount: StrictMode (dev) mounts twice, and a flag only ever cleared
    // dropped every response, leaving the panel on its skeleton.
    alive.current = true;
    return () => {
      alive.current = false;
      if (timer.current !== null) clearTimeout(timer.current);
    };
  }, []);
  // Answers are on screen: a batch gone from the server leaves them there.
  const shownRef = useRef(false);
  shownRef.current = job !== null;
  const questions = batchQuestions(text);
  const scoped = filenames && filenames.length > 0 ? filenames : undefined;

  // Lost track after several failed polls in a row: Resume follows it again.
  const [lost, setLost] = useState<string | null>(null);
  const follow = (batchId: string, failures = 0, delay = POLL_MS) => {
    // One chain of polls at a time: Resume and Start could each begin one.
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      api
        .batch(batchId, undefined, workspace)
        .then((latest) => {
          if (!alive.current) return;
          setJob(latest);
          setError(null);
          if (!FINISHED.has(latest.state)) follow(batchId);
        })
        .catch((err) => {
          if (!alive.current) return;
          if (err instanceof ApiClientError && err.statusCode === 404) {
            // Gone from the server (finished long ago, or a restart): not resumed again.
            onStarted?.(null);
            // Reopened onto it with nothing shown yet: the form. Answers on screen stay
            // (and can still be saved), with the error.
            if (!shownRef.current) return;
            setError(apiErrorMessage(err, 'Lost track of the batch.'));
            // Not running any more as far as anyone can tell: no Stop that would 404
            // too, and New batch is offered.
            setJob((current) => (current && !FINISHED.has(current.state) ? { ...current, state: 'failed' } : current));
            return;
          }
          // One failed poll (a blip, a restart) used to stop the dialog following for good.
          if (failures + 1 < MAX_POLL_FAILURES) {
            follow(batchId, failures + 1, Math.min(POLL_MS * 2 ** (failures + 1), 30_000));
            return;
          }
          setError(apiErrorMessage(err, 'Lost track of the batch.'));
          setLost(batchId);
        });
    }, delay);
  };
  const resume = (batchId: string) => {
    setLost(null);
    setError(null);
    follow(batchId, 0, 0);
  };
  // Reopened: the batch started last time, as it is now.
  useEffect(() => {
    if (resumeBatchId) follow(resumeBatchId, 0, 0);
    // Once, on open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const start = () => {
    setStarting(true);
    setError(null);
    setLost(null);
    api
      .startBatch(questions, scoped, workspace)
      .then(({ batch_id, total }) => {
        if (!alive.current) return;
        setJob({ batch_id, state: 'queued', total, done: 0, answers: [], created_at: Date.now() / 1000 });
        onStarted?.(batch_id, workspace);
        follow(batch_id);
      })
      .catch((err) => setError(apiErrorMessage(err, 'Could not start the batch.')))
      .finally(() => alive.current && setStarting(false));
  };

  const running = job !== null && !FINISHED.has(job.state);
  // Start (or a reopen onto a batch) unmounts the textarea and button that had focus:
  // focus goes to the progress line rather than to the page behind the dialog.
  const progressRef = useRef<HTMLParagraphElement>(null);
  const showingJob = job !== null;
  useEffect(() => {
    if (!showingJob) return;
    const active = document.activeElement;
    if (active === null || active === document.body || !dialogRef.current?.contains(active)) {
      progressRef.current?.focus();
    }
  }, [showingJob, dialogRef]);
  return (
    <div
      className="summary-dialog__backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="summary-dialog verify-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Ask a batch of questions"
        ref={dialogRef}
        data-testid="batch-dialog"
      >
        <h2 className="summary-dialog__title">Ask a batch of questions</h2>
        {job === null ? (
          <>
            <p className="verify-dialog__hint">
              One question per line, up to {MAX_BATCH_QUESTIONS}
              {scoped ? `, asked of ${scoped.length} scoped document(s)` : ''}. They are answered one after
              another in the background.
            </p>
            <textarea
              className="verify-dialog__text"
              value={text}
              onChange={(event) => setText(event.target.value)}
              placeholder={'How many days of leave do staff get?\nIs first-class travel allowed?'}
              aria-label="Questions, one per line"
              rows={8}
              autoFocus
              dir="auto"
              data-testid="batch-questions"
            />
            {batchQuestions(text).length === MAX_BATCH_QUESTIONS &&
              text.split('\n').filter((line) => line.trim()).length > MAX_BATCH_QUESTIONS && (
                <p className="verify-dialog__hint">Only the first {MAX_BATCH_QUESTIONS} are asked.</p>
              )}
          </>
        ) : (
          <div data-testid="batch-progress">
            {/* Only this line is announced: as the status, the whole list of answers
                was read out again on every poll. */}
            <p className="verify-dialog__hint" role="status" ref={progressRef} tabIndex={-1}>
              {job.done} of {job.total} answered · {batchStateLabel(job.state)}
              {job.error ? ` — ${job.error}` : ''}
            </p>
            <ol className="verify-dialog__list">
              {job.answers.map((item, index) => (
                <li key={`${index}-${item.question}`} data-testid="batch-answer">
                  <strong dir="auto">{item.question}</strong>
                  <div dir="auto">
                    {item.error ? <em>Not answered: {item.error}</em> : item.answer?.answer}
                  </div>
                  {item.answer?.sources && item.answer.sources.length > 0 && (
                    <div className="verify-dialog__note">
                      {[...new Set(item.answer.sources.map((source) => source.filename))].join(' · ')}
                    </div>
                  )}
                </li>
              ))}
            </ol>
          </div>
        )}
        {error && (
          <p className="verify-dialog__error" role="alert">
            {error}
          </p>
        )}
        <div className="summary-dialog__actions">
          <button type="button" onClick={onClose}>
            Close
          </button>
          {job === null && (
            <button
              type="button"
              className="summary-dialog__primary"
              onClick={start}
              disabled={starting || questions.length === 0}
              data-testid="batch-start"
            >
              {starting ? 'Starting…' : `Ask ${questions.length || ''} question${questions.length === 1 ? '' : 's'}`}
            </button>
          )}
          {job !== null && !running && (
            <button
              type="button"
              onClick={() => {
                setJob(null);
                setText('');
                onStarted?.(null);
              }}
              data-testid="batch-new"
            >
              New batch
            </button>
          )}
          {lost !== null && (
            <button type="button" onClick={() => resume(lost)} data-testid="batch-resume">
              Resume
            </button>
          )}
          {running && (
            <button
              type="button"
              onClick={() =>
                void api
                  .cancelBatch(job.batch_id, workspace)
                  .then((latest) => alive.current && setJob(latest))
                  .catch((err) => alive.current && setError(apiErrorMessage(err, 'Could not stop the batch.')))
              }
              data-testid="batch-cancel"
            >
              Stop after this question
            </button>
          )}
          {job !== null && job.answers.length > 0 && (
            <>
              <button
                type="button"
                onClick={() => downloadFile('docrag-batch.csv', 'text/csv', batchCsv(job))}
                data-testid="batch-export-csv"
              >
                Save CSV
              </button>
              <button
                type="button"
                onClick={() => downloadFile('docrag-batch.md', 'text/markdown', batchMarkdown(job))}
                data-testid="batch-export-md"
              >
                Save Markdown
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
