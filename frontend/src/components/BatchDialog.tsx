import { useEffect, useRef, useState } from 'react';
import { api, apiErrorMessage } from '../api/client';
import type { BatchJobResponse } from '../api/types';
import { useDialog } from '../hooks/useDialog';
import { batchCsv, batchMarkdown, batchQuestions, MAX_BATCH_QUESTIONS } from '../utils/batch';
import { downloadFile } from '../utils/exportChat';
import './SummaryDialog.css';
import './VerifyDialog.css';

const POLL_MS = 2000;
const FINISHED = new Set(['done', 'cancelled', 'failed']);

interface BatchDialogProps {
  /** Documents the conversation is scoped to: the questions are asked of those. */
  filenames?: string[];
  onClose: () => void;
}

/** A list of questions (an FAQ, a checklist) answered one after another in the
 *  background, each with its sources; read as they come, stopped at any point, and
 *  saved as CSV or Markdown. Closing the dialog doesn't stop the batch on the server. */
export default function BatchDialog({ filenames, onClose }: BatchDialogProps) {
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
  const questions = batchQuestions(text);
  const scoped = filenames && filenames.length > 0 ? filenames : undefined;

  const follow = (batchId: string) => {
    timer.current = setTimeout(() => {
      api
        .batch(batchId)
        .then((latest) => {
          if (!alive.current) return;
          setJob(latest);
          if (!FINISHED.has(latest.state)) follow(batchId);
        })
        .catch((err) => alive.current && setError(apiErrorMessage(err, 'Lost track of the batch.')));
    }, POLL_MS);
  };

  const start = () => {
    setStarting(true);
    setError(null);
    api
      .startBatch(questions, scoped)
      .then(({ batch_id, total }) => {
        if (!alive.current) return;
        setJob({ batch_id, state: 'queued', total, done: 0, answers: [], created_at: Date.now() / 1000 });
        follow(batch_id);
      })
      .catch((err) => setError(apiErrorMessage(err, 'Could not start the batch.')))
      .finally(() => alive.current && setStarting(false));
  };

  const running = job !== null && !FINISHED.has(job.state);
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
          <div role="status" data-testid="batch-progress">
            <p className="verify-dialog__hint">
              {job.done} of {job.total} answered · {job.state}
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
          {running && (
            <button
              type="button"
              onClick={() => void api.cancelBatch(job.batch_id).then((latest) => alive.current && setJob(latest)).catch(() => undefined)}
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
