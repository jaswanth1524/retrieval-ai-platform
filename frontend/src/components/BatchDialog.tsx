import { useEffect, useRef, useState } from 'react';
import { api, apiErrorMessage } from '../api/client';
import type { BatchJobResponse } from '../api/types';
import { useDialog } from '../hooks/useDialog';
import { useFollowedJob } from '../hooks/useFollowedJob';
import { useKeptDraft } from '../hooks/useKeptDraft';
import { batchCsv, batchMarkdown, batchQuestions, MAX_BATCH_QUESTIONS } from '../utils/batch';
import { downloadFile } from '../utils/exportChat';
import './SummaryDialog.css';
import './VerifyDialog.css';
import { batchStateLabel } from '../utils/stateLabels';

const POLL_MS = 2000;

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
  /** Its end has been shown here. */
  onEnded?: (batchId: string) => void;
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
  onEnded,
  workspace: openedIn,
}: BatchDialogProps) {
  // Fixed when the dialog opens: a switch meanwhile mustn't send its reads elsewhere.
  const [workspace] = useState(openedIn);
  const dialogRef = useDialog(true, onClose);
  const [text, setText] = useKeptDraft(`batch\n${workspace ?? ''}`);
  const [starting, setStarting] = useState(false);
  const { job, setJob, running, error, setError, lost, clearErrors, follow, resume, reset, alive } =
    useFollowedJob<BatchJobResponse>({
      read: (batchId) => api.batch(batchId, undefined, workspace),
      pollMs: POLL_MS,
      resumeId: resumeBatchId,
      onGone: () => onStarted?.(null),
      onEnded,
      lostMessage: 'Lost track of the batch.',
    });
  const questions = batchQuestions(text);
  const scoped = filenames && filenames.length > 0 ? filenames : undefined;

  const start = () => {
    setStarting(true);
    clearErrors();
    api
      .startBatch(questions, scoped, workspace)
      .then(({ batch_id, total }) => {
        // Noted even when the dialog was closed meanwhile: it runs, and reopening shows it.
        onStarted?.(batch_id, workspace);
        if (!alive.current) return;
        setJob({ batch_id, state: 'queued', total, done: 0, answers: [], created_at: Date.now() / 1000 });
        follow(batch_id);
      })
      .catch((err) => setError(apiErrorMessage(err, 'Could not start the batch.')))
      .finally(() => alive.current && setStarting(false));
  };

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
                reset();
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
          {running && job && (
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
