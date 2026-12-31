import { useEffect, useRef, useState } from 'react';
import { api, apiErrorMessage } from '../api/client';
import type { VerifyResponse } from '../api/types';
import { useDialog } from '../hooks/useDialog';
import { useKeptDraft } from '../hooks/useKeptDraft';
import { MAX_QUESTION_CHARS } from '../utils/limits';
import './SummaryDialog.css';
import './VerifyDialog.css';

const STATUS_LABELS: Record<string, string> = {
  supported: 'Supported',
  numbers_differ: 'Numbers differ',
  unsupported: 'Not found',
  no_claim: 'No claim',
};

interface VerifyDialogProps {
  /** The text to start from (a selection), or "" to paste one. */
  initialText: string;
  /** Documents the conversation is scoped to: checked against those only. */
  filenames?: string[];
  onClose: () => void;
  /** Open a supporting passage in the viewer, its words highlighted. */
  onOpenSource: (filename: string, chunkId: string, quotes?: string[]) => void;
  /** The workspace in use: text typed in one isn't offered in another. */
  workspace?: string;
}

/** "5 sentences checked, 2 not found": what a screen reader hears when a check ends. */
function verifySummary(result: VerifyResponse): string {
  const total = result.sentences.length;
  const missing = result.sentences.filter((sentence) => sentence.status === 'unsupported').length;
  const differ = result.sentences.filter((sentence) => sentence.status === 'numbers_differ').length;
  const numbers = differ > 0 ? `, ${differ} with numbers that differ` : '';
  return `${total} ${total === 1 ? 'sentence' : 'sentences'} checked, ${missing} not found${numbers}.`;
}

/** "Check this text against the documents": each sentence of a draft, an email or a
 *  pasted claim, with the passage that supports it or the note that none does. No model
 *  is asked (POST /questions/verify), so it is quick — and since a sentence can match a
 *  passage that says something close but not the same, the passage is always shown to
 *  be read, never only a tick. */
export default function VerifyDialog({
  initialText,
  filenames,
  onClose,
  onOpenSource,
  workspace,
}: VerifyDialogProps) {
  const dialogRef = useDialog(true, onClose);
  const [text, setText] = useKeptDraft(`verify\n${workspace ?? ''}`, initialText);
  const [result, setResult] = useState<VerifyResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const scoped = filenames && filenames.length > 0 ? filenames : undefined;

  // The check in flight: aborted by a newer one or by closing the dialog (it held one
  // of the server's question slots to the end, and its answer landed on a closed dialog).
  const controllerRef = useRef<AbortController | null>(null);
  useEffect(() => () => controllerRef.current?.abort(), []);
  const check = () => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    setChecking(true);
    setError(null);
    api
      .verifyText(text.trim(), scoped, controller.signal)
      .then((found) => !controller.signal.aborted && setResult(found))
      .catch((err) => !controller.signal.aborted && setError(apiErrorMessage(err, 'Could not check it.')))
      .finally(() => controllerRef.current === controller && setChecking(false));
  };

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
        aria-label="Check text against the documents"
        ref={dialogRef}
        data-testid="verify-dialog"
      >
        <h2 className="summary-dialog__title">Check text against the documents</h2>
        <p className="verify-dialog__hint">
          Each sentence is searched for in this workspace
          {scoped ? `’s ${scoped.length} scoped document(s)` : ''}; read the passage shown — a close passage is
          not always the same claim.
        </p>
        <textarea
          className="verify-dialog__text"
          value={text}
          maxLength={MAX_QUESTION_CHARS}
          onChange={(event) => {
            setText(event.target.value);
            // Its verdicts were about the text as it was: not shown beside other words,
            // nor those of a check still running on the old text.
            controllerRef.current?.abort();
            controllerRef.current = null;
            setChecking(false);
            setResult(null);
          }}
          placeholder="Paste a draft, an email or a claim…"
          aria-label="Text to check"
          rows={5}
          autoFocus
          dir="auto"
          data-testid="verify-text"
        />
        {error && (
          <p className="verify-dialog__error" role="alert">
            {error}
          </p>
        )}
        {/* A summary read out, not every sentence and quote of the list. */}
        <p className="visually-hidden" role="status">
          {result && !result.empty_scope ? verifySummary(result) : ''}
        </p>
        {result && (
          <div data-testid="verify-results">
            {result.empty_scope ? (
              <p className="verify-dialog__hint">The scoped documents aren’t indexed any more.</p>
            ) : (
              <ol className="verify-dialog__list">
                {result.sentences.map((sentence, index) => (
                  <li
                    key={`${index}-${sentence.sentence}`}
                    className={`verify-dialog__item verify-dialog__item--${sentence.status}`}
                    data-testid="verify-sentence"
                  >
                    <span className="verify-dialog__badge">{STATUS_LABELS[sentence.status] ?? sentence.status}</span>{' '}
                    <span dir="auto">{sentence.sentence}</span>
                    {sentence.missing_numbers && sentence.missing_numbers.length > 0 && (
                      <span className="verify-dialog__note">
                        {' '}
                        (not in the passage: {sentence.missing_numbers.join(', ')})
                      </span>
                    )}
                    {sentence.filename && sentence.chunk_id && (
                      <button
                        type="button"
                        className="verify-dialog__source"
                        onClick={() =>
                          onOpenSource(
                            sentence.filename ?? '',
                            sentence.chunk_id ?? '',
                            sentence.quote ? [sentence.quote] : undefined,
                          )
                        }
                        data-testid="verify-source"
                      >
                        {sentence.filename}
                        {sentence.page ? ` p.${sentence.page}` : ''}
                        {sentence.quote ? `: “${sentence.quote}”` : ''}
                      </button>
                    )}
                  </li>
                ))}
              </ol>
            )}
            {result.more && <p className="verify-dialog__hint">Only the first sentences were checked.</p>}
          </div>
        )}
        <div className="summary-dialog__actions">
          <button type="button" onClick={onClose}>
            Close
          </button>
          <button
            type="button"
            className="summary-dialog__primary"
            onClick={check}
            disabled={checking || !text.trim()}
            data-testid="verify-run"
          >
            {checking ? 'Checking…' : 'Check'}
          </button>
        </div>
      </div>
    </div>
  );
}
